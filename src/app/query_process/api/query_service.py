from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
import uuid
import uvicorn
from fastapi import FastAPI, BackgroundTasks, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.cors import CORSMiddleware
from app import PROJECT_NAME
from app.clients.milvus_utils import load_query_collections
from app.conf.chat_model_catalog import CatalogError, ChatProvider, chat_model_catalog
from app.conf.lm_config import lm_config
from app.core.logger import logger
from app.lm.lm_utils import use_chat_provider

from app.utils.task_utils import (
    TASK_STATUS_COMPLETED,
    TASK_STATUS_FAILED,
    TASK_STATUS_PROCESSING,
    clear_task,
    get_done_task_list,
    get_task_status,
    update_task_status,
)
from app.utils.sse_utils import create_sse_queue, push_to_session, SSEEvent, sse_generator
from app.clients.mongo_history_utils import clear_history, get_recent_messages
from app.query_process.agent.main_graph import query_app
from app.query_process.api.chat_model_settings import require_local_workbench, router as chat_model_settings_router
from app.web import mount_workspace_assets


@asynccontextmanager
async def query_lifespan(_app: FastAPI):
    await run_in_threadpool(load_query_collections)
    yield


# 定义fastapi对象
app = FastAPI(
    title=f"{PROJECT_NAME} · 知识库问答",
    description="检索知识库并生成回答，支持流式输出和相关配图。",
    lifespan=query_lifespan,
)
mount_workspace_assets(app)
app.include_router(chat_model_settings_router)
_query_task_lock = Lock()
QUERY_FAILURE_DETAIL = "查询失败，请稍后重试。"

# 跨域配置
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# 返回chat.html页面
@app.get("/chat.html")
async def chat():
    current_dir_parent_path = Path(__file__).absolute().parent.parent
    chat_html_path = current_dir_parent_path / "page" / "chat.html"
    if not chat_html_path.exists():
        logger.error(f"页面不存在：{chat_html_path}")
        raise HTTPException(status_code=404, detail=f"没有查询到页面，地址为：{chat_html_path}！")
    logger.info("成功加载 chat.html 页面")
    return FileResponse(chat_html_path)

@app.get("/models")
def list_chat_models():
    try:
        return chat_model_catalog.models_response()
    except CatalogError as error:
        raise HTTPException(status_code=503, detail="暂时无法读取聊天模型设置。") from error


def _finish_query(session_id: str, is_stream: bool, result: dict | None):
    status = TASK_STATUS_FAILED if result is None else TASK_STATUS_COMPLETED
    with _query_task_lock:
        update_task_status(session_id, status, is_stream)
        if is_stream:
            if result is None:
                push_to_session(session_id, SSEEvent.ERROR, {"error": QUERY_FAILURE_DETAIL})
            else:
                push_to_session(
                    session_id,
                    SSEEvent.FINAL,
                    {"answer": result["answer"], "image_urls": result["image_urls"], "status": status},
                )
            push_to_session(session_id, SSEEvent.CLOSE, {})


# 核心查询处理函数
def run_query_graph(
    session_id: str,
    user_query: str,
    is_stream: bool = True,
    model: str | None = None,
    provider: ChatProvider | None = None,
):
    logger.info(f"[{session_id}] 开始执行查询流程，流式模式：{is_stream}")
    initial_state = {
        "original_query": user_query,
        "session_id": session_id,
        "is_stream": is_stream,
        "model": model or lm_config.default_chat_model,
    }
    try:
        with use_chat_provider(provider):
            result = query_app.invoke(initial_state)
        response = {
            "answer": result["answer"],
            "image_urls": result.get("image_urls", []),
            "done_list": get_done_task_list(session_id),
        }
    except Exception as error:
        if provider is None:
            logger.exception(f"[{session_id}] 查询流程异常")
        else:
            logger.error("[{}] 查询流程异常 ({})", session_id, type(error).__name__)
        _finish_query(session_id, is_stream, None)
        if is_stream:
            return None
        raise HTTPException(status_code=502, detail=QUERY_FAILURE_DETAIL) from error

    _finish_query(session_id, is_stream, response)
    logger.info(f"[{session_id}] 查询流程执行完成")
    return response

# 定义接口接收的数据结构
class QueryRequest(BaseModel):
    """查询请求数据结构"""
    query: str = Field(..., description="查询内容")
    session_id: str = Field(None, description="会话ID")
    is_stream: bool = Field(False, description="是否流式返回")
    model: str | None = Field(None, description="本次查询使用的模型选择 ID")

# 查询接口
@app.post("/query")
async def query(background_tasks: BackgroundTasks, request: QueryRequest, http_request: Request):
    """
    1 解析参数
    2 更新任务状态
    3 调用处理流程图
    4 返回结果
    """
    user_query = request.query
    session_id = request.session_id if request.session_id else str(uuid.uuid4())
    is_stream = request.is_stream
    try:
        selection = await run_in_threadpool(chat_model_catalog.resolve, request.model)
    except CatalogError as error:
        raise HTTPException(status_code=503, detail="暂时无法读取聊天模型设置。") from error
    if selection is None:
        raise HTTPException(status_code=422, detail="所选模型未在查询服务中配置。")
    model_info = {"model": selection.model}
    if selection.provider is not None:
        require_local_workbench(http_request)
        model_info["model_label"] = selection.label

    with _query_task_lock:
        if get_task_status(session_id) == TASK_STATUS_PROCESSING:
            raise HTTPException(status_code=409, detail="此会话还有一条查询正在处理。")
        clear_task(session_id)
        if is_stream:
            create_sse_queue(session_id)
            logger.info(f"[{session_id}] 已创建 SSE 消息队列")
        update_task_status(session_id, TASK_STATUS_PROCESSING, is_stream)
    logger.info(f"[{session_id}] 任务开始处理，查询内容：{user_query}")

    if is_stream:
        background_tasks.add_task(run_query_graph, session_id, user_query, is_stream, selection.model, selection.provider)
        logger.info(f"[{session_id}] 流式任务已提交至后台执行")
        return {
            "message": "结果正在处理中...",
            "session_id": session_id,
            **model_info,
        }

    result = await run_in_threadpool(run_query_graph, session_id, user_query, is_stream, selection.model, selection.provider)
    logger.info(f"[{session_id}] 非流式查询处理完成")
    return {"message": "处理完成！", "session_id": session_id, **model_info, **result}


@app.get("/stream/{session_id}")
async def stream(session_id: str, request: Request):
    logger.info(f"[{session_id}] 客户端已建立 SSE 流式连接")
    return StreamingResponse(
        sse_generator(session_id, request),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no"
        }
    )

@app.get("/history/{session_id}")
async def history(session_id: str, limit: int = 50):
    """
    查询当前会话历史记录
    """
    try:
        records = await run_in_threadpool(get_recent_messages, session_id, limit=limit, raise_on_error=True)
        items = []
        for r in records:
            items.append({
                "_id": str(r.get("_id")) if r.get("_id") is not None else "",
                "session_id": r.get("session_id", ""),
                "role": r.get("role", ""),
                "text": r.get("text", ""),
                "rewritten_query": r.get("rewritten_query", ""),
                "item_names": r.get("item_names", []),
                "image_urls": r.get("image_urls") or [],
                "ts": r.get("ts")
            })
        return {"session_id": session_id, "items": items}
    except Exception as error:
        logger.exception("[{}] 读取聊天记录失败", session_id)
        raise HTTPException(status_code=503, detail="暂时无法读取对话，请稍后重试。") from error

@app.delete("/history/{session_id}")
async def clear_chat_history(session_id: str):
    try:
        count = await run_in_threadpool(clear_history, session_id)
    except Exception as error:
        logger.exception("[{}] 清空聊天记录失败", session_id)
        raise HTTPException(status_code=503, detail="暂时无法清空对话，请稍后重试。") from error
    return {"message": "History cleared", "deleted_count": count}

# 健康检查
@app.get("/health")
async def health():
    """服务健康检查"""
    logger.info("健康检查接口调用成功")
    return {"ok": True}

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8001)
