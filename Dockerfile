# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT

# The SDK is a git submodule (`sdk/`): check out the repository with
# `git clone --recurse-submodules` before building.

# The base images are pinned by digest; Dependabot moves them (tag and digest).
FROM python:3.15-alpine@sha256:a0f2e268f2ce8f3709611a90054ec6a8ae31f6251f5896b8648b9bb99835e30a AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0 /uv /usr/local/bin/uv
# The environment is built where it will run: its scripts name their interpreter by path
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv
# The commit's date: the byte code is then compiled with the hash of its source
# instead of its date, and the image is the same bytes whenever it is built
# (release-check.yml builds it twice)
ARG SOURCE_DATE_EPOCH=0
ENV SOURCE_DATE_EPOCH=$SOURCE_DATE_EPOCH
# No wheel of zstandard exists yet for CPython 3.15 on musl: it is compiled here, in the
# build stage only (the run image does not get the compiler)
# Build stage only: a version pin would break at every Alpine point release of the pinned image
# hadolint ignore=DL3018
RUN apk add --no-cache build-base
# uv compiles in a temporary folder with a random name: no debug information, so that the
# object code does not carry that name and the image stays the same bytes at every build
ENV CFLAGS="-g0" LDFLAGS="-s"
WORKDIR /src
# The dependencies first: a change to the code does not install them again
COPY pyproject.toml uv.lock ./
COPY sdk/python ./sdk/python
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable --no-install-project
COPY README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable \
    && rm -f /opt/venv/bin/activate* /opt/venv/bin/*.bat /opt/venv/bin/*.ps1 \
    # uv's own cache notes for a local package (a date in them), and their line in RECORD
    && find /opt/venv -name uv_cache.json -delete \
    && find /opt/venv -name RECORD -exec sed -i '/uv_cache\.json/d' {} +

FROM python:3.15-alpine@sha256:a0f2e268f2ce8f3709611a90054ec6a8ae31f6251f5896b8648b9bb99835e30a
# The base image is rebuilt less often than Alpine publishes fixes: apply them
# here (drop this once the pinned digest carries them); apk's log holds the
# time, so it goes, for the same bytes at every build. The run needs neither
# pip nor the GUI and teaching modules
RUN apk upgrade --no-cache \
    && rm -f /var/log/apk.log \
    && addgroup -S -g 10001 bridge \
    && adduser -S -u 10001 -G bridge -h /config -H bridge \
    && mkdir /config && chown bridge:bridge /config \
    && rm -rf /usr/local/bin/pip* /usr/local/lib/python3.15/ensurepip \
        /usr/local/lib/python3.15/site-packages/pip* /usr/local/lib/python3.15/idlelib \
        /usr/local/lib/python3.15/tkinter /usr/local/lib/python3.15/turtledemo
COPY --from=build /opt/venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    LANTERN_BRIDGE_CONFIG=/config/config.toml
# What the pages and `--version` say of a published image (publish-image.yml):
# its channel, dev or stable, and its commit; nothing for a local build
ARG CHANNEL=
ARG REVISION=
ENV LANTERN_BRIDGE_CHANNEL=$CHANNEL LANTERN_BRIDGE_REVISION=$REVISION
# Numeric, so that a platform can check it is not root (Kubernetes' runAsNonRoot)
USER 10001:10001
WORKDIR /config
VOLUME /config
EXPOSE 8080
# busybox's wget: no second Python interpreter every 30 seconds
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD ["wget", "-q", "-O", "/dev/null", "http://127.0.0.1:8080/.well-known/lantern"]
ENTRYPOINT ["lantern-bridge"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8080", "--json-logs"]
