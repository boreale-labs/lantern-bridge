# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The copy of what the bridge keeps about an account, which its person downloads from their own page: a ZIP archive
of ``account.json``, of the save backups and of the apps' encrypted backups, as they were sent.

``account.json`` carries ``schema``: a field added keeps it, one that changes its meaning raises it. Whatever new the
bridge keeps about an account goes in here too. ``docs/account-export.md`` says what each part holds.

What is left out, on purpose:

- every secret: the password's hash, the tokens and their hashes, the addresses of the feeds, the codes of invitations
  and links, the sessions;
- who else had a hand in it: an administrator's name, the note they put on an invitation;
- the titles the account's age limit hides now, as on the account's page.
"""

from __future__ import annotations

import json
import re
import sqlite3
import zipfile
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from lantern.server.accounts import Device, User, utc
from lantern.server.app import LanternApp
from lantern.server.files import FileRef

from lantern_bridge import console_history, wish_list, wish_releases
from lantern_bridge.account.store import PeopleStore
from lantern_bridge.accounts import BridgeAccounts
from lantern_bridge.api.tokens import TokensOff
from lantern_bridge.feeds.store import FeedsOff
from lantern_bridge.follows import GAME, Follow
from lantern_bridge.notices import ACCOUNT, Reader
from lantern_bridge.pickups import LIMITS as SENDS
from lantern_bridge.runtime import Runtime
from lantern_bridge.telemetry import without_hidden

SCHEMA = 1
DOCUMENT = "account.json"
#: The lines of the journal whose subject is an account (another kind's may be a source, or an operator).
JOURNAL = (
    "account_added",
    "account_changed",
    "device_changed",
    "mail_resumed",
    "mail_stopped",
    "message",
    "message_sent",
    "message_answered",
    "paired",
    "requested",
    "request_answered",
    "revoked",
)
_BLOCK = 1 << 20


def file_name(user: User) -> str:
    """The name of the archive: the account's, with nothing a header or a disk would not take."""
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", user.name).strip("-") or "me"
    return f"lantern-account-{name}-{utc()[:10]}.zip"


def _at(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clock(minutes: int) -> str:
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def _known(**fields: Any) -> dict[str, Any]:
    """The fields that have a value."""
    return {k: v for k, v in fields.items() if v is not None}


def _suspension(found: User | Device) -> dict[str, Any] | None:
    """Why it is suspended and until when; None when it is not, or nothing was said of it."""
    kept = found.suspension if found.frozen else None
    if kept is None:
        return None
    return _known(reason=kept.reason, language=kept.language, until=kept.until) | {"messages": kept.messages}


@dataclass(frozen=True, slots=True)
class Export:
    lantern: LanternApp
    runtime: Runtime
    accounts: BridgeAccounts
    people: PeopleStore
    hides: Callable[[User, str], bool]  # whether the account's age limit hides this title

    # -- each part of the document ---------------------------------------------------

    def _account(self, user: User) -> dict[str, Any]:
        return {
            "name": user.name,
            "state": "frozen" if user.frozen else "active",
            **_known(suspension=_suspension(user)),
            "created": user.created,
            "scopes": list(user.scopes),
            **_known(rating_cap=user.rating_cap.to_json() if user.rating_cap is not None else None),
            **self._family(user),
            "sign_in": self.people.sign_in(user),
            "views": self.accounts.messages is not None and self.accounts.messages.shares_views(user.name),
            "suggestions": self._suggestions(user),
        }

    def _suggestions(self, user: User) -> dict[str, Any]:
        """Whether the home page suggests games, and those put aside, without the ones hidden from the account."""
        off, hidden = self.people.suggestions(user)
        return {"shown": not off, "hidden": [i for i in hidden if not self.hides(user, i)]}

    def _family(self, user: User) -> dict[str, Any]:
        """Who looks after this account, or whom it looks after."""
        family = self.runtime.family
        care = family.care(user)
        return _known(
            looked_after_by=[name for name, _ in care.parents] if care is not None else None,
            looks_after=[name for name, _ in family.children(user)] or None,
            paused_by=family.paused_by(user) or None,
        )

    def _device(self, device: Device) -> dict[str, Any]:
        seen, days = self.runtime.history.machine(f"device:{device.id}")
        traffic = None
        if seen is not None:
            traffic = {
                "address": seen.address,
                "agent": seen.agent,
                "first": _at(seen.first),
                "last": _at(seen.last),
                "requests": seen.requests,
                "sent": seen.sent,
                "days": [{"day": d.day, "requests": d.requests, "sent": d.sent, "errors": d.errors} for d in days],
            }
        return {
            "id": device.id,
            "name": device.device,
            "created": device.created,
            "scopes": list(device.scopes),
            "suspended": device.frozen,
            **_known(suspension=_suspension(device)),
            "bound": device.bound,
            **_known(
                last_used=device.last_used,
                expires=device.expires,
                invitation=device.invitation,
                rating_cap=device.rating_cap.to_json() if device.rating_cap is not None else None,
                app=device.app.to_json() if device.app is not None else None,
                traffic=traffic,
            ),
        }

    def _invitations(self, user: User) -> list[dict[str, Any]]:
        return [
            {
                "id": i.id,
                "created": i.created,
                "expires": i.expires,
                "scopes": list(i.scopes),
                "devices": i.devices,
                "used": i.used,
                **_known(rating_cap=i.rating_cap.to_json() if i.rating_cap is not None else None),
            }
            for i in self.accounts.invitations()
            if i.user == user.name
        ]

    def _email(self, user: User) -> dict[str, Any] | None:
        try:
            return self.runtime.mail.document(user) if self.runtime.mail is not None else None
        except sqlite3.Error:
            return None

    def _tokens(self, user: User) -> list[dict[str, Any]]:
        """The tokens of the API it made, never what opens anything."""
        try:
            kept = self.accounts.tokens.page(user.name)
        except (sqlite3.Error, TokensOff):
            return []
        return [
            {
                "id": t.id,
                "name": t.name,
                "rights": list(t.rights),
                "created": _at(t.created),
                **_known(
                    expires=_at(t.expires) if t.expires is not None else None,
                    last_used=_at(t.used)[:10] if t.used is not None else None,
                    address=t.address or None,
                ),
            }
            for t in kept
            if t.account_created == user.created
        ]

    def _feeds(self, user: User) -> list[dict[str, Any]]:
        """The feeds it made, never their addresses."""
        try:
            kept = self.accounts.feeds.of(user)
        except (sqlite3.Error, FeedsOff):
            return []
        return [
            {
                "id": f.id,
                "kind": f.kind,
                "language": f.lang,
                "created": _at(f.created),
                "renewed": _at(f.renewed),
                **_known(parts=list(f.parts) or None, last_used=_at(f.used)[:10] if f.used is not None else None),
            }
            for f in kept
        ]

    def _activity(self, user: User) -> list[dict[str, Any]]:
        lasted = self.runtime.diary.lasted(user.name, user.created)
        return [
            {
                "id": item.id,
                "kind": item.kind,
                "time": item.time,
                **_known(
                    device=item.device or None,
                    device_id=item.device_id or None,
                    platform=item.platform,
                    title_id=item.title_id,
                    homebrew=item.homebrew,
                    name=item.name,
                    seconds=round(lasted[item.id], 1) if item.id in lasted else None,
                ),
                **({"files": [_known(**w) for w in went]} if went else {}),
            }
            for item, went in self.runtime.diary.whole(user.name, user.created)
            if item.title_id is None or not self.hides(user, item.title_id)
        ]

    def _journal(self, user: User) -> list[dict[str, Any]]:
        """The lines about the account since it was made: one of the same name may have been there before."""
        return [
            {"time": _at(e.ts), "kind": e.kind, "detail": e.detail}
            for e in self.runtime.history.about(user.name, JOURNAL)
            if _at(e.ts) >= user.created
        ]

    def _image_name(self, sha256: str | None) -> str | None:
        """Where the archive holds a message's image."""
        store = self.accounts.messages
        found = store.image(sha256) if store is not None and sha256 is not None else None
        return None if found is None else f"message-images/{sha256}.{'png' if found.type == 'image/png' else 'jpg'}"

    def _images(self, user: User) -> Iterator[tuple[str, bytes]]:
        """The images of the account's messages, each once, by their name in the archive."""
        if (store := self.accounts.messages) is None:
            return
        for sha256 in sorted({m.image for m in (*store.every(user.name), *store.view(user.name)) if m.image}):
            name, data = self._image_name(sha256), store.image_data(sha256)
            if name is not None and data is not None:
                yield name, data

    def _messages(self, user: User) -> list[dict[str, Any]]:
        store = self.accounts.messages  # there even when messages are off
        if store is None:
            return []
        shown = {m.id for m in store.view(user.name)}
        read = store.read_up_to(user.name)
        kept = {m.id: m for m in (*store.every(user.name), *store.view(user.name))}
        answers = store.answers(user.name)
        shares = store.shares_views(user.name)
        found = []
        for m in sorted(kept.values(), key=lambda m: m.seq):
            about = m.subject
            if about is not None and about.kind == "title" and self.hides(user, about.ident):
                about = None
            found.append(
                {
                    "id": m.id,
                    "from": m.sender,
                    "to": "everyone" if m.user is None else "account",
                    "created": m.created,
                    "body": m.body,
                    "read": m.seq <= read,
                    "removed": m.id not in shown,
                    **_known(
                        author=m.author,
                        device=m.device,
                        language=m.language,
                        reply_to=m.reply_to,
                        level=m.level,
                        expires=m.expires,
                        display=m.display,
                        rich=m.rich,
                        image=self._image_name(m.image),
                        actions=[
                            a
                            for a in m.actions or ()
                            if "title_id" not in a or not self.hides(user, str(a["title_id"]))
                        ]
                        or None,
                        answer=answers.get(m.id),
                        seen=next((r.seen for r in store.recipients(m.id) if r.user == user.name), None)
                        if shares and m.sender == "server"
                        else None,
                        subject={"kind": about.kind, "platform": about.platform, "id": about.ident} if about else None,
                    ),
                }
            )
        return found

    def _telemetry(self, user: User) -> list[dict[str, Any]]:
        """What its consoles say of themselves, app by app, and the history of those it is kept for."""
        records = self.lantern.telemetry  # there even when none is taken
        if records is None:
            return []
        hides, out = partial(self.hides, user), []
        for entry in records.entries(user.name):
            if (document := records.document(*entry.key)) is None:
                continue
            item: dict[str, Any] = {**records.entry_json(entry), "telemetry": without_hidden(document, hides)}
            if (history := records.history(*entry.key)) is not None and isinstance(item.get("history"), dict):
                item["history"] |= console_history.without_hidden(history, hides).to_json()
            out.append(item)
        return out

    def _notifications(self, user: User) -> dict[str, Any]:
        """What it chose to be told of, on which devices, and what it was told; never the address of a device."""
        notices, who = self.accounts.notices, Reader(ACCOUNT, user.name, user.created)
        quiet, digest = notices.quiet(who), notices.digest(who)
        return {
            "choices": [{"subject": s, "to": channel} for s, channel in sorted(notices.choices(who))],
            **_known(releases_to_home_automation=True if notices.at_home(who) else None),
            **_known(
                quiet_hours={
                    "from": _clock(quiet.start),
                    "to": _clock(quiet.end),
                    "zone": quiet.zone,
                    "urgent": quiet.urgent,
                }
                if quiet.on
                else None
            ),
            **_known(summary={"every": digest.every, "at": _clock(digest.minute)} if digest is not None else None),
            **_known(request_language=notices.tongue(who)),
            "follows": [
                {"kind": f.what, "id": f.id, **self._label(user, f), "since": _at(f.at)} for f in notices.follows(who)
            ],
            "devices": [
                {"name": d.name, "added": _at(d.added), "last_used": _at(d.used), "language": d.lang}
                for d in self.accounts.push.of(who)
            ],
            "told": [
                {"subject": x.subject, "count": x.count, "time": _at(x.at), **self._facts(user, x.facts)}
                for x in notices.lines(who)
            ],
            **_known(waits_for_maintenance=True if who in notices.waited() else None),
        }

    def _label(self, user: User, one: Follow) -> dict[str, Any]:
        """The name it was followed under, unless it is a game the age limit hides now."""
        return {} if one.what == GAME and self.hides(user, one.id) else {"name": one.label}

    def _facts(self, user: User, facts: Mapping[str, str]) -> dict[str, Any]:
        """What a notice was about, without the titles the age limit hides now."""
        games = [i for i in facts.get("games", "").split("\n") if i and not self.hides(user, i)]
        names = [n for n in facts.get("name", "").split("\n") if n]
        out = [(i, name) for i, _, _, name in wish_releases.lines(facts) if not self.hides(user, i)]
        games += [i for i, _ in out]
        names += [name for _, name in out]
        return _known(title_ids=games or None, names=names or None, browser=facts.get("agent"), **_times(facts))

    # -- the archive -------------------------------------------------------------------

    def _backups(self, user: User) -> Iterator[tuple[dict[str, Any], FileRef | None]]:
        store = self.runtime.saves
        if store is None:
            return
        with self.lantern._saves_lock:  # the SDK calls the store under it
            saves = store.saves(user.name)
        for save in saves:
            yield dict(save.to_json()), store.archive(user.name, save.save_id)

    def _files(self, user: User) -> Iterator[tuple[str, str, dict[str, Any], FileRef | None]]:
        """What goes in as files: the part that lists each, its name in the archive, its entry and its bytes."""
        for doc, ref in self._backups(user):
            yield "saves", f"saves/{doc['save_id']}{'.zip' if doc.get('encryption') is None else '.bin'}", doc, ref
        if (store := self.accounts.app_backups) is not None:  # there even when no new one is taken
            for entry in store.of(user.name):
                name = f"app-backups/{entry.backup_id}.bin"
                yield "app_backups", name, dict(entry.to_json()), store.archive(user.name, entry.backup_id)

    def write(self, user: User, out: _Pipe) -> Iterator[None]:
        """Writes the archive to `out`; it pauses after each block, for `out` to be emptied."""
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
            lists: dict[str, list[dict[str, Any]]] = {"saves": [], "app_backups": []}
            for part, name, doc, ref in self._files(user):
                try:
                    source = Path(ref.path).open("rb") if ref is not None else None  # noqa: SIM115  (closed below)
                except OSError:  # removed since the list was read
                    source = None
                lists[part].append({**doc, "file": name if source is not None else None})
                if source is None:
                    continue
                entry = zipfile.ZipInfo(name, datetime.now(UTC).timetuple()[:6])  # stored: it would not shrink
                with source, archive.open(entry, "w", force_zip64=True) as target:
                    while block := source.read(_BLOCK):
                        target.write(block)
                        yield
            for name, data in self._images(user):
                archive.writestr(name, data, zipfile.ZIP_STORED)
                yield
            archive.writestr(DOCUMENT, json.dumps(self.document(user, **lists), ensure_ascii=False, indent=2))
        yield

    def document(self, user: User, saves: list[dict[str, Any]], app_backups: list[dict[str, Any]]) -> dict[str, Any]:
        self.runtime.traffic.flush(force=True)
        requests = self.runtime.requests
        return {
            "schema": SCHEMA,
            "generated": utc(),
            "server": {"name": self.runtime.config.name, "uid": self.runtime.config.uid},
            "account": self._account(user),
            "devices": [self._device(d) for d in self.accounts.devices(user.name)],
            "invitations": self._invitations(user),
            "api_tokens": self._tokens(user),
            "feeds": self._feeds(user),
            "activity": self._activity(user),
            "network_activity": [
                {
                    "hour": _at(h.at),
                    "device": h.device,
                    "device_id": h.device_id,
                    "received": h.sent,
                    "seconds": round(h.busy),
                    "minutes": dict(h.held),
                }
                for h in self.runtime.diary.hours(user.name, user.created, 0)
            ],
            **_known(activity_since=self.runtime.diary.whole_since(user.name)),
            "journal": self._journal(user),
            "messages": self._messages(user),
            "notifications": self._notifications(user),
            "requests": [r.to_json() for r in requests.requests(user.name)] if requests is not None else [],
            "synced": wish_list.document(self.accounts.sync, user.name) if self.accounts.sync is not None else {},
            "site_lists": self._site_lists(user),
            "sent_games": self._sent_games(user),
            "saves": saves,
            "app_backups": app_backups,
            "telemetry": self._telemetry(user),
            **_known(email=self._email(user)),
        }

    def _site_lists(self, user: User) -> list[dict[str, Any]]:
        """The lists of their games they made on web sites, as each site wrote them."""
        if (store := self.accounts.lists) is None:
            return []
        return [
            {"site": k.origin, "updated": _at(k.updated), "list": store.message(user, k.origin)["list"]}
            for k in store.of(user)
        ]

    def _sent_games(self, user: User) -> dict[str, Any]:
        """The games sent to the consoles and what became of them, and what each console said it does with one."""
        store = self.accounts.pickups
        if store is None:
            return {}
        return {
            "consoles": [
                {"id": c.device, "platform": c.platform, "accept": c.accept} for c in store.consoles(user.name)
            ],
            "games": [p.to_json(SENDS.days) for p in store.pickups(user.name)],
        }

    def stream(self, user: User) -> Iterator[bytes]:
        """The archive, block by block: a backup may be large, and nothing of it is held or written again."""
        pipe = _Pipe()
        for _ in self.write(user, pipe):
            if data := pipe.taken():
                yield data
        if data := pipe.taken():
            yield data


class _Pipe:
    """Where the ZIP is written: it keeps only what was not sent yet. It cannot seek, so zipfile does not try."""

    def __init__(self) -> None:
        self._data = bytearray()

    def write(self, data: bytes, /) -> int:
        self._data += data
        return len(data)

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass

    def taken(self) -> bytes:
        data = bytes(self._data)
        self._data.clear()
        return data


def _times(facts: Mapping[str, str]) -> dict[str, Any]:
    """The maintenance a notice was about."""
    start, end = facts.get("start"), facts.get("end")
    return {
        "maintenance": facts.get("what") if "id" in facts else None,
        "start": _at(float(start)) if start else None,
        "end": _at(float(end)) if end else None,
    }
