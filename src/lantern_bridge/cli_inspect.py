# SPDX-FileCopyrightText: 2026 JigSawFr
# SPDX-License-Identifier: MIT
"""`lantern-bridge inspect <file>`: what a package says of itself, without any key (`lantern_bridge.package`)."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from lantern_bridge import package as pkg


def describe(source: pkg.ReadAt, package: pkg.Package) -> dict[str, Any]:
    """The readable facts of a package as plain data (what `--json` prints)."""
    xml: list[dict[str, Any]] = []
    for entry in package.of_kind("cnmt.xml"):
        try:
            facts = pkg.cnmt_facts(pkg.read_member(source, package, entry))
        except (pkg.PackageError, OSError) as error:
            facts = {"error": str(error)}
        if "id" in facts:
            asked = pkg.system_version_name(pkg.required_system(facts))
            facts = {**facts, "system_version": asked or "none asked"}
        xml.append({"name": entry.name, "facts": facts})
    nacp: list[dict[str, Any]] = []
    for entry in package.of_kind("nacp.xml")[:1]:
        try:
            nacp.append({"name": entry.name, "facts": pkg.nacp_facts(pkg.read_member(source, package, entry))})
        except (pkg.PackageError, OSError) as error:
            nacp.append({"name": entry.name, "facts": {"error": str(error)}})
    counts: dict[str, int] = {}
    for entry in package.entries:
        counts[entry.kind] = counts.get(entry.kind, 0) + 1
    return {
        "format": package.kind,
        "size": package.size,
        "partitions": package.partitions,
        "files": len(package.entries),
        "by_kind": dict(sorted(counts.items())),
        "nca": package.nca_count,
        "installed_size": package.installed_size,
        "installed_exact": package.installed_exact,
        "tickets": [
            {
                "name": t.entry,
                "rights_id": t.rights_id,
                "title_id": t.title_id,
                "key_generation": t.key_generation,
                "system_version_at_least": t.min_system,
            }
            for t in package.tickets
        ],
        "cnmt_xml": xml,
        "nacp_xml": nacp,
        "cartridge": None
        if package.declared_end is None
        else {"declared_end": package.declared_end, "trimmed": package.trimmed},
        "entries": [{"name": e.name, "size": e.size, "kind": e.kind} for e in package.entries],
        "problems": package.problems,
    }


def _text(report: dict[str, Any]) -> str:
    lines = [f"format\t{report['format']}", f"size\t{report['size']}"]
    if report["cartridge"] is not None:
        lines.append(
            f"cartridge\tdata ends at {report['cartridge']['declared_end']}, trimmed: {report['cartridge']['trimmed']}"
        )
    if report["partitions"]:
        lines.append("partitions\t" + ", ".join(report["partitions"]))
    kinds = ", ".join(f"{count} {kind}" for kind, count in report["by_kind"].items())
    lines.append(f"files\t{report['files']} ({kinds or 'none'})")
    for ticket in report["tickets"]:
        floor = ticket["system_version_at_least"] or "unknown"
        lines.append(
            f"ticket\t{ticket['name']}: title {ticket['title_id']}, key generation {ticket['key_generation']}"
            f" (system {floor} or later)"
        )
    for item in report["cnmt_xml"]:
        lines.append(f"cnmt.xml\t{item['name']}: " + ", ".join(f"{k} {v}" for k, v in item["facts"].items()))
    for item in report["nacp_xml"]:
        facts = item["facts"]
        lines.append(f"nacp.xml\t{item['name']}: display version {facts.get('display_version', 'none')}")
        lines.extend(
            f"title\t{t['language'] or '?'}: {t['name']} ({t['publisher'] or 'no publisher'})"
            for t in facts.get("titles", [])
        )
        if facts.get("languages"):
            lines.append("languages\t" + ", ".join(facts["languages"]))
    exact = "exact" if report["installed_exact"] else "estimated: a NCZ could not be read"
    lines.append(f"installed\t{report['installed_size']} bytes ({exact})")
    lines.extend(f"problem\t{problem}" for problem in report["problems"])
    lines.append("")
    lines.append(
        "not read: the NCA (and so the name, publisher and icon in them, unless a *.nacp.xml says them),"
        " ticket keys, the keys of NCZ sections."
    )
    return "\n".join(lines)


def run(args: argparse.Namespace) -> int:
    try:
        source = pkg.open_path(args.file)
        package = pkg.inspect(source)
    except pkg.PackageError as error:
        print(f"lantern-bridge: {args.file}: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"lantern-bridge: {args.file} cannot be read ({error.strerror})", file=sys.stderr)
        return 1
    report = describe(source, package)
    print(json.dumps(report, indent=2) if args.json else _text(report))
    return 0
