# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The maintenance of the bridge through the API (`lantern_bridge.maintenance`): what Home Assistant or a script that
moves the games needs. The API never closes during one, so the token that began it can end it. None is open to a
member's token."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Literal

from fastapi import Request
from lantern.server.http import ProblemError, bad_request
from pydantic import Field

from lantern_bridge.api.reading import moment
from lantern_bridge.api.routes import Asked, Document, Routes, stamp
from lantern_bridge.api.writing import actor_of
from lantern_bridge.maintenance import (
    FURTHEST,
    GRACE,
    MOST_GRACE,
    WARN,
    WIDEST,
    Keeper,
    MaintenanceError,
    MaintenanceOff,
)

if TYPE_CHECKING:
    from lantern_bridge.runtime import Runtime


class Maintenance(Document):
    """The maintenance that is planned or under way."""

    state: Literal["none", "planned", "active"]
    start: str | None = Field(
        default=None, description="When it starts or started. Absent, as all the rest, with none."
    )
    end: str | None = Field(default=None, description="When it should be over, as the consoles are told.")
    resume: bool | None = Field(default=None, description="Whether it is over at `end` by itself.")
    over: str | None = Field(
        default=None, description="When it ends in any case: at `end`, or a day after `end` or `start`."
    )
    grace_minutes: int | None = Field(
        default=None, description="How long after the start the downloads begun before go on for."
    )
    text: str | dict[str, str] | None = Field(
        default=None, description="What the consoles show: one text, or one for each language."
    )
    warn_minutes: int | None = Field(
        default=None,
        description="How long before the start the people who chose to hear of it are told. Absent: they are not.",
    )
    downloads: int = Field(description="Consoles that a file is being sent to now.")


class Plan(Asked):
    """A maintenance to plan, whole: what is left out takes its usual value, not the one of before."""

    start: str | None = Field(
        default=None, description="As `2026-12-28T21:00:00Z`. Absent: now, or as it was when it is under way."
    )
    end: str | None = Field(default=None, description="When it should be over: seven days after the start at most.")
    minutes: int | None = Field(
        default=None,
        ge=1,
        le=int(WIDEST // 60),
        description="Instead of `end`: how long it lasts, from its start, or from now when it is under way.",
    )
    resume: bool = Field(default=True, description="Whether it is over at `end` by itself.")
    grace_minutes: int = Field(default=GRACE // 60, ge=0, le=MOST_GRACE // 60)
    text: str | dict[str, str] | None = Field(
        default=None,
        description='A few words for the consoles, 512 bytes at most: one text, or one by language (`{"en": "…"}`).',
    )
    warn_minutes: int | None = Field(
        default=WARN // 60,
        ge=0,
        le=int(FURTHEST // 60),
        description="How long before the start the people who chose to hear of it are told; `null`: they are not.",
    )


@contextmanager
def _refusals() -> Iterator[None]:
    try:
        yield
    except MaintenanceError as error:
        raise bad_request(f"{error}.") from None
    except MaintenanceOff:
        raise ProblemError(503, "unavailable", "The file of the maintenances cannot be used.") from None
    except sqlite3.Error:
        raise ProblemError(500, "not_done", "The maintenance cannot be written.") from None


def add_routes(routes: Routes, runtime: Runtime, keeper: Keeper) -> None:
    """Every route of this file."""

    def shown() -> Maintenance:
        window = keeper.window
        downloads = runtime.network.downloading() if runtime.network is not None else 0
        if window is None:
            return Maintenance(state="none", downloads=downloads)
        return Maintenance(
            state="active" if keeper.active else "planned",
            start=stamp(window.start),
            end=stamp(window.end) if window.end is not None else None,
            resume=window.resume,
            over=stamp(window.over),
            grace_minutes=window.grace // 60,
            text=window.text,
            warn_minutes=window.warn // 60 if window.warn is not None else None,
            downloads=downloads,
        )

    @routes.add("GET", "/maintenance", "status.read", Maintenance)
    def get_maintenance() -> Maintenance:
        """The maintenance that is planned or under way.

        During one the consoles keep their library and wait; the pages and this API go on.
        """
        return shown()

    @routes.add("PUT", "/maintenance", "maintenance.write", Maintenance, heavy=True)
    def plan_maintenance(request: Request, asked: Plan) -> Maintenance:
        """Puts the bridge in maintenance, now or at an hour, or changes the maintenance there is.

        The downloads under way go on for `grace_minutes`, then wait. Without an end it is over after 24 hours.
        """
        if asked.end is not None and asked.minutes is not None:
            raise bad_request("Give end or minutes, not both.")
        with _refusals():
            keeper.plan(
                moment(asked.start, "start"),
                moment(asked.end, "end"),
                lasts=asked.minutes * 60 if asked.minutes is not None else None,
                resume=asked.resume,
                grace=asked.grace_minutes * 60,
                text=asked.text,
                warn=asked.warn_minutes * 60 if asked.warn_minutes is not None else None,
                by=actor_of(request),
            )
        return shown()

    @routes.add("DELETE", "/maintenance", "maintenance.write", Maintenance)
    def end_maintenance(request: Request) -> Maintenance:
        """Ends the maintenance, or calls off the one planned.

        The consoles come back by themselves within minutes. With none, nothing happens.
        """
        with _refusals():
            keeper.stop(actor_of(request))
        return shown()
