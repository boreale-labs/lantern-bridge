# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The registry of the services: its tree, its switches, and that every page is a service's or the core's."""

from __future__ import annotations

from dataclasses import replace

from lantern.uid import new_uid

from lantern_bridge import services as registry
from lantern_bridge.account import places
from lantern_bridge.admin import nav
from lantern_bridge.config import Config, parse_app_backups, parse_saves

#: The pages that no service owns: they stay whatever is turned off.
CORE = {
    *("overview", "sources", "tasks", "accounts", "pairings", "invitations", "devices", "activity", "traffic"),
    *("network", "status", "maintenance", "diagnostic", "logs", "developer"),
    *("home", "me", "notifications", "security", "privacy"),
}


def _config() -> Config:
    return Config(uid=new_uid(), name="Test shelf")


def test_the_tree_has_two_levels_and_no_key_twice() -> None:
    keys = [service.key for service in registry.SERVICES]
    assert len(keys) == len(set(keys))
    for service in registry.SERVICES:
        if service.parent:
            assert not registry.BY_KEY[service.parent].parent, service.key
        assert set(service.needs) <= set(keys), service.key


def test_every_page_of_the_menus_is_one_services_or_the_cores() -> None:
    def keep(text: str, **_: object) -> str:
        return text

    admin = nav.build("owner", True, keep)
    own = places.build({p for s in registry.SERVICES for p in s.pages} | {"activity", "status"}, keep)
    shown = {tab.key for entry in admin.entries for tab in entry.tabs if not tab.key.startswith("config")}
    shown |= {tab.key for place in own.all for tab in place.tabs} | {tab.key for tab in own.mine}
    owned = [page for service in registry.SERVICES for page in service.pages]
    assert not set(owned) & CORE
    # a page belongs to one service; the bridges' one is also where the companion consoles are set
    assert [page for page in set(owned) if owned.count(page) > 1] == ["bridges"]
    assert shown - CORE == set(owned)


def test_a_new_bridge_keeps_what_it_had() -> None:
    config = _config()
    assert [s.key for s in registry.LEVELLED] == ["app_backups", "saves", "play_time"]
    assert [s.key for s in registry.CONSENTED] == ["app_backups", "saves", "play_time", "messages", "telemetry"]
    assert all(registry.on(config, s.key) for s in registry.CONSENTED if s.key != "play_time")
    assert not registry.on(config, "play_time")  # new: the owner turns it on
    assert registry.levels(config) == {"saves": "optional", "app_backups": "optional", "play_time": "optional"}


def test_a_switch_of_the_settings_turns_its_service_and_what_needs_it_off() -> None:
    config = _config()
    config.saves = parse_saves({"enabled": False})
    config.app_backups = parse_app_backups({"level": "required"})
    config.telemetry = replace(config.telemetry, enabled=False)
    off = {s.key for s in registry.SERVICES if not registry.on(config, s.key)}
    assert {"saves", "telemetry", "history", "rankings"} <= off
    assert "app_backups" not in off and "backups" not in off and "sharing" not in off
    assert config.telemetry.history and config.telemetry.rankings  # kept for when it comes back
