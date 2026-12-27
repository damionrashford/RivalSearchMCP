"""The `bibliography` operation: source objects formatted as citations."""

import json
import re
from datetime import date
from typing import Any, Literal

from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult

BibFormat = Literal["apa7", "bibtex", "chicago", "json"]

Source = dict[str, Any]


async def format_bibliography(sources: list[Source], bib_format: BibFormat) -> ToolResult:
    """Deduplicate `sources` by URL, DOI or title and format what is left."""
    _check_sources(sources)
    if not any(any(source.values()) for source in sources):
        raise ToolError(
            "Every source is empty, so there is nothing to cite. Give each source a "
            "url, doi, title or authors."
        )
    deduped = _deduplicate(sources)
    formatted = _render(deduped, bib_format)
    removed = len(sources) - len(deduped)
    return ToolResult(
        content=formatted,
        structured_content={
            "topic": f"Bibliography ({len(deduped)} sources, {bib_format})",
            "summary": (
                f"{len(deduped)} unique sources formatted as {bib_format.upper()}. "
                f"{removed} duplicate(s) removed."
            ),
            "bibliography": formatted,
            "source_count": len(deduped),
            "duplicates_removed": removed,
            "format": bib_format,
            "status": "success",
        },
    )


def _check_sources(sources: list[Source]) -> None:
    """The fields the formatters treat as text have to be text."""
    for index, source in enumerate(sources):
        title = source.get("title")
        if title and not isinstance(title, str):
            raise ToolError(f"sources[{index}].title must be a string")
        authors = source.get("authors")
        if authors and not isinstance(authors, str):
            if not isinstance(authors, list) or not all(isinstance(a, str) for a in authors):
                raise ToolError(f"sources[{index}].authors must be a list of names")


def _deduplicate(sources: list[Source]) -> list[Source]:
    seen: set = set()
    deduped: list[Source] = []
    for source in sources:
        # A source with none of the three is only a duplicate of an identical one.
        key = str(
            source.get("url")
            or source.get("doi")
            or source.get("title")
            or json.dumps(source, sort_keys=True, default=str)
        )
        if key not in seen:
            seen.add(key)
            deduped.append(source)
    return deduped


def _render(sources: list[Source], bib_format: BibFormat) -> str:
    if bib_format == "json":
        return json.dumps(sources, indent=2, ensure_ascii=False)
    if bib_format == "bibtex":
        return "\n\n".join(_bibtex(s, i) for i, s in enumerate(sources, 1))
    today = date.today().isoformat()
    cite = _chicago if bib_format == "chicago" else _apa7
    return "\n\n".join(f"{i}. {cite(s, today)}" for i, s in enumerate(sources, 1))


def _apa7(source: Source, today: str) -> str:
    authors = source.get("authors")
    if not authors:
        authors = "Unknown Author"
    elif not isinstance(authors, str):
        if len(authors) == 1:
            authors = authors[0]
        elif len(authors) == 2:
            authors = f"{authors[0]} & {authors[1]}"
        else:
            authors = f"{authors[0]} et al."

    line = f"{authors} ({source.get('year', 'n.d.')}). {source.get('title', 'Untitled')}."
    journal = source.get("journal") or source.get("publisher")
    if journal:
        line += f" *{journal}*"
        if source.get("volume"):
            line += f", *{source['volume']}*"
            if source.get("issue"):
                line += f"({source['issue']})"
        if source.get("pages"):
            line += f", {source['pages']}"
        line += "."
    if source.get("doi"):
        line += f" https://doi.org/{source['doi']}"
    elif source.get("url"):
        line += f" Retrieved {source.get('accessed_date', today)}, from {source['url']}"
    return line


def _bibtex(source: Source, index: int) -> str:
    words = str(source.get("title") or "").split()
    key = re.sub(r"\W+", "", words[0].lower()) if words else f"ref{index}"
    year = source.get("year", "")
    entry_type = "article" if source.get("journal") else "misc"
    lines = [f"@{entry_type}{{{key}{year},"]
    authors = source.get("authors")
    if authors:
        joined = " and ".join(authors) if isinstance(authors, list) else str(authors)
        lines.append(f"  author = {{{joined}}},")
    fields = (
        ("title", source.get("title")),
        ("year", year),
        ("journal", source.get("journal")),
        ("volume", source.get("volume")),
        ("number", source.get("issue")),
        ("pages", source.get("pages")),
        ("doi", source.get("doi")),
        ("url", source.get("url")),
        ("publisher", source.get("publisher")),
    )
    lines.extend(f"  {name} = {{{value}}}," for name, value in fields if value)
    lines.append("}")
    return "\n".join(lines)


def _chicago_authors(authors: Any) -> str:
    if not isinstance(authors, list) or not authors:
        return str(authors) if authors else "Unknown Author"
    if len(authors) == 1:
        return authors[0]
    last = authors[0].rsplit(" ", 1)[-1]
    if len(authors) == 2:
        return f"{last}, {authors[0]} and {authors[1]}"
    return f"{last}, {authors[0]} et al."


def _chicago(source: Source, today: str) -> str:
    year = source.get("year", "n.d.")
    line = f'{_chicago_authors(source.get("authors"))}. "{source.get("title", "Untitled")}."'
    journal = source.get("journal") or source.get("publisher")
    if journal:
        line += f" *{journal}*"
        if source.get("volume"):
            line += f" {source['volume']}"
            if source.get("issue"):
                line += f", no. {source['issue']}"
        line += f" ({year})"
        if source.get("pages"):
            line += f": {source['pages']}"
        line += "."
    else:
        line += f" ({year})."
    if source.get("doi"):
        line += f" https://doi.org/{source['doi']}."
    elif source.get("url"):
        line += f" Accessed {source.get('accessed_date', today)}. {source['url']}."
    return line
