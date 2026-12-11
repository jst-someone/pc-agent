import logging
import socket
import threading
import time

log = logging.getLogger("discovery")

DISCOVERY_PORT = 54545
BEACON_PORT = 54546
MAGIC = b"REMOTE_PC_AGENT_DISCOVER"


class DiscoveryResponder:
    """
    Answers the phone's broadcast "is there an agent?" packet with this PC's
    hostname and service port, and announces PC startup/wake via UDP & optional mDNS.
    """

    def __init__(self, service_port, tls: bool = False, cert_fp: str = "", pc_id: str = "", mac: str = ""):
        self.service_port = service_port
        self.tls = bool(tls)
        self.cert_fp = (cert_fp or "").strip().lower()
        self.pc_id = (pc_id or "").strip()
        self.mac = (mac or "").strip()
        self._zeroconf = None
        self._zc_info = None

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()
        threading.Thread(target=self._start_mdns, daemon=True).start()

    def _start_mdns(self):
        try:
            from zeroconf import ServiceInfo, Zeroconf  # type: ignore
        except Exception:
            return
        try:
            local_ip = "127.0.0.1"
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))
                local_ip = s.getsockname()[0]
            if not local_ip or local_ip.startswith("127."):
                return
            zc = Zeroconf()
            props = {
                "pc_id": self.pc_id.encode("utf-8"),
                "tls": b"1" if self.tls else b"0",
                "fp": self.cert_fp.encode("utf-8"),
                "mac": self.mac.encode("utf-8"),
            }
            sname = f"{socket.gethostname()}-{self.pc_id or 'agent'}._remotepc._tcp.local."
            info = ServiceInfo(
                "_remotepc._tcp.local.",
                sname,
                addresses=[socket.inet_aton(local_ip)],
                port=int(self.service_port),
                properties=props,
            )
            zc.register_service(info)
            self._zeroconf = zc
            self._zc_info = info
            log.info("mDNS advertised %s at %s:%s", sname, local_ip, self.service_port)
        except Exception:
            pass

    def _broadcast_targets(self) -> list[str]:
        targets = ["255.255.255.255"]
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                if not ip or ip.startswith("127."):
                    continue
                parts = ip.split(".")
                if len(parts) == 4:
                    bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
                    if bcast not in targets:
                        targets.append(bcast)
        except OSError:
            pass
        return targets

    def announce_online(self):
        parts = [
            "REMOTE_PC_ONLINE",
            socket.gethostname(),
            str(self.service_port),
            f"tls={1 if self.tls else 0}",
            f"fp={self.cert_fp}",
            f"pc_id={self.pc_id}",
        ]
        if self.mac:
            parts.append(f"mac={self.mac}")
        payload = "|".join(parts).encode("utf-8")
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                for dest_ip in self._broadcast_targets():
                    for port in (DISCOVERY_PORT, BEACON_PORT):
                        try:
                            s.sendto(payload, (dest_ip, port))
                        except OSError:
                            pass
        except OSError:
            pass

    def _run(self):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", DISCOVERY_PORT))
        except OSError as e:
            log.error("Discovery disabled (cannot bind UDP %s): %s", DISCOVERY_PORT, e)
            return
        reply_str = f"REMOTE_PC_AGENT|{socket.gethostname()}|{self.service_port}"
        if self.tls:
            reply_str += f"|tls=1|fp={self.cert_fp}"
        if self.pc_id:
            reply_str += f"|pc_id={self.pc_id}"
        reply = reply_str.encode()
        while True:
            try:
                data, addr = sock.recvfrom(1024)
                if data == MAGIC:
                    sock.sendto(reply, addr)
            except OSError:
                # Windows raises ConnectionResetError on UDP when a peer vanished; keep going.
                time.sleep(0.2)
