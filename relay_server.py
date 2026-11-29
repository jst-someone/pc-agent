import asyncio
import hashlib
import hmac
import json
import logging
import os
from http import HTTPStatus
from pathlib import Path

import websockets

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8766"))
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
HANDSHAKE_TIMEOUT = 15

# Optional: set RELAY_ALLOW_NEW_IDS=0 to lock down new PC registrations (only
# previously seen pc_ids stored in RELAY_SECRETS_FILE are accepted).
ALLOW_NEW_IDS = os.environ.get("RELAY_ALLOW_NEW_IDS", "1") != "0"
SECRETS_FILE = os.environ.get("RELAY_SECRETS_FILE", "").strip()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s relay: %(message)s",
)
log = logging.getLogger("relay")

# pc_id -> dict(ws, secret_hash, paired_event, ready_event, done_event, client_ws)
waiting_hosts: dict[str, dict] = {}
active_hosts: set[str] = set()
# Map of pc_id -> HMAC-SHA256(secret) seen on first registration.
# Subsequent registrations MUST present the same secret to prevent impersonation.
host_secret_hashes: dict[str, str] = {}


def _load_secrets() -> dict[str, str]:
    if not SECRETS_FILE:
        return {}
    path = Path(SECRETS_FILE)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items()}
    except Exception as e:
        log.warning("Could not load %s: %s", path, e)
    return {}


def _save_secrets():
    if not SECRETS_FILE:
        return
    try:
        path = Path(SECRETS_FILE)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(host_secret_hashes, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception as e:
        log.warning("Could not save %s: %s", SECRETS_FILE, e)


host_secret_hashes.update(_load_secrets())


def _process_request(connection, request):
    if request.headers.get("Upgrade", "").lower() != "websocket":
        return connection.respond(HTTPStatus.OK, "Remote PC Relay OK\n")
    return None


async def _pipe(src, dst):
    try:
        async for msg in src:
            await dst.send(msg)
    except websockets.ConnectionClosed:
        pass


async def _handle_host(ws, data: dict):
    pc_id = data.get("pc_id")
    secret = data.get("secret")
    if not isinstance(pc_id, str) or not 1 <= len(pc_id) <= 64:
        await ws.send(json.dumps({"type": "relay_error", "reason": "bad_pc_id"}))
        return
    if not isinstance(secret, str) or not 8 <= len(secret) <= 128:
        await ws.send(json.dumps({"type": "relay_error", "reason": "bad_secret"}))
        return

    # Hash the presented secret once; compare hashes to prevent timing attacks.
    secret_hash = hmac.new(b"relay", secret.encode(), hashlib.sha256).hexdigest()

    prev_hash = host_secret_hashes.get(pc_id)
    if pc_id in active_hosts:
        await ws.send(json.dumps({"type": "relay_error", "reason": "pc_busy"}))
        return
    if prev_hash is None and not ALLOW_NEW_IDS:
        log.warning("Rejected unregistered pc_id %s (RELAY_ALLOW_NEW_IDS=0)", pc_id)
        await ws.send(json.dumps({"type": "relay_error", "reason": "registration_closed"}))
        return
    if prev_hash is not None and not hmac.compare_digest(prev_hash, secret_hash):
        # A different secret was presented for a known pc_id — reject to prevent
        # hijacking of an existing PC slot by an impersonator.
        log.warning("Secret mismatch for pc_id %s — registration rejected", pc_id)
        await ws.send(json.dumps({"type": "relay_error", "reason": "secret_mismatch"}))
        return
    if pc_id in waiting_hosts:
        # Replace stale idle socket (e.g., PC reconnected quickly after sleep)
        old = waiting_hosts.pop(pc_id)
        old["replaced"] = True
        old["paired_event"].set()
        try:
            await old["ws"].close(1000, "replaced")
        except Exception:
            pass

    # Store/refresh the hash for future reconnections by the same PC.
    if prev_hash != secret_hash:
        host_secret_hashes[pc_id] = secret_hash
        _save_secrets()
    entry = {
        "ws": ws,
        "secret_hash": secret_hash,
        "paired_event": asyncio.Event(),
        "ready_event": asyncio.Event(),
        "done_event": asyncio.Event(),
        "client_ws": None,
        "replaced": False,
    }
    waiting_hosts[pc_id] = entry
    await ws.send(json.dumps({"type": "relay_registered", "pc_id": pc_id}))
    log.info("Host registered: %s (%s)", pc_id, ws.remote_address)

    idle_recv = asyncio.create_task(ws.recv())
    paired_wait = asyncio.create_task(entry["paired_event"].wait())
    try:
        done, pending = await asyncio.wait(
            {idle_recv, paired_wait},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for p in pending:
            p.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        if entry["replaced"]:
            if idle_recv in done:
                idle_recv.exception()
            return
        if idle_recv in done:
            # Host disconnected or sent unexpected message while waiting; retrieve exception cleanly
            idle_recv.exception()
            return

        client_ws = entry["client_ws"]
        if client_ws is None:
            return

        await ws.send(json.dumps({"type": "relay_session_start"}))
        entry["ready_event"].set()
        log.info("Bridge started for %s", pc_id)

        t1 = asyncio.create_task(_pipe(ws, client_ws))
        t2 = asyncio.create_task(_pipe(client_ws, ws))
        _, still_running = await asyncio.wait(
            {t1, t2},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in still_running:
            task.cancel()
        await asyncio.gather(*still_running, return_exceptions=True)
    finally:
        if waiting_hosts.get(pc_id) is entry:
            waiting_hosts.pop(pc_id, None)
        active_hosts.discard(pc_id)
        entry["ready_event"].set()
        entry["done_event"].set()
        client_ws = entry["client_ws"]
        if client_ws is not None:
            try:
                await client_ws.close()
            except Exception:
                pass
        log.info("Host session ended: %s", pc_id)


async def _handle_client(ws, data: dict):
    pc_id = data.get("pc_id")
    if not isinstance(pc_id, str) or not pc_id:
        await ws.send(json.dumps({"type": "relay_error", "reason": "bad_pc_id"}))
        return
    if pc_id in active_hosts:
        await ws.send(json.dumps({"type": "relay_error", "reason": "pc_busy"}))
        return
    entry = waiting_hosts.pop(pc_id, None)
    if entry is None:
        await ws.send(json.dumps({"type": "relay_error", "reason": "pc_offline"}))
        return

    active_hosts.add(pc_id)
    entry["client_ws"] = ws
    entry["paired_event"].set()

    await entry["ready_event"].wait()
    if entry["done_event"].is_set():
        await ws.send(json.dumps({"type": "relay_error", "reason": "pc_offline"}))
        return

    await ws.send(json.dumps({"type": "relay_connected"}))
    await entry["done_event"].wait()


async def handle_connection(ws):
    try:
        raw = await asyncio.wait_for(ws.recv(), timeout=HANDSHAKE_TIMEOUT)
    except (asyncio.TimeoutError, websockets.ConnectionClosed):
        return
    if not isinstance(raw, str):
        return
    try:
        data = json.loads(raw)
    except ValueError:
        return
    if not isinstance(data, dict):
        return

    msg_type = data.get("type")
    try:
        if msg_type == "relay_register":
            await _handle_host(ws, data)
        elif msg_type == "relay_connect":
            await _handle_client(ws, data)
    except websockets.ConnectionClosed:
        pass
    except Exception:
        log.exception("Connection handler error")


async def main():
    log.info("Starting Remote PC Relay on %s:%s", HOST, PORT)
    async with websockets.serve(
        handle_connection,
        HOST,
        PORT,
        max_size=MAX_MESSAGE_BYTES,
        ping_interval=20,
        ping_timeout=20,
        process_request=_process_request,
    ):
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
