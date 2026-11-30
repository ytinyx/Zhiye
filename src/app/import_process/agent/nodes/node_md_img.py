import mimetypes
import os
import re
import base64
from pathlib import Path
from typing import Dict, List, Tuple, Deque
from collections import deque

# MinIO相关依赖
from minio.deleteobjects import DeleteObject

# 【核心改造1：移除原生OpenAI，导入LangChain工具类和多模态消息模块】
from app.clients.minio_utils import get_minio_client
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
    if not images_path_obj.exists():
        raise ValueError("images文件夹不存在!")

    return md_content, md_path, images_path_obj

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
        # 加载提示词模板
        prompt = load_prompt('image_summary', root_folder=stem, image_content=content)
        # 创建HumanMessage
        message = HumanMessage(
            content=[
                {
                    "type": "image_url",
                    "image_url": {
                        "url": f"data:image/jpeg;base64,{image_base64}"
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

@step_log('step_4_upload_images_replace')
def step_4_upload_images_replace(image_summaries, image_targets, md_content, stem) -> str:
    # 5. 上传图片到minio服务器,替换图片的本地地址和描述!返回替换后的md_content内容
    # 遍历图片目标列表上传到minio
    minio = get_minio_client()
    # a.判断这些图片的md文件以前是否上传过
    logger.debug("判断这些图片的md文件以前是否上传过")
    objects_info = minio.list_objects(
        bucket_name=minio_config.bucket_name,  # knowledge-base-files
        prefix=minio_config.minio_img_dir[1:] + '/' + stem,  # upload-images/华为擎云B730 用户指南-(PUCZ,Windows11_03,zh-cn)
        recursive=True
    )
    objects_info = list(objects_info)
    logger.debug("objects_info: {}", objects_info)
    logger.debug("object_info大小：{}", len(objects_info))
    if objects_info and len(objects_info) > 0:
        # b.挨个删除以前上传过的图片对象
        logger.debug("挨个删除以前上传过的图片对象")
        delete_errors = minio.remove_objects(
            bucket_name=minio_config.bucket_name,
            delete_object_list=[DeleteObject(obj.object_name) for obj in objects_info]
        )
        for delete_error in delete_errors:
            logger.error("删除图片对象时出错: {}", delete_error)

        logger.debug("删除完成")
    # c.上传现在的图片对象
    logger.debug("上传现在的图片对象")

    # 拼接所有图片在minio中的新链接
    new_image_path = {}  # 图片名:新链接
    for image_name, image_path, _ in image_targets:
        minio.fput_object(
            bucket_name=minio_config.bucket_name,
            object_name=minio_config.minio_img_dir + '/' + stem + '/' + image_name,
            file_path=image_path,
            content_type=mimetypes.guess_type(image_path)[0]  # MIME类型
        )
        logger.debug("上传图片对象 {} 完成", image_path)

        new_image_path[image_name] = 'http://' + minio_config.endpoint + '/' + minio_config.bucket_name \
                                      + minio_config.minio_img_dir + '/' + stem + '/' + image_name

    # 把图片，新链接，图片总结三个元素组织到一起
    image_infos = []  # (图片名,新链接,图片总结)
    for image_name, image_summary in image_summaries.items():
        image_infos.append((image_name, new_image_path[image_name], image_summary))

    # 遍历 替换md_content中的图片地址，总结
    if image_infos and len(image_infos) > 0:
        for image_name,new_image_path,image_summary in image_infos:
            # rep = re.compile(r'!\[.*?\]\(' + re.escape(image_name) + r'.*?\)')
            rep = re.compile(r"!\[.*?\]\(.*?" + re.escape(image_name) + r".*?\)")
            '''
            # 进行替换
            # 方法	作用	结果	你用它来干嘛
            # findall	查找所有匹配	返回匹配到的文本列表	找图片、找内容
            # finditer	查找所有匹配	返回带位置的匹配对象	截取上下文、取位置
            # sub	    查找 + 替换	返回替换后的新文本	改内容、换链接
            # md_content = rep.sub(f"![{summary}]({url})", md_content)
            # - 每匹配到一次，就执行这个函数
            # - 函数返回什么字符串，就原样拿去替换
            # - re 不再去解析里面的 \T 、 \1 这些东西
            '''
            md_content = rep.sub(lambda _: f'![{image_summary}]({new_image_path})',md_content)
    return md_content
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
    add_running_task(state["task_id"], "node_md_img")
    """
    节点: 图片处理 (node_md_img)
    为什么叫这个名字: 处理 Markdown 中的图片资源 (Image)。
    实现步骤: 
      1. 进行任务和日志处理 
      2. 进行核心参数校验 [校验md_path/md_content/返回images的文件夹地址]
      3. 查找md中使用的图片和上下文 [传入md_content和images文件夹,返回进行模型访问准备 
      [(图片名,图片地址,(上文,下文))] -> List[Tuple[str,str,Tulpe[str,str]]]
      4. 进行图片内容总结和处理[调用多模态模型,总结图片内容,最终返回 [(图片名,总结)]
      5. 上传图片到minio服务器,替换图片的本地地址和描述!返回替换后的md_content内容
      6. 备份新的md内容,改为 原名称_new.md
      7. 进行md_path和md_content内容更新(state)
      8. 返回目标结果即可
    """
    # 2. 进行核心参数校验 [校验md_path/md_content/返回images的文件夹地址]
    md_content, md_path_obj, images_dir_obj = step_1_get_content(state)
    # 3.查找md中使用的图片和上下文 [传入md_content和images文件夹,返回进行模型访问准备
    image_targets = step_2_scan_images(md_content, images_dir_obj)
    # 4.进行图片内容总结和处理[调用多模态模型,总结图片内容,最终返回 [(图片名,总结)]
    image_summaries = step_3_image_summary(image_targets, md_path_obj.stem)
    # 5.上传图片到minio服务器,替换图片的本地地址和描述!返回替换后的md_content内容
    new_md_content = step_4_upload_images_replace(image_summaries, image_targets, md_content, md_path_obj.stem)
    # 6.备份新的md内容,改为 原名称_new.md
    new_md_file_path = step_5_backup_md_file(md_path_obj, new_md_content)
    # 7. 进行md_path和md_content内容更新(state)
    state['md_path'] = str(new_md_file_path)
    state['md_content'] = new_md_content

    add_done_task(state["task_id"], "node_md_img")
    return state
