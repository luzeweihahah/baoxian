from pathlib import Path
import stat
import tempfile
import unittest

from baoxian_api.hermes_isolated_profile import (
    FORBIDDEN_BACKEND_ENV_PREFIXES,
    build_isolated_hermes_env,
    render_isolated_config_yaml,
    sync_managed_profile,
)


REPO_NEW = Path(__file__).resolve().parents[3]
SOUL_TEMPLATE = REPO_NEW / "config" / "hermes-insurance" / "SOUL.md"
PLAYBOOK_DIR = REPO_NEW / "config" / "hermes-insurance" / "skills" / "insurance-response-playbook"


class HermesIsolatedProfileTests(unittest.TestCase):
    def test_isolated_env_strips_all_backend_credentials_and_plugin_flags(self):
        dirty_env = {
            "PATH": "C:/Windows/System32",
            "DATABASE_URL": "mysql://secret",
            "CRAWL_DATABASE_URL": "mysql://secret-crawl",
            "MINIO_ACCESS_KEY": "minio-key",
            "MINIO_SECRET_KEY": "minio-secret",
            "REDIS_URL": "redis://secret",
            "INSURANCE_IDENTITY_DB": "C:/secret/creds.sqlite3",
            "BAOXIAN_ENABLE_INSURANCE_GATEWAY_PLUGIN": "1",
        }
        clean = build_isolated_hermes_env(
            dirty_env,
            hermes_home=Path("C:/isolated/home"),
            api_host="127.0.0.1",
            api_port=8642,
            api_key="gw-key-123",
        )
        for key in clean:
            self.assertFalse(
                any(key == p or key.startswith(p) for p in FORBIDDEN_BACKEND_ENV_PREFIXES),
                f"Forbidden backend env leaked: {key}",
            )
        self.assertNotIn("BAOXIAN_ENABLE_INSURANCE_GATEWAY_PLUGIN", clean)
        self.assertEqual(clean["API_SERVER_HOST"], "127.0.0.1")
        self.assertEqual(clean["API_SERVER_PORT"], "8642")

    def test_config_enables_only_mcp_and_disables_write_skills_and_plugins(self):
        cfg = render_isolated_config_yaml(
            python_executable="python",
            mcp_base_url="http://127.0.0.1:3001",
            mcp_client_token="bx_cli_test_token",
        )
        self.assertIn("baoxian_api.insurance_mcp", cfg)
        self.assertIn("api_server: ['mcp-baoxian']", cfg)
        self.assertNotIn("baoxian-insurance", cfg)
        self.assertNotIn("skill_manage", cfg)
        self.assertIn("memory_enabled: false", cfg)
        self.assertIn("user_profile_enabled: false", cfg)

    def test_sync_managed_profile_updates_soul_backs_up_drift_and_sets_readonly_playbook(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            # First sync installs managed SOUL.md and read-only playbook
            r1 = sync_managed_profile(home, soul_template=SOUL_TEMPLATE, playbook_dir=PLAYBOOK_DIR)
            self.assertTrue(r1["soul_changed"])
            self.assertTrue(r1["needs_prompt_refresh"])
            self.assertFalse(r1["drift_backup"])
            self.assertTrue((home / "SOUL.md").exists())
            playbook_skill = home / "managed-playbooks" / "insurance-response-playbook" / "SKILL.md"
            self.assertTrue(playbook_skill.exists())
            self.assertFalse(bool(playbook_skill.stat().st_mode & stat.S_IWRITE))

            # Second identical sync is a no-op
            r2 = sync_managed_profile(home, soul_template=SOUL_TEMPLATE, playbook_dir=PLAYBOOK_DIR)
            self.assertFalse(r2["soul_changed"])
            self.assertFalse(r2["needs_prompt_refresh"])

            # Manual drift on SOUL.md is backed up before managed overwrite
            (home / "SOUL.md").write_text("# Custom drifted soul\n", encoding="utf-8")
            r3 = sync_managed_profile(home, soul_template=SOUL_TEMPLATE, playbook_dir=PLAYBOOK_DIR)
            self.assertTrue(r3["soul_changed"])
            self.assertTrue(r3["needs_prompt_refresh"])
            self.assertIsNotNone(r3["drift_backup"])
            self.assertTrue(Path(r3["drift_backup"]).exists())
            self.assertEqual((home / "SOUL.md").read_text(encoding="utf-8"), SOUL_TEMPLATE.read_text(encoding="utf-8"))

            # Make readonly files writable before TemporaryDirectory cleanup on Windows
            for p in (home / "managed-playbooks").rglob("*"):
                if p.is_file():
                    p.chmod(stat.S_IWRITE | stat.S_IREAD)


if __name__ == "__main__":
    unittest.main()
