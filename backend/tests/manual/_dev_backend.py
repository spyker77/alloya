import json
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent
COMPOSE_FILE = REPO_ROOT / "compose.yml"
HEALTH_URL = "http://localhost:8000/health"
HEALTH_ATTEMPTS = 60
OVERRIDE_SEPARATOR = re.compile(r",(?=[A-Za-z_][A-Za-z0-9_]*=)")
APP_MOUNT_FORMAT = '{{range .Mounts}}{{if eq .Destination "/app"}}{{.Source}}{{end}}{{end}}'


@dataclass(frozen=True)
class Arm:
    name: str
    environment: dict[str, str]
    source: Path | None


def parse_arm(spec: str) -> Arm:
    name, _, assignments = spec.partition(":")
    if not name:
        raise ValueError(f"Arm needs a name: {spec!r}")
    environment: dict[str, str] = {}
    for assignment in filter(None, OVERRIDE_SEPARATOR.split(assignments)):
        key, separator, value = assignment.partition("=")
        if not separator or not key:
            raise ValueError(f"Arm override must be KEY=VALUE: {assignment!r}")
        environment[key] = value
    return Arm(name, environment, None)


def backend_tree(path: str) -> Path:
    tree = Path(path).expanduser().resolve()
    if not (tree / "src").is_dir():
        raise ValueError(f"Source {tree} has no src/ to mount at /app")
    return tree


def parse_source(spec: str) -> tuple[str, Path]:
    name, separator, path = spec.partition("=")
    if not separator or not name or not path:
        raise ValueError(f"Source must be NAME=PATH: {spec!r}")
    return name, backend_tree(path)


def interleave(arms: list[Arm], blocks: int) -> list[tuple[int, Arm]]:
    order: list[tuple[int, Arm]] = []
    for block in range(1, blocks + 1):
        sequence = arms if block % 2 else list(reversed(arms))
        order.extend((block, arm) for arm in sequence)
    return order


def override_compose(arm: Arm) -> str:
    lines = ["services:", "  backend:"]
    if arm.environment:
        lines.append("    environment:")
        lines.extend(f"      {key}: {json.dumps(value)}" for key, value in arm.environment.items())
    if arm.source is not None:
        lines += ["    volumes:", f"      - {json.dumps(f'{arm.source}:/app')}"]
    return "\n".join(lines) + "\n"


def wait_for_backend() -> bool:
    for _ in range(HEALTH_ATTEMPTS):
        try:
            if httpx.get(HEALTH_URL, timeout=2.0).status_code == 200:
                return True
        except httpx.HTTPError:
            pass
        time.sleep(1)
    return False


def compose_command(arm: Arm, output_dir: Path) -> list[str]:
    command = ["docker", "compose", "-f", str(COMPOSE_FILE)]
    if arm.environment or arm.source is not None:
        override = (output_dir / f"compose.{arm.name}.yml").resolve()
        override.write_text(override_compose(arm))
        command += ["-f", str(override)]
    return [*command, "up", "-d", "--force-recreate", "--no-deps", "backend"]


def backend_environment() -> dict[str, str]:
    result = subprocess.run(
        ["docker", "inspect", "backend", "--format", "{{range .Config.Env}}{{println .}}{{end}}"],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    pairs = (line.partition("=") for line in result.stdout.splitlines() if "=" in line)
    return {key: value for key, _, value in pairs}


def backend_app_mount() -> str:
    result = subprocess.run(
        ["docker", "inspect", "backend", "--format", APP_MOUNT_FORMAT],
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def restart_backend(arm: Arm, output_dir: Path) -> bool:
    result = subprocess.run(
        compose_command(arm, output_dir),
        cwd=REPO_ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        print(f"backend recreation failed for arm {arm.name}: {result.stderr.strip()[-400:]}", flush=True)
        return False
    if not wait_for_backend():
        return False
    applied = backend_environment()
    missing = {key: value for key, value in arm.environment.items() if applied.get(key) != value}
    if missing:
        print(f"arm {arm.name} did not reach the backend environment: {missing}", flush=True)
        return False
    expected = str(arm.source or BACKEND_DIR)
    mounted = backend_app_mount()
    if mounted != expected:
        print(f"arm {arm.name} mounted {mounted!r} at /app instead of {expected!r}", flush=True)
        return False
    return True
