# RivalSearchMCP

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg?style=for-the-badge)](LICENSE)
![MCP Server](https://img.shields.io/badge/MCP-Server-blue?style=for-the-badge)
![Python](https://img.shields.io/badge/Python-3.11--3.14-3776AB?logo=python&logoColor=white&style=for-the-badge)
![FastMCP](https://img.shields.io/badge/FastMCP-4.2+-green?style=for-the-badge)
[![LinkedIn](https://img.shields.io/badge/LinkedIn-Connect-blue?logo=linkedin&style=for-the-badge)](https://www.linkedin.com/in/damion-rashford)

![GitHub Stars](https://img.shields.io/github/stars/damionrashford/RivalSearchMCP?style=social)
![GitHub Forks](https://img.shields.io/github/forks/damionrashford/RivalSearchMCP?style=social)
![GitHub Issues](https://img.shields.io/github/issues/damionrashford/RivalSearchMCP?style=social)
![Last Commit](https://img.shields.io/github/last-commit/damionrashford/RivalSearchMCP?style=social)
![Visitor Count](https://visitor-badge.laobi.icu/badge?page_id=damionrashford.RivalSearchMCP)

**Deterministic research MCP server — web + social + academic + news + code + docs, all in one place. No API keys, no in-server LLM, structured outputs for agent chaining.**

> 🆓 **100% Free & Open Source** — No API keys or subscriptions. Every source the server uses answers without credentials.

## What It Does

RivalSearchMCP is a FastMCP 4 server exposing **9 specialized tools** that search, fetch, score, and compare information across:

- **3 web search engines** (Bing, DuckDuckGo, Wikipedia) — concurrent, deduplicated
- **6 social platforms** — Hacker News, Stack Overflow, Bluesky and Lobste.rs by default; Dev.to and Reddit on request. No authentication. Reddit does not serve unauthenticated clients, so its posts come from a public archive that is weeks to months behind
- **3 news sources** (Google News, Bing News, DuckDuckGo News) — with time-range filtering
- **5 academic databases** (OpenAlex, CrossRef, arXiv, PubMed, Europe PMC) + **3 dataset hubs** (Kaggle, Hugging Face, Zenodo)
- **GitHub repositories** through GitHub's public search
- **Documents** (PDF, Word, text, images) with OCR that runs inside the server, no model download
- **Website traversal** with research, docs, and mapping modes

**No LLM runs inside the server.** Every tool returns deterministic, auditable output — the caller's model does the synthesis. A source that cannot be reached is named in the result, so a failed source is never mistaken for one with no results, and a tool that cannot do its job returns an error that says why.

## ✅ Why It's Useful

- **One connection, nine tools** — no need to wire up separate MCP servers per source
- **Auto-quality scoring** — every result carries a tier/freshness/corroboration/citation score (0-100) and every multi-result response carries an aggregate confidence signal
- **Conflict detection** — `content_operations find_conflicts` surfaces numeric, date, and polarity disagreements across sources as a first-class signal instead of averaging them away
- **Entity profiles** — `research_topic(mode="entity")` fans out to 8 sources in parallel and returns a unified report with confidence
- **Built for a serverless host** — every tool finishes within two minutes and returns partial results rather than being cut off; each source has its own short deadline; only public web addresses are fetched; response sizes are capped

## 💡 Example Query

Once connected, try asking your AI assistant:

> "Use RivalSearchMCP to research FastAPI vs Django. Run `research_topic` on both, aggregate recent news, check Reddit and Hacker News discussions, search GitHub for activity, look for academic papers, score the top sources, and flag any conflicts between them."

## 📦 How to Get Started

RivalSearchMCP runs as a **remote MCP server** hosted on FastMCP. Just follow the steps below to install, and go.

### Connect to Live Server

[![Install MCP Server](https://cursor.com/deeplink/mcp-install-dark.svg)](https://cursor.com/en-US/install-mcp?name=RivalSearchMCP&config=eyJ1cmwiOiJodHRwczovL1JpdmFsU2VhcmNoTUNQLmZhc3RtY3AuYXBwL21jcCJ9)

Or add this configuration manually:

**For Cursor:**
```json
{
  "mcpServers": {
    "RivalSearchMCP": {
      "url": "https://RivalSearchMCP.fastmcp.app/mcp"
    }
  }
}
```

**For Claude Desktop:**
- Go to Settings → Add Remote Server
- Enter URL: `https://RivalSearchMCP.fastmcp.app/mcp`

**For VS Code:**
- Add the above JSON to your `.vscode/mcp.json` file

**For Claude Code:**
- Use the built-in MCP management: `claude mcp add RivalSearchMCP --url https://RivalSearchMCP.fastmcp.app/mcp`

### Local Installation with FastMCP CLI

**Prerequisites:**
```bash
# Install UV (modern Python package manager)
curl -LsSf https://astral.sh/uv/install.sh | sh

# Install FastMCP CLI (optional but recommended)
uv tool install fastmcp
```

**Method 1: One-Command Install (Easiest)**
```bash
# Clone repository
git clone https://github.com/damionrashford/RivalSearchMCP.git
cd RivalSearchMCP

# Install directly to your MCP client:
fastmcp install claude-desktop server.py   # For Claude Desktop
fastmcp install cursor server.py           # For Cursor
fastmcp install claude-code server.py      # For Claude Code
```

**Method 2: Quick Run (No Installation)**
```bash
git clone https://github.com/damionrashford/RivalSearchMCP.git
cd RivalSearchMCP

# Run directly with FastMCP CLI
fastmcp run server.py  # Auto-detects entrypoint, uses STDIO

# Or run in HTTP mode for testing
fastmcp run server.py --transport http --port 8000   # binds to 127.0.0.1
```

**Method 3: Development with Inspector**
```bash
# Run with MCP Inspector for testing
fastmcp dev server.py
```

**Method 4: Manual UV Setup**
```bash
git clone https://github.com/damionrashford/RivalSearchMCP.git
cd RivalSearchMCP
uv sync

# Add to Claude Desktop or Cursor config:
{
  "RivalSearchMCP": {
    "command": "uv",
    "args": [
      "--directory",
      "/full/path/to/RivalSearchMCP",
      "run",
      "python",
      "server.py"
    ]
  }
}
```

## 🛠 Available Tools (9 Total)

Every tool carries `ToolAnnotations` (`readOnlyHint`, `openWorldHint`, `destructiveHint`, `idempotentHint`) so MCP clients can skip confirmation prompts where safe. Every tool has a two-minute ceiling, and each source it calls has a deadline of its own, so one slow source cannot hold up the rest.

### Search & Discovery (5 tools)
- **`web_search`** — concurrent search across Bing, DuckDuckGo and Wikipedia, merged and de-duplicated. Set `extract_content` to get a short excerpt of each result page.
- **`social_search`** — Hacker News, Stack Overflow, Bluesky and Lobste.rs by default; Dev.to and Reddit when asked for. No authentication. Reddit posts come from a public archive (past discussion, not current threads) and can add up to 30 seconds to a call.
- **`news_aggregation`** — 3 sources: Google News, Bing News, DuckDuckGo News, interleaved so no source crowds out the others. Accepts `time_range` (day/week/month/anytime).
- **`github_search`** — repository search through GitHub's public API, optional README inclusion. GitHub limits unauthenticated search; when the limit is hit, the error says when it resets.
- **`map_website`** — traverse a site in `research`, `docs`, or `map` mode; returns per-page quality scores and an aggregate confidence signal.

### Content Analysis (3 tools)
- **`content_operations`** — one tool, eight operations: `retrieve`, `stream`, `analyze`, `extract`, `score`, `find_conflicts`, `validate`, `bibliography`.
  - `score` rates URLs on tier / freshness / corroboration / citations (0-100) and returns both markdown + structured JSON.
  - `find_conflicts` compares 2-10 sources for numeric / date / polarity disagreements, reports the ten strongest and how many it left out, and names any source it could not read.
- **`research_topic`** — two modes: `topic` (search + fetch + relevance-ranked key findings) and `entity` (unified cross-source profile of a named entity, fanning out to web / news / GitHub / social / academic in parallel).
- **`document_analysis`** — extract text from PDF, Word, plain text, and images. Image OCR runs in-process on ONNX Runtime with bundled models. 50 MB cap.

### Research Workflow (1 tool)
- **`scientific_research`** — academic paper and dataset search. 5 paper providers (OpenAlex, CrossRef, arXiv, PubMed, Europe PMC) and 3 dataset hubs (Kaggle, Hugging Face, Zenodo).

## Plugins

RivalSearchMCP ships as an installable plugin for both **Claude Code** and **OpenAI Codex**. The plugin registers the hosted MCP server at `https://RivalSearchMCP.fastmcp.app/mcp`, so users do not need to clone this repo or run a local server.

The GitHub repo is the plugin marketplace. Add the marketplace once, then install either or both plugins:

- `rival-search-mcp` registers the hosted MCP server and exposes the 9 tools.
- `rival-search-mcp-skills` installs the standalone agent skill, reference docs, and CLI helpers.

### Claude Code

From a terminal:

```bash
# 1. Add this repo as a marketplace
claude plugin marketplace add damionrashford/RivalSearchMCP --scope user

# 2. Install the plugin
claude plugin install rival-search-mcp@rivalsearchmcp --scope user

# Optional: install the skill-only plugin
claude plugin install rival-search-mcp-skills@rivalsearchmcp --scope user
```

Inside Claude Code, the same flow is available with slash commands:

```text
/plugin marketplace add damionrashford/RivalSearchMCP
/plugin install rival-search-mcp@rivalsearchmcp
/plugin install rival-search-mcp-skills@rivalsearchmcp
```

For a team/project install, use `--scope project` instead of `--scope user`, or add the marketplace to `.claude/settings.json`:

```json
{
  "extraKnownMarketplaces": {
    "rivalsearchmcp": {
      "source": {
        "source": "github",
        "repo": "damionrashford/RivalSearchMCP"
      }
    }
  }
}
```
Then install one or both plugins with `/plugin install rival-search-mcp@rivalsearchmcp` and `/plugin install rival-search-mcp-skills@rivalsearchmcp`.

Once installed, Claude Code exposes the MCP tools as `mcp__RivalSearchMCP__*`. Example prompts:

```text
Use RivalSearchMCP to search recent news about open source AI agents.
Use RivalSearchMCP to compare FastAPI and Django across web, GitHub, and academic sources.
Use RivalSearchMCP to retrieve this URL, score the source, and identify conflicting claims.
```

### OpenAI Codex

```bash
# 1. Add this repo as a marketplace
codex plugin marketplace add damionrashford/RivalSearchMCP --ref main

# 2. Install the plugin
codex plugin add rival-search-mcp@rival-search-mcp-marketplace

# Optional: install the skill-only plugin
codex plugin add rival-search-mcp-skills@rival-search-mcp-marketplace
```

Once installed, start or refresh a Codex session and ask Codex to use RivalSearchMCP. Example prompts:

```text
Use RivalSearchMCP to run web_search for current MCP server comparisons.
Use RivalSearchMCP to research this company across news, GitHub, and social sources.
Use RivalSearchMCP to find scientific papers about retrieval augmented generation.
```

If you already added the marketplace and want the latest plugin metadata:

```bash
codex plugin marketplace upgrade
```

### Plugin structure

```
plugins/rival-search-mcp/
├── .claude-plugin/
│   └── plugin.json       # Claude Code manifest
├── .codex-plugin/
│   └── plugin.json       # Codex manifest
└── .mcp.json             # Registers https://RivalSearchMCP.fastmcp.app/mcp

plugins/rival-search-mcp-skills/
├── .claude-plugin/
│   └── plugin.json       # Claude Code skill plugin manifest
├── .codex-plugin/
│   └── plugin.json       # Codex skill plugin manifest
└── skills/
    └── rival-search-mcp/ # Agent skill, reference, and CLI helper (a copy of skills/rival-search-mcp)
```

Marketplace catalogs at:
- `.claude-plugin/marketplace.json` — Claude Code
- `.agents/plugins/marketplace.json` — Codex

Plugin package:
- `plugins/rival-search-mcp/.claude-plugin/plugin.json` — Claude Code manifest
- `plugins/rival-search-mcp/.codex-plugin/plugin.json` — Codex manifest
- `plugins/rival-search-mcp/.mcp.json` — hosted MCP server registration
- `plugins/rival-search-mcp-skills/skills/rival-search-mcp/` — standalone agent skill package

---

## Agent Skills

RivalSearchMCP ships with an [Agent Skill](https://agentskills.io) that teaches an agent how to use the tools well: which tool to start with, how to read a source that failed, and what the server refuses. The server publishes the skill itself at `skill://rival-search-mcp/SKILL.md`, so a client that supports skills over MCP gets it with the connection. It can also be installed on its own, where it uses a bundled command-line client instead of an MCP connection.

### Use as a Claude Code Skill

Copy the skill into your Claude Code skills directory:
```bash
# Project-level (available when working in this repo)
cp -r skills/rival-search-mcp .claude/skills/

# Global (available in all projects)
cp -r skills/rival-search-mcp ~/.claude/skills/
```

Claude discovers the skill and uses it when you ask for web research, source checking or content discovery.

### Use the CLI directly

The CLI is self-contained with inline dependencies — just run with `uv`:
```bash
uv run skills/rival-search-mcp/scripts/cli.py call-tool web_search --query "your query"
uv run skills/rival-search-mcp/scripts/cli.py call-tool social_search --query "AI agents" --platforms '["hackernews","lobsters"]'
uv run skills/rival-search-mcp/scripts/cli.py call-tool news_aggregation --query "tech news" --time-range week
uv run skills/rival-search-mcp/scripts/cli.py list-tools
```

### Skill structure
```
skills/rival-search-mcp/
├── SKILL.md              # When to use the skill, how to run a research pass, gotchas
├── references/
│   └── tools.md          # Every tool's parameters, defaults and limits (generated from the server)
└── scripts/
    └── cli.py            # Command-line client for all 9 tools (generated from the server)
```

`references/tools.md` and `scripts/cli.py` are generated: after changing a tool, run `python scripts/build_skill.py`. A test fails if the skill and the server disagree.

## ⚡ Key Features

- **Multi-Engine Search**: Bing, DuckDuckGo and Wikipedia, merged and de-duplicated
- **6-Platform Social Research**: Hacker News, Stack Overflow, Bluesky, Lobste.rs, plus Dev.to and archived Reddit on request
- **3-Source News Aggregation**: Google News, Bing News, DuckDuckGo News — with time-range filtering
- **5 Academic Databases + 3 Dataset Hubs**: OpenAlex, CrossRef, arXiv, PubMed, Europe PMC + Kaggle, Hugging Face, Zenodo
- **Deterministic Output**: no LLM runs inside the server; callers' models do the synthesis
- **Structured Results**: tools return both markdown (for people) and structured content (for agent chaining)
- **Auto-Quality Scoring**: every multi-result tool attaches per-item quality (0-100) and an aggregate confidence signal
- **Conflict Detection**: finds numeric/date/polarity disagreements across sources with confidence weights
- **Document Analysis**: PDF / Word / text / images (image OCR in-process, models bundled)
- **Honest Failures**: a source that could not be read is named; a tool that cannot do its job returns an error with the reason
- **Safe Fetching**: only public `http`/`https` addresses are fetched; private, loopback and link-local addresses are refused, on every redirect
- **Bounded Work**: two-minute tool ceiling, per-source deadlines, response-size caps, FastMCP 4 middleware stack
- **Zero Authentication**: every tool works without API keys or setup.

## 💬 FAQ

<details>
<summary><strong>Is RivalSearchMCP really free?</strong></summary>

Yes. RivalSearchMCP is free and open source under the MIT License. The tools do not require paid APIs or subscriptions.
</details>

<details>
<summary><strong>Do I need API keys?</strong></summary>

No. RivalSearchMCP works completely without any API keys, authentication, or configuration. Just add the URL and use all 9 tools immediately.
</details>

<details>
<summary><strong>What MCP clients are supported?</strong></summary>

RivalSearchMCP works with any MCP-compatible client including Claude Desktop, Cursor, VS Code, and Claude Code.
</details>

<details>
<summary><strong>Can I self-host this?</strong></summary>

Yes. Clone the repo, run `uv sync --extra dev`, then `fastmcp run` (stdio) or `fastmcp run --transport http --port 8000` (HTTP on 127.0.0.1). To accept connections from other machines, set `--host` yourself and put authentication in front of it: the server has none of its own. Full instructions are in the Getting Started section above.
</details>

<details>
<summary><strong>Why is there no in-server LLM / research agent?</strong></summary>

Deliberately. The server returns deterministic, auditable output so the caller's model can reason over it — a consistent machine can't hallucinate the way a synthesizing one can. If you want an autonomous agent loop, run it in your client.
</details>

## 🤝 Contributing

Contributions are welcome! Whether it's fixing bugs, adding new research tools, or improving documentation, your help is appreciated.

1. **Fork the Project**
2. **Create your Feature Branch** (`git checkout -b feature/AmazingFeature`)
3. **Commit your Changes** (`git commit -m 'Add some AmazingFeature'`)
4. **Push to the Branch** (`git push origin feature/AmazingFeature`)
5. **Open a Pull Request**

## 💡 Issues, Feedback & Support

Found a bug, have a feature request, or want to share how you're using RivalSearchMCP? We'd love to hear from you!

- **Report a bug** — Help us improve by reporting issues
- **Request a feature** — Suggest new capabilities you'd find useful
- **Share your use case** — Tell us how you're using RivalSearchMCP

👉 **[Open an Issue](https://github.com/damionrashford/RivalSearchMCP/issues)**

## Attribution & License

This is an open source project under the **MIT License**. If you use RivalSearchMCP, please credit it by linking back to [RivalSearchMCP](https://github.com/damionrashford/RivalSearchMCP). See [LICENSE](LICENSE) file for details.

## ⭐ Like this project? Give it a star!

If you find RivalSearchMCP useful, please consider giving it a star. It helps others discover the project and motivates continued development!

[![Star this repo](https://img.shields.io/github/stars/damionrashford/RivalSearchMCP?style=social)](https://github.com/damionrashford/RivalSearchMCP)
