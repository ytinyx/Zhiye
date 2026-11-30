from typing import Tuple, List, Dict

from langchain_core.messages import SystemMessage, HumanMessage
from langchain_core.output_parsers import StrOutputParser
from pymilvus import DataType

from app.conf.milvus_config import milvus_config
# 导入自定义模块：
# 1. 流程状态载体：ImportGraphState为LangGraph流程的统一状态管理对象
from app.import_process.agent.state import ImportGraphState
# 2. Milvus工具：获取单例Milvus客户端，实现连接复用
from app.clients.milvus_utils import get_milvus_client
# 3. 大模型工具：获取大模型客户端，统一模型调用入口
from app.lm.lm_utils import get_llm_client
# 4. 向量工具：BGE-M3模型实例、向量生成方法（稠密+稀疏向量）
from app.lm.embedding_utils import get_bge_m3_ef, generate_embeddings
# 5. 稀疏向量工具：归一化处理，保证向量长度为1，提升检索准确性
from app.utils.normalize_sparse_vector import normalize_sparse_vector
# 6. 任务工具：更新任务运行状态，用于任务监控和管理
from app.utils.task_utils import add_running_task, add_done_task
# 7. 日志工具：项目统一日志入口，分级输出（info/warning/error）
from app.core.logger import logger,node_log,step_log
# 8. 提示词工具：加载本地prompt模板，实现提示词与代码解耦
from app.core.load_prompt import load_prompt

from app.utils.escape_milvus_string_utils import escape_milvus_string

# --- 配置参数 (Configuration) ---
# 大模型识别商品名称的上下文切片数：取前5个切片，避免上下文过长导致大模型输入超限
DEFAULT_ITEM_NAME_CHUNK_K = 5
# 单个切片内容截断长度：防止单切片内容过长，占满大模型上下文
SINGLE_CHUNK_CONTENT_MAX_LEN = 4000
# 大模型上下文总字符数上限：适配主流大模型输入限制，默认2500
CONTEXT_TOTAL_MAX_CHARS = 10000

@step_log('step_1_get_chunks_and_file_title')
def step_1_get_chunks_and_file_title(state)->Tuple[List[Dict], str]:
    """
    继续进行参数校验和处理!
    :param state:
    :return:
    """
    chunks = state.get('chunks')
    file_title = state.get('file_title')

    if not chunks:
        raise ValueError("chunks没有值，无法继续进行，抛出异常处理！")
    if not file_title:
        # file_title没有值！
        # md_path中获取文件名即可 (字符串处理更方便)
        import os
        file_title = os.path.basename(state.get('md_path'))
        state['file_title'] = file_title
    return chunks, file_title

@step_log('step_2_build_context')
def step_2_build_context(chunks):
    """
       构建提示词上下文环境
       根据chunks切面的content内容进行分拼接！ （2000）
       截取内容限制： 1. 最多截取前top个 （5） 2. 最多字符不能超过 CONTEXT_TOTAL_MAX_CHARS
       截取内容处理：
             切片：{1}，标题:{title},内容：{content} \n\n
             切片：{2}，标题:{title},内容：{content} \n\n
             切片：{3}，标题:{title},内容：{content} \n\n
             切片：{4}，标题:{title},内容：{content} \n\n
             切片：{5}，标题:{title},内容：{content} \n\n
       :param chunks:
       :return:
       """
    # 1. 前置准备工作
    parts = []  # 存储处理后的切片：{1}，标题:{title},内容：{content} \n\n
    total_chars = 0  # 记录已经加入列表的字符串数量
    # 2. 循环处理 content + 判断
    for index, chunk in enumerate(chunks[:DEFAULT_ITEM_NAME_CHUNK_K], start=1):
        chunk_title = chunk['title']
        chunk_content = chunk['content']
        # 先处理一下！！
        # if len(chunk_content) + total_chars > SINGLE_CHUNK_CONTENT_MAX_LEN:
        #     chunk_content = chunk_content[:SINGLE_CHUNK_CONTENT_MAX_LEN-total_chars]
        data = f"切片：{index}，标题:{chunk_title},内容：{chunk_content}"
        parts.append(data)
        total_chars += len(data)
        # 第一次的content已经超标了但是完成了拼接！！！
        if total_chars >= CONTEXT_TOTAL_MAX_CHARS:
            logger.info(f"已经达到最大字符数:{total_chars}，停止拼接！")
            break
    # 结果的转化
    context = "\n\n".join(parts)
    # 兜底处理下
    final_context = context[:SINGLE_CHUNK_CONTENT_MAX_LEN]
    # 返回结果
    return final_context

@step_log('step_3_call_llm')
def step_3_call_llm(context, file_title):
    """
    想模型调用! 获取item_name!
    使用file_tile进行兜底！！
    :param context:
    :param file_title:
    :return:
    """
    # 1. 构建提示词
    human_prompt = load_prompt("item_name_recognition", file_title=file_title, context=context)
    system_prompt = load_prompt("product_recognition_system")
    messages = [
        HumanMessage(content=human_prompt),
        SystemMessage(content=system_prompt)
    ]
    # 2. 获取模型对象
    llm = get_llm_client(json_mode=False)
    # 3. 组建调用链
    chain = llm | StrOutputParser()
    item_name = chain.invoke(messages)

    # 4. 进行判断
    if not item_name:
        item_name = file_title
    # 5. 返回结果
    return item_name

@step_log('step_4_update_chunks_and_state')
def step_4_update_chunks_and_state(state, item_name, chunks):
    """
    state[item_name] = item_name
    chunks -> {item_name:item_name}
    :param state:
    :param item_name:
    :param chunks:
    :return:
    """
    state['item_name'] = item_name

    for chunk in chunks:
        chunk['item_name'] = item_name
    state['chunks'] = chunks
    logger.info(f"完成了chunks和state[item_name]的赋值和修改！！")

@step_log('step_5_generate_embeddings')
def step_5_generate_embeddings(item_name):
    """
    根据item_name生成向量 -》 稠密 + 稀疏
    :param item_name:
    :return: dense_vector [稠密] ,  sparse_vector [稀疏]
    """
    """
    generate_embeddings 自己封装的嵌入式模式生成向量的函数！！ 
          embeddings list对应的向量 = model.encode_documents(texts) 传入的字符串list 
          参数：生成向量的字符串 ["1","2","3"] 
          返回结果： 
             result = {
                        "dense": [1的稠密,2的稠密,3的稠密],  #稠密向量
                        "sparse": [1的稀疏,2的稀疏,3的稀疏], #稀疏向量
                      }
    """
    result = generate_embeddings([item_name])
    dense_vector,sparse_vector = result['dense'][0],result['sparse'][0]
    return dense_vector,sparse_vector

@step_log('step_6_save_to_vector_db')
def step_6_save_to_vector_db(file_title, item_name, dense_vector, sparse_vector):
    """
    将向量和对应的字段保存到向量数据库中！！
    :param file_title:
    :param item_name:
    :param dense_vector:
    :param sparse_vector:
    :return:
    """
    # 1. 获取milvus的客户端
    milvus_client = get_milvus_client()
    # 2. 判断是否存在集合（表），存在创建集合（表）
    if not milvus_client.has_collection(collection_name=milvus_config.item_name_collection):
        # 创建集合
        # 3.1. 创建集合对应的列的信息
        schema = milvus_client.create_schema(
            auto_id=True, # 主键自增长
            enable_dynamic_field=True, # 动态字段
        )

        # 3.2. Add fields to schema
        # pk file_title item_name dense_vector sparse_vector
        schema.add_field(field_name="pk", datatype=DataType.INT64, is_primary=True,auto_id=True)
        schema.add_field(field_name="file_title", datatype=DataType.VARCHAR, max_length =65535)
        schema.add_field(field_name="item_name", datatype=DataType.VARCHAR, max_length =65535)
        schema.add_field(field_name="dense_vector", datatype=DataType.FLOAT_VECTOR, dim=1024)
        schema.add_field(field_name="sparse_vector", datatype=DataType.SPARSE_FLOAT_VECTOR)
        # 3.3 查询快，配置索引
        index_params = milvus_client.prepare_index_params()

        index_params.add_index(
            field_name="dense_vector",  #给哪个列创建索引 稠密
            index_name="dense_vector_index",  # 索引的名字
            index_type="AUTOINDEX",  # 配置查找所用的算法
            metric_type="COSINE", # 配置向量匹配和对比的 IP COSINE
            #params={"M": 16, # Maximum number of neighbors each node can connect to in the graph
                    #"efConstruction": 200 },  # or "DAAT_WAND" or "TAAT_NAIVE"
        )
        """
           10000  M = 16  efConstruction = 200
           50000  M = 32  efConstruction = 300
           100000  M = 64  efConstruction = 400
           M:图中每个节点在层次结构的每个层级所能拥有的最大边数或连接数。M 越高，图的密度就越大，搜索结果的召回率和准确率也就越高，因为有更多的路径可以探索，但同时也会消耗更多内存，并由于连接数的增加而减慢插入时间。如上图所示，M = 5表示 HNSW 图中的每个节点最多与 5 个其他节点直接相连。这就形成了一个中等密度的图结构，节点有多条路径到达其他节点。
           efConstruction:索引构建过程中考虑的候选节点数量。efConstruction 越高，图的质量越好，但需要更多时间来构建。
        """

        index_params.add_index(
            field_name="sparse_vector",  # Name of the vector field to be indexed
            index_type="SPARSE_INVERTED_INDEX",  # Type of the index to create
            index_name="sparse_vector_index",  # Name of the index to create
            metric_type="IP",  # Metric type used to measure similarity
            # 只计算可能得高分的向量，跳过大量的 0
            params={"inverted_index_algo": "DAAT_MAXSCORE"},  # Algorithm used for building and querying the index
        )
        milvus_client.create_collection(
            collection_name=milvus_config.item_name_collection,
            schema=schema, #字段
            index_params=index_params # 索引
        )
    # 3. 先删除之前存在的item_name
    # 加载和选中集合
    milvus_client.load_collection(collection_name=milvus_config.item_name_collection)
    milvus_client.delete(collection_name=milvus_config.item_name_collection,
                         filter=f"item_name=='{item_name}'")
    # 4. 向集合插入最新的item_name数据和对应的向量即可
    item = {
        "file_title": file_title,
        "item_name": item_name,
        "dense_vector": dense_vector,
        "sparse_vector": sparse_vector
    }
    milvus_client.insert(collection_name=milvus_config.item_name_collection,
                         data=[item])
    milvus_client.load_collection(collection_name=milvus_config.item_name_collection)
    logger.info(f"保存了item_name:{item_name}的数据到向量数据库中！！")




@node_log("node_item_name_recognition")
def node_item_name_recognition(state: ImportGraphState) -> ImportGraphState:
    """
      主要目标：
         1. 使用用文本大模型识别当前chunks对应的item_name！用于区分不同的文档
         2. 使用嵌入式模型，将item_name生成向量存储到向量数据库
         3. 修改state[chunks] -> chunk {title parent_title part file_title content item_name => 每个赋值 }
      实现步骤：
         1. 校验和取值 （file_title,chunks）
         2. 构建上下文环境  chunks -> top 5 -> 拼接成context文本
         3. 调用模型，拼接提示词，识别chunks对应item_name
         4. 修改state chunks -》 item_name
         5. item_name生成向量（稠密/稀疏）
         6. 存储向量到向量数据库 kb_item_name (id / file_title / item_name / 稠密 和 稀疏)
     """
    add_running_task(state["task_id"], "node_item_name_recognition")
    # 1.校验和取值 （file_title,chunks）
    chunks, file_title = step_1_get_chunks_and_file_title(state)
    # 2. 构建上下文环境  chunks -> top 5 -> 拼接成context文本
    context = step_2_build_context(chunks)
    # 3.调用模型，拼接提示词，识别chunks对应item_name
    item_name = step_3_call_llm(context, file_title)
    # 4.修改state chunks -》 item_name
    step_4_update_chunks_and_state(state, item_name, chunks)
    # 5.item_name生成向量（稠密/稀疏）
    dense_vector, sparse_vector = step_5_generate_embeddings(item_name)
    # 6.存储向量到向量数据库 kb_item_name (id / file_title / item_name / 稠密 和 稀疏)
    step_6_save_to_vector_db(file_title, item_name, dense_vector, sparse_vector)

    add_done_task(state["task_id"], "node_item_name_recognition")
    return state
