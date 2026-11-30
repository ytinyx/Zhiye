import json
import os
import re
from pathlib import Path
from typing import Tuple, List, Dict

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.core.logger import logger, node_log, step_log
from app.import_process.agent.state import ImportGraphState
from app.utils.task_utils import add_running_task, add_done_task

# ====================== 全局配置（可根据模型调整）======================
# 单个文本块最大长度（控制不超过模型上下文）
CHUNK_SIZE = 500 # 小值方便测试切割
# 块之间重叠长度（保证语义不丢失）
CHUNK_OVERLAP = 50
# 需要切块的阈值
MAX_CHUNK_SIZE = 1000
@step_log("node_document_split")
def step_1_get_content(state) -> Tuple[str,str]:
    md_content = state['md_content']
    file_tile = state['file_title']
    md_path = state['md_path']

    # 判断内容
    if not md_content:
        if md_path:
            md_content = Path(md_path).read_text(encoding='utf-8')
            if not md_content:
                raise ValueError("md_content 内容不能为空!")
        else:
            raise ValueError("md_content 内容不能为空!")

    # 判断标题
    if not file_tile:
        if md_path:
            file_tile = Path(md_path).stem
            if not file_tile:
                raise ValueError("file_title 标题不能为空!")
        else:
            raise ValueError("file_title 标题不能为空!")

    # 清洗  \r\n  \r  --> \n
    md_content = md_content.replace("\r\n", "\n").replace("\r", "\n")

    return md_content, file_tile

@step_log("node_document_split")
def step_2_split_by_title(md_content, file_tile) -> List[Dict[str,str]]:
    # 1.标题匹配的正则
    rep = re.compile(r'^\s*#{1,4}\s.+')
    # 2.把md变成【行1，行2，。。】
    lines = md_content.split('\n')
    # 3.遍历
    chunks = []
    content_title = ''
    content_lines = []
    is_in_block = False
    for line in lines:
        # 判断是否是代码块的开头或者介绍
        if line.startswith('~~~') or line.startswith('```'):
            is_in_block = not is_in_block
            logger.debug(f"是不是在代码内部：is_in_block: {is_in_block}")
        # 判断是否是标题(不能是代码块中的注释)
        if rep.match(line) and not is_in_block:
            logger.debug(f"匹配到标题：{line}")
            # 介绍上一个chunk，保存下来
            if content_title or len(content_lines) > 0:
                logger.debug(f"保存一个chunk：{content_title}")
                chunks.append({
                    'title': content_title,
                    'content': '\n'.join(content_lines),
                    'file_title': file_tile,
                })
                content_title = ''
                content_lines = []

            # 保存标题 保存内容
            content_title = line
            content_lines = [line]
        else:
            content_lines.append(line)
            logger.debug(f"发现标题的保存：{line}")

    #遍历结束后，保存最后一个chunk
    if content_title:
        logger.debug(f"保存最后一个chunk：{content_title}")
        chunks.append({
            'title': content_title,
            'content': '\n'.join(content_lines),
            'file_title': file_tile,
        })

    # 如果全篇没有一个标题
    if len(chunks) == 0:
        logger.debug(f"全篇没有一个标题，生成默认标题：default")
        chunks.append({
            'title': 'default',
            'content': md_content,
            'file_title': file_tile,
        })
    return chunks
@step_log("node_document_split")
def step_3_refine_chunks(chunks) -> List[Dict[str,str]]:
    # 1.创建一个递归切割器
    splitter = RecursiveCharacterTextSplitter(
        separators=["\n\n", "\n", "。", "！", "？", "，", ""],
        chunk_overlap=CHUNK_OVERLAP,
        chunk_size=CHUNK_SIZE,
    )
    # 2.递归切割
    final_chunks = []
    for chunk in chunks:
        if len(chunk['content']) > MAX_CHUNK_SIZE:
            logger.debug(f"递归切割,chunk内容长度：{len(chunk['content'])}")
            small_chunk_content_list = splitter.split_text(chunk['content'])
            # 遍历small_chunk_content_list，分装chunk字典
            for i, small_chunk_content in enumerate(small_chunk_content_list, start=1):
                logger.debug(f"递归切割,small_chunk_content内容长度：{len(small_chunk_content)}")
                final_chunks.append({
                    'title':f'{chunk["title"]}_{i}',
                    'content': small_chunk_content,
                    'file_title': chunk['file_title'],
                    'parent_title': chunk['title'],
                    'part': i
                })
        else:
            logger.debug(f"不递归切割,chunk内容长度：{len(chunk['content'])}")
            chunk['part'] = 0
            chunk['parent_title'] = chunk['title']
            final_chunks.append(chunk)
    # 3.返回最终的chunks
    return final_chunks

@step_log("node_document_split")
def step_4_backup_chunks(final_chunks, state):
    # 备份到本地文件 chunks.json
    md_path = state['md_path']
    if not md_path:
        raise ValueError("md_path 不能为空!")
    chunks_file_path = Path(md_path).parent / "chunks.json"
    chunks_file_path.write_text(json.dumps(final_chunks, ensure_ascii=False, indent=4),encoding="utf-8")
    # 更新状态
    state['chunks'] = final_chunks

@node_log("node_document_split")
def node_document_split(state: ImportGraphState) -> ImportGraphState:
    add_running_task(state["task_id"], "node_document_split")
    """
    节点: 文档切分 (node_document_split)
    为什么叫这个名字: 将长文档切分成小的 Chunks (切片) 以便检索。
    1. **获取与清洗内容 (Step 1)**
       从 `state` 中提取 Markdown 内容与文件标题，统一换行符格式（`\r\n` / `\r` → `\n`），保证跨平台兼容。
    2. **按标题语义初切 (Step 2)**
       基于 Markdown 标题语法（`#` ~ `######`）进行**语义级切分**，自动跳过代码块内的标题匹配，避免误切注释，保证每个块语义完整。
    3. **无标题文档兜底处理 (Step 2 内置)**
       若文档无任何标题，自动生成默认标题 `无主题`，确保内容不丢失、流程不中断。
    4. **超长块递归精细化切割 (Step 3)**
       使用 `RecursiveCharacterTextSplitter` 对**超过指定长度**的语义块进行二次切割，按「段落 → 换行 → 句子 → 空格」优先级切割，**不产生碎片、不硬断句子、无需手动合并**。
    5. **构建标准 Chunk 结构**
       为每个切片补充完整元数据：`title`、`content`、`file_title`、`parent_title`、`part` 序号，保证可检索、可溯源。
    6. **本地备份与状态更新 (Step 4)**
       将切分结果备份到本地 `chunks.json` 文件，同时将最终 chunks 存入 `state`，供后续向量入库使用。
    """
    # 1. **获取与清洗内容 (Step 1)**
    md_content,file_tile = step_1_get_content(state)
    # 2.**按标题语义初切 (Step 2)**
    # 3. **无标题文档兜底处理 (Step 2 内置)**
    chunks = step_2_split_by_title(md_content, file_tile)
    # 4. **超长块递归精细化切割 (Step 3)**
    # 5. **构建标准 Chunk 结构**
    final_chunks = step_3_refine_chunks(chunks)
    # 6.6. **本地备份与状态更新 (Step 4)**
    step_4_backup_chunks(final_chunks, state)
    logger.debug(f"本地备份与状态更新完成，生成 chunks：{final_chunks}")
    add_done_task(state["task_id"], "node_document_split")
    return state