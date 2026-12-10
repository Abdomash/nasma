"""A stand-in for an outside agent: connects over MCP, lists tools, calls one, finishes."""

import asyncio
import json
import sys

from mcp import Client


async def main(url: str, brief: str) -> None:
    async with Client(url) as client:
        tools = await client.list_tools()
        names = [t.name for t in tools.tools]
        result = await client.call_tool('echo', {'text': brief[:20]})
        await client.call_tool('finish', {'summary': json.dumps({'tools': names})})
        print(json.dumps({'tools': names, 'echo': result.content[0].text}))


asyncio.run(main(sys.argv[1], sys.argv[2]))
