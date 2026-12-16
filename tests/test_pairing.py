import re
import unittest

from mic_bridge.pairing import ALPHABET, CODE_LEN, MAX_CODES, PairingStore, normalize_code


class TestPairing(unittest.TestCase):
    def test_create_format_and_single_use(self):
        store = PairingStore()
        code, exp = store.create(ttl=120, now=1000)
        self.assertRegex(code, r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
        self.assertEqual(exp, 1120)
        raw = code.replace("-", "")
        self.assertEqual(len(raw), CODE_LEN)
        self.assertTrue(all(ch in ALPHABET for ch in raw))
        self.assertTrue(store.consume(code, now=1001))
        self.assertFalse(store.consume(code, now=1001))

    def test_normalize_and_case_insensitive(self):
        self.assertEqual(normalize_code(" abcd-efgh "), "ABCDEFGH")
        self.assertEqual(normalize_code(None), "")
        store = PairingStore()
        code, _ = store.create(ttl=120, now=1000)
        messy = " " + code.replace("-", "").lower() + " "
        self.assertTrue(store.consume(messy, now=1001))
        self.assertFalse(store.consume(messy, now=1001))

    def test_expiry(self):
        store = PairingStore()
        code, exp = store.create(ttl=30, now=1000)
        self.assertFalse(store.consume(code, now=exp))
        code2, _ = store.create(ttl=30, now=2000)
        self.assertTrue(store.consume(code2, now=2029))
        self.assertFalse(store.consume(code2, now=2031))
        self.assertFalse(store.consume("nope", now=2000))

    def test_status_attach_and_cancel(self):
        store = PairingStore()
        code, exp = store.create(ttl=120, now=1000)
        self.assertEqual(store.status(code, now=1001), {"status": "pending", "device_id": None})
        self.assertTrue(store.consume(code, now=1002))
        store.attach_device(code, "dev1")
        self.assertEqual(store.status(code, now=1003), {"status": "used", "device_id": "dev1"})
        self.assertFalse(store.consume(code, now=1003))
        code2, _ = store.create(ttl=120, now=1000)
        self.assertEqual(store.status(code2, now=1121)["status"], "expired")
        code3, _ = store.create(ttl=120, now=1000)
        self.assertTrue(store.cancel(code3))
        self.assertEqual(store.status(code3, now=1001)["status"], "unknown")
        self.assertFalse(store.cancel(code3))

    def test_max_codes_evicts_oldest(self):
        store = PairingStore()
        codes = []
        for i in range(MAX_CODES + 5):
            code, _ = store.create(ttl=600, now=1000 + i)
            codes.append(code)
        with store._lock:
            self.assertEqual(len(store._codes), MAX_CODES)
        self.assertFalse(store.consume(codes[0], now=1000 + MAX_CODES + 10))
        self.assertTrue(store.consume(codes[-1], now=1000 + MAX_CODES + 10))
        self.assertTrue(re.match(r"^[A-Z2-9]{4}-[A-Z2-9]{4}$", codes[-1]))


if __name__ == "__main__":
    unittest.main()
