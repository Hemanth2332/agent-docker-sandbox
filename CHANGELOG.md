# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/).

## [0.1.2] - 2026-12-06

### Changed

- Rewrote the README: comparison table, architecture diagram, security model, full API
  reference, recipes, troubleshooting and FAQ.

## [0.1.1] - 2026-12-06

### Added

- Project links (GitHub repository, issues, changelog) on the PyPI page.

## [0.1.0] - 2026-12-06

First release.

### Added

- `DockerSandbox`: a LangChain deepagents sandbox backend that runs `execute`, `ls`, `read`,
  `write`, `edit`, `grep` and `glob` inside a Docker container.
- Locked down by default: no network, non-root user, all capabilities dropped,
  `no-new-privileges`, read-only root filesystem, memory/CPU/process limits; optional gVisor.
- Zero setup: works with stock images, defaults to `python:3.13-slim` and pulls it if missing.
- Time limits and output caps that kill every process a command started.
- Workspaces as a host folder or Docker volume, with persistent named volumes.
- `cleanup_orphans()` and `snapshot()`.
