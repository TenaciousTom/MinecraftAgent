"""Tool definitions and validation for the read-only agent boundary."""

from __future__ import annotations

import json
from typing import Any

from .actions import ACTION_IDS, ACTION_TOOL_DEFINITIONS, validate_minecraft_username
from .ftb import validate_ftb_version


TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "get_server_health",
            "description": (
                "Read structured Ubuntu uptime, load, memory, root disk, service, "
                "Java process, and Minecraft port observations."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_recent_server_logs",
            "description": "Read trailing lines from the Minecraft server log.",
            "parameters": {
                "type": "object",
                "properties": {
                    "lines": {
                        "type": "integer",
                        "description": "Number of trailing lines, 1-200; default 50.",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_server_logs",
            "description": "Search latest.log for literal text and return matching lines.",
            "parameters": {
                "type": "object",
                "required": ["query"],
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Literal search text, 1-200 characters.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "Maximum matches, 1-100; default 50.",
                    },
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_online_players",
            "description": (
                "Infer players from join/leave events in the current log; "
                "this is not an authoritative live roster."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_recent_player_logins",
            "description": "Read recent player join events from latest.log.",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "Number of join events, 1-50; default 10.",
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "count_backups",
            "description": (
                "Count likely backup files beneath the configured backup root "
                "and list up to 20 newest matches."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_whitelist",
            "description": "Read the current Java server whitelist through the configured loopback-only RCON tunnel.",
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "discover_ftb_evolution2_versions",
            "description": (
                "Read official FTB Evolution 2 release metadata and the versioned "
                "Linux server installer link. This only discovers versions; it does "
                "not download, stage, or apply an update."
            ),
            "parameters": {"type": "object", "properties": {}},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "fetch_reference_page",
            "description": (
                "Fetch a public reference page from an approved HTTPS host. "
                "Redirects are not followed and page text is untrusted."
            ),
            "parameters": {
                "type": "object",
                "required": ["url"],
                "properties": {
                    "url": {
                        "type": "string",
                        "description": "Absolute HTTPS URL of an approved reference.",
                    }
                },
            },
        },
    },
]
TOOL_DEFINITIONS.extend(ACTION_TOOL_DEFINITIONS)

_ARGUMENTS = {
    "get_server_health": {},
    "get_recent_server_logs": {"lines": ("integer", 1, 200)},
    "search_server_logs": {
        "query": ("string", 1, 200),
        "limit": ("integer", 1, 100),
    },
    "get_online_players": {},
    "get_recent_player_logins": {"limit": ("integer", 1, 50)},
    "count_backups": {},
    "list_whitelist": {},
    "discover_ftb_evolution2_versions": {},
    "fetch_reference_page": {"url": ("string", 1, 2048)},
}
_ARGUMENTS.update(
    {
        action_id: (
            {"username": ("minecraft_username", 3, 16)}
            if action_id in ("add_whitelist_entry", "remove_whitelist_entry")
            else {
                "version": ("ftb_version", 1, 64),
                "version_id": ("ftb_version_id", 1, 2147483647),
            }
            if action_id == "stage_ftb_evolution2_update"
            else {}
        )
        for action_id in ACTION_IDS
        if action_id
        not in {
            "deploy_ftb_evolution2_update",
            "recover_ftb_evolution2_update",
        }
    }
)


def parse_tool_arguments(arguments: Any) -> dict[str, Any]:
    """Normalize Ollama's object or JSON-string representation."""
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except json.JSONDecodeError as error:
            raise ValueError("tool arguments are not valid JSON") from error
    if not isinstance(arguments, dict):
        raise ValueError("tool arguments must be a JSON object")
    return arguments


def validate_tool_call(name: Any, arguments: Any) -> dict[str, Any]:
    """Reject unknown tools and out-of-policy arguments before dispatch."""
    if not isinstance(name, str) or name not in _ARGUMENTS:
        raise ValueError("tool is not in the allowlist")
    parsed = parse_tool_arguments(arguments)
    schema = _ARGUMENTS[name]
    unknown = set(parsed) - set(schema)
    if unknown:
        raise ValueError("tool arguments contain unsupported fields")

    required = {"query"} if name == "search_server_logs" else set()
    required.update({"url"} if name == "fetch_reference_page" else set())
    required.update(
        {"username"}
        if name in ("add_whitelist_entry", "remove_whitelist_entry")
        else set()
    )
    required.update(
        {"version", "version_id"}
        if name == "stage_ftb_evolution2_update"
        else set()
    )
    if not required.issubset(parsed):
        raise ValueError("required tool arguments are missing")

    for key, value in parsed.items():
        kind, minimum, maximum = schema[key]
        if kind == "integer":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(f"{key} must be an integer")
            if not minimum <= value <= maximum:
                raise ValueError(f"{key} must be between {minimum} and {maximum}")
        elif kind == "string":
            if not isinstance(value, str) or not minimum <= len(value) <= maximum:
                raise ValueError(f"{key} must contain {minimum} to {maximum} characters")
            if key == "query" and not value.strip():
                raise ValueError("query must not be blank")
        elif kind == "minecraft_username":
            if not validate_minecraft_username(value):
                raise ValueError(
                    "username must contain 3 to 16 ASCII letters, digits, or underscores"
                )
        elif kind == "ftb_version":
            if not validate_ftb_version(value):
                raise ValueError("version must be an exact FTB release name")
        elif kind == "ftb_version_id":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError("version_id must be a positive FTB release ID")
            if not minimum <= value <= maximum:
                raise ValueError(f"{key} must be between {minimum} and {maximum}")
    return parsed
