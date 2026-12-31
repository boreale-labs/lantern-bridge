<!--
SPDX-FileCopyrightText: 2026 JigSawFr
SPDX-License-Identifier: MIT
-->

# Webhooks

The bridge can call other programs (Home Assistant, n8n, a script of yours) when something happens. Each destination has the events it chose and a secret of its own.

## Adding one

In *Settings › Webhooks*, **Add a webhook** takes a name, the address to call and the events. The page of the webhook then:

- shows its **secret** once, to copy into the receiver. *Make a new secret* replaces it, and the old one still works for 24 hours;
- says **how it does**: well, failing (since when, and why), paused or turned off, with how many calls were taken and lost over seven days;
- **sends a test** (an event of type `webhook.test`), and says what the receiver answered;
- lists **what was sent** over the last seven days, with the answer or the reason of a failure, how many tries were made and when the next one is. *Try now* does not wait for it, and *Send again* makes a call that is settled once more;
- **pauses** it (what waits is given up, and nothing is kept for later), changes it, or deletes it.

The whole address is not shown again, since it is often a secret: only its host is.

**An address of your own network** (Home Assistant's, usually) is refused until you allow it: the form comes back with the exact IP address the name leads to, and a box to tick. Without this, a name that starts to lead elsewhere could make the bridge knock at your router or at another machine. What you allow is this one address, for this one webhook. If the machine later changes address, nothing more is sent, *Home* says so, and the page of the webhook asks again: give such a machine a fixed address in your router.

A bridge that had the single `webhook` address of `config.toml` keeps it: it becomes a webhook named *Webhook* that hears of the `library` events, and the key leaves the file. Its calls now have [the form below](#a-call), and an address of your network has to be allowed once.

## Home Assistant

Tried with Home Assistant 2026.12. In *Settings › Automations*, create an automation, choose *Edit in YAML*, and paste this with an id of your own in place of `REPLACE-WITH-A-LONG-RANDOM-ID` (a password generator makes a good one):

```yaml
alias: Lantern bridge
mode: queued
triggers:
  - trigger: webhook
    webhook_id: lantern-REPLACE-WITH-A-LONG-RANDOM-ID
    allowed_methods: [POST]
    local_only: true
actions:
  - variables:
      items: "{{ trigger.json.data['items'] }}"
      names: "{{ items | map(attribute='name', default='') | select | unique | join(', ') }}"
  - choose:
      - conditions: "{{ trigger.json.type == 'library.added' }}"
        sequence:
          - action: persistent_notification.create
            data:
              title: "{{ trigger.json.bridge.name }}"
              message: "New files: {{ trigger.json.data['count'] }}. {{ names }}"
      - conditions: "{{ trigger.json.type == 'wish.released' }}"
        sequence:
          - action: persistent_notification.create
            data:
              title: "{{ trigger.json.bridge.name }}"
              message: "Out now: {{ names }}"
      - conditions: "{{ trigger.json.type == 'source.down' }}"
        sequence:
          - action: persistent_notification.create
            data:
              title: "{{ trigger.json.bridge.name }}"
              message: "A source does not answer: {{ items | map(attribute='source') | join(', ') }}"
      - conditions: "{{ trigger.json.type == 'webhook.test' }}"
        sequence:
          - action: persistent_notification.create
            data:
              title: "{{ trigger.json.bridge.name }}"
              message: "The webhook works."
```

The address to give the bridge is `http://homeassistant.local:8123/api/webhook/lantern-` followed by your id. Replace `persistent_notification.create` with `notify.` and the name of your phone to get it there.

- Write `data['items']`, never `data.items`: the second is a function in a template.
- Home Assistant does not check the signature. The id in the address is what protects it: keep it long and to yourself.
- Home Assistant answers `200` even to an id no automation has. *Taken* on the page of the bridge then says that Home Assistant was reached; the notification of the test says that the automation runs.
- `local_only: true` refuses calls from the internet. If the bridge is not on the network of Home Assistant, set it to `false` and use an HTTPS address.

## n8n

Tried with n8n 3.7.

1. Add a **Webhook** node: method `POST`, a path of your own, *Respond* `Immediately`, and the option **Raw Body** on (the signature is that of the exact bytes).
2. Add a **Code** node after it, with the secret the bridge showed:

   ```js
   const crypto = require('crypto');
   const secret = 'whsec_…';
   const { headers } = $input.first().json;
   const raw = await this.helpers.getBinaryDataBuffer(0, 'data');

   const id = headers['webhook-id'], stamp = headers['webhook-timestamp'];
   if (Math.abs(Date.now() / 1000 - Number(stamp)) > 300) throw new Error('an old call');
   const key = Buffer.from(secret.replace('whsec_', ''), 'base64');
   const mine = crypto.createHmac('sha256', key).update(`${id}.${stamp}.`).update(raw).digest('base64');
   if (!headers['webhook-signature'].split(' ').includes(`v1,${mine}`)) throw new Error('not from the bridge');

   return [{ json: JSON.parse(raw.toString()) }];
   ```

3. Add a **Switch** node on `{{ $json.type }}` with one output per event (`library.added`, `source.down`…), then what you want: `{{ $json.data.count }}` and `{{ $json.data.items }}` hold what happened.
4. **Publish** the workflow, and give the bridge the **Production URL** of the Webhook node, with a host the bridge can reach (not `localhost`, unless both run on the same machine outside of containers).

n8n lets a Code node use `crypto` only when its environment has `NODE_FUNCTION_ALLOW_BUILTIN=crypto` (on the task runners, if they are apart). Without it, leave the Code node out, take *Raw Body* off, read the event in `{{ $json.body.type }}`, and choose a path nobody can guess.

## The events

| Family | Events | Each item says |
|---|---|---|
| `library` | `library.added`, `library.updated`, `library.removed` | `source`, `title_id`, `app_id`, `type`, `version_code`, `name` |
| `source` | `source.down`, `source.up`, `source.degraded`, `source.recovered` | `source` |
| `request` | `request.created`, `request.answered` | `account`, `answer` (`added` or `declined`) |
| `wish` | `wish.released`, only for the accounts that [agreed](#wished-games) | `account`, `title_id`, `name`, `day`, `url` (the eShop page, when known) |
| `pairing` | `pairing.waiting` | `device` |
| `device` | `device.paired`, `device.revoked` | `account`, `device` |
| `account` | `account.created`, `account.changed`, `account.deleted` | `account` |
| `message` | `message.received`, `message.answered` | `account`, `to` (`message` or `announcement`) |
| `maintenance` | `maintenance.planned`, `maintenance.changed` (its start or its end), `maintenance.started`, `maintenance.ended`, `maintenance.cancelled` | `start`, `end` (`null` without one) |
| `task` | `task.finished`, `task.failed` | `task`, `source`, `title_id`, `to` |
| `mirror` | `mirror.down`, `mirror.up` | `mirror` (its name), and `why` when it is down: `silent`, `unreached` or `wrong` |
| `backup` | `backup.done`, `backup.failed` | nothing more |
| `inbox` | `inbox.filed`, `inbox.set_aside`, `inbox.undone` ([the arrival folder](sources.md#the-arrival-folder)) | `title_id` when the game is known, and `why` when set aside: `not_a_package`, `incomplete`, `damaged`, `unknown`, `duplicate`, `same_version` or `name_taken` |
| `homebrew` | `homebrew.updated`, `homebrew.waiting`, `homebrew.failing` | `homebrew` (its id), and `version` when it was updated or waits for an approval |
| `bridge` | `bridge.started`, `bridge.update_available`, `bridge.health_changed`, `bridge.settings_changed`, `bridge.signin_blocked`, `bridge.token_created`, `bridge.token_revoked`, `bridge.webhook_off` | `version`, `status` and `before`, `token` or `webhook` (its name) |

Never in a call: a path, the address of a source, a secret, a pairing code, the text of a message, what a console says of itself (telemetry), or what a person downloads. The events of `request`, `wish`, `pairing`, `device`, `account` and `message` name an account or a device. Nothing is written down for an event that no destination chose, unless [the API](api.md#follow-what-happens) is on, and an account that is deleted is taken out of the events still kept.

### Wished games

`wish.released` says that a game somebody wished for came out. A wish list is its owner's, so an account is named only if it ticked *tell the home automation of this server too* in *My notifications*. The box is there once a webhook takes this event, or while the API is on. It is off until then, and a game already out when it was ticked is not sent again.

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

The page of the webhook says why in plain words: nothing listens there, no answer in time, a certificate that expired, is for another name or comes from an unknown authority, a name that leads nowhere, or the error the receiver answered (its code only: what it says is never read, so it is never shown nor kept).

A failure that lasts more than an hour, or more calls lost than taken over seven days (five lost at least), is said on *Home*, in the operators' feed of what needs attention and by the [API](api.md#follow-the-webhooks).

### When the bridge turns one off

| What happens | Why it is so |
|---|---|
| It answers `410` | At once: the receiver asks for no more calls. |
| Nothing at all gets through for five days | A machine that is off for the weekend comes back by itself; an address that is dead does not. |
| Over seven days, more calls were lost than taken, some on five different days at least, though others got through | It keeps failing. One bad day, however many calls it costs, does not count for more than a day. |

A call is *lost* when its last try failed. The days without an event count for nothing: a webhook is never judged on the first try of a call after a long silence. Tests that fail are not counted among the lost calls.

What waits is then given up. The journal has a line, the operators who chose to hear of problems are told, the notification address gets a text, and the other webhooks and the streams of the API get `bridge.webhook_off`. **Turn it back on**, on its page, sends a test at once; the webhook hears of what happens from then on, and nothing old is sent. What was lost before no longer counts.

At most four calls are made at once and one per destination, and a dead destination does not delay the others. At most 1,000 calls wait for one destination; beyond that the oldest are given up.

The events, the destinations and what was sent are kept in `api-events.sqlite3` (for the bridge's own user only, seven days or 100,000 events, not in the backup).

## Where a call may go

The bridge looks the name up at each call, judges the address it gives, and connects to that very address:

- an address of the internet needs HTTPS, with a valid certificate;
- an address of your network (private, `localhost`, Tailscale) has to be [allowed](#adding-one), that address and for that destination; HTTP is fine there;
- link-local addresses (`169.254.169.254` among them), the other addresses where a cloud keeps its metadata, and the bridge itself are always refused.

Redirects are not followed, and the proxy of the environment (`HTTP_PROXY`) is not used.
