# Tool reference

Generated from the server's tool schemas by `scripts/build_skill.py`. Do not
edit by hand: change the tool, then rebuild.

Each parameter is shown under its MCP name. With the bundled client the same
parameter is a flag: `max_results` becomes `--max-results`, and a list or
object is passed as a JSON string.

## content_operations

One tool for every URL/content-level operation. Pick `operation`, provide whichever of `url`, `urls`, `content` that operation needs, and leave the rest defaulted. Parameter annotations above (visible in the MCP schema) state which operation each parameter applies to.

| Parameter | Type | Required | Default | Limits | Meaning |
|---|---|---|---|---|---|
| `operation` | one of `retrieve`, `stream`, `analyze`, `extract`, `score`, `find_conflicts`, `validate`, `bibliography` | yes | — | — | What to do: retrieve - fetch `url` and return its text/html/markdown stream - stream-fetch `url` analyze - analyze `content` for key points / sentiment extract - extract links from `url` score - rate `urls` on quality signals find_conflicts - compare `urls` for numeric / date / polarity disagreements validate - bulk check `urls` (≤100) for liveness, redirects, paywalls, last-modified bibliography - format `sources` as citations; use `bib_format` for style (apa7/bibtex/chicago/json) |
| `url` | string | no | — | — | Single URL for retrieve / stream / extract. |
| `urls` | list of string | no | — | — | List of URLs for score (≤50), find_conflicts (2-10), or validate (≤100). Ignored for single-URL operations. |
| `content` | string | no | — | — | Content body for `analyze` operation. |
| `claim` | string | no | — | at most 300 characters | find_conflicts only: a specific claim to check for support vs contradiction across `urls` (e.g. 'the vaccine is safe'). |
| `metadata` | list of object | no | — | — | score only: per-URL metadata aligned with `urls` (title, published, citationCount, etc.) to sharpen the freshness and corroboration signals. |
| `extraction_method` | one of `auto`, `html`, `text`, `markdown` | no | `auto` | — | retrieve only: output format. |
| `analysis_type` | one of `general`, `sentiment`, `technical`, `business` | no | `general` | — | analyze only: analysis focus. |
| `max_links` | integer | no | `100` | 1 to 500 | extract only: max links returned. |
| `link_type` | one of `all`, `internal`, `external`, `images`, `documents` | no | `all` | — | extract only: which link category. |
| `extract_key_points` | boolean | no | `True` | — | analyze only: extract key points. |
| `summarize` | boolean | no | `True` | — | analyze only: produce a summary. |
| `bib_format` | one of `apa7`, `bibtex`, `chicago`, `json` | no | `apa7` | — | bibliography only: output style. |
| `sources` | list of object | no | — | — | bibliography only: list of source objects to format. Each object may contain: url, title, authors (list), year, journal, volume, issue, pages, doi, publisher, accessed_date. Any subset is accepted; missing fields are omitted from the citation. |

## document_analysis

Download a document and extract its text and metadata.

| Parameter | Type | Required | Default | Limits | Meaning |
|---|---|---|---|---|---|
| `url` | string | yes | — | — | URL of the document to analyze (PDF, Word, Text, etc.) |
| `max_pages` | integer | no | `10` | — | Maximum pages to extract (for PDFs, default: 10) |
| `extract_metadata` | boolean | no | `True` | — | Whether to extract document metadata |
| `summary_length` | integer | no | `500` | — | Length of text preview in output (default: 500) |

## github_search

Search GitHub repositories without authentication.

| Parameter | Type | Required | Default | Limits | Meaning |
|---|---|---|---|---|---|
| `query` | string | yes | — | — | Search query, e.g. "web framework" or "machine learning" |
| `language` | string | no | — | — | Programming language, e.g. "Python" or "Jupyter Notebook" |
| `sort` | one of `stars`, `forks`, `updated` | no | `stars` | — | Sort order, highest first |
| `max_results` | integer | no | `10` | 1 to 30 | Maximum repositories to return |
| `include_readme` | boolean | no | `False` | — | Also fetch the README of the top result only (one more request against the rate limit) |

## map_website

Map and explore websites with different modes for different use cases.

| Parameter | Type | Required | Default | Limits | Meaning |
|---|---|---|---|---|---|
| `url` | string | yes | — | — | Website URL to traverse |
| `mode` | one of `research`, `docs`, `map` | no | `research` | — | Traversal mode - "research" (general), "docs" (documentation), "map" (structure) |
| `max_pages` | integer | no | `5` | 1 to 50 | Maximum number of pages to traverse |
| `max_depth` | integer | no | `2` | 0 to 3 | Maximum depth for mapping mode |
| `generate_llms_txt` | boolean | no | `False` | — |  |

## news_aggregation

Aggregate news from multiple sources concurrently.

| Parameter | Type | Required | Default | Limits | Meaning |
|---|---|---|---|---|---|
| `query` | string | yes | — | 1 to 500 characters | News search query |
| `max_results` | integer | no | `10` | 1 to 50 | Maximum unique articles to return |
| `language` | string | no | `en` | — | Two-letter language code, used by Google News |
| `country` | string | no | `US` | — | Two-letter country code, used by Google News |
| `time_range` | one of `anytime`, `day`, `week`, `month` | no | `anytime` | — | How recent articles must be. DuckDuckGo News has no freshness filter and ignores it |

## research_topic

End-to-end deterministic research workflow. One tool, two modes:

| Parameter | Type | Required | Default | Limits | Meaning |
|---|---|---|---|---|---|
| `topic` | string | yes | — | 2 to 300 characters | Subject of the research. A topic or question in `topic` mode (e.g. 'transformer attention'); an entity name in `entity` mode (e.g. 'OpenAI', 'FastMCP', 'Linus Torvalds'). |
| `mode` | one of `topic`, `entity` | no | `topic` | — | topic - search + fetch + extract findings from top sources. entity - profile a named entity by fanning out across web, news, GitHub, social, and academic sources in parallel. Returns a unified multi-section report. |
| `sources` | list of string | no | — | at most 20 items | topic mode only: override the search step with these specific URLs, at most 20. Ignored in entity mode. |
| `max_sources` | integer | no | `5` | 1 to 20 | Upper bound on sources per section. |
| `include_analysis` | boolean | no | `True` | — | topic mode only: run key-findings extraction on retrieved content. |

## scientific_research

Scientific research tool for academic papers and datasets.

| Parameter | Type | Required | Default | Limits | Meaning |
|---|---|---|---|---|---|
| `operation` | one of `academic_search`, `dataset_discovery` | yes | — | — | Operation type: 'academic_search' or 'dataset_discovery' |
| `query` | string | yes | — | 1 to 500 characters | Search query |
| `max_results` | integer | no | `10` | 1 to 50 | Maximum results to return |
| `sources` | list of one of `openalex`, `crossref`, `arxiv`, `pubmed`, `europepmc`, `kaggle`, `huggingface`, `zenodo` | no | — | — | Sources to query. academic_search: openalex, crossref, arxiv, pubmed, europepmc (default: openalex, crossref, arxiv). dataset_discovery: kaggle, huggingface, zenodo (default: all three). |

## social_search

Search across social platforms and communities for discussions and content.

| Parameter | Type | Required | Default | Limits | Meaning |
|---|---|---|---|---|---|
| `query` | string | yes | — | 1 to 500 characters | What to search for |
| `platforms` | list of one of `reddit`, `hackernews`, `devto`, `stackoverflow`, `bluesky`, `lobsters` | no | — | at least 1 item | Platforms to search in parallel. Default: hackernews, stackoverflow, bluesky, lobsters. devto and reddit are searched only when asked for; asking for reddit can add up to 30 seconds |
| `max_results_per_platform` | integer | no | `10` | 1 to 50 | Maximum results per platform |
| `max_results` | integer | no | `0` | 0 to 50 | When above 0, replaces max_results_per_platform (still per platform) |
| `reddit_subreddit` | string | no | `all` | at most 50 characters | Subreddit to search, without 'r/'; 'all' does not restrict the search to one |
| `time_filter` | one of `all`, `day`, `week`, `month`, `year` | no | `all` | — | Filters Reddit's archive by post date; applies to Reddit only. The archive is weeks to months behind, so recent windows (day, week, month) usually return nothing |
| `stackoverflow_site` | string | no | `stackoverflow` | at most 60 characters | Stack Exchange site id (stackoverflow, serverfault, askubuntu, superuser, ...) |

## web_search

Concurrent multi-engine web search across DuckDuckGo, Bing and Wikipedia. Results are deduplicated and merged; failures on any single engine do not block the others.

| Parameter | Type | Required | Default | Limits | Meaning |
|---|---|---|---|---|---|
| `query` | string | yes | — | 2 to 500 characters | Search query string |
| `num_results` | integer | no | `10` | 1 to 20 | Number of results per engine |
| `extract_content` | boolean | no | `False` | — | Read each result page and add an excerpt (first 500 characters of its text) to the result. Slower; pages that cannot be read get no excerpt, and the report says how many were not read in time. |
