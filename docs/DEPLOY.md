# 部署指南

## 前置条件

- **Docker**：Docker Engine + Docker Compose v2（`docker compose version` 可正常输出版本号）。
  本文命令均通过容器执行，宿主机无需安装 Python 或其它运行时。
- **出网**：服务器需能访问你在 `.env` 中配置的模型服务地址（如 `api.openai.com`、
  `dashscope.aliyuncs.com`，或自建 vLLM / Ollama 等）；如启用 rerank、SystemOne、ASR，
  还需能访问对应服务地址。
- **端口**：`8000`（API 与 SSE，需对外开放）；`9001`（对象存储控制台，默认仅绑定 `127.0.0.1`）。
  PostgreSQL 与对象存储 S3 端口默认只在容器网络内使用，无需映射到宿主机。
- **配置**：复制 `.env.example` 为 `.env`，填写模型地址、Key、模型名与 embedding 维度。
  `.env` 含真实密钥，已被 `.gitignore` 忽略，**不要提交到版本库**。

## 首次部署

在项目根目录执行：

```bash
cp .env.example .env      # 按实际环境填写 .env
docker compose up -d --build --wait
```

首次启动会自动建表（含 pgvector / pg_trgm 扩展与向量索引）、创建对象存储桶；
`--wait` 会等待全部服务健康检查通过，返回 0 即表示服务就绪。

灌入工作流与知识库（幂等，可重复执行；更新工作流或知识库后也执行这一步）：

```bash
docker compose --profile seed run --rm --build seeder
```

- 工作流源：`seed/workflows/*.json`
- 知识库源：`seed/kb/<库名>/...`（支持 `.json` 块数组与 `.txt` 键值档案）
- 灌库会调用真实 embedding 接口；首次灌入示例数据量很小，几秒内完成

> 如要使用自定义种子目录，可替换/挂载 `seed/` 目录，或设置 `SEED_DIR` 环境变量；
> 使用 Docker 时需把该目录挂载进 `seeder` 容器（可修改 `docker-compose.yml` 中 `seeder.volumes`）。

## 验证

### 健康检查

```bash
curl -s localhost:8000/health
# {"status":"ok"}

curl -s localhost:8000/api/workflows
# 应返回示例工作流：customer_service、knowledge_qa、support_assistant
```

### 流式问答

```bash
curl -N -X POST localhost:8000/api/chat \
  -H 'Content-Type: application/json' \
  -d '{"workflow":"knowledge_qa","query":"退换货政策是什么？"}'
```

`-N` 用于禁用 curl 输出缓冲；缺少该参数时可能观察到假性卡顿。
预期事件顺序：`node_start`（携带 `type`）→ `token` 增量（与 `sentence` 交错）→ `workflow_end`。

### 契约冒烟

`scripts/smoke_chat.py` 校验事件时序与 answer 形状（在 app 容器内执行，依赖真实模型）：

```bash
docker compose cp scripts/smoke_chat.py app:/tmp/
docker compose exec -T app python /tmp/smoke_chat.py
```

默认运行 `knowledge_qa` 的 chat 流式用例；测试非流式结构化输出可指定参数：

```bash
docker compose exec -T app python /tmp/smoke_chat.py \
  --workflow support_assistant \
  --query "请帮我登记一个问题：登录后偶尔会自动退出" \
  --expect-type action --expect-fields action,target,result
```

### 对话测试台

```bash
docker compose run --rm -p 8001:8001 -v "$PWD/tests/e2e:/e2e" app \
  python /e2e/server.py --api http://app:8000
```

浏览器打开 `http://localhost:8001`，可逐帧查看 SSE 事件流并查看断言结果；
批量回归：

```bash
docker compose run --rm -v "$PWD/tests/e2e:/e2e" app \
  python /e2e/runner.py --api http://app:8000
```

## 更新与维护

### 更新代码 / 工作流 / 知识库

```bash
git pull --ff-only
docker compose up -d --build --wait
docker compose --profile seed run --rm --build seeder
```

- seeder 对工作流按名称覆盖，对知识库文档按内容哈希跳过或同名更新，可安全重复执行
- 修改 `KB_TITLE_TEMPLATE` 后，已有文档可通过 `POST /api/kb/documents/{doc_id}/reprocess` 重建块

### 清空数据

```bash
docker compose down -v    # 危险：删除 PostgreSQL 与对象存储卷
```

修改 `EMBEDDING_DIMENSIONS` 或更换 embedding 模型后需要清空数据卷并重新灌库。

### 常用运维

```bash
docker compose logs -f app          # 查看应用日志
docker compose down                 # 停止服务（保留数据卷）
docker compose start                # 重新启动
```

## 生产环境注意事项

- **鉴权**：服务本身不内置认证，请部署在内网或反向代理/网关之后并启用访问控制
- **反向代理与 SSE**：Nginx 等代理需关闭响应缓冲，建议配置：

  ```nginx
  location /api/chat {
      proxy_pass http://127.0.0.1:8000;
      proxy_buffering off;
      proxy_cache off;
      proxy_read_timeout 300s;
  }
  ```

- **数据库与对象存储凭据**：`docker-compose.yml` 的默认账号仅供本地/演示使用；
  可在 `.env` 中设置 `POSTGRES_USER`、`POSTGRES_PASSWORD`、`POSTGRES_DB`、`MINIO_ROOT_USER`、
  `MINIO_ROOT_PASSWORD` 覆盖（Compose 会自动代入 app / seeder / 健康检查）。
  生产环境请使用强密码，避免直接暴露 `5432`、`9000`、`9001`；修改已有数据卷的数据库账号需同步重建数据卷
- **密钥管理**：`.env` 仅保存在部署机，限制文件权限；不要写入工作流 JSON 或提交到仓库
- **扩容**：应用与编排器无状态；并发限制主要取决于模型服务配额（`LLM_MAX_CONCURRENCY`）
  与数据库连接池（`PG_POOL_MAX`）