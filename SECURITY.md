# Security policy

## Reporting a vulnerability

Please report security issues privately, not in a public issue or pull request.

Use GitHub's private vulnerability reporting for this repository:
<https://github.com/damionrashford/RivalSearchMCP/security/advisories/new>

Include what you found, where it is in the code (file and line if you can), and how
it can be reached. A proof of concept is welcome but not required.

You will get a reply in the advisory thread. Once a fix is released, the advisory is
published and credits you unless you ask otherwise.

## Supported versions

Fixes are made on the `main` branch and deployed to the hosted server at
`https://RivalSearchMCP.fastmcp.app/mcp`. Older commits and forks are not patched.

## Scope

RivalSearchMCP fetches web pages and documents on behalf of the caller. Of particular
interest:

- requests reaching addresses that are not on the public internet (the server is meant
  to refuse them; see `rival_search_mcp/core/fetch/public_fetch.py`)
- ways for one caller to affect another caller's results or availability
- anything that exposes the host's files, environment or credentials
