import unittest

from mic_bridge.auth import issue_session, session_device, verify_session


class TestAuth(unittest.TestCase):
    def test_session_roundtrip_and_expiry(self):
        token = "secret-token"
        value = issue_session(token, ttl=100, now=1000)
        self.assertTrue(verify_session(token, value, now=1050))
        self.assertTrue(verify_session(token, value, now=1100))
        self.assertFalse(verify_session(token, value, now=1101))

    def test_session_rejects_tamper_and_other_token(self):
        value = issue_session("secret-token", "dev123", ttl=100, now=1000)
        self.assertFalse(verify_session("other-token", value, now=1050))
        self.assertEqual(session_device("secret-token", value, now=1050), "dev123")
        device, exp, sig = value.split(".", 2)
        tampered_sig = ("0" if sig[0] != "0" else "1") + sig[1:]
        self.assertFalse(verify_session("secret-token", f"{device}.{exp}.{tampered_sig}", now=1050))
        self.assertFalse(verify_session("secret-token", f"other.{exp}.{sig}", now=1050))
        self.assertFalse(verify_session("secret-token", f"{device}.{exp}0.{sig}", now=1050))
        self.assertFalse(verify_session("secret-token", "nonsense", now=1050))
        self.assertFalse(verify_session("secret-token", "", now=1050))
        self.assertFalse(verify_session("secret-token", None, now=1050))


if __name__ == "__main__":
    unittest.main()
