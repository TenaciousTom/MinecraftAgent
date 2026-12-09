"""JSON bridge to the narrowly scoped PowerShell observation adapter."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .actions import action_policy_denial, rcon_configuration_denial
from .resources import resource_path


ADAPTER_PATH = resource_path("minecraft_agent", "server_adapter.ps1")
REMOTE_OPERATIONS = {
    "get_server_health",
    "get_recent_server_logs",
    "search_server_logs",
    "get_online_players",
    "get_recent_player_logins",
    "count_backups",
    "list_whitelist",
}
REMOTE_ACTIONS = {
    "restart_minecraft_service",
    "request_minecraft_backup",
    "add_whitelist_entry",
    "remove_whitelist_entry",
    "deploy_ftb_evolution2_update",
    "recover_ftb_evolution2_update",
}


class PowerShellAdapter:
    """Invoke fixed observations and opt-in bounded actions through JSON."""

    def __init__(self, executable: str | None = None) -> None:
        configured = executable or os.environ.get("MINECRAFT_POWERSHELL_EXECUTABLE")
        self.executable = configured or shutil.which("pwsh") or shutil.which("powershell")
        if not self.executable:
            raise RuntimeError(
                "PowerShell was not found; install PowerShell or set "
                "MINECRAFT_POWERSHELL_EXECUTABLE."
            )

    def invoke(self, operation: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if operation not in REMOTE_OPERATIONS:
            raise ValueError("operation is not in the remote read-only allowlist")
        if not isinstance(arguments, dict):
            raise ValueError("adapter arguments must be an object")
        if operation == "list_whitelist":
            denial = rcon_configuration_denial(os.environ)
            if denial:
                return {"success": False, "error": denial[1]}

        return self._invoke_request(
            {"version": 1, "operation": operation, "arguments": arguments}
        )

    def invoke_action(
        self, action_id: str, arguments: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        action_arguments = {} if arguments is None else arguments
        if not isinstance(action_id, str) or action_id not in REMOTE_ACTIONS:
            raise ValueError("action is not in the remote bounded action allowlist")
        denial = action_policy_denial(action_id, os.environ, action_arguments)
        if denial:
            raise ValueError(denial[1])
        return self._invoke_request(
            {
                "version": 1,
                "operation": "action",
                "action_id": action_id,
                "arguments": action_arguments,
            }
        )

    def _invoke_request(self, request_data: dict[str, Any]) -> dict[str, Any]:
        request = json.dumps(request_data, ensure_ascii=True)
        try:
            completed = subprocess.run(
                [
                    self.executable,
                    "-NoProfile",
                    "-NonInteractive",
                    "-File",
                    str(ADAPTER_PATH),
                ],
                input=request,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise RuntimeError("PowerShell adapter timed out after 60 seconds") from error
        except OSError as error:
            raise RuntimeError("PowerShell adapter could not be started") from error
        if completed.returncode != 0:
            detail = completed.stderr.strip() or "PowerShell adapter failed"
            raise RuntimeError(detail)
        try:
            result = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            raise RuntimeError("PowerShell adapter returned invalid JSON") from error
        if not isinstance(result, dict):
            raise RuntimeError("PowerShell adapter response must be a JSON object")
        return result
