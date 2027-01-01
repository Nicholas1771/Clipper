from pathlib import Path
import unittest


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
        self.assertIn("clipper.error_event", dashboard)
        self.assertIn("DROP VIEW IF EXISTS clipper.ai_costs", dashboard)
        grant = dashboard[dashboard.index("GRANT SELECT ("):dashboard.index(
            ") ON clipper.account_creator_flow TO clipperweb",
        )]
        self.assertNotIn("alert_cc_emails", grant)

    def test_migration_precedes_dashboard_grants(self):
        files = sorted((ROOT / "airflow/sql").glob("*.sql"))
        names = [item.name for item in files]
        self.assertLess(names.index("012_flow_configuration.sql"), names.index("022_dashboard.sql"))


if __name__ == "__main__":
    unittest.main()
