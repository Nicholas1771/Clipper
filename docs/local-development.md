# Local development

Use Windows PowerShell from the repository root. Create a virtual environment and install only the dependencies for the application being changed:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r clipper-scheduler\requirements.txt
```

Unit tests mock the database. Run each app's suite separately, because some test files share module names:

```powershell
$env:PYTHONPATH = "airflow;clipper-common\src;clipper-scheduler\src;clipper-sourcer\src;clipper-ai\src;clipper-editor\src;clipper-publisher\src;clipper-dashboard\src"
$env:CLIPPER_STATE_DB = "nonexistent_test_db"
.\.venv\Scripts\python.exe -m unittest discover -s clipper-common\tests -v
```

Always set `CLIPPER_STATE_DB` when running tests on the production host, or a test that misses a mock can reach production data.

PostgreSQL integration tests are skipped unless `CLIPPER_TEST_DATABASE` names a disposable database (and `CLIPPER_STATE_DB` matches it) with the `airflow/sql` migrations applied. Each test file states the database name it requires. Connect with the standard `PGHOST`, `PGPORT`, `PGUSER`, and `PGPASSWORD` variables.

Never put production credentials in test fixtures.
