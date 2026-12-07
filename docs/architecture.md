# 知页系统架构

知页把手册等资料处理成可检索的图文知识库。导入服务负责解析文档和建立索引，问答服务负责从索引和联网搜索结果中收集资料并生成回答。两条链路分别由 LangGraph 编排。

[本地运行](../README.md#本地运行) · [API 使用说明](api.md)

## 运行拓扑

```mermaid
flowchart LR
    Browser[浏览器] --> Import[导入服务 8002]
    Browser --> Query[问答服务 8001]
    Import --> Files[本地任务目录]
    Import --> MinerU[MinerU PDF 解析]
    Import --> LM[文本模型和视觉模型服务]
    Import --> BGE[本地 BGE 模型]
    Import --> MinIO[MinIO 图片对象]
    Import --> Milvus[Milvus 知识库索引]
    Query --> LM
    Query --> BGE
    Query --> Milvus
    Query --> Mongo[MongoDB 对话记录]
    Query --> MCP[百炼 WebSearch MCP]
    Browser --> MinIO
```

| 组件 | 职责 | 代码入口 |
| --- | --- | --- |
| 导入服务 | 提供导入页，接收批量上传，启动后台任务并提供进度轮询 | [file_import_service.py](../src/app/import_process/api/file_import_service.py) |
| 问答服务 | 提供聊天页，执行同步或流式查询，读取和清除会话历史 | [query_service.py](../src/app/query_process/api/query_service.py) |
| 模型与配置 | 导入使用 `.env` 中的文本与视觉模型。问答支持页面配置的 OpenAI 兼容供应商。BGE-M3 和 BGE Reranker 在应用进程内运行 | [lm](../src/app/lm/) · [conf](../src/app/conf/) · [环境变量模板](../.env.example) |
| 提示词 | 文档主体识别、图片摘要、问题改写、HyDE 和回答生成 | [prompts](../prompts/) |

Windows 本地启动脚本把两个 API 绑定到 `127.0.0.1`，也可启动本机 MongoDB、Milvus Lite 和 MinIO。`--workspace` 会打开独立浏览器窗口，窗口关闭时停止由知页管理的服务。导入与问答进程各自维护内存状态，通过共用的 Milvus 集合衔接。[start_local.py](../scripts/start_local.py)

## 文档导入

1. `POST /upload` 为每份文档生成一个 `task_id`，将原文件保存到 `output/YYYYMMDD/<task_id>/`。随单个 `.md` 上传的配图一起写入该任务的 `images/` 子目录。FastAPI `BackgroundTasks` 在响应后运行导入图，页面用 `GET /status/{task_id}` 轮询。
2. `node_entry` 按文件后缀分流。PDF 交给 MinerU 解析，服务轮询解析结果并下载解包，从中取得 Markdown 和图片。Markdown 直接进入图片处理节点。
3. 上传的 Markdown 按解析结果匹配图片引用。无本地图片时保留原正文进入切分。含本地图片时先核对 `images/` 内的资源，再把图片和相邻文字交给视觉模型生成描述，上传到 MinIO，并在供切分的 Markdown 中写入图片描述和对象 URL。参考式图片也会转成可供问答提取的内联图片。缺少配图时，任务状态返回对应的文件名。
4. 正文按标题切分，较长片段再拆分，保留文档标题和章节信息。文本模型提取文档对应的主体名称（如产品型号），主体名称及其向量写入 Milvus。
5. BGE-M3 生成片段的稠密、稀疏向量。切片正文、章节、主体名称和向量一起写入 Milvus，供问答检索。

流程定义和状态字段见 [导入图](../src/app/import_process/agent/main_graph.py) 与 [ImportGraphState](../src/app/import_process/agent/state.py)。

## 知识库问答

```mermaid
flowchart TD
    Input[用户问题与会话 ID] --> Align[读取历史、改写问题与确认型号]
    Align --> Direct[普通向量检索]
    Align --> HyDE[生成假设性文档并检索]
    Align --> Web[百炼 MCP 联网搜索]
    Direct --> RRF[RRF 融合本地召回]
    HyDE --> RRF
    RRF --> Rank[BGE Reranker 重排]
    Web --> Rank
    Rank --> Answer[生成回答并提取相关图片]
    Answer --> History[写入会话历史]
    Answer --> Output[返回 JSON 或 SSE]
```

1. 问答服务按 `session_id` 从 MongoDB 读取会话消息，结合历史改写问题，并将提取到的产品名与 Milvus 主体名称索引对齐。查询图预留了直接输出澄清语句的分支，触发条件是状态中已有 `answer`。目前型号确认节点的返回值只包含 `item_names` 和 `rewritten_query`，澄清语句与供后续节点使用的历史状态仍需显式传递。
2. 普通检索对改写后的问题编码。HyDE 先用模型生成一段假设能回答问题的文档，再对它编码，用于召回真实片段。两路本地检索均使用 Milvus 的稠密与稀疏混合检索，在确认型号时按 `item_name` 过滤。百炼 MCP 并行搜索改写后的问题。
3. RRF 按排名融合普通检索与 HyDE 的候选片段。随后将本地候选与联网摘要合并，交给 BGE Reranker 重排。生成节点用筛出的资料组织提示词，并从相关片段中提取图片 URL。
4. 非流式请求返回答案 JSON。流式请求先返回会话 ID，再通过 SSE 发送进度、文本增量和包含配图的最终结果。会话消息写入 MongoDB，流事件使用问答进程内的队列。

流程定义、状态和实现见 [问答图](../src/app/query_process/agent/main_graph.py)、[QueryGraphState](../src/app/query_process/agent/state.py) 与 [问答节点](../src/app/query_process/agent/nodes/)。

## 数据存储

| 数据 | 位置 | 用途与更新方式 |
| --- | --- | --- |
| 原文件和中间产物 | `output/YYYYMMDD/<task_id>/` | 保留上传文件、解析结果和处理后的文档，供任务处理及排查 |
| 图片 | MinIO，按来源类型和原始文件基本名组织 | PDF 使用 `MINIO_IMG_DIR`。直接上传的 Markdown 使用加 `-markdown` 后缀的目录，并为每次导入加上 `task_id`，各任务保留独立的配图对象 |
| 知识库切片 | Milvus `CHUNKS_COLLECTION` | 保存 `chunk_id`、`file_title`、`item_name`、章节、正文、1024 维稠密向量及稀疏向量。导入时按 `item_name` 先删后写 |
| 主体名称 | Milvus `ITEM_NAME_COLLECTION` | 保存主体名称、来源文件名及对应向量，用于问题中的型号对齐。同样按 `item_name` 先删后写 |
| 聊天消息 | MongoDB，`MONGO_DB_NAME` 下的 `chat_message` 集合 | 按 `session_id` 关联用户和助手消息。记录包含时间、正文、查询改写、型号及配图字段 |
| 任务执行状态 | 各 API 进程内存 | 导入进度按 `task_id` 记录。问答进度、同步答案缓存和 SSE 队列以 `session_id` 为键 |

存储逻辑见 [Milvus 切片写入](../src/app/import_process/agent/nodes/node_import_milvus.py)、[主体索引写入](../src/app/import_process/agent/nodes/node_item_name_recognition.py)、[MinIO 客户端](../src/app/clients/minio_utils.py) 与 [MongoDB 历史](../src/app/clients/mongo_history_utils.py)。

## 运行边界

- **任务恢复**。后台任务与进度、SSE 队列都依赖当前 API 进程。重启会丢失这些临时状态，问答的实时事件没有持久化回放。同一会话应在上一轮流式请求结束后再发起下一轮。
- **数据更新**。图片、主体索引、切片索引依次写入，缺少跨存储原子提交。中途失败可能留下部分更新，同名主体的重新导入会替换对应旧切片。
- **外部调用的数据范围**。PDF 原文件发给 MinerU。模型服务处理图片、邻近文字、文档片段、问题及回答上下文。百炼 MCP 收到改写后的搜索问题。导入创建新 MinIO 桶时会赋予匿名对象读取权限，图片 URL 由浏览器直接访问。
- **部署范围**。当前入口按本地使用设计，API 没有登录与会话归属校验。问答的 `/health` 返回进程级存活信号。问答首轮以及图文导入是否可用，仍取决于存储、解析和模型服务。
