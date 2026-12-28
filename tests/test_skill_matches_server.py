"""
The agent skill must be valid by the Agent Skills specification and must
describe the server as it is.

The skill tells an agent how to use this server. If a tool is renamed, a
parameter changes or a default moves, the skill has to change with it, and
these tests fail until it does. Run `python scripts/build_skill.py` to rebuild
the generated parts.
"""

import filecmp
import importlib.util
import re
from pathlib import Path

import pytest
import yaml
from fastmcp import Skill

REPO = Path(__file__).resolve().parent.parent
SKILL_DIR = REPO / "skills" / "rival-search-mcp"
PLUGIN_COPY = REPO / "plugins" / "rival-search-mcp-skills" / "skills" / "rival-search-mcp"

# https://agentskills.io/specification
ALLOWED_FRONTMATTER = {
    "name",
    "description",
    "license",
    "compatibility",
    "metadata",
    "allowed-tools",
}
NAME_PATTERN = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")


def _load_builder():
    spec = importlib.util.spec_from_file_location(
        "build_skill", REPO / "scripts" / "build_skill.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def skill_text():
    return (SKILL_DIR / "SKILL.md").read_text()


@pytest.fixture(scope="module")
def frontmatter(skill_text):
    _, block, _ = skill_text.split("---\n", 2)
    return yaml.safe_load(block)


@pytest.fixture(scope="module")
def body(skill_text):
    return skill_text.split("---\n", 2)[2]


async def _tools():
    from rival_search_mcp.server import app

    return list(await app.list_tools(run_middleware=False))


def _enum_values(schema) -> set[str]:
    """Every allowed value named anywhere in a tool's input schema."""
    found: set[str] = set()
    if isinstance(schema, dict):
        found.update(value for value in schema.get("enum", []) if isinstance(value, str))
        for child in schema.values():
            found |= _enum_values(child)
    elif isinstance(schema, list):
        for child in schema:
            found |= _enum_values(child)
    return found


# ── the specification ───────────────────────────────────────────────────────


def test_frontmatter_uses_only_fields_the_specification_defines(frontmatter):
    assert set(frontmatter) <= ALLOWED_FRONTMATTER


def test_name_is_valid_and_matches_the_folder(frontmatter):
    name = frontmatter["name"]
    assert 1 <= len(name) <= 64
    assert NAME_PATTERN.fullmatch(name)
    assert name == SKILL_DIR.name


def test_description_says_when_to_use_the_skill_and_fits_the_limit(frontmatter):
    description = frontmatter["description"]
    assert 1 <= len(description) <= 1024
    assert description.startswith("Use this skill when")


def test_compatibility_fits_the_limit(frontmatter):
    assert 1 <= len(frontmatter["compatibility"]) <= 500


def test_main_file_stays_short_enough_to_load_whole(body):
    assert len(body.splitlines()) < 500


def test_every_file_the_skill_links_to_exists(body):
    links = re.findall(r"\]\(([^)#]+)\)", body)
    assert links, "the skill should point at its reference file"
    for link in links:
        if not link.startswith(("http://", "https://")):
            assert (SKILL_DIR / link).is_file(), f"missing file: {link}"


def test_fastmcp_loads_the_skill():
    skill = Skill.from_directory(SKILL_DIR)
    assert skill.name == SKILL_DIR.name
    assert {"SKILL.md", "references/tools.md", "scripts/cli.py"} <= set(skill.files)


# ── agreement with the server ───────────────────────────────────────────────


async def test_skill_names_every_tool_and_no_tool_that_does_not_exist(body):
    tools = await _tools()
    real = {tool.name for tool in tools}
    backticked = set(re.findall(r"`([a-z_]+)`", body))
    assert real <= backticked, f"tools missing from the skill: {real - backticked}"

    # Anything written like a tool name has to be a tool the server has. An
    # operation or mode such as `academic_search` is a parameter value.
    values = set().union(*(_enum_values(tool.parameters) for tool in tools))
    tool_endings = ("_search", "_topic", "_operations", "_analysis", "_website", "_research")
    tool_like = {name for name in backticked if name.endswith(tool_endings)} - values
    assert tool_like <= real, f"the skill names tools the server does not have: {tool_like - real}"


async def test_generated_reference_matches_the_server():
    builder = _load_builder()
    from rival_search_mcp.server import app

    expected = builder.render_reference(list(await app.list_tools(run_middleware=False)))
    assert (
        SKILL_DIR / "references" / "tools.md"
    ).read_text() == expected, (
        "references/tools.md is out of date: run `python scripts/build_skill.py`"
    )


def test_generated_client_matches_the_server():
    builder = _load_builder()
    assert (
        SKILL_DIR / "scripts" / "cli.py"
    ).read_text() == builder.render_cli(), (
        "scripts/cli.py is out of date: run `python scripts/build_skill.py`"
    )


def test_bundled_client_targets_the_hosted_server():
    text = (SKILL_DIR / "scripts" / "cli.py").read_text()
    assert 'CLIENT_SPEC = "https://RivalSearchMCP.fastmcp.app/mcp"' in text


# ── one source, one copy ────────────────────────────────────────────────────


def test_plugin_copy_is_identical_to_the_skill():
    comparison = filecmp.dircmp(SKILL_DIR, PLUGIN_COPY)

    def differences(node):
        found = [*node.left_only, *node.right_only, *node.diff_files]
        for child in node.subdirs.values():
            found.extend(differences(child))
        return found

    assert differences(comparison) == [], "run `python scripts/build_skill.py` to refresh the copy"
