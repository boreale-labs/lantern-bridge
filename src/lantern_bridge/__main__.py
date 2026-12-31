"""The command line: `lantern-bridge` or `python -m lantern_bridge`."""

from __future__ import annotations

import argparse
import contextlib
import os
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path

from lantern_bridge import SPEC_DRAFT, associations, build, package_facts
from lantern_bridge.config import ConfigError, load, load_or_create, rename_api_rights, save

_DEFAULT_CONFIG = Path(os.environ.get("LANTERN_BRIDGE_CONFIG", "config.toml"))
_CONFIG_HELP = "the configuration file, created with a new uid when absent (default: ./config.toml)"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lantern-bridge",
        description="Present a Tinfoil, Ownfoil, AeroFoil or RomM library, or plain folders, as a Lantern server.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {build.label()} (Lantern draft {SPEC_DRAFT})")
    commands = parser.add_subparsers(dest="command")
    serve = commands.add_parser("serve", help="run the server")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8080)
    serve.add_argument("--config", type=Path, default=_DEFAULT_CONFIG, help=_CONFIG_HELP)
    serve.add_argument("--json-logs", action="store_true", help="write the logs as JSON lines (for a container)")
    status = commands.add_parser("status", help="show the sources and the hashing progress")
    rehash = commands.add_parser("rehash", help="compute the hashes of a source (or of all) again")
    rehash.add_argument("source", nargs="?", help="a source id (default: all)")
    rehash.add_argument("--title", help="only the files of this title id (to test with one game)")
    invite = commands.add_parser("invite", help="print a code that pairs a new device")
    invite.add_argument("--user", default="family", help="the account the device joins (made if absent)")
    invite.add_argument("--devices", type=int, default=1, help="how many devices may use the code")
    invite.add_argument("--hours", type=int, default=24, help="how long the code is good for")
    invite.add_argument("--admin", action="store_true", help="give the account every scope, administration included")
    backup = commands.add_parser("backup", help="write a backup of the settings and the index (the bridge may run)")
    backup.add_argument("-o", "--output", type=Path, help="the file to write (default: lantern-bridge-backup.zip)")
    backup.add_argument(
        "--complete", action="store_true", help="the accounts and the pairings too, sealed for the recovery key"
    )
    restore = commands.add_parser("restore", help="restore a backup (stop the bridge first)")
    restore.add_argument("file", type=Path, nargs="?", help="the copy; not needed with --from")
    restore.add_argument(
        "--from",
        dest="away",
        metavar="ADDRESS",
        help="fetch the newest copy sent off the old machine: the folder's address, as in Settings > Backup "
        "(its password is asked for, or read from LANTERN_BRIDGE_REMOTE_SECRET)",
    )
    restore.add_argument("--kind", choices=("s3", "webdav", "sftp"), help="with --from (guessed for sftp://)")
    restore.add_argument("--user", default="", help="with --from: the user (S3: the access key id)")
    restore.add_argument("--region", default="us-east-1", help="with --from, for S3")
    restore.add_argument("--private-key-file", type=Path, help="with --from, for SFTP: a key instead of a password")
    restore.add_argument("--bridge", help="with --from: which bridge, when the folder holds the copies of several")
    restore.add_argument(
        "--key-file", type=Path, help="the recovery key of a complete copy, in a file (asked for when not given)"
    )
    restore.add_argument(
        "--check", action="store_true", help="only try: restore a complete copy in a scratch folder, change nothing"
    )
    restore.add_argument(
        "--as-it-was",
        action="store_true",
        help="keep the accesses of the copy, even when newer ones (lantern-bridge-access.age) are beside it",
    )
    restore.add_argument(
        "--anyway", action="store_true", help="restore even when the bridge of this copy still answers somewhere"
    )
    recovery = commands.add_parser(
        "recovery-key", help="make the key of the complete copies (accounts and pairings included), shown once"
    )
    recovery.add_argument("--replace", action="store_true", help="make a new one, when there is one already")
    aero_key = commands.add_parser(
        "aerofoil-key",
        help="make the key pair for an AeroFoil whose index is encrypted for the bridge (see docs/sources.md)",
    )
    aero_key.add_argument(
        "-o", "--output", type=Path, default=Path("aerofoil-index.pem"), help="the private key to write"
    )
    inspect = commands.add_parser(
        "inspect", help="list what a game package (NSP, NSZ, XCI, XCZ, cut in parts or not) says of itself, no key"
    )
    inspect.add_argument("file", type=Path, help="the package (the first part of a cut one)")
    inspect.add_argument("--json", action="store_true", help="print the facts as JSON")
    for command in (status, rehash, invite, backup, restore, recovery):
        command.add_argument("--config", type=Path, default=_DEFAULT_CONFIG, help=_CONFIG_HELP)
    from lantern_bridge import cli_accounts, cli_inbox, cli_maintenance, cli_mirror, cli_tokens

    cli_accounts.add_parsers(commands, _DEFAULT_CONFIG, _CONFIG_HELP)
    cli_tokens.add_parsers(commands, _DEFAULT_CONFIG, _CONFIG_HELP)
    cli_maintenance.add_parsers(commands, _DEFAULT_CONFIG, _CONFIG_HELP)
    cli_mirror.add_parser(commands)
    cli_inbox.add_parsers(commands, _DEFAULT_CONFIG, _CONFIG_HELP)
    return parser


def _inspect(args: argparse.Namespace) -> int:
    from lantern.server.file_index import SqliteIndex

    from lantern_bridge.config import load

    state = args.config.resolve().parent
    index_file = state / "index.sqlite3"
    try:
        config = load(args.config)
    except ConfigError as error:
        print(f"lantern-bridge: {error}", file=sys.stderr)
        return 1
    if not index_file.exists():
        print("No index yet: start the server first.", file=sys.stderr)
        return 1
    with SqliteIndex(index_file) as index:
        if args.command == "rehash":
            known = {source.id for source in config.sources}
            if args.source is not None and args.source not in known:
                print(
                    f"lantern-bridge: no source {args.source!r} (known: {', '.join(sorted(known)) or 'none'})",
                    file=sys.stderr,
                )
                return 1
            if args.title:
                from lantern_bridge.config import FolderSource
                from lantern_bridge.rows import identify_row

                package_facts.STORE = package_facts.Store(state / "packages.sqlite3")
                associations.STORE = associations.Store(state / "associations.json")

                wanted = args.title.upper()
                folders = {s.id: s.path for s in config.sources if isinstance(s, FolderSource)}
                files = [
                    (row.source, row.path)
                    for row in index.rows(args.source)
                    if (
                        identity := identify_row(
                            folders.get(row.source), row.path, row.size, row.mtime_ns, shop=row.source
                        )
                    )
                    is not None
                    and identity.title_id == wanted
                ]
                if not files:
                    print(f"lantern-bridge: no file of the title {wanted} in the index", file=sys.stderr)
                    return 1
                print(f"{index.rehash_files(files)} hashes of {wanted} forgotten; the server computes them again.")
                return 0
            print(f"{index.rehash(args.source)} hashes forgotten; the server computes them again.")
            return 0
        counts = index.counts_by_source()
        for source in config.sources:
            c = counts.get(source.id, {"hashed": 0, "pending": 0})
            print(f"{source.id}\t{source.location}\t{c['hashed']} hashed\t{c['pending']} pending")
        if not config.sources:
            print("No source configured.")
    return 0


def _note_restore(state: Path, names: list[str]) -> None:
    """Puts the restoration in the journal (the restored one, when the archive held it)."""
    from lantern_bridge.history import History

    history = History(state / "activity.sqlite3")
    history.event("restored", detail=", ".join(names))
    history.close()


def _backup(args: argparse.Namespace) -> int:
    from lantern_bridge import backup, complete

    config = args.config.resolve()
    try:
        if args.command == "backup":
            if args.complete:
                return _complete_copy(args, config)
            out = (args.output or Path("lantern-bridge-backup.zip")).resolve()
            names = backup.make(config.parent, config, out)
            print(f"{out}: {', '.join(names)}")
        elif args.away:
            return _restore_from(args, config)
        elif args.file is None:
            print("lantern-bridge: give the copy to restore, or --from and its address", file=sys.stderr)
            return 2
        elif complete.sealed(args.file):
            return _restore_complete(args, config)
        elif args.check:
            print(f"{args.file} can be restored: {', '.join(backup.verify(args.file))}")
        else:
            names = backup.restore(args.file, config.parent, config)
            _note_restore(config.parent, names)
            print(f"restored {', '.join(names)}; what was replaced is kept beside it as .before-restore")
    except (backup.BackupError, ConfigError, OSError) as error:
        print(f"lantern-bridge: {error}", file=sys.stderr)
        return 1
    return 0


def _recovery_key(args: argparse.Namespace) -> int:
    from lantern_bridge import age

    path = args.config.resolve()
    try:
        config = load(path)
        if config.backup.key is not None and not args.replace:
            print("lantern-bridge: there is a recovery key already; --replace makes another", file=sys.stderr)
            return 1
        private = age.new_key()
        config.backup.key = age.public_of(private)
        config.backup.enabled = True
        save(path, config)
    except (ConfigError, OSError) as error:
        print(f"lantern-bridge: {error}", file=sys.stderr)
        return 1
    print("The recovery key of your complete copies. It is shown once, and the bridge does not keep it:\n")
    print(private)
    print(
        "\nPut it away from this machine, in a password manager for instance. Without it, nobody can read the copies."
    )
    if args.replace:
        print("The copies made before still take the key they had.")
    return 0


def _complete_copy(args: argparse.Namespace, config: Path) -> int:
    from lantern_bridge import complete

    plan = load(config).backup
    if plan.key is None:
        print("lantern-bridge: there is no recovery key yet: lantern-bridge recovery-key makes one", file=sys.stderr)
        return 1
    out = (args.output or Path("lantern-bridge-backup.age")).resolve()
    opens = complete.make(config.parent, config, out, plan.key, app_backups=plan.app_backups)
    holds = complete.check(out, config.parent, file_key=opens).copy.holds
    print(f"{out}: {_held(holds)}")
    return 0


def _held(holds: Mapping[str, int]) -> str:
    said = (("accounts", "accounts"), ("consoles", "paired consoles"), ("messages", "messages"))
    return ", ".join(f"{holds.get(key, 0)} {words}" for key, words in said)


def _recovery_key_typed(file: Path | None) -> str:
    """The key of the copies: from a file, from what is piped in, or asked for without showing it."""
    from getpass import getpass

    from lantern_bridge import age

    if file is not None:
        return age.private_in(file.read_text(encoding="utf-8"))
    return age.private_in(getpass("Recovery key: ") if sys.stdin.isatty() else sys.stdin.read())


def _restore_from(args: argparse.Namespace, config: Path) -> int:
    """Fetches the newest copy of a folder off the old machine, then restores it as any other."""
    import tempfile
    from contextlib import closing
    from getpass import getpass

    from lantern_bridge import backup, offsite, remote
    from lantern_bridge.admin import offsite_page

    kind = args.kind or ("sftp" if args.away.startswith("sftp://") else None)
    if kind is None:
        print("lantern-bridge: say what is there with --kind s3 or --kind webdav", file=sys.stderr)
        return 2
    try:
        url = remote.checked_url(kind, args.away)
    except ValueError:
        print("lantern-bridge: that is not the address of a folder", file=sys.stderr)
        return 2
    private_key = args.private_key_file.read_text(encoding="utf-8") if args.private_key_file else ""
    secret = os.environ.get("LANTERN_BRIDGE_REMOTE_SECRET")
    if secret is None:
        secret = getpass("Password or secret access key: ") if sys.stdin.isatty() else ""
    pin = host_key = None
    agreed: tuple[str, ...] = ()
    config.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".copying-", dir=config.parent) as scratch:
        for _ in range(4):  # a certificate or a key, and the address, to agree to
            target = remote.Target(kind, url, args.user, secret, private_key, args.region, pin, host_key, agreed)
            try:
                with closing(remote.open_store(target)) as store:
                    fetched = offsite.fetch(store, Path(scratch), args.bridge)
                break
            except remote.StoreError as error:
                if error.why == "several_bridges":
                    raise backup.BackupError(
                        f"the folder holds the copies of several bridges: say which with --bridge "
                        f"{' or '.join(error.seen)}"
                    ) from None
                said = offsite_page.reason(error.why)
                if not error.seen or not sys.stdin.isatty():
                    raise backup.BackupError(said) from None
                print(said)
                print(*error.seen, sep="\n")
                if input("Trust it? [y/N] ").strip().lower() not in ("y", "yes"):
                    return 1
                if error.why == "certificate":
                    pin = error.seen[0]
                elif error.why.startswith("host_key"):
                    host_key = error.seen[0]
                else:
                    agreed = error.seen
        else:
            raise backup.BackupError("the folder could not be read")
        args.file = fetched.copy
        print(f"fetched the newest copy{' and the accesses' if fetched.access else ''}")
        return _restore_complete(args, config)


def _restore_complete(args: argparse.Namespace, config: Path) -> int:
    from lantern_bridge import age, backup, complete, twins

    def day(moment: float) -> str:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(moment))

    try:
        private = _recovery_key_typed(args.key_file)
    except (age.AgeError, UnicodeDecodeError) as error:
        raise backup.BackupError(f"the recovery key: {error}") from error
    if args.check:
        copy = complete.check(args.file, config.parent, private).copy
        print(f"{args.file} can be restored: {_held(copy.holds)}, of {day(copy.created)}")
        return 0
    copy, settings = complete.settings_in(args.file, private)
    if not args.anyway and (twin := twins.look(settings)) is not None:
        print(
            f"lantern-bridge: the bridge of this copy still answers at {twin.address}. Stop it first: two bridges "
            "cannot live with one identity. --anyway restores all the same.",
            file=sys.stderr,
        )
        return 1
    done = complete.restore(args.file, config.parent, config, private, as_it_was=args.as_it_was)
    _note_restore(config.parent, [args.file.name])
    print(f"restored {_held(done.copy.holds)}, of {day(done.copy.created)}")
    if done.access is not None:
        print(f"Who may come in is as it was on {day(done.access)}, the newest known.")
        if done.gone:
            print(f"{done.gone} account(s) deleted since the copy were erased from it.")
    else:
        print(f"Who may come in is as it was on {day(done.copy.created)}. What was taken back since then is not known:")
        print("look at the accounts, the consoles and the API tokens. The open invitations were closed.")
    if done.dropped:
        print(f"{done.dropped} e-mail(s), notice(s) or call(s) waited to leave: they may have left, and do not again.")
    print("What was replaced is kept beside it as .before-restore. Never start the old bridge again.")
    return 0


def _invite(args: argparse.Namespace) -> int:
    from datetime import UTC, datetime, timedelta

    from lantern.server import SqliteAccounts
    from lantern.server.accounts import SCOPES, utc

    from lantern_bridge.admin.presets import PRESETS

    if args.devices < 1 or args.hours < 1:
        print("lantern-bridge: --devices and --hours are at least 1", file=sys.stderr)
        return 1
    accounts_file = args.config.resolve().parent / "accounts.sqlite3"
    scopes = SCOPES if args.admin else PRESETS["full"]
    with SqliteAccounts(accounts_file) as accounts:
        user = accounts.user(args.user) or accounts.create_user(args.user, scopes)
        expires = utc(datetime.now(UTC) + timedelta(hours=args.hours))
        invitation = accounts.create_invitation(user.name, scopes, expires, args.devices)
    print(
        f"Pairing code for {user.name}: {invitation.code} (good until {invitation.expires}, {args.devices} device(s))"
    )
    return 0


def _aerofoil_key(args: argparse.Namespace) -> int:
    from lantern_bridge.sources import shopkey

    private, public = shopkey.generate()
    try:
        shopkey.write_private(args.output, private)
    except FileExistsError:
        print(f"lantern-bridge: {args.output} exists; it is not overwritten", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"lantern-bridge: {args.output} cannot be written ({error.strerror})", file=sys.stderr)
        return 1
    print(f"The private key is in {args.output} (readable by you only): keep it, and out of any backup you share.")
    print("Put this public key in AeroFoil, under Settings > Shop > Public key, with encryption on:\n")
    print(public.decode())
    print(f'\nThen give the source `index_key_file = "{args.output}"` in the configuration.')
    print("Tinfoil can no longer read that AeroFoil: the key is one for the whole shop.")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "aerofoil-key":
        return _aerofoil_key(args)
    if args.command in {"status", "rehash"}:
        return _inspect(args)
    if args.command == "inspect":
        from lantern_bridge import cli_inspect

        return cli_inspect.run(args)
    if args.command == "invite":
        return _invite(args)
    if args.command == "recovery-key":
        return _recovery_key(args)
    if args.command in {"backup", "restore"}:
        return _backup(args)
    if args.command in {"account", "device"}:
        from lantern_bridge import cli_accounts

        return cli_accounts.run(args)
    if args.command == "token":
        from lantern_bridge import cli_tokens

        return cli_tokens.run(args)
    if args.command == "maintenance":
        from lantern_bridge import cli_maintenance

        return cli_maintenance.run(args)
    if args.command == "inbox":
        from lantern_bridge import cli_inbox

        return cli_inbox.run(args)
    if args.command == "mirror":
        from lantern_bridge import cli_mirror

        return cli_mirror.run(args)
    if args.command != "serve":
        build_parser().print_help()
        return 0
    return _serve(args)


def _serve(args: argparse.Namespace) -> int:
    """Runs the bridge until it is stopped. It starts again by itself, in the same process, when it closes for another
    one or takes its place back (`standby`): what it then puts in place is moved while nothing is open."""
    import threading

    import uvicorn

    from lantern_bridge import nearby, plain_door
    from lantern_bridge.app import make_app
    from lantern_bridge.dated import Dated
    from lantern_bridge.heap import keep_heap_small

    keep_heap_small()  # before the threads that send the files
    running: list[uvicorn.Server] = []

    def stop() -> None:
        if running:
            running[-1].should_exit = True

    def follow() -> None:
        """A bridge another one started ends with it, however that one ends."""
        while sys.stdin.buffer.read(1):
            pass
        ended.set()
        stop()

    ended = threading.Event()
    if nearby.HOST is not None:
        threading.Thread(target=follow, name="lantern-bridge-host", daemon=True).start()
    while True:
        try:
            config = load_or_create(args.config)
            with contextlib.suppress(OSError):  # a read-only file still reads right
                rename_api_rights(args.config)  # to remove after the first release
        except ConfigError as error:
            print(f"lantern-bridge: {error}", file=sys.stderr)
            return 1
        app = make_app(
            config,
            args.config.resolve().parent,
            json_logs=args.json_logs,
            config_path=args.config.resolve(),
            port=args.port,
            host=args.host,
        )
        standby = app.state.standby
        # A page or a script that follows what happens never ends by itself. Under the ten seconds Docker gives, for
        # the stores to be closed properly.
        patience = 7 if nearby.HOST is None else 2
        served = uvicorn.Config(
            plain_door.served(Dated(app)),
            host=args.host,
            port=args.port,
            timeout_graceful_shutdown=patience,
            date_header=False,
            proxy_headers=False,
        )
        server = uvicorn.Server(served)
        running[:] = [server]
        standby.restart = stop
        if ended.is_set():
            return 0
        try:
            server.run()
        except KeyboardInterrupt:
            return 0
        if not server.started:
            return 3  # as uvicorn's own command does
        if not standby.again or ended.is_set():
            return 0
        standby.settle()


if __name__ == "__main__":
    raise SystemExit(main())
