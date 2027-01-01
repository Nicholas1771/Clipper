from pathlib import Path
import unittest
import sync_airflow_errors


ROOT = Path(__file__).resolve().parents[2]


class FlowConfigurationMigrationTests(unittest.TestCase):
    def test_fresh_and_existing_schema_use_flow_owned_settings(self):
        registry = (ROOT / "airflow/sql/001_account_registry.sql").read_text()
        migration = (ROOT / "airflow/sql/012_flow_configuration.sql").read_text()
        dashboard = (ROOT / "airflow/sql/022_dashboard.sql").read_text()

        self.assertIn("instagram_min_posts_per_day", registry)
        self.assertIn("youtube_source_mode", registry)
        self.assertIn("alert_cc_emails", registry)
        for old_column in (
            "platform_start_date", "instagram_start_date", "youtube_start_date",
            "source_youtube_from_instagram_ranked",
        ):
            self.assertIn(f"DROP COLUMN IF EXISTS {old_column}", migration)
        named = (ROOT / "airflow/sql/013_named_flows.sql").read_text()
        self.assertIn("PRIMARY KEY (account_id, flow_name)", named)
        self.assertIn("AND contype = 'p'", named)
        self.assertNotIn(
            "DROP CONSTRAINT account_creator_flow_pkey",
            named,
        )
        self.assertIn("ALTER TABLE clipper.clip ADD COLUMN IF NOT EXISTS flow_name", named)
        self.assertIn("generate_caption_ai", named)
        self.assertIn("DROP COLUMN IF EXISTS r2_account_id", named)
        self.assertIn("clipper.error_event", dashboard)
        self.assertIn("DROP VIEW IF EXISTS clipper.ai_costs", dashboard)
        grant = dashboard[dashboard.index("GRANT SELECT ("):dashboard.index(
            ") ON clipper.account_creator_flow TO clipperweb",
        )]
        self.assertNotIn("alert_cc_emails", grant)

    def test_airflow_log_parser_preserves_scheduler_failure(self):
        text = """INFO\nERROR - Task failed with exception\nTraceback\nRuntimeError: permission denied for plan"""
        self.assertEqual(
            "RuntimeError: permission denied for plan",
            sync_airflow_errors._failure(text),
        )
        self.assertEqual(
            "psycopg2.errors.InsufficientPrivilege: permission denied for account_creator_flow",
            sync_airflow_errors._failure(
                "Task failed with exception\n"
                "psycopg2.errors.InsufficientPrivilege: permission denied for account_creator_flow"
            ),
        )
        self.assertEqual(
            ("schedule", ("sample", None, "instagram")),
            (
                sync_airflow_errors._category("clipper_scheduler", "generate_plan__sample__instagram"),
                sync_airflow_errors._identity("generate_plan__sample__instagram"),
            ),
        )
        mapped = sync_airflow_errors.PATH_RE.search(
            "/logs/dag_id=clipper_scheduler/run_id=scheduled/task_id=trigger_clip__sample__instagram/"
            "map_index=4/attempt=1.log"
        )
        self.assertIsNotNone(mapped)

    def test_migration_precedes_dashboard_grants(self):
        files = sorted((ROOT / "airflow/sql").glob("*.sql"))
        names = [item.name for item in files]
        self.assertLess(names.index("012_flow_configuration.sql"), names.index("022_dashboard.sql"))


if __name__ == "__main__":
    unittest.main()
