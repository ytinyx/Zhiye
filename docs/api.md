# 知页 API 使用说明

本地启动方式见 [README](../README.md#本地运行)。导入和问答使用不同端口，分别提供 [导入 OpenAPI](http://127.0.0.1:8002/docs) 和 [问答 OpenAPI](http://127.0.0.1:8001/docs)。

## 导入服务 `127.0.0.1:8002`

| 方法与路径 | 请求 | 响应 |
| --- | --- | --- |
| `GET /import.html` | 无 | 上传页面 |
| `POST /upload` | `multipart/form-data`，用同名 `files` 字段提交一份或多份文档。提交单份 `.md` 时可附加一个或多个同名 `images` 字段 | `code`、`message`、`task_ids`。每份文档按提交顺序对应一个任务 ID |
| `GET /status/{task_id}` | 上传返回的任务 ID | `code`、`task_id`、`status`、`done_list`、`running_list`。可修正的 Markdown 图片错误另有 `error` |

`POST /upload` 返回时，文档和附带图片已落盘，后台导入任务已提交。`status` 为 `processing` 表示正在处理，`completed` 表示图正常退出，`failed` 表示运行时抛出异常。未知任务或尚未设置状态时返回空字符串。两个列表提供节点的展示名称。缺少配图时可通过 `error` 获取文件名，其他失败可查服务日志。

导入接口支持 `.pdf` 和 `.md`，后缀不区分大小写。其他文档格式返回 `400`。无图 `.md` 可单独上传。带图 `.md` 的本地图片可引用 `images/panel.png` 或 `panel.png`，支持内联与参考式图片语法。通过 `images` 字段提交配图，每张图片使用不带目录的唯一文件名。配图支持 `.jpg`、`.jpeg`、`.png`、`.gif`、`.bmp`、`.webp`。外部图片链接保留原样。

以下 PowerShell 示例提交一份当前目录中的无图 Markdown。替换为自己的样例文件名，重复查询直到结束。用独立测试集合验收，避免导入时替换已有资料。

```powershell
$importUrl = 'http://127.0.0.1:8002'
$upload = curl.exe -fsS -F 'files=@sample.md' "$importUrl/upload" | ConvertFrom-Json
Invoke-RestMethod "$importUrl/status/$($upload.task_ids[0])"
```

如果 `manual.md` 引用了这两张本地图片，可在一次请求中提交。

```powershell
curl.exe -fsS -F 'files=@manual.md' -F 'images=@panel.png' -F 'images=@controls.jpg' "$importUrl/upload"
```

源码见 [导入服务](../src/app/import_process/api/file_import_service.py) 与 [任务状态](../src/app/utils/task_utils.py)。

## 问答服务 `127.0.0.1:8001`

| 方法与路径 | 请求 | 响应 |
| --- | --- | --- |
| `GET /chat.html` | 无 | 问答页面 |
| `GET /models` | 无 | `default_model` 和模型选择 ID 列表 `models`。存在自定义供应商时，`choices` 含每项的 `id`、`model` 和 `label` |
| `POST /query` | JSON，必填字符串 `query`，可省略 `session_id`、`is_stream` 和模型选择 ID `model` | 返回 `message`、`session_id` 和实际模型 ID `model`。自定义供应商另有 `model_label`，同步另有 `answer`、`image_urls` 和 `done_list` |
| `GET /stream/{session_id}` | 流式请求返回的会话 ID | `text/event-stream` |
| `GET /history/{session_id}` | 会话 ID，可传 `limit`，默认 `50` | `session_id` 和 `items`。存储暂不可用时返回 `503` |
| `DELETE /history/{session_id}` | 会话 ID | 删除该会话消息，返回 `message` 和 `deleted_count`。存储暂不可用时返回 `503` |
| `GET /health` | 无 | `{"ok": true}`，表示问答进程可响应 |

省略 `session_id` 时，服务会生成新会话 ID。后续追问复用该 ID。`is_stream` 默认为 `false`。省略 `model` 时使用 `GET /models` 返回的 `default_model`。指定模型时需选用列表中的 ID，否则返回 `422`。同步查询失败时返回 `502`。

历史消息项包含 `_id`、`session_id`、`role`、`text`、`rewritten_query`、`item_names`、`image_urls` 和 `ts`。没有已保存配图时，`image_urls` 为空数组。服务先取最近 `limit` 条消息，再按时间顺序返回。

### 模型设置

模型设置和自定义供应商问答供本机同源的问答页使用。设置表单提供供应商的 API Key，页面读取配置时获得 `has_api_key` 状态。更换地址时需填写该地址的密钥。

| 方法与路径 | 请求 | 响应 |
| --- | --- | --- |
| `GET /settings/models` | 无 | `providers` 和 `default_model` |
| `POST /settings/models/discover` | `base_url`、`api_key`，编辑时可提供供应商 `id` | 接口返回的模型 ID 列表 `models` |
| `POST /settings/models/providers` | `name`、`base_url`、`api_key`、`models`，编辑时提供 `id` | 验证通过后保存并返回最新设置 |
| `PUT /settings/models/default` | `model` 是模型选择 ID | 更新默认项并返回最新设置 |
| `DELETE /settings/models/providers/{id}` | 自定义供应商 ID | 删除供应商后返回最新设置 |

### 流式问答

先发送 `POST /query`，设置 `is_stream` 为 `true`，再用返回的 `session_id` 连接 `GET /stream/{session_id}`。浏览器可用 `EventSource` 监听命名事件，事件的 `data` 为 JSON。

| 事件 | 数据字段 | 含义 |
| --- | --- | --- |
| `ready` | `{}` | 已连接到本次请求的事件队列 |
| `progress` | `status`、`done_list`、`running_list` | 查询状态及节点进度 |
| `delta` | `delta` | 回答文本增量，按到达顺序追加 |
| `final` | `answer`、`status`、`image_urls` | 回答全文及相关图片 URL |
| `error` | `error` | 查询或生成异常 |

服务以 `final` 或 `error` 结束回答，客户端随后关闭连接。同一 `session_id` 正在处理问答时，重复提交会返回 `409`。断线后可以查询已保存的历史。

```powershell
$queryUrl = 'http://127.0.0.1:8001'
$request = @{ query = 'How do I start the test device?'; is_stream = $true } | ConvertTo-Json
$turn = Invoke-RestMethod -Method Post -Uri "$queryUrl/query" `
    -ContentType 'application/json; charset=utf-8' -Body $request
curl.exe -fsSN "$queryUrl/stream/$($turn.session_id)"
```

命令行收到最终结果或错误时可用 `Ctrl+C` 退出。查询示例中的问题应替换为能从已导入样例中找到答案的问题。

源码见 [问答服务](../src/app/query_process/api/query_service.py)、[SSE 实现](../src/app/utils/sse_utils.py) 与 [回答输出节点](../src/app/query_process/agent/nodes/node_answer_output.py)。

## 本地排查

由本地脚本启动时，两个 API 的进程输出分别写入 `logs/local-import.log` 和 `logs/local-query.log`。工作台的启停记录写入 `logs/local-workspace.log`。应用日志默认写入 `logs/app_YYYYMMDD.log`，可按 `task_id` 或 `session_id` 定位日志。导入卡住时可用任务 ID 在 `output/` 下查找原文件和解析产物。页面和 `/health` 可访问时，还需实际完成一轮导入与问答才能验证存储、解析和模型服务。

源码见 [启动脚本](../scripts/start_local.py) 与 [日志配置](../src/app/core/logger.py)。
