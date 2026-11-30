from app.core.logger import logger
from app.query_process.agent.nodes.node_search_embedding import node_search_embedding

if __name__ == "__main__":
    # 模拟测试数据
    test_state = {
        "session_id": "test_search_embedding_001",
        "rewritten_query": "华为显示器B3对操作环境有什么要求？",  # 模拟改写后的查询
        "item_names": ["华为显示器 B3-211H"],  # 模拟已确认的商品名
        "is_stream": False
    }

    print("\n>>> 开始测试 node_search_embedding 节点...")
    try:
        # 执行节点函数
        result = node_search_embedding(test_state)
        logger.info(f"检索结果汇总：{result}")
        # 验证结果
        chunks = result.get("embedding_chunks", [])
        print(f"\n>>> 测试完成！检索到 {len(chunks)} 条结果")

        if chunks:
            print("\n>>> Top 1 结果详情:")
            for chunk in chunks:
                top1 = chunk
                # 打印关键字段（注意：entity字段可能包含具体业务数据）
                print(f"ID: {top1.get('id')}")
                print(f"Distance: {top1.get('distance')}")
                entity = top1.get('entity', {})
                print(f"Item Name: {entity.get('item_name')}")
                print(f"Content Preview: {entity.get('content', '')}...")
        else:
            print("\n>>> 警告：未检索到任何结果，请检查 Milvus 数据或 item_names 是否匹配")

    except Exception as e:
        logger.error(f"测试运行失败: {e}", exc_info=True)