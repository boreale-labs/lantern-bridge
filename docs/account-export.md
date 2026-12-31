# The copy of an account's data

*Download a copy*, on an account's own page (`/account`), gives a ZIP archive
of what the bridge keeps about that account. This page says what is in it, for
the person who reads it and for a program that would.

- `account.json`: the document below.
- `saves/<save_id>.zip`: each save backup, byte for byte as it was sent (`.bin`
  when its client encrypted it).
- `app-backups/<backup_id>.bin`: each app backup, as its app encrypted it on the
  console. Only that app, with its key, can read it.
- `message-images/<sha256>.png` or `.jpg`: each image of a message of the server.

`account.json` carries `schema`, an integer, `1` today. A new field or a new
part keeps it: a reader skips what it does not know. It goes up only when a
field changes its meaning. Times are UTC (`2026-12-20T10:00:00Z`), sizes are in
bytes, and a field with nothing to say is absent.

| Part | What it holds |
| --- | --- |
| `generated`, `server` | When the copy was made, and the `name` and `uid` of the server. |
| `account` | `name`, `state`, `created`, `scopes` (its rights), `rating_cap` (its age limit) and `sign_in`: whether it has a `password`, its `two_factor` (since when, and how many recovery codes are left; `null` without one), its `passkeys` (the `name`, the `site`, when each was `added` and `last_used`; never a key), the `issuer`, `subject` and `name` of its `single_sign_on`, and the `name` its `proxy` says (each `null` when it is not tied). `views`: whether it says which messages it saw (`true` or `false`). `looked_after_by`: the names of the accounts that look after it; `looks_after`: those it looks after; `paused_by`: who of its family paused it, while it is paused. `suggestions`: whether the home page suggests games (`shown`), and the title ids the account put aside (`hidden`). |
| `email` | Where the server writes to people by e-mail: the confirmed `address` with its `language` and when it was `confirmed`, what `stopped` it if something did (`refused` or `complaint`, `null` otherwise) and since when (`stopped_since`), the `messages` of the last 30 days (`kind`, when it was `made`, its `state`; their text is not kept) and when each of the `known_browsers` `last_signed_in`. |
| `devices` | Each paired device: `name`, `created`, `last_used`, `scopes`, `suspended` (and then `suspension`, what was said of it), `app`, and `traffic`: its last `address` and `agent`, its `first` and `last` request, and its `requests` and bytes `sent`, in all and for each of the last 90 days. |
| `invitations` | The invitations to pair a device with the account: `created`, `expires`, `scopes`, how many `devices` they are for and how many `used` them. |
| `api_tokens` | The tokens of the server's API the account made, and those that expired less than 30 days ago: `name`, `rights`, `created`, `expires`, the day it was `last_used` and the `address` that used it. |
| `activity` | The lines of the *Activity* page. A download has its `files`: for each version, its `part`, `id`, `version_code`, `version`, the bytes `sent` and when it was `last` downloaded, and how many `seconds` it took in all. The bytes of a file that holds several versions count on its first one. |
| `activity_since` | Since when that list is whole: before it, a missing download may only be one the server did not keep. Absent when it keeps no activity. |
| `network_activity` | What each device took, by hour: the `hour` it began, the `device` and its `device_id`, the bytes `received`, for how many `seconds` it was downloading, and in `minutes`, how many were held back by a `limit`, by `others`, by a network it shares (`place`) or by the `server`, and how many by nothing here (`free`). |
| `journal` | What the server's journal says of the account: `time`, `kind`, `detail`. |
| `messages` | The conversation with the people who run the server, and their announcements: `from` (`account` or `server`), `to` (`account` or `everyone`), `body`, `created`, whether it was `read`, and whether it was `removed` from the account's view. Where they were sent, also how it is shown (`display`), its formatted text (`rich`), its `image` (the file of `message-images/` that holds it in the archive), its buttons (`actions`) and the `answer` the account gave, and when it was `seen`, if the account says so. |
| `notifications` | What the account chose to be told and where (`choices`: `mail` is by e-mail at once, `digest` in the summary, `console` in the apps of its consoles), the `request_language` of its last game request (`null` before one), when its `summary` leaves, its `quiet_hours`, the games and the series it `follows` (`kind`: `game` or `series`, whose `id` is that of Wikidata; the `name` it had then, and `since` when), its `devices` that take notifications (`name`, `added`, `last_used`, `language`; never the address they are reached at) and what it was `told` in the last 30 days: the `subject`, the `count`, the `time`, and the `title_ids`, the `names` or the `browser` it was about, or for a `maintenance` what was said of it, its `start` and its `end`. `releases_to_home_automation` is there when the account agreed to have the releases of its wishes sent to the webhooks. `waits_for_maintenance` is there while a maintenance makes one of its consoles wait. |
| `requests` | The games asked for, with their `status` and the `reason` of a refusal. |
| `synced` | What the account's pages and consoles keep in step (Lantern spec § 20): `wishes`, the games wished for, and `installed`, what each console says it has installed. Each has its `key`, its `value` and when it was `updated`. |
| `site_lists` | The lists of games made on web sites and [kept here](site-lists.md) for the other devices: the `site`, when it was `updated`, and the `list` as the site wrote it. |
| `sent_games` | The games sent to a console from the account's pages (Lantern spec § 23): `consoles`, what each one said it does with a game (`accept`: `ask` or `auto`), and `games`, each with its `id`, its `console`, its `title_id`, its `state`, the `reason` of a failure, and when it was `created` and `updated`. |
| `feeds` | The [RSS feeds](feeds.md) of the account: `id`, `kind` (`library`, `requests` or `maintenance`), the `parts` of a game it tells of, its `language`, when it was `created`, when its address was made (`renewed`) and the day it was `last_used`. |
| `saves` | Each backup, with its `size`, `sha256` and the `file` that holds it in the archive (`null` when the server lost it). |
| `app_backups` | Each app backup, with its `homebrew` (the app), `platform`, `device`, `created`, `size`, `sha256`, the `parts` it says it holds and the `app_version` (both absent when the app did not say) and the `file` that holds it in the archive (`null` when the server lost it). |
| `telemetry` | What the account's consoles said last of themselves, for each app that sent it: the `homebrew` (the app), the `console` (a random identifier that app chose), its `platform`, `device` and `device_id`, when it was `received`, its `size`, its `uses`, the `sections` kept, those `refused` and those `stopped`, and under `telemetry` the document as it is kept (Lantern spec § 5.10). Where a history is kept, `history` has its first day (`since`), how many `days` it is kept (`null` without an end), its `changes`, each with the `day` the server learned of it, the `part`, and what was `before` and `after` (`known` is `false` when a part is not known any more; the part `silence` says that nothing came `since` a day), and `play`: the minutes of each game by week. |

What is not in it:

- the secrets: the password's hash, the tokens of the devices and of
  the API, the addresses of the RSS feeds, the codes of invitations and links, the
  browser sessions;
- the other people: another account's data, the name of the operator who did
  something, the note an operator put on an invitation;
- in the activity, the messages and the telemetry, the titles the account's age
  limit hides;
- the telemetry that was stopped: it is erased. The server keeps only that this
  app, on this console, no longer has the person's agreement, under those random
  identifiers;
- a backup still being sent, and the traffic of a device no longer paired.

An account can take six copies an hour.
