# Tests

```bash
uv run pytest -m "not live"          # offline tests only: no network, a few seconds
uv run pytest                        # everything, including the live tests
uv run pytest tests/tools/test_web_search.py   # one tool against real sites
```

CI runs `pytest tests --ignore=tests/tools`, the offline set.

## Layout

| Path | What it covers |
|---|---|
| `test_search_tools_offline.py` | web_search, scientific_research, github_search with stand-in pages |
| `test_social_news_scoring_offline.py` | social_search, news_aggregation, quality scoring, conflicts, formatters |
| `test_public_fetch.py` | the guard that keeps fetches on public addresses |
| `test_monitoring_and_rate_limit.py` | monitoring routes and rate limiting |
| `test_inmemory_transport.py` | tools, prompts and schemas through the in-memory client |
| `test_cors_validation.py`, `test_null_id_validation.py` | HTTP protocol handling |
| `tools/` | one file per tool, against real sites; marked `live` by `conftest.py` |
| `mcp_client.py` | `create_client()`, used by the live tests (server.py over stdio) |
| `browser_client.html` | a manual browser client |

## Writing tests

- An offline test replaces every network path it can reach and supplies the
  bodies it needs. A test that needs the internet goes under `tools/`.
- A live test can fail because a site is down or blocking. Rerun the one test
  before concluding that the code is wrong.
- Test through `fastmcp.Client` for anything a client sees: results, errors,
  schemas.
- Tests write no log files.
