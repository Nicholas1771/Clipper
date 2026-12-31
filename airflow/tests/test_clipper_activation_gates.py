from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
for path in (ROOT / "airflow", ROOT / "clipper-common" / "src", ROOT / "clipper-scheduler" / "src"):
    sys.path.insert(0, str(path))
import clipper_state


class ActivationGateTests(unittest.TestCase):
    def test_missing_activation_schema_fails_explicitly(self):
        connection = MagicMock()
        cursor = connection.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = (None,)
        with patch.object(clipper_state, "connect_state_db", return_value=connection):
            with self.assertRaisesRegex(RuntimeError, "account schema is missing"):
                clipper_state.platform_workflows_active("sample", datetime.now(timezone.utc).date())
        self.assertEqual(1, cursor.execute.call_count)

if __name__ == "__main__":
    unittest.main()
