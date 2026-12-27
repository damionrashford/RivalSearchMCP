---
name: rival-search-mcp
description: 'Use this skill when the user wants something looked up, researched or verified on the live internet and the answer should rest on sources: searching the web, news, forums and community sites, GitHub, or academic papers and datasets; reading a web page, PDF, Word file or image from a URL; mapping a website; comparing sources that disagree; or checking that links are alive. Use it even when the user never says "research", for example "what are people saying about X", "find papers on Y", "is this claim true", "summarise this article", "who else makes Z" or "what changed this week in W". It covers how to drive the RivalSearchMCP tools well: which tool to start with, how to read a source that failed, how far to trust a result, and what the server refuses. Not for questions that need no outside information, and not for pages behind a login.'
license: MIT
compatibility: Needs network access. Uses the RivalSearchMCP tools directly when that server is connected. Otherwise runs the bundled client with uv (Python 3.11 or later).
---

# RivalSearchMCP

RivalSearchMCP searches and reads the public internet. It returns what it found, a quality score for each result, and the sources it could not reach. No model runs inside it: it gathers, and you judge and write the answer.

## Calling the tools

If tools named `web_search`, `content_operations` and the others below are in your tool list, call them directly. That is the normal case when this skill came from the server.

If they are not, run the bundled client from this skill's folder:

```bash
uv run scripts/cli.py call-tool web_search --query "open source vector databases" --num-results 5
```

A list or object argument is passed as a JSON string, for example `--platforms '["hackernews","lobsters"]'`. `uv run scripts/cli.py list-tools` prints the tools the server offers.

## Where to start

| The user wants | Start with |
|---|---|
| A general answer from the web | `web_search` |
| Opinions, experience, community discussion | `social_search` |
| What happened recently | `news_aggregation`, with `time_range` |
| Code, libraries, projects | `github_search` |
| Papers | `scientific_research` with `operation="academic_search"` |
| Datasets | `scientific_research` with `operation="dataset_discovery"` |
| The text of one web page | `content_operations` with `operation="retrieve"` |
| A PDF, Word file or image at a URL | `document_analysis` |
| The pages of one site | `map_website` |
| A first pass on a topic in one call | `research_topic` |
| A profile of a company, project or person | `research_topic` with `mode="entity"` |

## A research pass

1. Search with the one tool that fits. Ask for few results; five is usually enough.
2. Read the "Source notes" in the result before you trust the list (see Gotchas).
3. Choose the two to four results worth reading, by quality score and by whether they are primary sources, and `retrieve` each one.
4. If two sources disagree on a fact, pass their URLs to `content_operations` with `operation="find_conflicts"`. Add `claim` to test one specific statement.
5. Write the answer from what you read. Cite the URLs, and say which sources could not be reached.

## Gotchas

- **A failed source is not an empty one.** "Source notes" names every source that could not be read on this call, with the reason: blocked, timed out or rate limited. The results from the other sources still stand. Do not report that nothing was found when the notes show failures. Say which sources were unavailable, then try another tool or repeat the call later.
- **Search returns links and snippets, not pages.** `web_search` reads the result pages only when `extract_content` is true, and then gives a short excerpt of each. To read a page properly, `retrieve` it.
- **An error is an answer.** A tool that cannot do its job returns an error that says why and what to change. There is no empty success to interpret. Read the message before retrying: repeating a refused request fails the same way.
- **Only public web addresses are fetched.** `localhost`, private network addresses and anything other than `http` or `https` are refused. Do not retry. Ask for a public URL, or, if the user can paste the text, use `content_operations` with `operation="analyze"`.
- **Calls are time-boxed.** A call ends after two minutes. Tools that crawl or read several sources stop earlier and return what they have, marked as partial. Several small calls work better than one large one.
- **Reddit is an archive, and only on request.** Reddit does not serve unauthenticated clients, so `social_search` reads a public archive of it, and only when `reddit` is named in `platforms`. The archive is weeks to months behind and slow to answer, so it finds past discussion, not current threads, and its scores are as recorded when archived. A Reddit link cannot be retrieved either: it returns Reddit's sign-in page. Give the link to the user to open.
- **Quality scores tell you how much to check.** Every result has a score and the set has a confidence level. Low confidence means few independent sources agree: cross-check with another tool before stating the finding as fact.
- **`research_topic` in topic mode depends on its search step.** If the error says the search failed, call it again with `sources` set to URLs you already have.
- **`scientific_research` sources belong to one operation.** Use paper sources with `academic_search` and dataset sources with `dataset_discovery`. Mixing them is an error.
- **GitHub limits unauthenticated search.** When the limit is reached, the error says when it resets. Do not loop.
- **Pages behind a login, a paywall or heavy scripting come back thin or not at all.** Say so. Do not fill the gap from memory.

## Reference

Read [references/tools.md](references/tools.md) when you need a parameter's exact name, default or limit, and always before you use a flag with the bundled client for the first time. It is generated from the server, so it matches what the server accepts.
