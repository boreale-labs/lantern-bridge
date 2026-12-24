# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""A mail server for the tests: it takes the messages on this machine and sends none anywhere."""

from __future__ import annotations

import base64
import contextlib
import email
import email.policy
import socketserver
import ssl
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from email.message import EmailMessage


@dataclass
class Catcher:
    port: int = 0
    user: str = ""
    password: str = ""
    tls: ssl.SSLContext | None = None
    #: What it answers to a command instead of taking it, once per entry: {"RCPT": ["550 no"]}; "drop" hangs up.
    says: dict[str, list[str]] = field(default_factory=dict)
    raw: list[bytes] = field(default_factory=list)
    to: list[str] = field(default_factory=list)
    encrypted: list[bool] = field(default_factory=list)

    @property
    def messages(self) -> list[EmailMessage]:
        found = [email.message_from_bytes(one, policy=email.policy.default) for one in self.raw]
        return [one for one in found if isinstance(one, EmailMessage)]


class _Session(socketserver.StreamRequestHandler):
    timeout = 10
    catcher: Catcher

    def say(self, line: str) -> None:
        self.wfile.write(line.encode() + b"\r\n")

    def handle(self) -> None:
        with contextlib.suppress(OSError, ssl.SSLError):
            self.talk()

    def talk(self) -> None:
        catcher, safe = self.catcher, False
        self.say("220 catcher")
        while line := self.rfile.readline():
            command, _, rest = line.decode().strip().partition(" ")
            command = command.upper()
            if planned := catcher.says.get(command):
                answer = planned.pop(0)
                if answer == "drop":
                    return
                self.say(answer)
            elif command == "EHLO":
                offers = ["catcher", *(["STARTTLS"] if catcher.tls and not safe else [])]
                offers += ["AUTH PLAIN"] if catcher.user else []
                for n, offer in enumerate(offers):
                    self.say(f"250{' ' if n == len(offers) - 1 else '-'}{offer}")
            elif command == "STARTTLS" and catcher.tls is not None:
                self.say("220 go")
                self.request = catcher.tls.wrap_socket(self.request, server_side=True)
                self.rfile, self.wfile, safe = self.request.makefile("rb"), self.request.makefile("wb", 0), True
            elif command == "AUTH":
                _, user, password = base64.b64decode(rest.split()[1]).decode().split("\0")
                right = (user, password) == (catcher.user, catcher.password)
                self.say("235 welcome" if right else "535 no")
            elif command == "RCPT":
                catcher.to.append(rest)
                self.say("250 ok")
            elif command == "DATA":
                self.say("354 go on")
                body = b""
                while (row := self.rfile.readline()) not in (b".\r\n", b""):
                    body += row[1:] if row.startswith(b".") else row
                if (planned := catcher.says.get("END")) and planned.pop(0) == "drop":
                    return
                catcher.raw.append(body)
                catcher.encrypted.append(safe)
                self.say("250 taken")
            elif command == "QUIT":
                self.say("221 bye")
                return
            else:
                self.say("250 ok")


@contextlib.contextmanager
def catching(**how: object) -> Iterator[Catcher]:
    catcher = Catcher(**how)  # type: ignore[arg-type]
    session = type("Session", (_Session,), {"catcher": catcher})
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), session) as server:
        server.daemon_threads = True
        catcher.port = server.server_address[1]
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        try:
            yield catcher
        finally:
            server.shutdown()
