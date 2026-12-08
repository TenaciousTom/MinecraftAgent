"""JSON bridge to the narrowly scoped PowerShell observation adapter."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .actions import ACTION_IDS, action_policy_denial


ADAPTER_PATH = Path(__file__).with_name("server_adapter.ps1")
REMOTE_OPERATIONS = {
    "get_server_health",
    "get_recent_server_logs",
    "search_server_logs",
    "get_online_players",
    "get_recent_player_logins",
    "count_backups",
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

        return self._invoke_request(
            {"version": 1, "operation": operation, "arguments": arguments}
        )

    def invoke_action(self, action_id: str) -> dict[str, Any]:
        if not isinstance(action_id, str) or action_id not in ACTION_IDS:
            raise ValueError("action is not in the bounded action allowlist")
        denial = action_policy_denial(action_id, os.environ)
        if denial:
            raise ValueError(denial[1])
        return self._invoke_request(
            {
                "version": 1,
                "operation": "action",
                "action_id": action_id,
                "arguments": {},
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
