"""Reads the web page of a recipe itself, to find the name of an author who is only a reference in what Mealie passes on (``author.py``).

Only when a person pressed the button for this recipe; the service never comes here. The visit is that of ``source_links.py``, with all its
care: public addresses only, nothing goes along. It goes to the recipe's own source link and never to an address from the page's data.

Anyone can have written the page. So all work on it has a limit, only the JSON-LD blocks count, and a name only when it has exactly the
"@id" that was asked for (``author.named``). When in doubt there is no name.
"""

from __future__ import annotations

import json
import re
from urllib.parse import urldefrag

from .author import named
from .source_links import FINE, Visitor

PAGE = 3_000_000  # bytes; real pages have some 600 KB
BLOCKS = 50
_START = re.compile(r"<!--|<script(?=[\s/>])", re.I)
_END = re.compile(r"</script(?=[\s/>])", re.I)
_DATA = re.compile(r"""(?<![\w-])type\s*=\s*["']?application/ld\+json(?![\w+-])""", re.I)
_CHARSET = re.compile(r"""charset\s*=\s*["']?([\w-]{1,30})""", re.I)
_CHARSETS = re.compile(r"windows-125\d|iso-8859-\d{1,2}|shift_jis|euc-jp|euc-kr|gbk|gb18030|big5|koi8-r")  # not all that Python knows: some are slow, or no charsets


def _text(page: bytes, kind: str) -> str:
    said = _CHARSET.search(kind) or _CHARSET.search(page[:1024].decode("latin-1"))
    name = said[1].lower() if said else ""
    name = {"iso-8859-1": "windows-1252", "us-ascii": "windows-1252", "gb2312": "gb18030"}.get(name, name)  # as browsers do
    try:
        return page.decode(name if _CHARSETS.fullmatch(name) else "utf-8", "replace")
    except LookupError:  # "iso-8859-12"
        return page.decode("utf-8", "replace")


def _blocks(text: str) -> list[str]:
    """What is in the JSON-LD scripts, but not in a comment or inside another script. Goes through the text once."""
    out, at = [], 0
    while start := _START.search(text, at):
        if start[0] == "<!--":
            at = text.find("-->", start.start() + 2) + 3  # "<!-->" is a whole one
            if at < 3:
                break
            continue
        inside = text.find(">", start.end()) + 1
        end = _END.search(text, inside) if inside else None
        if not end:
            break
        if _DATA.search(text[start.end():inside][:2000]):
            out.append(text[inside:end.start()])
        at = end.end()
    return out


def find(text: str, refs: list[str], url: str) -> dict[str, dict]:
    """Who the references stand for in this page."""
    data, blocks = [], _blocks(text)
    if len(blocks) > BLOCKS:
        return {}
    for block in blocks:
        try:
            data.append(json.loads(block, strict=False))
        except (ValueError, RecursionError):
            pass
    return named(data, refs, url)


def look(source: str, refs: list[str]) -> tuple[dict[str, dict], str]:
    """(who the references stand for, why the page could not be read or "")."""
    answer = Visitor(lambda: False).visit(urldefrag(source)[0], limit=PAGE)
    if answer.result != FINE:
        return {}, answer.why
    return find(_text(answer.page, answer.kind), refs, answer.url), ""
