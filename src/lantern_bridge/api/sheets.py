# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The sheets of the games through the API: read one, write its texts and its age rating, put its images, and go back
to what the sources say.

The rules are those of the page (``/admin/library/{id}/sheet``): every write goes through `Runtime.edit_sheet`, an
image is judged by its bytes, and a rating lower than the sources' is said again before it is kept. Opening a game to
younger people also takes ``sheets.age``. None is open to a member's token.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from functools import partial
from typing import Any, Literal

from fastapi import Request
from lantern import ratings as age_ratings
from lantern._generated.models import Rating, RatingCap, Title
from lantern.server.http import ProblemError, bad_request, not_found
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from lantern_bridge import sheet_edits, sheet_images
from lantern_bridge.api.door import REALM, LacksRight
from lantern_bridge.api.reading import Reader, within
from lantern_bridge.api.rights import BOTH
from lantern_bridge.api.routes import Asked, Document, Routes
from lantern_bridge.api.writing import actor_of
from lantern_bridge.catalog import TitleInfo

log = logging.getLogger("lantern_bridge.api")

#: From this age a rating keeps a game from every limit a minor may have.
ADULT = 18
#: The fields that hold several words.
_LISTS = ("genres", "tags", "languages")
_IMAGE_REFUSALS = {
    "type": (400, "bad_request", "An image is a PNG, a JPEG or a GIF."),
    "broken": (400, "bad_request", "The image is cut or damaged."),
    "dimensions": (400, "bad_request", f"An image is {sheet_images.MAX_SIDE} pixels a side at most."),
    "size": (413, "too_large", f"An image is {sheet_images.MAX_IMAGE} bytes at most."),
    "full": (409, "conflict", f"The images put by hand hold {sheet_images.CAP >> 20} MiB at most."),
}


class PlayerCount(BaseModel):
    min: int
    max: int | None = None


class Values(BaseModel):
    """The texts of a sheet."""

    name: str | None = None
    summary: str | None = None
    description: str | None = None
    developer: str | None = None
    publisher: str | None = None
    release: str | None = Field(None, description="A day, as `2026-12-24`.")
    genres: list[str] | None = None
    tags: list[str] | None = None
    languages: list[str] | None = None
    players: PlayerCount | None = None


class Written(Values):
    ratings: str | None = Field(None, description="The one rating chosen, as `PEGI:12`.")


class Said(Values):
    ratings: list[str] | None = Field(None, description="Every rating of the sources, as `PEGI:12`.")


class Picture(BaseModel):
    file: str = Field(description="Its name, to remove one screenshot.")
    width: int
    height: int


class Slot(BaseModel):
    mine: list[Picture] = Field(description="Those put by hand; they take the place of those of the sources.")
    shown: int = Field(description="How many the game shows now, whoever gave them.")


class Images(BaseModel):
    icon: Slot
    banner: Slot
    screenshots: Slot


class Sheet(Document):
    """The sheet of a game: what was written by hand, and what the sources say without it."""

    id: str
    name: str = Field(description="The name the game shows.")
    mine: Written = Field(description="What was written by hand: it goes before the sources.")
    sources: Said = Field(description="What the sheet would say with nothing written by hand.")
    origin: dict[str, str] = Field(
        description="Where each field shown comes from: `custom` or `upload` (put by hand), `source:…`, `atlas`, "
        "`nlib`, `filename`…"
    )
    images: Images
    missing: list[str] = Field(
        description="What the sheet shown lacks: `icon`, `banner`, `screenshots`, `description`, `publisher`, "
        "`release`, `genres`, `age`."
    )
    changed: list[str] | None = Field(None, description="After a write: the fields it changed.")


class Change(Asked):
    """The fields to write. One left out stays as it is; `null`, or an empty one, goes back to the sources."""

    name: str | None = None
    summary: str | None = None
    description: str | None = None
    developer: str | None = None
    publisher: str | None = None
    release: str | None = None
    genres: list[str] | None = None
    tags: list[str] | None = None
    languages: list[str] | None = None
    players: PlayerCount | None = None
    ratings: str | None = None
    confirm: str | None = Field(None, description="The rating again, when it is lower than the sources'.")


def _text(field: str, value: Any) -> str:
    """A value of the body as the form of the page writes it."""
    if value is None:
        return ""
    if field == "players":
        return f"{value.min}-{value.max}" if value.max is not None else str(value.min)
    if field in _LISTS:
        if any("," in word for word in value):
            raise bad_request(f"{field}: no entry holds a comma.")
        return ", ".join(value)
    return str(value)


def _rating(written: str) -> Rating:
    system, _, value = written.partition(":")
    return Rating(system=system, rating=value)


def _opens(now: list[Rating], then: list[Rating]) -> bool:
    """Whether a game rated `then` in place of `now` opens to somebody younger: its age is lower, or gone, or it gets a
    first one under 18 (a limit may hide the games with no rating). A limit reads the rating of its own system, else
    the highest, so each is looked at."""
    for system in {None, *(r.system for r in (*now, *then))}:
        cap = RatingCap(system=system, rating="?") if system else RatingCap(age=0)
        before, after = age_ratings.age_of(now, cap), age_ratings.age_of(then, cap)
        if after is None:
            if before:
                return True
        elif after < (ADULT if before is None else before):
            return True
    return False


def _values(title: Title) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for field in sheet_edits.FIELDS:
        value = getattr(title, field)
        if not value:
            continue
        if field == "ratings":
            found[field] = [f"{r.system}:{r.rating}" for r in value]
        elif field == "players":
            found[field] = PlayerCount(min=value.min, max=value.max)
        elif field in _LISTS:
            found[field] = list(value)
        else:
            found[field] = value
    return found


def _mine(values: Mapping[str, sheet_edits.Value]) -> Written:
    found: dict[str, Any] = {}
    for field, value in values.items():
        if field == "players":
            found[field] = PlayerCount(min=value[0], max=value[1])  # type: ignore[arg-type]
        else:
            found[field] = list(value) if isinstance(value, tuple) else value
    return Written(**found)


def add_routes(routes: Routes, reader: Reader) -> None:
    runtime = reader.runtime
    address = "/library/titles/{title_id}/sheet"

    def game(request: Request, title_id: str) -> tuple[TitleInfo, Title, dict[str, str]]:
        """A game that has a sheet, and what that sheet says with nothing written by hand."""
        title = runtime.browser.catalog().titles.get(title_id.upper())
        if title is not None and not any(within(request, f.source) for f in title.files):
            title = None
        sources = runtime.projection.unedited(title.title_id) if title is not None else None
        if title is None or sources is None:
            raise not_found("No such title, or none of its files is offered yet.")
        return title, *sources

    def sheet(request: Request, title_id: str, changed: list[str] | None = None) -> Sheet:
        title, said, _ = game(request, title_id)
        served = runtime.projection.title(title.title_id)
        put = runtime.sheet_edits.images(title.title_id)

        def slot(field: str) -> Slot:
            shown = getattr(served, field, None)
            return Slot(
                mine=[Picture(file=k.file, width=k.width, height=k.height) for k in put.get(field, ())],
                shown=len(shown) if isinstance(shown, list) else int(shown is not None),
            )

        return Sheet(
            id=title.title_id,
            name=served.name if served is not None else title.name,
            mine=_mine(runtime.sheet_edits.get(title.title_id)),
            sources=Said(**_values(said)),
            origin={
                field: origin
                for field, origin in runtime.projection.provenance.get(title.title_id, {}).items()
                if not origin.startswith("source:") or within(request, origin.removeprefix("source:"))
            },
            images=Images(icon=slot("icon"), banner=slot("banner"), screenshots=slot("screenshots")),
            missing=sheet_edits.gaps(served) if served is not None else [],
            changed=changed,
        )

    def may_open(request: Request, title: TitleInfo, said: Title, rating: str | None) -> None:
        """403 without ``sheets.age`` when writing `rating` (None: none by hand) would open the game to somebody whom
        an age limit keeps from it now."""
        mine = runtime.sheet_edits.get(title.title_id).get("ratings")
        now = [_rating(mine)] if isinstance(mine, str) else list(said.ratings or ())
        then = [_rating(rating)] if rating is not None else list(said.ratings or ())
        if "sheets.age" not in request.state.caller.rights and _opens(now, then):
            raise LacksRight(
                "This token lacks the right sheets.age: the game would open to younger people.",
                "sheets.age",
                headers={"WWW-Authenticate": f'{REALM}, error="insufficient_scope", scope="sheets.age"'},
            )

    def write(
        request: Request,
        title_id: str,
        *,
        change: Mapping[str, sheet_edits.Value | None] | None = None,
        uploads: Mapping[str, list[sheet_images.Cleaned]] | None = None,
        drop: Collection[str] = (),
    ) -> Sheet:
        try:
            changed = runtime.edit_sheet(
                title_id, {}, actor=actor_of(request), uploads=uploads, drop=drop, change=change or {}
            )
        except sheet_images.ImageProblem as problem:
            raise ProblemError(*_IMAGE_REFUSALS[problem.why]) from None
        except sheet_edits.EditError:
            raise ProblemError(409, "conflict", f"A game shows {sheet_edits.MAX_SHOTS} screenshots at most.") from None
        except OSError as error:
            log.warning("a changed sheet cannot be written: %s", error.strerror or error)
            raise ProblemError(500, "not_done", "The sheet cannot be written.") from None
        return sheet(request, title_id, changed)

    @routes.add("GET", address, "library.read", Sheet, keeps=BOTH)
    def get_sheet(request: Request, title_id: str) -> Sheet:
        """The sheet of a game, field by field.

        What was written by hand, what the sources say without it, where each field shown comes from, and what the
        sheet lacks.
        """
        return sheet(request, title_id)

    @routes.add("PATCH", address, "sheets.write", Sheet, keeps=BOTH)
    def change_sheet(request: Request, title_id: str, asked: Change) -> Sheet:
        """Writes texts and the age rating of a game.

        A field written goes before every source; one that is `null` or empty goes back to them. An age rating lower
        than the sources' opens the game to more people: give it again in `confirm`, or the answer is 409. A change of
        rating that opens the game to younger people also takes the right `sheets.age`, else the answer is 403.
        """
        title, said, _ = game(request, title_id)
        change: dict[str, sheet_edits.Value | None] = {}
        for field in (f for f in sheet_edits.FIELDS if f in asked.model_fields_set):
            try:
                change[field] = sheet_edits.parse(field, _text(field, getattr(asked, field)))
            except sheet_edits.EditError:
                raise bad_request(f"{field} cannot be used.") from None
        rating = change.get("ratings")
        if "ratings" in change:
            may_open(request, title, said, rating if isinstance(rating, str) else None)
        if (
            isinstance(rating, str)
            and rating != runtime.sheet_edits.get(title.title_id).get("ratings")
            and asked.confirm != rating
            and sheet_edits.lower(rating, sheet_edits.age_said(said))
        ):
            raise ProblemError(
                409,
                "to_confirm",
                f"{rating} is lower than what the sources say: give it in confirm to keep it.",
                title="To confirm",
            )
        return write(request, title.title_id, change=change)

    @routes.add("DELETE", address, "sheets.write", Sheet, keeps=BOTH)
    def revert_sheet(request: Request, title_id: str) -> Sheet:
        """Leaves a whole sheet to the sources again, its images included.

        When that opens the game to younger people, it also takes the right `sheets.age`.
        """
        title, said, _ = game(request, title_id)
        may_open(request, title, said, None)
        return write(request, title.title_id, change=dict.fromkeys(sheet_edits.FIELDS), drop=sheet_edits.IMAGE_FIELDS)

    async def upload(request: Request, title_id: str, field: str, replace: bool) -> Sheet:
        title = (await run_in_threadpool(game, request, title_id))[0]
        data = await request.body()
        try:
            image = await run_in_threadpool(sheet_images.clean, data)
        except sheet_images.ImageProblem as problem:
            raise ProblemError(*_IMAGE_REFUSALS[problem.why]) from None
        drop = (field,) if replace else ()
        return await run_in_threadpool(partial(write, request, title.title_id, uploads={field: [image]}, drop=drop))

    @routes.add("PUT", address + "/images/{kind}", "sheets.write", Sheet, upload=True, keeps=BOTH)
    async def put_image(request: Request, title_id: str, kind: Literal["icon", "banner"]) -> Sheet:
        """Puts the icon or the banner of a game.

        The body is the image itself: a PNG, a JPEG or a GIF of 8 MiB and 4096 pixels a side at most. It takes the
        place of the one of the sources, and of one put before.
        """
        return await upload(request, title_id, kind, True)

    @routes.add("POST", address + "/images/screenshots", "sheets.write", Sheet, upload=True, keeps=BOTH)
    async def add_screenshot(request: Request, title_id: str) -> Sheet:
        """Adds a screenshot to a game.

        The body is the image itself, as for an icon. Those put by hand take the place of the sources', eight at most;
        the same image sent twice is one.
        """
        return await upload(request, title_id, "screenshots", False)

    @routes.add("DELETE", address + "/images/{kind}", "sheets.write", Sheet, keeps=BOTH)
    def revert_images(request: Request, title_id: str, kind: Literal["icon", "banner", "screenshots"]) -> Sheet:
        """Removes the images of one kind put by hand: those of the sources come back."""
        return write(request, game(request, title_id)[0].title_id, drop=(kind,))

    @routes.add("DELETE", address + "/images/screenshots/{file}", "sheets.write", Sheet, keeps=BOTH)
    def remove_screenshot(request: Request, title_id: str, file: str) -> Sheet:
        """Removes one screenshot put by hand."""
        ident = game(request, title_id)[0].title_id
        if file not in {k.file for k in runtime.sheet_edits.images(ident).get("screenshots", ())}:
            raise not_found("No such screenshot.")
        return write(request, ident, drop=(file,))
