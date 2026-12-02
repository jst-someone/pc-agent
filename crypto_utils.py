import base64
from datetime import datetime, timedelta, timezone
import hashlib
import ipaddress
import json
import os
import secrets
import ssl
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.x509.oid import NameOID
from PIL import Image

E2E_MAGIC = b"RPCE"
_E2E_AAD = b"rpc-e2e-v1"
DEFAULT_CERT_PATH = Path.home() / ".remote_pc_cert.pem"
DEFAULT_KEY_PATH = Path.home() / ".remote_pc_key.pem"


def normalize_fingerprint(fp: str | None) -> str:
    if not fp:
        return ""
    return "".join(ch for ch in fp.lower() if ch in "0123456789abcdef")


def format_fingerprint(fp: str) -> str:
    h = normalize_fingerprint(fp).upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def cert_fingerprint_from_pem(cert_pem: bytes) -> str:
    cert = x509.load_pem_x509_certificate(cert_pem)
    return hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()


def ensure_tls_cert(
    hostname: str,
    ips: list[str] | None = None,
    cert_path: Path = DEFAULT_CERT_PATH,
    key_path: Path = DEFAULT_KEY_PATH,
) -> tuple[Path, Path, str]:
    """
    Ensures a self-signed X.509 certificate + private key exist for LAN wss://.
    Regenerates cleanly if expired or if SAN IP list changed.
    Returns (cert_path, key_path, lowercase_sha256_hex).
    """
    san_ips: list[ipaddress.IPv4Address] = [ipaddress.IPv4Address("127.0.0.1")]
    for raw in (ips or []):
        try:
            ip = ipaddress.ip_address(raw)
            if isinstance(ip, ipaddress.IPv4Address) and ip not in san_ips:
                san_ips.append(ip)
        except ValueError:
            continue

    now = datetime.now(timezone.utc)
    if cert_path.exists() and key_path.exists():
        try:
            cert_pem = cert_path.read_bytes()
            cert = x509.load_pem_x509_certificate(cert_pem)
            not_after = cert.not_valid_after_utc if hasattr(cert, "not_valid_after_utc") else cert.not_valid_after.replace(tzinfo=timezone.utc)
            if not_after > now + timedelta(days=30):
                try:
                    ext = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
                    existing_ips = set(ext.get_values_for_type(x509.IPAddress))
                    if set(san_ips).issubset(existing_ips):
                        return cert_path, key_path, cert_fingerprint_from_pem(cert_pem)
                except x509.ExtensionNotFound:
                    pass
        except Exception:
            pass

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    safe_cn = (hostname or "RemotePC")[:64]
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, safe_cn)])
    san_entries: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
    ]
    if hostname:
        san_entries.append(x509.DNSName(hostname))
    for ip in san_ips:
        san_entries.append(x509.IPAddress(ip))

    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=3650))
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )

    key_pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    cert_pem = cert.public_bytes(serialization.Encoding.PEM)

    tmp_key = key_path.with_suffix(".tmp")
    tmp_key.write_bytes(key_pem)
    os.replace(tmp_key, key_path)

    tmp_cert = cert_path.with_suffix(".tmp")
    tmp_cert.write_bytes(cert_pem)
    os.replace(tmp_cert, cert_path)

    return cert_path, key_path, cert_fingerprint_from_pem(cert_pem)


def build_ssl_context(cert_path: Path, key_path: Path) -> ssl.SSLContext:
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(certfile=str(cert_path), keyfile=str(key_path))
    return ctx


class RelayE2E:
    """AES-256-GCM envelope encryption so the relay sees only ciphertext."""

    def __init__(self, key_hex: str):
        raw = bytes.fromhex(key_hex.strip())
        if len(raw) != 32:
            raise ValueError("e2e_key must be 32 bytes (64 hex chars)")
        self._aes = AESGCM(raw)

    def encrypt_text(self, plaintext: str) -> str:
        nonce = secrets.token_bytes(12)
        ct = self._aes.encrypt(nonce, plaintext.encode("utf-8"), _E2E_AAD)
        return json.dumps({
            "type": "e2e",
            "n": base64.b64encode(nonce).decode("ascii"),
            "d": base64.b64encode(ct).decode("ascii"),
        })

    def decrypt_text(self, obj: dict) -> str:
        nonce = base64.b64decode(obj["n"])
        ct = base64.b64decode(obj["d"])
        return self._aes.decrypt(nonce, ct, _E2E_AAD).decode("utf-8")

    def encrypt_binary(self, payload: bytes) -> bytes:
        nonce = secrets.token_bytes(12)
        ct = self._aes.encrypt(nonce, payload, _E2E_AAD)
        return E2E_MAGIC + nonce + ct

    def decrypt_binary(self, frame: bytes) -> bytes:
        if not frame.startswith(E2E_MAGIC) or len(frame) < len(E2E_MAGIC) + 12 + 16:
            raise ValueError("Not an encrypted binary frame")
        nonce = frame[len(E2E_MAGIC):len(E2E_MAGIC) + 12]
        ct = frame[len(E2E_MAGIC) + 12:]
        return self._aes.decrypt(nonce, ct, _E2E_AAD)


# --- Minimal Pure-Python QR Code Encoder (Byte Mode, ECC-L, Versions 1..10) ---
# Exact (group1_blocks, group1_data, group2_blocks, group2_data, ec_per_block, align_centers)
_QR_SPEC_L = {
    1:  (1, 19,  0, 0,  7, ()),
    2:  (1, 34,  0, 0, 10, (6, 18)),
    3:  (1, 55,  0, 0, 15, (6, 22)),
    4:  (1, 80,  0, 0, 20, (6, 26)),
    5:  (1, 108, 0, 0, 26, (6, 30)),
    6:  (2, 68,  0, 0, 18, (6, 34)),
    7:  (2, 78,  0, 0, 20, (6, 22, 38)),
    8:  (2, 97,  0, 0, 24, (6, 24, 42)),
    9:  (2, 116, 0, 0, 30, (6, 26, 46)),
    10: (2, 68,  2, 69, 18, (6, 28, 50)),
}

_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_gen(degree: int) -> list[int]:
    g = [1]
    for i in range(degree):
        ng = [0] * (len(g) + 1)
        alpha = _GF_EXP[i]
        for j, coef in enumerate(g):
            ng[j] ^= coef
            ng[j + 1] ^= _gf_mul(coef, alpha)
        g = ng
    return g


def _rs_encode(data: list[int], ec_len: int) -> list[int]:
    gen = _rs_gen(ec_len)
    buf = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data):]


def _bch_format(data5: int) -> int:
    # 5-bit format info: (ec_level_L=01 << 3) | mask_id
    d = data5 << 10
    gen = 0x537
    for bit in range(14, 9, -1):
        if (d >> bit) & 1:
            d ^= gen << (bit - 10)
    return ((data5 << 10) | d) ^ 0x5412


def _bch_version(ver: int) -> int:
    d = ver << 12
    gen = 0x1F25
    for bit in range(17, 11, -1):
        if (d >> bit) & 1:
            d ^= gen << (bit - 12)
    return (ver << 12) | d


def encode_qr_matrix(text: str) -> list[list[bool]] | None:
    """Encodes UTF-8 text as a QR Code matrix (Byte mode, ECC Level L, Versions 1..10)."""
    payload = text.encode("utf-8")
    ver = None
    for v, (g1b, g1d, g2b, g2d, ec_len, _) in _QR_SPEC_L.items():
        cap = g1b * g1d + g2b * g2d
        header_bits = 4 + (8 if v <= 9 else 16)
        if header_bits + len(payload) * 8 <= cap * 8:
            ver = v
            break
    if ver is None:
        return None

    g1b, g1d, g2b, g2d, ec_len, align = _QR_SPEC_L[ver]
    cap = g1b * g1d + g2b * g2d

    bits: list[int] = []

    def push(val: int, width: int):
        for sh in range(width - 1, -1, -1):
            bits.append((val >> sh) & 1)

    push(0b0100, 4)  # Byte mode
    push(len(payload), 8 if ver <= 9 else 16)
    for b in payload:
        push(b, 8)
    term = min(4, cap * 8 - len(bits))
    push(0, term)
    while len(bits) % 8 != 0:
        bits.append(0)
    data_cw = [sum(bits[i + j] << (7 - j) for j in range(8)) for i in range(0, len(bits), 8)]
    pad_idx = 0
    while len(data_cw) < cap:
        data_cw.append(0xEC if pad_idx % 2 == 0 else 0x11)
        pad_idx += 1

    blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    pos = 0
    for count, length in ((g1b, g1d), (g2b, g2d)):
        for _ in range(count):
            blk = data_cw[pos:pos + length]
            pos += length
            blocks.append(blk)
            ec_blocks.append(_rs_encode(blk, ec_len))

    final_cw: list[int] = []
    max_data = max(len(b) for b in blocks)
    for i in range(max_data):
        for b in blocks:
            if i < len(b):
                final_cw.append(b[i])
    for i in range(ec_len):
        for eb in ec_blocks:
            final_cw.append(eb[i])

    size = 17 + 4 * ver
    rem_bits = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0, 9: 0, 10: 0}[ver]
    stream: list[int] = []
    for cw in final_cw:
        for sh in range(7, -1, -1):
            stream.append((cw >> sh) & 1)
    stream.extend([0] * rem_bits)

    grid: list[list[int | None]] = [[None] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def set_fn(r: int, c: int, dark: bool):
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = 1 if dark else 0
            func[r][c] = True

    def place_finder(r0: int, c0: int):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = r0 + dr, c0 + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if dr in (-1, 7) or dc in (-1, 7):
                    set_fn(r, c, False)
                elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    set_fn(r, c, True)
                else:
                    set_fn(r, c, False)

    place_finder(0, 0)
    place_finder(0, size - 7)
    place_finder(size - 7, 0)

    # Alignment patterns
    for ar in align:
        for ac in align:
            if func[ar][ac]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    dark = max(abs(dr), abs(dc)) in (0, 2)
                    set_fn(ar + dr, ac + dc, dark)

    # Timing patterns
    for i in range(8, size - 8):
        dark = (i % 2 == 0)
        if not func[6][i]:
            set_fn(6, i, dark)
        if not func[i][6]:
            set_fn(i, 6, dark)

    # Dark module + reserve format areas
    set_fn(4 * ver + 9, 8, True)
    for i in range(9):
        if i != 6:
            func[8][i] = True
            func[i][8] = True
    for i in range(8):
        func[8][size - 1 - i] = True
        func[size - 1 - i][8] = True

    if ver >= 7:
        vinfo = _bch_version(ver)
        for i in range(18):
            bit = bool((vinfo >> i) & 1)
            r, c = i // 3, size - 11 + (i % 3)
            set_fn(r, c, bit)
            set_fn(c, r, bit)

    # Data zigzag
    bit_idx = 0
    col = size - 1
    up = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if up else range(size)
        for r in rows:
            for dc in (0, -1):
                c = col + dc
                if not func[r][c]:
                    grid[r][c] = stream[bit_idx] if bit_idx < len(stream) else 0
                    bit_idx += 1
        col -= 2
        up = not up

    def mask_fn(mid: int, r: int, c: int) -> bool:
        if mid == 0:
            return (r + c) % 2 == 0
        if mid == 1:
            return r % 2 == 0
        if mid == 2:
            return c % 3 == 0
        if mid == 3:
            return (r + c) % 3 == 0
        if mid == 4:
            return (r // 2 + c // 3) % 2 == 0
        if mid == 5:
            return ((r * c) % 2 + (r * c) % 3) == 0
        if mid == 6:
            return ((r * c) % 2 + (r * c) % 3) % 2 == 0
        return ((r + c) % 2 + (r * c) % 3) % 2 == 0

    def apply_mask_and_score(mid: int) -> tuple[int, list[list[bool]]]:
        m = [[False] * size for _ in range(size)]
        for r in range(size):
            for c in range(size):
                val = bool(grid[r][c])
                if not func[r][c] and mask_fn(mid, r, c):
                    val = not val
                m[r][c] = val
        fmt = _bch_format((0b01 << 3) | mid)
        # ISO 18004 Fig 25: c_coords/r_coords run from bit 14 (MSB) down to bit 0 (LSB)
        c_coords = [(8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
                    (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8)]
        r_coords = [(size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8), (size - 5, 8), (size - 6, 8), (size - 7, 8),
                    (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5), (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1)]
        for i in range(15):
            bit = bool((fmt >> (14 - i)) & 1)
            rr, cc = r_coords[i]
            m[rr][cc] = bit
            rr2, cc2 = c_coords[i]
            m[rr2][cc2] = bit

        # Penalty score (N1 runs)
        score = 0
        for r in range(size):
            run = 1
            for c in range(1, size):
                if m[r][c] == m[r][c - 1]:
                    run += 1
                    if run == 5:
                        score += 3
                    elif run > 5:
                        score += 1
                else:
                    run = 1
        for c in range(size):
            run = 1
            for r in range(1, size):
                if m[r][c] == m[r - 1][c]:
                    run += 1
                    if run == 5:
                        score += 3
                    elif run > 5:
                        score += 1
                else:
                    run = 1
        dark_cnt = sum(1 for r in range(size) for c in range(size) if m[r][c])
        pct = abs(dark_cnt * 100 // (size * size) - 50) // 5
        score += pct * 10
        return score, m

    best_score, best_mat = min((apply_mask_and_score(m) for m in range(8)), key=lambda t: t[0])
    return best_mat


def make_qr_image(text: str, box_size: int = 6, border: int = 3) -> Image.Image | None:
    mat = encode_qr_matrix(text)
    if mat is None:
        return None
    n = len(mat)
    img_size = (n + 2 * border) * box_size
    img = Image.new("RGB", (img_size, img_size), "white")
    px = img.load()
    for r in range(n):
        for c in range(n):
            if mat[r][c]:
                y0 = (r + border) * box_size
                x0 = (c + border) * box_size
                for dy in range(box_size):
                    for dx in range(box_size):
                        px[x0 + dx, y0 + dy] = (0, 0, 0)
    return img
