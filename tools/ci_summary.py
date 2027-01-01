#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""The job summaries of the CI (.github/workflows), as Markdown appended to
$GITHUB_STEP_SUMMARY (stdout without it). Read on a phone first, as the other
Boréale repositories': the verdict in the title, then what failed as short
lists, no table wider than three columns, the run's figures last.

  tests        the shards of one Python, from their JUnit files and coverage
  browser      the shards of the pages' tests, from their results
  conformance  the specification's suite, from its output
  gate         `all green`: which part failed

`tests` and `browser` exit 1 when a shard's results are missing or hold a
failure, so the job that reports is never green over a hole. Standard library
only."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

OK, FAIL, SKIP = "✅", "❌", "⏭️"


def minutes(seconds: float) -> str:
    s = round(seconds)
    return f"{s // 60} min {s % 60:02d} s" if s >= 60 else f"{s} s"


def code(text: object) -> str:
    return "`" + str(text).replace("`", "'") + "`"


def details(summary: str, body: str) -> str:
    return f"<details><summary>{summary}</summary>\n\n{body}\n\n</details>"


def bullets(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


def figures(*facts: str) -> str:
    return "<sub>" + " · ".join(f for f in facts if f) + "</sub>"


def first_line(text: str) -> str:
    return next((line.strip()[:200] for line in text.splitlines() if line.strip()), "")


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def emit(lines: list[str]) -> None:
    text = "\n".join(lines) + "\n\n"
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if not path:
        sys.stdout.write(text)
        return
    with open(path, "a", encoding="utf-8") as out:
        out.write(text)


def junit(path: Path) -> tuple[list[tuple[str, float]], list[str], list[str], float]:
    """A JUnit file: the tests that passed with their time, the failures and the skips as lines, the suite's time."""
    passed: list[tuple[str, float]] = []
    failed: list[str] = []
    skipped: list[str] = []
    root = ET.parse(path).getroot()  # written by pytest in this run
    for case in root.iter("testcase"):
        name = "::".join(p for p in (case.get("classname", "").replace(".", "/"), case.get("name", "")) if p)
        bad = case.find("failure")
        if bad is None:
            bad = case.find("error")
        skip = case.find("skipped")
        if bad is not None:
            failed.append(f"**{code(name)}**\n  - {code(first_line(bad.get('message', '')) or 'failed')}")
        elif skip is not None:
            skipped.append(f"{code(name)}: {first_line(skip.get('message', ''))}")
        else:
            passed.append((name, float(case.get("time", 0))))
    spent = sum(float(suite.get("time", 0)) for suite in root.iter("testsuite"))
    return passed, failed, skipped, spent


def tests(args: argparse.Namespace) -> int:
    files = sorted(Path(args.dir).rglob("junit*.xml"))
    passed: list[tuple[str, float]] = []
    failed: list[str] = []
    skipped: list[str] = []
    times: list[float] = []
    for path in files:
        p, f, s, spent = junit(path)
        passed, failed, skipped = passed + p, failed + f, skipped + s
        times.append(spent)
    covered = None
    if args.coverage and Path(args.coverage).is_file():
        covered = json.loads(Path(args.coverage).read_text(encoding="utf-8"))["totals"]["percent_covered"]
    missing = args.shards - len(files)
    # rounded as coverage.py rounds it against fail_under
    low = args.minimum is not None and (covered is None or round(covered) < args.minimum)
    if failed:
        verdict = f"{FAIL} {len(failed)} of {len(passed) + len(failed)} failed"
    elif missing:
        verdict = f"{FAIL} {plural(missing, 'shard')} of {args.shards} left no result"
    elif low:
        verdict = f"{FAIL} coverage under {args.minimum} %" if covered is not None else f"{FAIL} no coverage measured"
    else:
        verdict = f"{OK} {len(passed)} passed"
    out = [f"## 🧪 Tests, {args.title}: {verdict}", ""]
    if failed:
        out += [bullets(failed[:30]), ""]
        if len(failed) > 30:
            out += [f"…and {len(failed) - 30} more: see the shards' logs.", ""]
    if missing and failed:
        out += [f"{FAIL} {plural(missing, 'shard')} of {args.shards} left no result.", ""]
    if covered is not None:
        floor = f" (at least {args.minimum} %)" if args.minimum is not None else ""
        out += [f"{FAIL if low else OK} Coverage **{covered:.1f} %**{floor}", ""]
    if skipped:
        out += [details(f"{len(skipped)} skipped", bullets(skipped)), ""]
    if passed:
        slow = sorted(passed, key=lambda case: -case[1])[:10]
        out += [details("The ten slowest", bullets([f"{minutes(s)} · {code(n)}" for n, s in slow])), ""]
    longest = f"longest {minutes(max(times))}" if times else ""
    out.append(figures(f"{len(files)} shards", longest, f"{minutes(sum(times))} in all" if times else ""))
    emit(out)
    return 1 if failed or missing or low else 0


def browser(args: argparse.Namespace) -> int:
    files = sorted(Path(args.dir).rglob("browser*.json"))
    shards = [json.loads(path.read_text(encoding="utf-8")) for path in files]
    cases: list[dict[str, Any]] = [case for shard in shards for case in shard]
    failed = [case for case in cases if case.get("failure")]
    missing = args.shards - len(files)
    if failed:
        verdict = f"{FAIL} {len(failed)} of {len(cases)} failed"
    elif missing or not cases:
        verdict = f"{FAIL} {plural(missing, 'shard')} of {args.shards} left no result"
    else:
        verdict = f"{OK} {len(cases)} passed"
    out = [f"## 🖥️ Pages in Chromium: {verdict}", ""]
    if failed:
        out += [bullets([f"**{c['name']}**\n  - {code(first_line(c['failure']))}" for c in failed]), ""]
    if missing and failed:
        out += [f"{FAIL} {plural(missing, 'shard')} of {args.shards} left no result.", ""]
    if cases:
        slow = sorted(cases, key=lambda c: -c["seconds"])[:10]
        out += [details("The ten slowest", bullets([f"{minutes(c['seconds'])} · {c['name']}" for c in slow])), ""]
    times = [sum(c["seconds"] for c in shard) for shard in shards]
    longest = f"longest {minutes(max(times))}" if times else ""
    out.append(figures(f"{len(files)} shards", longest, f"{minutes(sum(times))} in all" if times else ""))
    emit(out)
    return 1 if failed or missing or not cases else 0


def conformance(args: argparse.Namespace) -> int:
    path = Path(args.log)
    text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
    levels = re.search(r"^Levels reached:?\s*(.*)$", text, re.M)
    counts = re.search(r"^(\d+) passed, (\d+) failed, (\d+) warning\(s\), (\d+) skipped", text, re.M)
    failed = [line[4:].strip() for line in text.splitlines() if line.startswith("FAIL")]
    warned = [line[4:].strip() for line in text.splitlines() if line.startswith("WARN")]
    if not counts:
        verdict = f"{FAIL} the suite did not finish"
    elif int(counts[2]) or failed:
        verdict = f"{FAIL} {plural(len(failed) or int(counts[2]), 'rule')} not met"
    else:
        verdict = f"{OK} {counts[1]} passed"
    out = [f"## 📜 Conformance to the specification: {verdict}", ""]
    if failed:
        out += [bullets(failed), ""]
    if levels:
        out += [f"Levels reached: **{levels[1].strip()}**", ""]
    if warned:
        out += [details(plural(len(warned), "warning"), bullets(warned)), ""]
    if counts:
        out.append(figures(f"{counts[4]} not applicable to a server like this one"))
    emit(out)
    return 0


def gate(args: argparse.Namespace) -> int:
    needs: dict[str, dict[str, Any]] = json.loads(os.environ["NEEDS"])
    by: dict[str, list[str]] = {}
    for name, job in needs.items():
        by.setdefault(job.get("result", "?"), []).append(name)
    bad = by.get("failure", []) + by.get("cancelled", [])
    verdict = f"{FAIL} not green: {', '.join(bad)}" if bad else f"{OK} all green"
    out = [f"## {verdict}", ""]
    if by.get("success"):
        out += [f"{OK} {', '.join(by['success'])}", ""]
    if by.get("skipped"):
        out.append(f"{SKIP} nothing changed for: {', '.join(by['skipped'])}")
    emit(out)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(required=True)
    p = sub.add_parser("tests")
    p.add_argument("dir")
    p.add_argument("--title", required=True)
    p.add_argument("--shards", type=int, required=True)
    p.add_argument("--coverage", help="coverage.py's JSON report")
    p.add_argument("--minimum", type=float, help="the coverage asked for")
    p.set_defaults(run=tests)
    p = sub.add_parser("browser")
    p.add_argument("dir")
    p.add_argument("--shards", type=int, required=True)
    p.set_defaults(run=browser)
    p = sub.add_parser("conformance")
    p.add_argument("log")
    p.set_defaults(run=conformance)
    sub.add_parser("gate").set_defaults(run=gate)
    args = parser.parse_args(argv)
    return int(args.run(args))


if __name__ == "__main__":
    sys.exit(main())
