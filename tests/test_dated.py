# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""One `Date` for each answer: the one it has, or the one of now."""

from __future__ import annotations

import time
from email.utils import formatdate, parsedate_to_datetime

from fastapi.testclient import TestClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from lantern_bridge.dated import Dated

OLD = formatdate(1_700_000_000, usegmt=True)


async def _answer(request: Request) -> Response:
    return Response(headers={"Date": OLD} if "old" in request.query_params else {})


def test_an_answer_has_one_date_and_keeps_its_own() -> None:
    with TestClient(Dated(Starlette(routes=[Route("/", _answer)]))) as client:  # the lifespan goes through too
        assert client.get("/?old").headers.get_list("date") == [OLD]
        (now,) = client.get("/").headers.get_list("date")
    assert abs(parsedate_to_datetime(now).timestamp() - time.time()) < 5
