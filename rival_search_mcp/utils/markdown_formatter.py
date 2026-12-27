"""
Utilities for formatting tool outputs as clean markdown.
"""

import re
from datetime import UTC, datetime
from typing import Any

from rival_search_mcp.core.quality import summarize_quality

_FENCE_RUN = re.compile(r"`{3,}|~{3,}")


def _defuse(text: Any) -> str:
    """Stop external text from opening a code fence or an HTML comment, which
    would swallow the rest of the report."""
    escaped = _FENCE_RUN.sub(lambda m: "".join("\\" + ch for ch in m.group(0)), str(text or ""))
    return escaped.replace("<!--", "&lt;!--")


def _inline(text: Any) -> str:
    """External text on one line, so it cannot start a block of its own."""
    return _defuse(" ".join(str(text or "").split()))


def _fenced(text: str) -> str:
    """`text` in a code block whose fence is longer than any fence inside it."""
    longest = max((len(run) for run in re.findall(r"`{3,}", text)), default=2)
    fence = "`" * (longest + 1)
    return f"{fence}\n{text}\n{fence}"


def _confidence_line(confidence: dict[str, Any] | None) -> str:
    if not confidence:
        return ""
    level = confidence.get("confidence", "unknown")
    badge = {"high": "🟢", "medium": "🟡", "low": "🔴", "none": "⚪"}.get(level, "⚪")
    return (
        f"**{badge} Confidence:** {level} "
        f"(mean score {confidence.get('mean_score', 0)}/100, "
        f"{confidence.get('independent_domains', 0)} independent sources)\n\n"
    )


def _quality_line(item: dict[str, Any]) -> str:
    quality = item.get("quality")
    if not quality:
        return ""
    line = f"**Quality:** {quality.get('score', 0)}/100 ({quality.get('tier', '?')})"
    corroboration = (quality.get("signals") or {}).get("corroboration")
    if corroboration:
        line += f" · corroborated by {corroboration} other source(s)"
    return line + "\n\n"


def _source_notes(failures: list[dict[str, str]]) -> str:
    if not failures:
        return ""
    lines = "".join(f"- **{f['source']}** could not be read: {f['reason']}\n" for f in failures)
    return f"## Source notes\n\n{lines}\n"


def _paper_and_dataset_sources(items: list[dict[str, Any]]) -> str:
    """' from a, b' naming the providers that actually returned something."""
    names = sorted({str(item.get("source", "")).split(":")[0] for item in items} - {""})
    return f" from {', '.join(names)}" if names else ""


def _human_size(size_bytes: float) -> str:
    size = float(size_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _reddit_section(posts: list[dict[str, Any]]) -> str:
    """Archived Reddit posts, each led by its date. The links are not offered
    for retrieval: Reddit answers that with its login page."""
    section = (
        "## Reddit Results\n\n"
        "Past posts from a public archive, not current threads. Each link is for "
        "you to open in a browser: retrieving it returns Reddit's login page, not "
        "the thread.\n\n"
    )
    for number, post in enumerate(posts, 1):
        created = post.get("created_utc")
        posted = (
            f"{datetime.fromtimestamp(float(created), tz=UTC):%Y-%m-%d}"
            if created
            else "date unknown"
        )
        section += f"### {number}. [{posted}] r/{post['subreddit']}: {_inline(post['title'])}\n\n"
        section += _quality_line(post)
        section += (
            f"**Posted:** {posted} | **Score:** {post['score']} | "
            f"**Comments:** {post['num_comments']} | **Author:** u/{_inline(post['author'])}\n\n"
        )
        body = post.get("selftext", "")
        if body:
            section += f"{_inline(body[:200])}{'...' if len(body) > 200 else ''}\n\n"
        section += f"[🔗 Open on Reddit]({post['url']})\n\n---\n\n"
    return section


def format_social_media_markdown(query: str, results: dict[str, Any]) -> str:
    """Format social search results as clean markdown."""
    output = f"# 💬 Social Search Results for: *{query}*\n\n"

    confidence = results.get("_confidence")
    results = {name: r for name, r in results.items() if name != "_confidence"}
    total_results = sum(r.get("count", 0) for r in results.values())
    platforms = [p for p, r in results.items() if r.get("count", 0) > 0]

    output += f"**Found {total_results} results** across {len(platforms)} platforms\n\n"
    output += _confidence_line(confidence)
    output += _source_notes(
        [
            {"source": name, "reason": r.get("reason", "")}
            for name, r in results.items()
            if r.get("status") == "failed"
        ]
    )
    output += "---\n\n"

    if total_results > 0:
        output += "💡 **Next Steps:**\n"
        output += (
            "- Discussion pages on some sites require sign-in and cannot be retrieved; "
            "`content_operations` works on links to public pages\n"
        )
        output += (
            '- Use `content_operations(operation="find_conflicts")` to surface '
            "disagreements between sources\n\n"
        )
        output += "---\n\n"

    if "reddit" in results and results["reddit"].get("results"):
        output += _reddit_section(results["reddit"]["results"])

    if "hackernews" in results and results["hackernews"].get("results"):
        output += "## Hacker News Results\n\n"
        for i, story in enumerate(results["hackernews"]["results"], 1):
            output += f"### {i}. {_inline(story['title'])}\n\n"
            output += _quality_line(story)
            output += f"**Points:** {story['points']} | **Comments:** {story['num_comments']} | **By:** {story['author']}\n\n"
            if story.get("url"):
                output += f"[🔗 Article]({story['url']}) | "
            output += f"[💬 Discussion]({story['hn_url']})\n\n"
            output += "---\n\n"

    if "devto" in results and results["devto"].get("results"):
        output += "## Dev.to Results\n\n"
        for i, article in enumerate(results["devto"]["results"], 1):
            output += f"### {i}. {_inline(article['title'])}\n\n"
            output += _quality_line(article)
            output += f"**By:** {article['user']} | **Reactions:** {article['public_reactions_count']} | **Comments:** {article['comments_count']}\n\n"
            if article.get("description"):
                output += f"{_inline(article['description'])}\n\n"
            output += f"**Tags:** {', '.join(article['tag_list'][:5])}\n\n"
            output += f"[🔗 Read Article]({article['url']})\n\n"
            output += "---\n\n"

    if "stackoverflow" in results and results["stackoverflow"].get("results"):
        output += "## Stack Overflow Results\n\n"
        for i, q in enumerate(results["stackoverflow"]["results"], 1):
            output += f"### {i}. {_inline(q['title'])}\n\n"
            output += _quality_line(q)
            stats = (
                f"**Score:** {q.get('score', 0)} | "
                f"**Answers:** {q.get('answer_count', 0)} | "
                f"**Views:** {q.get('view_count', 0)}"
            )
            if q.get("accepted_answer_id"):
                stats += " | ✅ **Accepted answer**"
            output += stats + "\n\n"
            if q.get("author"):
                output += f"**By:** {q['author']}\n\n"
            if q.get("tags"):
                output += f"**Tags:** {', '.join(q['tags'][:5])}\n\n"
            output += f"[🔗 View Question]({q['url']})\n\n"
            output += "---\n\n"

    if "bluesky" in results and results["bluesky"].get("results"):
        output += "## Bluesky Results\n\n"
        for i, post in enumerate(results["bluesky"]["results"], 1):
            display = post.get("author_display_name") or post.get("author_handle", "")
            handle = post.get("author_handle", "")
            output += f"### {i}. {_inline(display)} (@{handle})\n\n"
            output += _quality_line(post)
            output += f"{_inline(post.get('text', ''))}\n\n"
            output += (
                f"**♥ {post.get('like_count', 0)} · "
                f"🔁 {post.get('repost_count', 0)} · "
                f"💬 {post.get('reply_count', 0)}**\n\n"
            )
            if post.get("url"):
                output += f"[🔗 View Post]({post['url']})\n\n"
            output += "---\n\n"

    if "lobsters" in results and results["lobsters"].get("results"):
        output += "## Lobste.rs Results\n\n"
        for i, story in enumerate(results["lobsters"]["results"], 1):
            output += f"### {i}. {_inline(story['title'])}\n\n"
            output += _quality_line(story)
            output += (
                f"**Score:** {story.get('score', 0)} | "
                f"**Comments:** {story.get('comments_count', 0)}\n\n"
            )
            if story.get("tags"):
                output += f"**Tags:** {', '.join(story['tags'][:5])}\n\n"
            if story.get("byline"):
                output += f"*{_inline(story['byline'])}*\n\n"
            if story.get("url"):
                output += f"[🔗 Link]({story['url']})"
                if story.get("comments_url"):
                    output += f" | [💬 Discussion]({story['comments_url']})"
                output += "\n\n"
            elif story.get("comments_url"):
                output += f"[💬 Discussion]({story['comments_url']})\n\n"
            output += "---\n\n"

    output += f"*Search completed on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*"
    return output


def format_news_markdown(
    query: str,
    articles: list[dict[str, Any]],
    time_range: str,
    confidence: dict[str, Any] | None = None,
    failures: list[dict[str, str]] | None = None,
) -> str:
    """Format news aggregation results as clean markdown.

    `confidence` is the aggregate summary from
    ``core.quality.summarize_quality``. When present, a
    trust-signal header is rendered; per-article `quality` blocks are
    folded into each item's metadata. `failures` lists the sources that
    could not be read.
    """
    output = f"# 📰 News Search Results for: *{query}*\n\n"
    output += f"**Found {len(articles)} news articles**\n\n"
    if time_range != "anytime":
        output += f"**Time Range:** {time_range}\n\n"

    output += _confidence_line(confidence)
    output += _source_notes(failures or [])
    output += "---\n\n"

    if len(articles) > 0:
        output += "💡 **Next Steps:**\n"
        output += "- Use `content_operations` to retrieve full article content\n"
        output += "- Use `document_analysis` if articles link to PDFs\n"
        output += '- Use `content_operations(operation="score")` to rate the returned URLs\n\n'
        output += "---\n\n"

    for i, article in enumerate(articles, 1):
        output += f"## {i}. {_inline(article.get('title', 'Untitled'))}\n\n"
        output += _quality_line(article)

        if article.get("source"):
            output += f"**Source:** {_inline(article['source'])}"
        if article.get("published"):
            output += f" | **Published:** {article['published']}"
        output += "\n\n"

        if article.get("description"):
            output += f"{_inline(article['description'])}\n\n"

        output += f"[🔗 Read Article]({article.get('url', '#')})\n\n"
        output += "---\n\n"

    output += f"*News search completed on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*"
    return output


def format_github_markdown(query: str, repositories: list[dict[str, Any]]) -> str:
    """Format GitHub repository search results as clean markdown."""
    output = f"# 🐙 GitHub Repository Search: *{query}*\n\n"
    output += f"**Found {len(repositories)} repositories**\n\n"
    if any(repo.get("quality") for repo in repositories):
        output += _confidence_line(summarize_quality(repositories))
    output += "---\n\n"

    if len(repositories) > 0:
        output += "💡 **Next Steps:**\n"
        output += "- Use `content_operations` to retrieve README files from repo URLs\n"
        output += "- Use `map_website` to explore repository documentation\n"
        output += '- Use `research_topic(mode="entity")` for a unified cross-source profile\n\n'
        output += "---\n\n"

    for i, repo in enumerate(repositories, 1):
        output += f"## {i}. {repo.get('name', 'Unknown')}\n\n"
        output += _quality_line(repo)

        if repo.get("description"):
            output += f"{_inline(repo['description'])}\n\n"

        # Stats
        output += f"**⭐ Stars:** {repo.get('stars', 0)} | "
        output += f"**🔀 Forks:** {repo.get('forks', 0)} | "
        output += f"**Language:** {repo.get('language', 'N/A')} | "
        output += f"**Issues:** {repo.get('open_issues', 0)}\n\n"

        if repo.get("topics"):
            output += f"**Topics:** {', '.join(repo['topics'][:5])}\n\n"

        output += f"**Updated:** {repo.get('updated_at', 'Unknown')}\n\n"

        if repo.get("readme"):
            preview = _fenced(repo["readme"][:300] + "...")
            output += f"**README Preview:**\n{preview}\n\n"

        output += f"[🔗 View on GitHub]({repo.get('url', '#')})\n\n"
        output += "---\n\n"

    output += f"*Search completed on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*"
    return output


def format_academic_search_markdown(results: dict[str, Any]) -> str:
    """Format academic search results as clean markdown."""
    query = results.get("query", "")
    papers = results.get("results", [])
    metadata = results.get("metadata", {})

    output = f"# 🔬 Academic Search Results for: *{query}*\n\n"
    output += f"**Found {len(papers)} papers**{_paper_and_dataset_sources(papers)}\n\n"
    output += _confidence_line(metadata.get("confidence"))
    output += "---\n\n"

    if len(papers) > 0:
        output += "💡 **Next Steps:**\n"
        output += "- Use `document_analysis` to extract text from PDF links\n"
        output += "- Use `content_operations` to retrieve paper pages\n"
        output += "- Use `document_analysis` on PDF links for full text\n\n"
        output += "---\n\n"

    # Papers
    for i, paper in enumerate(papers, 1):
        output += f"## {i}. {_inline(paper.get('title', 'Untitled'))}\n\n"
        output += _quality_line(paper)

        # Authors
        authors = paper.get("authors", [])
        if authors:
            # Handle both string and dict formats
            author_names = []
            for author in authors:
                if isinstance(author, dict):
                    author_names.append(author.get("name", ""))
                else:
                    author_names.append(str(author))

            author_names = [name for name in author_names if name]  # Filter empty names

            if author_names:
                if len(author_names) <= 3:
                    author_str = ", ".join(author_names)
                else:
                    author_str = ", ".join(author_names[:3]) + " et al."
                output += f"**Authors:** {_inline(author_str)}\n\n"

        # Basic info
        info_parts = []
        if paper.get("year"):
            info_parts.append(f"**Year:** {paper.get('year')}")
        if paper.get("venue"):
            info_parts.append(f"**Venue:** {_inline(paper.get('venue'))}")
        if paper.get("citationCount"):
            info_parts.append(f"**Citations:** {paper.get('citationCount')}")

        if info_parts:
            output += " | ".join(info_parts) + "\n\n"

        # Abstract (truncated if too long)
        abstract = _inline(paper.get("abstract", ""))
        if abstract:
            if len(abstract) > 500:
                abstract = abstract[:500] + "..."
            output += f"**Abstract:** {abstract}\n\n"

        # Links
        links = []
        if paper.get("url"):
            links.append(f"[📄 Paper]({paper.get('url')})")
        if paper.get("pdf_url"):
            links.append(f"[📕 PDF]({paper.get('pdf_url')})")

        if links:
            output += " | ".join(links) + "\n\n"

        output += "---\n\n"

    output += f"*Search completed on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*"

    return output.strip()


def format_dataset_discovery_markdown(results: dict[str, Any]) -> str:
    """Format dataset discovery results as clean markdown."""
    query = results.get("query", "")
    datasets = results.get("datasets", [])
    metadata = results.get("metadata", {})

    output = f"# 📊 Dataset Discovery Results for: *{query}*\n\n"
    output += f"**Found {len(datasets)} datasets**{_paper_and_dataset_sources(datasets)}\n\n"
    output += _confidence_line(metadata.get("confidence"))
    output += "---\n\n"

    # Datasets
    for i, dataset in enumerate(datasets, 1):
        output += f"## {i}. {_inline(dataset.get('title', 'Untitled Dataset'))}\n\n"
        output += _quality_line(dataset)

        # Owner/Source (HuggingFace calls the owner "author")
        owner = _inline(dataset.get("owner_name") or dataset.get("author"))
        source = dataset.get("source", "")
        if owner:
            output += f"**Owner:** {owner} ({source})\n\n"
        elif source:
            output += f"**Source:** {source}\n\n"

        # Description
        description = _inline(dataset.get("description", ""))
        if description:
            if len(description) > 300:
                description = description[:300] + "..."
            output += f"**Description:** {description}\n\n"

        # Basic info
        info_parts = []
        if dataset.get("size_bytes"):
            info_parts.append(f"**Size:** {_human_size(dataset['size_bytes'])}")
        if dataset.get("license"):
            info_parts.append(f"**License:** {dataset.get('license')}")

        if info_parts:
            output += " | ".join(info_parts) + "\n\n"

        # Stats
        stats_parts = []
        downloads = dataset.get("download_count", dataset.get("downloads"))
        if downloads is not None:
            stats_parts.append(f"📥 {downloads} downloads")
        if dataset.get("vote_count") is not None:
            # Zenodo's figure under this key is its unique view count.
            label = "👀 {} views" if source == "zenodo" else "👍 {} upvotes"
            stats_parts.append(label.format(dataset["vote_count"]))
        if dataset.get("likes") is not None:
            stats_parts.append(f"❤ {dataset['likes']} likes")

        if stats_parts:
            output += " | ".join(stats_parts) + "\n\n"

        if dataset.get("url"):
            output += f"[🔗 View Dataset]({dataset['url']})\n\n"

        # Tags
        tags = dataset.get("tags", [])
        if tags:
            tag_str = " ".join(f"`{_inline(tag)}`" for tag in tags[:5])
            output += f"**Tags:** {tag_str}\n\n"

        output += "---\n\n"

    output += f"*Search completed on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*"

    return output.strip()


_DESCRIPTION_CHARS = 200


def format_multi_search_markdown(results: dict[str, Any]) -> str:
    """Format web search results: one merged, de-duplicated list, then which
    engines answered and which could not be read."""
    summary = results.get("summary", {})
    query = results.get("query") or summary.get("query", "")
    merged = results.get("merged_results", [])
    answered = sorted(
        name for name, data in results.get("results", {}).items() if data.get("status") == "success"
    )

    output = f"# 🔍 Search Results for: *{_inline(query)}*\n\n"
    output += f"**Total Results:** {len(merged)} unique, from {len(answered)} engine(s)"
    if answered:
        output += f" ({', '.join(answered)})"
    output += "\n\n"
    output += _confidence_line(summary.get("confidence"))
    output += "---\n\n"

    for position, result in enumerate(merged, 1):
        output += f"### {position}. {_inline(result.get('title') or 'Untitled')}\n\n"

        description = _inline(result.get("description"))
        if len(description) > _DESCRIPTION_CHARS:
            description = description[:_DESCRIPTION_CHARS] + "..."
        if description:
            output += f"{description}\n\n"

        output += _quality_line(result)

        # Present only when the caller asked for extract_content.
        excerpt = result.get("excerpt")
        if excerpt:
            output += f"**Excerpt:**\n\n{_fenced(excerpt)}\n\n"

        url = result.get("url")
        if url:
            output += f"[🔗 Visit Page]({url}) · via {result.get('engine', 'unknown')}\n\n"

        output += "---\n\n"

    output += _source_notes(results.get("failed_sources", []))
    output += f"*Search completed on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*"

    return output.strip()


def format_research_analysis_markdown(results: dict[str, Any], tool_name: str = "Research") -> str:
    """Format research/analysis results as clean markdown."""
    if results.get("status") != "success":
        return f"❌ **Error:** {results.get('error', 'Unknown error occurred')}"

    topic = results.get("topic", "")
    output = f"# 📋 {tool_name} Analysis: *{topic}*\n\n"

    # Summary
    summary = results.get("summary", "")
    if summary:
        output += f"## Summary\n\n{_defuse(summary)}\n\n"

    # Key findings
    findings = results.get("key_findings", [])
    if findings:
        output += "## Key Findings\n\n"
        for i, finding in enumerate(findings, 1):
            output += f"{i}. {_inline(finding)}\n"
        output += "\n"

    # Sources
    sources = results.get("sources", [])
    if sources:
        output += "## Sources\n\n"
        for i, source in enumerate(sources, 1):
            title = _inline(source.get("title", "Untitled"))
            url = source.get("url", "")
            if url:
                output += f"{i}. [{title}]({url})\n"
            else:
                output += f"{i}. {title}\n"
        output += "\n"

    # Additional sections
    for section_name, section_data in results.items():
        if section_name not in [
            "status",
            "topic",
            "summary",
            "key_findings",
            "sources",
            "timestamp",
        ]:
            if isinstance(section_data, list) and section_data:
                output += f"## {section_name.replace('_', ' ').title()}\n\n"
                for item in section_data:
                    output += f"- {_inline(item)}\n"
                output += "\n"
            elif isinstance(section_data, str) and section_data:
                heading = section_name.replace("_", " ").title()
                output += f"## {heading}\n\n{_defuse(section_data)}\n\n"

    output += f"*Analysis completed on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*"

    return output.strip()


def format_traversal_markdown(results: dict[str, Any]) -> str:
    """Format website traversal results as clean markdown."""
    if not results.get("success"):
        return f"❌ **Error:** {results.get('summary', 'Unknown error occurred')}"

    url = results.get("source", "")
    mode = results.get("mode", "research")
    pages = results.get("pages", [])
    total_pages = results.get("total_pages", 0)

    output = f"# 🌐 Website Traversal Results: {url}\n\n"
    output += f"**Mode:** {mode.title()} | **Pages Traversed:** {total_pages}\n\n"
    output += f"{results.get('summary', '')}\n\n"
    output += "---\n\n"

    # Pages
    for i, page in enumerate(pages, 1):
        title = page.get("title", "Untitled Page")
        page_url = page.get("url", "")
        depth = page.get("depth", 0)
        content = page.get("content", "")

        output += f"## {i}. {_inline(title)}\n\n"
        output += f"**URL:** [{page_url}]({page_url})\n"
        output += f"**Depth:** {depth}\n\n"

        # Content preview (first 500 chars)
        if content:
            preview = content[:500] + "..." if len(content) > 500 else content
            output += f"**Content Preview:**\n\n{_fenced(preview)}\n\n"

        output += "---\n\n"

    # LLMs.txt if available
    if results.get("llms_txt"):
        output += "## 📄 LLMs.txt Generated\n\n"
        output += "A structured documentation file has been generated for LLM consumption.\n\n"

    output += f"*Traversal completed on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*"

    return output.strip()


def format_document_markdown(result: dict[str, Any], summary_length: int = 500) -> str:
    """Format document analysis results as clean markdown."""
    doc_type = result.get("document_type", "document").upper()
    output = f"# 📄 Document Analysis ({doc_type})\n\n"

    if result.get("status") == "error":
        return output + f"❌ **Error:** {result.get('error', 'Unknown error')}"

    output += f"**URL:** {result.get('url', 'Unknown')}\n\n"
    output += f"**Status:** {result.get('status', 'Unknown').title()}\n\n"
    output += "---\n\n"

    # Document info
    output += "## Document Information\n\n"
    output += f"- **Document Type:** {result.get('document_type', 'Unknown').upper()}\n"

    if result.get("total_pages"):
        output += f"- **Total Pages:** {result.get('total_pages', 0)}\n"
        output += f"- **Pages Extracted:** {result.get('pages_extracted', 0)}\n"

    if result.get("paragraphs"):
        output += f"- **Paragraphs:** {result.get('paragraphs', 0)}\n"

    if result.get("lines"):
        output += f"- **Lines:** {result.get('lines', 0)}\n"

    if result.get("image_size"):
        output += f"- **Image Size:** {result.get('image_size')}\n"

    if result.get("ocr_used"):
        output += "- **OCR Used:** Yes ✨\n"

    output += f"- **Text Length:** {result.get('text_length', 0)} characters\n\n"

    # Metadata
    if result.get("metadata"):
        meta = result["metadata"]
        output += "## Metadata\n\n"
        if meta.get("title"):
            output += f"- **Title:** {meta['title']}\n"
        if meta.get("author"):
            output += f"- **Author:** {meta['author']}\n"
        if meta.get("subject"):
            output += f"- **Subject:** {meta['subject']}\n"
        output += "\n"

    # Text preview
    if result.get("text"):
        text = result["text"]
        preview = text[:summary_length] if len(text) > summary_length else text
        output += "## Text Content Preview\n\n"
        output += f"{_fenced(preview)}\n\n"
        if len(text) > summary_length:
            output += f"*Showing first {summary_length} characters of {len(text)} total*\n\n"

    output += "---\n\n"
    output += f"*Analysis completed on {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*"
    return output
