import io
import struct
import unittest

from mic_bridge.websocket import MAX_FRAME_SIZE, ws_accept, ws_read_frame, ws_send


def client_frame(opcode, payload, mask=b"\x01\x02\x03\x04", fin=True):
    n = len(payload)
    first = (0x80 if fin else 0) | opcode
    if n < 126:
        head = bytes([first, 0x80 | n])
    elif n < 65536:
        head = bytes([first, 0x80 | 126]) + struct.pack("!H", n)
    else:
        head = bytes([first, 0x80 | 127]) + struct.pack("!Q", n)
    masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return head + mask + masked


class TestWebsocket(unittest.TestCase):
    def test_accept_known_vector(self):
        self.assertEqual(ws_accept("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_read_frame_masked_small(self):
        frame = client_frame(0x2, b"hello")
        self.assertEqual(ws_read_frame(io.BytesIO(frame)), (0x2, b"hello"))

    def test_read_frame_masked_extended_len(self):
        payload = b"x" * 1000
        frame = client_frame(0x2, payload)
        opcode, got = ws_read_frame(io.BytesIO(frame))
        self.assertEqual(opcode, 0x2)
        self.assertEqual(got, payload)

    def test_read_frame_unmasked(self):
        payload = b"abc"
        frame = bytes([0x81, len(payload)]) + payload
        self.assertEqual(ws_read_frame(io.BytesIO(frame)), (0x1, payload))

    def test_read_frame_eof_and_bad(self):
        self.assertIsNone(ws_read_frame(io.BytesIO(b"")))
        self.assertIsNone(ws_read_frame(io.BytesIO(b"\x82")))
        self.assertIsNone(ws_read_frame(io.BytesIO(client_frame(0x2, b"abc", fin=False))))
        huge = bytes([0x82, 0x80 | 127]) + struct.pack("!Q", MAX_FRAME_SIZE + 1)
        self.assertIsNone(ws_read_frame(io.BytesIO(huge)))
        truncated = client_frame(0x2, b"abcdef")[:5]
        self.assertIsNone(ws_read_frame(io.BytesIO(truncated)))

    def test_send_lengths(self):
        for payload, expected_header in [
            (b"", bytes([0x81, 0])),
            (b"abc", bytes([0x81, 3])),
            (b"x" * 200, bytes([0x81, 126]) + struct.pack("!H", 200)),
            (b"x" * 70000, bytes([0x81, 127]) + struct.pack("!Q", 70000)),
        ]:
            out = io.BytesIO()
            ws_send(out, 0x1, payload)
            self.assertEqual(out.getvalue(), expected_header + payload)


if __name__ == "__main__":
    unittest.main()
