import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from minecraft_agent.actions import (
    ACTION_IDS,
    BoundedActionExecutor,
    JsonlActionAudit,
    action_policy_denial,
    validate_minecraft_username,
    validate_unit_name,
)
from minecraft_agent.adapter import PowerShellAdapter
from minecraft_agent.policy import validate_tool_call


def action_environment(audit_path: Path) -> dict[str, str]:
    return {
        "MINECRAFT_ACTION_AUDIT_PATH": str(audit_path),
        "MINECRAFT_ALLOWED_ACTIONS": "",
        "MINECRAFT_SSH_ALIAS": "local-test-alias",
        "MINECRAFT_SERVICE_NAME": "minecraft.service",
        "MINECRAFT_BACKUP_UNIT": "minecraft-backup.service",
    }


class BoundedActionPolicyTests(unittest.TestCase):
    def test_action_and_unit_names_are_exact_and_constrained(self):
        self.assertEqual(
            ACTION_IDS,
            {
                "restart_minecraft_service",
                "request_minecraft_backup",
                "add_whitelist_entry",
                "remove_whitelist_entry",
                "stage_ftb_evolution2_update",
                "deploy_ftb_evolution2_update",
                "recover_ftb_evolution2_update",
            },
        )
        for unit in ("minecraft.service", "backup@nightly.service"):
            with self.subTest(unit=unit):
                self.assertTrue(validate_unit_name(unit))
        for unit in (
            "",
            "../minecraft.service",
            "minecraft.service; reboot",
            "minecraft",
            "minecraft.service ",
            "-bad.service",
        ):
            with self.subTest(unit=unit):
                self.assertFalse(validate_unit_name(unit))

    def test_whitelist_usernames_are_ascii_and_command_injection_is_rejected(self):
        for username in ("Aaa", "Player_123", "x" * 16):
            with self.subTest(username=username):
                self.assertTrue(validate_minecraft_username(username))
        for username in (
            "ab",
            "x" * 17,
            "player-name",
            "player;op",
            "player name",
            "pläyer",
            "player\nlist",
        ):
            with self.subTest(username=username):
                self.assertFalse(validate_minecraft_username(username))

    def test_backup_action_fails_closed_for_missing_invalid_or_conflicting_unit(self):
        base = {
            "MINECRAFT_ALLOWED_ACTIONS": "request_minecraft_backup",
            "MINECRAFT_SERVICE_NAME": "minecraft.service",
        }
        cases = (
            (base, "backup_unit_missing"),
            ({**base, "MINECRAFT_BACKUP_UNIT": "../backup.service"}, "invalid_backup_unit"),
            (
                {**base, "MINECRAFT_BACKUP_UNIT": "minecraft.service"},
                "backup_unit_conflicts_with_server",
            ),
        )
        for environment, expected_reason in cases:
            with self.subTest(reason=expected_reason):
                denial = action_policy_denial("request_minecraft_backup", environment)
                self.assertEqual(denial[0], expected_reason)

    def test_restart_requires_a_valid_preconfigured_service_unit(self):
        denial = action_policy_denial(
            "restart_minecraft_service",
            {
                "MINECRAFT_ALLOWED_ACTIONS": "restart_minecraft_service",
                "MINECRAFT_SERVICE_NAME": "minecraft.service; uptime",
            },
        )

        self.assertEqual(denial[0], "invalid_service_unit")

    def test_action_tools_reject_caller_supplied_units_or_commands(self):
        for action_id in ACTION_IDS:
            for arguments in ({"unit": "other.service"}, {"command": "systemctl restart"}):
                with self.subTest(action=action_id, arguments=arguments):
                    with self.assertRaises(ValueError):
                        validate_tool_call(action_id, arguments)

    def test_unknown_and_disabled_actions_do_not_launch_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            audit_path = Path(directory) / "actions.jsonl"
            environment = action_environment(audit_path)
            adapter = Mock()
            executor = BoundedActionExecutor(
                adapter,
                audit=JsonlActionAudit(audit_path),
                environment=environment,
            )

            disabled = executor.execute("restart_minecraft_service")
            unknown = executor.execute("run_shell")

            self.assertFalse(disabled["success"])
            self.assertIn("disabled", disabled["error"])
            self.assertFalse(unknown["success"])
            adapter.invoke_action.assert_not_called()
            records = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([record["decision"] for record in records], ["deny", "deny"])
            self.assertEqual(records[0]["reason_code"], "action_not_enabled")
            self.assertEqual(records[1]["action_id"], "unknown")

    def test_invalid_whitelist_name_and_missing_rcon_secret_are_denied_before_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            audit_path = Path(directory) / "actions.jsonl"
            environment = action_environment(audit_path)
            environment.update(
                {
                    "MINECRAFT_ALLOWED_ACTIONS": "add_whitelist_entry",
                    "MINECRAFT_RCON_PORT": "25575",
                    "MINECRAFT_RCON_PASSWORD": "fake-local-test-value",
                }
            )
            adapter = Mock()
            executor = BoundedActionExecutor(
                adapter,
                audit=JsonlActionAudit(audit_path),
                environment=environment,
            )

            invalid_name = executor.execute(
                "add_whitelist_entry", {"username": "player;op"}
            )
            self.assertFalse(invalid_name["success"])
            self.assertIn("username", invalid_name["error"])
            adapter.invoke_action.assert_not_called()

            environment.pop("MINECRAFT_RCON_PASSWORD")
            missing_secret = executor.execute(
                "add_whitelist_entry", {"username": "ValidName"}
            )
            self.assertFalse(missing_secret["success"])
            self.assertIn("MINECRAFT_RCON_PASSWORD", missing_secret["error"])
            adapter.invoke_action.assert_not_called()
            audit_text = audit_path.read_text(encoding="utf-8")
            self.assertNotIn("fake-local-test-value", audit_text)
            self.assertNotIn("ValidName", audit_text)

    def test_ftb_stage_requires_exact_opt_in_and_does_not_download_when_disabled(self):
        with tempfile.TemporaryDirectory() as directory:
            audit_path = Path(directory) / "actions.jsonl"
            environment = action_environment(audit_path)
            environment["MINECRAFT_UPDATE_STAGING_ROOT"] = str(
                Path(directory) / "staging"
            )
            from minecraft_agent.ftb import FtbUpdateStagingAdapter

            executor = BoundedActionExecutor(
                FtbUpdateStagingAdapter(),
                audit=JsonlActionAudit(audit_path),
                environment=environment,
            )
            with patch("minecraft_agent.ftb._read_releases") as read_releases:
                disabled = executor.execute(
                    "stage_ftb_evolution2_update",
                    {"version": "1.2.0", "version_id": 1003},
                )
                self.assertFalse(disabled["success"])
                self.assertIn("disabled", disabled["error"])
                read_releases.assert_not_called()
                self.assertEqual(
                    json.loads(audit_path.read_text(encoding="utf-8").splitlines()[0])[
                        "action_id"
                    ],
                    "stage_ftb_evolution2_update",
                )

    def test_ftb_deployment_requires_exact_candidate_and_direct_confirmation(self):
        digest = "a" * 64
        transaction_id = f"ftb2-1003-{digest[:12]}-20261209T120000Z"
        environment = {
            "MINECRAFT_ALLOWED_ACTIONS": (
                "deploy_ftb_evolution2_update,recover_ftb_evolution2_update"
            ),
            "MINECRAFT_SERVICE_NAME": "minecraft.service",
            "MINECRAFT_SERVER_ROOT": "/home/test/server",
            "MINECRAFT_BACKUP_ROOT": "/home/test/backups",
            "MINECRAFT_UPDATE_REMOTE_ROOT": "/home/test/updates",
        }
        deploy_args = {
            "version": "1.2.0",
            "version_id": 1003,
            "sha256": digest,
            "confirmation": f"DEPLOY FTB EVO2 1.2.0 1003 SHA256:{digest}",
        }
        self.assertIsNone(
            action_policy_denial(
                "deploy_ftb_evolution2_update", environment, deploy_args
            )
        )
        denied = action_policy_denial(
            "deploy_ftb_evolution2_update",
            {**environment, "MINECRAFT_ALLOWED_ACTIONS": ""},
            deploy_args,
        )
        self.assertEqual(denied[0], "action_not_enabled")
        self.assertEqual(
            action_policy_denial(
                "deploy_ftb_evolution2_update",
                environment,
                {**deploy_args, "confirmation": "yes"},
            )[0],
            "missing_direct_confirmation",
        )
        recovery_args = {
            **deploy_args,
            "transaction_id": transaction_id,
            "confirmation": (
                f"ROLLBACK FTB EVO2 1.2.0 1003 SHA256:{digest} "
                f"TRANSACTION:{transaction_id}"
            ),
        }
        self.assertIsNone(
            action_policy_denial(
                "recover_ftb_evolution2_update",
                environment,
                recovery_args,
            )
        )

    def test_invalid_action_policy_fails_closed_and_is_audited(self):
        with tempfile.TemporaryDirectory() as directory:
            audit_path = Path(directory) / "actions.jsonl"
            environment = action_environment(audit_path)
            environment["MINECRAFT_ALLOWED_ACTIONS"] = (
                "restart_minecraft_service,unknown_action"
            )
            adapter = Mock()
            result = BoundedActionExecutor(
                adapter,
                audit=JsonlActionAudit(audit_path),
                environment=environment,
            ).execute("restart_minecraft_service")

            self.assertFalse(result["success"])
            self.assertIn("invalid action ID", result["error"])
            adapter.invoke_action.assert_not_called()
            record = json.loads(audit_path.read_text(encoding="utf-8").splitlines()[0])
            self.assertEqual(record["reason_code"], "invalid_policy_configuration")

    def test_enabled_execution_audits_decision_and_result_without_environment_values(self):
        with tempfile.TemporaryDirectory() as directory:
            audit_path = Path(directory) / "actions.jsonl"
            environment = action_environment(audit_path)
            environment.update(
                {
                    "MINECRAFT_ALLOWED_ACTIONS": "restart_minecraft_service",
                    "MINECRAFT_SSH_ALIAS": "sensitive-host-alias",
                }
            )
            adapter = Mock()
            adapter.invoke_action.return_value = {
                "success": True,
                "action_id": "restart_minecraft_service",
                "output": "service_state=active",
            }
            executor = BoundedActionExecutor(
                adapter,
                audit=JsonlActionAudit(audit_path),
                environment=environment,
            )

            result = executor.execute("restart_minecraft_service")

            self.assertTrue(result["success"])
            self.assertTrue(result["audit_recorded"])
            adapter.invoke_action.assert_called_once_with("restart_minecraft_service")
            records = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(
                [(record["event"], record.get("decision"), record.get("outcome")) for record in records],
                [("policy_decision", "allow", None), ("execution_outcome", None, "success")],
            )
            audit_text = audit_path.read_text(encoding="utf-8")
            self.assertNotIn("sensitive-host-alias", audit_text)
            self.assertNotIn("MINECRAFT_ALLOWED_ACTIONS", audit_text)

    def test_failed_execution_is_audited(self):
        with tempfile.TemporaryDirectory() as directory:
            audit_path = Path(directory) / "actions.jsonl"
            environment = action_environment(audit_path)
            environment["MINECRAFT_ALLOWED_ACTIONS"] = "request_minecraft_backup"
            adapter = Mock()
            adapter.invoke_action.return_value = {
                "success": False,
                "error": "sudo requires a password",
            }
            result = BoundedActionExecutor(
                adapter,
                audit=JsonlActionAudit(audit_path),
                environment=environment,
            ).execute("request_minecraft_backup")

            self.assertFalse(result["success"])
            records = [json.loads(line) for line in audit_path.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(records[-1]["event"], "execution_outcome")
            self.assertEqual(records[-1]["outcome"], "failure")
            self.assertNotIn("password", audit_path.read_text(encoding="utf-8"))

    def test_audit_failure_blocks_execution(self):
        with tempfile.TemporaryDirectory() as directory:
            audit_path = Path(directory) / "actions.jsonl"
            environment = action_environment(audit_path)
            environment["MINECRAFT_ALLOWED_ACTIONS"] = "restart_minecraft_service"
            audit = Mock()
            audit.write.side_effect = OSError("disk unavailable")
            adapter = Mock()

            result = BoundedActionExecutor(
                adapter, audit=audit, environment=environment
            ).execute("restart_minecraft_service")

            self.assertFalse(result["success"])
            self.assertIn("could not be audited", result["error"])
            adapter.invoke_action.assert_not_called()


class ActionAdapterTests(unittest.TestCase):
    def test_local_ftb_staging_action_never_reaches_powershell(self):
        adapter = PowerShellAdapter(executable="pwsh")
        with patch("minecraft_agent.adapter.subprocess.run") as run:
            with self.assertRaisesRegex(ValueError, "remote bounded action"):
                adapter.invoke_action(
                    "stage_ftb_evolution2_update",
                    {"version": "1.2.0", "version_id": 1003},
                )

        run.assert_not_called()

    def test_unknown_and_disabled_action_calls_do_not_launch_process(self):
        adapter = PowerShellAdapter(executable="powershell.exe")
        with patch.dict(
            os.environ,
            {
                "MINECRAFT_ALLOWED_ACTIONS": "",
                "MINECRAFT_SERVICE_NAME": "minecraft.service",
                "MINECRAFT_BACKUP_UNIT": "minecraft-backup.service",
            },
        ), patch("minecraft_agent.adapter.subprocess.run") as run:
            with self.assertRaises(ValueError):
                adapter.invoke_action("run_shell")
            with self.assertRaises(ValueError):
                adapter.invoke_action("restart_minecraft_service")
        run.assert_not_called()

    def test_whitelist_action_rejects_bad_username_or_missing_secret_before_process(self):
        adapter = PowerShellAdapter(executable="powershell.exe")
        base = {
            "MINECRAFT_ALLOWED_ACTIONS": "add_whitelist_entry",
            "MINECRAFT_SSH_ALIAS": "local-test-alias",
            "MINECRAFT_RCON_PORT": "25575",
            "MINECRAFT_RCON_PASSWORD": "fake-local-test-value",
        }
        with patch.dict(os.environ, base), patch(
            "minecraft_agent.adapter.subprocess.run"
        ) as run:
            with self.assertRaisesRegex(ValueError, "username"):
                adapter.invoke_action("add_whitelist_entry", {"username": "Bad;name"})
            with patch.dict(os.environ, {"MINECRAFT_RCON_PASSWORD": ""}):
                with self.assertRaisesRegex(ValueError, "MINECRAFT_RCON_PASSWORD"):
                    adapter.invoke_action(
                        "add_whitelist_entry", {"username": "ValidName"}
                    )
        run.assert_not_called()

    def test_whitelist_action_contract_contains_only_validated_username(self):
        adapter = PowerShellAdapter(executable="powershell.exe")
        with patch.dict(
            os.environ,
            {
                "MINECRAFT_ALLOWED_ACTIONS": "add_whitelist_entry",
                "MINECRAFT_SSH_ALIAS": "local-test-alias",
                "MINECRAFT_RCON_PORT": "25575",
                "MINECRAFT_RCON_PASSWORD": "fake-local-test-value",
            },
        ), patch("minecraft_agent.adapter.subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = '{"success":true,"action_id":"add_whitelist_entry"}'
            run.return_value.stderr = ""
            result = adapter.invoke_action(
                "add_whitelist_entry", {"username": "ValidName"}
            )

        self.assertTrue(result["success"])
        request = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(
            request,
            {
                "version": 1,
                "operation": "action",
                "action_id": "add_whitelist_entry",
                "arguments": {"username": "ValidName"},
            },
        )

    def test_whitelist_list_without_rcon_secret_does_not_launch_adapter(self):
        adapter = PowerShellAdapter(executable="powershell.exe")
        with patch.dict(
            os.environ,
            {
                "MINECRAFT_SSH_ALIAS": "local-test-alias",
                "MINECRAFT_RCON_PORT": "25575",
                "MINECRAFT_RCON_PASSWORD": "",
            },
        ), patch("minecraft_agent.adapter.subprocess.run") as run:
            result = adapter.invoke("list_whitelist", {})

        self.assertFalse(result["success"])
        self.assertIn("MINECRAFT_RCON_PASSWORD", result["error"])
        run.assert_not_called()

    def test_action_adapter_emits_fixed_action_contract_when_enabled(self):
        adapter = PowerShellAdapter(executable="powershell.exe")
        with patch.dict(
            os.environ,
            {
                "MINECRAFT_ALLOWED_ACTIONS": "restart_minecraft_service",
                "MINECRAFT_SERVICE_NAME": "minecraft.service",
            },
        ), patch("minecraft_agent.adapter.subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = '{"success":true,"action_id":"restart_minecraft_service"}'
            run.return_value.stderr = ""
            result = adapter.invoke_action("restart_minecraft_service")

        request = json.loads(run.call_args.kwargs["input"])
        self.assertEqual(
            request,
            {
                "version": 1,
                "operation": "action",
                "action_id": "restart_minecraft_service",
                "arguments": {},
            },
        )
        self.assertTrue(result["success"])

    def test_deployment_adapter_requires_and_forwards_exact_confirmation(self):
        adapter = PowerShellAdapter(executable="powershell.exe")
        digest = "a" * 64
        confirmation = f"DEPLOY FTB EVO2 1.2.0 1003 SHA256:{digest}"
        arguments = {
            "version": "1.2.0",
            "version_id": 1003,
            "sha256": digest,
            "confirmation": confirmation,
        }
        environment = {
            "MINECRAFT_ALLOWED_ACTIONS": "deploy_ftb_evolution2_update",
            "MINECRAFT_SERVICE_NAME": "minecraft.service",
            "MINECRAFT_SERVER_ROOT": "/home/test/server",
            "MINECRAFT_BACKUP_ROOT": "/home/test/backups",
            "MINECRAFT_UPDATE_REMOTE_ROOT": "/home/test/updates",
        }
        with patch.dict(os.environ, environment), patch(
            "minecraft_agent.adapter.subprocess.run"
        ) as run:
            run.return_value.returncode = 0
            run.return_value.stdout = '{"success":true,"action_id":"deploy_ftb_evolution2_update"}'
            run.return_value.stderr = ""
            result = adapter.invoke_action("deploy_ftb_evolution2_update", arguments)
            with self.assertRaisesRegex(ValueError, "confirmation"):
                adapter.invoke_action(
                    "deploy_ftb_evolution2_update",
                    {**arguments, "confirmation": "yes"},
                )

        self.assertTrue(result["success"])
        self.assertEqual(
            json.loads(run.call_args.kwargs["input"])["arguments"],
            arguments,
        )
        run.assert_called_once()


if __name__ == "__main__":
    unittest.main()
