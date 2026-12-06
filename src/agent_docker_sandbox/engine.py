"""A Docker-based sandbox engine for deepagents.

Drives the Docker Engine directly through the Docker SDK (no API server). One
`DockerSandbox` owns one long-lived container; every agent tool call
(`execute`, `ls`, `read`, `write`, `edit`, `grep`, `glob`) runs inside it.

Only four primitives are implemented here: `execute`, `upload_files`,
`download_files` and `id`. `BaseSandbox` builds all file tools on top of them.
"""

from __future__ import annotations

import atexit
import io
import logging
import os
import posixpath
import shlex
import tarfile
import threading
import time
import uuid
import weakref
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import docker
from docker.errors import APIError, DockerException, NotFound
from docker.models.containers import Container
from deepagents.backends.protocol import (
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
)
from deepagents.backends.sandbox import BaseSandbox

log = logging.getLogger(__name__)

LABEL = "agent-docker-sandbox"
DEFAULT_IMAGE = "python:3.13-slim"
TIMEOUT_EXIT_CODE = 124  # reported for every timeout, like GNU `timeout`
_TIMEOUT_EXIT_CODES = {124, 137, 143}
_HOST_GRACE_SECONDS = 10  # host-side safety margin on top of the in-container timeout

# Runs inside the container. When available, `setsid -w` puts the command in its
# own session, and `timeout` enforces the wall-clock limit (TERM, then KILL after
# 2s). Without them the host side enforces the limit. The pid file holds the
# wrapper shell's pid (= the session id under setsid) so the host can kill the
# command early, e.g. when the output cap is hit.
_WRAPPER_TEMPLATE = 'echo $$ > "$SBX_PID_FILE"; {run}; rc=$?; rm -f "$SBX_PID_FILE"; exit $rc'
_RUN_WITH_TIMEOUT = 'timeout -k 2 "$SBX_TIMEOUT" sh -c "$SBX_CMD"'
_RUN_PLAIN = 'sh -c "$SBX_CMD"'
# Kills everything the command started. Killing the process *group* is not enough:
# GNU `timeout` moves itself and the command into a new group. The session survives
# that, so kill every process whose session (or, without setsid, parent) is the
# wrapper. /proc/PID/stat fields after "comm)": state ppid pgrp session ...
# Uses `kill -s KILL`, the one spelling both dash and BusyBox accept.
_KILL_TREE = r"""
f=$1; sid=$(cat "$f" 2>/dev/null) || exit 0; rm -f "$f"
for s in /proc/[0-9]*/stat; do
  l=$(cat "$s" 2>/dev/null) || continue
  set -- ${l##*) }
  if [ "$4" = "$sid" ] || [ "$2" = "$sid" ]; then
    p=${s#/proc/}; kill -s KILL "${p%/stat}" 2>/dev/null
  fi
done
kill -s KILL "$sid" 2>/dev/null; true
"""
# Probes what the image offers, once per container.
_PROBE = (
    "setsid -w true 2>/dev/null && echo setsid; "
    "command -v timeout >/dev/null 2>&1 && echo timeout; "
    "command -v python3 >/dev/null 2>&1 && echo python3; "
    'test -w "$1" && echo writable; true'
)
# Keeps the container alive; portable to images without `sleep infinity`.
_KEEPALIVE = ["sh", "-c", "while :; do sleep 3600; done"]


@dataclass(frozen=True)
class SandboxConfig:
    """How a sandbox container is created and constrained."""

    image: str = DEFAULT_IMAGE  # any image with `sh`; python3 is needed for file tools
    workdir: str = "/workspace"

    # Workspace storage: bind-mount a host folder, or (default) use a named volume.
    host_dir: Path | None = None
    volume_name: str | None = None  # reuse a volume across runs, e.g. one per thread_id
    keep_volume: bool = False  # keep the named volume after close()

    # Isolation
    network: bool = False  # False = no network at all
    # "auto": your own uid:gid when mounting host_dir on Linux/macOS (so files in it stay
    # yours and writable), otherwise 1000:1000. Or "uid:gid" explicitly; None = image default.
    user: str | None = "auto"
    read_only_rootfs: bool = True
    tmp_size: str = "256m"
    runtime: str | None = None  # e.g. "runsc" for gVisor (Linux hosts only)

    # Resource limits
    memory: str = "512m"
    cpus: float = 1.0
    pids_limit: int = 256

    # Command defaults
    timeout: int = 120
    max_output_bytes: int = 100_000

    env: dict[str, str] = field(default_factory=dict)


class SandboxError(RuntimeError):
    pass


class DockerSandbox(BaseSandbox):
    """A deepagents sandbox backend backed by one Docker container."""

    def __init__(
        self, config: SandboxConfig | None = None, *, client: docker.DockerClient | None = None
    ):
        self.config = config = config or SandboxConfig()
        self._client = client or docker.from_env()
        self._sid = uuid.uuid4().hex[:12]
        self._container: Container | None = None
        self._created_volume: str | None = None
        self._lock = threading.Lock()
        self._closed = False
        self._has_setsid = self._has_timeout = False
        self._user = _resolve_user(config)
        self._uid, self._gid = _parse_user(self._user)
        atexit.register(_close_ref, weakref.ref(self))

    # ------------------------------------------------------------------ lifecycle

    @property
    def id(self) -> str:
        return self._sid

    @property
    def container_name(self) -> str:
        return f"agent-docker-sandbox-{self._sid}"

    def start(self) -> DockerSandbox:
        self._ensure_started()
        return self

    def _ensure_started(self) -> Container:
        if self._container is not None:
            return self._container
        with self._lock:
            if self._container is not None:
                return self._container
            if self._closed:
                raise SandboxError("sandbox is closed")
            self._container = self._start_container()
            return self._container

    def _start_container(self) -> Container:
        cfg = self.config
        self._ensure_image()

        if cfg.host_dir is not None:
            host = Path(cfg.host_dir).resolve()
            host.mkdir(parents=True, exist_ok=True)
            volumes = {str(host): {"bind": cfg.workdir, "mode": "rw"}}
        else:
            name = cfg.volume_name or self.container_name
            try:
                self._client.volumes.get(name)
            except NotFound:
                # Only throwaway volumes are deleted on close() or by cleanup_orphans();
                # a volume the caller named persists.
                ephemeral = cfg.volume_name is None
                labels = {LABEL: "1", f"{LABEL}.ephemeral": "1" if ephemeral else "0"}
                self._client.volumes.create(name, labels=labels)
                if ephemeral:
                    self._created_volume = name
            volumes = {name: {"bind": cfg.workdir, "mode": "rw"}}

        env = {
            # The rootfs is read-only, so point every tool's scratch space at /tmp.
            "HOME": "/tmp",
            "MPLCONFIGDIR": "/tmp/.matplotlib",
            "UV_CACHE_DIR": "/tmp/.uv-cache",
            "PYTHONDONTWRITEBYTECODE": "1",
            **cfg.env,
        }

        kwargs: dict = dict(
            image=cfg.image,
            command=_KEEPALIVE,
            name=self.container_name,
            detach=True,
            init=True,  # reaps orphaned processes so they don't eat the pids limit
            working_dir=cfg.workdir,
            volumes=volumes,
            environment=env,
            labels={LABEL: "1", f"{LABEL}.id": self._sid},
            network_mode="bridge" if cfg.network else "none",
            mem_limit=cfg.memory,
            memswap_limit=cfg.memory,  # no swap beyond the memory limit
            nano_cpus=int(cfg.cpus * 1e9),
            pids_limit=cfg.pids_limit,
            cap_drop=["ALL"],
            security_opt=["no-new-privileges"],
            read_only=cfg.read_only_rootfs,
            tmpfs={"/tmp": f"rw,exec,nosuid,nodev,size={cfg.tmp_size},mode=1777"},
        )
        if self._user:
            kwargs["user"] = self._user
        if cfg.runtime:
            kwargs["runtime"] = cfg.runtime

        try:
            container = self._client.containers.run(**kwargs)
            self._prepare(container, volumes)
        except DockerException as e:
            self._remove_quietly()
            raise SandboxError(f"failed to start sandbox container: {e}") from e
        log.info("sandbox %s started (%s)", self._sid, cfg.image)
        return container

    def _ensure_image(self) -> None:
        image = self.config.image
        try:
            self._client.images.get(image)
            return
        except NotFound:
            pass
        log.info("pulling image %s", image)
        try:
            self._client.images.pull(image)
        except DockerException as e:
            raise SandboxError(f"image {image!r} not found locally and could not be pulled: {e}") from e

    def _probe(self, container: Container) -> set[str]:
        _, out = container.exec_run(["sh", "-c", _PROBE, "sh", self.config.workdir])
        return set((out or b"").decode(errors="replace").split())

    def _prepare(self, container: Container, volumes: dict) -> None:
        """Detect what the image supports and make sure the workspace is writable."""
        found = self._probe(container)
        self._has_setsid = "setsid" in found
        self._has_timeout = "timeout" in found

        if "writable" not in found and self.config.host_dir is None and self._uid:
            # A new volume, or one mounted where the image has a root-owned dir, belongs
            # to root. Hand its top directory to the sandbox user with a one-off container.
            self._client.containers.run(
                self.config.image,
                entrypoint=["chown", f"{self._uid}:{self._gid}", self.config.workdir],
                command=[],
                user="0:0",
                volumes=volumes,
                network_mode="none",
                cap_drop=["ALL"],
                cap_add=["CHOWN"],
                security_opt=["no-new-privileges"],
                labels={LABEL: "1"},
                remove=True,
            )
            found = self._probe(container)

        if "writable" not in found:
            log.warning("workspace %s is not writable by user %s", self.config.workdir, self._user)
        if "python3" not in found:
            log.warning(
                "image %s has no python3: execute() works, but deepagents' file tools "
                "(read, edit, ls, grep, glob) need it",
                self.config.image,
            )

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._remove_quietly()
            self._container = None

    def _remove_quietly(self) -> None:
        try:
            self._client.containers.get(self.container_name).remove(force=True)
        except DockerException:
            pass
        if self._created_volume and not self.config.keep_volume:
            try:
                self._client.volumes.get(self._created_volume).remove(force=True)
            except DockerException:
                pass

    def __enter__(self) -> DockerSandbox:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.close()

    @classmethod
    def cleanup_orphans(cls, client: docker.DockerClient | None = None) -> int:
        """Remove sandbox containers, and their throwaway volumes, left behind by crashed
        processes. Volumes created with `volume_name` are kept. Don't call this while
        other sandboxes are running: their containers are removed too.

        Returns the number of containers and volumes removed.
        """
        client = client or docker.from_env()
        removed = 0
        for c in client.containers.list(all=True, filters={"label": LABEL}):
            c.remove(force=True)
            removed += 1
        for v in client.volumes.list(filters={"label": f"{LABEL}.ephemeral=1"}):
            try:
                v.remove(force=True)
                removed += 1
            except DockerException:
                pass  # still in use
        return removed

    def snapshot(self, repository: str, tag: str = "latest") -> str:
        """Commit the container's filesystem to an image (the workspace volume is not included)."""
        image = self._ensure_started().commit(repository=repository, tag=tag)
        return image.id

    # ------------------------------------------------------------------ execute

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        container = self._ensure_started()
        api = self._client.api
        limit = timeout if timeout and timeout > 0 else self.config.timeout
        cap = self.config.max_output_bytes
        pid_file = f"/tmp/.agent-docker-sandbox-exec-{uuid.uuid4().hex}.pid"

        script = _WRAPPER_TEMPLATE.format(run=_RUN_WITH_TIMEOUT if self._has_timeout else _RUN_PLAIN)
        argv = ["setsid", "-w", "sh", "-c", script] if self._has_setsid else ["sh", "-c", script]
        exec_id = api.exec_create(
            container.id,
            argv,
            environment={"SBX_CMD": command, "SBX_TIMEOUT": str(limit), "SBX_PID_FILE": pid_file},
            workdir=self.config.workdir,
            stdout=True,
            stderr=True,
        )["Id"]
        stream = api.exec_start(exec_id, stream=True, demux=False)

        chunks: list[bytes] = []
        size = 0
        capped = threading.Event()

        def pump() -> None:
            # Keep reading to EOF even past the cap: Docker blocks the exec (and any
            # inspect of it) while its output stream has unread data.
            nonlocal size
            for chunk in stream:
                if capped.is_set():
                    continue
                chunks.append(chunk)
                size += len(chunk)
                if size > cap:
                    capped.set()

        start = time.monotonic()
        reader = threading.Thread(target=pump, daemon=True)
        reader.start()
        # With `timeout` in the image the limit is enforced inside the container and the
        # host only steps in if that fails; without it the host enforces it directly.
        deadline = start + (limit + _HOST_GRACE_SECONDS if self._has_timeout else limit)
        while reader.is_alive() and not capped.is_set() and time.monotonic() < deadline:
            reader.join(0.05)
        host_timed_out = reader.is_alive() and not capped.is_set()

        if capped.is_set() or host_timed_out:
            self._kill_group(container, pid_file)
            reader.join(5)

        exit_code = self._wait_exit_code(exec_id)
        output = b"".join(chunks)[:cap].decode("utf-8", errors="replace")

        if capped.is_set():
            output += f"\n[output exceeded {cap} bytes; command was terminated]"
        elif host_timed_out or (
            # GNU timeout exits 124; BusyBox's exits with the signal status (143 TERM, 137 KILL).
            exit_code in _TIMEOUT_EXIT_CODES and time.monotonic() - start >= limit
        ):
            output += f"\n[command timed out after {limit}s]"
            exit_code = TIMEOUT_EXIT_CODE

        return ExecuteResponse(output=output, exit_code=exit_code, truncated=capped.is_set())

    def _kill_group(self, container: Container, pid_file: str) -> None:
        # Detached, so a slow or stuck Docker call can never block execute().
        api = self._client.api
        try:
            kill_id = api.exec_create(container.id, ["sh", "-c", _KILL_TREE, "sh", pid_file])["Id"]
            api.exec_start(kill_id, detach=True)
        except DockerException:
            return
        self._wait_exit_code(kill_id)

    def _wait_exit_code(self, exec_id: str, wait: float = 5.0) -> int | None:
        """Exit code of an exec, waiting briefly for it to finish; None if it hasn't."""
        deadline = time.monotonic() + wait
        while True:
            try:
                info = self._client.api.exec_inspect(exec_id)
            except DockerException:
                return None
            if not info.get("Running") or time.monotonic() >= deadline:
                return info.get("ExitCode")
            time.sleep(0.05)

    # ------------------------------------------------------------------ files

    def _resolve(self, path: str) -> str | None:
        if not path or "\x00" in path:
            return None
        if not path.startswith("/"):
            path = posixpath.join(self.config.workdir, path)
        return posixpath.normpath(path)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        container = self._ensure_started()
        errors: dict[str, str | None] = {}
        by_dir: dict[str, list[tuple[str, str, bytes]]] = defaultdict(list)

        for path, data in files:
            resolved = self._resolve(path)
            if resolved is None or resolved == "/":
                errors[path] = "invalid_path"
                continue
            by_dir[posixpath.dirname(resolved)].append((path, posixpath.basename(resolved), data))

        if by_dir:
            # Create parent dirs as the sandbox user, so the agent owns them.
            mkdir = self.execute("mkdir -p -- " + " ".join(shlex.quote(d) for d in by_dir))
            if mkdir.exit_code != 0:
                log.debug("mkdir failed: %s", mkdir.output)

        for directory, items in by_dir.items():
            buf = io.BytesIO()
            with tarfile.open(fileobj=buf, mode="w") as tar:
                for _, name, data in items:
                    info = tarfile.TarInfo(name)
                    info.size = len(data)
                    info.mode = 0o644
                    info.uid, info.gid = self._uid, self._gid
                    info.mtime = int(time.time())
                    tar.addfile(info, io.BytesIO(data))
            # Extract into the parent dir itself: Docker refuses archives aimed at a
            # read-only rootfs path even when the entries would land in a volume.
            try:
                container.put_archive(directory, buf.getvalue())
                err = None
            except NotFound:
                err = "invalid_path"
            except APIError as e:
                err = _map_api_error(e)
            for original, _, _ in items:
                errors[original] = err

        return [FileUploadResponse(path=p, error=errors.get(p)) for p, _ in files]

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        container = self._ensure_started()
        results = []
        for path in paths:
            resolved = self._resolve(path)
            if resolved is None:
                results.append(FileDownloadResponse(path=path, error="invalid_path"))
                continue
            try:
                stream, stat = container.get_archive(resolved)
            except NotFound:
                results.append(FileDownloadResponse(path=path, error="file_not_found"))
                continue
            except APIError as e:
                results.append(FileDownloadResponse(path=path, error=_map_api_error(e)))
                continue

            if stat.get("mode", 0) & (1 << 31):  # Go's os.ModeDir bit
                results.append(FileDownloadResponse(path=path, error="is_directory"))
                continue

            with tarfile.open(fileobj=io.BytesIO(b"".join(stream))) as tar:
                member = tar.next()
                extracted = tar.extractfile(member) if member else None
                if extracted is None:
                    results.append(FileDownloadResponse(path=path, error="file_not_found"))
                else:
                    results.append(FileDownloadResponse(path=path, content=extracted.read()))
        return results


_FALLBACK_USER = "1000:1000"


def _resolve_user(config: SandboxConfig) -> str | None:
    if config.user != "auto":
        return config.user
    # A bind-mounted host folder keeps its host ownership on Linux. Running as the host
    # user keeps it writable and leaves files owned by you. Never map to host root.
    getuid = getattr(os, "getuid", None)  # absent on Windows, where Docker Desktop maps ownership
    if config.host_dir is not None and getuid is not None and getuid() != 0:
        return f"{getuid()}:{os.getgid()}"
    return _FALLBACK_USER


def _parse_user(user: str | None) -> tuple[int, int]:
    if not user:
        return 0, 0
    uid, _, gid = user.partition(":")
    try:
        return int(uid), int(gid or uid)
    except ValueError:
        return 0, 0  # named user: Docker resolves ownership itself


def _map_api_error(e: APIError) -> str:
    text = str(e).lower()
    if "read-only" in text or "permission" in text:
        return "permission_denied"
    if "is a directory" in text or "not a directory" in text:
        return "is_directory"
    return str(e)


def _close_ref(ref: weakref.ReferenceType[DockerSandbox]) -> None:
    sandbox = ref()
    if sandbox is not None:
        sandbox.close()
