"""Run the extended official SDK flow against a Twiggy simulator only."""

import asyncio
import sys

from smoke_flow import flow

if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python scripts/mcp_demo.py BASE_URL")
    sys.exit(asyncio.run(flow(sys.argv[1].rstrip("/"), demo=True)))
