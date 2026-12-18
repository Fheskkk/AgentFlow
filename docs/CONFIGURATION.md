# 配置说明

所有配置通过环境变量或项目根目录 `.env` 提供（由 `pydantic-settings` 读取）。
仓库只提交 `.env.example`，`.env` 已在 `.gitignore` 中忽略，请勿将真实密钥提交到版本库。
Docker Compose 会自动为 `app` 与 `seeder` 注入容器内的 PostgreSQL / MinIO 地址；
本地裸跑时再按需在 `.env` 中取消 `PG_DSN` / `MINIO_*` 的注释。

## 1. 模型服务（OpenAI 兼容）

| 变量 | 默认值 | 说明 |
|---|---|---|
| `LLM_BASE_URL` | `https://api.openai.com/v1` | 任意 OpenAI 兼容接口地址 |
| `LLM_API_KEY` | 空 | 模型服务密钥；也兼容读取 `DASHSCOPE_API_KEY` |
| `LLM_ANSWER_MODEL` | `gpt-4o-mini` | 流式 / 非流式回答节点默认模型（节点可覆盖） |
| `LLM_INTENT_MODEL` | `gpt-4o-mini` | 意图识别、决策、问题拆解等默认模型 |
| `LLM_MAX_CONCURRENCY` | `20` | 同时在途 LLM 调用上限（含流式全程） |
| `LLM_MAX_RETRIES` | `2` | 429 / 5xx / 超时的重试次数（流式在首 token 前重试） |
| `LLM_TIMEOUT` | `60` | 单次 LLM 请求超时（秒） |

> 决策节点、问题拆解等都会复用这组配置；工作流节点的 `config.model` 可单独指定模型。
> `enable_thinking` 等额外参数只有节点显式配置时才会传给模型。

## 2. Embedding 与 Rerank

| 变量 | 默认值 | 说明 |
|---|---|---|
| `EMBEDDING_MODEL` | `text-embedding-3-small` | embedding 模型名 |
| `EMBEDDING_DIMENSIONS` | `1536` | 向量维度，**必须与模型输出一致** |
| `EMBEDDING_BATCH_SIZE` | `10` | 单次 embedding 请求的文本条数上限（也限制多意图检索总路数） |
| `EMBEDDING_BASE_URL` | 空 | 单独指定 embedding 接口地址；留空复用 `LLM_BASE_URL` |
| `EMBEDDING_API_KEY` | 空 | 单独指定 embedding 密钥；留空复用 `LLM_API_KEY` |
| `EMBEDDING_SEND_DIMENSIONS` | `true` | 是否向 embedding 接口传 `dimensions` 参数（服务不接受时设 `false`） |
| `RERANK_API_URL` | 空 | 完整 rerank 接口地址；留空 = 不启用 |
| `RERANK_MODEL` | 空 | rerank 模型名；`RERANK_API_URL` 与 `RERANK_MODEL` 均非空才启用 |
| `RERANK_API_KEY` | 空 | 留空时复用 `LLM_API_KEY` |
| `RERANK_PROTOCOL` | `standard` | `standard` 或 `dashscope`（见下） |
| `LLM_RERANK_TIMEOUT` | `5` | rerank 短超时；超时/失败自动降级为 RRF 排序 |
| `LLM_RERANK_CONCURRENCY` | `8` | rerank 全局并发上限（独立于回答并发） |
| `LLM_RERANK_REQUEST_CONCURRENCY` | `3` | 单次检索内 rerank 并发上限 |

**重要**：向量列维度在首次建表时写入 schema（`vector(__DIM__)`）。
修改 `EMBEDDING_DIMENSIONS` 后需要重建数据库（例如 `docker compose down -v`）并重新灌库；
更换 embedding 模型时语义空间也会变化，建议同时重建知识库。

Rerank 协议：

- `standard`：请求体 `{"model", "query", "documents", "top_n"}`，响应读取 `results`（或 `data`），
  元素包含 `index` 与 `relevance_score`（或 `score`）。适用于多数通用 `/rerank` 接口。
- `dashscope`：DashScope 原生 `/services/rerank/text-rerank/text-rerank` 协议，
  请求体 `{"model", "input": {"query", "documents"}, "parameters": {"return_documents": false, "top_n"}}`，
  响应读取 `output.results`。

示例（DashScope 原生 rerank，同时把主模型也切到 DashScope 兼容入口）：

```dotenv
LLM_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
LLM_API_KEY=sk-xxxx
LLM_ANSWER_MODEL=qwen-plus
LLM_INTENT_MODEL=qwen-flash
EMBEDDING_MODEL=text-embedding-v4
EMBEDDING_DIMENSIONS=1024
RERANK_API_URL=https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank
RERANK_MODEL=gte-rerank-v2
RERANK_PROTOCOL=dashscope
```

## 3. RAG 检索默认参数

以下为全局默认值，`kb_search` 节点 config 可逐节点覆盖（优先级：节点 config > 全局配置）。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `RAG_TOP_K` | `5` | 最终送入回答模型的块数上限 |
| `RAG_PER_INTENT_TOP_K` | `5` | 多意图检索时每个意图各取前 N 块 |
| `RAG_EXPAND_MAX_INTENTS` | `9` | 问题拆解最多生成的意图数 |
| `RAG_EXPAND_PROMPT` | 空 | 全局意图拆解提示词；留空用内置通用提示词 |
| `RAG_RERANK_MIN_SCORE` | `0.0` | rerank 相关度低于此值的块丢弃；0 = 不过滤 |
| `RAG_VECTOR_MIN_SCORE` | `0.0` | 向量路余弦相似度下限；0 = 不过滤 |
| `TEXT_ROUTE` | `bm25` | 词面路算法：`bm25`（内置纯 Python 实现）或 `trgm`（pg_trgm） |
| `RAG_VECTOR_WEIGHT` | `1.0` | 加权 RRF 的向量路权重 |
| `RAG_TEXT_WEIGHT` | `1.0` | 加权 RRF 的词面路权重 |

`vector_min_score` 依赖 embedding 分布，应按自己的知识库实测标定；
它只作用于向量召回（及对文本路候选的向量复核），不会屏蔽纯字面命中。

## 4. 决策模型（可选）

`decision` 节点有两种后端：

- `llm`（默认）：用普通 OpenAI 兼容模型完成结构化判定，无需额外配置；
- `systemone`：调用 TypeSafe System One 兼容决策模型。

| 变量 | 默认值 | 说明 |
|---|---|---|
| `DECISION_BACKEND` | `llm` | 默认后端；节点 `config.backend` 可覆盖 |
| `DECISION_API_URL` | 空 | System One 完整接口地址（形如 `https://<host>/compatible-mode/v1/systemone`） |
| `DECISION_API_KEY` | 空 | System One 密钥；留空复用 `LLM_API_KEY` |
| `DECISION_MODEL` | `decision-model-preview` | System One 模型名 |
| `DECISION_TIMEOUT` | `60` | System One 请求超时（秒） |

使用 `systemone` 后端时，System One 服务默认与主模型共用 `LLM_API_KEY`，也可用 `DECISION_API_KEY` 单独指定。

## 5. 语音识别（可选）

使用 `asr` 节点时配置：

| 变量 | 默认值 | 说明 |
|---|---|---|
| `TENCENT_SECRET_ID` | 空 | 腾讯云 ASR 密钥 ID（`provider=tencent`） |
| `TENCENT_SECRET_KEY` | 空 | 腾讯云 ASR 密钥 Key（`provider=tencent`） |
| `TRANSCRIBE_MODEL` | `whisper-1` | `provider=openai` 时的转写模型名 |
| `TRANSCRIBE_BASE_URL` | 空 | 转写接口地址；留空复用 `LLM_BASE_URL` |
| `TRANSCRIBE_API_KEY` | 空 | 转写密钥；留空复用 `LLM_API_KEY` |

- `provider=openai` 调用 `{TRANSCRIBE_BASE_URL 或 LLM_BASE_URL}/audio/transcriptions`；
  该端点并非所有 OpenAI 兼容服务都提供，需按所用服务确认，也可指向独立的转写服务。
- `provider=auto`（默认）：配置了腾讯密钥则用 `tencent`，否则在配置了转写密钥（或 `LLM_API_KEY`）时用 `openai`。
- 请求未带音频地址时，节点直接透传用户文本，不会调用任何 ASR 服务。

## 6. 知识库灌库

| 变量 | 默认值 | 说明 |
|---|---|---|
| `KB_TITLE_TEMPLATE` | 空 | 块标题行模板，例如 `【{category}】{topic}`；渲染后拼在正文前参与 embedding。留空表示不自动生成（块自带 `title` 字段时仍会使用） |
| `SEED_DIR` | 空 | seeder 的数据目录；留空使用项目内 `seed/`。相对路径按项目根目录解析 |

知识库数据格式与上传接口详见 [API.md](API.md) 第 2 章。

## 7. 存储与数据库

| 变量 | 默认值 | 说明 |
|---|---|---|
| `PG_DSN` | `postgresql://agentflow:agentflow@localhost:5432/agentflow` | PostgreSQL 连接串 |
| `PG_POOL_MIN` / `PG_POOL_MAX` | `2` / `16` | 连接池大小 |
| `MINIO_ENDPOINT` | `localhost:9000` | 对象存储地址 |
| `MINIO_ACCESS_KEY` | `agentflow` | 访问密钥 |
| `MINIO_SECRET_KEY` | `agentflow-secret` | 私有密钥 |
| `MINIO_BUCKET` | `agentflow` | 桶名（启动时自动创建） |
| `MINIO_SECURE` | `false` | 是否使用 HTTPS 连接对象存储 |

Docker Compose 部署时这些地址由 `docker-compose.yml` 注入为容器网络地址（`pg:5432`、`minio:9000`）；
Compose 的数据库/对象存储账号可用 `POSTGRES_USER` / `POSTGRES_PASSWORD` / `POSTGRES_DB` /
`MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` 覆盖（默认值为本地演示账号）。

## 8. 自定义节点

把节点放在任意可被 Python 导入的模块中，例如 `my_project/nodes.py`：

```python
from app.core.registry import register

@register("my_node")
async def my_node(node: dict, ctx):
    cfg = node.get("config", {})
    value = ctx.resolve(cfg.get("value", "{{input.query}}"))
    ctx.set_output(node["id"], {"result": value})
```

然后在 `.env` 中设置：

```dotenv
EXTRA_NODE_MODULES=my_project.nodes,my_project.more_nodes
```

启动 `app` 或 `seeder` 时会自动导入这些模块并注册节点，之后工作流即可使用
`"type": "my_node"`。注意：自定义节点模块需要位于容器的 `PYTHONPATH` 内
（Docker 部署时可把代码包挂载进容器或扩展镜像）。

节点 handler 约定：

- 签名 `handler(node: dict, ctx: RunContext)`；
- 普通 async 函数或 async generator 均可（流式节点用 async generator 逐事件 yield `FlowEvent`）；
- 结束前必须调用 `ctx.set_output(node["id"], {...})`；
- 模型调用应通过 `app.llm.gateway.get_gateway()`，以复用并发闸门、重试与配置。