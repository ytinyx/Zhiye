import sys
from typing import List, Dict, Any
from app.utils.task_utils import add_running_task, add_done_task
from app.core.logger import logger

# ================================
# 工具函数：统一格式化检索结果
# 功能：将不同来源（Milvus Hit/字典/自定义对象）统一转为标准实体列表
# ================================
def _as_entity_list(state_list) -> List[Dict[str, Any]]:
    """
    将上游节点输出统一规整为 entity dict 列表。
    兼容：
    - dict: {"entity": {..属性名和对应的字.}, "distance": ...} 或直接就是 {...}
    - pymilvus Hit: 不是 dict，但通常支持 hit.get("entity") 或 hit.entity
    - 其他：当作 chunk_id
    """
    out: List[Dict[str, Any]] = []
    for doc in (state_list or []):
        if not doc:
            continue

        final_ent = {}

        # ==============================================
        # 情况A：处理 Milvus 返回的 Hit 对象（含 entity、id、distance）
        # ==============================================
        if hasattr(doc, "entity") and hasattr(doc, "id"):
            # 提取 entity 内容（支持对象转字典 / 直接是字典）
            entity_content = doc.entity
            if hasattr(entity_content, "to_dict"):
                final_ent = entity_content.to_dict()
            elif isinstance(entity_content, dict):
                final_ent = entity_content.copy()
            else:
                # 尝试强转字典，兼容不同 SDK 版本
                try:
                    final_ent = dict(entity_content)
                except:
                    pass

            # 补充唯一 ID（优先用内部 chunk_id，没有则补外层 id）
            if "id" not in final_ent and "chunk_id" not in final_ent:
                final_ent["id"] = doc.id

            # 补充相似度分数
            if hasattr(doc, "distance"):
                final_ent["score"] = doc.distance

        # ==============================================
        # 情况B：doc 已经是字典（模拟数据 / 已格式化数据）
        # ==============================================
        elif isinstance(doc, dict):
            # 子情况：字典嵌套 entity 结构 {entity:{...}, id:...}
            if "entity" in doc:
                ent = doc["entity"]
                if isinstance(ent, dict):
                    final_ent = ent.copy()
                # 补充 ID 和分数
                if "id" in doc and "id" not in final_ent:
                    final_ent["id"] = doc["id"]
                if "distance" in doc:
                    final_ent["score"] = doc["distance"]
            else:
                # 扁平字典，直接使用
                final_ent = doc

        # ==============================================
        # 情况C：支持 .get() 方法的其他对象
        # ==============================================
        elif hasattr(doc, "get"):
            ent = doc.get("entity") or doc
            if isinstance(ent, dict):
                final_ent = ent

        # 只保留合法非空字典
        if final_ent and isinstance(final_ent, dict):
            out.append(final_ent)

    return out # [{'chunk_id': 'xxx', 'score': 0.99}, {}, {}]

# ================================
# RRF 核心算法：倒数排序融合
# 作用：把多路召回结果按排名加权融合，自动去重、重新排序
# ================================
def reciprocal_rank_fusion(
        source_weights: list,
        k: int = 60,
        max_results: int = None,
) -> List[tuple]:
    """
    通用带权重的RRF算法实现
    :param source_weights:  列表，每个元素是(来源文档列表, 权重)的元组
                            例如: [([doc1, doc2], 1.0), ([doc2, doc3], 0.8)]
    :param k:     RRF 常数，默认 60。用于平滑排名影响，避免高排名文档占据过大优势。
    :param max_results: 只返回前 N 个，None 表示全部
    :return:      [(元素, RRF 得分), ...] 按得分降序排列
    """
    # 存储每个文档的总得分
    score_map = {}
    # 存储每个文档完整内容
    chunk_map = {}

    # ==============================================
    # 遍历每一路召回结果，计算 RRF 分数
    # ==============================================
    for docs, weight in source_weights:
        # rank 从 1 开始（第一名=1，第二名=2...）
        for rank, item in enumerate(docs, start=1):
            # 获取文档唯一标识（chunk_id 优先，否则用 id）
            chunk_id = item.get("chunk_id") or item.get("id")

            if not chunk_id:
                logger.warning(
                    f"RRF Warning: item missing chunk_id/id: {list(item.keys()) if isinstance(item, dict) else item}")
                continue

            # ====================
            # RRF 公式核心
            # score += 权重 * (1 / (k + rank))
            # ====================
            score_map[chunk_id] = score_map.get(chunk_id, 0.0) + weight * (1.0 / (k + rank))

            # 只保存第一次出现的文档（去重）
            chunk_map.setdefault(chunk_id, item)
    # ==============================================
    # 按 RRF 总分排序
    # ==============================================
    merged = []
    for chunk_id, score in score_map.items():
        doc_item = chunk_map[chunk_id]
        merged.append((doc_item, score))

    # 得分从高到低排序
    merged.sort(key=lambda x: x[1], reverse=True)

    # 截断最多返回 N 条
    if max_results is not None:
        merged = merged[:max_results]

    return merged
# ================================
# LangGraph RRF 融合节点
# 功能：接收多路向量检索结果 → 统一格式 → 加权融合 → 输出最终排序列表
# ================================
def node_rrf(state):
    """
    RRF (Reciprocal Rank Fusion) 倒数排名融合节点

    功能：
    将来自不同检索源（如 Embedding 检索、HyDE 检索、知识图谱检索等）的结果进行融合排序。
    RRF 是一种无需训练的算法，仅根据文档在不同列表中的排名来计算最终得分。

    步骤：
    1. 提取各路检索结果：从 state 中获取 embedding_chunks 和 hyde_embedding_chunks。
    2. 结果标准化：将不同格式的检索结果统一转换为包含 chunk_id 的实体列表。
    3. 设置权重：为不同来源分配权重（当前配置：Embedding=1.0, HyDE=1.0）。
    4. 执行 RRF：计算融合分数并重新排序。
    5. 结果截断：保留 Top K 个结果。
    6. 更新状态：将融合后的结果存入 state["rrf_chunks"]。
    """
    logger.info("---RRF (倒数排名融合) 开始处理---")
    add_running_task(state["session_id"], sys._getframe().f_code.co_name, state.get("is_stream"))

    # ==============================================
    # 步骤1：从 state 取出两路召回结果
    # ==============================================
    embedding_chunks = _as_entity_list(state.get("embedding_chunks"))
    hyde_embedding_chunks = _as_entity_list(state.get("hyde_embedding_chunks"))

    logger.info(f"RRF 输入统计: Embedding源={len(embedding_chunks)}条, HyDE源={len(hyde_embedding_chunks)}条")

    # Debug：打印前5条ID便于核对
    if embedding_chunks:
        logger.debug(f"Embedding源 chunk_ids (前5个): {[c.get('chunk_id') for c in embedding_chunks[:5]]}")
    if hyde_embedding_chunks:
        logger.debug(f"HyDE源 chunk_ids (前5个): {[c.get('chunk_id') for c in hyde_embedding_chunks[:5]]}")

    # ==============================================
    # 步骤2：配置多路权重（可根据业务调整）
    # ==============================================
    source_weights = [
        (embedding_chunks, 1.0),
        (hyde_embedding_chunks, 1.0)
    ]

    # ==============================================
    # 步骤3：执行 RRF 融合排序
    # ==============================================
    rrf_res = reciprocal_rank_fusion(source_weights, k=60, max_results=10)

    # ==============================================
    # 步骤4：提取最终文档列表
    # ==============================================
    rrf_chunks = [doc for doc, score in rrf_res]

    # 任务完成标记
    add_done_task(state['session_id'], sys._getframe().f_code.co_name, state.get("is_stream"))

    # 把融合结果存入 state
    return {"rrf_chunks": rrf_chunks}