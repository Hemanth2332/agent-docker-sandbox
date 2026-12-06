"""Integration tests for the Docker sandbox engine (needs a running Docker daemon)."""

from pathlib import Path

import docker
import pytest

from agent_docker_sandbox import DockerSandbox, SandboxConfig

IMAGE = "agent-docker-sandbox-base:test"
DOCKERFILE_DIR = Path(__file__).resolve().parent.parent / "docker"


@pytest.fixture(scope="session")
def image():
    try:
        client = docker.from_env()
        client.ping()
    except docker.errors.DockerException:
        pytest.skip("Docker daemon not available")
    client.images.build(path=str(DOCKERFILE_DIR), tag=IMAGE, rm=True)
    return IMAGE


@pytest.fixture(scope="module")
def sbx(image):
    with DockerSandbox(SandboxConfig(image=image, timeout=10, max_output_bytes=10_000)) as s:
        yield s


def test_execute_basic(sbx):
    r = sbx.execute("echo hello && id -u && pwd")
    assert r.exit_code == 0
    assert r.output.split() == ["hello", "1000", "/workspace"]


def test_exit_code_and_stderr(sbx):
    r = sbx.execute("echo oops >&2; exit 3")
    assert r.exit_code == 3
    assert "oops" in r.output


def test_timeout_kills_process_tree(sbx):
    r = sbx.execute("sleep 100 & sleep 100", timeout=2)
    assert r.exit_code == 124
    assert "timed out" in r.output
    # Count "sleep 100" processes (the container's own `sleep infinity` keepalive is PID 1's child).
    leftover = sbx.execute(
        "for f in /proc/[0-9]*/cmdline; do tr '\\0' ' ' < $f 2>/dev/null; echo; done | grep -c '^sleep 100' || true"
    )
    assert leftover.output.strip() == "0"


def _running(sbx, needle):
    """How many processes in the sandbox have a command line starting with `needle`."""
    r = sbx.execute(
        "for f in /proc/[0-9]*/cmdline; do tr '\\0' ' ' < $f 2>/dev/null; echo; done"
        f" | grep -c '^{needle}' || true"
    )
    return int(r.output.strip() or 0)


def test_output_cap_kills_command(sbx):
    r = sbx.execute("yes capped-output & yes capped-output")
    assert r.truncated
    assert "terminated" in r.output
    assert _running(sbx, "yes capped-output") == 0


def test_upload_download_roundtrip(sbx):
    data = bytes(range(256))
    up = sbx.upload_files([("/workspace/a/b/blob.bin", data), ("rel.txt", b"hi")])
    assert [u.error for u in up] == [None, None]
    down = sbx.download_files(["/workspace/a/b/blob.bin", "/workspace/rel.txt", "/nope", "/workspace/a"])
    assert down[0].content == data
    assert down[1].content == b"hi"
    assert down[2].error == "file_not_found"
    assert down[3].error == "is_directory"
    assert sbx.execute("stat -c %u /workspace/a/b/blob.bin").output.strip() == "1000"


def test_read_only_rootfs_and_no_network(sbx):
    assert sbx.upload_files([("/etc/evil", b"x")])[0].error == "permission_denied"
    r = sbx.execute("python -c \"import urllib.request; urllib.request.urlopen('http://1.1.1.1', timeout=3)\"")
    assert r.exit_code != 0


def test_deepagents_file_tools(sbx):
    assert sbx.write("/workspace/notes.md", "line one\nline two\n").error is None
    assert sbx.edit("/workspace/notes.md", "two", "2").error is None
    assert "line 2" in str(sbx.read("/workspace/notes.md"))
    assert sbx.grep("line", path="/workspace").error is None


def test_python_and_uv_run_as_sandbox_user(sbx):
    sbx.upload_files([("/workspace/hello.py", b"print('hi from uv')")])
    r = sbx.execute("uv run hello.py")
    assert r.exit_code == 0, r.output
    assert "hi from uv" in r.output


def test_host_dir_bind_mount(image, tmp_path):
    with DockerSandbox(SandboxConfig(image=image, host_dir=tmp_path)) as s:
        assert s.write("/workspace/out/report.md", "# hi").error is None
    assert (tmp_path / "out" / "report.md").read_text() == "# hi"


def test_named_volume_persists_across_sandboxes(image):
    client = docker.from_env()
    name = "agent-docker-sandbox-test-persist"
    try:
        with DockerSandbox(SandboxConfig(image=image, volume_name=name)) as s:
            assert s.write("/workspace/state.txt", "kept").error is None
        with DockerSandbox(SandboxConfig(image=image, volume_name=name)) as s:
            assert s.download_files(["/workspace/state.txt"])[0].content == b"kept"
        assert client.volumes.get(name)
    finally:
        try:
            client.volumes.get(name).remove(force=True)
        except docker.errors.NotFound:
            pass


def test_readme_direct_usage(image):
    with DockerSandbox(SandboxConfig(image=image)) as sbx:
        result = sbx.execute("python -c 'print(2 + 2)'")
        assert (result.output, result.exit_code) == ("4\n", 0)
        sbx.upload_files([("/workspace/data.csv", b"a,b\n1,2\n")])
        [file] = sbx.download_files(["/workspace/data.csv"])
        assert file.content == b"a,b\n1,2\n"


def test_missing_image_raises(image):
    from agent_docker_sandbox import SandboxError

    with pytest.raises(SandboxError):
        DockerSandbox(SandboxConfig(image="agent-docker-sandbox-does-not-exist:nope")).start()


def test_close_removes_container_and_volume(image):
    client = docker.from_env()
    s = DockerSandbox(SandboxConfig(image=image)).start()
    name = s.container_name
    s.close()
    assert not client.containers.list(all=True, filters={"name": name})
    assert not client.volumes.list(filters={"name": name})


# ---------------------------------------------------------------- zero-setup images


def test_default_config_works_on_stock_image(image):
    """No custom image: DockerSandbox() pulls python slim and just works."""
    with DockerSandbox() as s:
        r = s.execute("id -u && pwd")
        assert r.exit_code == 0, r.output
        assert r.output.split() == ["1000", "/workspace"]
        assert s.write("/workspace/a.txt", "hello\n").error is None
        assert s.edit("/workspace/a.txt", "hello", "bye").error is None
        assert "bye" in str(s.read("/workspace/a.txt"))
        r = s.execute("sleep 100 & sleep 100", timeout=2)
        assert r.exit_code == 124


def test_host_side_timeout_fallback(image):
    """Images without `timeout` still get a time limit, enforced from the host."""
    with DockerSandbox(SandboxConfig(image=image)) as s:
        s._has_timeout = False
        r = s.execute("sleep 100 & sleep 100", timeout=2)
        assert r.exit_code == 124
        assert "timed out" in r.output
        assert _running(s, "sleep 100") == 0


def test_busybox_image():
    """Alpine has BusyBox tools and no python3: execute and file transfer still work."""
    with DockerSandbox(SandboxConfig(image="alpine:3.20", timeout=10, max_output_bytes=5_000)) as s:
        r = s.execute("echo hi; id -u")
        assert r.output.split() == ["hi", "1000"], r.output
        assert s.upload_files([("/workspace/x.txt", b"x")])[0].error is None
        assert s.download_files(["/workspace/x.txt"])[0].content == b"x"
        assert s.execute("sleep 100", timeout=2).exit_code == 124
        assert s.execute("yes busybox-out").truncated
        leftover = s.execute("ps -o args | grep -c '^yes busybox-out' || true").output.strip()
        assert leftover == "0", leftover


def test_cleanup_orphans_keeps_named_volumes(image):
    client = docker.from_env()
    crashed = DockerSandbox(SandboxConfig(image=image)).start()  # never closed: simulates a crash
    named = DockerSandbox(SandboxConfig(image=image, volume_name="agent-docker-sandbox-test-keep")).start()
    try:
        assert DockerSandbox.cleanup_orphans() >= 3  # two containers + one throwaway volume
        assert not client.containers.list(all=True, filters={"label": "agent-docker-sandbox"})
        assert not client.volumes.list(filters={"name": crashed.container_name})
        assert client.volumes.get("agent-docker-sandbox-test-keep")
    finally:
        crashed._closed = named._closed = True  # already cleaned up
        client.volumes.get("agent-docker-sandbox-test-keep").remove(force=True)


def test_user_resolution(monkeypatch, tmp_path):
    from agent_docker_sandbox import engine

    assert engine._resolve_user(SandboxConfig()) == "1000:1000"
    assert engine._resolve_user(SandboxConfig(user="2000:3000", host_dir=tmp_path)) == "2000:3000"
    assert engine._resolve_user(SandboxConfig(user=None)) is None

    # Linux/macOS host mounting a folder: run as the host user...
    monkeypatch.setattr(engine.os, "getuid", lambda: 1234, raising=False)
    monkeypatch.setattr(engine.os, "getgid", lambda: 5678, raising=False)
    assert engine._resolve_user(SandboxConfig(host_dir=tmp_path)) == "1234:5678"
    assert engine._resolve_user(SandboxConfig()) == "1000:1000"  # volumes keep 1000
    # ...but never as host root.
    monkeypatch.setattr(engine.os, "getuid", lambda: 0, raising=False)
    assert engine._resolve_user(SandboxConfig(host_dir=tmp_path)) == "1000:1000"
