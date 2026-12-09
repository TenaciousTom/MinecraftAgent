import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from minecraft_agent.adapter import ADAPTER_PATH, PowerShellAdapter
from minecraft_agent.agent import main
from minecraft_agent.resources import resource_path, resource_root


class RuntimeResourceTests(unittest.TestCase):
    def test_source_resource_root_contains_adapter_and_knowledge(self):
        root = resource_root()

        self.assertTrue((root / "minecraft_agent" / "server_adapter.ps1").is_file())
        self.assertTrue((root / "minecraft_agent" / "rcon.psm1").is_file())
        self.assertTrue((root / "minecraft_agent" / "ftb_deploy_remote.sh").is_file())
        self.assertTrue((root / "knowledge" / "troubleshooting_reference.md").is_file())
        self.assertEqual(ADAPTER_PATH, root / "minecraft_agent" / "server_adapter.ps1")

    def test_frozen_resources_resolve_under_pyinstaller_extraction_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            adapter = root / "minecraft_agent" / "server_adapter.ps1"
            remote_transaction = root / "minecraft_agent" / "ftb_deploy_remote.sh"
            knowledge = root / "knowledge" / "example.md"
            adapter.parent.mkdir()
            remote_transaction.write_text("transaction", encoding="utf-8")
            (root / "knowledge").mkdir()
            adapter.write_text("adapter", encoding="utf-8")
            knowledge.write_text("knowledge", encoding="utf-8")

            with patch.object(sys, "frozen", True, create=True), patch.object(
                sys, "_MEIPASS", directory, create=True
            ):
                self.assertEqual(resource_root(), root)
                self.assertEqual(
                    resource_path("minecraft_agent", "server_adapter.ps1"), adapter
                )
                self.assertEqual(resource_path("knowledge", "example.md"), knowledge)

    def test_help_does_not_initialize_external_runtime_or_contact_services(self):
        with patch("minecraft_agent.agent.PowerShellAdapter") as adapter:
            with self.assertRaises(SystemExit) as result:
                main(["--help"])

        self.assertEqual(result.exception.code, 0)
        adapter.assert_not_called()

    def test_interactive_exit_does_not_initialize_ollama_or_server_tools(self):
        with patch(
            "minecraft_agent.agent.run_interactive", return_value=0
        ) as repl, patch("minecraft_agent.agent.PowerShellAdapter") as adapter:
            self.assertEqual(main(["--interactive"]), 0)

        adapter.assert_called_once_with()
        repl.assert_called_once()

    def test_missing_powershell_has_clear_external_prerequisite_error(self):
        with patch.dict("os.environ", {"MINECRAFT_POWERSHELL_EXECUTABLE": ""}), patch(
            "minecraft_agent.adapter.shutil.which", return_value=None
        ):
            with self.assertRaisesRegex(RuntimeError, "PowerShell was not found"):
                PowerShellAdapter()


if __name__ == "__main__":
    unittest.main()
