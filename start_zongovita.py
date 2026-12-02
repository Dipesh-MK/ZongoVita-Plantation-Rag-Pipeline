#!/usr/bin/env python3
"""Cross-platform unified service launcher for ZongoVita (Windows, macOS, Linux).

Replaces OS-specific shell assumptions (lsof, bin/python, ':' PYTHONPATH, bash traps)
with standard-library Python process management so any developer or user can start
all ZongoVita microservices with a single command:

    python start_zongovita.py
"""

from __future__ import annotations

import argparse
import atexit
import importlib.util
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Optional, Sequence


@dataclass(frozen=True)
class ServiceSpec:
    """Configuration for launching a single ZongoVita background service."""

    name: str
    port: int
    cmd: list[str]
    cwd: Path
    env: dict[str, str]
    log_file: Path


def _is_env_ready(python_exe: str) -> bool:
    """Checks whether the current interpreter already has FastAPI and Uvicorn installed."""
    if Path(python_exe).resolve() == Path(sys.executable).resolve():
        return (
            importlib.util.find_spec("fastapi") is not None
            and importlib.util.find_spec("uvicorn") is not None
        )
    return True


def resolve_python_executable(repo_root: Path) -> str:
    """Resolves the best Python interpreter across Windows, macOS, and Linux."""
    pipeline_dir = repo_root / "pdf-qa-pipeline"
    venv_roots = [
        pipeline_dir / "zongovita",
        repo_root / ".venv",
        repo_root / "venv",
        pipeline_dir / ".venv",
        pipeline_dir / "venv",
    ]

    # Prefer active virtual environment if core packages are present
    if _is_env_ready(sys.executable):
        return sys.executable

    rel_candidates = (
        [Path("Scripts") / "python.exe", Path("bin") / "python", Path("bin") / "python3"]
        if platform.system() == "Windows"
        else [Path("bin") / "python", Path("bin") / "python3", Path("Scripts") / "python.exe"]
    )

    for venv in venv_roots:
        for rel in rel_candidates:
            candidate = venv / rel
            if candidate.is_file():
                return str(candidate)

    return sys.executable


def resolve_ollama_url() -> str:
    """Returns normalized Ollama base URL from OLLAMA_BASE_URL / OLLAMA_HOST."""
    raw = os.environ.get("OLLAMA_BASE_URL") or os.environ.get("OLLAMA_HOST") or "http://localhost:11434"
    raw = raw.strip().rstrip("/")
    if not raw.startswith(("http://", "https://")):
        raw = f"http://{raw}"
    return raw


def resolve_ollama_binary() -> Optional[str]:
    """Finds the Ollama executable across Linux, macOS, and Windows."""
    found = shutil.which("ollama")
    if found:
        return found

    candidates = [
        Path.home() / ".local" / "bin" / "ollama",
        Path("/opt/homebrew/bin/ollama"),
        Path("/usr/local/bin/ollama"),
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe",
    ]
    for candidate in candidates:
        if str(candidate) and candidate.is_file():
            return str(candidate)
    return None


def is_port_in_use(port: int, host: str = "127.0.0.1", timeout: float = 0.25) -> bool:
    """Cross-platform TCP port availability probe using standard sockets."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def is_ollama_reachable(base_url: str, timeout: float = 1.5) -> bool:
    """Checks whether Ollama HTTP API responds at /api/tags."""
    url = f"{base_url.rstrip('/')}/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 200) < 400
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return False


def build_pythonpath(*paths: Path) -> str:
    """Constructs an OS-native PYTHONPATH using os.pathsep (';' on Windows, ':' on Unix)."""
    existing = os.environ.get("PYTHONPATH", "")
    parts = [str(p) for p in paths]
    if existing:
        parts.append(existing)
    return os.pathsep.join(parts)


def build_service_specs(
    repo_root: Path,
    python_bin: str,
    log_dir: Path,
    host: str = "0.0.0.0",
    local_host: str = "127.0.0.1",
    reload: bool = False,
) -> list[ServiceSpec]:
    """Builds the ordered list of ZongoVita services to launch."""
    pipeline_dir = repo_root / "pdf-qa-pipeline"
    webapp_dir = repo_root / "pdf-qa-webapp" / "backend"
    mock_dir = repo_root / "mock_regulatory_site"
    dataset_dir = pipeline_dir / "data" / "eval" / "datasets" / "v2_large"

    base_env = os.environ.copy()
    base_env.setdefault("PYTHONIOENCODING", "utf-8")

    webapp_env = base_env.copy()
    webapp_env["PYTHONPATH"] = build_pythonpath(pipeline_dir, webapp_dir)

    pipeline_env = base_env.copy()
    pipeline_env["PYTHONPATH"] = build_pythonpath(pipeline_dir)

    webapp_cmd = [
        python_bin,
        "-m",
        "uvicorn",
        "main:app",
        "--host",
        host,
        "--port",
        "8000",
    ]
    if reload:
        webapp_cmd.append("--reload")

    specs: list[ServiceSpec] = [
        ServiceSpec(
            name="Main Chat Website & API",
            port=8000,
            cmd=webapp_cmd,
            cwd=webapp_dir,
            env=webapp_env,
            log_file=log_dir / "webapp.log",
        )
    ]

    if (mock_dir / "server.py").is_file():
        specs.append(
            ServiceSpec(
                name="Mock Regulatory Test Site",
                port=8088,
                cmd=[python_bin, "server.py"],
                cwd=mock_dir,
                env=base_env.copy(),
                log_file=log_dir / "mock_site.log",
            )
        )

    specs.extend(
        [
            ServiceSpec(
                name="Observability Log Viewer",
                port=8101,
                cmd=[python_bin, "-m", "observability.log_server"],
                cwd=pipeline_dir,
                env=pipeline_env.copy(),
                log_file=log_dir / "logger.log",
            ),
            ServiceSpec(
                name="Knowledge Graph Visualizer",
                port=8102,
                cmd=[python_bin, "-m", "graph.viz"],
                cwd=pipeline_dir,
                env=pipeline_env.copy(),
                log_file=log_dir / "graph.log",
            ),
            ServiceSpec(
                name="Live State & Memory Viewer",
                port=8103,
                cmd=[python_bin, "state_viewer.py", "--port", "8103", "--host", local_host],
                cwd=pipeline_dir,
                env=pipeline_env.copy(),
                log_file=log_dir / "state_viewer.log",
            ),
        ]
    )

    if dataset_dir.is_dir():
        specs.append(
            ServiceSpec(
                name="Dataset Viewer (1,425 Qs)",
                port=8104,
                cmd=[python_bin, "-m", "http.server", "8104", "--bind", local_host],
                cwd=dataset_dir,
                env=base_env.copy(),
                log_file=log_dir / "dataset_viewer.log",
            )
        )

    return specs


def _terminate_processes(running: list[tuple[str, subprocess.Popen[bytes], Optional[IO[bytes]]]]) -> None:
    """Cleanly terminates child processes across Windows and POSIX."""
    if not running:
        return
    print("\nShutting down ZongoVita services...")
    for name, proc, _ in reversed(running):
        if proc.poll() is None:
            print(f" - Stopping {name} (PID: {proc.pid})...")
            try:
                proc.terminate()
            except OSError:
                pass

    deadline = time.monotonic() + 5.0
    for _, proc, _ in running:
        remaining = max(0.1, deadline - time.monotonic())
        if proc.poll() is None:
            try:
                proc.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass

    for _, _, handle in running:
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass
    print("All ZongoVita services stopped cleanly.")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Cross-platform ZongoVita launcher")
    parser.add_argument("--host", default=os.environ.get("ZONGOVITA_HOST", "0.0.0.0"), help="Webapp bind host")
    parser.add_argument("--local-host", default=os.environ.get("ZONGOVITA_LOCAL_HOST", "127.0.0.1"), help="Visualizer bind host")
    parser.add_argument("--reload", action="store_true", help="Enable Uvicorn auto-reload for webapp development")
    parser.add_argument("--no-ollama", action="store_true", help="Do not auto-start local Ollama daemon")
    parser.add_argument("--dry-run", action="store_true", help="Print resolved configuration and exit")
    args = parser.parse_args(argv)

    repo_root = Path(__file__).resolve().parent
    log_dir = repo_root / ".zongo_logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    python_bin = resolve_python_executable(repo_root)
    ollama_url = resolve_ollama_url()
    specs = build_service_specs(
        repo_root=repo_root,
        python_bin=python_bin,
        log_dir=log_dir,
        host=args.host,
        local_host=args.local_host,
        reload=args.reload,
    )

    print("=" * 80)
    print(f" Starting ZongoVita Services ({platform.system()} / {platform.machine()})")
    print(f" Python binary: {python_bin}")
    print(f" Ollama endpoint: {ollama_url}")
    print(f" Log directory: {log_dir}")
    print("=" * 80)

    for spec in specs:
        if is_port_in_use(spec.port):
            print(f"NOTICE: Port {spec.port} ({spec.name}) already appears active.")

    if args.dry_run:
        for spec in specs:
            print(f" [DRY-RUN] {spec.name} (:{spec.port}) -> {' '.join(spec.cmd)} (cwd={spec.cwd})")
        return 0

    running: list[tuple[str, subprocess.Popen[bytes], Optional[IO[bytes]]]] = []
    cleaned_up = False

    def cleanup() -> None:
        nonlocal cleaned_up
        if not cleaned_up:
            cleaned_up = True
            _terminate_processes(running)

    atexit.register(cleanup)

    def handle_signal(signum: int, _frame: object) -> None:
        cleanup()
        sys.exit(0)

    signal.signal(signal.SIGINT, handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, handle_signal)

    # 0. Start local Ollama if installed, local, and not already running
    if not args.no_ollama:
        if is_ollama_reachable(ollama_url):
            print(f"-> Ollama server already reachable at {ollama_url}.")
        elif "localhost" in ollama_url or "127.0.0.1" in ollama_url:
            ollama_bin = resolve_ollama_binary()
            if ollama_bin:
                print(f"-> Starting local Ollama server ({ollama_bin})...")
                ollama_log = open(log_dir / "ollama.log", "wb")
                proc = subprocess.Popen(
                    [ollama_bin, "serve"],
                    stdout=ollama_log,
                    stderr=subprocess.STDOUT,
                )
                running.append(("Ollama", proc, ollama_log))
                time.sleep(2.0)
            else:
                print("-> Ollama binary not found on PATH (continuing; cloud API providers or external Ollama remain available).")

    # 1..N Start application services
    for spec in specs:
        print(f"-> Starting {spec.name} on port {spec.port}...")
        log_handle = open(spec.log_file, "wb")
        proc = subprocess.Popen(
            spec.cmd,
            cwd=str(spec.cwd),
            env=spec.env,
            stdout=log_handle,
            stderr=subprocess.STDOUT,
        )
        running.append((spec.name, proc, log_handle))

    time.sleep(2.0)

    print("")
    print("=" * 80)
    print(" All ZongoVita Services are Running!")
    print("=" * 80)
    print(" 1. Diagnostic Chatbot:            http://localhost:8000")
    print("    Admin & Configuration Portal:  http://localhost:8000/admin")
    for spec in specs[1:]:
        print(f" - {spec.name:<30} http://127.0.0.1:{spec.port}")
    print("=" * 80)
    print(f" Service logs are available in: {log_dir}")
    print(" Press [Ctrl+C] to stop all services cleanly.")
    print("=" * 80)

    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        cleanup()
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
