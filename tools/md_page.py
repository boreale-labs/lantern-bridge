"""Markdown to HTML for the operating guide's page on the site (standard library only).

Handles what docs/operations*.md use: headings, paragraphs, bullet and numbered lists
(with their indented code blocks and paragraphs), fenced code, pipe tables, bold,
italic, inline code and links. Everything else is escaped text.

    from md_page import to_html
    body_html = to_html(markdown_text, link_base=...)
"""

import html
import re

FENCE = re.compile(r"^(\s*)```\s*([\w-]*)\s*$")
HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
BULLET = re.compile(r"^(\s*)[-*]\s+(.*)$")
NUMBERED = re.compile(r"^(\s*)\d+\.\s+(.*)$")
INLINE_CODE = re.compile(r"`([^`]+)`")
LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
BOLD = re.compile(r"\*\*([^*]+)\*\*")
ITALIC = re.compile(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])")

# Relative links of the repository (for example ../SECURITY.md) point to the repository on the site.
REPO_BLOB = "https://github.com/boreale-labs/lantern-bridge/blob/main/"
# The guide in English, which the translations name as the reference: its page on the site.
GUIDE = "https://bridge.lantern.boreale.dev/operations/"


def _link_target(target: str) -> str:
    if target.startswith(("http://", "https://", "#")):
        return target
    if target.startswith("../"):
        return REPO_BLOB + target.removeprefix("../")
    name = target.removeprefix("./")
    return GUIDE if name == "operations.md" else f"{REPO_BLOB}docs/{name}"


def inline(text: str) -> str:
    """Inline Markdown on one line of text, with HTML escaped first."""
    codes: list[str] = []

    def keep_code(match: re.Match) -> str:
        codes.append(f"<code>{html.escape(match.group(1), quote=False)}</code>")
        return f"\x00{len(codes) - 1}\x00"

    text = INLINE_CODE.sub(keep_code, text)
    text = html.escape(text, quote=False)
    text = LINK.sub(lambda m: f'<a href="{html.escape(_link_target(m.group(2)), quote=True)}">{m.group(1)}</a>', text)
    text = BOLD.sub(r"<strong>\1</strong>", text)
    text = ITALIC.sub(r"<em>\1</em>", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: codes[int(m.group(1))], text)


def _slug(index: int) -> str:
    return f"s{index}"


def _table(rows: list[str]) -> str:
    cells = [[c.strip() for c in row.strip().strip("|").split("|")] for row in rows]
    head, body = cells[0], cells[2:]
    out = ['<div class="table-wrap"><table>', "<thead><tr>"]
    out += [f"<th>{inline(c)}</th>" for c in head]
    out.append("</tr></thead><tbody>")
    for row in body:
        out.append("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in row) + "</tr>")
    out.append("</tbody></table></div>")
    return "".join(out)


def to_html(markdown: str, named: bool = False) -> str:
    """`named`: headings take the anchor GitHub gives them, for a page whose links lead to them."""
    lines = markdown.splitlines()
    out: list[str] = []
    paragraph: list[str] = []
    list_tag: str | None = None  # "ul" or "ol" while a list is open
    item_open = False
    fence: tuple[str, str, list[str]] | None = None  # (indent, language, lines)
    heading_index = 0
    i = 0

    def flush_paragraph() -> None:
        if paragraph:
            target = out
            text = " ".join(part.strip() for part in paragraph)
            target.append(f"<p>{inline(text)}</p>")
            paragraph.clear()

    def close_list() -> None:
        nonlocal list_tag, item_open
        flush_paragraph()
        if item_open:
            out.append("</li>")
            item_open = False
        if list_tag:
            out.append(f"</{list_tag}>")
            list_tag = None

    def emit_code(indent: str, language: str, code: list[str]) -> None:
        cls = f' class="language-{html.escape(language)}"' if language else ""
        content = "\n".join(line[len(indent) :] if line.startswith(indent) else line for line in code)
        out.append(
            f'<div class="code-wrap"><pre tabindex="0"><code{cls}>{html.escape(content, quote=False)}</code></pre></div>'
        )

    while i < len(lines):
        line = lines[i]
        if fence is not None:
            if re.match(r"^\s*```\s*$", line):
                indent, language, code = fence
                emit_code(indent, language, code)
                fence = None
            else:
                fence[2].append(line)
            i += 1
            continue

        opened = FENCE.match(line)
        if opened:
            flush_paragraph()
            fence = (opened.group(1), opened.group(2), [])
            i += 1
            continue

        if not line.strip():
            flush_paragraph()
            i += 1
            continue

        heading = HEADING.match(line)
        if heading and not line.startswith(" "):
            close_list()
            heading_index += 1
            level = len(heading.group(1))
            title = heading.group(2).strip()
            anchor = re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-") if named else _slug(heading_index)
            out.append(f'<h{level} id="{anchor}">{inline(title)}</h{level}>')
            i += 1
            continue

        if line.lstrip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|?\s*:?-{2,}", lines[i + 1]):
            close_list()
            rows = [line]
            i += 1
            while i < len(lines) and lines[i].lstrip().startswith("|"):
                rows.append(lines[i])
                i += 1
            out.append(_table(rows))
            continue

        bullet = BULLET.match(line)
        numbered = NUMBERED.match(line)
        item = bullet or numbered
        if item and not item.group(1):
            kind = "ul" if bullet else "ol"
            flush_paragraph()
            if list_tag != kind:
                close_list()
                out.append(f"<{kind}>")
                list_tag = kind
            elif item_open:
                out.append("</li>")
            out.append("<li>")
            item_open = True
            paragraph.append(item.group(2))
            i += 1
            continue

        if item_open and line.startswith("  "):
            # Continuation of the current item: its text, or a fenced block indented under it.
            opened = FENCE.match(line)
            if opened:
                flush_paragraph()
                fence = (opened.group(1), opened.group(2), [])
            else:
                paragraph.append(line)
            i += 1
            continue

        if list_tag or item_open:
            close_list()
        paragraph.append(line)
        i += 1

    flush_paragraph()
    close_list()
    return "\n".join(out) + "\n"
