# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""What the two HTTPS stores share: a call to the address that was judged, and what its failures are called."""

from __future__ import annotations

import logging
import ssl
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterable, Iterator, Mapping
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

from lantern_bridge.remote import CHUNK, Resolve, Stamp, StoreError, Target, judged
from lantern_bridge.sources.certificates import Door, Guard

#: The most a listing or another answer in XML may weigh.
MAX_ANSWER = 8 << 20
TIMEOUT = httpx.Timeout(60.0, connect=10.0)
#: Seconds a name's addresses are kept before it is asked again.
AGAIN = 600.0


class Calls:
    def __init__(self, target: Target, resolve: Resolve) -> None:
        # httpx says the address of every request at INFO
        for name in ("httpx", "httpcore"):
            logging.getLogger(name).setLevel(logging.WARNING)
        self.target, self.resolve = target, resolve
        self.base = httpx.URL(target.url)
        self.host = self.base.raw_host.decode("ascii")
        self.https = self.base.scheme == "https"
        self.port = self.base.port or (443 if self.https else 80)
        if target.door is not None:
            self.guard, self._key = target.door.guard, target.door.key
        else:
            self.guard, self._key = Guard(), ("offsite", self.host, self.port)
        verify = (target.door or Door(self.guard, self._key, target.pin)) if self.https else True
        self.client = httpx.Client(verify=verify, timeout=TIMEOUT, follow_redirects=False, trust_env=False)
        self._addresses: tuple[str, ...] = ()
        self._judged = 0.0

    def close(self) -> None:
        self.client.close()

    def send(
        self,
        method: str,
        raw_path: bytes,
        headers: Mapping[str, str],
        content: bytes | Callable[[], Iterable[bytes]] | None = None,
    ) -> httpx.Response:
        """The answer, its body not read yet: the caller reads it or closes it. `content` as a function is asked again
        for each address that is tried."""
        addresses = self._addresses
        if not addresses or time.monotonic() - self._judged > AGAIN:  # a name may lead elsewhere tomorrow
            addresses = judged(self.target, self.host, self.port, encrypted=self.https, resolve=self.resolve)
            self._addresses, self._judged = addresses, time.monotonic()
        why = "connect"
        for address in addresses:
            url = self.base.copy_with(host=address, raw_path=raw_path)  # the address that was judged
            request = self.client.build_request(
                method,
                url,
                headers={**headers, "Host": self.base.netloc.decode("ascii")},
                content=content() if callable(content) else content,
                extensions={"sni_hostname": self.host},
            )
            try:
                reply = self.client.send(request, stream=True)
            except (httpx.ConnectError, httpx.ConnectTimeout) as error:
                if (seen := self.guard.seen(self._key)) is not None:
                    raise StoreError("certificate", seen.reason, seen=(seen.spki,)) from None
                why = "timeout" if isinstance(error, httpx.TimeoutException) else "connect"
                if isinstance(_cause(error), ssl.SSLError):
                    why = "tls"
                continue  # nothing was sent: the next address of the name
            except httpx.TimeoutException:
                raise StoreError("timeout") from None
            except httpx.HTTPError as error:
                raise StoreError("protocol", type(error).__name__) from None
            if reply.status_code in (401, 403):
                reply.close()
                raise StoreError("refused", str(reply.status_code))
            if 300 <= reply.status_code < 400:
                reply.close()
                raise StoreError("redirect", str(reply.status_code))
            if reply.status_code in (429, 503):
                reply.close()
                after = reply.headers.get("retry-after", "")
                raise StoreError("later", after if after.isdigit() else "")
            return reply
        self._addresses = ()  # the name is asked again next time
        raise StoreError(why)

    def body(self, reply: httpx.Response) -> bytes:
        """A whole answer, as long as it stays within `MAX_ANSWER`."""
        found = bytearray()
        for chunk in pieces(reply):
            found += chunk
            if len(found) > MAX_ANSWER:
                reply.close()
                raise StoreError("protocol", "an answer too large")
        return bytes(found)


def _cause(error: BaseException) -> BaseException | None:
    seen: BaseException | None = error
    for _ in range(5):
        if seen is None or isinstance(seen, ssl.SSLError):
            break
        seen = seen.__cause__ or seen.__context__
    return seen


def pieces(reply: httpx.Response) -> Iterator[bytes]:
    try:
        yield from reply.iter_bytes(CHUNK)
    except httpx.TimeoutException:
        raise StoreError("timeout") from None
    except httpx.HTTPError as error:
        raise StoreError("protocol", type(error).__name__) from None
    finally:
        reply.close()


def failed(reply: httpx.Response) -> StoreError:
    """The error of an answer that is not the one hoped for."""
    reply.close()
    why = {404: "not_found", 507: "full", 413: "too_large"}.get(reply.status_code, "status")
    return StoreError(why, str(reply.status_code))


def xml(body: bytes) -> ET.Element:
    if b"<!DOCTYPE" in body or b"<!ENTITY" in body:
        raise StoreError("protocol", "an answer with a document type")
    try:
        return ET.fromstring(body)  # noqa: S314 (no document type: no entity to expand)
    except ET.ParseError:
        raise StoreError("protocol", "an answer that is not XML") from None


def file_part(path: Path, start: int, length: int, stop: Callable[[], bool]) -> Iterator[bytes]:
    with path.open("rb") as file:
        file.seek(start)
        left = length
        while left > 0:
            if stop():
                raise StoreError("stopped")
            chunk = file.read(min(CHUNK, left))
            if not chunk:
                raise StoreError("local", "the file got shorter while it was sent")
            left -= len(chunk)
            yield chunk


def seconds(date: str) -> int:
    """A date of HTTP as whole seconds; 0 when it is none."""
    try:
        return int(parsedate_to_datetime(date).timestamp())
    except (TypeError, ValueError, OverflowError):
        return 0


def the_part(reply: httpx.Response, start: int, ranged: bool, stamp: Stamp | None) -> None:
    """Looks at the answer to a read before its first byte: the part asked for, of the version asked for."""
    if reply.status_code in (412, 416) and stamp is not None:
        reply.close()
        raise StoreError("changed")
    if reply.status_code != (206 if ranged else 200):
        raise failed(reply)
    whole = reply.headers.get("content-length", "")
    if ranged:
        span, _, whole = reply.headers.get("content-range", "").removeprefix("bytes ").partition("/")
        first = span.partition("-")[0]
        if first.isdigit() and int(first) != start:
            reply.close()
            raise StoreError("protocol", "another part than the one asked for")
    if stamp is None:
        return
    modified = seconds(reply.headers.get("last-modified", ""))
    if (whole.isdigit() and int(whole) != stamp.size) or (
        modified and stamp.modified and abs(modified - stamp.modified) > 1
    ):
        reply.close()
        raise StoreError("changed")


def byte_range(start: int, length: int | None) -> dict[str, str]:
    if not start and length is None:
        return {}
    end = "" if length is None else str(start + length - 1)
    return {"Range": f"bytes={start}-{end}"}
