# SPDX-License-Identifier: Apache-2.0
# Copyright 2026 Dmytro Klymentiev and contributors

# The memory store is built from source, here, as part of this image.
#
# It used to be copied in as a 10 MB binary that was not in the repository. That meant
# `docker compose up --build` -- the quick start in the README -- did not work for
# anybody, including us: nobody could reproduce the image from the contents of the
# project. It also meant the component that physically stores everything remembered
# about an older adult had no published source, no version pin, no checksum and no
# licence entry. For an Apache-2.0 release that is a supply-chain hole and a licensing
# gap at the same time.
#
# agent-memory is MIT, and its licence is recorded in NOTICE.
FROM golang:1.25-bookworm AS memory-build
# v0.2.0 is the newest PUBLISHED tag. The binary that was being copied in read
# "0.2.1", which is a build that exists on the author's machine and nowhere else --
# exactly the gap this stage closes. Bump when 0.2.1 is tagged and pushed.
ARG AGENT_MEMORY_VERSION=v0.2.0
ARG AGENT_MEMORY_REPO=https://github.com/dklymentiev/agent-memory.git
RUN apt-get update && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
# Pinned by tag. A build that silently follows a moving branch is not reproducible, and
# "reproducible" is the whole reason this stage exists.
RUN git clone --depth 1 --branch "${AGENT_MEMORY_VERSION}" "${AGENT_MEMORY_REPO}" . \
    && CGO_ENABLED=1 go build -trimpath -ldflags="-s -w" -o /out/agent-memory .

FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app.py .
COPY memory.py .
COPY registry.py .
COPY admin.py .
COPY cpauth.py .
COPY enroll.py .
COPY personas/ ./personas/
COPY --from=memory-build /out/agent-memory /usr/local/bin/agent-memory
RUN chmod +x /usr/local/bin/agent-memory \
    && adduser --disabled-password --no-create-home app \
    && mkdir -p /data/families && chown -R app:app /data
# HOME must be app-writable: agent-memory has no config needs (we always pass
# --db and -w) but adduser --no-create-home would leave HOME=/ (read-only).
ENV HOME=/data \
    AM_BIN=/usr/local/bin/agent-memory \
    FAMILIES_DIR=/data/families
USER app
EXPOSE 8000
CMD ["python", "-m", "uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
