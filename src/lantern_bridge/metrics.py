# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The figures of the bridge in the Prometheus text format (https://prometheus.io/docs/instrumenting/exposition_formats/).

Only counters and gauges the pages already have: files hashed and waiting, sources up, requests and bytes
served, transfers in progress, health. No path, no address, no device name: a label is a source id or a
fixed word.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable
from typing import TYPE_CHECKING

from lantern_bridge import __version__, health
from lantern_bridge.network import ERRORS, STAGES, STATES, STEPS, Network, Times, step_end
from lantern_bridge.pacing import CAUSES

if TYPE_CHECKING:
    from lantern_bridge.runtime import Runtime


def _number(value: float) -> str:
    """Every digit: a counter of bytes rounded to six stands still for hours, then jumps."""
    return str(int(value)) if value == int(value) else repr(float(value))


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def render(runtime: Runtime) -> str:
    lines: list[str] = []

    def metric(name: str, kind: str, text: str, *samples: tuple[str, float]) -> None:
        lines.append(f"# HELP lantern_bridge_{name} {text}")
        lines.append(f"# TYPE lantern_bridge_{name} {kind}")
        lines.extend(f"lantern_bridge_{name}{labels} {_number(value)}" for labels, value in samples)

    index, stats, traffic = runtime.index, runtime.stats, runtime.traffic
    counts, by_source = index.counts(), index.counts_by_source()
    apps, titles = runtime.projection.served()
    metric("info", "gauge", "The version of the bridge.", (f'{{version="{_label(__version__)}"}}', 1))
    metric("uptime_seconds", "gauge", "Seconds since the process started.", ("", time.time() - stats.started))
    metric(
        "files",
        "gauge",
        "Files of the index by state.",
        ('{state="hashed"}', counts["hashed"]),
        ('{state="pending"}', counts["pending"]),
    )
    metric("pending_bytes", "gauge", "Bytes still to hash.", ("", index.pending_bytes()))
    metric("apps_served", "gauge", "Apps the library offers.", ("", apps))
    metric("titles_served", "gauge", "Titles the library offers.", ("", titles))
    metric("hashed_bytes_total", "counter", "Bytes hashed since the start.", ("", stats.hashed_bytes))
    metric("hashing_seconds_total", "counter", "Seconds spent hashing since the start.", ("", stats.hashing_seconds))
    sources = runtime.config.sources
    up = [
        (f'{{source="{_label(s.id)}"}}', 1.0 if (stats.sources.get(s.id) or _NONE).reachable else 0.0) for s in sources
    ]
    metric("source_up", "gauge", "1 when the last read of the source worked.", *up)
    metric(
        "source_degraded",
        "gauge",
        "1 when the source is slow or unstable without being down.",
        *[
            (f'{{source="{_label(s.id)}"}}', 1.0 if (stats.sources.get(s.id) or _NONE).degraded else 0.0)
            for s in sources
        ],
    )
    metric(
        "source_read_seconds",
        "gauge",
        "Seconds the last read of a shop took.",
        *[
            (f'{{source="{_label(s.id)}"}}', latency)
            for s in sources
            if (latency := (stats.sources.get(s.id) or _NONE).latency) is not None
        ],
    )
    metric(
        "source_files",
        "gauge",
        "Files of a source by state.",
        *[
            (f'{{source="{_label(s.id)}",state="{state}"}}', by_source.get(s.id, {}).get(state, 0))
            for s in sources
            for state in ("hashed", "pending")
        ],
    )
    if runtime.cache is not None:
        kept = runtime.cache.standing()
        metric("kept_games", "gauge", "Games of the shops kept here whole.", ("", kept.games))
        metric("kept_bytes", "gauge", "Bytes the games of the shops take here.", ("", kept.held))
        metric("kept_room_bytes", "gauge", "The most bytes they may take now.", ("", kept.room))
        metric("kept_sent_bytes_total", "counter", "Bytes of the shops' games sent since the start.", ("", kept.sent))
        metric("kept_read_bytes_total", "counter", "Bytes read at the shops for that.", ("", kept.read))
        metric("kept_dropped_total", "counter", "Kept games that made room for others.", ("", kept.dropped))
        metric("kept_early_bytes_total", "counter", "Bytes read before anybody asked.", ("", kept.early))
        metric("kept_waiting", "gauge", "Files to read ahead that are not here whole yet.", ("", kept.waiting))
        metric("kept_no_room", "gauge", "Files to read ahead that there is no room for.", ("", kept.no_room))
        chunks = runtime.chunk_reader.standing()
        metric(
            "chunk_indexes",
            "gauge",
            "Files by the state of their chunk index: known, to be read again for it, or of a source left alone.",
            ('{state="known"}', chunks.known),
            ('{state="reading"}', chunks.left),
            ('{state="far"}', chunks.far),
        )
        metric("chunk_indexes_left_bytes", "gauge", "Bytes still to read again for that.", ("", chunks.left_bytes))
    if runtime.mirrors is not None and (mirrors := runtime.mirrors.accepted()):
        serving = [m for m in mirrors if m.standing == "on" and m.reached]
        metric("mirrors", "gauge", "Mirrors that were accepted.", ("", len(mirrors)))
        metric("mirrors_serving", "gauge", "Mirrors the consoles are sent to now.", ("", len(serving)))
        metric("mirrors_sending", "gauge", "Files they are sending.", ("", sum(m.sending for m in serving)))
        sent = sum(m.rate or 0 for m in serving)
        metric("mirrors_sent_bytes_per_second", "gauge", "What they send, by their own word.", ("", sent))
    metric("requests_total", "counter", "Library requests answered since the start.", ("", traffic.totals.requests))
    metric(
        "simple_requests_total",
        "counter",
        "Health checks, browsers and scanners since the start (not in requests_total).",
        ("", traffic.totals.simple),
    )
    metric("sent_bytes_total", "counter", "Bytes sent since the start.", ("", traffic.totals.sent))
    metric("errors_total", "counter", "Answers of 5xx since the start.", ("", traffic.totals.errors))
    metric("refused_total", "counter", "Answers of 401 or 403 since the start.", ("", traffic.totals.refused))
    metric("transfers_active", "gauge", "Responses being sent now.", ("", len(traffic.active)))
    if runtime.network is not None:
        _network(runtime.network, metric)
    if runtime.pacer is not None:
        held = Counter(one.by for one in runtime.pacer.held().values())
        metric(
            "consoles_held_back",
            "gauge",
            "Consoles held back now, by a limit (console, account, place, total) or to share with the others (share).",
            *[(f'{{by="{cause}"}}', held[cause]) for cause in CAUSES],
        )
    if runtime.line is not None:
        queue = runtime.line.view()
        metric("queue_open", "gauge", "1 while a console that asks for a game has to wait its turn.", ("", queue.open))
        metric("queue_waiting", "gauge", "Consoles that wait their turn.", ("", queue.waiting))
        metric("queue_turns", "gauge", "Consoles that have their turn.", ("", queue.turns))
        if queue.wait is not None:
            metric("queue_wait_seconds", "gauge", "How long one that comes now would wait.", ("", queue.wait))
        given, used = runtime.line.turns_given, runtime.line.passes_used
        metric("queue_turns_total", "counter", "Turns given to consoles that waited, since the start.", ("", given))
        metric("queue_passes_total", "counter", "Fast passes used or given since the start.", ("", used))
    metric(
        "maintenance", "gauge", "1 while the consoles wait for the end of a maintenance.", ("", runtime.in_maintenance)
    )
    status = health.overall(health.run(runtime))
    metric(
        "health",
        "gauge",
        "1 for the current status (ok, warn, fail).",
        *[(f'{{status="{name}"}}', 1.0 if name == status else 0.0) for name in (health.OK, health.WARN, health.FAIL)],
    )
    return "\n".join(lines) + "\n"


def _network(network: Network, metric: Callable[..., None]) -> None:
    """Totals only: a machine or a network has no line here."""
    now, total = network.now(), network.total
    of = sorted(network.sources.items())

    def times(name: str, text: str, kept: Times) -> None:
        so_far, samples = 0, []
        for step in range(STEPS):
            so_far += kept.counts.get(step, 0)
            if step % 2 == 0:
                samples.append((f'_bucket{{le="{step_end(step):g}"}}', so_far))
        whole = [('_bucket{le="+Inf"}', len(kept)), ("_sum", kept.total), ("_count", len(kept))]
        metric(name, "histogram", text, *samples, *whole)

    metric("files_sent_total", "counter", "Answers that sent a file since the start.", ("", total.requests))
    metric(
        "source_sent_bytes_total",
        "counter",
        "Bytes of files sent since the start, by source.",
        *[(f'{{source="{_label(source)}"}}', span.sent) for source, span in of],
    )
    metric(
        "source_read_bytes_total",
        "counter",
        "Bytes read at a shop for the consoles since the start.",
        *[(f'{{source="{_label(source)}"}}', span.read) for source, span in of],
    )
    metric(
        "source_reading_seconds_total",
        "counter",
        "Seconds these reads took, one by one.",
        *[(f'{{source="{_label(source)}"}}', span.reading) for source, span in of],
    )
    metric(
        "kept_read_again_bytes_total",
        "counter",
        "Bytes read at the shops that had been kept here and made room.",
        ("", total.again),
    )
    metric(
        "download_seconds_total",
        "counter",
        "Where the time of the downloads went since the start: waiting for the bridge, deciding, the disk, a shop, "
        "sending, until the system took the last byte. Two downloads at once make two seconds in one.",
        *[(f'{{stage="{stage}"}}', getattr(total, stage)) for stage in STAGES],
    )
    metric(
        "download_errors_total",
        "counter",
        "Downloads that ended badly since the start: cut by the console, refused, a shop, the bridge.",
        *[(f'{{kind="{kind}"}}', getattr(total, kind)) for kind in ERRORS],
    )
    times("first_byte_seconds", "Until the first byte of a file.", total.first)
    times("request_wait_seconds", "How long another request waits while files are sent.", total.asked)
    metric("consoles_downloading", "gauge", "Machines a file is being sent to now.", ("", network.downloading()))
    metric(
        "line_bytes_per_second", "gauge", "What the server's line can send, as declared; 0: unknown.", ("", now.line)
    )
    metric(
        "download_limit",
        "gauge",
        "1 for what holds the downloads back now.",
        *[(f'{{by="{state}"}}', 1.0 if state == now.state else 0.0) for state in ("measuring", *STATES)],
    )
    metric(
        "cpu_seconds_total",
        "counter",
        "Processor seconds used by the bridge since the start.",
        ("", time.process_time()),
    )


class _Unknown:
    reachable: bool | None = None
    degraded: bool = False
    latency: float | None = None


_NONE = _Unknown()
