# 接口文档

> 本文档描述 AgentFlow 的全部 HTTP 接口：第 1 章为对话对外契约，第 2 章为内部管理面。
> Base URL：`http://<host>:8000`；部署后 Swagger UI 位于 `/docs`。

## 接口分级

| 级别 | 接口 | 说明 |
|---|---|---|
| **对外契约** | `POST /api/chat` | 下游集成主要依赖此接口 |
| 内部管理面 | `/api/workflows*`、`/api/kb/documents*`、`/api/files*`、`/health` | 运维、工作流配置与知识库管理 |

当前无内置鉴权（默认面向内网部署）。如需暴露到公网，请在网关层增加认证与限流，
并关闭代理缓冲（见下文 SSE 注意事项）。

---

# 第 1 章 对话接口（对外契约）

## POST /api/chat — 对话（SSE 流式）

### 请求

```http
POST /api/chat
Content-Type: application/json
```

```json
{
  "workflow": "knowledge_qa",
  "query": "退换货政策是什么？",
  "chatId": null,
  "variables": {}
}
```

| 字段 | 必填 | 说明 |
|---|---|---|
| `workflow` | 是 | 工作流名（已通过 seeder 或 `PUT /api/workflows/{name}` 写入） |
| `query` | 是 | 用户消息文本 |
| `chatId` | 否 | 续聊时带回响应头 `X-Chat-Id` 的值；不传则新建会话 |
| `variables` | 否 | 业务变量对象，工作流中通过 `{{input.variables.xxx}}` 引用 |

`variables` 的具体约定由工作流决定。例如工作流中包含 `asr` 节点时，可传入
`variables.audio_url` 传入音频地址，由节点转写为文本后继续执行；不传时节点透传 `query`。

建流前的 HTTP 错误码：`404` 工作流不存在或会话不存在；`400` 工作流定义非法；
`422` 请求体字段类型不合法。

### 响应头

| 头 | 说明 |
|---|---|
| `X-Chat-Id` | 会话 ID。首轮由服务端生成；续聊时放进请求体 `chatId` 带回 |
| `X-Run-Id` | 本次执行 ID，用于日志/运行记录排查 |
| `Content-Type` | `text/event-stream` |
| `Cache-Control` | `no-cache` |
| `X-Accel-Buffering` | `no`（提示 Nginx 等反向代理关闭缓冲） |

### SSE 帧格式

每帧 `data: {JSON}\n\n`，**对外帧仅含 `type` / `data` / `ts` 三个字段**：

```json
{"type": "token", "data": "您好，", "ts": "2026-01-01T00:00:00+00:00"}
```

`ts` 为 ISO 8601 UTC 时间。响应不使用 gzip；客户端必须流式读取、禁用缓冲
（调试 curl 加 `-N`；反向代理需设置 `proxy_buffering off`）。

### 事件类型

| type | 触发时机 | data |
|---|---|---|
| `node_start` | 回答节点开始执行 | 若节点配置了 `answer_type`：`{"type": "<answer_type>"}`；否则 `null` |
| `token` | 流式回答的 LLM 增量文本 | **字符串**（裸字符串，不是对象） |
| `sentence` | 可选：朗读句就绪（节点开启 `sentences`） | **字符串**：按句切分、已去 markdown 的展示文本 |
| `node_error` | 任意节点执行失败 | `{"error": "异常类型: 信息"}`；收到即表示本次运行失败，等待 `workflow_end` 收尾 |
| `workflow_end` | 整次执行结束 | `{"status": "ok" \| "error", "answer": ..., "chatId": "...", "error": "仅失败时有"}` |

说明：

- 未在 `answer_nodes` 中的内部节点不会对外发送 `node_start` / `token` / `sentence`；
  所有 `node_end` 都不下发。内部完整事件仍写入 `run_events` 表供排查。
- `answer_type` 的取值完全由工作流节点配置决定（例如 `chat` 或自定义的 `action`）；
  同一工作流的不同分支可以输出不同的 `answer_type`。
- `node_start.data.type` 先于该节点的内容事件到达，客户端可据此在收到内容前选择渲染/处理通道。

### `workflow_end.answer` 形状

| 回答节点形式 | answer 形状 | 说明 |
|---|---|---|
| 流式回答（产生 token） | `{"content": "全文"}` | token 拼接结果 |
| 非流式结构化节点 | 节点输出 JSON 对象，字段由工作流的 `output_schema` 决定 | 例如 `{"action": "create", "target": "登录问题", "result": "已登记"}` |
| 非流式、`answer_type == "chat"` 且输出含 `text` | `{"content": "<text>"}` | 兼容非流式文字回答 |

答案对象**不额外携带 type 字段**（类型已由 `node_start` 给出）；字段结构由工作流定义。

### 事件时序示例

```
chat 流式：  node_start{type:"chat"} → token×N 与 sentence×M 交错 → workflow_end
非流式动作： node_start{type:"action"} → workflow_end（answer 为结构化 JSON，无 token/sentence）
```

失败时：`node_error` 之后会收到 `workflow_end{status:"error", error:"..."}`，SSE 连接正常关闭。

### 消费规则

1. **先路由后渲染**：读取 `node_start.data.type` 决定后续处理方式（如聊天、结构化动作），
   不要通过解析流式 JSON 推断类型。
2. **即时渲染 token**：`token` 事件到达即可输出，这是全链路流式的目的；不要先收集全部再显示。
3. **可选语音**：`sentence` 是逐句 TTS 的触发点，载荷为已去 markdown 的展示文本；
   展示文本与口播改写属于下游职责。
4. **收尾**：以 `workflow_end` 为准；`status == "error"` 时展示 `error`，`answer` 可能为空。
5. **健壮性**：忽略未知的事件类型和未知字段。
6. **续聊**：保存 `X-Chat-Id`（或 `workflow_end.chatId`），下次放进请求体 `chatId`。

### 调用示例

```bash
curl -N -X POST localhost:8000/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"workflow": "knowledge_qa", "query": "退换货政策是什么？"}'
```

```python
import json
import httpx

with httpx.stream("POST", "http://your-host:8000/api/chat",
                  json={"workflow": "knowledge_qa", "query": "退换货政策是什么？"},
                  timeout=120) as resp:
    resp.raise_for_status()
    chat_id = resp.headers.get("X-Chat-Id")
    for line in resp.aiter_lines():
        if not line.startswith("data: "):
            continue
        ev = json.loads(line[6:])
        if ev["type"] == "token":
            print(ev["data"], end="", flush=True)       # 逐 token 透传
        elif ev["type"] == "workflow_end":
            print("\n---", ev["data"]["status"], chat_id, ev["data"].get("answer"))
```

> 注意：`requests.post(...).text` 这类一次性读取会失去流式意义。

---

# 第 2 章 内部管理面

字段级 schema 以部署后的 `/docs` 为准；本章说明行为语义与数据格式。

## 文件上传 `/api/files`

```http
POST /api/files
Content-Type: multipart/form-data   （文件字段名: file）
```

响应：

```json
{
  "key": "files/<uuid>/<filename>",
  "size": 10240,
  "download_url": "<1 小时有效的预签名 URL>"
}
```

- `GET /api/files/{key}/url`：为已上传对象换新的预签名下载地址
- 对象存放在 `MINIO_BUCKET`（默认 `agentflow`）中；工作流可通过 `variables` 传入 `key` 并在 `http_request` 等节点中使用

## 知识库文档 `/api/kb/documents`

### 上传文档

```http
POST /api/kb/documents?kb=<库名>
Content-Type: multipart/form-data
文件字段名：file
```

`kb` 必填，知识库名可自由命名（字母、数字、中文、下划线、连字符，1–64 字符）。

支持的两种文件格式（按扩展名分流，不做内容嗅探）：

| 扩展名 | 文件内容 | 入库方式 |
|---|---|---|
| `.json` | 块数组：`[{"content": "正文", "meta": {...}, "title": "可选标题"}, ...]`；顶层必须非空数组，每块 `content` 非空字符串，`meta` 可缺省或对象 | 按预切分块入库；块级 `meta` 存入 `kb_chunks.meta` |
| `.txt` | 键值档案，每行 `键：值` 或 `键: 值`（如 `标题：...`）；至少有一对有效键值 | 整文件作为一块，键值对作为 `meta`；`title` / `标题` 键作为块标题 |

embedding 前的文本组装：

- 若块自带 `title`（或 `.txt` 的 `title`/`标题` 键），标题行拼在正文前；
- 否则若配置了 `KB_TITLE_TEMPLATE`（如 `【{category}】{topic}`），按块 `meta` 渲染标题行拼在正文前；
- 否则直接使用 `content`。
- 块入库时自动补充 `meta.source = <文件名>`（若 meta 未提供 `source`）。

响应：

| 状态码 | 场景 | 响应体 |
|---|---|---|
| `202` | 已受理，后台异步灌库 | `{"filename", "kb", "document_id", "status": "pending", "replaced": bool}` |
| `200` | 同 `kb` 下已有完全相同内容（比较内容 sha256，不看文件名） | `{"filename", "kb", "document_id", "status", "skipped": true}` |
| `400` | `kb` 缺失 / 空文件 / 类型不支持 / 内容校验失败 | `{"detail": "..."}` |
| `503` | 对象存储不可用（重试 3 次仍失败） | `{"detail": "..."}` |

语义说明：

- **同名更新**：同 `kb` 下同名文件内容变化时，删除旧文档（块级联删除、旧对象清理）后登记新文档，`202` 响应带 `"replaced": true`
- **内容幂等**：同 `kb` 下相同内容（无论文件名）直接返回 `200 skipped`；同内容若上次处理失败/未完成，可调用 reprocess 重新处理
- **块级去重**：同 `kb` 中已存在完全相同文本（含标题行）的块会跳过，不重复消耗 embedding
- **错误不静默**：处理失败时文档 `status` 变为 `failed`，`error` 保存错误信息（截断 500 字），可通过 reprocess 重试

### 文档列表 / 重处理 / 删除

```http
GET    /api/kb/documents?kb=<库名>             # 可选 kb 过滤；返回文档列表
POST   /api/kb/documents/{doc_id}/reprocess    # 重新处理（failed 修复或 ready 重建，202）
DELETE /api/kb/documents/{doc_id}              # 删除文档（级联删除块 + 删除对象存储原件）
```

文档状态：`pending` → `ingesting` → `ready` / `failed`。

- 服务启动时会把残留的 `ingesting` 重置为 `pending`（进程中断恢复）
- 文档处于 `ingesting` 时 reprocess 返回 `409`；非法 UUID 返回 `400`；不存在返回 `404`
- 重新处理从对象存储读取原文件，无需重新上传；删除时对象存储清理失败仅记告警日志，不影响接口返回

管理操作示例：

```bash
curl -F "file=@faq.json" "localhost:8000/api/kb/documents?kb=support"
curl "localhost:8000/api/kb/documents?kb=support"
curl -X POST "localhost:8000/api/kb/documents/<doc_id>/reprocess"
curl -X DELETE "localhost:8000/api/kb/documents/<doc_id>"
```

## 工作流管理 `/api/workflows`

```http
GET    /api/workflows             # 列表：[{name, node_count, updated_at}]
GET    /api/workflows/{name}      # 获取完整 spec（不存在 404）
PUT    /api/workflows/{name}      # 创建或覆盖，带校验（非法 400）
DELETE /api/workflows/{name}      # 删除
```

`PUT` 请求体：

```json
{"spec": {"answer_nodes": ["answer"], "nodes": [], "edges": []}}
```

路径中的 `name` 会写入 `spec.name`（覆盖请求体中的 name）。校验规则与 seeder 一致，见 [WORKFLOWS.md](WORKFLOWS.md)。

## 健康检查

```http
GET /health
→ {"status": "ok"}
```

## 运维注意事项

- **SSE 禁缓冲**：反向代理（Nginx 等）需要关闭响应缓冲，否则 token 会被攒批；服务已返回 `X-Accel-Buffering: no`
- **上传大小**：单文件建议小于 20MB；超大文件请预先切块为 `.json`
- **embedding 维度**：`EMBEDDING_DIMENSIONS` 必须与模型输出一致；修改后需要重建数据库并重新灌库
- **数据库连接**：SSE 流期间不持有数据库连接，每次操作临时从连接池获取；增大并发可调整 `PG_POOL_MAX` 与 `LLM_MAX_CONCURRENCY`

## 兼容性承诺

适用于第 1 章对外契约；第 2 章内部管理面可自由变化。

- **非破坏性**（随时可能发生，调用方应容忍）：新增事件类型；事件内新增字段；新增接口
- **破坏性**（会尽量避免）：事件类型重命名/移除；现有字段语义反转；`token.data` 不再是字符串
- 事件协议不设版本号：忽略未知事件与未知字段的约定比版本协商更可靠