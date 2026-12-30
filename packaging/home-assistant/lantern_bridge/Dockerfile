# The published image, with one difference: Home Assistant gives the app a /data folder owned by
# root, so it starts as root, hands that folder to the bridge's user and drops to it (run.py).
ARG BUILD_VERSION=dev
ARG IMAGE=ghcr.io/boreale-labs/lantern-bridge
FROM ${IMAGE}:${BUILD_VERSION}
# Root for the hand-over only: run.py leaves it before the bridge starts
# hadolint ignore=DL3002
USER 0:0
ENV LANTERN_BRIDGE_CONFIG=/data/config.toml
COPY run.py /run.py
ENTRYPOINT ["python", "/run.py"]
CMD ["serve", "--host", "0.0.0.0", "--port", "8080", "--json-logs"]
