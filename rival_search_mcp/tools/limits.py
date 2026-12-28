"""Time limits every tool works within.

The hosting platform ends a request 170 seconds after it arrives, and that
window also has to cover starting a fresh instance. A tool that is cut off
there returns nothing, so the limits below are set to finish first and hand
back whatever was gathered.
"""

# What the host allows for one request, start to finish.
HOST_REQUEST_LIMIT_SECONDS = 170

# The longest any tool may run before FastMCP reports a timeout. Leaves room
# for a cold start inside the host's window.
TOOL_TIMEOUT_SECONDS = 120

# How long a tool that does open-ended work (crawling, reading several
# sources, downloading a document) keeps going before it stops and returns
# what it has. Shorter than the tool timeout, so the partial result is sent.
WORK_BUDGET_SECONDS = 90

# How long one upstream source (a search engine, a platform, one page) gets.
# One slow source must not hold up the answers from the others.
SOURCE_TIMEOUT_SECONDS = 12

# For the one source that is an archive known to answer slowly: PullPush, behind
# social_search's "reddit" platform. Every other source keeps the limit above.
ARCHIVE_SOURCE_TIMEOUT_SECONDS = 30
