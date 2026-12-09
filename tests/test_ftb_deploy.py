import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from minecraft_agent.actions import action_policy_denial
from minecraft_agent.ftb_deploy import (
    deploy_ftb_evolution2_update,
    recover_ftb_evolution2_update,
)


VERSION = "1.2.0"
VERSION_ID = 1003
TRANSACTION_ID = "ftb2-1003-0123456789ab-20261209T120000Z"


def installer_fixture() -> bytes:
    data = bytearray(64)
    data[:4] = b"\x7fELF"
    data[4] = 2
    data[5] = 1
    data[18:20] = (62).to_bytes(2, "little")
    return bytes(data)


def environment(root: Path, *, allowed: str | None = None) -> dict[str, str]:
    result = {
        "MINECRAFT_ALLOWED_ACTIONS": (
            "deploy_ftb_evolution2_update,recover_ftb_evolution2_update"
            if allowed is None
            else allowed
        ),
        "MINECRAFT_SSH_ALIAS": "test-host",
        "MINECRAFT_SERVICE_NAME": "minecraft.service",
        "MINECRAFT_SERVER_ROOT": "/home/test/minecraft",
        "MINECRAFT_BACKUP_ROOT": "/home/test/backups",
        "MINECRAFT_UPDATE_REMOTE_ROOT": "/home/test/minecraft-agent-updates",
        "MINECRAFT_SERVER_PORT": "25565",
        "MINECRAFT_UPDATE_STAGING_ROOT": str(root),
        "MINECRAFT_ACTION_AUDIT_PATH": str(root / "audit.jsonl"),
    }
    return result


def stage_fixture(root: Path) -> tuple[str, dict, bytes]:
    artifact = installer_fixture()
    digest = hashlib.sha256(artifact).hexdigest()
    candidate_dir = root / "ftb-evolution-2" / str(VERSION_ID)
    candidate_dir.mkdir(parents=True)
    (candidate_dir / "serverinstall_135_1003.staged").write_bytes(artifact)
    manifest = {
        "schema_version": 1,
        "state": "staged_only",
        "pack": "FTB Evolution 2",
        "pack_id": 135,
        "version": VERSION,
        "version_id": VERSION_ID,
        "installer_filename": "serverinstall_135_1003",
        "staged_filename": "serverinstall_135_1003.staged",
        "installer_url": (
            "https://api.feed-the-beast.com/v1/modpacks/public/"
            "modpack/135/1003/server/linux"
        ),
        "installer_size_bytes": len(artifact),
        "installer_sha256": digest,
        "installer_architecture": "x86_64",
        "official_checksum_available": False,
    }
    (candidate_dir / "manifest.json").write_text(
        json.dumps(manifest), encoding="utf-8"
    )
    release = {
        "version": VERSION,
        "version_id": VERSION_ID,
        "server_installer_url": manifest["installer_url"],
    }
    return digest, release, artifact


class FtbDeploymentTests(unittest.TestCase):
    def test_exact_confirmation_is_required_and_cancel_never_calls_adapter(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, release, _ = stage_fixture(root)
            env = environment(root)
            adapter_factory = Mock()
            printed = []
            with patch(
                "minecraft_agent.ftb_deploy._read_releases",
                return_value=({"name": "FTB Evolution 2"}, [release]),
            ):
                result = deploy_ftb_evolution2_update(
                    VERSION,
                    VERSION_ID,
                    environment=env,
                    input_fn=lambda _: "yes",
                    output_fn=printed.append,
                    adapter_factory=adapter_factory,
                )
            audit = (root / "audit.jsonl").read_text(encoding="utf-8")

        self.assertFalse(result["success"])
        self.assertTrue(result["cancelled"])
        self.assertIn(digest, "\n".join(printed))
        adapter_factory.assert_not_called()
        self.assertIn("user_cancelled_confirmation", audit)
        self.assertNotIn("/home/test", audit)

    def test_exact_candidate_confirmation_dispatches_only_after_plan(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, release, _ = stage_fixture(root)
            env = environment(root)
            adapter = Mock()
            adapter.invoke_action.return_value = {
                "success": True,
                "deployment_success": True,
                "version": VERSION,
            }
            output = []
            confirmation = (
                f"DEPLOY FTB EVO2 {VERSION} {VERSION_ID} SHA256:{digest}"
            )
            with patch(
                "minecraft_agent.ftb_deploy._read_releases",
                return_value=({"name": "FTB Evolution 2"}, [release]),
            ):
                result = deploy_ftb_evolution2_update(
                    VERSION,
                    VERSION_ID,
                    environment=env,
                    input_fn=lambda _: confirmation,
                    output_fn=output.append,
                    adapter_factory=lambda: adapter,
                )

        self.assertTrue(result["success"])
        self.assertIn("Source:", output[0])
        self.assertIn("timestamped full server-root archive", output[0])
        self.assertIn("upstream config/ and mods/", output[0])
        self.assertIn("not atomic", output[0])
        adapter.invoke_action.assert_called_once_with(
            "deploy_ftb_evolution2_update",
            {
                "version": VERSION,
                "version_id": VERSION_ID,
                "sha256": digest,
                "confirmation": confirmation,
            },
        )

    def test_candidate_pin_and_local_fingerprint_are_rechecked_before_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, release, _ = stage_fixture(root)
            env = environment(root)
            adapter_factory = Mock()
            ask = Mock(return_value="anything")
            with patch(
                "minecraft_agent.ftb_deploy._read_releases",
                return_value=({"name": "FTB Evolution 2"}, []),
            ):
                unavailable = deploy_ftb_evolution2_update(
                    VERSION,
                    VERSION_ID,
                    environment=env,
                    input_fn=ask,
                    output_fn=Mock(),
                    adapter_factory=adapter_factory,
                )
            self.assertFalse(unavailable["success"])
            ask.assert_not_called()
            adapter_factory.assert_not_called()

            candidate = root / "ftb-evolution-2" / str(VERSION_ID) / "serverinstall_135_1003.staged"
            tampered_artifact = bytearray(installer_fixture())
            tampered_artifact[-1] = 1
            candidate.write_bytes(tampered_artifact)
            with patch(
                "minecraft_agent.ftb_deploy._read_releases",
                return_value=({"name": "FTB Evolution 2"}, [release]),
            ):
                tampered = deploy_ftb_evolution2_update(
                    VERSION,
                    VERSION_ID,
                    environment=env,
                    input_fn=ask,
                    output_fn=Mock(),
                    adapter_factory=adapter_factory,
                )

        self.assertFalse(tampered["success"])
        self.assertIn("changed", tampered["error"])
        ask.assert_not_called()
        adapter_factory.assert_not_called()
        self.assertEqual(len(digest), 64)

    def test_invalid_remote_paths_or_missing_opt_in_fail_closed(self):
        digest = hashlib.sha256(installer_fixture()).hexdigest()
        confirmation = f"DEPLOY FTB EVO2 {VERSION} {VERSION_ID} SHA256:{digest}"
        arguments = {
            "version": VERSION,
            "version_id": VERSION_ID,
            "sha256": digest,
            "confirmation": confirmation,
        }
        base = {
            "MINECRAFT_ALLOWED_ACTIONS": "deploy_ftb_evolution2_update",
            "MINECRAFT_SERVICE_NAME": "minecraft.service",
            "MINECRAFT_SERVER_ROOT": "/home/test/server",
            "MINECRAFT_BACKUP_ROOT": "/home/test/backups",
            "MINECRAFT_UPDATE_REMOTE_ROOT": "/home/test/updates",
        }
        self.assertIsNone(
            action_policy_denial("deploy_ftb_evolution2_update", base, arguments)
        )
        for key, value in (
            ("MINECRAFT_SERVER_ROOT", "/home/test/../server"),
            ("MINECRAFT_UPDATE_REMOTE_ROOT", "/home/test/server/updates"),
            ("MINECRAFT_BACKUP_ROOT", "/home/test/server"),
        ):
            with self.subTest(key=key):
                denied = action_policy_denial(
                    "deploy_ftb_evolution2_update",
                    {**base, key: value},
                    arguments,
                )
                self.assertIsNotNone(denied)

    def test_recovery_requires_matching_transaction_and_direct_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            digest, release, _ = stage_fixture(root)
            transaction_id = (
                f"ftb2-{VERSION_ID}-{digest[:12]}-20261209T120000Z"
            )
            env = environment(root)
            confirmation = (
                f"ROLLBACK FTB EVO2 {VERSION} {VERSION_ID} "
                f"SHA256:{digest} TRANSACTION:{transaction_id}"
            )
            adapter = Mock()
            adapter.invoke_action.return_value = {"success": True}
            with patch(
                "minecraft_agent.ftb_deploy._read_releases",
                return_value=({"name": "FTB Evolution 2"}, [release]),
            ):
                cancelled = recover_ftb_evolution2_update(
                    VERSION,
                    VERSION_ID,
                    transaction_id,
                    environment=env,
                    input_fn=lambda _: "",
                    output_fn=Mock(),
                    adapter_factory=lambda: adapter,
                )
            self.assertTrue(cancelled["cancelled"])
            adapter.invoke_action.assert_not_called()

            with patch(
                "minecraft_agent.ftb_deploy._read_releases",
                return_value=({"name": "FTB Evolution 2"}, [release]),
            ):
                recovered = recover_ftb_evolution2_update(
                    VERSION,
                    VERSION_ID,
                    transaction_id,
                    environment=env,
                    input_fn=lambda _: confirmation,
                    output_fn=Mock(),
                    adapter_factory=lambda: adapter,
                )

        self.assertTrue(recovered["success"])
        self.assertEqual(adapter.invoke_action.call_args.args[0], "recover_ftb_evolution2_update")
        self.assertEqual(
            adapter.invoke_action.call_args.args[1]["transaction_id"],
            transaction_id,
        )

    def test_adapter_initialization_failure_after_confirmation_is_audited(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, release, _ = stage_fixture(root)
            env = environment(root)
            digest = hashlib.sha256(installer_fixture()).hexdigest()
            confirmation = (
                f"DEPLOY FTB EVO2 {VERSION} {VERSION_ID} SHA256:{digest}"
            )
            with patch(
                "minecraft_agent.ftb_deploy._read_releases",
                return_value=({"name": "FTB Evolution 2"}, [release]),
            ):
                result = deploy_ftb_evolution2_update(
                    VERSION,
                    VERSION_ID,
                    environment=env,
                    input_fn=lambda _: confirmation,
                    output_fn=Mock(),
                    adapter_factory=Mock(side_effect=RuntimeError("unavailable")),
                )
            audit = (root / "audit.jsonl").read_text(encoding="utf-8")

        self.assertFalse(result["success"])
        self.assertTrue(result["audit_recorded"])
        self.assertIn("adapter_initialization_failed", audit)
        self.assertNotIn("/home/test", audit)

    def test_failed_remote_transaction_is_audited_and_never_reported_as_success(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            _, release, _ = stage_fixture(root)
            env = environment(root)
            digest = hashlib.sha256(installer_fixture()).hexdigest()
            confirmation = (
                f"DEPLOY FTB EVO2 {VERSION} {VERSION_ID} SHA256:{digest}"
            )
            adapter = Mock()
            adapter.invoke_action.return_value = {
                "success": False,
                "state": "recovery_required",
                "error": "The rollback could not be verified.",
            }
            with patch(
                "minecraft_agent.ftb_deploy._read_releases",
                return_value=({"name": "FTB Evolution 2"}, [release]),
            ):
                result = deploy_ftb_evolution2_update(
                    VERSION,
                    VERSION_ID,
                    environment=env,
                    input_fn=lambda _: confirmation,
                    output_fn=Mock(),
                    adapter_factory=lambda: adapter,
                )
            audit = (root / "audit.jsonl").read_text(encoding="utf-8")

        self.assertFalse(result["success"])
        self.assertEqual(result["state"], "recovery_required")
        self.assertIn("execution_outcome", audit)
        self.assertIn("failure", audit)

    def test_remote_transaction_pins_installer_backup_preservation_and_health(self):
        template = (
            Path(__file__).resolve().parents[1]
            / "minecraft_agent"
            / "ftb_deploy_remote.sh"
        ).read_text(encoding="utf-8")
        self.assertIn(
            '-pack 135 -version "$VERSION_ID" -dir "$STAGE_DIR" -auto -validate',
            template,
        )
        self.assertLess(template.index('systemctl stop "$SERVICE"'), template.index('tar --acls'))
        self.assertLess(template.index('tar --acls'), template.index('timeout 1800 "$INSTALLER"'))
        self.assertIn("server.properties eula.txt user_jvm_args.txt whitelist.json ops.json", template)
        self.assertIn("banned-ips.json banned-players.json usercache.json", template)
        self.assertIn("wait_for_health", template)
        self.assertIn("if ! wait_for_health; then", template)
        self.assertIn('restore_previous_install "$current_state"', template)
        self.assertIn("rollback_state=verified", template)
        self.assertIn("rollback_state=failed", template)
        self.assertIn("rollback_failed", template)
        self.assertIn('elif [ "$MODE" = recover ]', template)
        self.assertIn("rollback_backup_missing_or_corrupt", template)
        self.assertIn("transaction_directory_missing_or_unsafe", template)
        self.assertLess(
            template.index("validate_transaction_directory"),
            template.index('restore_previous_install "$current_state"'),
        )
        self.assertNotIn("rm -rf", template)


if __name__ == "__main__":
    unittest.main()
