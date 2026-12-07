# 知页 Zhiye

知页是一个图文知识库问答系统。将操作规程、培训资料、产品手册等导入知识库后，可以在网页上提问，并在回答中查看相关配图。

## 主要功能

- **文档导入**。支持上传 PDF、无图 Markdown，以及单个 Markdown 和它引用的多张本地图片。系统按章节切分正文，将图片保存到 MinIO，将文本向量写入 Milvus。PDF 先通过 MinerU 解析为 Markdown。
- **知识库检索**。查询流程使用 BGE-M3 稠密与稀疏向量检索，并结合 HyDE、RRF 和 BGE Reranker 筛选相关段落。识别到产品型号时，可以按型号过滤。
- **问答**。结合知识库和百炼 MCP 联网搜索结果生成回答，通过 SSE 输出回答和处理进度。对话记录保存在 MongoDB。

## 本地运行

以下命令在 Windows PowerShell 中执行。项目使用 Python 3.13 和 `uv`。

### 1. 安装依赖

在仓库根目录安装依赖并复制配置模板。

```powershell
uv venv --python 3.13
uv pip install --python .\.venv\Scripts\python.exe -r requirements.txt
Copy-Item .env.example .env
```

### 2. 配置服务

按 [.env.example](.env.example) 填写 `.env`。

| 用途 | 配置 |
| --- | --- |
| 文本生成与图片理解 | 填写 `OPENAI_BASE_URL`、`OPENAI_API_KEY`、`LLM_DEFAULT_MODEL` 和 `VL_MODEL`。可用 `LLM_CHAT_MODELS` 添加当前服务账号已开通的其他聊天模型 ID，用英文逗号分隔。 |
| PDF 解析 | 导入 PDF 时需要 `MINERU_API_TOKEN`，接口使用 [MinerU 精准解析 API](https://mineru.net/apiManage/docs)。 |
| 联网搜索 | 填写百炼 WebSearch MCP 的 `MCP_DASHSCOPE_BASE_URL`。问答的检索流程使用 `OPENAI_API_KEY` 作为该服务的认证凭据。 |
| 本地模型 | `BGE_M3_PATH` 和 `BGE_RERANKER_LARGE` 可填写本地模型目录。使用示例中的模型仓库名时，首次运行需要下载模型。 |
| 数据存储 | 默认连接本地 MongoDB、Milvus 和 MinIO。请自行设置 `MINIO_ACCESS_KEY` 和 `MINIO_SECRET_KEY`。 |

### 3. 启动应用

使用本地启动脚本时，将 `mongod.exe` 和 `minio.exe` 放到 `.data/bin/`。Milvus Lite 随 Python 依赖安装。

在项目根目录的 PowerShell 中运行以下命令。知页会在独立窗口中打开，可在窗口内切换导入和问答。关闭窗口后，启动器会停止本项目管理的服务。启动和关闭日志保存在 `logs/local-workspace.log`。

```powershell
.\.venv\Scripts\python.exe .\scripts\start_local.py --workspace
```

也可以在 PowerShell 中启动服务，然后用自己的浏览器打开页面。

```powershell
.\.venv\Scripts\python.exe .\scripts\start_local.py
```

如果 MongoDB、Milvus 和 MinIO 已经单独运行，先在 `.env` 中填写连接地址，再只启动两个 API 服务。

```powershell
.\.venv\Scripts\python.exe .\scripts\start_local.py --only query --only import
```

问答服务启动时会加载 Milvus 中已有的商品名和文档切片集合。首次使用时，集合会随文档导入创建。

1. 打开[文件导入页](http://127.0.0.1:8002/import.html)。选好 PDF 或无图 Markdown，确认清单后开始导入。带图文档在「带图 Markdown」中选择一份 `.md` 和它引用的图片。Markdown 中可写 `![诊断面板](images/panel.png)`。
2. 任务完成后，从导航进入[知识库问答页](http://127.0.0.1:8001/chat.html)，输入一个能在已导入文档里找到答案的问题。

接口文档可在[导入服务](http://127.0.0.1:8002/docs)和[问答服务](http://127.0.0.1:8001/docs)中查看。

### 聊天模型设置

1. 打开问答页右上角的「设置」，点击「添加服务商」。
2. 填写服务商名称、OpenAI 兼容的 Base URL 和 API Key。点击「获取模型」勾选，或手动添加模型 ID。
3. 点击「测试并保存」。服务会执行简短的 JSON 和流式请求，双项验证通过后才保存。
4. 在设置中可指定默认模型，也能在输入框下方为下一轮问答切换模型。保存后的选项即时更新。

`.env` 中的聊天模型始终可选。通过页面新增的供应商和默认项保存在 `.data/chat-models.sqlite3`，其中的 API Key 由当前 Windows 用户加密保护。迁移到另一个 Windows 账户后，可通过编辑服务商重新填写密钥。

## 项目文档

| 文档 | 内容 |
| --- | --- |
| [系统架构](docs/architecture.md) | 服务职责、导入与问答流程、数据存储和运行边界 |
| [API 使用说明](docs/api.md) | 请求与响应字段、导入状态和 SSE 事件 |

## 代码结构

| 目录 | 内容 |
| --- | --- |
| `src/app/import_process/` | 文件导入 API、导入页面和文档处理流程 |
| `src/app/query_process/` | 问答 API、聊天页面和检索生成流程 |
| `src/app/clients/` 与 `src/app/lm/` | 存储客户端、模型调用与向量处理 |
| `prompts/` | 文档处理、查询改写和回答生成的提示词 |
| `scripts/` | Windows 本地启动脚本 |

## 许可证

项目源码采用 [MIT 许可证](LICENSE)。第三方依赖和模型各自适用其许可证。
