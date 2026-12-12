"""Pure-core synthetic checks; no app imports or real device metadata."""

import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import unittest
import weakref

from core import diagnostics


FIXTURES = Path(__file__).resolve().parents[2] / "docs/beta-diagnostics/fixtures"


class Clock:
    seconds = 1000.0

    def __call__(self):
        return self.seconds


class DiagnosticBufferTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.buffer = diagnostics.DiagnosticBuffer(clock=self.clock)

    def export(self, **fields):
        return self.buffer.export(platform="macos", **fields)

    def event(self, **fields):
        self.buffer.record(code="connection_transition", **fields)

    def test_disconnected_metadata_and_default_off_events(self):
        self.event(to_state="connected")
        self.assertEqual(self.export(), {
            "schema_version": 1,
            "producer": {
                "platform": "macos", "app_version": None, "app_build": None,
                "os_version": None, "device_category": "desktop", "feature": "unknown",
                "mode": "unknown", "last_connection_outcome": "unknown", "wire_version": None,
            },
            "desktops": [],
        })

    def test_relative_time_uses_first_retained_event_and_observation_end(self):
        self.event(from_state="disconnected", to_state="connecting")
        self.clock.seconds += 1.25
        self.event(to_state="connected", duration_ms=1250)
        self.clock.seconds += 0.25
        result = self.export(include_diagnostics=True)["diagnostics"]
        self.assertEqual(result["window_ms"], 1500)
        self.assertEqual([e["elapsed_ms"] for e in result["events"]], [0, 1250])
        self.assertEqual(result["events"][1]["duration_ms"], 1250)
        self.assertEqual(result["dropped_events"], 0)

    def test_count_evicts_oldest_and_rebases_without_exposing_uptime(self):
        for number in range(130):
            self.clock.seconds = 1000 + number
            self.event(count=number)
        result = self.export(include_diagnostics=True)["diagnostics"]
        self.assertEqual(len(result["events"]), 128)
        self.assertEqual(result["events"][0]["count"], 2)
        self.assertEqual(result["events"][0]["elapsed_ms"], 0)
        self.assertEqual(result["events"][-1]["elapsed_ms"], 127000)
        self.assertEqual(result["window_ms"], 127000)
        self.assertEqual(result["dropped_events"], 2)

    def test_age_expiry_runs_on_record_and_export_even_with_diagnostics_off(self):
        self.event()
        self.clock.seconds += 300
        self.assertEqual(len(self.export(include_diagnostics=True)["diagnostics"]["events"]), 1)
        self.clock.seconds += 0.001
        self.export()
        self.assertEqual(self.export(include_diagnostics=True)["diagnostics"], {
            "window_ms": 0, "dropped_events": 1, "events": [],
        })
        self.event(count=2)
        self.clock.seconds += 301
        self.event(count=3)
        result = self.export(include_diagnostics=True)["diagnostics"]
        self.assertEqual([e["count"] for e in result["events"]], [3])
        self.assertEqual(result["dropped_events"], 2)
        self.assertEqual(result["window_ms"], 0)

    def test_counts_and_durations_saturate_at_collection(self):
        self.event(count=10**100, duration_ms=10**100)
        self.event(count=-1, duration_ms=-1)
        for value in (True, 1.5, float("nan"), float("inf"), "654321", {}, None):
            self.event(count=value, duration_ms=value)
        events = self.export(include_diagnostics=True)["diagnostics"]["events"]
        self.assertEqual((events[0]["count"], events[0]["duration_ms"]), (10000, 300000))
        self.assertTrue(all((e["count"], e["duration_ms"]) == (0, 0) for e in events[1:]))
        for _ in range(10200):
            self.event()
        self.assertEqual(self.export(include_diagnostics=True)["diagnostics"]["dropped_events"], 10000)

    def test_snapshots_are_detached_and_opt_out_removes_events(self):
        self.event(count=2)
        first = self.export(include_diagnostics=True)
        frozen = json.dumps(first)
        self.event(count=3)
        self.assertEqual(json.dumps(first), frozen)
        first["diagnostics"]["events"][0]["error"] = "SYNTHETIC_EXCEPTION"
        first["producer"]["app_version"] = "SYNTHETIC_PERSON"
        second = self.export(include_diagnostics=True)
        self.assertEqual(second["diagnostics"]["events"][0]["error"], "none")
        self.assertIsNone(second["producer"]["app_version"])
        self.assertNotIn("diagnostics", self.export(include_diagnostics=False))

    def test_every_event_code_works_but_arbitrary_codes_are_rejected(self):
        for code in ("connection_transition", "pairing_result", "permission_result", "operation_summary"):
            self.buffer.record(code=code)
        self.assertEqual(len(self.export(include_diagnostics=True)["diagnostics"]["events"]), 4)
        for code in ("SYNTHETIC_RAW_LOG", None, {}, True):
            with self.assertRaisesRegex(ValueError, "^Invalid diagnostic event code$"):
                self.buffer.record(code=code)

    def test_only_desktop_platforms_and_explicit_boolean_consent_are_accepted(self):
        for platform in ("macos", "windows", "linux"):
            self.assertEqual(self.buffer.export(platform=platform)["producer"]["platform"], platform)
        for platform in ("ios", "SYNTHETIC_PERSON", {}, None):
            with self.assertRaisesRegex(ValueError, "^Invalid desktop platform$"):
                self.buffer.export(platform=platform)
        for consent in (1, "true", {}, None):
            with self.assertRaisesRegex(ValueError, "^Invalid diagnostics selection$"):
                self.export(include_diagnostics=consent)

    def test_version_fixtures_and_strict_local_metadata_formats(self):
        for case in json.loads((FIXTURES / "version-cases.json").read_text(encoding="utf-8")):
            with self.subTest(case=case["case"]):
                producer = self.export(app_version=case["input_app"])["producer"]
                self.assertEqual(producer["app_version"], case["expected"]["app_version"])
        producer = self.export(app_version="1.5.0-rc.1", app_build="123", os_version="27.0.1",
                               wire_version=6, feature="pairing", mode="pad",
                               last_connection_outcome="never_attempted")["producer"]
        self.assertEqual((producer["app_version"], producer["app_build"], producer["os_version"],
                          producer["wire_version"]), ("1.5.0-rc.1", "123", "27.0.1", 6))
        for field, values in {
            "app_version": ("1.0\n", "6", "192.0.2.17", "1.0+private", "9" * 40),
            "app_build": ("42\n", 42, True, "9" * 13),
            "os_version": ("27.0\n", "Android 17", "9" * 20),
            "wire_version": ("6", True, 0, 256, 6.0),
        }.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    self.assertIsNone(self.export(**{field: value})["producer"][field])

    def test_forbidden_fixture_cannot_enter_named_scalar_fields_or_extra_keys(self):
        forbidden = json.loads((FIXTURES / "forbidden-values.json").read_text(encoding="utf-8"))
        for key, value in forbidden.items():
            with self.subTest(key=key):
                with self.assertRaises(TypeError):
                    self.buffer.record(code="operation_summary", **{key: value})
                with self.assertRaises(TypeError):
                    self.export(**{key: value})
                self.event(feature=value, from_state=value, to_state=value, error=value,
                           count=value, duration_ms=value)
                fields = {name: value for name in ("app_version", "app_build", "os_version",
                                                   "feature", "mode", "last_connection_outcome", "wire_version")}
                # Numeric code text can resemble a build/OS release; provenance must be
                # supplied by callers, so poison those fields with their source object too.
                if key == "pairing_code":
                    fields["app_build"] = forbidden
                    fields["os_version"] = forbidden
                payload = self.export(include_diagnostics=True, **fields)
                encoded = json.dumps(payload)
                self.assertNotIn(value, encoded)
                self.assertIsNone(payload["producer"]["app_version"])
                self.assertIsNone(payload["producer"]["app_build"])
                self.assertIsNone(payload["producer"]["os_version"])
                self.assertEqual(payload["diagnostics"]["events"][-1]["error"], "unknown")

    def test_source_objects_are_never_serialised_or_retained(self):
        class Poison:
            def __str__(self):
                raise AssertionError("source object was converted to text")

        poison = Poison()
        self.event(feature=poison, from_state=poison, to_state=poison, error=poison,
                   count=poison, duration_ms=poison)
        payload = self.export(include_diagnostics=True, app_version=poison, app_build=poison,
                              os_version=poison, feature=poison, mode=poison,
                              last_connection_outcome=poison, wire_version=poison)
        self.assertEqual(payload["producer"]["feature"], "unknown")
        self.assertEqual(payload["diagnostics"]["events"][0]["count"], 0)
        json.dumps(payload, allow_nan=False)
        reference = weakref.ref(poison)
        del poison
        self.assertIsNone(reference())

    def test_clock_regression_cannot_reorder_events_or_make_negative_windows(self):
        self.event()
        self.clock.seconds += 2
        self.event()
        self.clock.seconds -= 1
        self.event()
        result = self.export(include_diagnostics=True)["diagnostics"]
        self.assertEqual([e["elapsed_ms"] for e in result["events"]], [0, 2000, 2000])
        self.assertEqual(result["window_ms"], 2000)

    def test_concurrent_records_and_exports_preserve_bounds_and_accounting(self):
        def worker(_):
            for _ in range(100):
                self.event()
                payload = self.export(include_diagnostics=True)["diagnostics"]
                self.assertLessEqual(len(payload["events"]), 128)
                self.assertTrue(all(0 <= e["elapsed_ms"] <= payload["window_ms"] for e in payload["events"]))

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(worker, range(8)))
        result = self.export(include_diagnostics=True)["diagnostics"]
        self.assertEqual(len(result["events"]), 128)
        self.assertEqual(result["dropped_events"], 672)

    def test_every_constructed_export_conforms_to_b09a_schema(self):
        from jsonschema import Draft202012Validator

        schema = json.loads((FIXTURES.parent / "diagnostic.schema.json").read_text(encoding="utf-8"))
        validator = Draft202012Validator(schema)
        for code in schema["$defs"]["event"]["properties"]["code"]["enum"]:
            for feature in schema["$defs"]["feature"]["enum"]:
                for state in schema["$defs"]["state"]["enum"]:
                    for error in schema["$defs"]["error"]["enum"]:
                        self.buffer.record(code=code, feature=feature, from_state=state, to_state=state,
                                           error=error, count=10001, duration_ms=300001)
                # Validate before later codes/features can be evicted from the ring.
                validator.validate(self.export(include_diagnostics=True, feature=feature))
        for platform in ("macos", "windows", "linux"):
            for selected in (True, False):
                validator.validate(self.buffer.export(platform=platform, include_diagnostics=selected,
                                                       app_version="1.5.0-rc.1", app_build="123",
                                                       os_version="27.0.1", wire_version=6))
        self.clock.seconds += 301
        validator.validate(self.export(include_diagnostics=True))

    def test_empty_buffer_and_worst_case_serialised_export_fit_contract_limit(self):
        self.assertEqual(self.export(include_diagnostics=True)["diagnostics"], {
            "window_ms": 0, "dropped_events": 0, "events": [],
        })
        for _ in range(128):
            self.event(feature="air_mouse", from_state="disconnected", to_state="reconnecting",
                       error="authentication_failed", count=10000, duration_ms=300000)
        self.clock.seconds += 300
        encoded = json.dumps(self.export(include_diagnostics=True), allow_nan=False).encode("utf-8")
        self.assertLessEqual(len(encoded), 65536)


if __name__ == "__main__":
    unittest.main()
