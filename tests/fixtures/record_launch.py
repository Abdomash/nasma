"""A stand-in for an outside agent that keeps no state: records the brief it got and what read_inbox returns.

With ``--wait`` it calls read_inbox until a message comes (at most 10 s), as an agent waiting for a reply would.
"""

import asyncio
import json
import sys
import time

from mcp import Client


async def main(url: str, brief: str, out: str, wait: bool) -> None:
    async with Client(url) as client:
        until = time.monotonic() + 10
        while True:
            inbox = (await client.call_tool('read_inbox', {})).content[0].text
            if not wait or inbox != 'no messages' or time.monotonic() > until:
                break
            await asyncio.sleep(0.05)
    with open(out, 'a') as f:
        f.write(json.dumps({'brief': brief, 'read_inbox': inbox}) + '\n')


asyncio.run(main(*sys.argv[1:4], wait='--wait' in sys.argv[4:]))
