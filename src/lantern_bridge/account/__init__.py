# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The accounts' own pages, under ``/account``: a person signs in, sees their devices and what these did, approves a
new one for themselves, and signs out.

They answer wherever the library does (not on the local network only), so they share nothing with the administration
but its look: ``store`` keeps who may sign in and the sessions, ``diary`` what the devices did, ``pages`` the routes.
"""
