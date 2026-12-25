# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The bridge's own API, under ``/api/bridge/v1``: for a script or another tool, beside the Lantern protocol of the
consoles, which stays under ``/api/lantern``.

- ``rights.py``: what a token may be allowed to do, and what a member's token may be allowed at most;
- ``tokens.py``: the tokens, kept as hashes in ``api-tokens.sqlite3``;
- ``door.py``: who gets in. Every route goes through it and says which right it asks for;
- ``paging.py``: the pages of a list;
- ``live.py``: the events as they happen, in a stream;
- ``routes.py``: the application, its routes and its OpenAPI description.

``docs/api.md`` is the guide, ``docs/openapi.json`` the description as a file (``tools/openapi.py`` writes it).
"""

BASE = "/api/bridge/v1"
