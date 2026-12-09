"""Read-only, source-pinned FTB Evolution 2 version discovery."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


FTB_PACK_ID = 135
FTB_API_URL = f"https://api.feed-the-beast.com/v1/modpacks/public/modpack/{FTB_PACK_ID}"
FTB_SERVER_FILES_URL = (
    "https://www.feed-the-beast.com/modpacks/server-files/linux/135-ftb-evolution-2"
)
_INSTALLER_URL = (
    "https://api.feed-the-beast.com/v1/modpacks/public/modpack/135/{version_id}/server/linux"
)
_INSTALLER_FILENAME = "serverinstall_135_{version_id}"
_VERSION_PATTERN = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?$")
_MAX_RESPONSE_BYTES = 2_000_000
_MAX_INSTALLER_BYTES = 128_000_000
_REPOSITORY_ROOT = Path(__file__).resolve().parent.parent


def validate_ftb_version(value: Any) -> bool:
    return isinstance(value, str) and _VERSION_PATTERN.fullmatch(value) is not None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def _read_pack_metadata() -> dict[str, Any]:
    request = urllib.request.Request(
        FTB_API_URL,
        headers={"Accept": "application/json", "User-Agent": "MinecraftAgent/0.1"},
    )
    opener = urllib.request.build_opener(_NoRedirect)
    with opener.open(request, timeout=20) as response:
        if response.headers.get_content_type().lower() != "application/json":
            raise ValueError("FTB version API returned an unexpected content type")
        body = response.read(_MAX_RESPONSE_BYTES + 1)
    if len(body) > _MAX_RESPONSE_BYTES:
        raise ValueError("FTB version metadata exceeded the 2 MB limit")
    try:
        metadata = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError("FTB version API returned invalid JSON") from error
    if not isinstance(metadata, dict):
        raise ValueError("FTB version API response must be an object")
    return metadata


def _extract_release(version: Any) -> dict[str, Any] | None:
    if not isinstance(version, dict) or version.get("type") != "release":
        return None
    version_id = version.get("id")
    name = version.get("name")
    released = version.get("released")
    if (
        isinstance(version_id, bool)
        or not isinstance(version_id, int)
        or version_id <= 0
        or not isinstance(name, str)
        or not _VERSION_PATTERN.fullmatch(name)
        or isinstance(released, bool)
        or not isinstance(released, int)
        or released <= 0
        or version.get("private") is not False
    ):
        return None
    targets = version.get("targets")
    if not isinstance(targets, list):
        return None
    target_versions: dict[str, str] = {}
    for target in targets:
        if (
            isinstance(target, dict)
            and target.get("name") in ("minecraft", "neoforge")
            and isinstance(target.get("version"), str)
            and len(target["version"]) <= 64
        ):
            target_versions[target["name"]] = target["version"]
    if set(target_versions) != {"minecraft", "neoforge"}:
        return None
    return {
        "version": name,
        "version_id": version_id,
        "minecraft_version": target_versions["minecraft"],
        "neoforge_version": target_versions["neoforge"],
        "released": released,
        "server_installer_url": _INSTALLER_URL.format(version_id=version_id),
    }


def _read_releases() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    metadata = _read_pack_metadata()
    if (
        metadata.get("status") != "success"
        or metadata.get("id") != FTB_PACK_ID
        or metadata.get("name") != "FTB Evolution 2"
    ):
        raise ValueError("Official FTB metadata did not match the pinned FTB Evolution 2 pack.")
    versions = metadata.get("versions")
    if not isinstance(versions, list):
        raise ValueError("Official FTB metadata did not contain a version list.")
    releases = [
        release for item in versions if (release := _extract_release(item))
    ]
    releases.sort(key=lambda item: (item["released"], item["version_id"]), reverse=True)
    if not releases:
        raise ValueError("Official FTB metadata contained no eligible stable releases.")
    return metadata, releases


def _timestamp_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _staging_root(environment: Mapping[str, str]) -> Path:
    configured = environment.get("MINECRAFT_UPDATE_STAGING_ROOT")
    if configured:
        root = Path(configured).expanduser()
    else:
        local_app_data = environment.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else Path.home() / ".local" / "state"
        root = base / "MinecraftAgent" / "ftb-staging"
    if not root.is_absolute():
        raise ValueError("MINECRAFT_UPDATE_STAGING_ROOT must be an absolute local path.")
    resolved = root.resolve()
    if resolved == _REPOSITORY_ROOT or _REPOSITORY_ROOT in resolved.parents:
        raise ValueError("FTB update staging must be outside the repository.")
    return resolved


def _response_filename(headers: Any) -> str | None:
    get_filename = getattr(headers, "get_filename", None)
    if callable(get_filename):
        return get_filename()
    content_disposition = headers.get("Content-Disposition", "")
    match = re.fullmatch(
        r'\s*attachment;\s*filename="?([A-Za-z0-9_.-]+)"?\s*',
        content_disposition,
        flags=re.IGNORECASE,
    )
    return match.group(1) if match else None


def _write_installer_response(
    response: Any, path: Path, version_id: int
) -> tuple[int, str, str]:
    if response.geturl() != _INSTALLER_URL.format(version_id=version_id):
        raise ValueError(
            "FTB installer response URL did not match the pinned official endpoint."
        )
    content_type = response.headers.get_content_type().lower()
    if content_type not in ("application/octet-stream", "application/x-executable"):
        raise ValueError("FTB installer endpoint returned an unexpected content type.")
    expected_filename = _INSTALLER_FILENAME.format(version_id=version_id)
    if _response_filename(response.headers) != expected_filename:
        raise ValueError("FTB installer filename did not match the pinned pack and version.")

    content_length = response.headers.get("Content-Length")
    declared_length = None
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except (TypeError, ValueError) as error:
            raise ValueError(
                "FTB installer response had an invalid content length."
            ) from error
        if declared_length <= 0 or declared_length > _MAX_INSTALLER_BYTES:
            raise ValueError("FTB installer response exceeded the allowed size or was empty.")

    digest = hashlib.sha256()
    size = 0
    with path.open("xb") as output:
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            if not isinstance(chunk, bytes):
                raise ValueError("FTB installer endpoint returned non-binary data.")
            size += len(chunk)
            if size > _MAX_INSTALLER_BYTES:
                raise ValueError("FTB installer response exceeded the 128 MB size limit.")
            digest.update(chunk)
            output.write(chunk)
        output.flush()
        os.fsync(output.fileno())
    if size == 0 or (declared_length is not None and size != declared_length):
        raise ValueError("FTB installer download was empty or had a mismatched content length.")

    with path.open("rb") as installer:
        header = installer.read(20)
    if len(header) < 20 or header[:4] != b"\x7fELF" or header[4] != 2:
        raise ValueError("FTB installer was not a 64-bit Linux ELF executable.")
    byte_order = "<" if header[5] == 1 else ">" if header[5] == 2 else None
    if byte_order is None:
        raise ValueError("FTB installer ELF byte order was invalid.")
    machine = int.from_bytes(
        header[18:20], byteorder="little" if byte_order == "<" else "big"
    )
    architectures = {62: "x86_64", 183: "aarch64"}
    architecture = architectures.get(machine)
    if architecture is None:
        raise ValueError("FTB installer architecture was not a supported Linux server target.")
    return size, digest.hexdigest(), architecture


def stage_ftb_evolution2_update(
    version: str,
    version_id: int,
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Download a pinned official installer into local staging; never execute it."""
    env = os.environ if environment is None else environment
    if not isinstance(version_id, int) or isinstance(version_id, bool) or version_id <= 0:
        return {"success": False, "error": "version_id must be a positive FTB release ID."}
    if not validate_ftb_version(version):
        return {"success": False, "error": "version must be an exact FTB release name."}

    temporary_directory: Path | None = None
    try:
        staging_root = _staging_root(env)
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
            return {
                "success": False,
                "error": (
                    "The exact version and ID are not an eligible official FTB "
                    "Evolution 2 stable release."
                ),
            }

        pack_root = staging_root / "ftb-evolution-2"
        pack_root.mkdir(parents=True, exist_ok=True)
        destination = pack_root / str(version_id)
        if destination.exists():
            return {
                "success": False,
                "error": "This FTB version is already present in staging; refusing to overwrite it.",
            }
        temporary_directory = Path(
            tempfile.mkdtemp(prefix=f".{version_id}-", dir=pack_root)
        )
        installer_name = _INSTALLER_FILENAME.format(version_id=version_id)
        staged_installer = temporary_directory / f"{installer_name}.staged"
        installer_url = _INSTALLER_URL.format(version_id=version_id)
        request = urllib.request.Request(
            installer_url,
            headers={
                "Accept": "application/octet-stream",
                "User-Agent": "MinecraftAgent/0.1",
            },
        )
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=60) as response:
            size, sha256, architecture = _write_installer_response(
                response, staged_installer, version_id
            )

        manifest = {
            "schema_version": 1,
            "state": "staged_only",
            "staged_at_utc": _timestamp_utc(),
            "pack": "FTB Evolution 2",
            "pack_id": FTB_PACK_ID,
            "version": release["version"],
            "version_id": release["version_id"],
            "minecraft_version": release["minecraft_version"],
            "neoforge_version": release["neoforge_version"],
            "installer_filename": installer_name,
            "staged_filename": staged_installer.name,
            "installer_url": installer_url,
            "installer_size_bytes": size,
            "installer_sha256": sha256,
            "installer_architecture": architecture,
            "official_checksum_available": False,
            "installer_executed": False,
            "live_server_modified": False,
            "limitation": (
                "SHA-256 is a local corruption/integrity record only; FTB publishes "
                "no checksum or signature to authenticate this executable. It was "
                "not run or deployed."
            ),
        }
        manifest_path = temporary_directory / "manifest.json"
        with manifest_path.open("x", encoding="utf-8", newline="\n") as output:
            json.dump(manifest, output, indent=2, sort_keys=True)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())

        os.replace(temporary_directory, destination)
        temporary_directory = None
        return {
            "success": True,
            "state": "staged_only",
            "pack": "FTB Evolution 2",
            "version": release["version"],
            "version_id": release["version_id"],
            "installer_sha256": sha256,
            "installer_size_bytes": size,
            "installer_architecture": architecture,
            "manifest": "manifest.json",
            "staging_location": f"ftb-staging/ftb-evolution-2/{version_id}",
            "installer_executed": False,
            "live_server_modified": False,
            "review_required_before_deployment": True,
            "official_checksum_available": False,
            "limitation": manifest["limitation"],
            "sources": [FTB_API_URL, FTB_SERVER_FILES_URL],
        }
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        return {"success": False, "error": f"FTB update staging failed closed: {error}"}
    finally:
        if temporary_directory is not None:
            shutil.rmtree(temporary_directory, ignore_errors=True)


class FtbUpdateStagingAdapter:
    """Local-only adapter for the explicit, opt-in artifact staging action."""

    def invoke_action(
        self, action_id: str, arguments: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        if action_id != "stage_ftb_evolution2_update":
            raise ValueError("action is not in the local FTB staging allowlist")
        if not isinstance(arguments, Mapping):
            raise ValueError("FTB staging requires a JSON object of exact version arguments")
        return stage_ftb_evolution2_update(
            arguments.get("version"),
            arguments.get("version_id"),
        )


def discover_ftb_evolution2_versions(
    environment: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Return official release metadata without downloading or applying an update."""
    env = os.environ if environment is None else environment
    installed = env.get("MINECRAFT_FTB_VERSION")
    if installed and not validate_ftb_version(installed):
        return {
            "success": False,
            "error": "MINECRAFT_FTB_VERSION must be the exact installed FTB version string.",
        }

    try:
        metadata, releases = _read_releases()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        return {"success": False, "error": f"Could not read official FTB metadata: {error}"}

    current_matches = [
        release for release in releases if installed and release["version"] == installed
    ]
    current_release = current_matches[0] if current_matches else None
    newer_releases = (
        [
            release
            for release in releases
            if release["released"] > current_release["released"]
        ]
        if current_release
        else []
    )
    return {
        "success": True,
        "pack": metadata["name"],
        "pack_id": FTB_PACK_ID,
        "installed_version": installed,
        "installed_version_found": bool(current_matches),
        "update_available": bool(newer_releases) if installed and current_release else None,
        "latest_stable": releases[0],
        "newer_releases": newer_releases[:20],
        "official_releases": releases[:20],
        "url": FTB_API_URL,
        "documentation_url": FTB_SERVER_FILES_URL,
        "sources": [FTB_API_URL, FTB_SERVER_FILES_URL],
        "update_capability": "approval_gated_deployment",
        "limitation": (
            "This discovery request is read-only. Deployment is a separate "
            "console-only action requiring an exact staged candidate and typed "
            "confirmation. FTB's inspected metadata has no published checksum or "
            "signature; the local installer fingerprint is not publisher authentication."
        ),
    }
