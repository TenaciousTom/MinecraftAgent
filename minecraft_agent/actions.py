"""Fail-closed policy and local audit trail for bounded actions."""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from .ftb import validate_ftb_version


ACTION_IDS = frozenset(
    {
        "restart_minecraft_service",
        "request_minecraft_backup",
        "add_whitelist_entry",
        "remove_whitelist_entry",
        "stage_ftb_evolution2_update",
        "deploy_ftb_evolution2_update",
        "recover_ftb_evolution2_update",
    }
)
UNIT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@:-]*\.service$")
MINECRAFT_USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{3,16}$")
SSH_ALIAS_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
REMOTE_HOME_PATH_PATTERN = re.compile(r"^/home(?:/[A-Za-z0-9][A-Za-z0-9._-]*)+$")
FTB_SHA256_PATTERN = re.compile(r"^[a-f0-9]{64}$")
FTB_TRANSACTION_PATTERN = re.compile(
    r"^ftb2-[1-9][0-9]*-[a-f0-9]{12}-[0-9]{8}T[0-9]{6}Z$"
)

ACTION_TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "restart_minecraft_service",
            "description": (
                "Only when the user explicitly requests a restart, restart the configured "
                "Minecraft systemd service. Disabled unless its exact ID is listed in "
                "MINECRAFT_ALLOWED_ACTIONS."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "request_minecraft_backup",
            "description": (
                "Only when the user explicitly requests a backup, start the separately "
                "configured, pre-existing systemd backup unit. Disabled unless its exact "
                "ID is listed in MINECRAFT_ALLOWED_ACTIONS."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_whitelist_entry",
            "description": (
                "Only when the user explicitly requests it, add the specified "
                "validated Java username to the server whitelist. Disabled unless "
                "this exact ID is listed in MINECRAFT_ALLOWED_ACTIONS."
            ),
            "parameters": {
                "type": "object",
                "required": ["username"],
                "properties": {
                    "username": {
                        "type": "string",
                        "description": "Minecraft username (3-16 ASCII letters, digits, or underscores).",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "remove_whitelist_entry",
            "description": (
                "Only when the user explicitly requests it, remove the specified "
                "validated Java username from the server whitelist. Disabled unless "
                "this exact ID is listed in MINECRAFT_ALLOWED_ACTIONS."
            ),
            "parameters": {
                "type": "object",
                "required": ["username"],
                "properties": {
                    "username": {
                        "type": "string",
                        "description": "Minecraft username (3-16 ASCII letters, digits, or underscores).",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "stage_ftb_evolution2_update",
            "description": (
                "Only when the user explicitly requests retrieval/staging of this "
                "exact FTB Evolution 2 version, download its official version-pinned "
                "Linux installer into local staging. This does not execute the "
                "installer or modify/deploy to the live server. Disabled unless this "
                "exact ID is listed in MINECRAFT_ALLOWED_ACTIONS."
            ),
            "parameters": {
                "type": "object",
                "required": ["version", "version_id"],
                "properties": {
                    "version": {
                        "type": "string",
                        "description": "Exact stable FTB Evolution 2 release name returned by official discovery.",
                    },
                    "version_id": {
                        "type": "integer",
                        "description": "Exact positive FTB release ID paired with the release name.",
                    },
                },
            },
        },
    },
]


def validate_unit_name(value: Any) -> bool:
    return isinstance(value, str) and UNIT_NAME_PATTERN.fullmatch(value) is not None


def validate_remote_home_path(value: Any) -> bool:
    if not isinstance(value, str) or not REMOTE_HOME_PATH_PATTERN.fullmatch(value):
        return False
    return all(part not in (".", "..") for part in value.split("/"))


def _paths_overlap(first: str, second: str) -> bool:
    return first == second or first.startswith(second + "/") or second.startswith(first + "/")


def validate_minecraft_username(value: Any) -> bool:
    return (
        isinstance(value, str)
        and MINECRAFT_USERNAME_PATTERN.fullmatch(value) is not None
    )


def rcon_configuration_denial(
    environment: Mapping[str, str],
) -> tuple[str, str] | None:
    alias = environment.get("MINECRAFT_SSH_ALIAS", "")
    if not isinstance(alias, str) or SSH_ALIAS_PATTERN.fullmatch(alias) is None:
        return "invalid_ssh_alias", "Set MINECRAFT_SSH_ALIAS to a valid SSH config alias."
    port = environment.get("MINECRAFT_RCON_PORT", "")
    if not isinstance(port, str) or not re.fullmatch(r"[0-9]{1,5}", port):
        return (
            "invalid_rcon_port",
            "Set MINECRAFT_RCON_PORT to the configured RCON port (1-65535).",
        )
    if not 1 <= int(port) <= 65535:
        return (
            "invalid_rcon_port",
            "Set MINECRAFT_RCON_PORT to the configured RCON port (1-65535).",
        )
    password = environment.get("MINECRAFT_RCON_PASSWORD", "")
    if (
        not isinstance(password, str)
        or not password
        or len(password) > 1024
        or "\x00" in password
    ):
        return (
            "missing_rcon_secret",
            "Set a valid local-only MINECRAFT_RCON_PASSWORD; it is sent only through the loopback SSH tunnel.",
        )
    return None


def action_argument_denial(
    action_id: Any, arguments: Any
) -> tuple[str, str] | None:
    if not isinstance(action_id, str) or action_id not in ACTION_IDS:
        return "unknown_action", "Unknown action is not permitted."
    expected = (
        {"username"}
        if action_id in ("add_whitelist_entry", "remove_whitelist_entry")
        else {"version", "version_id"}
        if action_id == "stage_ftb_evolution2_update"
        else {"version", "version_id", "sha256", "transaction_id", "confirmation"}
        if action_id == "recover_ftb_evolution2_update"
        else {"version", "version_id", "sha256", "confirmation"}
        if action_id == "deploy_ftb_evolution2_update"
        else set()
    )
    if not isinstance(arguments, dict) or set(arguments) != expected:
        return "invalid_action_arguments", "Bounded action arguments are invalid."
    if action_id in ("add_whitelist_entry", "remove_whitelist_entry") and not validate_minecraft_username(
        arguments.get("username")
    ):
        return (
            "invalid_minecraft_username",
            "username must contain 3 to 16 ASCII letters, digits, or underscores.",
        )
    if action_id == "stage_ftb_evolution2_update":
        version = arguments.get("version")
        version_id = arguments.get("version_id")
        if (
            not validate_ftb_version(version)
            or not isinstance(version_id, int)
            or isinstance(version_id, bool)
            or version_id <= 0
        ):
            return (
                "invalid_ftb_version",
                "Staging requires an exact FTB release name and a positive version ID.",
            )
    if action_id in (
        "deploy_ftb_evolution2_update",
        "recover_ftb_evolution2_update",
    ):
        version_id = arguments.get("version_id")
        sha256 = arguments.get("sha256")
        if (
            not validate_ftb_version(arguments.get("version"))
            or isinstance(version_id, bool)
            or not isinstance(version_id, int)
            or not 1 <= version_id <= 2_147_483_647
            or not isinstance(sha256, str)
            or FTB_SHA256_PATTERN.fullmatch(sha256) is None
        ):
            return (
                "invalid_ftb_candidate",
                "Deployment requires an exact release, positive version ID, and SHA-256.",
            )
        if action_id == "recover_ftb_evolution2_update":
            transaction_id = arguments.get("transaction_id")
            expected_prefix = f"ftb2-{version_id}-{sha256[:12]}-"
            if (
                not isinstance(transaction_id, str)
                or not FTB_TRANSACTION_PATTERN.fullmatch(transaction_id)
                or not transaction_id.startswith(expected_prefix)
            ):
                return (
                    "invalid_ftb_transaction",
                    "Recovery requires the exact transaction ID for this version and SHA-256.",
                )
            expected_confirmation = (
                f"ROLLBACK FTB EVO2 {arguments['version']} {version_id} "
                f"SHA256:{sha256} TRANSACTION:{transaction_id}"
            )
        else:
            expected_confirmation = (
                f"DEPLOY FTB EVO2 {arguments['version']} {version_id} SHA256:{sha256}"
            )
        if arguments.get("confirmation") != expected_confirmation:
            return (
                "missing_direct_confirmation",
                "The exact candidate confirmation phrase must be supplied by the direct console workflow.",
            )
    return None


def _allowed_action_ids(environment: Mapping[str, str]) -> tuple[set[str], str | None]:
    configured = environment.get("MINECRAFT_ALLOWED_ACTIONS", "")
    if not configured.strip():
        return set(), None
    tokens = configured.split(",")
    action_ids = [token.strip() for token in tokens]
    if (
        any(not action_id for action_id in action_ids)
        or len(set(action_ids)) != len(action_ids)
        or any(action_id not in ACTION_IDS for action_id in action_ids)
    ):
        return set(), "invalid_policy_configuration"
    return set(action_ids), None


def action_policy_denial(
    action_id: Any,
    environment: Mapping[str, str],
    arguments: Any = None,
) -> tuple[str, str] | None:
    if not isinstance(action_id, str) or action_id not in ACTION_IDS:
        return "unknown_action", "Unknown action is not permitted."

    argument_denial = action_argument_denial(
        action_id, {} if arguments is None else arguments
    )
    if argument_denial:
        return argument_denial

    allowed_ids, policy_error = _allowed_action_ids(environment)
    if policy_error:
        return (
            policy_error,
            "MINECRAFT_ALLOWED_ACTIONS contains an invalid action ID; no actions are enabled.",
        )
    if action_id not in allowed_ids:
        return (
            "action_not_enabled",
            f"Action '{action_id}' is disabled. Opt in by listing this exact ID in "
            "local MINECRAFT_ALLOWED_ACTIONS configuration.",
        )

    service_name = environment.get("MINECRAFT_SERVICE_NAME")
    if (
        action_id in ("restart_minecraft_service", "request_minecraft_backup")
        and not validate_unit_name(service_name)
    ):
        return (
            "invalid_service_unit",
            "MINECRAFT_SERVICE_NAME must be a valid systemd .service unit name.",
        )
    if action_id == "request_minecraft_backup":
        backup_unit = environment.get("MINECRAFT_BACKUP_UNIT")
        if not backup_unit:
            return (
                "backup_unit_missing",
                "MINECRAFT_BACKUP_UNIT must name a pre-existing systemd backup unit.",
            )
        if not validate_unit_name(backup_unit):
            return (
                "invalid_backup_unit",
                "MINECRAFT_BACKUP_UNIT must be a valid systemd .service unit name.",
            )
        if backup_unit == service_name:
            return (
                "backup_unit_conflicts_with_server",
                "MINECRAFT_BACKUP_UNIT must be distinct from MINECRAFT_SERVICE_NAME.",
            )
    if action_id in (
        "deploy_ftb_evolution2_update",
        "recover_ftb_evolution2_update",
    ):
        server_root = environment.get("MINECRAFT_SERVER_ROOT", "")
        backup_root = environment.get("MINECRAFT_BACKUP_ROOT", "")
        update_root = environment.get("MINECRAFT_UPDATE_REMOTE_ROOT", "")
        if not validate_remote_home_path(server_root):
            return (
                "invalid_server_root",
                "Set MINECRAFT_SERVER_ROOT to a safe absolute server directory under /home.",
            )
        if not validate_remote_home_path(backup_root):
            return (
                "invalid_backup_root",
                "Set MINECRAFT_BACKUP_ROOT to a safe absolute backup directory under /home.",
            )
        if not validate_remote_home_path(update_root):
            return (
                "invalid_update_root",
                "Set MINECRAFT_UPDATE_REMOTE_ROOT to a safe absolute directory under /home.",
            )
        if (
            _paths_overlap(server_root, backup_root)
            or _paths_overlap(server_root, update_root)
            or _paths_overlap(backup_root, update_root)
        ):
            return (
                "conflicting_update_paths",
                "Server, backup, and update roots must be separate, non-overlapping directories.",
            )
        port = environment.get("MINECRAFT_SERVER_PORT", "25565")
        if not isinstance(port, str) or not re.fullmatch(r"[0-9]{1,5}", port):
            return (
                "invalid_server_port",
                "MINECRAFT_SERVER_PORT must be an integer from 1 to 65535.",
            )
        if not 1 <= int(port) <= 65535:
            return (
                "invalid_server_port",
                "MINECRAFT_SERVER_PORT must be an integer from 1 to 65535.",
            )
        if not validate_unit_name(environment.get("MINECRAFT_SERVICE_NAME")):
            return (
                "invalid_service_unit",
                "MINECRAFT_SERVICE_NAME must be a valid systemd .service unit name.",
            )
    if action_id in ("add_whitelist_entry", "remove_whitelist_entry"):
        rcon_denial = rcon_configuration_denial(environment)
        if rcon_denial:
            return rcon_denial
    return None


def _timestamp_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _default_audit_path(environment: Mapping[str, str]) -> Path:
    configured = environment.get("MINECRAFT_ACTION_AUDIT_PATH")
    if configured:
        path = Path(configured).expanduser()
    else:
        local_app_data = environment.get("LOCALAPPDATA")
        root = Path(local_app_data) if local_app_data else Path.home() / ".local" / "state"
        path = root / "MinecraftAgent" / "action-audit.jsonl"
    if not path.is_absolute():
        raise ValueError("MINECRAFT_ACTION_AUDIT_PATH must be an absolute local path")
    repository_root = Path(__file__).resolve().parent.parent
    if path.resolve().is_relative_to(repository_root):
        raise ValueError("Action audit logs must be stored outside the repository")
    return path


class JsonlActionAudit:
    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        env = os.environ if environment is None else environment
        self.path = Path(path).expanduser() if path is not None else _default_audit_path(env)
        if not self.path.is_absolute():
            raise ValueError("Action audit path must be absolute")
        repository_root = Path(__file__).resolve().parent.parent
        if self.path.resolve().is_relative_to(repository_root):
            raise ValueError("Action audit logs must be stored outside the repository")

    def write(
        self,
        *,
        action_id: str,
        event: str,
        decision: str | None = None,
        outcome: str | None = None,
        reason_code: str | None = None,
    ) -> None:
        if event not in ("policy_decision", "execution_outcome"):
            raise ValueError("Unsupported audit event")
        if action_id not in ACTION_IDS:
            action_id = "unknown"
        record: dict[str, str] = {
            "timestamp_utc": _timestamp_utc(),
            "event": event,
            "action_id": action_id,
        }
        if decision is not None:
            record["decision"] = decision
        if outcome is not None:
            record["outcome"] = outcome
        if reason_code is not None:
            record["reason_code"] = reason_code

        self.path.parent.mkdir(parents=True, exist_ok=True)
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
        if hasattr(os, "O_BINARY"):
            flags |= os.O_BINARY
        descriptor = os.open(self.path, flags, 0o600)
        with os.fdopen(descriptor, "a", encoding="utf-8", newline="\n") as audit_file:
            audit_file.write(json.dumps(record, separators=(",", ":")) + "\n")
            audit_file.flush()
            os.fsync(audit_file.fileno())


class BoundedActionExecutor:
    def __init__(
        self,
        adapter: Any,
        *,
        audit: JsonlActionAudit | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        self.adapter = adapter
        self.environment = os.environ if environment is None else environment
        self.audit = audit or JsonlActionAudit(environment=self.environment)

    def execute(
        self, action_id: Any, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        denial = action_policy_denial(action_id, self.environment, arguments)
        safe_action_id = action_id if isinstance(action_id, str) and action_id in ACTION_IDS else "unknown"
        decision = "deny" if denial else "allow"
        reason_code = denial[0] if denial else "action_enabled"
        try:
            self.audit.write(
                action_id=safe_action_id,
                event="policy_decision",
                decision=decision,
                reason_code=reason_code,
            )
        except OSError:
            return {
                "success": False,
                "error": "Action blocked because the local policy decision could not be audited.",
            }

        if denial:
            return {"success": False, "error": denial[1]}

        try:
            if arguments:
                result = self.adapter.invoke_action(action_id, arguments)
            else:
                result = self.adapter.invoke_action(action_id)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
            try:
                self.audit.write(
                    action_id=safe_action_id,
                    event="execution_outcome",
                    outcome="failure",
                    reason_code="adapter_execution_failed",
                )
            except OSError as error:
                raise RuntimeError(
                    "Action execution failed and its outcome could not be written to the local audit log."
                ) from error
            return {
                "success": False,
                "error": "The bounded action adapter failed; see local diagnostics.",
                "audit_recorded": True,
            }

        succeeded = isinstance(result, dict) and result.get("success") is True
        try:
            self.audit.write(
                action_id=safe_action_id,
                event="execution_outcome",
                outcome="success" if succeeded else "failure",
                reason_code="adapter_reported_result",
            )
        except OSError as error:
            status = "success" if succeeded else "failure"
            raise RuntimeError(
                f"The remote action reported {status}, but its outcome could not be written "
                "to the local audit log."
            ) from error
        if isinstance(result, dict):
            result["audit_recorded"] = True
            return result
        return {
            "success": False,
            "error": "The bounded action adapter returned an invalid result.",
            "audit_recorded": True,
        }
