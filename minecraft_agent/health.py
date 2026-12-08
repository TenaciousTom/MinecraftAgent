"""Structured health parsing, threshold evaluation, and foreground polling."""

from __future__ import annotations

import math
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, TextIO


MIN_WATCH_INTERVAL = 5
MAX_WATCH_INTERVAL = 3600


def validate_interval(value: int | str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"interval must be between {MIN_WATCH_INTERVAL} and {MAX_WATCH_INTERVAL} seconds")
    try:
        interval = int(value)
    except (TypeError, ValueError) as error:
        raise ValueError(
            f"interval must be between {MIN_WATCH_INTERVAL} and {MAX_WATCH_INTERVAL} seconds"
        ) from error
    if str(value).strip() != str(interval) or not MIN_WATCH_INTERVAL <= interval <= MAX_WATCH_INTERVAL:
        raise ValueError(
            f"interval must be between {MIN_WATCH_INTERVAL} and {MAX_WATCH_INTERVAL} seconds"
        )
    return interval


@dataclass(frozen=True)
class HealthThresholds:
    max_memory_used_percent: float = 90.0
    max_disk_used_percent: float = 90.0
    max_load_average_1m: float = 5.0

    def __post_init__(self) -> None:
        for name in ("max_memory_used_percent", "max_disk_used_percent"):
            value = getattr(self, name)
            if isinstance(value, bool) or not math.isfinite(value) or not 0 <= value <= 100:
                raise ValueError(f"{name} must be between 0 and 100")
        value = self.max_load_average_1m
        if isinstance(value, bool) or not math.isfinite(value) or not 0 < value <= 1000:
            raise ValueError("max_load_average_1m must be greater than 0 and at most 1000")


@dataclass
class HealthObservation:
    observed_at_utc: str
    readings: dict[str, Any]
    issues: dict[str, str]

    def as_dict(self) -> dict[str, Any]:
        return {
            "observed_at_utc": self.observed_at_utc,
            "readings": self.readings,
            "issues": self.issues,
        }


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_health_observation(
    result: Any, observed_at_utc: str | None = None
) -> HealthObservation:
    readings: dict[str, Any] = {}
    issues: dict[str, str] = {}
    raw_values: dict[str, str] = {}
    duplicate_keys: set[str] = set()

    if not isinstance(result, dict):
        result = {}
        issues["observation"] = "adapter result was not an object"
    if result.get("success") is not True:
        issues["observation"] = str(result.get("error") or "remote health observation failed")

    output = result.get("output")
    if not isinstance(output, str):
        issues["output"] = "health output was missing or not text"
        output = ""
    for line_number, line in enumerate(output.splitlines(), start=1):
        if not line:
            continue
        key, separator, value = line.partition("=")
        if not separator or not key:
            issues["output"] = f"malformed or duplicate health output at line {line_number}"
            continue
        if key in duplicate_keys:
            continue
        if key in raw_values:
            raw_values.pop(key)
            duplicate_keys.add(key)
            issues[key] = "reading was duplicated"
            continue
        raw_values[key] = value.strip()

    expected_keys = {
        "uptime_seconds",
        "load_average",
        "memory_total_bytes",
        "memory_available_bytes",
        "swap_total_bytes",
        "swap_free_bytes",
        "root_disk_total_bytes",
        "root_disk_used_bytes",
        "root_disk_used_percent",
        "service_state",
        "java_process_count",
        "minecraft_port_listening",
    }
    for key in raw_values.keys() - expected_keys:
        issues[key] = "unexpected health output field"

    def integer(name: str, *, minimum: int = 0) -> int | None:
        raw = raw_values.get(name)
        if raw is None:
            issues.setdefault(name, "reading is missing")
            return None
        try:
            value = int(raw)
        except ValueError:
            issues[name] = "reading is not an integer"
            return None
        if value < minimum:
            issues[name] = f"reading must be at least {minimum}"
            return None
        readings[name] = value
        return value

    def percentage(name: str) -> float | None:
        raw = raw_values.get(name)
        if raw is None:
            issues.setdefault(name, "reading is missing")
            return None
        try:
            value = float(raw)
        except ValueError:
            issues[name] = "reading is not numeric"
            return None
        if not math.isfinite(value) or not 0 <= value <= 100:
            issues[name] = "reading must be between 0 and 100 percent"
            return None
        readings[name] = value
        return value

    integer("uptime_seconds")
    load_raw = raw_values.get("load_average")
    if load_raw is None:
        issues["load_average"] = "reading is missing"
    else:
        try:
            load = [float(item) for item in load_raw.split(",")]
            if len(load) != 3 or any(not math.isfinite(item) or item < 0 for item in load):
                raise ValueError
        except ValueError:
            issues["load_average"] = "reading must contain three non-negative numbers"
        else:
            readings["load_average"] = load

    memory_total = integer("memory_total_bytes", minimum=1)
    memory_available = integer("memory_available_bytes")
    if memory_total is not None and memory_available is not None:
        if memory_available > memory_total:
            readings.pop("memory_available_bytes", None)
            issues["memory_available_bytes"] = "reading exceeds total memory"
        else:
            readings["memory_used_percent"] = (
                100.0 * (memory_total - memory_available) / memory_total
            )
    swap_total = integer("swap_total_bytes")
    swap_free = integer("swap_free_bytes")
    if swap_total is not None and swap_free is not None and swap_free > swap_total:
        readings.pop("swap_free_bytes", None)
        issues["swap_free_bytes"] = "reading exceeds total swap"
    disk_total = integer("root_disk_total_bytes", minimum=1)
    disk_used = integer("root_disk_used_bytes")
    disk_percent = percentage("root_disk_used_percent")
    if disk_total is not None and disk_used is not None and disk_used > disk_total:
        readings.pop("root_disk_used_bytes", None)
        readings.pop("root_disk_used_percent", None)
        issues["root_disk_used_bytes"] = "reading exceeds total root disk size"
        issues["root_disk_used_percent"] = "disk percentage was not trusted because byte totals conflict"
    elif (
        disk_total is not None
        and disk_used is not None
        and disk_percent is not None
        and abs((100.0 * disk_used / disk_total) - disk_percent) > 1.1
    ):
        readings.pop("root_disk_used_percent", None)
        issues["root_disk_used_percent"] = "percentage conflicts with byte totals"

    service_state = raw_values.get("service_state")
    if service_state:
        readings["service_state"] = service_state.lower()
    else:
        issues["service_state"] = "reading is missing or blank"
    integer("java_process_count")
    port_state = raw_values.get("minecraft_port_listening", "").lower()
    if port_state in ("true", "false"):
        readings["minecraft_port_listening"] = port_state == "true"
    else:
        issues["minecraft_port_listening"] = "reading must be true or false"

    return HealthObservation(
        observed_at_utc=observed_at_utc or _utc_timestamp(),
        readings=readings,
        issues=issues,
    )


def evaluate_health(
    observation: HealthObservation, thresholds: HealthThresholds
) -> list[str]:
    readings = observation.readings
    alerts: list[str] = []
    memory_used = readings.get("memory_used_percent")
    if memory_used is not None and memory_used >= thresholds.max_memory_used_percent:
        available = readings.get("memory_available_bytes")
        detail = (
            f"; {available / (1024 * 1024):.0f} MiB available"
            if available is not None
            else ""
        )
        alerts.append(
            f"Memory use is {memory_used:.1f}% (threshold "
            f"{thresholds.max_memory_used_percent:.1f}%){detail}. Review host memory "
            "and configured JVM heap."
        )

    disk_used = readings.get("root_disk_used_percent")
    if disk_used is not None and disk_used >= thresholds.max_disk_used_percent:
        alerts.append(
            f"Root disk use is {disk_used:.1f}% (threshold "
            f"{thresholds.max_disk_used_percent:.1f}%). Inspect disk usage and the "
            "read-only backup inventory."
        )

    load = readings.get("load_average")
    if load and load[0] >= thresholds.max_load_average_1m:
        alerts.append(
            f"1-minute load average is {load[0]:.2f} (threshold "
            f"{thresholds.max_load_average_1m:.2f}). Review recent logs and performance "
            "evidence before attributing a cause."
        )

    state = readings.get("service_state")
    if state is not None and state != "active":
        alerts.append(
            f"Minecraft service state is {state!r}, not active. Review startup logs "
            "and the service observation."
        )
    process_count = readings.get("java_process_count")
    if process_count is not None and process_count == 0:
        alerts.append("No Java process was observed. Review service state and startup logs.")
    if readings.get("minecraft_port_listening") is False:
        alerts.append(
            "No listener was observed on the default Minecraft port 25565. Review service "
            "state and recent startup logs."
        )
    return alerts


def render_health_report(
    observation: HealthObservation,
    thresholds: HealthThresholds,
    stream: TextIO = sys.stdout,
) -> None:
    print(f"[{observation.observed_at_utc}] Read-only health poll", file=stream)
    for name in (
        "uptime_seconds",
        "load_average",
        "memory_used_percent",
        "root_disk_used_percent",
        "service_state",
        "java_process_count",
        "minecraft_port_listening",
    ):
        if name in observation.readings:
            print(f"  {name}: {observation.readings[name]}", file=stream)
    alerts = evaluate_health(observation, thresholds)
    for alert in alerts:
        print(f"  ALERT: {alert}", file=stream)
    for name, issue in observation.issues.items():
        print(f"  INCOMPLETE: {name}: {issue}", file=stream)
    if not alerts and not observation.issues:
        print("  No threshold alerts.", file=stream)


def run_watch(
    adapter: Any,
    interval_seconds: int,
    thresholds: HealthThresholds,
    *,
    max_polls: int | None = None,
    sleep: Callable[[float], None] = time.sleep,
    stream: TextIO = sys.stdout,
) -> None:
    interval = validate_interval(interval_seconds)
    if max_polls is not None and max_polls < 1:
        raise ValueError("max_polls must be positive")
    polls = 0
    while max_polls is None or polls < max_polls:
        try:
            result = adapter.invoke("get_server_health", {})
        except RuntimeError as error:
            print(f"[{_utc_timestamp()}] POLL FAILED: {error}", file=stream)
        else:
            observation = parse_health_observation(result)
            render_health_report(observation, thresholds, stream)
        polls += 1
        if max_polls is None or polls < max_polls:
            sleep(interval)
