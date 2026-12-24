# The API of the bridge

For a script, an automation or another tool. It is the bridge's own, under
`/api/bridge/v1`, beside the Lantern protocol the consoles speak
(`/api/lantern`). Today it gives the state of the bridge and the events as
they happen; the library, the accounts and the settings come next. The form of `v1` may still change until a
release holds it.

## Turn it on

It is off by default, and its address then answers `404`. The owner turns it
on in *Settings › API*, which writes this in `config.toml`:

```toml
[api]
enabled = true
lan_only = true       # false: also from outside, over HTTPS only
member_rights = []    # what the holders of accounts may give to tokens of their own
```

With `lan_only`, it answers where the administration pages may: the local
network or `admin_allow`, under the names of `admin_hosts`. Behind a reverse
proxy, name it in `trusted_proxies`, as for the pages: the bridge then knows
the address of the caller, and that it came over HTTPS.

## Make a token

On the pages: *Settings › API*, then *Create a token* (the owner). Give it a
name, what it may do (*Read only*, *Automation*, or *Custom*, right by right,
each with what it opens) and a lifetime. A right that can do harm (deleting
files, managing the accounts, the messages, changing the settings) and a token
without an end are asked twice. The token is then shown, that once: copy it
before you leave the page. The list says what each token opens, who made it,
when and from where it was last used and when it ends; an administrator can
revoke any of them, those of the accounts included. The home page tells the
owner and the administrators a week before a token of the bridge ends.

In a terminal:

```sh
lantern-bridge token create "Status screen"                      # the template read, 90 days
lantern-bridge token create "Nightly job" --template automation --days 365
lantern-bridge token create "Shelf" --right library.read --days 30
lantern-bridge token list
lantern-bridge token revoke t_0123456789abcdef
```

The command prints the token (`lbr_…`) once, alone on the standard output. The bridge
keeps only its SHA-256, in `api-tokens.sqlite3`, which is not in the backup:
after a restore on another machine, make new ones. `--days` takes 30, 90, 365
or `never`. Revoking works at once, and both are lines of the journal.

| Template | Rights |
| --- | --- |
| `read` | `status.read`, `library.read`, `requests.read` |
| `automation` | the same, and `status.run` |

The other rights are given one by one with `--right`: `library.write`,
`files.delete`, `people.read`, `people.write`, `requests.write`,
`messages.read`, `messages.send`, `journal.read`, `statistics.read`,
`settings.read`, `settings.write`. No route asks for them yet, but several
open events of [the stream](#follow-what-happens).

## Tokens of members

A member is the holder of an account. They have no token unless
`member_rights` names what theirs may do: `library.read`, `requests.read`,
`requests.write`, and nothing else is possible (*What the tokens of the
accounts may do*, in *Settings › API*). Each person then makes and revokes
their own on the *Security* page of `/account`, ten in an hour at most;
`lantern-bridge token create "My script" --account lea --right library.read`
makes one for the account `lea` from a terminal.

Such a token never does more than the account itself, nor more than
`member_rights`; both are looked at on every request, so taking a right away
from either takes it from the token. It always has an end, and an account has
five at most. It stops while the account is frozen or `member_rights` is
empty, and it is erased with the account.

## Call it

```sh
curl -H "Authorization: Bearer $TOKEN" http://bridge.lan:8080/api/bridge/v1/status
```

| Address | Right | What it gives |
| --- | --- | --- |
| `GET /status` | `status.read` | health, what the library offers, hashing still to do, a newer release |
| `GET /events` | by event | [what happens, as it happens](#follow-what-happens) |
| `GET /token` | any token | what this token may do now, and when it ends |
| `GET /openapi.json` | none | this API in OpenAPI 3.1, also in [`openapi.json`](openapi.json) |

- A token goes in the `Authorization` header only, never in an address. No
  cookie is read, and no page of another site can call it (no CORS).
- Every document carries `schema`. Skip the fields you do not know. A field
  with nothing to say is absent.
- An answer has an `ETag`: send it back in `If-None-Match`, and what did not
  change answers `304`.
- An error is an `application/problem+json`, whose `code` is the field to test:

| Status | `code` | Why |
| --- | --- | --- |
| 401 | `unauthorized` | no token, or one that is wrong, expired or revoked |
| 403 | `forbidden` | the token lacks the right, or the caller is not on the local network |
| 403 | `https_required` | from outside, without HTTPS |
| 403 | `account_frozen` | the account of a member's token is frozen |
| 404 | `not_found` | no such address |
| 410 | `gone` | the `Last-Event-ID` of a stream is too old: events may be missing |
| 429 | `slow_down` | over 120 requests a minute for a token, 10 wrong tokens in 5 minutes from an address, or too many streams; `Retry-After` says when to come back |
| 503 | `unavailable` | the file of the tokens or of the events cannot be read, or a newer bridge wrote it; or the settings were changed at that moment |

## Follow what happens

```sh
curl -N -H "Authorization: Bearer $TOKEN" "http://bridge.lan:8080/api/bridge/v1/events?types=source,backup.failed"
```

The answer is a stream of
[server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html)
that does not end: the same events as the [webhooks](webhooks.md#the-events),
for a program that cannot be called. No webhook needs to exist.

```
id: 5f0c1be2a97d-41
event: source.down
data: {"schema":1,"type":"source.down","timestamp":"2026-12-24T12:00:00Z","bridge":{…},"data":{"count":1,"items":[{"source":"games"}]}}
```

- `types` names events or whole families, with commas. Without it, a stream
  has all that the token may have. Events of a type are gathered for ten
  seconds, as for a webhook.
- `ready` comes first, and again now and then: it gives the types of the
  stream and an `id` to keep, nothing else. Lines that begin with `:` are signs
  of life, every 15 seconds at most.
- **After a cut**, send the last `id` back in `Last-Event-ID`: what came
  since follows, nothing missing and nothing twice. Most libraries do it by
  themselves. The bridge keeps seven days or 100,000 events. An id older than
  that, or from before the API was last turned off, answers `410`: read again
  what you follow, then connect without it.
- The bridge ends a stream when the token is revoked or expires (within a
  second), when the settings change, or when nothing of what it sent was read
  for 30 seconds. A last `:` line says why.
- A token has 4 streams at once, and a fifth takes the place of the oldest.
  There are 100 in all; one more answers `429`.

| Right | Events it opens |
| --- | --- |
| `status.read` | `source`, `task`, `backup`, and of `bridge`: `started`, `update_available`, `health_changed` |
| `library.read` | `library` |
| `requests.read` | `request` |
| `people.read` | `pairing`, `device`, `account` |
| `messages.read` | `message` (that there is one, never its text) |
| `settings.read` | `bridge.settings_changed` |
| `journal.read` | `bridge.signin_blocked`, `bridge.token_created`, `bridge.token_revoked` |

A member's token opens no stream.

While the API is on, every event is kept for those seven days, and some name
an account or a device. An account that is deleted is taken out of them.
Behind a reverse proxy, let the answer through as it comes (nginx does, told
by a header) and allow a minute without data.
