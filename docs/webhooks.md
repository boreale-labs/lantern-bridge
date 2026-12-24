<!--
SPDX-FileCopyrightText: 2026 JigSawFr
SPDX-License-Identifier: MIT
-->

# Webhooks

The bridge can call other programs (Home Assistant, n8n, a script of yours) when something happens. Each destination has the events it chose and a secret of its own.

> The engine is in place, and the page that adds a destination is not yet: until it is, no call is made. The single address of *Settings › Notifications* (see [administration.md](administration.md#webhook)) works as before.

## The events

| Family | Events | Each item says |
|---|---|---|
| `library` | `library.added`, `library.updated`, `library.removed` | `source`, `title_id`, `app_id`, `type`, `version_code`, `name` |
| `source` | `source.down`, `source.up`, `source.degraded`, `source.recovered` | `source` |
| `request` | `request.created`, `request.answered` | `account`, `answer` (`added` or `declined`) |
| `pairing` | `pairing.waiting` | `device` |
| `device` | `device.paired`, `device.revoked` | `account`, `device` |
| `account` | `account.created`, `account.changed`, `account.deleted` | `account` |
| `message` | `message.received`, `message.answered` | `account`, `to` (`message` or `announcement`) |
| `task` | `task.finished`, `task.failed` | `task`, `source`, `title_id`, `to` |
| `backup` | `backup.done`, `backup.failed` | nothing more |
| `bridge` | `bridge.started`, `bridge.update_available`, `bridge.health_changed`, `bridge.settings_changed`, `bridge.signin_blocked`, `bridge.token_created`, `bridge.token_revoked` | `version`, `status` and `before`, or `token` (its name) |

Never in a call: a path, the address of a source, a secret, a pairing code, the text of a message, what a console says of itself (telemetry), or what a person downloads. The events of `request`, `pairing`, `device`, `account` and `message` name an account or a device. Nothing is written down for an event that no destination chose, unless [the API](api.md#follow-what-happens) is on, and an account that is deleted is taken out of the events still kept.

`library` counts the files a scan found. A file whose name does not carry its id is in `count` and not in `items`, and a new game can be downloaded only once it is hashed.

## A call

A `POST` of JSON, under 20 KB:

```json
{
  "schema": 1,
  "type": "device.paired",
  "timestamp": "2026-12-24T12:00:00Z",
  "bridge": {"uid": "0c9c2a8e-5d3a-4c7e-8b0a-6f1d2e3c4b5a", "name": "Shelf", "version": "0.1.0"},
  "data": {"count": 1, "items": [{"account": "lea", "device": "Living room"}]}
}
```

Events of the same type are gathered for ten seconds, so a big import is one call. `count` is how many there were, and `items` holds the first 50 at most.

A program that cannot be called follows the same events in [a stream of the API](api.md#follow-what-happens).

A receiver ignores the fields and the types it does not know: new ones come without a change of `schema`.

## Checking that it comes from the bridge

The calls follow [Standard Webhooks](https://www.standardwebhooks.com), which has libraries for most languages. Three headers come with each call: `webhook-id` (the same when a call is made again: use it to drop a double), `webhook-timestamp` (seconds, the moment of this call) and `webhook-signature`. In Python, without a library:

```python
import base64, hashlib, hmac, time


def genuine(secret: str, headers: dict[str, str], body: bytes) -> bool:
    ident, stamp = headers["webhook-id"], headers["webhook-timestamp"]
    if abs(time.time() - int(stamp)) > 300:
        return False  # an old call, played again
    key = base64.b64decode(secret.removeprefix("whsec_"))
    mine = hmac.new(key, f"{ident}.{stamp}.".encode() + body, hashlib.sha256).digest()
    wanted = "v1," + base64.b64encode(mine).decode()
    return any(hmac.compare_digest(wanted, given) for given in headers["webhook-signature"].split())
```

When a secret is replaced, the old one signs beside the new one for 24 hours.

## When a call fails

An answer from 200 to 299 within ten seconds is a success; what it says is not read. Anything else is a failure, and the call is made again after about 5 seconds, 5 minutes, 30 minutes, 2 hours, 5 hours and 10 hours (`Retry-After` is respected). The order is not promised.

A destination that answers `410`, or that has taken nothing for five days, is turned off. At most four calls are made at once and one per destination, and a dead destination does not delay the others. At most 1,000 calls wait for one destination; beyond that the oldest are given up.

The events, the destinations and what was sent are kept in `api-events.sqlite3` (for the bridge's own user only, seven days or 100,000 events, not in the backup).

## Where a call may go

The bridge looks the name up at each call, judges the address it gives, and connects to that very address:

- an address of the internet needs HTTPS, with a valid certificate;
- an address of your network (private, `localhost`, Tailscale) needs your agreement, for that address and that destination; HTTP is fine there. If the name later leads to another address of your network, the call is not made until you agree to it: give such a machine a fixed address;
- link-local addresses (`169.254.169.254` among them), the other addresses where a cloud keeps its metadata, and the bridge itself are always refused.

Redirects are not followed, and the proxy of the environment (`HTTP_PROXY`) is not used.
