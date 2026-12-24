# The API of the bridge

For a script, an automation or another tool. It is the bridge's own, under
`/api/bridge/v1`, beside the Lantern protocol the consoles speak
(`/api/lantern`). Today it gives the state of the bridge; the library, the
accounts and the settings come next. The form of `v1` may still change until a
release holds it.

## Turn it on

It is off by default, and its address then answers `404`. In `config.toml`:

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

```sh
lantern-bridge token create "Status screen"                      # the template read, 90 days
lantern-bridge token create "Nightly job" --template automation --days 365
lantern-bridge token create "Shelf" --right library.read --days 30
lantern-bridge token list
lantern-bridge token revoke t_0123456789abcdef
```

The token (`lbr_…`) is printed once, alone on the standard output. The bridge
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
`settings.read`, `settings.write`. No route asks for them yet.

## Tokens of members

A member is the holder of an account. They have no token unless
`member_rights` names what theirs may do: `library.read`, `requests.read`,
`requests.write`, and nothing else is possible. Then
`lantern-bridge token create "My script" --account lea --right library.read`
makes one for the account `lea`.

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
| 429 | `slow_down` | over 120 requests a minute for a token, or 10 wrong tokens in 5 minutes from an address; `Retry-After` says when to come back |
| 503 | `unavailable` | the file of the tokens cannot be read, or a newer bridge wrote it |
