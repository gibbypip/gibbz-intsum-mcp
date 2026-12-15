"""Print the tools the installed gibbz-intsum-mcp serves, as JSON [{name, description}].

Run inside an environment that has the package (mcpb_build.py does this with uv). It starts the
server over stdio and asks it, so the manifest lists exactly what clients will see.
"""
import asyncio, json, os, sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def tools():
    params = StdioServerParameters(command=sys.executable, args=["-m", "gibbz_intsum_mcp.server"],
                                   env=dict(os.environ))
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            return [{"name": t.name, "description": t.description} for t in (await s.list_tools()).tools]


print(json.dumps(asyncio.run(tools())))
