"""Talk to the running server over Streamable HTTP, exactly as ChatGPT/Claude do.

  python tests/mcp_client.py <url> list
  python tests/mcp_client.py <url> call <tool> '<json args>'
"""
import asyncio
import json
import sys

from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def run(url: str, mode: str, tool: str = "", args: str = "{}") -> int:
    async with streamable_http_client(url) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            if mode == "list":
                listed = await session.list_tools()
                print(json.dumps({
                    "protocol": init.protocol_version,
                    "server": init.server_info.model_dump(),
                    "tool_count": len(listed.tools),
                    "tools": [t.name for t in listed.tools],
                }, indent=1))
                return 0
            result = await session.call_tool(tool, json.loads(args))
            texts = [c.text for c in result.content if getattr(c, "text", None)]
            print(json.dumps({
                "isError": bool(result.is_error),
                "text": "\n".join(texts)[:4000],
                "structured": getattr(result, "structuredContent", None),
            }, indent=1)[:6000])
            return 0 if not result.is_error else 1


if __name__ == "__main__":
    url = sys.argv[1]
    mode = sys.argv[2] if len(sys.argv) > 2 else "list"
    tool = sys.argv[3] if len(sys.argv) > 3 else ""
    args = sys.argv[4] if len(sys.argv) > 4 else "{}"
    sys.exit(asyncio.run(run(url, mode, tool, args)))
