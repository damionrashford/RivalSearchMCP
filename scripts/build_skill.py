#!/usr/bin/env python3
"""Rebuild the parts of the agent skill that must match the server exactly.

    python scripts/build_skill.py          # rewrite the generated files
    python scripts/build_skill.py --check  # exit 1 if they are out of date

The skill in `skills/rival-search-mcp/` tells an agent how to use this server.
Its workflow advice is written by hand. Its parameter reference and its
command-line client are not: both are produced here from the tool schemas the
server actually publishes, so they cannot drift from the code.

Generated:
  skills/rival-search-mcp/references/tools.md   parameter reference
  skills/rival-search-mcp/scripts/cli.py        client, via `fastmcp generate-cli`

The plugin marketplaces install a copy of the skill from
`plugins/rival-search-mcp-skills/skills/`; that copy is refreshed from the
first so there is one source.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
SKILL = REPO / "skills" / "rival-search-mcp"
PLUGIN_COPY = REPO / "plugins" / "rival-search-mcp-skills" / "skills" / "rival-search-mcp"
HOSTED_URL = "https://RivalSearchMCP.fastmcp.app/mcp"

# PEP 723 block, so `uv run scripts/cli.py` installs what the client needs.
CLI_DEPENDENCIES = """# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "fastmcp>=4.2,<5",
#   "cyclopts>=3",
#   "rich>=13",
# ]
# ///"""

REFERENCE_HEADER = """# Tool reference

Generated from the server's tool schemas by `scripts/build_skill.py`. Do not
edit by hand: change the tool, then rebuild.

Each parameter is shown under its MCP name. With the bundled client the same
parameter is a flag: `max_results` becomes `--max-results`, and a list or
object is passed as a JSON string.
"""


def _type_of(schema: dict[str, Any]) -> str:
    """A short, readable type for one JSON Schema fragment."""
    if "enum" in schema:
        return "one of " + ", ".join(f"`{value}`" for value in schema["enum"])
    if "const" in schema:
        return f"`{schema['const']}`"
    if "anyOf" in schema:
        options = [_type_of(option) for option in schema["anyOf"] if option.get("type") != "null"]
        return " or ".join(dict.fromkeys(options))
    kind = schema.get("type", "any")
    if kind == "array":
        return f"list of {_type_of(schema.get('items', {}))}"
    return str(kind)


def _range(low: Any, high: Any, unit: str = "") -> str:
    suffix = f" {unit}" if unit else ""
    if low is not None and high is not None:
        return f"{low} to {high}{suffix}"
    bound, value = ("at least", low) if low is not None else ("at most", high)
    if value == 1 and suffix.endswith("s"):
        suffix = suffix[:-1]
    return f"{bound} {value}{suffix}"


def _limits_of(schema: dict[str, Any]) -> str:
    """Bounds the server enforces on a value, if any."""
    parts: list[str] = []
    for candidate in [schema, *schema.get("anyOf", [])]:
        for low_key, high_key, unit in (
            ("minimum", "maximum", ""),
            ("minLength", "maxLength", "characters"),
            ("minItems", "maxItems", "items"),
        ):
            low, high = candidate.get(low_key), candidate.get(high_key)
            if low is not None or high is not None:
                parts.append(_range(low, high, unit))
    return ", ".join(dict.fromkeys(parts))


def _cell(text: Any) -> str:
    return " ".join(str(text).split()).replace("|", "\\|")


def render_reference(tools: list[Any]) -> str:
    sections = [REFERENCE_HEADER]
    for tool in sorted(tools, key=lambda tool: tool.name):
        schema = tool.parameters or {}
        required = set(schema.get("required", []))
        summary = (tool.description or "").strip().split("\n\n")[0]
        lines = [f"## {tool.name}", "", " ".join(summary.split()), ""]
        lines.append("| Parameter | Type | Required | Default | Limits | Meaning |")
        lines.append("|---|---|---|---|---|---|")
        for name, spec in schema.get("properties", {}).items():
            default = f"`{spec['default']}`" if spec.get("default") is not None else "—"
            lines.append(
                f"| `{name}` | {_cell(_type_of(spec))} | {'yes' if name in required else 'no'} "
                f"| {_cell(default)} | {_cell(_limits_of(spec)) or '—'} "
                f"| {_cell(spec.get('description', ''))} |"
            )
        sections.append("\n".join(lines) + "\n")
    return "\n".join(sections)


async def current_tools() -> list[Any]:
    logging.disable(logging.CRITICAL)
    sys.path.insert(0, str(REPO))
    from rival_search_mcp.server import app

    return list(await app.list_tools(run_middleware=False))


def render_cli() -> str:
    """The client `fastmcp generate-cli` writes for this checkout, pointed at
    the hosted server."""
    with tempfile.TemporaryDirectory() as scratch:
        output = Path(scratch) / "cli.py"
        subprocess.run(
            [
                str(Path(sys.executable).parent / "fastmcp"),
                "generate-cli",
                str(REPO / "server.py"),
                str(output),
                "--no-skill",
                "--force",
            ],
            check=True,
            capture_output=True,
            cwd=REPO,
        )
        text = output.read_text()

    def one_line(prefix: str) -> str:
        found = [line for line in text.splitlines() if line.startswith(prefix)]
        if len(found) != 1:
            raise SystemExit(f"generated client: expected one line starting with {prefix!r}")
        return found[0]

    replacements = {
        one_line("#!/usr/bin/env python3"): "#!/usr/bin/env python3\n" + CLI_DEPENDENCIES,
        one_line('"""CLI for '): '"""Command-line client for the RivalSearchMCP server.',
        one_line("Generated by: fastmcp generate-cli "): (
            "Generated by scripts/build_skill.py with `fastmcp generate-cli server.py`.\n"
            "Do not edit by hand: change the tool, then rebuild."
        ),
        one_line("CLIENT_SPEC = "): f'CLIENT_SPEC = "{HOSTED_URL}"',
        one_line("app = cyclopts.App("): (
            'app = cyclopts.App(\n    name="rival-search",\n'
            '    help="Command-line client for the RivalSearchMCP server",\n)'
        ),
    }
    for old, new in replacements.items():
        text = text.replace(old, new, 1)
    return text


def main() -> int:
    check_only = "--check" in sys.argv[1:]
    generated = {
        SKILL / "references" / "tools.md": render_reference(asyncio.run(current_tools())),
        SKILL / "scripts" / "cli.py": render_cli(),
    }

    stale = [
        path for path, text in generated.items() if not path.exists() or path.read_text() != text
    ]
    if check_only:
        for path in stale:
            print(f"out of date: {path.relative_to(REPO)}")
        return 1 if stale else 0

    for path, text in generated.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        print(f"wrote {path.relative_to(REPO)}")

    shutil.copytree(SKILL, PLUGIN_COPY, dirs_exist_ok=True)
    print(f"refreshed {PLUGIN_COPY.relative_to(REPO)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
