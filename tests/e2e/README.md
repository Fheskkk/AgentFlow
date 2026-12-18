# tests/e2e — 对话接口测试台

对 `POST /api/chat` 的端到端测试设施：简易前端看流式事件 + 数据驱动的批量回归。
与 `tests/unit/`（离线冒烟测试，不依赖外部服务）和 `scripts/smoke_chat.py`（部署后单条契约冒烟）分工不同：
**这里是用例库驱动的可视化调试与回归工具。**

## 组成

```
server.py        测试台服务：静态前端 + /api/chat 流式代理（逐帧不缓冲）+ 用例/运行记录 API
runner.py        批量执行 cases/，输出 runs/report.jsonl
checks.py        共享断言层（server 与 runner 同一口径，契约见 docs/API.md）
cases/*.json     用例库：request + expect（断言）+ rubric（可选的人工/LLM 打分说明）
static/index.html 简易前端（单条对话 + 运行历史回看，无外部依赖）
runs/            运行记录（runs.jsonl / report.jsonl，不入库）
```

## 启动

```bash
# 容器内（tests 不进镜像，需挂载；app 容器已含 fastapi/uvicorn/httpx）
docker compose run --rm -p 8001:8001 -v "$PWD/tests/e2e:/e2e" app \
    python /e2e/server.py --api http://app:8000

# 或裸机（已安装 requirements.txt 依赖）
python tests/e2e/server.py --port 8001 --api http://localhost:8000
```

浏览器打开 `http://localhost:8001`：选择用例（或手动填写 workflow / query / variables）→ 发送 →
左栏看到实际发送的 JSON，右栏看到逐帧到达的事件流、回答全文与契约断言。

## 批量执行

```bash
docker compose run --rm -v "$PWD/tests/e2e:/e2e" app python /e2e/runner.py --api http://app:8000
# 或裸机：python tests/e2e/runner.py [--case chat_qa] [--out 路径]
```

`runs/report.jsonl` 每行一条：`{case, passed, stats, checks, answer, events}`。
`stats.timeline` 是逐事件到达时间轴（ms），可用于观察首 token 延迟与流式行为。

## 新增用例

在 `cases/` 下新增 `xx.json`（文件名即用例 id）：

```json
{
  "name": "用例显示名",
  "request": {"workflow": "knowledge_qa", "query": "你的问题", "variables": {}},
  "expect": {
    "answer_type": "chat",
    "min_tokens": 1,
    "answer_fields": ["content"]
  },
  "rubric": "可选的评分标准说明"
}
```

- `expect.answer_type`：期望的 `node_start.data.type`；`chat` 会检查 token 流与 `answer.content`，
  其他类型默认检查无 token 且包含 `answer_fields`（可用 `no_tokens: false` 关闭）。
- 默认示例用例对应 `seed/workflows/` 里的 `knowledge_qa` 与 `support_assistant`；
  换成自己的工作流时，把 `request.workflow`、`query` 和 `expect` 改掉即可。