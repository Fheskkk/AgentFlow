# 工作流与节点

AgentFlow 的执行逻辑完全由工作流 JSON 定义；内置节点是通用能力，业务差异通过工作流
配置（提示词、条件、schema、知识库）或自定义节点实现，不需要改核心代码。

## 1. 工作流 JSON

示例（见 `seed/workflows/` 下的完整文件）：

```json
{
  "name": "knowledge_qa",
  "description": "检索知识库后流式回答",
  "answer_nodes": ["answer"],
  "nodes": [
    {
      "id": "kb_1",
      "type": "kb_search",
      "config": {"kb": "support", "query": "{{input.query}}", "top_k": 5}
    },
    {
      "id": "answer",
      "type": "llm_answer",
      "config": {
        "answer_type": "chat",
        "system": "请依据资料回答：\n{{kb_1.context}}",
        "user": "{{input.query}}"
      }
    }
  ],
  "edges": [
    {"from": "kb_1", "to": "answer"}
  ]
}
```

| 字段 | 说明 |
|---|---|
| `name` | 工作流名（`seed/workflows/<文件名>.json` 缺省取文件名；`PUT /api/workflows/{name}` 以路径名为准） |
| `description` | 可选描述 |
| `answer_nodes` | 回答节点 id 列表：只有这些节点的 `node_start` 对外下发，token 计入最终答案。建议显式填写；省略时所有节点都被视为回答节点 |
| `nodes` | 节点数组，每项 `{id, type, config}`；`id` 唯一，`type` 必须是已注册节点类型 |
| `edges` | 边数组，每项 `{from, to}` 加可选 `when` 或 `default: true` |

保存/灌入前会做校验（非法定义拒绝写入）：

- 节点 id 重复、缺少 `id`/`type`、引用了未注册的节点类型
- 边引用不存在的节点、条件语法不合法、`answer_nodes` 引用不存在的节点
- 工作流存在环（只支持 DAG）

## 2. 变量模板

`config` 中的字符串（递归到对象/数组）支持 `{{变量路径}}`：

- `{{input.query}}`：请求的 query
- `{{input.history}}`：会话历史（`[{"role", "content"}]`）
- `{{input.variables.xxx}}`：请求的 variables 字段
- `{{node_id.field}}`：某个节点的输出字段（支持嵌套，如 `{{route_1.answers.intent.choice}}`）
- 列表可用数字下标：`{{hits.0.content}}`

规则：

- 整个字符串恰好是单个模板（如 `"{{input.variables}}"`）时保留原始类型（对象/数组/数字等）；
- 模板嵌在普通文本中时转为字符串（如 `"问题：{{input.query}}"`）；
- 引用了未执行节点或不存在的路径会在运行时作为节点错误抛出。

## 3. 边与条件

- 无 `when` 且无 `default`：**无条件边**，源节点执行成功即激活
- `when: {条件}`：条件为真时激活；同源多条 `when` 同时为真会激活多个分支（并行）
- `default: true`：**仅当同源没有任何 `when` 边命中时**激活（兜底边）
- 一个节点只有在其所有入边的源节点都已解析完成、且至少有一条入边被激活时才执行；否则跳过，并继续向下游传播“跳过”

条件写法：

```json
{"var": "route_1.answers.intent.choice", "eq": "knowledge_qa"}
{"var": "intent_1.intent", "in": ["product", "aftersale"]}
{"var": "text", "contains": "退款"}
{"var": "route_1.answers.urgent.noul", "gt": 0.8}
{"and": [{"var": "route_1.answers.intent.choice", "eq": "knowledge_qa"},
         {"var": "route_1.answers.urgent.noul", "lt": 0.5}]}
```

支持的条件运算：

| 运算 | 说明 |
|---|---|
| `eq` / `ne` | 相等 / 不等 |
| `in` | 值在给定数组中 |
| `contains` | 字符串包含；若变量是数组/对象则判断元素/键是否存在 |
| `gt` / `gte` / `lt` / `lte` | 数值比较（两侧转为浮点数） |

- 同一个叶子条件可同时写多个运算（需全部满足）；`and` / `or` 接受非空条件数组，
  同一条件中不能混用 `and` 与 `or`；可任意嵌套。
- 未列出的运算会在校验阶段报错。

## 4. 执行与事件

- 无依赖的节点由 `asyncio.TaskGroup` 并发执行；token 等事件经无界队列即时送出，不攒批
- 每个节点开始/结束时内部产生 `node_start` / `node_end` 事件；失败产生 `node_error` 并终止整次运行
- 运行结束产生 `workflow_end`；异常也会以 `workflow_end.status = "error"` 收尾
- 对外 SSE 只下发 `answer_nodes` 的 `node_start`、`token`、`sentence`、`node_error` 与 `workflow_end`；
  内部节点事件与 `node_end` 只写入 `run_events` 表

`answer_type`：节点 `config.answer_type` 可以是任意字符串（如 `chat`、`action`），
编排器会在该节点的 `node_start.data.type` 中带出，下游可在内容生成前完成路由。
`answer_type` 不影响节点执行，只影响对外协议信号与最终答案组装。

### 最终答案如何组装

- 回答节点产生 `token` 事件：拼接为 `{"content": "..."}`
- 非流式回答节点：`node_end` 的输出对象直接作为 `answer`；
  若 `answer_type == "chat"` 且输出包含 `text` 字段，则规整为 `{"content": text}`
- 没有可用输出时 `answer` 为空字符串

## 5. 内置节点

### `llm_answer` — 文字回答 / 结构化输出

| config 字段 | 默认 | 说明 |
|---|---|---|
| `system` | 空 | system 提示词（空则不发 system 消息）；支持模板，通常注入 `{{kb_x.context}}` |
| `user` | `{{input.query}}` | user 消息内容；支持模板 |
| `history_limit` | `10` | 附带最近 N 条会话历史；0 表示不带历史 |
| `temperature` | `0.7` | 流式模式温度；**非流式固定为 0.0** |
| `model` | `LLM_ANSWER_MODEL` | 覆盖默认模型（流式与非流式一致） |
| `stream` | `true` | `true` 逐 token 输出；`false` 非流式结构化输出 |
| `sentences` | `false` | 流式模式下同步发 `sentence` 事件（按句切分并去 markdown） |
| `max_sentence_len` | `150` | `sentence` 单句长度上限（超长在软断点处切分） |
| `enable_thinking` | 不传 | 可选思考模式开关（部分模型支持） |
| `output_schema` | 空 | 非流式输出 schema（见下） |
| `json_schema` | `false` | 非流式时是否额外用模型侧 JSON Schema 严格约束（需模型支持） |
| `answer_type` | 空 | 协议层回答类型信号 |

流式输出：`{"text": "完整回答"}`，并逐 token / sentence 发事件。
非流式输出：校验并定序后的结构化 JSON 对象直接作为节点输出。
非流式校验失败会**自愈重试一次**（把错误信息与上次输出喂回模型）；仍不合格则节点报错。

`output_schema` 两种写法：

```json
// 扁平写法：字段全部必填
{"action": "string", "target": "string", "result": "string"}
```

```json
// JSON Schema 子集：支持 type / properties / required / enum / items /
// additionalProperties / minimum / maximum / minLength / maxLength / anyOf / oneOf / const
{
  "type": "object",
  "properties": {
    "action": {"type": "string", "enum": ["create", "update", "query", "other"]},
    "target": {"type": "string"},
    "result": {"type": "string"}
  },
  "required": ["action", "target", "result"],
  "additionalProperties": false
}
```

字段顺序：JSON Schema 写法按 `required` 数组顺序（未在 required 中的 properties 随后），
扁平写法按 schema 键顺序，未声明的额外字段追加在后面。这样避免工作流存入 PostgreSQL
jsonb 后对象键顺序被重排导致下游输出字段顺序漂移。

`sentence` 事件说明：按 `。！？；!?;\n` 切句，去掉 markdown 记号后的展示文本，
供逐句 TTS 消费；英文句号不单独作为断句符，避免误切小数。

### `llm_intent` — 意图识别 / 结构化抽取

| config 字段 | 默认 | 说明 |
|---|---|---|
| `prompt` / `system` | 空 | 系统提示词（`prompt` 优先，`system` 为兼容别名） |
| `user` | `{{input.query}}` | 用户消息 |
| `output_schema` | 空 | 结构校验与字段定序（写法同 `llm_answer`） |
| `json_schema` | `false` | 是否使用模型侧 JSON Schema |
| `model` | `LLM_INTENT_MODEL` | 模型覆盖 |
| `temperature` | 网关默认 `0.0` | 采样温度 |
| `enable_thinking` | 不传 | 可选思考模式开关 |

输出为结构化 JSON 对象（做 schema 校验，失败重试一次）。

### `kb_search` — 知识库混合检索

| config 字段 | 默认 | 说明 |
|---|---|---|
| `query` | `{{input.query}}` | 查询文本（模板） |
| `kb` | 空 | 知识库名；省略则检索所有知识库 |
| `top_k` | `RAG_TOP_K` | 最终送入回答模型的块数上限 |
| `per_intent_top_k` | 见说明 | 每个检索意图各取前 N 块；未设置时：多查询取 `RAG_PER_INTENT_TOP_K`，单查询取 `top_k` |
| `query_expand` | `true` | 是否先用 LLM 把问题拆成多个独立检索意图 |
| `intents_max` | `RAG_EXPAND_MAX_INTENTS` | 最多拆出的意图数 |
| `expand_prompt` | 空 | 节点级意图拆解提示词；支持 `{query}` / `{max_intents}` 占位符；留空用 `RAG_EXPAND_PROMPT` 或内置通用提示词 |
| `expand_model` | `LLM_INTENT_MODEL` | 拆解意图所用模型 |
| `rerank` | 见说明 | 是否启用 rerank；省略时：配置了 `RERANK_API_URL` + `RERANK_MODEL` 则启用，否则关闭 |
| `rerank_min_score` | `RAG_RERANK_MIN_SCORE` | rerank 相关度低分过滤阈值；0 = 关闭 |
| `vector_min_score` | `RAG_VECTOR_MIN_SCORE` | 向量相似度下限；0 = 关闭 |
| `vector_weight` | `RAG_VECTOR_WEIGHT` | 加权 RRF 向量路权重 |
| `text_weight` | `RAG_TEXT_WEIGHT` | 加权 RRF 词面路权重 |

输出：

```json
{
  "context": "块1正文\n\n---\n\n块2正文",
  "hits": [{"id": 1, "content": "...", "score": 0.92, "score_type": "rerank",
            "meta": {"source": "faq.json"}, "query": "原问题"}],
  "query_variants": ["原问题", "拆解意图1"],
  "retrieval": {"queries": ["原问题", "拆解意图1"], "degraded": []}
}
```

- `hits[].meta.source` 默认是来源文件名（文档块可覆盖）
- rerank 失败/超时/返回异常时自动降级为 RRF 排序，降级原因写入 `retrieval.degraded`（含错误码）
- 多意图检索总路数受 `EMBEDDING_BATCH_SIZE` 限制

### `decision` — 多问题结构化决策

| config 字段 | 默认 | 说明 |
|---|---|---|
| `backend` | `DECISION_BACKEND`（默认 `llm`） | `llm` 或 `systemone` |
| `state` | `{"content": "{{input.query}}"}` | 判定依据；支持模板，可为对象或字符串 |
| `instructions` | 空 | 额外全局判定要求（仅 llm 后端） |
| `questions` | 必填 | 问题定义对象，按问题 ID 组织 |
| `model` | 见说明 | llm 后端默认 `LLM_INTENT_MODEL`；systemone 默认 `DECISION_MODEL` |
| `json_schema` | `false` | llm 后端是否使用模型侧 JSON Schema（需模型支持） |
| `enable_thinking` | 不传 | 仅 llm 后端 |

问题类型：

- `choice`：`criteria` 为对象 `{选项: 说明}` 或数组；返回 `{"type": "choice", "choice": "<选项>", "confidence": 0~1}`（`confidence` 可选）
- `noul`：是非概率；返回 `{"type": "noul", "noul": 0~1}`（1 = 是，0 = 否）
- `score`：量表打分；返回 `{"type": "score", "score": 数值}`（可附 `criteria` 档位说明与 `label`）

每个问题还可以带 `instructions` 说明判断口径。输出：

```json
{
  "answers": {
    "intent": {"type": "choice", "choice": "knowledge_qa", "confidence": 0.9, "reason": "..."},
    "urgent": {"type": "noul", "noul": 0.0}
  },
  "backend": "llm",
  "model": "gpt-4o-mini"
}
```

条件边可直接引用：`{{route_1.answers.intent.choice}}`、`{{route_1.answers.urgent.noul}}`。

- llm 后端：严格校验选项/数值范围，失败自愈重试一次；
- systemone 后端：调用配置的 `DECISION_API_URL`，返回该服务原始响应（同样包含 `answers`）。

### `http_request` — 外部 HTTP 调用

| config 字段 | 默认 | 说明 |
|---|---|---|
| `url` | 必填 | 请求地址 |
| `method` | `GET` | HTTP 方法 |
| `params` / `headers` | 空 | 查询参数 / 请求头 |
| `json` / `data` / `content` | 空 | JSON 体 / 表单数据 / 原始内容 |
| `timeout` | `30` | 超时（秒） |
| `raise_for_status` | `false` | 为 true 时非 2xx 直接抛错 |

所有字段支持变量模板。输出 `{"status": 状态码, "body": 解析后的 JSON 或 {"text": ...}, "headers": {...}}`。

### `reply` — 静态回复

| config 字段 | 默认 | 说明 |
|---|---|---|
| `output` | `{}` | 输出内容（支持模板）；若解析结果不是对象则包装为 `{"value": ...}` |
| `answer_type` | 空 | 协议层回答类型信号 |

### `asr` — 语音识别（可选）

| config 字段 | 默认 | 说明 |
|---|---|---|
| `url` | `{{input.variables.audio_url}}` | 音频 URL（模板；解析为空时透传 `input.query`） |
| `provider` | `auto` | `auto` / `tencent` / `openai` |
| `format` | `mp3` | 音频格式 |
| `engine` | `16k_zh` | 腾讯云 ASR 引擎类型（仅 tencent） |
| `model` | `TRANSCRIBE_MODEL` | OpenAI 兼容转写模型名（仅 openai） |

输出 `{"text": 转写文本, "raw": 原始响应}`；无音频 URL 时输出 `{"text": input.query}`。
有音频但转写失败或响应异常时直接抛错。各 provider 的凭据配置见 [CONFIGURATION.md](CONFIGURATION.md)。

## 6. 自定义节点

见 [CONFIGURATION.md](CONFIGURATION.md) 第 8 节：在任意模块中用 `@register("type")` 定义 handler，
通过 `EXTRA_NODE_MODULES` 加载，即可在工作流里使用。