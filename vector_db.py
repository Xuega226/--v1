"""Bring the local Qdrant vector database up before the world book needs it.

World-book retrieval can still fall back to keyword-only rules when Qdrant is
down, so this bootstrap is deliberately fail-soft: it never raises, it reports
what it did (or why it could not), and the bot keeps running either way.

Only a local Qdrant is started here. When ``WORLD_BOOK_QDRANT_URL`` points at
another machine the health check is all this module does - the container on
that machine is not ours to start.

Chain, each step skipped when the previous one already works:

1. ``GET /healthz``        - nothing to do when Qdrant is already answering.
2. Docker engine           - start Docker Desktop (``docker desktop start``,
                             falling back to ``Docker Desktop.exe``).
3. Container               - ``docker start unnameko-qdrant`` or, when it does
                             not exist yet, ``docker compose ... up -d``.
4. ``GET /healthz`` again  - wait until Qdrant is actually ready.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from typing import Any, Callable
from urllib.parse import urlparse

import requests


LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "0.0.0.0", ""}
DEFAULT_CONTAINER = "unnameko-qdrant"
DEFAULT_COMPOSE_RELATIVE = os.path.join("infra", "qdrant", "compose.yaml")


def _run_process(command: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    """Run one short-lived helper command without flashing a console window."""
    kwargs: dict[str, Any] = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        **kwargs,
    )


def _spawn_detached(path: str) -> bool:
    """Start a GUI executable (Docker Desktop) without tying it to us."""
    try:
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0)
        subprocess.Popen([path], close_fds=True, **kwargs)
        return True
    except OSError:
        return False


def _tail(text: str, limit: int = 240) -> str:
    clean = " ".join((text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[-limit:]


class QdrantAutostart:
    """Idempotently make the local Qdrant instance answer ``/healthz``."""

    def __init__(
        self,
        base_url: str,
        *,
        enabled: bool = True,
        container: str = DEFAULT_CONTAINER,
        compose_file: str = "",
        timeout: float = 180.0,
        start_docker_desktop: bool = True,
        docker_desktop_path: str = "",
        docker_path: str | None = None,
        health_timeout: float = 2.0,
        poll_interval: float = 2.0,
        runner: Callable[[list[str], float], subprocess.CompletedProcess[str]] | None = None,
        spawn: Callable[[str], bool] | None = None,
        health_check: Callable[[], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        log: Callable[[str], None] | None = None,
    ):
        self.base_url = str(base_url or "").rstrip("/")
        self.enabled = bool(enabled)
        self.container = (container or DEFAULT_CONTAINER).strip() or DEFAULT_CONTAINER
        self.compose_file = (compose_file or "").strip()
        self.timeout = max(5.0, float(timeout))
        self.start_docker_desktop = bool(start_docker_desktop)
        self.docker_desktop_path = (docker_desktop_path or "").strip()
        self.health_timeout = max(0.5, float(health_timeout))
        self.poll_interval = max(0.2, float(poll_interval))
        self._runner = runner or _run_process
        self._spawn = spawn or _spawn_detached
        self._health_check = health_check
        self.clock = clock
        self.sleep = sleep
        self._log_fn = log
        self._docker_override = docker_path
        self._docker = ""
        self._lock = threading.Lock()
        self._report_lock = threading.Lock()
        self._report: dict[str, Any] = {
            "ok": False,
            "action": "idle",
            "message": "尚未检查向量库",
            "elapsed": 0.0,
        }
        try:
            self._is_local = urlparse(self.base_url).hostname in LOCAL_HOSTS
        except ValueError:
            self._is_local = False

    # ── public API ────────────────────────────────────────────────

    def healthy(self) -> bool:
        """Return True when Qdrant answers its health endpoint right now."""
        if self._health_check is not None:
            try:
                return bool(self._health_check())
            except Exception:
                return False
        if not self.base_url:
            return False
        try:
            response = requests.get(f"{self.base_url}/healthz", timeout=self.health_timeout)
            return bool(response.ok)
        except requests.RequestException:
            return False

    def ensure_running(self) -> dict[str, Any]:
        """Make Qdrant ready; return a report dict and never raise."""
        with self._lock:
            started = self.clock()
            try:
                report = self._ensure_running_locked(started)
            except Exception as exc:  # pragma: no cover - fail-soft safety net
                report = self._result(
                    False,
                    "error",
                    f"向量库自启异常：{type(exc).__name__}: {exc}",
                    started,
                )
            with self._report_lock:
                self._report = report
        self._log(report["message"])
        return dict(report)

    def status(self) -> dict[str, Any]:
        """Last report, for ``/world status`` and startup logging."""
        # Never wait on the single-flight lock: /world status runs on the
        # message path and a cold Docker Desktop start can take minutes.
        with self._report_lock:
            return dict(self._report)

    # ── chain steps ───────────────────────────────────────────────

    def _ensure_running_locked(self, started: float) -> dict[str, Any]:
        if not self.enabled:
            return self._result(
                True,
                "disabled",
                "向量库自启已关闭（WORLD_BOOK_QDRANT_AUTOSTART=false）",
                started,
            )
        if self.healthy():
            return self._result(True, "already-running", f"Qdrant 已在运行：{self.base_url}", started)
        if not self._is_local:
            return self._result(
                False,
                "remote",
                f"Qdrant 不是本机地址（{self.base_url}），不会在本机自动启动容器",
                started,
            )

        deadline = started + self.timeout
        docker = self._resolve_docker()
        if not docker:
            return self._result(
                False,
                "no-docker",
                "找不到 docker 命令；请手动启动 Qdrant："
                "docker compose -f infra/qdrant/compose.yaml up -d",
                started,
            )

        self._log("Qdrant 未运行，开始自动启动向量库…")
        engine_running = self._engine_running(docker)
        if not engine_running:
            if not self.start_docker_desktop:
                return self._result(
                    False,
                    "engine-down",
                    "Docker 引擎未运行，且已关闭自动启动 Docker Desktop"
                    "（WORLD_BOOK_QDRANT_START_DOCKER_DESKTOP=false）",
                    started,
                )
            if not self._start_docker_engine(docker, deadline):
                return self._result(
                    False,
                    "engine-start-failed",
                    f"Docker 引擎未在 {self.timeout:.0f} 秒内就绪；"
                    "请确认 Docker Desktop 能正常启动，然后 /world warmup 重试",
                    started,
                )
            self._log("Docker 引擎已就绪，检查 Qdrant 容器…")

        state = self._container_state(docker)
        if state == "running":
            action = "engine-restarted"
            message = "Docker 引擎重启后，Qdrant 容器已随引擎恢复"
        elif state is None:
            ok, detail = self._compose_up(docker)
            if not ok:
                return self._result(
                    False,
                    "create-failed",
                    f"创建 Qdrant 容器失败：{detail or 'docker compose 返回错误'}",
                    started,
                )
            action = "created"
            message = f"已创建 Qdrant 容器 {self.container}"
        else:
            ok, detail = self._docker_start(docker)
            if not ok:
                return self._result(
                    False,
                    "start-failed",
                    f"启动 Qdrant 容器 {self.container} 失败：{detail or 'docker start 返回错误'}",
                    started,
                )
            action = "started-container"
            message = f"已启动 Qdrant 容器 {self.container}（原状态 {state}）"

        if self._wait_healthy(deadline):
            return self._result(True, action, f"{message}，Qdrant 已就绪", started)
        return self._result(
            False,
            "unhealthy",
            f"{message}，但 Qdrant 未在时限内响应 /healthz；可稍后 /world warmup 重试",
            started,
        )

    # ── helpers ───────────────────────────────────────────────────

    def _remaining(self, deadline: float) -> float:
        return max(0.0, deadline - self.clock())

    def _wait_healthy(self, deadline: float) -> bool:
        while True:
            if self.healthy():
                return True
            remaining = self._remaining(deadline)
            if remaining <= 0:
                return False
            self.sleep(min(self.poll_interval, remaining))

    def _resolve_docker(self) -> str:
        if self._docker_override is not None:
            self._docker = str(self._docker_override)
            return self._docker
        if self._docker:
            return self._docker
        found = shutil.which("docker") or ""
        if not found:
            for path in self._docker_candidates():
                if os.path.isfile(path):
                    found = path
                    break
        self._docker = found
        return found

    @staticmethod
    def _docker_candidates() -> list[str]:
        candidates = []
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        program_files = os.environ.get("ProgramFiles", "")
        if local_app_data:
            candidates.append(
                os.path.join(
                    local_app_data, "Programs", "DockerDesktop", "resources", "bin", "docker.exe"
                )
            )
        if program_files:
            candidates.append(
                os.path.join(program_files, "Docker", "Docker", "resources", "bin", "docker.exe")
            )
        return candidates

    def _resolve_docker_desktop(self) -> str:
        candidates = []
        if self.docker_desktop_path:
            candidates.append(self.docker_desktop_path)
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        program_files = os.environ.get("ProgramFiles", "")
        if local_app_data:
            candidates.append(
                os.path.join(local_app_data, "Programs", "DockerDesktop", "Docker Desktop.exe")
            )
        if program_files:
            candidates.append(
                os.path.join(program_files, "Docker", "Docker", "Docker Desktop.exe")
            )
        for path in candidates:
            if path and os.path.isfile(path):
                return path
        return ""

    def _run(self, program: str, args: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
        command = [program, *args]
        try:
            return self._runner(command, timeout)
        except subprocess.TimeoutExpired:
            return subprocess.CompletedProcess(command, -1, "", f"命令超时（{timeout:.0f}s）")
        except OSError as exc:
            return subprocess.CompletedProcess(command, -1, "", f"{type(exc).__name__}: {exc}")

    def _engine_running(self, docker: str) -> bool:
        completed = self._run(
            docker,
            ["version", "--format", "{{.Server.Version}}"],
            timeout=15,
        )
        return completed.returncode == 0 and bool((completed.stdout or "").strip())

    def _wait_engine(self, docker: str, deadline: float) -> bool:
        while True:
            if self._engine_running(docker):
                return True
            remaining = self._remaining(deadline)
            if remaining <= 0:
                return False
            self.sleep(min(self.poll_interval, remaining))

    def _start_docker_engine(self, docker: str, deadline: float) -> bool:
        """Start the Docker engine; fall back to launching Docker Desktop."""
        timeout = max(10.0, min(120.0, self._remaining(deadline)))
        completed = self._run(
            docker,
            ["desktop", "start", "-d", "--timeout", str(int(timeout))],
            timeout=timeout + 10,
        )
        if completed.returncode == 0:
            self._log("已请求 Docker Desktop 启动引擎，等待引擎就绪…")
        else:
            self._log("docker desktop start 不可用，改为直接打开 Docker Desktop…")
            desktop = self._resolve_docker_desktop()
            if not desktop or not self._spawn(desktop):
                self._log(
                    "无法启动 Docker Desktop；"
                    f"{_tail(completed.stderr or completed.stdout) or '请手动启动 Docker Desktop'}"
                )
                return False
        return self._wait_engine(docker, deadline)

    def _container_state(self, docker: str) -> str | None:
        completed = self._run(
            docker,
            [
                "inspect",
                "--type",
                "container",
                "--format",
                "{{.State.Status}}",
                self.container,
            ],
            timeout=20,
        )
        if completed.returncode != 0:
            return None
        return (completed.stdout or "").strip() or None

    def _docker_start(self, docker: str) -> tuple[bool, str]:
        completed = self._run(docker, ["start", self.container], timeout=60)
        ok = completed.returncode == 0
        return ok, _tail(completed.stderr or completed.stdout)

    def _compose_up(self, docker: str) -> tuple[bool, str]:
        compose = self.compose_file
        if not compose:
            compose = os.path.join(os.getcwd(), DEFAULT_COMPOSE_RELATIVE)
        if not os.path.isfile(compose):
            return False, f"找不到 compose 文件：{compose}"
        completed = self._run(
            docker,
            ["compose", "-f", compose, "up", "-d"],
            timeout=120,
        )
        ok = completed.returncode == 0
        return ok, _tail(completed.stderr or completed.stdout)

    def _result(self, ok: bool, action: str, message: str, started: float) -> dict[str, Any]:
        return {
            "ok": bool(ok),
            "action": action,
            "message": message,
            "elapsed": round(max(0.0, self.clock() - started), 1),
        }

    def _log(self, message: str) -> None:
        text = f"[Qdrant] {message}"
        if self._log_fn is not None:
            self._log_fn(text)
        else:
            print(text)
