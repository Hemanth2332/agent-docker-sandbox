# Test image for agent-docker-sandbox's own test suite: a Debian-based image with a UID 1000
# user and uv, used to check the engine against a typical custom image. You do not
# need anything like this: agent-docker-sandbox works with stock images such as python:3.13-slim.
FROM python:3.14-slim

RUN apt-get update && \
    apt-get install -y --no-install-recommends curl && \
    rm -rf /var/lib/apt/lists/*

# uv installed system-wide so the non-root user can run it.
RUN curl -LsSf https://astral.sh/uv/install.sh | env UV_INSTALL_DIR=/usr/local/bin sh

RUN groupadd -g 1000 sandbox && \
    useradd -u 1000 -g 1000 -m -s /bin/sh sandbox && \
    mkdir -p /workspace && chown 1000:1000 /workspace

USER 1000:1000
WORKDIR /workspace
