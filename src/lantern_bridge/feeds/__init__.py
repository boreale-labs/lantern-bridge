# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The feeds a person follows in a feed reader: what comes to the library, the answers to their requests, and, for an
operator, what needs attention.

- ``store.py``: the feeds, whose addresses are kept as hashes in ``feeds.sqlite3``;
- ``content.py``: what a feed holds, which is what the person's consoles show, or what the home page does;
- ``atom.py``: the document, in Atom 1.0 (RFC 4287);
- ``routes.py``: ``/feeds/<secret>.atom``.

They are made on the accounts' own pages (``account/pages.py``) and on the operators' (``admin/feeds.py``), and off
unless the settings turn them on.
"""
