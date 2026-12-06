# agent-docker-sandbox

[![PyPI](https://img.shields.io/pypi/v/agent-docker-sandbox.svg)](https://pypi.org/project/agent-docker-sandbox/)
[![Python](https://img.shields.io/pypi/pyversions/agent-docker-sandbox.svg)](https://pypi.org/project/agent-docker-sandbox/)
[![CI](https://github.com/Hemanth2332/agent-docker-sandbox/actions/workflows/ci.yml/badge.svg)](https://github.com/Hemanth2332/agent-docker-sandbox/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](https://github.com/Hemanth2332/agent-docker-sandbox/blob/main/LICENSE)

**A secure, local Docker sandbox for AI agents.** A drop-in sandbox backend for
[LangChain deepagents](https://github.com/langchain-ai/deepagents): every shell command and file
operation your agent makes runs inside a locked-down container on your own machine.

No cloud account. No API key. No Dockerfile. Nothing leaves your machine.

```python
from deepagents import create_deep_agent
from agent_docker_sandbox import DockerSandbox

with DockerSandbox() as sandbox:
    agent = create_deep_agent(model=model, backend=sandbox)
    agent.invoke({"messages": [{"role": "user", "content": "Write and run a prime sieve"}]})
```

- **Zero setup:** pulls a stock Python image on first use and prepares it automatically.
- **Locked down by default:** no network, non-root, read-only filesystem, no Linux capabilities, resource limits.
- **Everything inside the box:** `execute`, `read`, `write`, `edit`, `ls`, `grep` and `glob` all run in the container.
- **Runaway-proof:** time limits and output caps that kill the whole process tree, background jobs included.
- **Free and local:** a self-hosted alternative to Daytona, E2B, Modal and Runloop sandboxes.

## Contents

- [Installation](#installation)
- [Quickstart](#quickstart)
- [Why agent-docker-sandbox](#why-agent-docker-sandbox)
- [How it works](#how-it-works)
- [Security model](#security-model)
- [Custom images](#custom-images)
- [Configuration](#configuration)
- [API reference](#api-reference)
- [Recipes](#recipes)
- [Troubleshooting](#troubleshooting)
- [FAQ](#faq)
- [Contributing](#contributing)

## Installation

```bash
pip install agent-docker-sandbox
```

```bash
uv add agent-docker-sandbox
```

**Requirements:** Python 3.11+ and a running Docker daemon: Docker Desktop on Windows and macOS,
Docker Engine on Linux.

## Quickstart

### Zero config

```python
from agent_docker_sandbox import DockerSandbox

with DockerSandbox() as sbx:
    print(sbx.execute("python -c 'print(2 + 2)'").output)   # 4
```

### With deepagents and a project folder

```python
from deepagents import create_deep_agent
from agent_docker_sandbox import DockerSandbox, SandboxConfig

sandbox = DockerSandbox(SandboxConfig(host_dir="work_dir"))   # appears as /workspace

agent = create_deep_agent(
    model=model,
    system_prompt="You are a data analyst. Work in /workspace and save every output there.",
    backend=sandbox,
)

try:
    agent.invoke({"messages": [{"role": "user", "content": "Summarize sales.csv"}]})
finally:
    sandbox.close()
```

> [!IMPORTANT]
> Tell your agent to work in `/workspace`. The root filesystem is read-only, so writes anywhere
> other than `/workspace` and `/tmp` fail with `permission_denied`.

The container starts on first use and is removed by `close()`, when a `with` block exits, or when
your Python process exits.

## Why agent-docker-sandbox

| | **agent-docker-sandbox** | Hosted sandboxes<br>(Daytona, E2B, Modal, Runloop) | `deepagents-docker` |
|---|:---:|:---:|:---:|
| Runs on your machine | ✅ | ❌ | ✅ |
| Account or API key needed | No | Yes | No |
| Cost | Free | Usage-based | Free |
| Your data leaves your machine | No | Yes | No |
| Network off by default | ✅ | Varies by provider | ❌ |
| Non-root by default | ✅ | Varies by provider | ❌ (image default) |
| Read-only root filesystem by default | ✅ | Varies by provider | ❌ |
| File tools run inside the container | ✅ | ✅ | ❌ (on the host folder) |
| Kills background processes on timeout | ✅ | Varies by provider | ✅ |
| Works with stock images, no Dockerfile | ✅ | ✅ | ✅ |

**Use it to:**

- run deepagents, or any LangChain or LangGraph agent that executes code, without handing it your machine
- give a coding or data-analysis agent a safe place to run Python and shell commands
- develop and test locally, then switch to a hosted sandbox in production with the same deepagents API

## How it works

```
 your Python process                  Docker
┌───────────────────────────┐        ┌────────────────────────────────────────┐
│ create_deep_agent(        │        │ container: python:3.13-slim            │
│   backend=DockerSandbox() │  SDK   │  ├─ user 1000, no capabilities         │
│ )                         │ ─────► │  ├─ read-only /, no network            │
│                           │        │  ├─ /tmp (tmpfs, 256 MB)               │
│ execute · read · write    │        │  └─ /workspace (volume or your folder) │
│ edit · ls · grep · glob   │        │                                        │
└───────────────────────────┘        │ each command: own session + timeout    │
                                     └────────────────────────────────────────┘
```

- **One container per `DockerSandbox`**, kept alive for the agent's whole run, so state persists between tool calls.
- **Commands** run through `docker exec` in their own process session, with a time limit enforced inside the container and a host-side backstop. Output is streamed and capped.
- **Files** move through Docker's archive API, owned by the sandbox user.
- **File tools** come from deepagents' `BaseSandbox`: `read`, `edit`, `ls`, `grep` and `glob` run as small helpers inside the container, never on your host.
- **On start**, the engine checks what the image provides (`setsid`, `timeout`, `python3`) and adapts, so stock images work unchanged.

## Security model

Every control is on by default. Loosen only what you need.

| Control | Default | Override |
|---|---|---|
| Network | None (`network_mode=none`) | `network=True` |
| User | Non-root: UID 1000, or your own uid for a mounted folder on Linux/macOS | `user="uid:gid"`, or `None` for the image default |
| Linux capabilities | All dropped | Not configurable |
| Privilege escalation | Blocked (`no-new-privileges`) | Not configurable |
| Root filesystem | Read-only | `read_only_rootfs=False` |
| Writable paths | `/workspace` and `/tmp` (256 MB, in memory) | `workdir`, `tmp_size` |
| Memory | 512 MB, no swap | `memory` |
| CPU | 1 core | `cpus` |
| Processes | 256 | `pids_limit` |
| Command time limit | 120 s, kills the whole process tree | `timeout`, or per call |
| Output per command | 100 KB, then the command is killed | `max_output_bytes` |
| Kernel isolation | Shared host kernel | `runtime="runsc"` (gVisor, Linux) |

> [!WARNING]
> Containers share the host kernel. For code you genuinely don't trust, add gVisor
> (`runtime="runsc"`) or run Docker inside a VM. Mount a dedicated folder, never your home
> directory or a project with secrets, and never expose the Docker socket to the agent.

## Custom images

The default `python:3.13-slim` image has the standard library only, and the sandbox has no network,
so the agent can't `pip install` at run time. Bake the packages it needs into an image:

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

No user or workspace setup is needed: the sandbox runs as a non-root user and makes the workspace
writable for it. Any image with a POSIX `sh` works:

| Image provides | If missing |
|---|---|
| `python3` | `execute` and file transfer work; deepagents' `read`, `edit`, `ls`, `grep` and `glob` need it |
| `timeout`, `setsid -w` (Debian and Ubuntu images) | Limits are still enforced, from the host side |

## Configuration

All options live on `SandboxConfig`. Every field is optional.

| Field | Default | Description |
|---|---|---|
| `image` | `"python:3.13-slim"` | Image to run. Pulled automatically if missing |
| `workdir` | `"/workspace"` | Working directory and workspace mount point |
| `host_dir` | `None` | Host folder to mount at `workdir`. `None` uses a Docker volume |
| `volume_name` | `None` | Named volume to use (created if missing). Never deleted automatically |
| `keep_volume` | `False` | Keep the throwaway volume after `close()` |
| `network` | `False` | Allow outbound network access |
| `user` | `"auto"` | `"auto"`: your uid:gid when `host_dir` is set on Linux/macOS, else `1000:1000`. Or `"uid:gid"`, or `None` for the image default |
| `read_only_rootfs` | `True` | Mount the root filesystem read-only |
| `tmp_size` | `"256m"` | Size of the in-memory `/tmp` |
| `runtime` | `None` | Container runtime, such as `"runsc"` for gVisor |
| `memory` | `"512m"` | Memory limit, with no extra swap |
| `cpus` | `1.0` | CPU limit |
| `pids_limit` | `256` | Maximum number of processes |
| `timeout` | `120` | Default command time limit, in seconds |
| `max_output_bytes` | `100_000` | Output cap per command |
| `env` | `{}` | Extra environment variables |

The sandbox sets `HOME=/tmp` and points `MPLCONFIGDIR` and `UV_CACHE_DIR` at `/tmp`, so tools that
write caches (pip, uv, matplotlib) work on the read-only filesystem. `env` overrides these.

## API reference

### `DockerSandbox(config=None, *, client=None)`

A deepagents `BaseSandbox`. Pass a `SandboxConfig`, or nothing for the defaults. `client` accepts
your own `docker.DockerClient`.

| Member | Description |
|---|---|
| `execute(command, *, timeout=None)` | Run a shell command in the workspace. Returns `ExecuteResponse` |
| `upload_files([(path, bytes), ...])` | Write files into the sandbox. Returns `FileUploadResponse`s |
| `download_files([path, ...])` | Read files out of the sandbox. Returns `FileDownloadResponse`s |
| `read` · `write` · `edit` · `ls` · `grep` · `glob` · `delete` | deepagents file tools, all running inside the container |
| `aexecute`, `aread`, `awrite`, ... | Async versions of every method above |
| `start()` | Start the container now instead of on first use. Returns the sandbox |
| `close()` | Remove the container and its throwaway volume. Safe to call twice |
| `snapshot(repository, tag="latest")` | Commit the container's filesystem to an image (the workspace isn't included). Returns the image id |
| `DockerSandbox.cleanup_orphans()` | Remove containers and throwaway volumes left by crashed processes. Returns the count |
| `id` · `container_name` | Sandbox id, and its Docker container name |

Supports `with DockerSandbox() as sbx:`, which starts the sandbox on entry and closes it on exit.

### Results

| `ExecuteResponse` field | Meaning |
|---|---|
| `output` | stdout and stderr combined. A short note is appended on timeout or truncation |
| `exit_code` | The command's exit code. `124` means it hit the time limit, on every image |
| `truncated` | `True` if the output cap was reached and the command was killed |

File operations report errors per file instead of raising: `file_not_found`, `permission_denied`,
`is_directory` or `invalid_path`.

### Errors

| Exception | When |
|---|---|
| `agent_docker_sandbox.SandboxError` | The container can't start, the image can't be pulled, or the sandbox is already closed |
| `docker.errors.DockerException` | Creating `DockerSandbox` when the Docker daemon isn't reachable |

## Recipes

<details>
<summary><b>A persistent workspace per conversation</b></summary>

```python
sandbox = DockerSandbox(SandboxConfig(volume_name=f"agent-{thread_id}"))
```

Files survive across runs. Named volumes are never deleted automatically; remove one with
`docker volume rm agent-<thread_id>`.

</details>

<details>
<summary><b>Allow network access</b></summary>

```python
SandboxConfig(network=True)
```

</details>

<details>
<summary><b>Install packages at run time</b></summary>

Needs network access and a writable system, which weakens isolation. Prefer a
[custom image](#custom-images).

```python
SandboxConfig(network=True, user=None, read_only_rootfs=False)
```

</details>

<details>
<summary><b>Stronger isolation with gVisor</b></summary>

On a Linux host with [gVisor](https://gvisor.dev/docs/user_guide/install/) registered with Docker:

```python
SandboxConfig(runtime="runsc")
```

</details>

<details>
<summary><b>Use it without an agent</b></summary>

```python
with DockerSandbox() as sbx:
    result = sbx.execute("python -c 'print(2 + 2)'")
    print(result.output, result.exit_code)            # "4\n" 0

    sbx.upload_files([("/workspace/data.csv", b"a,b\n1,2\n")])
    [file] = sbx.download_files(["/workspace/data.csv"])
    print(file.content)                               # b"a,b\n1,2\n"
```

</details>

<details>
<summary><b>Async agents</b></summary>

Every method has an async version, so the sandbox works with `agent.ainvoke` and `agent.astream`:

```python
async def main():
    sandbox = DockerSandbox()
    try:
        agent = create_deep_agent(model=model, backend=sandbox)
        await agent.ainvoke({"messages": [{"role": "user", "content": "..."}]})
    finally:
        sandbox.close()
```

</details>

<details>
<summary><b>Clean up after a crash</b></summary>

```python
DockerSandbox.cleanup_orphans()
```

Removes leftover containers and throwaway volumes, but keeps named volumes. It also removes
sandboxes that are running, so call it at startup, before creating any.

</details>

<details>
<summary><b>Snapshot and reuse a prepared sandbox</b></summary>

```python
image_id = sbx.snapshot("my-agent-image", tag="after-setup")
DockerSandbox(SandboxConfig(image="my-agent-image:after-setup"))
```

The workspace volume isn't included in the snapshot.

</details>

## Troubleshooting

| Symptom | Fix |
|---|---|
| `DockerException` when creating the sandbox | Start Docker Desktop, or the Docker daemon on Linux |
| `SandboxError: ... could not be pulled` | Check your internet connection or the image name. Pull it once with `docker pull` to work offline afterwards |
| Agent gets `permission_denied` writing files | It's writing outside `/workspace`. Say so in the system prompt |
| `ModuleNotFoundError` inside the sandbox | The package isn't in the image and there's no network. Use a [custom image](#custom-images) |
| Output ends with `[command timed out after 120s]` | Raise `timeout` in `SandboxConfig`, or pass `timeout=` to `execute()` |
| Output ends with `[output exceeded ... bytes]` | Raise `max_output_bytes`, or have the agent write large output to a file |
| Leftover `agent-docker-sandbox-*` containers | Run `DockerSandbox.cleanup_orphans()` |
| Warning: image has no `python3` | Use a Python-based image; deepagents' file tools need it |

## FAQ

**How do I run deepagents in a Docker sandbox locally?**
`pip install agent-docker-sandbox`, then pass `DockerSandbox()` as `create_deep_agent`'s `backend`.

**How is it different from Daytona, E2B, Modal or Runloop?**
Those run your agent's code on their servers and need an account and API key. This runs it on
your machine, for free, and nothing leaves it.

**How is it different from `deepagents-docker`?**
Both run deepagents in Docker. agent-docker-sandbox is locked down by default and runs the file
tools inside the container instead of on the host folder. See the [comparison](#why-agent-docker-sandbox).

**Does it work on Windows and macOS?**
Yes, with Docker Desktop. gVisor needs a Linux host.

**Is a container secure enough for untrusted code?**
It stops most accidents and misbehavior. For hostile code, add gVisor or a VM. See the
[security model](#security-model).

## Contributing

Issues and pull requests are welcome on [GitHub](https://github.com/Hemanth2332/agent-docker-sandbox).

```bash
git clone https://github.com/Hemanth2332/agent-docker-sandbox && cd agent-docker-sandbox
uv sync
uv run pytest    # needs Docker; pulls python:3.13-slim and alpine:3.20
```

See [CHANGELOG.md](https://github.com/Hemanth2332/agent-docker-sandbox/blob/main/CHANGELOG.md)
for release history.

## License

[MIT](https://github.com/Hemanth2332/agent-docker-sandbox/blob/main/LICENSE)
