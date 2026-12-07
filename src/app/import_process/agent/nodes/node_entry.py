import os.path
import sys
from pathlib import Path

from app.core.logger import logger, node_log
from app.import_process.agent.state import ImportGraphState
from app.utils.task_utils import add_running_task, add_done_task


@node_log("node_entry")
def node_entry(state: ImportGraphState) -> ImportGraphState:
    # 设置节点开始通知
    add_running_task(state["task_id"], "node_entry")
    """
    节点: 入口节点 (node_entry)
    为什么叫这个名字: 作为图的 Entry Point，负责接收外部输入并决定流程走向。
    未来要实现:
    1. 接收文件路径。
    2. 判断文件类型 (PDF/MD)。
    3. 设置 state 中的路由标记 (is_pdf_read_enabled / is_md_read_enabled)。
    4. 设置 state 中的md_path,pdf_path,file_title
    """
    # 1.文件路径
    local_file_path = state["local_file_path"]

    if not local_file_path:
        # 文件路径为空 ""
        logger.warning("传入的文件：local_file_path 路径为空！")
        add_done_task(state["task_id"], "node_entry")
        return state

    # 2.判断类型
    file_path = Path(local_file_path)
    suffix = file_path.suffix.lower()
    if suffix == ".pdf":
        # pdf
        state["is_pdf_read_enabled"] = True
        state["is_md_read_enabled"] = False  #严谨
        state["pdf_path"] = local_file_path
        state["md_path"] = ""
        logger.debug("传入的文件类型：{} 是 pdf！",local_file_path)
    elif suffix == ".md":
        state["is_pdf_read_enabled"] = False
        state["is_md_read_enabled"] = True
        state["md_path"] = local_file_path
        state["pdf_path"] = ""
        logger.debug("传入的文件类型：{} 是 md！",local_file_path)
    else:
        state["is_pdf_read_enabled"] = False
        state["is_md_read_enabled"] = False
        logger.warning("传入的文件类型：{} 知识库不支持解析！",local_file_path)
        add_done_task(state["task_id"], "node_entry")
        return state

    # 3.file_title 文件名字  a/b/xxx.pdf  ===> xxx
    state["file_title"] = file_path.stem

    # 设置节点结束通知
    add_done_task(state["task_id"], "node_entry")
    return state
