import base64
import hashlib
import struct

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_FRAME_SIZE = 1024 * 1024


def ws_accept(key):
    digest = hashlib.sha1((key + WS_GUID).encode()).digest()
    return base64.b64encode(digest).decode()


def _read_exact(rfile, n):
    chunks = []
    remaining = n
    while remaining > 0:
        chunk = rfile.read(remaining)
        if not chunk:
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def ws_read_frame(rfile):
    """Return (opcode, payload) for one client frame, or None on EOF/error."""
    head = _read_exact(rfile, 2)
    if head is None:
        return None
    b0, b1 = head
    fin = bool(b0 & 0x80)
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    if not fin:
        return None
    if length == 126:
        raw = _read_exact(rfile, 2)
        if raw is None:
            return None
        length = struct.unpack("!H", raw)[0]
    elif length == 127:
        raw = _read_exact(rfile, 8)
        if raw is None:
            return None
        length = struct.unpack("!Q", raw)[0]
    if length > MAX_FRAME_SIZE:
        return None
    if masked:
        mask = _read_exact(rfile, 4)
        if mask is None:
            return None
    else:
        mask = b""
    if length:
        payload = _read_exact(rfile, length)
        if payload is None:
            return None
    else:
        payload = b""
    if masked:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return opcode, payload


def ws_send(wfile, opcode, payload=b""):
    header = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header += struct.pack("!H", n)
    else:
        header.append(127)
        header += struct.pack("!Q", n)
    wfile.write(bytes(header) + payload)
    wfile.flush()
