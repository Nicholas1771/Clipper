# Local development

Use Windows PowerShell from the repository root. Create a virtual environment and install only the dependencies for the application being changed:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r clipper-scheduler\requirements.txt
```

## Repository layout

| Path | Contents |
|---|---|
| `airflow/` | DAGs, orchestration scripts, SQL migrations, host scripts and wrappers |
| `clipper-common/` | Configuration, database stores, alerts and shared helpers |
| `clipper-scheduler/`, `-sourcer/`, `-ai/`, `-editor/`, `-publisher/` | [Pipeline](PIPELINE.md) stages |
| `clipper-editor/overlays/`, `captions/` | Branding and caption assets |
| `clipper-dashboard/` | [Dashboard](DASHBOARD.md) |
| `docs/` | Documentation; `index.md` and `privacy.md` are published |

Documentation files are named in capitals with `_` between words, except `index.md` and `privacy.md`.

## Tests

Unit tests mock the database and AWS. Run each app's suite separately, because some test files share module names:

```powershell
$env:PYTHONPATH = "airflow;clipper-common\src;clipper-scheduler\src;clipper-sourcer\src;clipper-ai\src;clipper-editor\src;clipper-publisher\src;clipper-dashboard\src"
$env:CLIPPER_STATE_DB = "nonexistent_test_db"
.\.venv\Scripts\python.exe -m unittest discover -s clipper-common\tests -v
```

Always set `CLIPPER_STATE_DB` when running tests on the production host, or a test that misses a mock can reach production data.

PostgreSQL integration tests are skipped unless `CLIPPER_TEST_DATABASE` names a disposable database (and `CLIPPER_STATE_DB` matches it) with the `airflow/sql` migrations applied. Names are `clipper_<area>_test_<32 hex characters>`, where area is `registry`, `platform`, `publisher`, `sourcer` or `reporting`. Connect with the standard `PGHOST`, `PGPORT`, `PGUSER`, and `PGPASSWORD` variables.

Tests that need Airflow are skipped on Windows. Run them on the host with the Airflow environment as user `airflow`, with `PYTHONPATH` set to `airflow:clipper-common/src`.

Never put production credentials in test fixtures.
