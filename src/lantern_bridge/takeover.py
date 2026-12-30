# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The operators of before become accounts: ``admin.json`` is read once, then erased.

The bridge had operators (``admin.json``) beside the accounts of the people who play. It has one account for a person
now, with roles (``account/store.py``). This takes each operator over, at the start of the bridge or of a command
line, before anything else reads the accounts:

* an operator tied to their own account (the switch of before) gives it their role. The account signs in with what the
  operator had, password, second factor and passkeys: what the player's side had is erased, or whoever knows it
  would run the bridge. Its sessions end;
* an operator with no account gets one of their name, with no right of a console;
* when an account has that name already and is not theirs, the two are never joined by the name: the operator's
  account is called ``<name>-admin``: the old name still signs them in, and their pages tell them the new one.

Nobody gains or loses a right: a role is carried by its name, a custom one too. What was kept under the operator's
name (notifications, devices, e-mail address, feeds, drafts) follows to the account's.

It can run again after a stop half way: the account made for an operator is written in ``admin.json`` before anything
else, and that file goes last. Before the first change, what it will touch is copied to a folder
(``before-one-account-<date>``): putting those files back, with the version of before, undoes it.

This whole module goes at the first release of the bridge: no installation with an ``admin.json`` is left to read then
(the bridge has had no release yet). The ``ADMIN`` entry of ``complete.py`` goes with it.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from lantern_bridge.family import Family
from lantern_bridge.sealing import Sealer, SealError

if TYPE_CHECKING:
    from lantern.server.accounts import Accounts, User

    from lantern_bridge.account.store import PeopleStore

log = logging.getLogger("lantern_bridge.takeover")

FILE = "admin.json"
#: The schema of the last ``admin.json``; an older one held nobody any more.
SCHEMA = 2
KEPT = "before-one-account"
#: What is copied before the first change.
_COPIED = (FILE, "people.json", "accounts.sqlite3", "roles.json")
SUFFIX = "-admin"
#: Who the journal names for these lines.
ACTOR = "(upgrade)"
_OTHER = re.compile(r"[^A-Za-z0-9._-]+")


class TakeoverError(RuntimeError):
    """``admin.json`` cannot be taken over; it is left exactly as it is, and the pages stay off."""


@dataclass(frozen=True, slots=True)
class Moved:
    """What became of one operator."""

    operator: str
    account: str
    role: str
    made: bool  # the account was made for them
    #: What they have to do again, in fixed words: "password" (kept in a form this version does not read) or
    #: "two-factor" (its secret could not be opened).
    lost: tuple[str, ...] = ()


def due(state: Path) -> bool:
    return (state / FILE).exists()


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise TakeoverError(f"{path} cannot be read ({type(error).__name__}): it is left as it is") from error
    if not isinstance(data, dict):
        raise TakeoverError(f"{path} is not a document this version reads: it is left as it is")
    schema = data.get("schema", SCHEMA)
    if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1 or schema > SCHEMA:
        raise TakeoverError(f"{path} has schema {schema!r}, this version reads up to {SCHEMA}")
    return data if schema == SCHEMA else {}


def _write(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(f".{path.name}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _keep(state: Path) -> Path:
    """Copies what is about to change; the folder."""
    folder = state / f"{KEPT}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}"
    while folder.exists():
        folder = folder.with_name(f"{folder.name}-{secrets.token_hex(2)}")
    folder.mkdir(mode=0o700)
    for name in _COPIED:
        source = state / name
        if not source.exists():
            continue
        if name.endswith(".sqlite3"):
            with (
                contextlib.closing(sqlite3.connect(source)) as before,
                contextlib.closing(sqlite3.connect(folder / name)) as after,
            ):
                before.backup(after)
        else:
            shutil.copyfile(source, folder / name)
        (folder / name).chmod(0o600)
    return folder


def _name_for(wanted: str, taken: set[str]) -> str:
    """An account's name for this operator: theirs, in the letters an account may have, when nobody has it; else with
    ``-admin``. Never the account of somebody else, whatever its capitals."""
    base = _OTHER.sub("-", wanted).strip("-")[:64] or "admin"
    name, number = base, 1
    while name.lower() in taken:
        tail = SUFFIX if number == 1 else f"{SUFFIX}-{number}"
        name, number = base[: 64 - len(tail)] + tail, number + 1
    return name


def _tied(entry: dict[str, Any], accounts: Accounts, family: Family, used: set[tuple[str, str]]) -> User | None:
    """The account this operator said is theirs, when it may hold a role."""
    tie = entry.get("account")
    if not isinstance(tie, dict):
        return None
    user = accounts.user(str(tie.get("name", "")))
    if user is None or user.created != tie.get("created") or (user.name, user.created) in used:
        return None
    if not tie.get("made") and (user.state != "active" or user.rating_cap is not None or family.care(user) is not None):
        return None  # a role there would be lost at once, or held by who looks after the account
    return user


def _old_about(entry: dict[str, Any]) -> str:
    return f"two-factor:operator:{entry['name']}:{entry.get('created')}"


def _entry_for(
    old: dict[str, Any], user: User, kept: dict[str, Any] | None, sealer: Sealer
) -> tuple[dict[str, Any], list[str]]:
    """The account's entry of ``people.json``, signing in with what the operator had."""
    lost: list[str] = []
    entry: dict[str, Any] = {"name": user.name, "created": user.created, "stamp": secrets.token_hex(8)}
    for key, value in (kept or {}).items():  # what a later version wrote there stays
        if key not in ("hash", "kdf", "sso", "link", "second", "passkeys", "told", "stamp", "roles"):
            entry.setdefault(key, value)
    role = str(old.get("role", ""))
    entry["roles"] = [role] if role else []
    if old.get("kdf") == "argon2id" and old.get("hash"):
        entry.update(kdf="argon2id", hash=old["hash"])
    else:
        lost.append("password")
    second = old.get("second")
    if isinstance(second, dict):
        try:
            secret = sealer.open(str(second.get("secret", "")), _old_about(old))
        except SealError:
            secret = None
        if secret is None:  # kept as it is: no code opens it, the recovery codes still do
            entry["second"] = second
            lost.append("two-factor")
        else:
            about = f"two-factor:account:{user.name}:{user.created}"
            entry["second"] = {**second, "secret": sealer.seal(secret, about)}
    for key in ("passkeys", "told"):
        if key in old:
            entry[key] = old[key]
    return entry, lost


def _rekey(path: Path, statement: str, values: tuple[Any, ...]) -> None:
    with contextlib.closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.execute(statement, values)


def _follow(state: Path, old: tuple[str, str], new: tuple[str, str]) -> None:
    """What was kept under an operator's name is kept under the account's. A file that is not there, or a table of
    another version, is left: these are choices one makes again, never a right."""
    for file in ("notices.sqlite3", "push.sqlite3", "mail.sqlite3", "feeds.sqlite3", "outbox.sqlite3"):
        path = state / file
        if not path.exists():
            continue
        try:
            with contextlib.closing(sqlite3.connect(path, timeout=5)) as db:
                tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
                columns = {t: {row[1] for row in db.execute(f'PRAGMA table_info("{t}")')} for t in tables}
            for table, has in columns.items():
                if file == "mail.sqlite3" and {"name", "created"} <= has:
                    statement = f'UPDATE OR REPLACE "{table}" SET name = ?, created = ? WHERE name = ? AND created = ?'  # noqa: S608 (a table this file names)
                    _rekey(path, statement, (f"@operator/{new[0]}", new[1], f"@operator/{old[0]}", old[1]))
                elif file == "feeds.sqlite3" and {"account", "account_created", "kind"} <= has:
                    statement = (
                        f'UPDATE OR REPLACE "{table}" SET account = ?, account_created = ? '  # noqa: S608
                        "WHERE kind = 'watch' AND account = ? AND account_created = ?"
                    )
                    _rekey(path, statement, (*new, *old))
                elif file == "outbox.sqlite3" and "owner" in has and old[0] != new[0]:
                    _rekey(path, f'UPDATE "{table}" SET owner = ? WHERE owner = ?', (new[0], old[0]))  # noqa: S608
                elif file in ("notices.sqlite3", "push.sqlite3") and {"kind", "name", "created"} <= has:
                    statement = (
                        f'UPDATE OR REPLACE "{table}" SET name = ?, created = ? '  # noqa: S608
                        "WHERE kind = 'operator' AND name = ? AND created = ?"
                    )
                    _rekey(path, statement, (*new, *old))
        except sqlite3.Error as error:
            log.warning("what %s kept for an operator did not follow to their account: %s", file, type(error).__name__)


def take_over(state: Path, accounts: Accounts, people: PeopleStore) -> list[Moved]:
    """Makes accounts of the operators of ``admin.json`` and erases it; what became of each. Nothing when there is no
    such file. TakeoverError: nothing can be read or written, and everything is left as it is."""
    path = state / FILE
    if not path.exists():
        return []
    data = _read(path)
    found = data.get("operators")
    operators = [e for e in found if isinstance(e, dict) and e.get("name")] if isinstance(found, list) else []
    if (locked := people.locked) is not None:
        raise TakeoverError(locked)
    folder = _keep(state)
    log.warning("the operators of %s become accounts; what it changes is copied to %s first", FILE, folder.name)
    family, sealer = Family(state), Sealer(state)
    taken = {user.name.lower() for user in accounts.users()}
    used: set[tuple[str, str]] = set()
    pairs: list[tuple[dict[str, Any], User, bool]] = []
    for entry in operators:
        user = _tied(entry, accounts, family, used)
        made = user is not None and isinstance(entry.get("account"), dict) and bool(entry["account"].get("made"))
        if user is None:
            name = _name_for(str(entry["name"]), taken)
            user = accounts.create_user(name, ())
            taken.add(name.lower())
            made = True
            # written at once: after a stop half way, this account is theirs and no second one is made
            entry["account"] = {"name": user.name, "created": user.created, "made": True}
            _write(path, {**data, "operators": operators, "schema": SCHEMA})
        used.add((user.name, user.created))
        pairs.append((entry, user, made))

    moved: list[Moved] = []
    with people._lock:
        document = people._read()
        entries = people._entries(document)
        found = document.get("renamed")
        renamed: dict[str, str] = dict(found) if isinstance(found, dict) else {}
        for old, user, made in pairs:
            kept = next((e for e in entries if e["name"] == user.name and e.get("created") == user.created), None)
            entry, lost = _entry_for(old, user, kept, sealer)
            entries = [e for e in entries if e["name"] != user.name]
            entries.append(entry)
            if user.name != old["name"]:
                renamed = {**renamed, str(old["name"]): user.name}
            moved.append(Moved(str(old["name"]), user.name, str(old.get("role", "")), made, tuple(lost)))
        if renamed:
            document["renamed"] = renamed
        if pairs:
            people._write(document, entries)
    for old, user, _ in pairs:
        _follow(state, (str(old["name"]), str(float(old.get("created") or 0))), (user.name, user.created))
    _note(state, moved)
    path.unlink()
    for one in moved:
        log.warning(
            "operator %s is now the account %s (%s)%s",
            one.operator,
            one.account,
            one.role,
            f"; to set again from the command line: {', '.join(one.lost)}" if one.lost else "",
        )
    return moved


def _note(state: Path, moved: list[Moved]) -> None:
    from lantern_bridge.history import History

    history = History(state / "activity.sqlite3")
    try:
        for one in moved:
            if one.made:
                history.event("account_added", one.account, actor=ACTOR)
            history.event("roles_changed", one.account, one.role or "none", actor=ACTOR)
    finally:
        history.close()
