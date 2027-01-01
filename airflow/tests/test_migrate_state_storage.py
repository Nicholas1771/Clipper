from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "airflow", ROOT / "clipper-common" / "src"):
    sys.path.insert(0, str(path))

import migrate_state_storage


class MigrateStateStorageTests(unittest.TestCase):
    def test_encrypts_legacy_tokens_and_retains_existing_account_values(self):
        cursor = MagicMock()
        cursor.fetchone.return_value = ("clipper.credential_state",)
        cursor.fetchall.return_value = [
            ("sample", "instagram-token", "bearer", None, None, None, None,
             "youtube-token", None)
        ]

        with patch.object(
            migrate_state_storage,
            "encrypt_token",
            side_effect=["encrypted-instagram", "encrypted-youtube"],
        ) as encrypt:
            migrate_state_storage.migrate_credentials(cursor)

        encrypt.assert_any_call("sample", "instagram_access_token", "instagram-token")
        encrypt.assert_any_call("sample", "youtube_refresh_token", "youtube-token")
        update = [
            call for call in cursor.execute.call_args_list
            if call.args[0].startswith("UPDATE clipper.account")
        ][0]
        self.assertIn("COALESCE(instagram_access_token, %s)", update.args[0])
        self.assertEqual(
            (
                "encrypted-instagram", "bearer", None, None, None, None,
                "encrypted-youtube", None, "sample",
            ),
            update.args[1],
        )
        self.assertFalse(any(
            call.args[0].startswith("DROP TABLE")
            for call in cursor.execute.call_args_list
        ))

    def test_missing_legacy_table_is_a_noop(self):
        cursor = MagicMock()
        cursor.fetchone.return_value = (None,)

        migrate_state_storage.migrate_credentials(cursor)

        self.assertEqual(1, cursor.execute.call_count)


if __name__ == "__main__":
    unittest.main()
