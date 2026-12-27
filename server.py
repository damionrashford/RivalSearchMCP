#!/usr/bin/env python3
"""Repository-root entrypoint.

Hosting platforms, `fastmcp.json` and MCP client configs point at a
`server.py` in the repository root. The server itself lives in
`rival_search_mcp.server`.
"""

from rival_search_mcp.server import app, main

__all__ = ["app", "main"]

if __name__ == "__main__":
    main()
