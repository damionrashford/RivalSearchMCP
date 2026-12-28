# AGENTS.md

Guidance for AI coding agents working in this repository.

## What this is

RivalSearchMCP is a research MCP server built on FastMCP 4 (MCP Python SDK 2). It exposes nine tools that search the web, community sites, news, GitHub and academic sources, and that fetch and compare pages and documents. No model runs inside the server: every tool returns the same kind of checkable output for the same input.

It is hosted at `https://RivalSearchMCP.fastmcp.app/mcp` and can also be run locally.

## Commands

```bash
uv sync --extra dev                      # install (Python 3.11 to 3.14)
fastmcp run                              # run from fastmcp.json (HTTP on 127.0.0.1:8000)
fastmcp run server.py                    # run over stdio
fastmcp inspect server.py                # list tools, prompts and resources

uv run pytest tests -m "not live"        # the offline suite: no network, what CI runs
uv run pytest tests/tools                # live tests: call real sources, run by hand
uv run pre-commit run --all-files        # black, isort, ruff

python scripts/build_skill.py            # regenerate the skill's reference and client
python scripts/deployed_format_check.py  # call every tool over HTTP and report each source
```

`scripts/deployed_format_check.py <url>` runs the same check against a deployment.

## Layout

```
server.py                     repository-root entrypoint (hosts and fastmcp.json point here)
fastmcp.json                  how the server is built and run
rival_search_mcp/
  server.py                   the FastMCP app: tools, prompts, routes, skills, HTTP checks
  tools/                      one module per tool; thin: validate, call core, map errors
    limits.py                 the time limits every tool works within
    content_operations/       one module per content operation
    research_topic/           topic mode and entity mode
  core/
    fetch/public_fetch.py     the only place that fetches a URL the server did not choose
    search/                   web engines (Bing feed, DuckDuckGo, Wikipedia)
    social/                   Hacker News, Stack Overflow, Bluesky, Lobsters, Dev.to, Reddit archive
    news/                     Google News, Bing News, DuckDuckGo News
    scientific/               papers and datasets
    github_api/               repository search
    pdf/                      documents and OCR
    traverse/                 the site crawler behind map_website
    quality/, conflict/       result scoring and conflict detection
    cache/                    per-instance page cache in the temp directory
  middleware/                 rate limit, response cache, request counts, Origin check
  routes/                     /health, /status, /metrics, /info, /tools
  utils/                      deadline helper, HTML to text, markdown formatting
skills/rival-search-mcp/      the agent skill the server publishes at skill://
plugins/                      marketplace packaging (holds a generated copy of the skill)
scripts/                      build_skill.py, deployed_format_check.py
tests/                        offline tests at the top level, live tests in tests/tools/
```

## Rules that keep it correct

**Fetching.** A URL that comes from a tool argument, a search result or a fetched page is fetched only through `core/fetch/public_fetch.py` (`fetch_public`, `fetch_public_as_browser`) or the helpers in `utils/scrapling_client.py` that call it. It accepts only `http` and `https`, refuses any host that is not a public address, connects to the address it checked, re-checks every redirect, and caps the body size. Do not call `httpx` or Scrapling directly on such a URL. Source modules calling their own fixed host may.

**Errors.** The app sets `mask_error_details=True`, so only `fastmcp.exceptions.ToolError` reaches the client with its message. Raise `ToolError` with the reason and what the caller can change. Never return an error as a normal result, and never catch `Exception` to turn a bug into "no results".

**Failed sources.** A source that could not be read is not a source with no results. Sources raise a typed failure; tools collect `failed_sources` (`{"source", "reason"}`) and show them under "Source notes". A tool raises `ToolError` only when every source failed.

**Time.** The host ends a request after 170 seconds. Use the constants in `tools/limits.py`: no tool timeout above `TOOL_TIMEOUT_SECONDS`, open-ended work stops at `WORK_BUDGET_SECONDS` and returns what it has marked partial, and each source gets `SOURCE_TIMEOUT_SECONDS` through `utils/deadline.py`.

**The host.** Hosted requests are stateless: each may run on a different instance with about 1 GB of memory, only the temp directory is writable, there is no streaming, no session, and no background work after the response. So: no state that must survive between requests, nothing imported at startup that can wait until first use (OCR is loaded on the first image), no progress notifications, no long-lived connections.

**Sources.** Every source answers without credentials. Before adding one, call it for real, from the deployed format (`scripts/deployed_format_check.py`), and keep it only if it answers reliably within its deadline. A source that needs a key, or that degrades results for anonymous clients, does not belong here.

**DuckDuckGo.** Ask it only through `core/search/engines/duckduckgo/duckduckgo_request.py`. It limits each address, and a cloud host's address gets very few searches; changing headers does not help with that (the full browser header set it also requires is already sent). After a refusal that module sends nothing until a pause ends, and web and news searches share the pause. Do not retry around it, and do not let a tool depend on DuckDuckGo alone.

**The skill.** `skills/rival-search-mcp/SKILL.md` is written by hand to the [Agent Skills specification](https://agentskills.io/specification). `references/tools.md` and `scripts/cli.py` are generated from the server. After changing any tool's name, parameters, defaults or description, run `python scripts/build_skill.py`; `tests/test_skill_matches_server.py` fails until you do. If the change affects how an agent should use the tools, update `SKILL.md` too.

## Adding or changing a tool

1. Put the logic in `core/`, and keep the tool module thin.
2. Type every parameter with `Annotated[..., Field(...)]`: a description, bounds, and `Literal` for a fixed set of values.
3. Return `ToolResult(content=<markdown>, structured_content=<dict>)` where there is a payload.
4. Add offline tests that replace the network with stand-ins, and that fail on the behaviour you are fixing.
5. Rebuild the skill, and run the offline suite and `scripts/deployed_format_check.py`.

## Configuration

| Variable | Default | Meaning |
|---|---|---|
| `ENVIRONMENT` | `development` | `production` serves HTTP when the module is run directly; otherwise stdio |
| `HOST` | `127.0.0.1` | Address to bind for HTTP. A container must set `0.0.0.0` |
| `PORT` | `8000` | Port for HTTP |
| `LOG_LEVEL` | `INFO` | Logging level |
| `LOG_FILE` | none | Path of a file to also write logs to, for local debugging. Leave unset on the host: only its temp folder is writable and nothing there survives a request |
| `ALLOWED_ORIGINS` | none | Extra browser origins allowed to call the server, comma-separated |

The hosted server builds on Python 3.12 with `uv pip install -r requirements.txt` and copies the code in. The package itself is not installed there, so code must not read its own package metadata. After changing `uv.lock`, regenerate `requirements.txt` with the command in its first lines; CI fails when the two differ.

## Security

Report vulnerabilities privately; see [SECURITY.md](SECURITY.md).
