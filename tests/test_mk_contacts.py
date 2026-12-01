"""build_mk_contacts must degrade, not die, on a flaky Knesset endpoint.

Regression pin for run 46617196070 (2026-12-01): a single MkLobby
read-timeout raised out of main(), failed the whole "K26 people
layers" step, and blocked committees/protocols/plenum/events/R2
publish for that run — while a good k26_contacts.json was already
published and contacts barely change. The builder now retries, then
keeps the previous snapshot and exits 0. A verified era mismatch is
still a hard refusal (exit 1, nothing written).
"""
import importlib.util
import io
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

spec = importlib.util.spec_from_file_location("build_mk_contacts", ROOT / "build_mk_contacts.py")
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body


class FetchJsonTest(unittest.TestCase):
    def setUp(self):
        sleep = mock.patch.object(mod.time, "sleep", lambda *_: None)
        sleep.start()
        self.addCleanup(sleep.stop)

    def test_retries_transient_timeout_then_succeeds(self):
        calls = []

        def flaky(req, timeout=None):
            calls.append(1)
            if len(calls) < 3:
                raise TimeoutError("The read operation timed out")
            return FakeResponse({"value": [{"KnessetNum": 26}]})

        with mock.patch("urllib.request.urlopen", flaky):
            self.assertEqual(mod.fetch_json("https://example.invalid/x"),
                             {"value": [{"KnessetNum": 26}]})
        self.assertEqual(len(calls), 3)

    def test_returns_none_after_exhaustion_instead_of_raising(self):
        def dead(req, timeout=None):
            raise TimeoutError("The read operation timed out")

        with mock.patch("urllib.request.urlopen", dead), \
                mock.patch("sys.stderr", io.StringIO()):
            self.assertIsNone(mod.fetch_json("https://example.invalid/x"))


class MainDegradesTest(unittest.TestCase):
    def run_main(self, fetch):
        with mock.patch.object(mod, "fetch_json", fetch), \
                mock.patch.object(sys, "argv", ["build_mk_contacts.py", "--knesset", "26"]), \
                mock.patch("sys.stderr", io.StringIO()):
            return mod.main()

    def test_lobby_timeout_keeps_previous_and_exits_0(self):
        def fetch(url, timeout=60):
            return {"value": [{"KnessetNum": 26}]} if "KnessetDates" in url else None

        self.assertEqual(self.run_main(fetch), 0)

    def test_era_check_timeout_writes_nothing_and_exits_0(self):
        self.assertEqual(self.run_main(lambda url, timeout=60: None), 0)

    def test_empty_roster_keeps_previous_and_exits_0(self):
        def fetch(url, timeout=60):
            return {"value": [{"KnessetNum": 26}]} if "KnessetDates" in url else {"mks": []}

        self.assertEqual(self.run_main(fetch), 0)

    def test_verified_era_mismatch_still_refused(self):
        def fetch(url, timeout=60):
            return {"value": [{"KnessetNum": 25}]} if "KnessetDates" in url else {"mks": []}

        self.assertEqual(self.run_main(fetch), 1)


if __name__ == "__main__":
    unittest.main()
