"""Offline tests for the Qdrant auto-start chain (no Docker is executed)."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from vector_db import QdrantAutostart


def completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


class FakeEnvironment:
    """Collects the commands the bootstrap would have run."""

    def __init__(self, root: Path):
        self.root = root
        self.commands = []
        self.engine = False
        self.container_state = "exited"
        self.healthy_after = None  # total health() calls needed before ok
        self.health_calls = 0
        self.health_flag = False
        self.docker_start_ok = True
        self.compose_ok = True
        self.desktop_cli_ok = True
        self.spawn_ok = True
        self.spawned = []
        self.raise_on_run = None
        self.now = 0.0
        self.sleeps = []
        self.compose_file = root / "compose.yaml"
        self.compose_file.write_text("services: {}\n", encoding="utf-8")
        self.desktop_exe = root / "Docker Desktop.exe"
        self.desktop_exe.write_text("", encoding="utf-8")

    # runner ---------------------------------------------------------
    def run(self, command, timeout):
        self.commands.append((list(command), timeout))
        if self.raise_on_run is not None:
            raise self.raise_on_run
        args = command[1:]
        if args[:1] == ["version"]:
            return completed(0, "29.6.1\n") if self.engine else completed(1, "", "engine down")
        if args[:1] == ["desktop"] and args[1:2] == ["start"]:
            if not self.desktop_cli_ok:
                return completed(1, "", "docker: 'desktop' is not a docker command.")
            self.engine = True
            return completed(0, "", "")
        if args[:1] == ["inspect"]:
            if self.container_state is None:
                return completed(1, "", "Error: No such object: unnameko-qdrant")
            return completed(0, self.container_state + "\n")
        if args[:1] == ["start"] and len(args) == 2:
            if not self.docker_start_ok:
                return completed(1, "", "unable to start container")
            self.container_state = "running"
            return completed(0, "unnameko-qdrant\n")
        if args[:1] == ["compose"]:
            if not self.compose_ok:
                return completed(1, "", "compose boom")
            self.container_state = "running"
            return completed(0, "Started\n")
        return completed(1, "", f"unexpected command: {command}")

    # injected collaborators ----------------------------------------
    def health(self):
        self.health_calls += 1
        if self.healthy_after is not None:
            return self.health_calls >= self.healthy_after
        return self.health_flag

    def spawn(self, path):
        self.spawned.append(path)
        if self.spawn_ok:
            self.engine = True
        return self.spawn_ok

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class QdrantAutostartTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.env = FakeEnvironment(self.root)
        self.logs = []

    def tearDown(self):
        self.temp.cleanup()

    def make(self, base_url="http://127.0.0.1:6333", **overrides):
        options = {
            "enabled": True,
            "container": "unnameko-qdrant",
            "compose_file": str(self.env.compose_file),
            "timeout": 10,
            "start_docker_desktop": True,
            "docker_desktop_path": str(self.env.desktop_exe),
            "docker_path": "docker",
            "health_timeout": 0.1,
            "poll_interval": 2.0,
            "runner": self.env.run,
            "spawn": self.env.spawn,
            "health_check": self.env.health,
            "clock": self.env.clock,
            "sleep": self.env.sleep,
            "log": self.logs.append,
        }
        options.update(overrides)
        return QdrantAutostart(base_url, **options)

    # already fine ---------------------------------------------------
    def test_already_running_skips_docker(self):
        self.env.healthy_after = 1
        report = self.make().ensure_running()
        self.assertTrue(report["ok"])
        self.assertEqual(report["action"], "already-running")
        self.assertEqual(self.env.commands, [])

    def test_disabled_does_not_probe_or_start(self):
        self.env.healthy_after = None
        report = self.make(enabled=False).ensure_running()
        self.assertTrue(report["ok"])
        self.assertEqual(report["action"], "disabled")
        self.assertEqual(self.env.health_calls, 0)
        self.assertEqual(self.env.commands, [])

    def test_remote_url_is_health_checked_but_not_started(self):
        report = self.make(base_url="http://192.168.1.20:6333").ensure_running()
        self.assertFalse(report["ok"])
        self.assertEqual(report["action"], "remote")
        self.assertEqual(self.env.commands, [])

    def test_missing_docker_reports_manual_hint(self):
        report = self.make(docker_path="").ensure_running()
        self.assertFalse(report["ok"])
        self.assertEqual(report["action"], "no-docker")
        self.assertIn("docker compose", report["message"])

    # container path -------------------------------------------------
    def test_starts_stopped_container_and_waits_for_health(self):
        self.env.engine = True
        self.env.container_state = "exited"
        self.env.healthy_after = 2
        report = self.make().ensure_running()
        self.assertTrue(report["ok"])
        self.assertEqual(report["action"], "started-container")
        docker_commands = [command for command, _ in self.env.commands]
        self.assertIn(["docker", "start", "unnameko-qdrant"], docker_commands)

    def test_creates_missing_container_with_compose(self):
        self.env.engine = True
        self.env.container_state = None
        self.env.healthy_after = 2
        report = self.make().ensure_running()
        self.assertTrue(report["ok"])
        self.assertEqual(report["action"], "created")
        compose_commands = [
            command for command, _ in self.env.commands if command[:2] == ["docker", "compose"]
        ]
        self.assertEqual(len(compose_commands), 1)
        self.assertIn(str(self.env.compose_file), compose_commands[0])

    def test_compose_failure_reports_detail(self):
        self.env.engine = True
        self.env.container_state = None
        self.env.compose_ok = False
        report = self.make().ensure_running()
        self.assertFalse(report["ok"])
        self.assertEqual(report["action"], "create-failed")
        self.assertIn("compose boom", report["message"])

    def test_health_timeout_reports_unhealthy(self):
        self.env.engine = True
        self.env.container_state = "exited"
        self.env.healthy_after = None
        report = self.make().ensure_running()
        self.assertFalse(report["ok"])
        self.assertEqual(report["action"], "unhealthy")
        self.assertTrue(self.env.sleeps)

    # engine path ----------------------------------------------------
    def test_engine_down_starts_docker_desktop_and_reuses_container(self):
        self.env.engine = False
        self.env.container_state = "running"
        self.env.healthy_after = 2
        report = self.make().ensure_running()
        self.assertTrue(report["ok"])
        self.assertEqual(report["action"], "engine-restarted")
        desktop_commands = [
            command for command, _ in self.env.commands if command[:3] == ["docker", "desktop", "start"]
        ]
        self.assertEqual(len(desktop_commands), 1)
        self.assertEqual(
            [command for command, _ in self.env.commands if command[1:2] == ["start"]], []
        )

    def test_engine_falls_back_to_desktop_executable(self):
        self.env.engine = False
        self.env.desktop_cli_ok = False
        self.env.container_state = "running"
        self.env.healthy_after = 2
        report = self.make().ensure_running()
        self.assertTrue(report["ok"])
        self.assertEqual(report["action"], "engine-restarted")
        self.assertEqual(self.env.spawned, [str(self.env.desktop_exe)])

    def test_engine_start_failure_is_reported(self):
        self.env.engine = False
        self.env.desktop_cli_ok = False
        self.env.spawn_ok = False
        report = self.make(docker_desktop_path=str(self.root / "missing.exe")).ensure_running()
        self.assertFalse(report["ok"])
        self.assertEqual(report["action"], "engine-start-failed")
        # A machine that has Docker Desktop installed may resolve a fallback
        # path; the injected spawn is a fake, so nothing real is launched.
        for path in self.env.spawned:
            self.assertTrue(os.path.isfile(path))

    # robustness -----------------------------------------------------
    def test_runner_oserror_is_contained(self):
        self.env.raise_on_run = OSError("docker disappeared")
        report = self.make(docker_desktop_path=str(self.root / "missing.exe")).ensure_running()
        self.assertFalse(report["ok"])
        self.assertIn("engine-start-failed", report["action"])

    def test_status_remembers_last_report(self):
        self.env.healthy_after = 1
        autostart = self.make()
        autostart.ensure_running()
        self.assertEqual(autostart.status()["action"], "already-running")
        self.assertIn("[Qdrant]", self.logs[-1])


if __name__ == "__main__":
    unittest.main()
