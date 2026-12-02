import asyncio
import hashlib
import hmac
import json
import logging
import os
import socket
import time
from http import HTTPStatus
from pathlib import Path

import websockets

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8766"))
MAX_MESSAGE_BYTES = 4 * 1024 * 1024
HANDSHAKE_TIMEOUT = 15
PROOF_MAX_SKEW_SECONDS = 300

# Optional: set RELAY_ALLOW_NEW_IDS=0 once your PC(s) are registered to lock down
# new pc_id registrations. Persist known IDs with RELAY_SECRETS_FILE or seed them
# via RELAY_SEED_SECRETS (useful on stateless hosts like Render free tier).
ALLOW_NEW_IDS = os.environ.get("RELAY_ALLOW_NEW_IDS", "1") != "0"
SECRETS_FILE = os.environ.get("RELAY_SECRETS_FILE", "relay_secrets.json").strip()
SEED_SECRETS = os.environ.get("RELAY_SEED_SECRETS", "").strip()
RELAY_KEY = os.environ.get("RELAY_KEY", "").strip()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s relay: %(message)s",
)
log = logging.getLogger("relay")

# pc_id -> dict(ws, secret_hash, client_key, pairing_until, paired_event, ready_event, done_event, client_ws)
waiting_hosts: dict[str, dict] = {}
active_hosts: set[str] = set()
active_entries: dict[str, dict] = {}
# Map of pc_id -> HMAC-SHA256(secret) seen on first registration.
# Subsequent registrations MUST present the same secret to prevent impersonation.
host_secret_hashes: dict[str, str] = {}
# Anti-replay cache for client_proof nonces: (pc_id, nonce) -> expiry epoch
_seen_client_nonces: dict[tuple[str, str], float] = {}


def _load_seed_secrets() -> dict[str, str]:
    if not SEED_SECRETS:
        return {}
    out: dict[str, str] = {}
    if SEED_SECRETS.startswith("{"):
        try:
            data = json.loads(SEED_SECRETS)
            if isinstance(data, dict):
                return {str(k).strip(): str(v).strip() for k, v in data.items() if str(k).strip() and str(v).strip()}
        except ValueError as e:
            log.warning("Invalid JSON in RELAY_SEED_SECRETS: %s", e)
            return {}
    for item in SEED_SECRETS.replace(";", ",").split(","):
        item = item.strip()
        if "=" in item:
            k, v = item.split("=", 1)
        elif ":" in item:
            k, v = item.split(":", 1)
        else:
            continue
        k, v = k.strip(), v.strip()
        if k and v:
            out[k] = v
    return out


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
host_secret_hashes.update(_load_seed_secrets())


def _verify_client_proof(pc_id: str, client_key: str, data: dict) -> tuple[bool, str]:
    """Verifies timestamped + nonced HMAC proof sent by a paired client."""
    proof = data.get("client_proof")
    ts_raw = data.get("client_ts")
    nonce = data.get("client_nonce")
    if not isinstance(proof, str) or not proof:
        return False, "missing"
    if not isinstance(nonce, str) or not (4 <= len(nonce) <= 64):
        return False, "bad_client_proof"
    try:
        ts = int(ts_raw)
    except (TypeError, ValueError):
        return False, "bad_client_proof"

    now = time.time()
    if abs(now - ts) > PROOF_MAX_SKEW_SECONDS:
        return False, "bad_client_proof"

    # Prune stale nonces opportunistically
    if len(_seen_client_nonces) > 512:
        for k, exp in list(_seen_client_nonces.items()):
            if exp <= now:
                _seen_client_nonces.pop(k, None)
    nonce_key = (pc_id, nonce)
    if nonce_key in _seen_client_nonces and _seen_client_nonces[nonce_key] > now:
        return False, "bad_client_proof"

    msg = f"{pc_id}:{ts}:{nonce}".encode("utf-8")
    expected = hmac.new(client_key.encode("utf-8"), msg, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, proof.lower()):
        return False, "bad_client_proof"

    _seen_client_nonces[nonce_key] = now + PROOF_MAX_SKEW_SECONDS
    return True, "ok"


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
    if RELAY_KEY:
        presented = str(data.get("relay_key", ""))
        if not hmac.compare_digest(presented, RELAY_KEY):
            await ws.send(json.dumps({"type": "relay_error", "reason": "bad_relay_key"}))
            return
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
    if pc_id in active_hosts:
        old_entry = active_entries.get(pc_id)
        if old_entry is not None:
            log.info("Host %s re-registered; closing stale active bridge", pc_id)
            old_entry["done_event"].set()
            for s in (old_entry.get("client_ws"), old_entry.get("ws")):
                if s is not None:
                    try:
                        await s.close(1000, "host_reconnected")
                    except Exception:
                        pass
            active_entries.pop(pc_id, None)
        active_hosts.discard(pc_id)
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
    raw_client_key = data.get("client_key")
    client_key = raw_client_key.strip() if isinstance(raw_client_key, str) and len(raw_client_key.strip()) >= 8 else ""
    try:
        pairing_secs = max(0, min(600, int(data.get("pairing_open_seconds", 0) or 0)))
    except (TypeError, ValueError):
        pairing_secs = 0
    entry = {
        "ws": ws,
        "secret_hash": secret_hash,
        "client_key": client_key,
        "pc_name": str(data.get("pc_name") or "").strip()[:64],
        "boot_id": str(data.get("boot_id") or "").strip()[:32],
        "location": data.get("location") if isinstance(data.get("location"), dict) else None,
        "pairing_until": (time.monotonic() + pairing_secs) if pairing_secs > 0 else 0.0,
        "paired_event": asyncio.Event(),
        "ready_event": asyncio.Event(),
        "done_event": asyncio.Event(),
        "client_ws": None,
        "replaced": False,
    }
    waiting_hosts[pc_id] = entry
    await ws.send(json.dumps({"type": "relay_registered", "pc_id": pc_id}))
    log.info("Host registered: %s (%s)", pc_id, ws.remote_address)

    try:
        while True:
            idle_recv = asyncio.create_task(ws.recv())
            paired_wait = asyncio.create_task(entry["paired_event"].wait())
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
            if paired_wait in done:
                break
            if idle_recv in done:
                if idle_recv.exception() is not None:
                    return
                raw_idle = idle_recv.result()
                if isinstance(raw_idle, str):
                    try:
                        idle_msg = json.loads(raw_idle)
                    except ValueError:
                        idle_msg = None
                    if isinstance(idle_msg, dict) and idle_msg.get("type") == "relay_pairing_window":
                        try:
                            secs = max(0, min(600, int(idle_msg.get("pairing_open_seconds", 0) or 0)))
                        except (TypeError, ValueError):
                            secs = 0
                        entry["pairing_until"] = (time.monotonic() + secs) if secs > 0 else 0.0
                        continue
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
        if active_entries.get(pc_id) is entry:
            active_entries.pop(pc_id, None)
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
        old_entry = active_entries.get(pc_id)
        old_ck = (old_entry or {}).get("client_key") or ""
        if data.get("takeover") and old_entry is not None and old_ck:
            ok_takeover, _ = _verify_client_proof(pc_id, old_ck, data)
            if ok_takeover:
                log.info("Closing stale active relay session for %s due to authenticated takeover", pc_id)
                old_client = old_entry.get("client_ws")
                old_host = old_entry.get("ws")
                old_entry["done_event"].set()
                for s in (old_client, old_host):
                    if s is not None:
                        try:
                            await s.close(1000, "takeover")
                        except Exception:
                            pass
                for _ in range(25):
                    if pc_id in waiting_hosts and pc_id not in active_hosts:
                        break
                    await asyncio.sleep(0.1)
        if pc_id in active_hosts:
            await ws.send(json.dumps({"type": "relay_error", "reason": "pc_busy"}))
            return
    entry = waiting_hosts.get(pc_id)
    if entry is None:
        await ws.send(json.dumps({"type": "relay_error", "reason": "pc_offline"}))
        return

    client_key = entry.get("client_key") or ""
    if client_key:
        ok, err_reason = _verify_client_proof(pc_id, client_key, data)
        if not ok:
            pairing_open = bool(data.get("pairing_attempt")) and time.monotonic() < float(entry.get("pairing_until", 0.0))
            if not pairing_open:
                reason = "bad_client_proof" if err_reason == "bad_client_proof" else "client_auth_required"
                log.warning("Rejected unauthenticated relay client for %s (%s)", pc_id, reason)
                await ws.send(json.dumps({"type": "relay_error", "reason": reason}))
                return

    if waiting_hosts.get(pc_id) is not entry:
        await ws.send(json.dumps({"type": "relay_error", "reason": "pc_offline"}))
        return
    waiting_hosts.pop(pc_id, None)

    active_hosts.add(pc_id)
    active_entries[pc_id] = entry
    entry["client_ws"] = ws
    entry["paired_event"].set()

    await entry["ready_event"].wait()
    if entry["done_event"].is_set():
        await ws.send(json.dumps({"type": "relay_error", "reason": "pc_offline"}))
        return

    await ws.send(json.dumps({"type": "relay_connected"}))
    await entry["done_event"].wait()


async def _handle_check(ws, data: dict):
    """Lightweight read-only PC presence check without disturbing the PC's waiting slot."""
    pc_id = data.get("pc_id")
    if not isinstance(pc_id, str) or not pc_id:
        await ws.send(json.dumps({"type": "relay_error", "reason": "bad_pc_id"}))
        return
    entry = active_entries.get(pc_id) or waiting_hosts.get(pc_id)
    if entry is None:
        await ws.send(json.dumps({"type": "relay_status", "pc_id": pc_id, "online": False, "busy": False}))
        return
    client_key = entry.get("client_key") or ""
    if client_key:
        ok, err_reason = _verify_client_proof(pc_id, client_key, data)
        if not ok:
            reason = "bad_client_proof" if err_reason == "bad_client_proof" else "client_auth_required"
            await ws.send(json.dumps({"type": "relay_error", "reason": reason}))
            return
    await ws.send(json.dumps({
        "type": "relay_status",
        "pc_id": pc_id,
        "online": True,
        "busy": pc_id in active_hosts,
        "pc_name": entry.get("pc_name", ""),
        "boot_id": entry.get("boot_id", ""),
        "location": entry.get("location"),
    }))


async def handle_connection(ws):
    try:
        raw_sock = ws.transport.get_extra_info("socket") if ws.transport else None
        if raw_sock is not None:
            raw_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception:
        pass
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
        elif msg_type == "relay_check":
            await _handle_check(ws, data)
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
        compression=None,
        ping_interval=20,
        ping_timeout=20,
        process_request=_process_request,
    ):
        await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
