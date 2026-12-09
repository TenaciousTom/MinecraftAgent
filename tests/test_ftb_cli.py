import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from minecraft_agent.agent import main


class FtbUpdateCliTests(unittest.TestCase):
    def test_discovery_cli_prints_official_release_preview_without_adapter(self):
        output = io.StringIO()
        with patch(
            "minecraft_agent.agent.discover_ftb_evolution2_versions",
            return_value={
                "success": True,
                "latest_stable": {"version": "1.12.0", "version_id": 100663},
            },
        ), patch("minecraft_agent.agent.PowerShellAdapter") as adapter, patch(
            "sys.stdout", output
        ):
            result = main(["--discover-ftb-updates"])

        self.assertEqual(result, 0)
        self.assertEqual(
            json.loads(output.getvalue())["latest_stable"],
            {"version": "1.12.0", "version_id": 100663},
        )
        adapter.assert_not_called()

    def test_staging_cli_requires_opt_in_and_explicit_version_pair(self):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            audit_path = str(Path(directory) / "actions.jsonl")
            with patch.dict(
                "os.environ",
                {
                    "MINECRAFT_ALLOWED_ACTIONS": "",
                    "MINECRAFT_ACTION_AUDIT_PATH": audit_path,
                    "MINECRAFT_UPDATE_STAGING_ROOT": str(
                        Path(directory) / "staging"
                    ),
                },
            ), patch("minecraft_agent.ftb._read_releases") as read_releases, patch(
                "sys.stdout", output
            ):
                result = main(["--stage-ftb-update", "1.12.0", "100663"])

        self.assertEqual(result, 1)
        self.assertIn("disabled", json.loads(output.getvalue())["error"])
        read_releases.assert_not_called()

    def test_opted_in_cli_stages_only_the_explicit_version(self):
        output = io.StringIO()
        with tempfile.TemporaryDirectory() as directory:
            audit_path = str(Path(directory) / "actions.jsonl")
            with patch.dict(
                "os.environ",
                {
                    "MINECRAFT_ALLOWED_ACTIONS": "stage_ftb_evolution2_update",
                    "MINECRAFT_ACTION_AUDIT_PATH": audit_path,
                    "MINECRAFT_UPDATE_STAGING_ROOT": str(
                        Path(directory) / "staging"
                    ),
                },
            ), patch(
                "minecraft_agent.ftb.stage_ftb_evolution2_update",
                return_value={
                    "success": True,
                    "state": "staged_only",
                    "version": "1.12.0",
                    "version_id": 100663,
                    "installer_executed": False,
                    "live_server_modified": False,
                },
            ) as stage, patch("minecraft_agent.agent.PowerShellAdapter") as adapter, patch(
                "sys.stdout", output
            ):
                result = main(["--stage-ftb-update", "1.12.0", "100663"])

        self.assertEqual(result, 0)
        stage.assert_called_once_with("1.12.0", 100663)
        response = json.loads(output.getvalue())
        self.assertEqual(response["state"], "staged_only")
        self.assertFalse(response["installer_executed"])
        self.assertFalse(response["live_server_modified"])
        adapter.assert_not_called()

    def test_deploy_cli_routes_to_direct_confirmation_workflow(self):
        output = io.StringIO()
        with patch(
            "minecraft_agent.agent.deploy_ftb_evolution2_update",
            return_value={"success": False, "cancelled": True},
        ) as deploy, patch("minecraft_agent.agent.PowerShellAdapter") as adapter, patch(
            "sys.stdout", output
        ):
            result = main(["--deploy-ftb-update", "1.12.0", "100663"])

        self.assertEqual(result, 1)
        deploy.assert_called_once_with("1.12.0", 100663)
        self.assertFalse(json.loads(output.getvalue())["success"])
        adapter.assert_not_called()


if __name__ == "__main__":
    unittest.main()
