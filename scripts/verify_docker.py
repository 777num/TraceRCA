"""Exercise the real image without touching an existing TraceRCA service.

Only the uniquely generated Compose project and its named volumes are removed.
No Docker daemon, host feature, credentials, global context or existing database
is changed. The script is stdlib-only and supports Linux CI and Windows clients.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4


def safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            str(key): "[REDACTED]"
            if re.search(
                r"api.?key|authorization|password|secret|access.?token|refresh.?token|cookie",
                str(key),
                re.I,
            )
            else safe(item)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [safe(item) for item in value]
    if isinstance(value, str):
        return re.sub(
            r"\bsk-[A-Za-z0-9_-]{6,}|\bBearer\s+[^\s\"'<>]+", "[REDACTED]", value, flags=re.I
        )
    return value


class VerificationError(RuntimeError):
    pass


class DockerVerification:
    def __init__(self, args: argparse.Namespace) -> None:
        self.root = Path(args.project_dir).expanduser().resolve()
        self.port = args.port
        if not 1024 <= self.port <= 65535 or self.port == 8765:
            raise ValueError(
                "Use an alternate unprivileged port; 8765 is reserved for the existing service"
            )
        self.report_path = Path(args.report)
        if not self.report_path.is_absolute():
            self.report_path = self.root / self.report_path
        self.docker = args.docker or shutil.which("docker")
        self.timeout = args.timeout
        self.project = "tracerca-verify-" + uuid4().hex[:12]
        self.compose_file: Path | None = None
        self.env_file: Path | None = None
        self.up_attempted = False
        self.report: dict[str, Any] = {
            "started_at": datetime.now(UTC).isoformat(),
            "status": "running",
            "project": self.project,
            "port": self.port,
            "project_dir": str(self.root),
            "scope": "isolated Docker Compose build, HTTP, gates and restart persistence",
            "live_model_calls": False,
            "commands": [],
            "checks": {},
            "cleanup": {},
        }
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def run_command(
        self,
        command: list[str],
        *,
        timeout: float = 600,
        allowed: tuple[int, ...] = (0,),
        record: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        started = time.monotonic()
        try:
            result = subprocess.run(
                command,
                cwd=self.root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            if record:
                self.report["commands"].append(
                    {"args": command, "timed_out": True, "timeout_seconds": timeout}
                )
            raise VerificationError("Container command exceeded its timeout") from exc
        if record:
            self.report["commands"].append(
                {
                    "args": command,
                    "exit_code": result.returncode,
                    "elapsed_seconds": round(time.monotonic() - started, 3),
                    "stdout_tail": result.stdout[-20_000:],
                    "stderr_tail": result.stderr[-20_000:],
                }
            )
        if result.returncode not in allowed:
            raise VerificationError(f"Container command exited {result.returncode}: {command[1:3]}")
        return result

    def compose_command(self, *args: str) -> list[str]:
        if not self.docker or self.compose_file is None or self.env_file is None:
            raise VerificationError("Compose is not configured")
        return [
            self.docker,
            "compose",
            "--project-name",
            self.project,
            "--project-directory",
            str(self.root),
            "--env-file",
            str(self.env_file),
            "-f",
            str(self.compose_file),
            *args,
        ]

    def configure(self, folder: Path) -> None:
        if not self.docker:
            raise VerificationError(
                "No Docker CLI found; install/use an existing approved engine or run this script in Ubuntu CI"
            )
        if not (self.root / "Dockerfile").is_file() or not (self.root / "compose.yaml").is_file():
            raise VerificationError("Project directory requires Dockerfile and compose.yaml")
        version = self.run_command(
            [self.docker, "version", "--format", "{{json .Server}}"], timeout=30
        )
        server = json.loads(version.stdout)
        if not isinstance(server, dict) or server.get("Os") != "linux":
            raise VerificationError(
                "A working Linux container engine is required; no global Docker context was changed"
            )
        self.report["engine"] = {
            key: server.get(key) for key in ("Version", "ApiVersion", "Os", "Arch")
        }
        compose = self.run_command([self.docker, "compose", "version", "--short"], timeout=30)
        self.report["compose_version"] = compose.stdout.strip()
        # Suppress automatic .env loading: this test never needs provider keys.
        self.env_file = folder / "empty.env"
        self.env_file.write_text(
            "# Intentionally empty; offline acceptance only.\n", encoding="utf-8"
        )
        self.compose_file = self.root / "compose.yaml"
        normalized = self.run_command(
            self.compose_command("config", "--format", "json"), timeout=30
        )
        config = json.loads(normalized.stdout)
        if set(config.get("services", {})) != {"tracerca"}:
            raise VerificationError("Acceptance accepts only the known single tracerca service")
        service = config["services"]["tracerca"]
        if service.get("read_only") is not True:
            raise VerificationError("Repository Compose configuration must declare read_only: true")
        build = service.get("build")
        context = build.get("context") if isinstance(build, dict) else build
        if not context or Path(context).resolve() != self.root:
            raise VerificationError("Build context must resolve to this exact project directory")
        for mount in service.get("volumes", []):
            if not isinstance(mount, dict) or mount.get("type") != "volume":
                raise VerificationError(
                    "Only isolated named volumes are allowed; host binds are not used"
                )
        config["name"] = self.project
        service.pop("container_name", None)
        # Replacing the resolved list avoids Compose's additive port merging.
        service["ports"] = [f"127.0.0.1:{self.port}:8765"]
        service["image"] = self.project + ":acceptance"
        service["restart"] = "no"
        environment = service.setdefault("environment", {})
        environment.update(
            TRACERCA_DB="/data/tracerca.db",
            TRACERCA_ALLOW_LIVE="false",
            TRACERCA_ADVISOR_ENABLED="false",
        )
        owned_volumes = []
        for key, volume in config.get("volumes", {}).items():
            if volume.get("external"):
                raise VerificationError("External volumes cannot be used by acceptance")
            volume["name"] = self.project + "_" + key
            owned_volumes.append(volume["name"])
        if not owned_volumes:
            raise VerificationError("A named volume is required to verify restart persistence")
        for key, network in config.get("networks", {}).items():
            if network.get("external"):
                raise VerificationError("External networks cannot be used by acceptance")
            network["name"] = self.project + "_" + key
        self.report["owned_volumes"] = owned_volumes
        self.compose_file = folder / "acceptance.compose.json"
        self.compose_file.write_text(
            json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def request(self, path: str, *, body: dict | None = None) -> dict[str, Any]:
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}",
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"} if body is not None else {},
            method="POST" if body is not None else "GET",
        )
        with self.http.open(request, timeout=30) as response:
            payload = response.read(4 * 1024 * 1024 + 1)
            if len(payload) > 4 * 1024 * 1024:
                raise VerificationError("Unexpectedly large HTTP acceptance response")
            return json.loads(payload)

    def container_id(self) -> str:
        result = self.run_command(self.compose_command("ps", "-q", "tracerca"), timeout=30)
        identifier = result.stdout.strip()
        if not re.fullmatch(r"[a-f0-9]{12,64}", identifier):
            raise VerificationError("Compose did not return exactly one container ID")
        return identifier

    def wait_healthy(self, identifier: str) -> dict[str, Any]:
        deadline, last = time.monotonic() + self.timeout, "not ready"
        while time.monotonic() < deadline:
            try:
                state = json.loads(
                    self.run_command(
                        [self.docker, "inspect", "--format", "{{json .State}}", identifier],
                        timeout=20,
                        record=False,
                    ).stdout
                )
                last = str(state.get("Status")) + "/" + str(state.get("Health", {}).get("Status"))
                if state.get("Status") in {"exited", "dead"}:
                    raise VerificationError(f"Container terminated before becoming healthy: {last}")
                if state.get("Health", {}).get("Status") == "healthy":
                    health = self.request("/api/health")
                    if health.get("status") != "ok" or health.get("live_enabled") is not False:
                        raise VerificationError("Health must be OK with live capture disabled")
                    if health.get("advisor_enabled") is not False:
                        raise VerificationError(
                            "Paid model advisor must be disabled during acceptance"
                        )
                    return {
                        "container_state": state["Status"],
                        "health": "healthy",
                        "started_at": state.get("StartedAt"),
                        "http": health,
                    }
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last = type(exc).__name__
            time.sleep(1)
        raise VerificationError(f"Container did not become healthy: {last}")

    def verify_security(self, identifier: str) -> dict[str, Any]:
        rootfs = self.run_command(
            [self.docker, "inspect", "--format", "{{.HostConfig.ReadonlyRootfs}}", identifier],
            timeout=30,
        )
        if rootfs.stdout.strip().lower() != "true":
            raise VerificationError("Running container does not have a read-only root filesystem")
        uid = int(
            self.run_command(
                [self.docker, "exec", identifier, "id", "-u"], timeout=30
            ).stdout.strip()
        )
        if uid == 0:
            raise VerificationError("Application is running as root")
        probe = (
            "import errno,json,pathlib,sys\n"
            "try:\n pathlib.Path('/app/.tracerca-write-probe').write_text('probe')\n"
            "except OSError as e:\n print(json.dumps({'write_denied':True,'errno':e.errno}));"
            "sys.exit(0 if e.errno in (errno.EROFS,errno.EACCES) else 2)\n"
            "else:\n print(json.dumps({'write_denied':False}));sys.exit(1)\n"
        )
        denied = self.run_command(
            [self.docker, "exec", identifier, "python", "-c", probe], timeout=30
        )
        return {
            "uid": uid,
            "non_root": True,
            "readonly_rootfs": True,
            "root_write_probe": json.loads(denied.stdout),
        }

    def verify_gates(self, identifier: str) -> dict[str, Any]:
        results = {}
        for variant, expected_code, expected_gate in (
            ("baseline", 0, "pass"),
            ("regressed", 1, "fail"),
        ):
            result = self.run_command(
                [
                    self.docker,
                    "exec",
                    identifier,
                    "python",
                    "-m",
                    "tracerca.cli",
                    "gate-demo",
                    "--variant",
                    variant,
                ],
                timeout=120,
                allowed=(expected_code,),
            )
            payload = json.loads(result.stdout)
            comparison = payload["comparison"]
            if comparison["gate"] != expected_gate:
                raise VerificationError(f"Unexpected actual {variant} gate result")
            results[variant] = {"exit_code": result.returncode, "comparison": comparison}
        return results

    def cleanup(self) -> None:
        if not self.up_attempted:
            self.report["cleanup"] = {
                "status": "not_needed",
                "reason": "No Compose resources started",
            }
            return
        if not re.fullmatch(r"tracerca-verify-[a-f0-9]{12}", self.project):
            raise VerificationError("Refusing cleanup for an unverified project name")
        if any(
            not name.startswith(self.project + "_") for name in self.report.get("owned_volumes", [])
        ):
            raise VerificationError("Refusing cleanup of a volume outside this test project")
        self.run_command(self.compose_command("down", "--volumes", "--remove-orphans"), timeout=120)
        containers = self.run_command(
            [
                self.docker,
                "ps",
                "-aq",
                "--filter",
                "label=com.docker.compose.project=" + self.project,
            ],
            timeout=30,
        )
        volumes = self.run_command(
            [
                self.docker,
                "volume",
                "ls",
                "-q",
                "--filter",
                "label=com.docker.compose.project=" + self.project,
            ],
            timeout=30,
        )
        if containers.stdout.strip() or volumes.stdout.strip():
            raise VerificationError("Owned containers or volumes remain after cleanup")
        self.report["cleanup"] = {
            "status": "passed",
            "project": self.project,
            "containers_remaining": 0,
            "volumes_remaining": 0,
        }

    def run(self) -> int:
        exit_code = 1
        with tempfile.TemporaryDirectory(prefix=self.project + "-") as temporary:
            try:
                self.configure(Path(temporary))
                self.up_attempted = True
                self.run_command(self.compose_command("up", "--build", "-d"), timeout=900)
                identifier = self.container_id()
                self.report["container_id"] = identifier
                initial = self.wait_healthy(identifier)
                self.report["checks"]["initial_health"] = initial
                self.report["checks"]["security"] = self.verify_security(identifier)
                seed = self.request("/api/demo/seed", body={})
                if (
                    seed.get("comparison", {}).get("gate") != "fail"
                    or not seed["comparison"]["regressions"]
                ):
                    raise VerificationError(
                        "HTTP demo must actually discover the deliberately regressed candidate"
                    )
                self.report["checks"]["http_demo"] = seed
                self.report["checks"]["cli_gates"] = self.verify_gates(identifier)
                before = self.request("/api/stats")
                original = self.request("/api/runs/" + seed["run_ids"][0])
                self.run_command(self.compose_command("restart", "tracerca"), timeout=120)
                restarted = self.wait_healthy(identifier)
                after = self.request("/api/stats")
                restored = self.request("/api/runs/" + original["id"])
                if before != after or original != restored:
                    raise VerificationError(
                        "Run records or aggregate statistics changed after restart"
                    )
                if initial["started_at"] == restarted["started_at"]:
                    raise VerificationError("Container restart was not observed")
                for case_id in seed["case_ids"]:
                    if self.request("/api/cases/" + case_id).get("approval") != "approved":
                        raise VerificationError("Reviewed cases were not preserved")
                for evaluation_id in (seed["baseline_id"], seed["candidate_id"]):
                    if self.request("/api/evaluations/" + evaluation_id).get("id") != evaluation_id:
                        raise VerificationError("Evaluation records were not preserved")
                self.report["checks"]["restart_persistence"] = {
                    "passed": True,
                    "stats_before": before,
                    "stats_after": after,
                    "restored_run_id": original["id"],
                    "health_after_restart": restarted,
                    "case_ids": seed["case_ids"],
                    "evaluation_ids": [seed["baseline_id"], seed["candidate_id"]],
                }
                self.report["status"], exit_code = "passed", 0
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                IndexError,
                AttributeError,
                VerificationError,
            ) as exc:
                self.report["status"] = "blocked" if not self.up_attempted else "failed"
                self.report["error"] = {"type": type(exc).__name__, "message": str(exc)}
                if self.up_attempted:
                    try:
                        logs = self.run_command(
                            self.compose_command("logs", "--no-color", "--tail", "60"),
                            timeout=30,
                            allowed=tuple(range(256)),
                        )
                        self.report["container_log_tail"] = logs.stdout[-20_000:]
                    except (OSError, VerificationError):
                        pass
                exit_code = 2 if not self.up_attempted else 1
            finally:
                try:
                    self.cleanup()
                except (OSError, VerificationError) as exc:
                    self.report["cleanup"] = {
                        "status": "failed",
                        "error": str(exc),
                        "project": self.project,
                    }
                    self.report["status"], exit_code = "failed", 1
                self.report["finished_at"] = datetime.now(UTC).isoformat()
                self.report_path.parent.mkdir(parents=True, exist_ok=True)
                self.report_path.write_text(
                    json.dumps(safe(self.report), ensure_ascii=False, indent=2), encoding="utf-8"
                )
        print(
            json.dumps(
                {
                    "status": self.report["status"],
                    "report": str(self.report_path),
                    "project": self.project,
                    "port": self.port,
                },
                ensure_ascii=False,
            )
        )
        return exit_code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project-dir", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--port", type=int, default=8875)
    parser.add_argument("--docker", help="Optional approved Docker CLI path")
    parser.add_argument("--report", default=".local/docker-acceptance.json")
    parser.add_argument(
        "--timeout", type=float, default=180, help="Health readiness timeout in seconds"
    )
    args = parser.parse_args()
    if args.timeout <= 0 or args.timeout > 600:
        parser.error("--timeout must be between 0 and 600 seconds")
    try:
        return DockerVerification(args).run()
    except ValueError as exc:
        parser.error(str(exc))
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
