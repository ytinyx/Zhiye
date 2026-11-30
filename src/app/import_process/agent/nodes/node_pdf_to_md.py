import os
import shutil
import sys
import time
import zipfile
from pathlib import Path
from typing import Tuple

import requests
from app.core.logger import logger, node_log, step_log
from app.import_process.agent.state import ImportGraphState, create_default_state
from app.utils.path_util import PROJECT_ROOT
from app.utils.task_utils import add_running_task, add_done_task
from app.conf.mineru_config import mineru_config

@step_log("step_1_validate_paths")
def step_1_validate_paths(state) -> Tuple[Path, Path]:
    '''
    step_1_validate_paths
     参数：state pdf_path = xxx.pdf | local_dir = output
     返回： pdf_path_obj Path  output_dir_path Path
     1. 非空校验
     2. 文件校验 pdf_path_obj 没有抛异常 local_dir_obj 如果用户没有赋值返回默认值
     3. 返回完成可用的Path对象即可
    '''
    #  1. 非空校验
    pdf_file_str = state["pdf_path"].strip()
    output_dir_str = state["local_dir"].strip()
    if not pdf_file_str:
        raise ValueError("pdf_path 路径不能为空！")
    if not output_dir_str:
        logger.warning("local_dir 路径没有指定，自动使用默认的 项目根目录/output文件夹")
        state["local_dir"] = str(PROJECT_ROOT / "output")
        output_dir_str = str(PROJECT_ROOT / "output")
    # 2. 判断pdf文件是否存在
    pdf_path_obj = Path(pdf_file_str)
    output_dir_path = Path(output_dir_str)
    if not pdf_path_obj.exists():
        raise ValueError(f"pdf_path文件：{str(pdf_path_obj)}不存在！")
    if not output_dir_path.exists():
        logger.warning(f"local_dir文件夹：{str(output_dir_path)}不存在，将自动创建！")
        output_dir_path.mkdir(parents=True, exist_ok=True)
    # 3.返回
    return pdf_path_obj, output_dir_path


@step_log("step_2_upload_and_poll")
def step_2_upload_and_poll(pdf_path_obj) -> str:
    '''
    step_2_upload_and_poll
     参数：pdf对应Path  pdf_path_obj
     返回：str zip url地址
     1. 进行申请，获取要上传文件的地址
     2. 进行文件上传 session | requests.put
     3. 轮询获取返回结果 zip_url  （确定一个最大等待时间 1页pdf 1s 间隔时间3 错误码 200 -》 500能容忍）
     4. 返回地址即可
    '''
    # 0.合法性判断
    if not (mineru_config.base_url and mineru_config.api_key):
        raise ValueError("请求必须的 mineru_config.base_url or mineru_config.api_key 没有配置")

    # 1. 进行申请，获取要上传文件的地址
    token = mineru_config.api_key
    url = mineru_config.base_url + "/file-urls/batch"
    header = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}"
    }
    data = {
        "files": [
            {"name": f"{pdf_path_obj.name}", "data_id": "abcd"}
        ],
        "model_version": "vlm"
    }
    file_path = [pdf_path_obj.absolute()]
    try:
        response = requests.post(url, headers=header, json=data)
        if response.status_code == 200:
            result = response.json()
            if result["code"] == 0:
                batch_id = result["data"]["batch_id"]
                urls = result["data"]["file_urls"]
                logger.debug(f'申请上传链接地址成功！batch_id:{batch_id}, urls:{urls}')
                for i in range(0, len(urls)):
                    with open(file_path[i], 'rb') as f:
                        # 2. 进行文件上传 session | requests.put
                        res_upload = requests.put(urls[i], data=f)
                        if res_upload.status_code == 200:
                            logger.debug(f"文件：{file_path[i]}，链接：{urls[i]} 上传成功")
                        else:
                            logger.debug(f"文件：{file_path[i]}，链接：{urls[i]} 上传失败")
            else:
                logger.warning(f"申请上传链接地址失败，原因：{result['msg']}")
        else:
            logger.warning(f"响应状态码非200，响应内容：{response.status_code} {response.text}")
    except Exception as err:
        logger.warning(f"上传文件时发生异常：{err}")

    # 3. 轮询获取返回结果 zip_url  （确定一个最大等待时间 1页pdf 1s 间隔时间3 错误码 200 -》 500能容忍）
    if not batch_id:
        raise ValueError("batch_id 为空，无法轮询获取返回结果")

    url = mineru_config.base_url + f"/extract-results/batch/{batch_id}"

    attempts = 20
    while attempts > 0:
        res = requests.get(url, headers=header)
        if res.status_code == 200:
            result = res.json()
            if result["code"] == 0:
                if result["data"]["extract_result"][0]['state'] == 'done':
                    zip_url = result["data"]["extract_result"][0]['full_zip_url']
                    logger.info(f"轮询获取返回结果成功，zip_url:{zip_url}")
                    return zip_url
                else:
                    logger.info(f"轮询获取返回结果中，等待完成，当前状态：{result['data']['extract_result'][0]['state']},失败原因:{result['data']['extract_result'][0]['err_msg']}")
            else:
                logger.warning(f"轮询获取返回结果失败，原因：{result['msg']}")
        else:
            logger.warning(f"响应状态码非200，响应内容：{res.status_code} {res.text}")
        attempts -= 1
        time.sleep(5)
        if attempts == 0:
            raise ValueError("轮询获取返回结果失败，达到最大尝试次数")
    return ''

@step_log("step_3_download_and_extract")
def step_3_download_and_extract(zip_url, output_dir_path, stem) -> Path:
    '''
    step_3_download_and_extract
     参数：zip_url , output_dir_path , 原文件名 path.stem
     返回：解压后的.md的str地址
     1. zip下载 get    output / stem_result.zip
     2. 检查解压的文件夹地址  output / stem
     3. 检查解压的文件夹进行防重复处理
     4. 进行解压 zipFile  extractall(解压的目标文件夹)
     5. 考虑文件名字 原文件件名 还是 full 还是其他
     6. 重命名处理
     7. 路径转成字符串 获取绝对路径最终返回即可！
    '''
    # 0.合法性判断
    if not zip_url:
        raise ValueError("zip_url 为空，无法下载文件")
    # 1.zip下载 get    output / stem_result.zip
    response = requests.get(zip_url,timeout=120)
    if response.status_code != 200:
        logger.warning(f"下载文件失败，状态码：{response.status_code}")
        raise ValueError(f"下载文件失败，状态码：{response.status_code}")

    md_path_obj = output_dir_path / f"{stem}.zip"
    md_path_obj.write_bytes(response.content)

    # 3. 如果解压的文件夹已经存在，说明存在重复文件，需要删除后重新创建
    md_dir_path = output_dir_path / stem
    if md_dir_path.exists():
        logger.warning(f"解压的文件夹地址存在，将自动删除后重新创建！")
        shutil.rmtree(md_dir_path)

    md_dir_path.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(md_path_obj, 'r') as zf:
        zf.extractall(md_dir_path)
    logger.info(f"解压完成，解压地址：{md_dir_path}")

    # 4.重命名md
    md_dir_files_list = list(md_dir_path.iterdir())
    for file in md_dir_files_list:
        if file.is_file() and file.suffix == '.md':
            logger.info(f"重命名md文件：{file.name}")
            new_name = file.with_stem(stem)
            file.rename(file.with_stem(stem))
            logger.info(f"重命名md文件：{file.name}")

            return Path(new_name)

    raise ValueError("解压后的md文件不存在")






@node_log("node_pdf_to_md")
def node_pdf_to_md(state: ImportGraphState) -> ImportGraphState:
    # 1. 日志和任务状态
    add_running_task(state["task_id"], "node_pdf_to_md")
    """
    节点: PDF转Markdown (node_pdf_to_md)
    step_1_validate_paths
     参数：state pdf_path = xxx.pdf | local_dir = output
     返回： pdf_path_obj Path  output_dir_path Path 
     1. 非空校验 
     2. 文件校验 pdf_path_obj 没有抛异常 local_dir_obj 如果用户没有赋值返回默认值
     3. 返回完成可用的Path对象即可
    """
    pdf_path_obj,output_dir_path = step_1_validate_paths(state)

    '''
    step_2_upload_and_poll
     参数：pdf对应Path  pdf_path_obj
     返回：str zip url地址
     1. 进行申请，获取要上传文件的地址 
     2. 进行文件上传 session | requests.put 
     3. 轮询获取返回结果 zip_url  （确定一个最大等待时间 1页pdf 1s 间隔时间3 错误码 200 -》 500能容忍）
     4. 返回地址即可   
    '''
    zip_url = step_2_upload_and_poll(pdf_path_obj)

    '''
    step_3_download_and_extract
     参数：zip_url , output_dir_path , 原文件名 path.stem
     返回：解压后的.md的str地址 
     1. zip下载 get    output / stem_result.zip
     2. 检查解压的文件夹地址  output / stem 
     3. 检查解压的文件夹进行防重复处理
     4. 进行解压 zipFile  extractall(解压的目标文件夹)
     5. 考虑文件名字 原文件件名 还是 full 还是其他 
     6. 重命名处理
     7. 路径转成字符串 获取绝对路径最终返回即可！
    '''
    md_file_path = step_3_download_and_extract(zip_url, output_dir_path, pdf_path_obj.stem)
    state['md_content'] = md_file_path.read_text(encoding="utf-8")
    state['md_path'] =  str(md_file_path)

    # 5. 日志和任务状态 return state
    add_done_task(state["task_id"], "node_pdf_to_md")
    return state