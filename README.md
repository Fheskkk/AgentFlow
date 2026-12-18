# AgentFlow

可配置的 LLM 工作流编排与 RAG 服务：用 JSON 定义工作流与节点，支持 DAG 并发、条件路由、全链路流式输出与知识库混合检索。可以直接用作客服问答、知识库助手、结构化指令生成等后端，也可以通过配置工作流和自定义节点适配不同的业务项目。

## 特性

- **JSON 工作流 DSL**：节点、条件边、default 兜底边、DAG 自动并发、跳过传播；保存前自动校验
- **全链路流式**：LLM token 不经缓冲直接经 SSE 透传，可选逐句 `sentence` 事件供语音合成消费
- **可插拔节点**：内置 7 种节点类型，支持自定义节点注册与外部模块加载
- **混合检索**：pgvector 向量召回 + BM25 / pg_trgm 词面召回 → 加权 RRF → 可选 rerank；支持问题拆解多意图检索
- **知识库管理**：多知识库、文档上传/重处理/删除、文档级与块级去重、异步灌库状态机
- **模型服务解耦**：任意 OpenAI 兼容接口；rerank、决策模型、语音识别均为可选适配，可在配置中切换
- **会话与可观测性**：会话/消息持久化，完整执行事件落 `run_events` 表；内置对话测试台与压测脚本

## 架构

```
客户端 ──SSE── FastAPI(app) ── 编排器(DAG + 条件边, TaskGroup 并发)
                              ├─ 内置节点：llm_answer / llm_intent / kb_search /
                              │            decision / http_request / reply / asr
                              ├─ LLM 网关：OpenAI 兼容接口 + 并发闸门 + 重试
                 ├─ PostgreSQL(pgvector): 会话 / 消息 / 工作流 / 运行 trace / 知识库
                 ├─ 对象存储(MinIO/S3): 文档原件 + 工作流输入输出文件
                 └─ 可选服务: rerank / TypeSafe System One / 腾讯云 ASR
```

## 快速开始

只需要 Docker + Docker Compose v2：

```bash
cp .env.example .env
# 编辑 .env：填入任意 OpenAI 兼容模型的 LLM_BASE_URL / LLM_API_KEY / 模型名，
# 以及 embedding 模型与维度（EMBEDDING_MODEL / EMBEDDING_DIMENSIONS，首次建表前确定）

docker compose up -d --build --wait                    # ① 启动 pg + minio + app
docker compose --profile seed run --rm --build seeder  # ② 灌入示例工作流与示例知识库（幂等）
```

验证流式对话（`-N` 关闭 curl 输出缓冲）：

```bash
curl -N -X POST localhost:8000/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"workflow": "knowledge_qa", "query": "退换货政策是什么？"}'
```

详细部署与验证见 [docs/DEPLOY.md](docs/DEPLOY.md)，配置项见 [docs/CONFIGURATION.md](docs/CONFIGURATION.md)。

> `.env` 含密钥，已在 `.gitignore` 中忽略，请勿提交。

## 用到自己的项目

1. **配置模型**：复制 `.env.example` 为 `.env`，按需填写模型地址、Key、模型名与 embedding 维度；可选配置 rerank、决策模型后端、ASR。
2. **编写工作流**：在 `seed/workflows/` 放置工作流 JSON（或启动后通过 `PUT /api/workflows/{name}` 写入）；工作流完全由数据定义，可自由组合节点与路由。语法与内置节点见 [docs/WORKFLOWS.md](docs/WORKFLOWS.md)。
3. **准备知识库**：把文档放到 `seed/kb/<知识库名>/`（支持 `.json` 块数组与 `.txt` 键值档案），或运行时调用 `POST /api/kb/documents?kb=<库名>` 上传；也可以设置 `KB_TITLE_TEMPLATE` 为块生成标题行。
4. **扩展节点**：在 `app/nodes/` 下用 `@register("your_type")` 注册自己的节点，或把节点放在独立模块中通过 `EXTRA_NODE_MODULES` 加载。
5. **重新灌入**：`docker compose --profile seed run --rm --build seeder`（工作流与知识库均幂等，可重复执行）。

仓库自带三个通用示例工作流：

| 工作流 | 说明 |
|---|---|
| `knowledge_qa` | 检索知识库后流式回答（带 sentence 事件） |
| `customer_service` | 意图分类 → 知识库问答 / 直接对话（default 兜底边） |
| `support_assistant` | 可选语音输入 → 决策节点多问题路由 → 流式回答 / 非流式结构化输出 / 静态回复 |

示例知识库位于 `seed/kb/support/`（`faq.json` 与 `membership.txt`），可整体替换为你自己的数据。

## 内置节点

| 类型 | 说明 |
|---|---|
| `llm_answer` | 流式文字回答或非流式结构化 JSON 输出（支持 schema 校验与自愈重试） |
| `llm_intent` | 非流式意图分类 / 结构化抽取 |
| `kb_search` | 知识库混合检索（多意图拆解、RRF、可选 rerank） |
| `decision` | 一次输出多个结构化判定（choice / noul / score），支持 LLM 或 SystemOne 后端 |
| `http_request` | 调用外部 HTTP 接口 |
| `reply` | 静态 JSON 回复（不调用模型） |
| `asr` | 可选语音识别（腾讯云 / OpenAI 兼容转写接口） |

各节点配置字段与输出结构见 [docs/WORKFLOWS.md](docs/WORKFLOWS.md)。

## SSE 事件协议

`POST /api/chat` 返回 `text/event-stream`，每帧 `data: {JSON}\n\n`，对外帧仅含 `type` / `data` / `ts`：

| type | 说明 |
|---|---|
| `node_start` | 回答节点开始；若配置了 `answer_type`，`data = {"type": "..."}` 先于内容到达 |
| `token` | 流式回答增量文本（`data` 为字符串） |
| `sentence` | 可选的朗读句文本（按句切分并去 markdown） |
| `node_error` | 节点执行失败（`data.error`） |
| `workflow_end` | 执行结束，含 `status`、`answer`、`chatId` |

完整接口与消费规则见 [docs/API.md](docs/API.md)。

## API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/chat` | 对话（SSE 流式） |
| GET/PUT/DELETE | `/api/workflows[/{name}]` | 工作流管理（PUT 带校验） |
| GET/POST/DELETE | `/api/kb/documents` | 知识库文档管理（上传后异步灌库） |
| POST | `/api/kb/documents/{doc_id}/reprocess` | 重新处理文档 |
| POST | `/api/files` | 通用文件上传（对象存储 + 预签名链接） |
| GET | `/api/files/{key}/url` | 获取文件下载链接 |
| GET | `/health` | 健康检查 |

## 对话测试台与压测

```bash
# 测试台（可视化看 SSE 事件流 + 用例断言）
docker compose run --rm -p 8001:8001 -v "$PWD/tests/e2e:/e2e" app \
  python /e2e/server.py --api http://app:8000
# 浏览器打开 http://localhost:8001

# 批量回归（输出 tests/e2e/runs/report.jsonl）
docker compose run --rm -v "$PWD/tests/e2e:/e2e" app python /e2e/runner.py --api http://app:8000

# 流式压测
python scripts/load_test.py --workflow knowledge_qa -n 50
```

测试台设计说明见 [tests/e2e/README.md](tests/e2e/README.md)。

## 配置

所有配置来自环境变量 / `.env`，完整说明见 [docs/CONFIGURATION.md](docs/CONFIGURATION.md)。核心项：

- `LLM_BASE_URL`、`LLM_API_KEY`、`LLM_ANSWER_MODEL`、`LLM_INTENT_MODEL`
- `EMBEDDING_MODEL`、`EMBEDDING_DIMENSIONS`
- `RERANK_API_URL`、`RERANK_MODEL`、`RERANK_PROTOCOL`（可选）
- `DECISION_BACKEND`、`DECISION_API_URL`、`DECISION_MODEL`（可选）
- `SEED_DIR`、`KB_TITLE_TEMPLATE`、`EXTRA_NODE_MODULES`
- `PG_DSN`、`MINIO_*`（Docker Compose 默认已注入容器内地址）

## 目录结构

```
app/
  core/     事件协议 / 变量上下文 / 节点注册表 / DAG 编排器 / JSON Schema 工具
  nodes/    内置节点（导入即注册）
  llm/      OpenAI 兼容网关 + rerank + SystemOne 决策接口
  rag/      格式解析 / 灌库 / 混合检索
  db/       连接池 + schema.sql
  storage/  对象存储封装
  api/      chat / workflows / kb / files
seeder/     灌库入口（seed 工作流 + 知识库）
seed/       示例工作流 + 示例知识库（可替换为自己的数据）
scripts/    契约冒烟 / 流式压测 / 重复清理
tests/      离线单元测试（unit/）与对话测试台（e2e/）
tools/     可选独立工具：pdf_cleaner（PDF 清洗）与 csv_to_kb（CSV 转键值档案）
docs/       配置 / 工作流与节点 / API / 部署文档
```

## 开发与测试

离线单元测试不依赖数据库、对象存储或 LLM，执行：

```bash
pip install -r requirements.txt
make test          # 等价于 python tests/unit/run_all.py
```

本地裸跑（需自备 PostgreSQL/pgvector 与 MinIO/S3 兼容存储，并在 `.env` 指向 localhost）：

```bash
uvicorn app.main:app --reload --port 8000
```

## 可选工具

- [tools/pdf_cleaner](tools/pdf_cleaner/README.md)：PDF → Markdown → 可编辑提示词清洗 → 知识库块数组 JSON（独立目录，可单独复制使用）
- [tools/csv_to_kb](tools/csv_to_kb/README.md)：CSV 表格 → 键值档案 `.txt`（纯标准库，无外部依赖）

## License

[MIT](LICENSE) © 2026 Fhesk-Will