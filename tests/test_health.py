import io
import unittest
from unittest.mock import patch

from minecraft_agent.agent import _dispatch_tool
from minecraft_agent.health import (
    MAX_WATCH_INTERVAL,
    MIN_WATCH_INTERVAL,
    HealthThresholds,
    evaluate_health,
    parse_health_observation,
    run_watch,
    validate_interval,
)


HEALTH_OUTPUT = """\
uptime_seconds=86400
load_average=5.0,4.0,3.0
memory_total_bytes=1000
memory_available_bytes=100
swap_total_bytes=500
swap_free_bytes=400
root_disk_total_bytes=10000
root_disk_used_bytes=9000
root_disk_used_percent=90
service_state=active
java_process_count=1
minecraft_port_listening=true
"""


class HealthParsingTests(unittest.TestCase):
    def test_normalizes_health_readings_and_preserves_timestamp(self):
        observation = parse_health_observation(
            {"success": True, "output": HEALTH_OUTPUT},
            observed_at_utc="2026-12-07T12:00:00Z",
        )

        self.assertEqual(observation.observed_at_utc, "2026-12-07T12:00:00Z")
        self.assertEqual(observation.readings["uptime_seconds"], 86400)
        self.assertEqual(observation.readings["memory_used_percent"], 90.0)
        self.assertEqual(observation.readings["root_disk_used_percent"], 90.0)
        self.assertEqual(observation.readings["minecraft_port_listening"], True)
        self.assertEqual(observation.issues, {})

    def test_thresholds_alert_at_boundary_and_not_below_it(self):
        thresholds = HealthThresholds(90, 90, 5)
        observation = parse_health_observation({"success": True, "output": HEALTH_OUTPUT})

        alerts = evaluate_health(observation, thresholds)
        self.assertEqual(len(alerts), 3)
        self.assertTrue(any("Memory use" in alert for alert in alerts))
        self.assertTrue(any("Root disk use" in alert for alert in alerts))
        self.assertTrue(any("load average" in alert for alert in alerts))

        below_threshold = HEALTH_OUTPUT.replace(
            "memory_available_bytes=100", "memory_available_bytes=101"
        ).replace("root_disk_used_percent=90", "root_disk_used_percent=89")
        below_threshold = below_threshold.replace("load_average=5.0,4.0,3.0", "load_average=4.9,4.0,3.0")
        self.assertEqual(
            evaluate_health(
                parse_health_observation({"success": True, "output": below_threshold}),
                thresholds,
            ),
            [],
        )

    def test_malformed_and_missing_values_are_reported_without_threshold_guessing(self):
        output = HEALTH_OUTPUT.replace("memory_available_bytes=100", "memory_available_bytes=unknown")
        output = output.replace("root_disk_used_percent=90", "root_disk_used_percent=101")
        output = output.replace("minecraft_port_listening=true", "minecraft_port_listening=yes")
        output = output.replace("load_average=5.0,4.0,3.0", "load_average=4.9,4.0,3.0")
        output = "\n".join(line for line in output.splitlines() if not line.startswith("service_state="))
        observation = parse_health_observation({"success": True, "output": output})

        self.assertIn("memory_available_bytes", observation.issues)
        self.assertIn("root_disk_used_percent", observation.issues)
        self.assertIn("service_state", observation.issues)
        self.assertIn("minecraft_port_listening", observation.issues)
        self.assertNotIn("memory_used_percent", observation.readings)
        self.assertNotIn("root_disk_used_percent", observation.readings)
        self.assertEqual(evaluate_health(observation, HealthThresholds()), [])

    def test_missing_output_and_failed_observation_remain_explicit(self):
        observation = parse_health_observation({"success": False, "error": "SSH failed"})

        self.assertEqual(observation.issues["observation"], "SSH failed")
        self.assertEqual(observation.issues["output"], "health output was missing or not text")
        self.assertIn("uptime_seconds", observation.issues)
        self.assertEqual(evaluate_health(observation, HealthThresholds()), [])

    def test_conflicting_disk_values_do_not_trigger_a_threshold_alert(self):
        output = HEALTH_OUTPUT.replace("root_disk_used_bytes=9000", "root_disk_used_bytes=12000")
        observation = parse_health_observation({"success": True, "output": output})

        self.assertIn("root_disk_used_bytes", observation.issues)
        self.assertNotIn("root_disk_used_percent", observation.readings)
        self.assertFalse(any("Root disk use" in alert for alert in evaluate_health(observation, HealthThresholds())))

    def test_later_duplicate_readings_never_restore_threshold_input(self):
        output = HEALTH_OUTPUT.replace(
            "memory_available_bytes=100",
            "memory_available_bytes=100\nmemory_available_bytes=100\nmemory_available_bytes=0",
        )
        observation = parse_health_observation({"success": True, "output": output})

        self.assertEqual(observation.issues["memory_available_bytes"], "reading was duplicated")
        self.assertNotIn("memory_available_bytes", observation.readings)
        self.assertNotIn("memory_used_percent", observation.readings)
        self.assertFalse(any("Memory use" in alert for alert in evaluate_health(observation, HealthThresholds())))


class WatchTests(unittest.TestCase):
    def test_interval_bounds_and_bad_values(self):
        self.assertEqual(validate_interval(MIN_WATCH_INTERVAL), MIN_WATCH_INTERVAL)
        self.assertEqual(validate_interval(MAX_WATCH_INTERVAL), MAX_WATCH_INTERVAL)
        for value in (MIN_WATCH_INTERVAL - 1, MAX_WATCH_INTERVAL + 1, "5.5", True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_interval(value)

    def test_watch_polls_in_foreground_and_prints_alerts(self):
        class FakeAdapter:
            def __init__(self):
                self.calls = 0

            def invoke(self, operation, arguments):
                self.calls += 1
                self.assertion = (operation, arguments)
                return {"success": True, "output": HEALTH_OUTPUT}

        adapter = FakeAdapter()
        delays = []
        output = io.StringIO()
        run_watch(
            adapter,
            5,
            HealthThresholds(80, 80, 4),
            max_polls=2,
            sleep=delays.append,
            stream=output,
        )

        self.assertEqual(adapter.calls, 2)
        self.assertEqual(adapter.assertion, ("get_server_health", {}))
        self.assertEqual(delays, [5])
        self.assertIn("ALERT: Memory use", output.getvalue())
        self.assertIn("ALERT: Root disk use", output.getvalue())
        self.assertIn("ALERT: 1-minute load average", output.getvalue())

    def test_watch_reports_failed_poll_and_continues(self):
        class FlakyAdapter:
            def __init__(self):
                self.calls = 0

            def invoke(self, operation, arguments):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("PowerShell adapter timed out")
                return {"success": True, "output": HEALTH_OUTPUT}

        adapter = FlakyAdapter()
        output = io.StringIO()
        run_watch(
            adapter,
            5,
            HealthThresholds(),
            max_polls=2,
            sleep=lambda _: None,
            stream=output,
        )

        self.assertEqual(adapter.calls, 2)
        self.assertIn("POLL FAILED: PowerShell adapter timed out", output.getvalue())
        self.assertIn("Read-only health poll", output.getvalue())

    def test_invalid_thresholds_are_rejected(self):
        for values in (
            {"max_memory_used_percent": -1},
            {"max_disk_used_percent": 101},
            {"max_load_average_1m": 0},
            {"max_load_average_1m": float("inf")},
        ):
            with self.subTest(values=values), self.assertRaises(ValueError):
                HealthThresholds(**values)


class SourceAttributionTests(unittest.TestCase):
    def test_health_tool_result_contains_structured_observation_source(self):
        class FakeAdapter:
            def invoke(self, operation, arguments):
                return {"success": True, "output": HEALTH_OUTPUT}

        with patch("minecraft_agent.agent._utc_now", return_value="2026-12-07T12:00:00Z"):
            result = _dispatch_tool("get_server_health", {}, FakeAdapter())

        self.assertEqual(result["source"]["kind"], "remote server observation")
        self.assertEqual(result["source"]["tool"], "get_server_health")
        self.assertEqual(result["observed_at_utc"], "2026-12-07T12:00:00Z")
        self.assertEqual(result["readings"]["memory_used_percent"], 90.0)

    def test_public_reference_result_keeps_exact_citable_url(self):
        url = "https://docs.neoforged.net/docs/"
        with patch(
            "minecraft_agent.agent.fetch_reference_page",
            return_value={"success": True, "url": url, "title": "NeoForge Docs"},
        ):
            result = _dispatch_tool("fetch_reference_page", {"url": url}, adapter=None)

        self.assertEqual(result["source_url"], url)

    def test_troubleshooting_prompt_requires_evidence_and_citable_sources(self):
        from minecraft_agent.agent import _system_prompt

        prompt = _system_prompt()
        self.assertIn("Evidence", prompt)
        self.assertIn("Hypotheses", prompt)
        self.assertIn("exact `url` field", prompt)


if __name__ == "__main__":
    unittest.main()
