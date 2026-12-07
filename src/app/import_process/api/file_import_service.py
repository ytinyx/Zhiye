from contextlib import ExitStack
from datetime import datetime
from email.message import Message
from ntpath import isreserved
import os
import shutil
from pathlib import Path
from typing import Any
import uuid

import uvicorn
from fastapi import BackgroundTasks, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.middleware.cors import CORSMiddleware

from app import PROJECT_NAME
from app.core.logger import PROJECT_ROOT, logger
from app.import_process.agent.main_graph import kb_import_app
from app.import_process.agent.markdown_images import MarkdownImageError
from app.import_process.agent.nodes.node_md_img import IMAGE_EXTENSIONS, is_supported_image
from app.import_process.agent.state import get_default_state
from app.utils.task_utils import (
    add_done_task,
    get_done_task_list,
    get_running_task_list,
    get_task_result,
    get_task_status,
    set_task_result,
    update_task_status,
)
from app.web import mount_workspace_assets


app = FastAPI(
    title=f"{PROJECT_NAME} · 知识库导入",
    description="上传 PDF 或 Markdown，解析图文内容并导入知识库。",
)
mount_workspace_assets(app)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/import.html", response_class=FileResponse)
async def get_import_page():
    """返回文件导入前端页面：import.html"""
    # 拼接HTML文件绝对路径，基于项目根目录定位
    html_abs_path = PROJECT_ROOT / "src/app/import_process/page/import.html"
    # 日志记录页面访问的文件路径，方便排查文件不存在问题
    logger.info(f"前端页面访问，文件绝对路径：{html_abs_path}")

    # 校验文件是否存在，不存在则抛出404异常
    if not os.path.exists(html_abs_path):
        logger.error(f"前端页面文件不存在，路径：{html_abs_path}")
        raise HTTPException(status_code=404, detail="import.html page not found")

    # 以FileResponse返回HTML文件，浏览器自动渲染
    return FileResponse(
        path=html_abs_path,
        media_type="text/html"  # 显式指定媒体类型为HTML，确保浏览器正确解析
    )

# 函数，启动Langchain解释文档的流程
def run_graph_task(task_id: str, local_dir: str, local_file_path: str):
    try:
        # 1. 更新任务全局状态为：处理中
        update_task_status(task_id, "processing")
        logger.info(f"[{task_id}] 开始执行LangGraph全流程，本地文件路径：{local_file_path}")

        # 2. 初始化LangGraph状态：加载默认状态 + 注入当前任务的核心参数
        init_state = get_default_state()
        init_state["task_id"] = task_id  # 任务ID关联
        init_state["local_dir"] = local_dir  # 任务本地目录
        init_state["local_file_path"] = local_file_path  # 上传文件本地路径

        # 3. 流式执行LangGraph全流程（stream模式：实时获取每个节点的执行结果）
        for event in kb_import_app.stream(init_state):
            for node_name, node_result in event.items():
                # 记录每个节点完成的日志，包含任务ID和节点名，方便追踪执行顺序
                logger.info(f"[{task_id}] LangGraph节点执行完成：{node_name}")
                # 将完成的节点名加入【已完成列表】，前端轮询/status/{task_id}可实时获取
                # add_done_task(task_id, node_name)
        # kb_import_app.invoke(init_state)
        # 4. 全流程执行完成，更新任务全局状态为：已完成
        update_task_status(task_id, "completed")
        logger.info(f"[{task_id}] LangGraph全流程执行完毕，任务完成")

    except Exception as e:
        # 5. 捕获全流程异常，更新任务全局状态为：失败，并记录错误日志（含堆栈）
        if isinstance(e, MarkdownImageError):
            set_task_result(task_id, "error", str(e))
        update_task_status(task_id, "failed")
        logger.exception("[{}] LangGraph全流程执行失败，异常信息：{}", task_id, e)

def validate_upload_filename(upload: UploadFile) -> str:
    filename = upload.filename or ""
    # The multipart parser strips drive and UNC paths from some filenames.
    # Check the original header as well so those requests are rejected.
    header = Message()
    header["Content-Disposition"] = upload.headers.get("content-disposition", "")
    original_filename = header.get_param("filename", header="Content-Disposition", failobj="")
    if (
        not filename
        or filename != filename.strip()
        or filename in {".", ".."}
        or isreserved(filename)
        or any(char in filename or char in original_filename for char in ("/", "\\", ":"))
    ):
        raise HTTPException(status_code=400, detail="文件名必须是可用的单个文件名，不能包含路径或保留字符。")
    return filename


@app.post(
    "/upload",
    summary="文件上传接口",
    description="支持批量上传 PDF 或 Markdown。配图通过 images 字段随单个 Markdown 文件上传。",
)
def upload_files(
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    images: list[UploadFile] | None = File(default=None),
):
    document_names = [validate_upload_filename(file) for file in files]
    document_types = [Path(name).suffix.lower() for name in document_names]
    if any(suffix not in {".pdf", ".md"} for suffix in document_types):
        raise HTTPException(status_code=400, detail="仅支持 PDF（.pdf）和 Markdown（.md）文档。")
    image_uploads = images or []
    image_names = [validate_upload_filename(image) for image in image_uploads]
    if image_names:
        if document_types != [".md"]:
            raise HTTPException(status_code=400, detail="配图须与一个 Markdown（.md）文件一起上传。")
        if len({name.casefold() for name in image_names}) != len(image_names):
            raise HTTPException(status_code=400, detail="配图文件名不能重复（不区分大小写）。")
        if any(not is_supported_image(name) for name in image_names):
            supported_extensions = "、".join(sorted(IMAGE_EXTENSIONS))
            raise HTTPException(status_code=400, detail=f"配图支持的扩展名为 {supported_extensions}。")

    today_str = datetime.now().strftime("%Y%m%d")
    date_based_root_dir = PROJECT_ROOT / "output" / today_str
    saved_documents: list[tuple[str, Path]] = []
    with ExitStack() as rollback:
        for file, filename in zip(files, document_names, strict=True):
            task_id = str(uuid.uuid4())
            task_local_dir = date_based_root_dir / task_id
            task_local_dir.mkdir(parents=True)
            rollback.callback(shutil.rmtree, task_local_dir, ignore_errors=True)

            document_path = task_local_dir / filename
            with document_path.open("xb") as file_buffer:
                shutil.copyfileobj(file.file, file_buffer)
            if image_uploads:
                images_dir = task_local_dir / "images"
                images_dir.mkdir()
                for image, image_name in zip(image_uploads, image_names, strict=True):
                    with (images_dir / image_name).open("xb") as image_buffer:
                        shutil.copyfileobj(image.file, image_buffer)
            saved_documents.append((task_id, document_path))
        rollback.pop_all()

    for task_id, document_path in saved_documents:
        add_done_task(task_id, "upload_file")
        background_tasks.add_task(
            run_graph_task,
            task_id,
            str(document_path.parent),
            str(document_path),
        )
        logger.info("[{}] 已保存上传文件并加入后台任务，路径：{}", task_id, document_path)
    task_ids = [task_id for task_id, _ in saved_documents]
    logger.info(f"多文件上传处理完毕，共处理{len(files)}个文件，生成TaskID列表：{task_ids}")
    return {
        "code": 200,
        "message": f"Files uploaded successfully, total: {len(files)}",
        "task_ids": task_ids
    }

@app.get("/status/{task_id}", summary="任务状态查询", description="根据TaskID查询单个文件的处理进度和全局状态")
async def get_task_progress(task_id: str):
    """
    任务状态查询接口
    前端轮询此接口（如每秒1次），获取任务的实时处理进度
    返回数据均来自内存中的任务管理字典（task_utils.py），高性能无IO

    :param task_id: 全局唯一任务ID（由/upload接口返回）
    :return: 包含任务全局状态、已完成节点、运行中节点的JSON响应
    """
    # 构造任务状态返回体
    task_status_info: dict[str, Any] = {
        "code": 200,
        "task_id": task_id,
        "status": get_task_status(task_id),  # 任务全局状态：pending/processing/completed/failed
        "done_list": get_done_task_list(task_id),  # 已完成的节点/阶段列表
        "running_list": get_running_task_list(task_id)  # 正在运行的节点/阶段列表
    }
    if task_status_info["status"] == "failed" and (error := get_task_result(task_id, "error")):
        task_status_info["error"] = error
    # 记录状态查询日志，方便追踪前端轮询情况
    logger.info(
        f"[{task_id}] 任务状态查询，当前状态：{task_status_info['status']}，已完成节点：{task_status_info['done_list']}")
    return task_status_info


if __name__ == '__main__':
    uvicorn.run(app, host="0.0.0.0", port=8002)

