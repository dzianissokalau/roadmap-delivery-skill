"""Local writer contention in disposable Git projects."""

import concurrent.futures
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from roadmap_delivery.alerts import write_alert
from roadmap_delivery.progress import ProgressSignatureError, _recording_lock
from tests.fixtures.public_readiness.offline import cli, init_repo, offline_env


class ConcurrentLocks(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.root = base / "repo"
        self.env = offline_env(base)
        init_repo(self.root, self.env)
        self.command("wizard", "--cadence", "manual", "--initial-model", "fixture-model", "--write")
        self.directory = self.root / "automation/fixture"
        self.state = self.directory / "delivery_state.json"

    def command(self, name, *args):
        result = cli(self.root, self.env, name, "--roadmap-slug", "fixture", *args, "--json")
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        return json.loads(result.stdout)

    def test_recording_lock_refuses_symlink(self):
        target = self.directory / "other"
        (self.directory / ".progress.lock").symlink_to(target)
        with self.assertRaises(ProgressSignatureError), _recording_lock(self.state):
            self.fail("Unexpected lock on a symlink")
        self.assertFalse(target.exists())

    def test_simultaneous_alert_and_transition_locking(self):
        self.command("progress", "--start-run", "--run-id", "one")
        alert = ("alert", "--kind", "blocked", "--timestamp", "2026-03-01T00:00:00Z", "--reason")
        finish = ("progress", "--record-run", "--run-id", "one")
        calls = [(*alert, "first"), (*alert, "second"), finish, finish]
        barrier = threading.Barrier(len(calls))

        def invoke(args):
            barrier.wait(timeout=10)
            return self.command(*args)

        with concurrent.futures.ThreadPoolExecutor(max_workers=len(calls)) as pool:
            first, second, *outcomes = pool.map(invoke, calls)
        self.assertCountEqual([r["duplicate"] for r in outcomes], [True, False])
        state = json.loads(self.state.read_text())
        self.assertEqual((state["run_count"], state["stalled_run_count"]), (1, 1))
        self.assertEqual(state["progress_accounting"]["revision"], 2)
        self.assertIsNone(state["active_run"])
        self.assertNotEqual(first["alert_file"], second["alert_file"])
        self.assertIn(state["last_operator_alert"]["reason"], ("first", "second"))
        log = (self.directory / "delivery_log.md").read_text()
        for result, reason in ((first, "first"), (second, "second")):
            self.assertIn(reason, Path(result["alert_file"]).read_text())
            self.assertEqual(log.count(result["alert_file_relative"]), 1)
        events = (self.directory / "automation_run_log.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(line)["event_type"] for line in events], ["run_started", "run_completed"])

    def test_alert_holds_recording_lock_before_read_and_does_not_publish_failed_write(self):
        from roadmap_delivery.state import load_json_object
        saved = self.state.read_bytes()
        log = self.directory / "delivery_log.md"
        history = log.read_bytes()

        def assert_locked(path):
            with patch("roadmap_delivery.progress.time.monotonic", side_effect=[0, 2]):
                with self.assertRaisesRegex(ProgressSignatureError, "Another writer"):
                    with _recording_lock(path):
                        self.fail("alert read outside recording lock")
            return load_json_object(path)

        with patch("roadmap_delivery.alerts.load_json_object", side_effect=assert_locked) as reader, \
                patch("roadmap_delivery.alerts.atomic_write_text", side_effect=OSError("full")):
            with self.assertRaisesRegex(RuntimeError, "full"):
                write_alert(self.root, self.state, kind="blocked", reason="missing input")
            reader.assert_called_once()
        self.assertEqual(self.state.read_bytes(), saved)
        self.assertEqual(log.read_bytes(), history)
        self.assertFalse(list((self.directory / "alerts").glob("*.md")))
