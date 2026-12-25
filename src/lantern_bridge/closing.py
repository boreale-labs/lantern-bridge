# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What a closed bridge answers (`standby`): that it is closed, to everybody, and one page to its operators."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from fastapi import Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from lantern.server import ServerRequest
from lantern.server.fastapi import to_response
from lantern.server.http import ProblemError, problem_response

from lantern_bridge import twins

if TYPE_CHECKING:
    from lantern_bridge.admin import Admin
    from lantern_bridge.standby import Standby

PAGE = "/admin/standby"
#: What the pages say, by a sentence `admin` translates.
CLOSED = "closed"
#: Seconds after which a console asks again: another bridge should answer it by then.
AGAIN = "120"
#: What still opens: that page, and what it takes to get to it and to read it.
_OPEN = (
    PAGE,
    "/admin/static/",
    "/admin/sw.js",
    "/admin/login",
    "/admin/logout",
    "/admin/me",
    "/admin/lang",
    "/admin/theme",
    "/admin/live",
    "/admin/api/badges",
)


def _opens(path: str) -> bool:
    return any(path == one or path.startswith(one if one.endswith("/") else one + "/") for one in _OPEN)


def door(standby: Standby, pages: Callable[[], Admin]) -> Callable[[Any], Response | None]:
    """What answers a request in the place of the bridge while it is closed; None: the bridge itself does."""

    def answer(scope: Any) -> Response | None:
        if scope["type"] != "http" or standby.closed is None:
            return None
        path = str(scope["path"])
        if path in (twins.PATH, "/favicon.ico") or _opens(path):
            return None
        if path == "/healthz":  # it is well, and does what it should: nobody has to start it again
            return JSONResponse({"schema": 1, "status": "warn"})
        if path == "/admin" or path.startswith("/admin/"):
            return RedirectResponse(PAGE, status_code=303, headers={"Cache-Control": "no-store"})
        request = Request(scope)
        if "text/html" in request.headers.get("accept", ""):
            said = pages().refusal(request, 503, CLOSED)
        else:
            error = ProblemError(503, "unavailable", "Another server took the place of this one.")
            said = to_response(problem_response(ServerRequest(str(scope["method"]), path), error))
        said.headers["Retry-After"] = AGAIN
        return said

    return answer
