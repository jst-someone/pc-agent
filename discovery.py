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

    def __init__(self, service_port):
        self.service_port = service_port

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("0.0.0.0", DISCOVERY_PORT))
        except OSError as e:
            log.error("Discovery disabled (cannot bind UDP %s): %s", DISCOVERY_PORT, e)
            return
        reply = f"REMOTE_PC_AGENT|{socket.gethostname()}|{self.service_port}".encode()
        while True:
            try:
                data, addr = sock.recvfrom(1024)
                if data == MAGIC:
                    sock.sendto(reply, addr)
            except OSError:
                # Windows raises ConnectionResetError on UDP when a peer vanished; keep going.
                time.sleep(0.2)
