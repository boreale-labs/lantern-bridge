"""A bridge for the browser tests: fake titles, an administrator already made, no network (no Atlas).

python tests/browser/serve.py PORT   (prints "ready" once the library is indexed)
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import uvicorn
from lantern.uid import new_uid

from lantern_bridge import compress
from lantern_bridge.admin import presets
from lantern_bridge.app import make_app
from lantern_bridge.config import Config, FolderSource

PASSWORD = "correct horse battery staple"
TITLES = {"Aurora Quest": "0100AAAA00000000", "Night Harbor": "0100BBBB00000000", "Kite Race": "0100CCCC00000000"}


def build(root: Path):  # type: ignore[no-untyped-def]
    games = root / "games"
    games.mkdir(parents=True)
    for name, title_id in TITLES.items():
        (games / f"{name} [{title_id}][v0].nsp").write_bytes(name.encode() * 64)
    # A folder open to changes, the keys, and a stand-in for nsz that makes nothing: Convert… is on the page and a
    # conversion fails at once (which lights a dot in the menu).
    (root / "state").mkdir()
    (root / "state" / "prod.keys").write_text("master_key_00 = 00\n")
    tool = root / "nsz.py"
    tool.write_text("import sys\nsys.exit(0)\n")
    compress.find_tool = lambda: str(tool)
    config = Config(
        uid=new_uid(),
        name="Browser tests",
        atlas=False,
        tls_spki="3f9a1c07b2e455d0" + "ab" * 24,
        sources=[FolderSource("games", games, writable=True)],
    )
    app = make_app(config, root / "state", run=False)
    store = app.state.admin
    assert store.create(store.setup_code() or "", "boss", PASSWORD) is None
    app.state.runtime.cycle(batch=50)
    for name in ("noah", "mia"):  # one for each width of the accounts' own pages
        app.state.accounts.create_user(name, presets.PRESETS["full"])
    share(app)
    return app


def share(app) -> None:  # type: ignore[no-untyped-def]
    """One console of noah's says what it is, and agreed to be seen, counted and chosen for messages."""
    accounts = app.state.accounts
    accounts.issue("noah", "Living room", accounts.user("noah").scopes)
    (held,) = accounts.devices("noah")
    document = {
        "schema": 1,
        "consent": new_uid(),
        "uses": ["view", "statistics", "messages"],
        "refused": ["apps", "homebrew", "play"],
        "app": {"name": "Tidewatch", "version": "1.4.2"},
        "system": {"model": "switch", "version": "23.0.1"},
    }
    app.state.admin_pages.lantern.telemetry.put(
        "noah",
        "browser-0123456789012",
        "org.example.tidewatch",
        document,
        platform="switch",
        device="Living room",
        device_id=held.id,
    )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        application = build(Path(directory))
        print("ready", flush=True)
        uvicorn.run(application, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
