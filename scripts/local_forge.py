"""Set up and supervise Local Forge on a single development machine."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile, gettempdir
from time import monotonic, sleep
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
STATE = ROOT / ".local-forge"
ENV_FILE = ROOT / ".env"
STATUS = STATE / "status.json"
PASSWORDS = ("POSTGRES_PASSWORD", "MINIO_PASSWORD", "RABBITMQ_PASSWORD")
WINDOWS = os.name == "nt"
POLL_INTERVAL = 0.25
INFRASTRUCTURE = ("postgres-pgvector", "minio", "rabbitmq", "ollama-inference")


class LaunchError(Exception):
    pass


class StopRequested(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


LOCAL_HTTP = build_opener(ProxyHandler({}), NoRedirect())


@dataclass(frozen=True)
class Stack:
    project: str
    api_port: int
    ui_port: int
    native_ollama: bool

    @property
    def compose(self) -> list[str]:
        return [
            "docker",
            "compose",
            "--env-file",
            str(ENV_FILE),
            "-p",
            self.project,
            "-f",
            "compose.yaml",
            "-f",
            "compose.ingestion.yaml",
        ]

    @property
    def api(self) -> str:
        return f"http://127.0.0.1:{self.api_port}"

    @property
    def ui(self) -> str:
        return f"http://127.0.0.1:{self.ui_port}"


@dataclass(frozen=True)
class Child:
    name: str
    process: subprocess.Popen[bytes]
    log: Path


def tail(path: Path, lines: int = 12) -> str:
    with path.open("rb") as stream:
        stream.seek(max(0, path.stat().st_size - 16_384))
        return "\n".join(stream.read().decode(errors="replace").splitlines()[-lines:])


def fail_child(child: Child, reason: str) -> LaunchError:
    detail = tail(child.log)
    message = f"{child.name} {reason}. Log: {child.log}"
    return LaunchError(f"{message}\n{detail}" if detail else message)


def end_tree(child: Child) -> None:
    process = child.process
    if WINDOWS:
        if process.poll() is not None:
            return
        with suppress(OSError):
            process.send_signal(signal.CTRL_BREAK_EVENT)
        try:
            process.wait(timeout=4)
        except subprocess.TimeoutExpired:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
    else:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGTERM)
        with suppress(subprocess.TimeoutExpired):
            process.wait(timeout=4)
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
    with suppress(subprocess.TimeoutExpired):
        process.wait(timeout=4)


@contextmanager
def file_lock(path: Path) -> Iterator[bool]:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        try:
            if WINDOWS:
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
        else:
            yield True


def checkout_lock():
    return file_lock(STATE / "launcher.lock")


def project_lock(project: str):
    user_directory = (
        "local-forge-launcher" if WINDOWS else f"local-forge-launcher-{os.getuid()}"
    )
    return file_lock(Path(gettempdir()) / user_directory / f"{project}.lock")


def read_status() -> dict:
    try:
        data = json.loads(STATUS.read_text(encoding="utf-8"))
    except FileNotFoundError, ValueError:
        return {}
    return data if isinstance(data, dict) else {}


@contextmanager
def handle_interrupts() -> Iterator[Callable[[], bool]]:
    interrupted = False

    def on_signal(_number, _frame):
        nonlocal interrupted
        interrupted = True

    signals = [signal.SIGINT, signal.SIGTERM]
    if WINDOWS:
        signals.append(signal.SIGBREAK)
    previous = [(number, signal.signal(number, on_signal)) for number in signals]
    try:
        yield lambda: interrupted
    finally:
        for number, handler in previous:
            signal.signal(number, handler)


class Run:
    def __init__(self, stack: Stack, interrupted: Callable[[], bool]) -> None:
        self.id = uuid4().hex
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.logs = STATE / "logs" / f"{stamp}-{self.id[:8]}"
        self.logs.mkdir(mode=0o700, parents=True)
        self.stop_file = STATE / f"stop-{self.id}"
        self.stack = stack
        self.interrupted = interrupted
        self.children: list[Child] = []
        self.stage = "starting"

    def publish(self, stage: str, message: str = "", *, failure: str = "") -> None:
        self.stage = stage
        snapshot = {
            "id": self.id,
            "stage": stage,
            "project": self.stack.project,
            "logs": str(self.logs),
            "app": self.stack.ui,
            "failure": failure,
        }
        temporary = STATUS.with_name(f"status-{self.id}.tmp")
        temporary.write_text(json.dumps(snapshot), encoding="utf-8")
        for attempt in range(5):
            try:
                temporary.replace(STATUS)
                break
            except PermissionError:
                if attempt == 4:
                    raise
                sleep(0.05)
        if message:
            print(message)

    def check(self) -> None:
        if self.interrupted() or self.stop_file.exists():
            raise StopRequested
        for child in self.children:
            code = child.process.poll()
            if code is not None:
                raise fail_child(child, f"exited with code {code}")

    def spawn(
        self, name: str, command: list[str], cwd: Path, env: dict | None = None
    ) -> Child:
        self.check()
        log = self.logs / f"{name}.log"
        executable = shutil.which(command[0])
        if not executable:
            raise LaunchError(f"Could not find {command[0]} on PATH.")
        try:
            with log.open("wb") as stream:
                process = subprocess.Popen(
                    [executable, *command[1:]],
                    cwd=cwd,
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    start_new_session=not WINDOWS,
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if WINDOWS else 0,
                )
        except OSError as error:
            raise LaunchError(f"Could not start {name}: {error}. Log: {log}") from error
        return Child(name, process, log)

    def command(
        self, name: str, argv: list[str], cwd: Path = ROOT, *, timeout: int = 120
    ) -> Path:
        child = self.spawn(name, argv, cwd)
        deadline = monotonic() + timeout
        next_update = monotonic() + 15
        try:
            while child.process.poll() is None:
                self.check()
                now = monotonic()
                if now >= deadline:
                    raise fail_child(child, f"timed out after {timeout} seconds")
                if now >= next_update:
                    print(f"Still running {name}. Log: {child.log}")
                    next_update = now + 15
                sleep(POLL_INTERVAL)
            if child.process.returncode:
                raise fail_child(child, f"exited with code {child.process.returncode}")
        finally:
            if child.process.poll() is None:
                end_tree(child)
        return child.log

    def wait_for(
        self, child: Child, probe: Callable[[], bool], description: str
    ) -> None:
        self.children.append(child)
        deadline = monotonic() + 60
        while monotonic() < deadline:
            self.check()
            if probe():
                return
            sleep(POLL_INTERVAL)
        raise fail_child(child, f"did not {description} within 60 seconds")

    def shutdown(self) -> None:
        for child in reversed(self.children):
            end_tree(child)
        self.stop_file.unlink(missing_ok=True)


def ensure_env() -> None:
    if ENV_FILE.exists():
        return
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in PASSWORDS:
        text = text.replace(f"{key}=\n", f"{key}={secrets.token_urlsafe(27)}\n")
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=ROOT, prefix=".env.", delete=False
    ) as file:
        temporary = Path(file.name)
        file.write(text)
    try:
        os.link(temporary, ENV_FILE)
    except FileExistsError:
        return
    finally:
        temporary.unlink()
    print("Created .env with a separate random password for each service.")


def check_docker(run: Run) -> bool:
    try:
        run.command(
            "docker-engine",
            ["docker", "info", "--format", "{{.ServerVersion}}"],
            timeout=20,
        )
    except LaunchError as error:
        raise LaunchError(
            f"Start Docker Desktop or the Docker Engine and check your Docker context.\n{error}"
        ) from error
    run.command("docker-compose", ["docker", "compose", "version"], timeout=20)
    project = run.stack.project
    result = run.command(
        "compose-ownership",
        [
            "docker",
            "ps",
            "--all",
            "--filter",
            f"label=com.docker.compose.project={project}",
            "--format",
            '{{.Label "com.docker.compose.project.working_dir"}}',
        ],
        timeout=20,
    )
    roots = result.read_text(encoding="utf-8").splitlines()
    if any(not entry or Path(entry).resolve() != ROOT for entry in roots):
        raise LaunchError(
            f"Compose project {project!r} belongs to another checkout. "
            "Set LOCAL_FORGE_PROJECT to a unique name and assign unused service ports in .env."
        )
    return bool(roots)


def setup(run: Run) -> None:
    run.publish("preflight", "Checking Bun, Docker, and Compose…")
    run.command("bun-version", ["bun", "--version"], timeout=15)
    if check_docker(run) and not ENV_FILE.exists():
        raise LaunchError(
            "This Compose project already has containers. Restore its original .env before starting."
        )
    ensure_env()
    run.command("compose-config", [*run.stack.compose, "config", "--quiet"], timeout=30)
    run.publish("dependencies", "Installing locked Python and frontend dependencies…")
    run.command("python-dependencies", ["uv", "sync", "--locked"], BACKEND, timeout=600)
    run.command(
        "frontend-dependencies",
        ["bun", "install", "--frozen-lockfile"],
        FRONTEND,
        timeout=600,
    )


def check_ports(stack: Stack) -> None:
    if stack.api_port == stack.ui_port:
        raise LaunchError("The API and frontend need different ports.")
    for name, port, flag in (
        ("API", stack.api_port, "--api-port"),
        ("Frontend", stack.ui_port, "--ui-port"),
    ):
        with socket.socket() as test_socket:
            if WINDOWS:
                test_socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                test_socket.bind(("127.0.0.1", port))
            except OSError as error:
                raise LaunchError(
                    f"{name} port {port} is busy. Stop its owner or pass {flag} with a free port."
                ) from error


def request_json(url: str) -> dict:
    with LOCAL_HTTP.open(url, timeout=2) as response:
        data = json.load(response)
    if not isinstance(data, dict):
        raise ValueError(f"Expected a JSON object from {url}")
    return data


def http_ready(url: str, expected: Callable[[dict], bool]) -> bool:
    try:
        return expected(request_json(url))
    except OSError, ValueError:
        return False


BACKEND_RUN = ["uv", "run", "--locked", "--no-sync", "--env-file", "../.env"]
MODEL_SETTINGS = """
import json
from ollama_embeddings import EMBEDDING_MODEL, OllamaEmbeddingSettings
from ollama_service import OllamaSettings
chat, embedding = OllamaSettings(), OllamaEmbeddingSettings()
print(json.dumps([
    [str(chat.base_url), chat.model, None],
    [str(embedding.base_url), EMBEDDING_MODEL, embedding.expected_digest],
]))
"""


def verify_models(run: Run) -> None:
    stack = run.stack
    log = run.command(
        "model-settings", [*BACKEND_RUN, "python", "-c", MODEL_SETTINGS], BACKEND
    )
    settings = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    managed_port = None
    if not stack.native_ollama:
        port_log = run.command(
            "ollama-port", [*stack.compose, "port", "ollama-inference", "11434"]
        )
        managed_port = int(port_log.read_text(encoding="utf-8").strip().split(":")[-1])
    for role, (base_url, name, expected_digest) in zip(
        ("chat", "embedding"), settings, strict=True
    ):
        origin = urlparse(base_url)
        if managed_port is not None and (
            origin.scheme != "http" or (origin.port or 80) != managed_port
        ):
            raise LaunchError(
                f"The configured Ollama origin {base_url} differs from Compose port {managed_port}. "
                "Align OLLAMA_BASE_URL and OLLAMA_EMBEDDING_BASE_URL in .env or pass --native-ollama."
            )
        tags = base_url.rstrip("/") + "/api/tags"

        def find_digest() -> str | None:
            try:
                models = request_json(tags)["models"]
                return next(
                    (model["digest"] for model in models if model["name"] == name), None
                )
            except (OSError, ValueError, KeyError, TypeError) as error:
                raise LaunchError(
                    f"Could not read the model list at {tags}. Check that Ollama is running."
                ) from error

        digest = find_digest()
        if digest is None and not stack.native_ollama:
            print(f"Downloading {name} into the Ollama volume…")
            run.command(
                f"pull-{role}-model",
                [
                    *stack.compose,
                    "exec",
                    "-T",
                    "ollama-inference",
                    "ollama",
                    "pull",
                    name,
                ],
                timeout=1800,
            )
            digest = find_digest()
        if digest is None:
            raise LaunchError(
                f"Ollama at {base_url} lacks {name}. Install it with `ollama pull {name}`, then retry."
            )
        if expected_digest and digest.removeprefix("sha256:") != expected_digest:
            raise LaunchError(
                f"Ollama at {base_url} has a different digest for {name}. "
                "Use the digest listed in backend/README.md. Changing it requires an explicit index migration plan."
            )
        print(f"Found {name} at {base_url}.")


def start_infrastructure(run: Run) -> None:
    stack = run.stack
    services = INFRASTRUCTURE[:-1] if stack.native_ollama else INFRASTRUCTURE
    try:
        run.command(
            "compose-up",
            [
                *stack.compose,
                "up",
                "-d",
                "--no-recreate",
                "--wait",
                "--wait-timeout",
                "90",
                *services,
            ],
            timeout=1200,
        )
    except LaunchError as error:
        try:
            logs = run.command(
                "container-logs",
                [*stack.compose, "logs", "--no-color", "--tail", "30", *services],
                timeout=20,
            )
        except LaunchError as log_error:
            raise LaunchError(
                f"{error}\nCould not collect container logs: {log_error}"
            ) from error
        raise LaunchError(f"{error}\nRecent container logs: {logs}") from error


def start(run: Run) -> None:
    stack = run.stack
    check_ports(stack)
    setup(run)
    run.publish(
        "infrastructure",
        "Starting Compose services and waiting for their health checks…",
    )
    start_infrastructure(run)
    run.publish("models", "Checking the local models…")
    verify_models(run)
    run.publish("migration", "Applying database migrations…")
    run.command("migrate", [*BACKEND_RUN, "alembic", "upgrade", "head"], BACKEND)

    run.publish("api", "Starting the API…")
    api = run.spawn(
        "api",
        [
            *BACKEND_RUN,
            "python",
            "-m",
            "uvicorn",
            "main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(stack.api_port),
        ],
        BACKEND,
    )
    run.wait_for(
        api,
        lambda: http_ready(
            f"{stack.api}/health", lambda data: data.get("status") == "ok"
        ),
        "serve /health",
    )

    run.publish("workers", "Waiting for both workers to subscribe to RabbitMQ…")
    for name, module, marker in (
        ("extraction", "document_worker", "Listening for PDF processing jobs."),
        ("indexing", "document_index_worker", "Listening for indexing jobs."),
    ):
        worker = run.spawn(name, [*BACKEND_RUN, "python", "-m", module], BACKEND)
        run.wait_for(
            worker,
            lambda: marker in tail(worker.log, lines=200),
            "subscribe to its RabbitMQ queue",
        )

    run.publish(
        "frontend", "Starting the frontend and checking its connection to the API…"
    )
    frontend = run.spawn(
        "frontend",
        [
            "bun",
            "run",
            "dev",
            "--host",
            "127.0.0.1",
            "--port",
            str(stack.ui_port),
            "--strictPort",
        ],
        FRONTEND,
        {**os.environ, "VITE_API_PROXY_TARGET": stack.api},
    )
    run.wait_for(
        frontend,
        lambda: http_ready(
            f"{stack.ui}/api/documents",
            lambda data: isinstance(data.get("items"), list),
        ),
        "reach the document API through the frontend",
    )
    run.publish(
        "running",
        f"Local Forge is ready at {stack.ui}. Logs: {run.logs}\nPress Ctrl+C or run the stop command to close the app.",
    )
    while True:
        run.check()
        sleep(POLL_INTERVAL)


def stop_active() -> None:
    deadline = monotonic() + 40
    requested: set[str] = set()
    while monotonic() < deadline:
        with checkout_lock() as available:
            if available:
                print("App processes are stopped.")
                return
        snapshot = read_status()
        run_id = snapshot.get("id", "")
        active = snapshot.get("stage") not in {"stopped", "setup complete", "failed"}
        if active and run_id not in requested and re.fullmatch(r"[a-f0-9]{32}", run_id):
            (STATE / f"stop-{run_id}").touch()
            print("Asked the launcher to stop. Waiting for its processes…")
            requested.add(run_id)
        sleep(POLL_INTERVAL)
    raise LaunchError(
        "The launcher did not stop in 40 seconds. Check its terminal and the status command."
    )


def show_status() -> None:
    with checkout_lock() as available:
        snapshot = read_status()
    if available:
        print("Local Forge app processes are not running under this launcher.")
    elif snapshot.get("stage") == "running":
        print(f"Running at {snapshot['app']}")
    else:
        print(f"Active stage: {snapshot.get('stage', 'starting')}")
    if snapshot.get("logs"):
        print(f"Last stage: {snapshot['stage']}. Logs: {snapshot['logs']}")
    if snapshot.get("failure"):
        print(snapshot["failure"])


def port(value: str) -> int:
    number = int(value)
    if not 1 <= number <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return number


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("setup", help="Create .env and install locked dependencies")
    launch = commands.add_parser(
        "start", help="Start and supervise the app in the foreground"
    )
    launch.add_argument("--api-port", type=port, default=8000)
    launch.add_argument("--ui-port", type=port, default=3000)
    launch.add_argument(
        "--native-ollama",
        action="store_true",
        help="Use an existing local Ollama server",
    )
    commands.add_parser(
        "status", help="Show the current startup stage and log directory"
    )
    stop = commands.add_parser("stop", help="Stop the app processes for this checkout")
    stop.add_argument(
        "--infra",
        action="store_true",
        help="Also stop this checkout's Compose services, keeping volumes",
    )
    args = parser.parse_args()
    project = os.environ.get("LOCAL_FORGE_PROJECT", "local-forge")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", project):
        parser.error(
            "LOCAL_FORGE_PROJECT must contain lowercase letters, digits, underscores, or hyphens"
        )
    stack = Stack(
        project,
        getattr(args, "api_port", 8000),
        getattr(args, "ui_port", 3000),
        getattr(args, "native_ollama", False),
    )

    try:
        if args.action == "status":
            show_status()
            return 0
        if args.action == "stop":
            stop_active()
            if not args.infra:
                return 0
        with (
            checkout_lock() as available,
            project_lock(project) as project_available,
            handle_interrupts() as interrupted,
        ):
            if not available:
                raise LaunchError(
                    "Another launcher command is active in this checkout. See the status command."
                )
            if not project_available:
                raise LaunchError(
                    f"Another launcher is using Compose project {project!r}. Use a distinct LOCAL_FORGE_PROJECT for another checkout."
                )
            run = Run(stack, interrupted)
            run.publish("starting")
            try:
                if args.action == "start":
                    start(run)
                elif args.action == "setup":
                    setup(run)
                    run.publish(
                        "setup complete",
                        "Setup complete. Run the start command when you are ready.",
                    )
                elif ENV_FILE.exists():
                    check_docker(run)
                    run.command(
                        "compose-stop",
                        [*stack.compose, "-f", "compose.metrics.yaml", "stop"],
                    )
                    run.publish(
                        "stopped",
                        "Stopped Compose services. Their volumes are available for the next start.",
                    )
            except StopRequested:
                run.publish(
                    "stopped",
                    "Stopping the app. Compose services can be reused on the next start.",
                )
            except (LaunchError, OSError, ValueError) as error:
                run.publish(
                    "failed",
                    failure=f"Failed during {run.stage}: {str(error).splitlines()[0]}",
                )
                raise LaunchError(f"{error}\nStartup logs: {run.logs}") from error
            finally:
                run.shutdown()
    except (LaunchError, OSError) as error:
        print(f"Local Forge: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
