import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from roadmap_delivery.reports import build_host_coverage_report


REPO_ROOT = Path(__file__).resolve().parents[1]
HOST_SMOKE = REPO_ROOT / "scripts" / "host_smoke.py"
NIGHTLY_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "host-smoke-nightly.yml"


class HostSmokeTests(unittest.TestCase):
    maxDiff = None

    def run_smoke(self, *args, env=None, allowed_returncodes=(0,)):
        proc = subprocess.run(
            [sys.executable, str(HOST_SMOKE), *args],
            cwd=REPO_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            check=False,
        )
        self.assertIn(proc.returncode, allowed_returncodes, proc.stderr or proc.stdout)
        try:
            return json.loads(proc.stdout)
        except json.JSONDecodeError as exc:
            raise AssertionError(proc.stderr or proc.stdout) from exc

    def check_by_name(self, report, name):
        for item in report["checks"]:
            if item["name"] == name:
                return item
        raise AssertionError(f"missing check {name!r}: {report['checks']!r}")

    def test_binary_help_cannot_support_scheduler_or_agent_evidence(self):
        for host in ("codex", "claude"):
            report = self.run_smoke("--host", host, "--isolated-home", "--" + host + "-binary", "/missing-fixture-binary", "--json")
            evidence = report["evidence"]
            self.assertEqual(evidence["offline_package"]["status"], "passed")
            self.assertEqual(evidence["binary_availability"]["status"], "skipped")
            self.assertEqual(evidence["offline_simulation"]["status"], "not_run")
            self.assertEqual(evidence["real_scheduler"]["status"], "skipped")
            self.assertEqual(evidence["independent_agent"]["status"], "skipped")
            self.assertTrue(evidence["real_scheduler"]["reason"])
            self.assertTrue(evidence["independent_agent"]["reason"])
            self.assertFalse(report["created_real_automation"])

    def test_git_setup_ignores_external_index_worktree_and_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp)
            index = outside / "unrelated-index"
            index.write_bytes(b"sentinel")
            config = outside / "unrelated-config"
            config.write_text("[invalid")
            for host in ("codex", "claude"):
                with self.subTest(host=host):
                    env = dict(os.environ, GIT_INDEX_FILE=str(index), GIT_DIR=str(outside / "git"),
                               GIT_WORK_TREE=tmp, GIT_CONFIG_GLOBAL=str(config))
                    result = self.run_smoke("--host", host, "--isolated-home", f"--{host}-binary",
                                            "/missing-fixture-binary", "--json", env=env)
                    self.assertEqual(result["offline_status"], "passed")
                    self.assertEqual(result["live_status"], "skipped")
                    self.assertEqual(index.read_bytes(), b"sentinel")
                    self.assertEqual(config.read_text(), "[invalid")
                    self.assertEqual(set(outside.iterdir()), {index, config})

    def test_ci_requires_offline_scenarios_on_supported_python(self):
        for name in ("ci.yml", "release-check.yml"):
            text = (REPO_ROOT / ".github/workflows" / name).read_text()
            if name == "ci.yml":
                self.assertIn("os: [ubuntu-latest, macos-latest]", text)
                self.assertIn("python: ['3.11', '3.12', '3.13', '3.14']", text)
                self.assertIn("runs-on: ${{ matrix.os }}", text)
                self.assertIn("python-version: ${{ matrix.python }}", text)
            else:
                self.assertIn("python-version: '3.12'", text)
            step = text.split("- name: Run mandatory offline behavioral acceptance", 1)[1].split("- name:", 1)[0]
            self.assertNotIn("if:", step)
            self.assertIn("PIP_NO_INDEX: '1'", step)
            for module in ("test_runtime_scenarios", "test_portable_install", "test_terminal_closeout", "test_runtime_migrations",
                           "test_host_smoke", "test_claude_hooks", "test_runtime_entrypoints",
                           "test_baseline_regressions", "test_release_builder", "test_quality_gates"):
                self.assertIn("tests." + module, step)

    def test_codex_smoke_reports_skipped_when_binary_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            active_home = Path(tmp) / "active-codex-home"
            active_home.mkdir()
            env = os.environ.copy()
            env["CODEX_HOME"] = str(active_home)
            missing_binary = str(Path(tmp) / "missing-codex")

            report = self.run_smoke(
                "--host",
                "codex",
                "--isolated-home",
                "--codex-binary",
                missing_binary,
                "--json",
                env=env,
            )

            self.assertEqual(report["status"], "skipped")
            self.assertEqual(report["offline_status"], "passed")
            self.assertEqual(report["live_status"], "skipped")
            self.assertFalse(report["active_codex_home_used"])
            self.assertFalse(report["created_real_automation"])
            self.assertEqual(self.check_by_name(report, "package_layout")["status"], "passed")
            self.assertEqual(self.check_by_name(report, "temporary_codex_home")["status"], "passed")
            self.assertEqual(self.check_by_name(report, "demo_fixture_validation")["status"], "passed")
            self.assertEqual(self.check_by_name(report, "codex_binary_help")["status"], "skipped")
            self.assertEqual(list(active_home.iterdir()), [])

    def test_codex_smoke_runs_fake_binary_inside_temporary_home(self):
        with tempfile.TemporaryDirectory() as tmp:
            active_home = Path(tmp) / "active-codex-home"
            active_home.mkdir()
            env_out = Path(tmp) / "codex-home-used.txt"
            fake_codex = Path(tmp) / "codex"
            fake_codex.write_text(
                "\n".join(
                    [
                        "#!/usr/bin/env python3",
                        "import os",
                        "from pathlib import Path",
                        "Path(__file__).with_name('codex-home-used.txt').write_text(",
                        "    os.environ.get('CODEX_HOME', ''), encoding='utf-8'",
                        ")",
                        "print('usage: codex fake')",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            fake_codex.chmod(0o755)
            env = os.environ.copy()
            env["CODEX_HOME"] = str(active_home)

            report = self.run_smoke(
                "--host",
                "codex",
                "--isolated-home",
                "--codex-binary",
                str(fake_codex),
                "--json",
                env=env,
            )

            self.assertEqual(report["status"], "passed")
            self.assertEqual(report["live_status"], "passed")
            self.assertEqual(report["evidence"]["binary_availability"]["scope"], "binary --help only")
            self.assertEqual(report["evidence"]["real_scheduler"]["status"], "skipped")
            self.assertEqual(report["evidence"]["independent_agent"]["status"], "skipped")
            self.assertEqual(self.check_by_name(report, "codex_binary_help")["status"], "passed")
            used_home = Path(env_out.read_text(encoding="utf-8"))
            self.assertEqual(used_home.name, ".codex")
            self.assertNotEqual(str(used_home), str(active_home))
            self.assertEqual(list(active_home.iterdir()), [])

    def test_codex_smoke_requires_isolated_home(self):
        report = self.run_smoke("--host", "codex", "--json", allowed_returncodes=(1,))

        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["offline_status"], "failed")
        self.assertEqual(self.check_by_name(report, "isolated_home")["reason"], "isolated_home_required")

    def test_claude_smoke_reports_skipped_when_binary_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            active_plugin_dir = Path(tmp) / "active-claude-plugins"
            active_plugin_dir.mkdir()
            env = os.environ.copy()
            env["CLAUDE_PLUGIN_DIR"] = str(active_plugin_dir)
            missing_binary = str(Path(tmp) / "missing-claude")

            report = self.run_smoke(
                "--host",
                "claude",
                "--isolated-home",
                "--claude-binary",
                missing_binary,
                "--json",
                env=env,
            )

            self.assertEqual(report["status"], "skipped")
            self.assertEqual(report["offline_status"], "passed")
            self.assertEqual(report["live_status"], "skipped")
            self.assertFalse(report["active_claude_config_used"])
            self.assertFalse(report["created_real_automation"])
            self.assertEqual(self.check_by_name(report, "plugin_layout")["status"], "passed")
            self.assertEqual(self.check_by_name(report, "plugin_manifest")["status"], "passed")
            self.assertEqual(self.check_by_name(report, "temporary_claude_plugin_dir")["status"], "passed")
            self.assertEqual(self.check_by_name(report, "demo_fixture_validation")["status"], "passed")
            self.assertEqual(self.check_by_name(report, "hook_guard")["status"], "passed")
            self.assertEqual(self.check_by_name(report, "claude_binary_help")["status"], "skipped")
            self.assertEqual(list(active_plugin_dir.iterdir()), [])

    def test_claude_smoke_runs_fake_binary_with_temporary_plugin_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            active_plugin_dir = Path(tmp) / "active-claude-plugins"
            active_plugin_dir.mkdir()
            env_out = Path(tmp) / "claude-plugin-dir-used.txt"
            fake_claude = Path(tmp) / "claude"
            fake_claude.write_text(
                "\n".join(
                    [
                        "#!/usr/bin/env python3",
                        "import os",
                        "from pathlib import Path",
                        "import sys",
                        "assert len(sys.argv) == 4 and sys.argv[1] == '--plugin-dir' and sys.argv[3] == '--help'",
                        "assert 'CLAUDE_PLUGIN_DIR' not in os.environ and 'SENTINEL' not in os.environ",
                        "root = Path(sys.argv[2])",
                        "assert (root / '.claude-plugin/plugin.json').is_file()",
                        "assert root.is_relative_to(Path.cwd())",
                        "Path(__file__).with_name('claude-plugin-dir-used.txt').write_text(str(root))",
                        "print('usage: claude fake')",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )
            fake_claude.chmod(0o755)
            env = os.environ.copy()
            env["CLAUDE_PLUGIN_DIR"] = str(active_plugin_dir)
            env["SENTINEL"] = "private"

            report = self.run_smoke(
                "--host",
                "claude",
                "--isolated-home",
                "--claude-binary",
                str(fake_claude),
                "--json",
                env=env,
            )

            self.assertEqual(report["status"], "passed")
            self.assertEqual(report["live_status"], "passed")
            self.assertEqual(self.check_by_name(report, "claude_binary_help")["status"], "passed")
            used_plugin_dir = Path(env_out.read_text(encoding="utf-8"))
            self.assertEqual(used_plugin_dir.name, "roadmap-delivery")
            self.assertFalse(used_plugin_dir.exists())
            self.assertNotEqual(str(used_plugin_dir), str(active_plugin_dir))
            self.assertEqual(list(active_plugin_dir.iterdir()), [])

    def test_claude_smoke_requires_isolated_home(self):
        report = self.run_smoke("--host", "claude", "--json", allowed_returncodes=(1,))

        self.assertEqual(report["status"], "failed")
        self.assertEqual(report["offline_status"], "failed")
        self.assertEqual(self.check_by_name(report, "isolated_home")["reason"], "isolated_home_required")

    def test_opt_in_nightly_workflow_runs_isolated_host_smoke(self):
        workflow = NIGHTLY_WORKFLOW.read_text(encoding="utf-8")

        required_snippets = (
            "workflow_dispatch:",
            "run_codex:",
            "run_claude:",
            "scripts/host_smoke.py",
            "--host codex",
            "--host claude",
            "--isolated-home",
            "build_host_coverage_report",
            "host-smoke-reports/host-coverage.json",
            "actions/upload-artifact@v4",
        )
        for snippet in required_snippets:
            with self.subTest(snippet=snippet):
                self.assertIn(snippet, workflow)
        self.assertNotIn("\n  schedule:", workflow)
        self.assertNotIn("${{ secrets.", workflow)
        self.assertNotIn("~/.codex", workflow)

    def test_host_coverage_report_uses_metadata_and_keeps_skips_visible(self):
        report = build_host_coverage_report(
            REPO_ROOT,
            smoke_reports=[
                {
                    "host": "codex",
                    "status": "skipped",
                    "offline_status": "passed",
                    "live_status": "skipped",
                    "checks": [
                        {
                            "name": "codex_binary_help",
                            "status": "skipped",
                            "summary": "Codex binary is not available on PATH.",
                            "reason": "codex_binary_not_found",
                        }
                    ],
                }
            ],
        )
        by_host = {item["host"]: item for item in report["hosts"]}

        self.assertEqual(report["status"], "warning")
        self.assertEqual(report["counts"]["hosts"], 3)
        self.assertEqual(report["counts"]["skipped_live_checks"], 1)
        self.assertEqual(by_host["codex"]["live_smoke_status"], "optional_supported")
        self.assertEqual(by_host["codex"]["offline_parity"], "package_layout_helper_scripts_demo_fixture_validation")
        self.assertEqual(by_host["codex"]["live_status"], "skipped")
        self.assertEqual(
            report["skipped_live_checks"],
            [{"host": "codex", "check": "codex_binary_help", "reason": "codex_binary_not_found"}],
        )
        self.assertEqual(by_host["claude"]["live_smoke_status"], "optional_local_smoke")
        self.assertEqual(by_host["generic"]["live_smoke_status"], "host_specific_adapter_required")


if __name__ == "__main__":
    unittest.main()
