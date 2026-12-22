# SPDX-License-Identifier: GPL-3.0-only
"""MCP クライアントからサーバに stdio で接続し、ツール一覧と応答を確かめる。

使い方:
  ERPNEXT_URL=http://127.0.0.1:8080 ERPNEXT_API_KEY=... ERPNEXT_API_SECRET=... \
    .venv/bin/python scripts/smoke_client.py
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


async def main() -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "erpnext_japan_mcp.server"],
        env={k: os.environ[k] for k in ("ERPNEXT_URL", "ERPNEXT_API_KEY", "ERPNEXT_API_SECRET", "ERPNEXT_MCP_AUDIT_LOG", "PATH", "HOME") if k in os.environ},
    )
    async with stdio_client(params) as streams:
        async with ClientSession(*streams) as session:
            init = await session.initialize()
            print(f"サーバ: {init.server_info.name} {init.server_info.version}")
            tools = (await session.list_tools()).tools
            print("ツール一覧:", ", ".join(sorted(t.name for t in tools)))
            for tool in sorted(tools, key=lambda t: t.name):
                result = await session.call_tool(tool.name, {})
                body = result.structured_content if result.structured_content is not None else [c.model_dump() for c in result.content]
                print(f"- {tool.name}（read_only={tool.annotations.read_only_hint if tool.annotations else None}）:",
                      json.dumps(body, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
