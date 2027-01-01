"""Temporary consumer and runner roots for local CLI checks."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
DEMO = ROOT / "examples/demo-roadmap"
DEMO_ID = "demo-roadmap-delivery"
DEMO_ARGS = ("--roadmap-slug", "demo-roadmap", "--automation-id", DEMO_ID)


def offline_env(base):
    home, runners, tmp = base / "home", base / "runners", base / "tmp"
    for path in (home, runners, tmp):
        path.mkdir(exist_ok=True)
    return {
        "PATH": os.environ["PATH"], "HOME": str(home), "CODEX_HOME": str(home / ".codex"),
        "TMPDIR": str(tmp), "AUTONOMOUS_ROADMAP_AUTOMATIONS_DIR": str(runners),
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0",
        "PYTHONDONTWRITEBYTECODE": "1", "PYTHONNOUSERSITE": "1", "PIP_NO_INDEX": "1",
        # Both the Action CLI and its validator subprocess need the local runtime.
        "PYTHONPATH": str(ROOT / "src"),
    }


def init_repo(root, env, branch="main"):
    root.mkdir(exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", branch], cwd=root, env=env, check=True)


def demo_consumer(base):
    env = offline_env(base)
    root = base.resolve() / "consumer"
    shutil.copytree(DEMO, root)
    init_repo(root, env, "codex/demo-roadmap-phase-1")
    sample = Path("automation-config") / DEMO_ID / "automation.toml"
    config = Path(env["AUTONOMOUS_ROADMAP_AUTOMATIONS_DIR"]) / DEMO_ID / "automation.toml"
    config.parent.mkdir()
    config.write_text((DEMO / sample).read_text().replace('cwds = ["."]', f"cwds = [{json.dumps(str(root))}]"))
    return root, env


def cli(root, env, command, *args):
    return subprocess.run(
        [sys.executable, "-m", "roadmap_delivery.cli", command, "--repo-root", str(root), *args],
        cwd=root, env=env, stdin=subprocess.DEVNULL, text=True, capture_output=True, check=False, timeout=60,
    )
