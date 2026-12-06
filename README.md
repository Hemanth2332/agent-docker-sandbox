# agent-docker-sandbox

**Docker sandbox for AI agents.** Run [LangChain deepagents](https://github.com/langchain-ai/deepagents)
code, shell commands and file tools in a secure, isolated Docker container on your own machine.
A local, free alternative to cloud sandboxes like Daytona, E2B, Modal and Runloop: no account,
no API key, nothing leaves your machine.

```python
from deepagents import create_deep_agent
from agent_docker_sandbox import DockerSandbox

with DockerSandbox() as sandbox:
    agent = create_deep_agent(model=model, backend=sandbox)
    agent.invoke({"messages": [{"role": "user", "content": "Write and run a prime sieve"}]})
```

No Dockerfile or setup needed: agent-docker-sandbox pulls a stock Python image the first time and
prepares it for you.

**Use it when you want to:**

- run deepagents (or any LangChain/LangGraph agent) that executes code, without giving it your machine
- give an AI coding or data-analysis agent a safe place to run Python and shell commands
- run agent sandboxes locally instead of paying for a hosted sandbox service

## Why agent-docker-sandbox

- **Locked down by default:** no network, a non-root user, all Linux capabilities dropped,
  `no-new-privileges`, a read-only root filesystem, and memory, CPU and process limits. You
  loosen what you need instead of remembering to tighten everything.
- **Everything runs inside the container:** `execute`, `ls`, `read`, `write`, `edit`, `grep`
  and `glob` all go through the container. Paths, permissions and file ownership match what
  the agent's own commands see, and nothing touches the host except the workspace you mount.
- **Commands can't run away:** each command runs with a time limit. When it times out,
  every process it started is killed too, including ones running in the background. Output
  is streamed and capped, and a command that hits the cap is stopped instead of filling memory.
- **Workspaces that persist when you want them to:** mount a host folder, or use a Docker
  volume you can reuse across runs, for example one per conversation.
- **Small and dependency-light:** one module on top of the official Docker SDK.

## Install

```bash
pip install agent-docker-sandbox
# or
uv add agent-docker-sandbox
```

You need Python 3.11+ and a running Docker daemon (Docker Desktop on Windows and macOS, or
Docker Engine on Linux).

## Quickstart

```python
from pathlib import Path

from deepagents import create_deep_agent
from agent_docker_sandbox import DockerSandbox, SandboxConfig

sandbox = DockerSandbox(
    SandboxConfig(
        host_dir=Path("work_dir"),  # your folder, seen as /workspace inside the sandbox
        timeout=120,
    )
)

agent = create_deep_agent(
    model=model,
    system_prompt=(
        "You are a data analyst. Your working directory is /workspace: "
        "read inputs from there and save every output there."
    ),
    backend=sandbox,
)

try:
    for step in agent.stream({"messages": [{"role": "user", "content": "Summarize sales.csv"}]}):
        print(step)
finally:
    sandbox.close()
```

**Tell the agent about `/workspace` in its system prompt.** The root filesystem is read-only,
so writes anywhere other than `/workspace` and `/tmp` fail with `permission_denied`.

The container starts on first use and is removed by `close()`, when a `with` block exits, or
when the Python process exits. By default agent-docker-sandbox uses `python:3.13-slim` and pulls it if
it's missing.

## Using your own image

The default image has Python's standard library only, and the sandbox has no network, so the
agent can't `pip install` at run time. When it needs packages, bake them into an image:

```dockerfile
FROM python:3.13-slim
RUN pip install --no-cache-dir pandas scipy matplotlib
```

```bash
docker build -t my-agent-image .
```

```python
DockerSandbox(SandboxConfig(image="my-agent-image"))
```

That's all. You don't need to create a user or a workspace folder: agent-docker-sandbox runs as a
non-root user and makes the workspace writable for it.

Any image with a POSIX `sh` works. What else it has changes what you get:

| In the image | Without it |
|---|---|
| `python3` | `execute` and file upload/download work, but deepagents' `read`, `edit`, `ls`, `grep` and `glob` tools don't (they run Python helpers in the sandbox) |
| `timeout`, `setsid -w` (in Debian and Ubuntu images) | Time limits and cleanup still work, enforced from the host instead of inside the container |

## Configuration

Everything is set through `SandboxConfig`:

| Field | Default | What it does |
|---|---|---|
| `image` | `"python:3.13-slim"` | Image to run; pulled automatically if missing |
| `workdir` | `"/workspace"` | Working directory and workspace mount point |
| `host_dir` | `None` | Host folder to mount at `workdir`. `None` uses a Docker volume |
| `volume_name` | `None` | Use this named volume (created if missing) instead of a fresh one |
| `keep_volume` | `False` | Keep the throwaway volume after `close()` (named volumes are always kept) |
| `network` | `False` | `True` allows outbound network access |
| `user` | `"auto"` | Non-root user to run as. `"auto"` uses your own uid:gid when `host_dir` is set on Linux or macOS (so files stay yours and writable), otherwise `1000:1000`. Or give `"uid:gid"`; `None` uses the image's default user |
| `read_only_rootfs` | `True` | Mount the root filesystem read-only |
| `tmp_size` | `"256m"` | Size of the writable in-memory `/tmp` |
| `runtime` | `None` | Container runtime, for example `"runsc"` for gVisor |
| `memory` | `"512m"` | Memory limit (no swap beyond it) |
| `cpus` | `1.0` | CPU limit |
| `pids_limit` | `256` | Maximum number of processes |
| `timeout` | `120` | Default command time limit, in seconds |
| `max_output_bytes` | `100_000` | Output cap per command |
| `env` | `{}` | Extra environment variables |

agent-docker-sandbox sets `HOME=/tmp`, `MPLCONFIGDIR` and `UV_CACHE_DIR` under `/tmp`, so tools that
write caches (matplotlib, uv, pip) work on the read-only filesystem. Values in `env` override
these.

## Recipes

**One persistent workspace per conversation.** Reuse a named volume so the agent finds its
files again on the next run:

```python
sandbox = DockerSandbox(
    SandboxConfig(volume_name=f"agent-{thread_id}")
)
```

A volume you name yourself is never deleted by agent-docker-sandbox. Remove it with
`docker volume rm agent-<thread_id>` when you no longer need it.

**Allow network access.** For example, so the agent can call an API:

```python
SandboxConfig(network=True)
```

**Install packages at run time.** Needs network access and a writable system, so it weakens
isolation. Prefer [baking packages into the image](#using-your-own-image).

```python
SandboxConfig(network=True, user=None, read_only_rootfs=False)
```

**Stronger isolation with gVisor.** On a Linux host with
[gVisor](https://gvisor.dev/docs/user_guide/install/) installed and registered with Docker:

```python
SandboxConfig(runtime="runsc")
```

**Use it without an agent.** The sandbox is a normal deepagents backend, so you can call it
directly:

```python
with DockerSandbox() as sbx:
    result = sbx.execute("python -c 'print(2 + 2)'")
    print(result.output, result.exit_code)    # "4\n" 0

    sbx.upload_files([("/workspace/data.csv", b"a,b\n1,2\n")])
    [file] = sbx.download_files(["/workspace/data.csv"])
    print(file.content)
```

**Clean up after a crash.** Remove containers and throwaway volumes left behind by processes
that died before closing their sandbox. Volumes you named are kept. It also removes running
sandboxes, so call it at startup, before creating any:

```python
DockerSandbox.cleanup_orphans()
```

**Snapshot a sandbox.** Save the container's filesystem as an image you can start new
sandboxes from (the workspace volume is not included):

```python
image_id = sbx.snapshot("my-agent-image", tag="after-setup")
```

## Command results

`execute()` returns deepagents' `ExecuteResponse`:

- `output`: stdout and stderr combined
- `exit_code`: the command's exit code; `124` means it hit the time limit (on every image)
- `truncated`: `True` if the output cap was reached and the command was stopped

On timeout or truncation, a short note is appended to `output` so the agent knows what
happened. Pass `timeout=` to `execute()` to override the default for one command.

If the container can't start, for example because the image doesn't exist and can't be
pulled, agent-docker-sandbox raises `agent_docker_sandbox.SandboxError`.

## Security notes

agent-docker-sandbox reduces what a misbehaving agent can do, but a container is not a perfect security
boundary: it shares the host's kernel. For code you really don't trust:

- use `runtime="runsc"` (gVisor) on a Linux host, or run Docker inside a VM
- keep `network=False` unless the agent needs it
- mount a dedicated workspace folder, never your home directory or a project with secrets
- keep the resource limits; they stop runaway loops and fork bombs

Anyone who can reach the Docker daemon controls the host, so don't expose the daemon to the
agent.

## FAQ

**How do I run deepagents in a Docker sandbox locally?**
`pip install agent-docker-sandbox`, then pass `DockerSandbox()` as the `backend` of
`create_deep_agent`. See [Quickstart](#quickstart).

**How is this different from Daytona, E2B, Modal or Runloop sandboxes?**
Those are hosted services: code runs on their servers and you need an account and API key.
agent-docker-sandbox runs the sandbox on your own machine with Docker, for free, and nothing
leaves your machine.

**How is this different from `deepagents-docker`?**
Both run deepagents in Docker. agent-docker-sandbox is locked down by default (no network,
non-root, read-only filesystem, no capabilities) and runs the file tools inside the container
instead of on the host folder.

**Can I use it without deepagents?**
Yes. `DockerSandbox` works on its own: call `execute()`, `upload_files()` and
`download_files()` directly. See [Recipes](#recipes).

**Does it work on Windows and macOS?**
Yes, with Docker Desktop. gVisor (`runtime="runsc"`) needs a Linux host.

**Is a Docker container secure enough for untrusted code?**
It stops most accidents and misbehavior. For hostile code, add gVisor or run Docker inside a
VM. See [Security notes](#security-notes).

## Development

```bash
git clone https://github.com/Hemanth2332/agent-docker-sandbox && cd agent-docker-sandbox
uv sync
uv run pytest    # needs Docker; pulls python:3.13-slim and alpine, builds docker/Dockerfile
```

## License

MIT
