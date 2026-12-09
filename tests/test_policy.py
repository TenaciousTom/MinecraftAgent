import os
import json
import shutil
import subprocess
import unittest
from unittest.mock import patch

from minecraft_agent.adapter import ADAPTER_PATH, PowerShellAdapter
from minecraft_agent.agent import _ollama_url, _validate_reference_url
from minecraft_agent.policy import validate_tool_call


class ToolPolicyTests(unittest.TestCase):
    def test_validates_bounded_log_inputs(self):
        self.assertEqual(
            validate_tool_call("search_server_logs", '{"query":"disk full","limit":100}'),
            {"query": "disk full", "limit": 100},
        )
        for arguments in (
            {"query": "x", "limit": 101},
            {"query": "x", "command": "uptime"},
            {"lines": True},
        ):
            with self.subTest(arguments=arguments):
                name = "get_recent_server_logs" if "lines" in arguments else "search_server_logs"
                with self.assertRaises(ValueError):
                    validate_tool_call(name, arguments)
        self.assertEqual(
            validate_tool_call("search_server_logs", {"query": "x; reboot"}),
            {"query": "x; reboot"},
        )
        with self.assertRaises(ValueError):
            validate_tool_call("search_server_logs", {"query": " \t "})

    def test_rejects_unknown_and_mutating_tools(self):
        for name in (
            "run_shell",
            "restart_server",
            "create_backup",
            "deploy_ftb_evolution2_update",
            "recover_ftb_evolution2_update",
            "unknown",
        ):
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_tool_call(name, {})

    def test_whitelist_tool_arguments_require_valid_minecraft_usernames(self):
        self.assertEqual(
            validate_tool_call(
                "add_whitelist_entry", {"username": "Player_1"}
            ),
            {"username": "Player_1"},
        )
        for name, arguments in (
            ("add_whitelist_entry", {}),
            ("remove_whitelist_entry", {"username": "player;op"}),
            ("remove_whitelist_entry", {"username": "Player", "command": "list"}),
        ):
            with self.subTest(name=name, arguments=arguments), self.assertRaises(
                ValueError
            ):
                validate_tool_call(name, arguments)

    def test_ftb_staging_requires_exact_version_and_positive_numeric_id(self):
        self.assertEqual(
            validate_tool_call(
                "stage_ftb_evolution2_update",
                {"version": "1.12.0", "version_id": 100663},
            ),
            {"version": "1.12.0", "version_id": 100663},
        )
        for arguments in (
            {"version": "latest", "version_id": 100663},
            {"version": "1.12.0", "version_id": True},
            {"version": "1.12.0", "version_id": 0},
            {"version": "1.12.0", "version_id": 100663, "url": "https://evil"},
            {"version": "1.12.0"},
        ):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                validate_tool_call("stage_ftb_evolution2_update", arguments)

    def test_reference_url_policy_rejects_non_https_and_host_confusion(self):
        for url in (
            "http://minecraft.wiki/",
            "https://minecraft.wiki.attacker.example/",
            "https://user:pass@minecraft.wiki/",
            "https://minecraft.wiki:444/",
            "https://ubuntu.com.evil/",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                _validate_reference_url(url)
        self.assertEqual(
            _validate_reference_url("https://docs.neoforged.net/").hostname,
            "docs.neoforged.net",
        )

    def test_ollama_must_remain_local(self):
        for url in (
            "https://127.0.0.1:11434/api/chat",
            "http://example.com:11434/api/chat",
            "http://127.0.0.1:11434/other",
            "http://user@localhost:11434/api/chat",
        ):
            with self.subTest(url=url), patch.dict("os.environ", {"MINECRAFT_OLLAMA_URL": url}):
                with self.assertRaises(ValueError):
                    _ollama_url()


class AdapterContractTests(unittest.TestCase):
    def test_invokes_only_allowlisted_operation_using_json_contract(self):
        adapter = PowerShellAdapter(executable="pwsh")
        with patch("minecraft_agent.adapter.subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = '{"success":true,"output":"ok"}'
            run.return_value.stderr = ""
            result = adapter.invoke("get_recent_server_logs", {"lines": 17})

        self.assertEqual(result, {"success": True, "output": "ok"})
        command = run.call_args.args[0]
        request = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(request, {
            "version": 1,
            "operation": "get_recent_server_logs",
            "arguments": {"lines": 17},
        })
        self.assertIn("-File", command)

    def test_adapter_normalizes_timeout_and_launch_errors(self):
        adapter = PowerShellAdapter(executable="pwsh")
        for error, expected_message in (
            (subprocess.TimeoutExpired("powershell", 60), "timed out"),
            (OSError("cannot launch"), "could not be started"),
        ):
            with self.subTest(error=type(error).__name__), patch(
                "minecraft_agent.adapter.subprocess.run", side_effect=error
            ):
                with self.assertRaisesRegex(RuntimeError, expected_message):
                    adapter.invoke("get_server_health", {})

    def test_adapter_rejects_unlisted_operations_before_process_launch(self):
        adapter = PowerShellAdapter(executable="pwsh")
        with patch("minecraft_agent.adapter.subprocess.run") as run:
            with self.assertRaises(ValueError):
                adapter.invoke("run_shell", {"command": "uptime"})
        run.assert_not_called()

    def test_powershell_adapter_rejects_unlisted_operation(self):
        executable = shutil.which("pwsh") or shutil.which("powershell")
        if not executable:
            self.skipTest("PowerShell is not installed")
        env = os.environ.copy()
        env.update(
            {
                "MINECRAFT_SSH_ALIAS": "testalias",
                "MINECRAFT_SERVER_ROOT": "/home/example/server",
                "MINECRAFT_BACKUP_ROOT": "/home/example",
                "MINECRAFT_SERVICE_NAME": "minecraft.service",
                "MINECRAFT_ALLOWED_ACTIONS": "",
            }
        )
        completed = subprocess.run(
            [
                executable,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(ADAPTER_PATH),
            ],
            input=json.dumps(
                {"version": 1, "operation": "run_shell", "arguments": {"command": "uptime"}}
            ),
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["success"], False)
        invalid_service_env = env.copy()
        invalid_service_env["MINECRAFT_SERVICE_NAME"] = "minecraft.service; uptime"
        completed = subprocess.run(
            [
                executable,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(ADAPTER_PATH),
            ],
            input=json.dumps(
                {"version": 1, "operation": "get_server_health", "arguments": {}}
            ),
            capture_output=True,
            text=True,
            env=invalid_service_env,
            timeout=10,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["success"], False)
        completed = subprocess.run(
            [
                executable,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(ADAPTER_PATH),
            ],
            input=json.dumps(
                {
                    "version": 1,
                    "operation": "get_recent_server_logs",
                    "arguments": {"lines": 201},
                }
            ),
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["success"], False)

    def test_powershell_action_policy_denies_before_ssh(self):
        executable = shutil.which("pwsh") or shutil.which("powershell")
        if not executable:
            self.skipTest("PowerShell is not installed")
        env = os.environ.copy()
        env.update(
            {
                "MINECRAFT_ALLOWED_ACTIONS": "",
                "MINECRAFT_SSH_ALIAS": "",
                "MINECRAFT_SERVICE_NAME": "minecraft.service",
                "MINECRAFT_BACKUP_UNIT": "../bad.service",
            }
        )

        def invoke(request, action_env):
            return subprocess.run(
                [
                    executable,
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    str(ADAPTER_PATH),
                ],
                input=json.dumps(request),
                capture_output=True,
                text=True,
                env=action_env,
                timeout=10,
                check=False,
            )

        disabled = invoke(
            {
                "version": 1,
                "operation": "action",
                "action_id": "restart_minecraft_service",
                "arguments": {},
            },
            env,
        )
        self.assertEqual(disabled.returncode, 0, disabled.stderr)
        disabled_result = json.loads(disabled.stdout)
        self.assertFalse(disabled_result["success"])
        self.assertIn("disabled", disabled_result["error"])
        self.assertNotIn("SSH config alias", disabled_result["error"])

        unknown = invoke(
            {
                "version": 1,
                "operation": "action",
                "action_id": "run_shell",
                "arguments": {},
            },
            env,
        )
        self.assertEqual(unknown.returncode, 0, unknown.stderr)
        self.assertIn("Unknown action", json.loads(unknown.stdout)["error"])

        invalid_backup_env = env.copy()
        invalid_backup_env["MINECRAFT_ALLOWED_ACTIONS"] = "request_minecraft_backup"
        invalid_backup = invoke(
            {
                "version": 1,
                "operation": "action",
                "action_id": "request_minecraft_backup",
                "arguments": {},
            },
            invalid_backup_env,
        )
        self.assertEqual(invalid_backup.returncode, 0, invalid_backup.stderr)
        self.assertIn("valid pre-existing", json.loads(invalid_backup.stdout)["error"])

    def test_powershell_whitelist_policy_rejects_before_ssh(self):
        executable = shutil.which("pwsh") or shutil.which("powershell")
        if not executable:
            self.skipTest("PowerShell is not installed")
        env = os.environ.copy()
        env.update(
            {
                "MINECRAFT_ALLOWED_ACTIONS": "add_whitelist_entry",
                "MINECRAFT_SSH_ALIAS": "testalias",
                "MINECRAFT_RCON_PORT": "25575",
                "MINECRAFT_RCON_PASSWORD": "",
            }
        )

        def invoke(request, action_env):
            return subprocess.run(
                [
                    executable,
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    str(ADAPTER_PATH),
                ],
                input=json.dumps(request),
                capture_output=True,
                text=True,
                env=action_env,
                timeout=10,
                check=False,
            )

        request = {
            "version": 1,
            "operation": "action",
            "action_id": "add_whitelist_entry",
            "arguments": {"username": "player;op"},
        }
        invalid_name = invoke(request, env)
        self.assertEqual(invalid_name.returncode, 0, invalid_name.stderr)
        self.assertIn("username", json.loads(invalid_name.stdout)["error"])

        request["arguments"]["username"] = "ValidName"
        missing_secret = invoke(request, env)
        self.assertEqual(missing_secret.returncode, 0, missing_secret.stderr)
        self.assertIn("MINECRAFT_RCON_PASSWORD", json.loads(missing_secret.stdout)["error"])

        env["MINECRAFT_ALLOWED_ACTIONS"] = ""
        disabled = invoke(request, env)
        self.assertEqual(disabled.returncode, 0, disabled.stderr)
        self.assertIn("disabled", json.loads(disabled.stdout)["error"])

    def test_powershell_accepts_empty_health_arguments_before_connection_validation(self):
        executable = shutil.which("pwsh") or shutil.which("powershell")
        if not executable:
            self.skipTest("PowerShell is not installed")
        env = os.environ.copy()
        env.update(
            {
                "MINECRAFT_SSH_ALIAS": "",
                "MINECRAFT_SERVICE_NAME": "minecraft.service",
            }
        )
        request = {
            "version": 1,
            "operation": "get_server_health",
            "arguments": {},
        }
        completed = subprocess.run(
            [
                executable,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(ADAPTER_PATH),
            ],
            input=json.dumps(request),
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        error = json.loads(completed.stdout)["error"]
        self.assertIn("MINECRAFT_SSH_ALIAS", error)
        self.assertNotIn("Unsupported operation argument", error)

        request["arguments"] = {"unexpected": True}
        completed = subprocess.run(
            [
                executable,
                "-NoProfile",
                "-NonInteractive",
                "-File",
                str(ADAPTER_PATH),
            ],
            input=json.dumps(request),
            capture_output=True,
            text=True,
            env=env,
            timeout=10,
            check=False,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("Unsupported operation argument", json.loads(completed.stdout)["error"])


if __name__ == "__main__":
    unittest.main()
