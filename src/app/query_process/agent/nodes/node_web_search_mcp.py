import time
import sys
from app.utils.task_utils import add_done_task,add_running_task
import asyncio
import os
import json
import sys
from urllib.parse import urlsplit
from agents.mcp import MCPServerSse # pip install openai-agents
from agents.mcp import MCPServerStreamableHttp # pip install openai-agents

from app.conf.bailian_mcp_config import mcp_config
from app.utils.task_utils import add_running_task,add_done_task


async def mcp_call(query):
    # 初始化 MCP
    search_mcp = MCPServerSse(
        name="search_mcp",
        params={
            "url": MCP_URL,
            "headers": {"Authorization": f"Bearer {DASHSCOPE_API_KEY}"},
            "timeout": 300,
            "sse_read_timeout": 300
        }
    )

    try:
        await search_mcp.connect()
        # 直接调用工具
        result = await search_mcp.call_tool(
            tool_name="bailian_web_search",
            arguments={"query": query, "count": 5}
            # arguments={"query": "今天北京的天气情况", "count": 5}
        )
        return result
    finally:
        await search_mcp.cleanup()

async def mcp_call_streamable(query):
    search_mcp = MCPServerStreamableHttp(
        name="search_mcp",
        params={
            "url": MCP_URL,
            "headers": {"Authorization": f"Bearer {DASHSCOPE_API_KEY}"},
            "timeout": 300,
            "sse_read_timeout": 300,
            "terminate_on_close": True,
        },
        max_retry_attempts=2,
    )
    try:
        await search_mcp.connect()
        result = await search_mcp.call_tool(
            tool_name="bailian_web_search",
            arguments={"query": query, "count": 5},
        )
        return result
    finally:
        await search_mcp.cleanup()


MCP_URL = mcp_config.mcp_base_url
DASHSCOPE_API_KEY = mcp_config.api_key
def node_web_search_mcp(state):
    print("---node_web_search_mcp处理---")
    add_running_task(state["session_id"], sys._getframe().f_code.co_name, state.get("is_stream"))

    query = state.get("rewritten_query", "")
    docs = []
    # 如果没有查询内容，直接返回
    if query:
        call = mcp_call if urlsplit(MCP_URL).path.rstrip("/").endswith("/sse") else mcp_call_streamable
        result = asyncio.run(call(query))
        if result:
            pages = json.loads(result.content[0].text).get("pages") or []
            # 统一输出结构化结果，供后续 rerank/引用使用
            # 每条：{title, url, snippet}

            for item in pages:
                snippet = (item.get("snippet") or "").strip()
                url = (item.get("url") or "").strip()
                title = (item.get("title") or "").strip()
                if not snippet:
                    continue
                docs.append({"title": title, "url": url, "snippet": snippet})

            print("MCP 搜索结果:", docs)
    add_done_task(state["session_id"], sys._getframe().f_code.co_name, state.get("is_stream"))
    if docs:
        return {"web_search_docs": docs}
    return {}
