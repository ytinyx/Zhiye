import mimetypes
import os
import re
import base64
from html import escape
from pathlib import Path, PurePosixPath
from typing import Dict, List, Tuple, Deque
from collections import deque
from urllib.parse import quote, unquote, urlsplit

# MinIO相关依赖
from minio.deleteobjects import DeleteObject

# 【核心改造1：移除原生OpenAI，导入LangChain工具类和多模态消息模块】
from app.clients.minio_utils import get_minio_client
from app.import_process.agent.markdown_images import MarkdownImageError, find_markdown_images
from app.import_process.agent.state import ImportGraphState
from app.utils.task_utils import add_running_task, add_done_task
from langchain_core.output_parsers import StrOutputParser
# LLM客户端工具类（核心复用，替换原生OpenAI调用）
from app.lm.lm_utils import get_llm_client
# LangChain多模态依赖（消息构造+异常捕获）
from langchain.messages import HumanMessage
# 项目配置
from app.conf.minio_config import minio_config
from app.conf.lm_config import lm_config
# 项目日志工具（统一使用）
from app.core.logger import logger, node_log, step_log
# api访问限速工具
from app.utils.rate_limit_utils import apply_api_rate_limit
# 提示词加载工具
from app.core.load_prompt import load_prompt

# MinIO支持的图片格式集合（小写后缀，统一匹配标准）
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}


def is_supported_image(filename: str) -> bool:
    """
    判断文件是否为MinIO支持的图片格式（后缀不区分大小写）
    :param filename: 文件名（含后缀）
    :return: 支持返回True，否则False
    """
    return os.path.splitext(filename)[1].lower() in IMAGE_EXTENSIONS


@step_log('step_1_get_content')
def step_1_get_content(state) -> Tuple[str, Path, Path]:
    # 进行核心参数校验[校验md_path / md_content / 返回images的文件夹地址]
    md_path = Path(state['md_path'])
    md_content = state['md_content']

    if not md_path:
        raise ValueError("md_path 不能为空!")
    if not md_path.exists():
        raise ValueError("md_path 指向文件不存在!")
    # 为了兼容 没有md_content的情况(如果没有经过pdf_to_md节点)
    if not md_content:
        md_content = md_path.read_text(encoding="utf-8")
        state['md_content'] = md_content

    images_path_obj = md_path.parent / "images"
    return md_content, md_path, images_path_obj


def collect_markdown_images(md_content, images_dir):
    references = []
    targets = {}
    for image in find_markdown_images(md_content):
        url = urlsplit(image.destination)
        if url.netloc or url.scheme in {"http", "https", "data"}:
            continue
        path = PurePosixPath(unquote(url.path))
        if (
            url.scheme or not path.name or path.parent not in (PurePosixPath("."), PurePosixPath("images"))
            or any(char in path.name for char in '\\:\0')
            or not is_supported_image(path.name)
        ):
            raise MarkdownImageError(f"图片引用须指向支持的本地文件，如 images/panel.png：{image.destination}")

        asset = images_dir / path.name
        if not asset.is_file() or asset.resolve().parent != images_dir.resolve():
            raise MarkdownImageError(f"缺少配图 images/{path.name}，请和 Markdown 一起上传。")

        name = asset.resolve().name
        references.append((image, name))
        if name not in targets:
            before = md_content[max(0, image.start - 100):image.start]
            after = md_content[image.end:image.end + 100]
            targets[name] = (name, str(asset), (before, after))
    return references, list(targets.values())


@step_log('step_2_scan_images')
def step_2_scan_images(md_content, images_dir_obj) -> List[Tuple[str, str, Tuple[str, str]]]:
    # 查找md中使用的图片和上下文[传入md_content和images文件夹, 返回进行模型访问准备
    # [(图片名, 图片地址, (上文, 下文))] -> List[Tuple[str, str, Tulpe[str, str]]]
    image_targets = []
    for image_path in images_dir_obj.iterdir():
        # 判断图片是否是我们支持的格式
        if not is_supported_image(image_path.name):
            logger.warning(f"图片 {image_path.name} 不是支持的格式，已跳过")
            continue
        # 从md_content中查找图片所在位置
        rep = re.compile(r"!\[.*?\]\(.*?" + re.escape(image_path.name) + r".*?\)")
        match_res = rep.finditer(md_content)
        if not match_res:
            logger.warning(f"图片 {image_path.name} 在md_content中未找到")
            continue
        match_res = list(match_res)
        if len(match_res) == 0:
            logger.warning(f"图片 {image_path.name} 在md_content中未找到")
            continue
        matches = match_res[0]
        start = matches.span()[0]
        end = matches.span()[1]
        # 截取上下文
        context_before = md_content[max(0, start - 100):start]
        context_after = md_content[end:min(len(md_content), end + 100)]
        # 添加到列表中
        image_tuple = (image_path.name, str(image_path.resolve()), (context_before, context_after))
        image_targets.append(image_tuple)
    return image_targets

@step_log('step_3_image_summary')
def step_3_image_summary(image_targets, stem) -> Dict[str, str]:
    # 进行图片内容总结和处理[调用多模态模型,总结图片内容,最终返回 [(图片名,总结)]
    requests_times: deque[float] = deque()
    image_summaries = {}
    # 图片名:总结
    for image_name, image_path, content in image_targets:
        # 调用多模态模型进行图片内容总结
        vlm_client = get_llm_client(lm_config.lv_model, json_mode=False)
        # 读取图片内容，转成base64
        image_bytes = Path(image_path).read_bytes()
        image_base64 = base64.b64encode(image_bytes).decode("utf-8")
        image_type = mimetypes.guess_type(image_path)[0]
        # 加载提示词模板
        prompt = load_prompt('image_summary', root_folder=stem, image_content=content)
        # 创建HumanMessage
        message = HumanMessage(
            content=[
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:{image_type};base64,{image_base64}"
                    }
                },
                {
                    "type": "text",
                    "text": prompt
                }
            ]
        )
        # 调用限流函数，保存60秒之内只有60个请求，如果超过函数内部会自动休眠
        apply_api_rate_limit(requests_times, max_requests=60, window_seconds=60)
        # 调用LLM客户端进行图片内容总结
        summary = vlm_client.invoke([message]).content
        image_summaries[image_name] = summary
    return image_summaries

@step_log('step_4_upload_images')
def step_4_upload_images(image_targets, stem, *, markdown_task_id: str | None = None) -> Dict[str, str]:
    minio = get_minio_client()
    directory = minio_config.minio_img_dir.strip("/") or "images"
    if markdown_task_id is not None:
        prefix = f"{directory}-markdown/{stem}/{markdown_task_id}/"
    else:
        prefix = f"{directory}/{stem}/"
        old_objects = minio.list_objects(
            bucket_name=minio_config.bucket_name,
            prefix=prefix,
            recursive=True,
        )
        old_objects = [DeleteObject(obj.object_name) for obj in old_objects]
        if old_objects:
            delete_errors = minio.remove_objects(
                bucket_name=minio_config.bucket_name,
                delete_object_list=old_objects,
            )
            for delete_error in delete_errors:
                logger.error("删除图片对象时出错: {}", delete_error)

    scheme = "https" if minio_config.minio_secure else "http"
    bucket_url = f"{scheme}://{minio_config.endpoint}/{minio_config.bucket_name}"
    image_urls = {}
    for image_name, image_path, _ in image_targets:
        object_name = prefix + image_name
        minio.fput_object(
            bucket_name=minio_config.bucket_name,
            object_name=object_name,
            file_path=image_path,
            content_type=mimetypes.guess_type(image_path)[0],
        )
        image_urls[image_name] = f"{bucket_url}/{quote(object_name, safe='/')}"
    return image_urls


def markdown_image_link(summary, url):
    alt_text = escape(" ".join(summary.split()), quote=False)
    alt_text = alt_text.translate(str.maketrans({"[": "&#91;", "]": "&#93;", "\\": "&#92;"}))
    return f"![{alt_text}]({url})"


def replace_pdf_images(md_content, image_summaries, image_urls):
    for name, summary in image_summaries.items():
        pattern = re.compile(r"!\[.*?\]\(.*?" + re.escape(name) + r".*?\)")
        md_content = pattern.sub(lambda _: markdown_image_link(summary, image_urls[name]), md_content)
    return md_content


def replace_markdown_images(md_content, references, image_summaries, image_urls):
    parts = []
    end = 0
    for image, name in references:
        parts.append(md_content[end:image.start])
        parts.append(markdown_image_link(image_summaries[name], image_urls[name]))
        end = image.end
    parts.append(md_content[end:])
    return "".join(parts)


@step_log('step_5_backup_md_file')
def step_5_backup_md_file(md_path_obj, new_md_content) -> Path:
    if not md_path_obj:
        raise ValueError("md_path_obj 不能为空!")
    if not md_path_obj.exists():
        raise ValueError("md_path_obj 指向文件不存在!")
    if not new_md_content:
        raise ValueError("new_md_content 不能为空!")
    # 备份新的md文件内容
    new_md_path_obj = md_path_obj.parent / (md_path_obj.stem + "_new" + md_path_obj.suffix)
    new_md_path_obj.write_text(new_md_content, encoding="utf-8")
    return new_md_path_obj
@node_log("node_md_img")
def node_md_img(state: ImportGraphState) -> ImportGraphState:
    """Upload referenced pictures and add their descriptions to the Markdown."""
    add_running_task(state["task_id"], "node_md_img")
    md_content, md_path_obj, images_dir_obj = step_1_get_content(state)
    is_markdown = state.get("is_md_read_enabled")
    if is_markdown:
        references, image_targets = collect_markdown_images(md_content, images_dir_obj)
    elif images_dir_obj.is_dir():
        image_targets = step_2_scan_images(md_content, images_dir_obj)
    else:
        # MinerU may omit the images directory when the PDF contains only text.
        try:
            _, image_targets = collect_markdown_images(md_content, images_dir_obj)
        except MarkdownImageError as error:
            raise ValueError("PDF 解析结果缺少可用的配图。") from error

    if not image_targets:
        add_done_task(state["task_id"], "node_md_img")
        return state

    image_summaries = step_3_image_summary(image_targets, md_path_obj.stem)
    image_urls = step_4_upload_images(
        image_targets, md_path_obj.stem, markdown_task_id=state["task_id"] if is_markdown else None,
    )
    if is_markdown:
        new_md_content = replace_markdown_images(md_content, references, image_summaries, image_urls)
    else:
        new_md_content = replace_pdf_images(md_content, image_summaries, image_urls)
    new_md_path = step_5_backup_md_file(md_path_obj, new_md_content)
    state["md_path"] = str(new_md_path)
    state["md_content"] = new_md_content

    add_done_task(state["task_id"], "node_md_img")
    return state
