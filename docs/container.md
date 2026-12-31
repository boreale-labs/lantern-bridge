# In a container

Back to the [README](../README.md). A hardened install, backups and updates are in [the operating guide](operations.md).

Mount the folders read-only: the hashes are then computed in place, which is the recommended way. The configuration and the state (index, pairings) live in `/config`, and so do the games kept from your shops, in `/config/cache`: to keep them on another disk, mount it (`-v /fast/disk:/data`) and give its folder in *Settings › Kept games*.

```sh
mkdir -p config && sudo chown 10001:10001 config && chmod 0700 config
docker run -p 8080:8080 -v ./config:/config -v /srv/games:/games:ro ghcr.io/boreale-labs/lantern-bridge:dev
```

To pair a device: `docker exec <container> lantern-bridge invite`. The image runs as an unprivileged user (uid and gid 10001), so `./config` must be writable by it.

The images are for `linux/amd64` and `linux/arm64`:

| Tag | What it is |
|---|---|
| `dev` | the last change merged: to try what is new, and it can break |
| `sha-<commit>` | one commit of `dev` (the first seven characters), kept for 30 days: to choose when to update, or to go back |
| `stable`, `latest`, `X.Y.Z`, `X.Y` | the releases, from the first one on: none exists yet |

To build it yourself, from a checkout with its `sdk/` submodule: `docker build -t lantern-bridge .`

The bridge writes nowhere but `/config`, so the container can be locked down; the CI runs the image this way on every change:

```yaml
# compose.yaml
services:
  bridge:
    image: ghcr.io/boreale-labs/lantern-bridge:dev
    ports: [ "8080:8080" ]
    volumes:
      - ./config:/config
      - /srv/games:/games:ro
    read_only: true
    tmpfs: [ /tmp ]
    cap_drop: [ ALL ]
    security_opt: [ "no-new-privileges:true" ]
    restart: unless-stopped
```

[The arrival folder](sources.md#the-arrival-folder), off by default, is the case where a folder is mounted for writing. Put it and the folder of the library that receives its files under one mount, both writable by uid 10001 (with two mounts every file is copied instead of renamed):

```yaml
    volumes:
      - ./config:/config
      - /srv/lantern:/data   # /data/arrival, /data/games
```

The same image can be [a mirror of a bridge](mirrors.md#with-a-machine-that-does-only-that), and nothing else.

A container that [stands in for another bridge](standby.md#the-day-a-machine-breaks) needs a second published port, `8090` unless you choose another, and room in its volume for the copies.

## Pairing a device

A device has to be **paired** before it reads anything (only the handshake is open). `lantern-bridge invite` prints a code for a new device (`--user`, `--devices`, `--hours`, `--admin`), which the device enters in its Lantern client. To let anyone who can reach the server read it instead, set `public = true` in `config.toml`; that is not recommended outside a network you trust.
