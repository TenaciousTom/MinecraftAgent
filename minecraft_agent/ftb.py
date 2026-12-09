"""Read-only, source-pinned FTB Evolution 2 version discovery."""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from typing import Any


FTB_PACK_ID = 135
FTB_API_URL = f"https://api.feed-the-beast.com/v1/modpacks/public/modpack/{FTB_PACK_ID}"
FTB_SERVER_FILES_URL = (
    "https://www.feed-the-beast.com/modpacks/server-files/linux/135-ftb-evolution-2"
)
_INSTALLER_URL = (
    "https://api.feed-the-beast.com/v1/modpacks/public/modpack/135/{version_id}/server/linux"
)
_VERSION_PATTERN = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?$")
_MAX_RESPONSE_BYTES = 2_000_000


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
    if (
        isinstance(version_id, bool)
        or not isinstance(version_id, int)
        or version_id <= 0
        or not isinstance(name, str)
        or not _VERSION_PATTERN.fullmatch(name)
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
        "server_installer_url": _INSTALLER_URL.format(version_id=version_id),
    }


def discover_ftb_evolution2_versions(
    environment: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Return official release metadata without downloading or applying an update."""
    env = os.environ if environment is None else environment
    installed = env.get("MINECRAFT_FTB_VERSION")
    if installed and not _VERSION_PATTERN.fullmatch(installed):
        return {
            "success": False,
            "error": "MINECRAFT_FTB_VERSION must be the exact installed FTB version string.",
        }

    try:
        metadata = _read_pack_metadata()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as error:
        return {"success": False, "error": f"Could not read official FTB metadata: {error}"}

    if (
        metadata.get("status") != "success"
        or metadata.get("id") != FTB_PACK_ID
        or metadata.get("name") != "FTB Evolution 2"
    ):
        return {
            "success": False,
            "error": "Official FTB metadata did not match the pinned FTB Evolution 2 pack.",
        }
    versions = metadata.get("versions")
    if not isinstance(versions, list):
        return {"success": False, "error": "Official FTB metadata did not contain a version list."}

    releases = [release for item in versions if (release := _extract_release(item))]
    release_dates = {
        item["id"]: (
            item.get("released")
            if isinstance(item.get("released"), int)
            and not isinstance(item.get("released"), bool)
            else 0
        )
        for item in versions
        if isinstance(item, dict)
        and isinstance(item.get("id"), int)
        and not isinstance(item.get("id"), bool)
    }
    releases.sort(
        key=lambda item: release_dates.get(item["version_id"], 0),
        reverse=True,
    )
    current_matches = [
        release for release in releases if installed and release["version"] == installed
    ]
    current_release = current_matches[0] if current_matches else None
    newer_releases = (
        [
            release
            for release in releases
            if release_dates.get(release["version_id"], 0)
            > release_dates.get(current_release["version_id"], 0)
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
        "newer_releases": newer_releases[:20],
        "official_releases": releases[:20],
        "url": FTB_API_URL,
        "documentation_url": FTB_SERVER_FILES_URL,
        "sources": [FTB_API_URL, FTB_SERVER_FILES_URL],
        "update_capability": "discovery_only",
        "limitation": (
            "FTB documents a versioned Linux server-installer endpoint, but the "
            "installer artifact has no published checksum in the inspected official "
            "metadata. No installer is downloaded or run, and no server files are changed."
        ),
    }
