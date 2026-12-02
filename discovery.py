import logging
import socket
import threading
import time

log = logging.getLogger("discovery")

DISCOVERY_PORT = 54545
MAGIC = b"REMOTE_PC_AGENT_DISCOVER"


class DiscoveryResponder:
    """
    Answers the phone's broadcast "is there an agent?" packet with this PC's
    hostname and service port, so the phone doesn't need the IP in advance.
    """

    def __init__(self, service_port, tls: bool = False, cert_fp: str = "", pc_id: str = ""):
        self.service_port = service_port
        self.tls = bool(tls)
        self.cert_fp = (cert_fp or "").strip().lower()
        self.pc_id = (pc_id or "").strip()

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def announce_online(self):
        msg = f"REMOTE_PC_ONLINE|{socket.gethostname()}|{self.service_port}|tls={1 if self.tls else 0}|fp={self.cert_fp}|pc_id={self.pc_id}"
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
                s.sendto(msg.encode("utf-8"), ("255.255.255.255", DISCOVERY_PORT))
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
        reply = reply_str.encode()
        while True:
            try:
                data, addr = sock.recvfrom(1024)
                if data == MAGIC:
                    sock.sendto(reply, addr)
            except OSError:
                # Windows raises ConnectionResetError on UDP when a peer vanished; keep going.
                time.sleep(0.2)
