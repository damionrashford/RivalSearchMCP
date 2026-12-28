"""
The client the live tests use: it runs server.py as a subprocess over stdio.

Usage:
    from tests.mcp_client import create_client

    async with create_client() as client:
        result = await client.call_tool("web_search", {"query": "test"})
        print(result.content[0].text)
"""

import sys
from pathlib import Path

# Add parent directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from fastmcp import Client
from fastmcp.client import PythonStdioTransport


def create_client(server_path: str | None = None) -> Client:
    """
    Create a FastMCP client for RivalSearchMCP server.

    Args:
        server_path: Path to server.py (default: auto-detect)

    Returns:
        Configured FastMCP Client instance

    Example:
        async with create_client() as client:
            tools = await client.list_tools()
            print(f"Available tools: {len(tools)}")
    """
    if server_path is None:
        # Auto-detect server.py in parent directory
        server_path = str(Path(__file__).parent.parent / "server.py")

    # Create transport for local Python server
    transport = PythonStdioTransport(server_path)

    # Create and return client
    return Client(transport)
