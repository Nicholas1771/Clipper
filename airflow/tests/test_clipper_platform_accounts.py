from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import clipper_platform_accounts


class PlatformAccountRegistryTests(unittest.TestCase):
    def test_reads_fresh_registry_on_each_call(self):
        with patch.object(clipper_platform_accounts, "active_accounts", side_effect=[["account-a"], ["account-a", "account-b"]]):
            self.assertEqual(("account-a",), clipper_platform_accounts.load_platform_accounts())
            self.assertEqual(("account-a", "account-b"), clipper_platform_accounts.load_platform_accounts())

    def test_registry_failures_are_not_silently_ignored(self):
        with patch.object(clipper_platform_accounts, "active_accounts", side_effect=RuntimeError("registry unavailable")):
            with self.assertRaisesRegex(RuntimeError, "registry unavailable"):
                clipper_platform_accounts.load_platform_accounts()


if __name__ == "__main__":
    unittest.main()
