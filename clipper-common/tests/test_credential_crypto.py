import unittest
from unittest.mock import patch

from common import credential_crypto


class CredentialCryptoTests(unittest.TestCase):
    def test_round_trip_is_authenticated_to_account_and_column(self):
        with patch.object(credential_crypto, "_key", b"k" * 32):
            first = credential_crypto.encrypt_token("sample", "instagram_access_token", "secret")
            second = credential_crypto.encrypt_token("sample", "instagram_access_token", "secret")
            self.assertTrue(first.startswith("v1:"))
            self.assertNotEqual(first, second)
            self.assertEqual("secret", credential_crypto.decrypt_token(
                "sample", "instagram_access_token", first,
            ))
            with self.assertRaisesRegex(RuntimeError, "Could not decrypt"):
                credential_crypto.decrypt_token("other", "instagram_access_token", first)
            with self.assertRaisesRegex(RuntimeError, "Could not decrypt"):
                credential_crypto.decrypt_token("sample", "youtube_refresh_token", first)
            with self.assertRaisesRegex(RuntimeError, "not stored as encrypted"):
                credential_crypto.decrypt_token("sample", "instagram_access_token", "plaintext")


if __name__ == "__main__":
    unittest.main()
