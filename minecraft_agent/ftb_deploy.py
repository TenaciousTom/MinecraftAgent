"""Approval-gated local orchestration for bounded FTB Evolution 2 deployment."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Mapping

from .actions import (
    BoundedActionExecutor,
    FTB_SHA256_PATTERN,
    JsonlActionAudit,
    action_policy_denial,
    validate_remote_home_path,
)
from .ftb import (
    FTB_PACK_ID,
    _INSTALLER_FILENAME,
    _INSTALLER_URL,
    _read_releases,
    _staging_root,
    validate_ftb_version,
)


_TRANSACTION_ID_PATTERN = re.compile(
    r"^ftb2-[1-9][0-9]*-[a-f0-9]{12}-[0-9]{8}T[0-9]{6}Z$"
)
_PRESERVED_PATHS = (
    "world/",
    "world_nether/",
    "world_the_end/",
    "server.properties",
    "eula.txt",
    "user_jvm_args.txt",
    "whitelist.json",
    "ops.json",
    "banned-ips.json",
    "banned-players.json",
    "usercache.json",
)


def _read_candidate(
    version: str, version_id: int, environment: Mapping[str, str]
) -> dict[str, Any]:
    if not validate_ftb_version(version):
        raise ValueError("Provide the exact FTB Evolution 2 stable version name.")
    if (
        isinstance(version_id, bool)
        or not isinstance(version_id, int)
        or not 1 <= version_id <= 2_147_483_647
    ):
        raise ValueError("Provide the exact positive official FTB version ID.")

    _, releases = _read_releases()
    release = next(
        (
            item
            for item in releases
            if item["version"] == version and item["version_id"] == version_id
        ),
        None,
    )
    if release is None:
        raise ValueError(
            "The exact candidate is not an eligible official FTB Evolution 2 stable release."
        )

    staging_root = _staging_root(environment)
    candidate_dir = staging_root / "ftb-evolution-2" / str(version_id)
    manifest_path = candidate_dir / "manifest.json"
    expected_name = f"{_INSTALLER_FILENAME.format(version_id=version_id)}.staged"
    expected_installer = candidate_dir / expected_name
    if (
        candidate_dir.is_symlink()
        or manifest_path.is_symlink()
        or expected_installer.is_symlink()
        or not manifest_path.is_file()
        or not expected_installer.is_file()
        or not manifest_path.resolve().is_relative_to(staging_root)
        or not expected_installer.resolve().is_relative_to(staging_root)
    ):
        raise ValueError("The exact staged installer and manifest were not found safely.")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("The staged FTB manifest is missing or invalid.") from error
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema_version") != 1
        or manifest.get("state") != "staged_only"
        or manifest.get("pack_id") != FTB_PACK_ID
        or manifest.get("version") != version
        or manifest.get("version_id") != version_id
        or manifest.get("installer_url") != _INSTALLER_URL.format(version_id=version_id)
        or manifest.get("staged_filename") != expected_name
        or manifest.get("installer_filename")
        != _INSTALLER_FILENAME.format(version_id=version_id)
        or manifest.get("installer_architecture") not in ("x86_64", "aarch64")
        or manifest.get("official_checksum_available") is not False
        or not isinstance(manifest.get("installer_sha256"), str)
        or FTB_SHA256_PATTERN.fullmatch(manifest["installer_sha256"]) is None
    ):
        raise ValueError("The staged manifest does not describe this exact official candidate.")

    digest = hashlib.sha256()
    size = 0
    with expected_installer.open("rb") as installer:
        header = installer.read(20)
        installer.seek(0)
        while chunk := installer.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
    if len(header) < 20 or header[:4] != b"\x7fELF" or header[4] != 2:
        raise ValueError("The staged artifact is not a 64-bit Linux ELF installer.")
    endian = "little" if header[5] == 1 else "big" if header[5] == 2 else None
    if endian is None:
        raise ValueError("The staged installer ELF byte order is invalid.")
    machine = int.from_bytes(header[18:20], byteorder=endian)
    actual_architecture = {62: "x86_64", 183: "aarch64"}.get(machine)
    if (
        actual_architecture is None
        or actual_architecture != manifest["installer_architecture"]
    ):
        raise ValueError("The staged installer architecture does not match its manifest.")
    sha256 = digest.hexdigest()
    if (
        size <= 0
        or size > 128_000_000
        or size != manifest.get("installer_size_bytes")
        or sha256 != manifest["installer_sha256"]
    ):
        raise ValueError("The staged installer changed; its SHA-256 or size does not match the manifest.")
    return {
        "version": version,
        "version_id": version_id,
        "sha256": sha256,
        "installer_path": str(expected_installer.resolve()),
        "installer_architecture": manifest["installer_architecture"],
        "installer_size_bytes": size,
        "installer_url": _INSTALLER_URL.format(version_id=version_id),
        "transaction_prefix": f"ftb2-{version_id}-{sha256[:12]}-",
    }


def _configuration_denial(
    action_id: str, arguments: dict[str, Any], environment: Mapping[str, str]
) -> tuple[str, str] | None:
    return action_policy_denial(action_id, environment, arguments)


def _write_audit(
    action_id: str, environment: Mapping[str, str], reason_code: str
) -> None:
    JsonlActionAudit(environment=environment).write(
        action_id=action_id,
        event="policy_decision",
        decision="deny",
        reason_code=reason_code,
    )


def _deployment_plan(candidate: Mapping[str, Any], environment: Mapping[str, str]) -> str:
    server_root = environment["MINECRAFT_SERVER_ROOT"]
    backup_root = environment["MINECRAFT_BACKUP_ROOT"]
    update_root = environment["MINECRAFT_UPDATE_REMOTE_ROOT"]
    port = environment.get("MINECRAFT_SERVER_PORT", "25565")
    return "\n".join(
        (
            "FTB Evolution 2 deployment preview",
            f"Source: {candidate['installer_url']}",
            f"Exact release: {candidate['version']} (ID {candidate['version_id']})",
            f"Transfer fingerprint: SHA-256 {candidate['sha256']} (not publisher authentication)",
            f"Target: {server_root}",
            f"Rollback: timestamped full server-root archive under {backup_root}; prior tree retained in {update_root}",
            f"Preserve: {', '.join(_PRESERVED_PATHS)}, plus configured level-name dimensions.",
            "Config policy: upstream config/ and mods/ are installed fresh; old config overrides are not merged. Upstream versions of preserved settings are saved for manual comparison; old settings remain active.",
            f"Restart/health: stop {environment['MINECRAFT_SERVICE_NAME']}, install, start, require active service and TCP port {port} within 180 seconds; attempt rollback and verify old service if unhealthy.",
            "Interruption: incomplete transaction state and backup are retained; use the recovery command with the reported transaction ID.",
            "Downtime: promotion uses two directory renames while stopped; this is not atomic.",
        )
    )


def _authorize_and_execute(
    *,
    action_id: str,
    arguments: dict[str, Any],
    confirmation: str,
    input_fn: Callable[[str], str],
    output_fn: Callable[[str], None],
    environment: Mapping[str, str],
    adapter_factory: Callable[[], Any],
) -> dict[str, Any]:
    output_fn(confirmation)
    try:
        answer = input_fn("Type the exact confirmation to continue (anything else cancels): ")
    except (EOFError, KeyboardInterrupt):
        answer = ""
    if answer != confirmation:
        _write_audit(action_id, environment, "user_cancelled_confirmation")
        return {"success": False, "cancelled": True, "error": "Confirmation did not match; no deployment action was sent."}
    try:
        adapter = adapter_factory()
    except (OSError, RuntimeError, ValueError):
        audit = JsonlActionAudit(environment=environment)
        audit.write(
            action_id=action_id,
            event="policy_decision",
            decision="allow",
            reason_code="direct_confirmation_received",
        )
        audit.write(
            action_id=action_id,
            event="execution_outcome",
            outcome="failure",
            reason_code="adapter_initialization_failed",
        )
        return {
            "success": False,
            "error": "Direct confirmation was received, but the deployment adapter could not be initialized.",
            "audit_recorded": True,
        }
    result = BoundedActionExecutor(
        adapter,
        environment=environment,
    ).execute(action_id, arguments)
    return result


def deploy_ftb_evolution2_update(
    version: str,
    version_id: int,
    *,
    environment: Mapping[str, str] | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    adapter_factory: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    from .adapter import PowerShellAdapter

    env = os.environ if environment is None else environment
    args = {
        "version": version,
        "version_id": version_id,
        "sha256": "0" * 64,
        "confirmation": f"DEPLOY FTB EVO2 {version} {version_id} SHA256:{'0' * 64}",
    }
    denial = _configuration_denial("deploy_ftb_evolution2_update", args, env)
    if denial:
        return BoundedActionExecutor(None, environment=env).execute(
            "deploy_ftb_evolution2_update", args
        )
    try:
        candidate = _read_candidate(version, version_id, env)
        args["sha256"] = candidate["sha256"]
        confirmation = (
            f"DEPLOY FTB EVO2 {version} {version_id} SHA256:{candidate['sha256']}"
        )
        args["confirmation"] = confirmation
        denial = _configuration_denial("deploy_ftb_evolution2_update", args, env)
        if denial:
            raise ValueError(denial[1])
        output_fn(_deployment_plan(candidate, env))
    except (OSError, ValueError) as error:
        _write_audit("deploy_ftb_evolution2_update", env, "candidate_or_preflight_validation_failed")
        return {"success": False, "error": str(error)}

    return _authorize_and_execute(
        action_id="deploy_ftb_evolution2_update",
        arguments=args,
        confirmation=confirmation,
        input_fn=input_fn,
        output_fn=output_fn,
        environment=env,
        adapter_factory=adapter_factory or PowerShellAdapter,
    )


def recover_ftb_evolution2_update(
    version: str,
    version_id: int,
    transaction_id: str,
    *,
    environment: Mapping[str, str] | None = None,
    input_fn: Callable[[str], str] = input,
    output_fn: Callable[[str], None] = print,
    adapter_factory: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    from .adapter import PowerShellAdapter

    env = os.environ if environment is None else environment
    transaction_parts = transaction_id.split("-")
    candidate_hash_prefix = (
        transaction_parts[2]
        if len(transaction_parts) == 4
        and transaction_parts[0] == "ftb2"
        else "0" * 12
    )
    args = {
        "version": version,
        "version_id": version_id,
        "sha256": candidate_hash_prefix + ("0" * 52),
        "transaction_id": transaction_id,
        "confirmation": (
            f"ROLLBACK FTB EVO2 {version} {version_id} "
            f"SHA256:{candidate_hash_prefix}{'0' * 52} "
            f"TRANSACTION:{transaction_id}"
        ),
    }
    denial = _configuration_denial("recover_ftb_evolution2_update", args, env)
    if denial:
        return BoundedActionExecutor(None, environment=env).execute(
            "recover_ftb_evolution2_update", args
        )
    try:
        candidate = _read_candidate(version, version_id, env)
        args["sha256"] = candidate["sha256"]
        confirmation = (
            f"ROLLBACK FTB EVO2 {version} {version_id} "
            f"SHA256:{candidate['sha256']} TRANSACTION:{transaction_id}"
        )
        args["confirmation"] = confirmation
        denial = _configuration_denial("recover_ftb_evolution2_update", args, env)
        if denial:
            raise ValueError(denial[1])
        expected_prefix = candidate["transaction_prefix"]
        if not transaction_id.startswith(expected_prefix):
            raise ValueError("Transaction ID does not match this staged candidate.")
        if not _TRANSACTION_ID_PATTERN.fullmatch(transaction_id):
            raise ValueError("Transaction ID is malformed.")
        output_fn(
            "\n".join(
                (
                    "FTB Evolution 2 rollback recovery preview",
                    f"Exact release: {version} (ID {version_id})",
                    f"Transfer fingerprint: SHA-256 {candidate['sha256']}",
                    f"Transaction: {transaction_id}",
                    f"Target: {env['MINECRAFT_SERVER_ROOT']}",
                    "Recovery: restore the pre-update full backup/tree, start the configured service, and verify service plus TCP health.",
                )
            )
        )
    except (OSError, ValueError) as error:
        _write_audit("recover_ftb_evolution2_update", env, "recovery_candidate_validation_failed")
        return {"success": False, "error": str(error)}

    return _authorize_and_execute(
        action_id="recover_ftb_evolution2_update",
        arguments=args,
        confirmation=confirmation,
        input_fn=input_fn,
        output_fn=output_fn,
        environment=env,
        adapter_factory=adapter_factory or PowerShellAdapter,
    )
