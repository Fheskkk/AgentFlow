-- AgentFlow schema（幂等）。__DIM__ 在应用启动时替换为 embedding 维度。
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;

-- 工作流定义（seeder / API 写入，按 name 幂等 upsert）
CREATE TABLE IF NOT EXISTS workflows (
  name       TEXT PRIMARY KEY,
  spec       JSONB NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 会话与消息
CREATE TABLE IF NOT EXISTS conversations (
  id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  title      TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS messages (
  id              BIGSERIAL PRIMARY KEY,
  conversation_id UUID NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
  run_id          TEXT,
  role            TEXT NOT NULL,          -- user / assistant
  content         TEXT NOT NULL,
  created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages (conversation_id, id);

-- 执行记录与事件 trace（调试工作流的核心依据）
CREATE TABLE IF NOT EXISTS runs (
  id              TEXT PRIMARY KEY,
  workflow        TEXT NOT NULL,
  conversation_id UUID,
  status          TEXT NOT NULL DEFAULT 'running',   -- running / ok / error
  error           TEXT,
  started_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at     TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS run_events (
  id      BIGSERIAL PRIMARY KEY,
  run_id  TEXT NOT NULL,
  node_id TEXT,
  type    TEXT NOT NULL,
  payload JSONB,
  ts      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_run_events_run ON run_events (run_id, id);

-- 知识库：文档表 + 分块表（向量 + trigram 双索引支持混合检索）
CREATE TABLE IF NOT EXISTS kb_documents (
  id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  kb           TEXT NOT NULL DEFAULT 'default',   -- 知识库名（自由命名，如 support / docs）
  filename     TEXT NOT NULL,
  content_hash TEXT NOT NULL,
  minio_key    TEXT,
  status       TEXT NOT NULL DEFAULT 'pending',  -- pending/ingesting/ready/failed
  error        TEXT,
  chunk_count  INT NOT NULL DEFAULT 0,
  meta         JSONB NOT NULL DEFAULT '{}',
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (kb, filename, content_hash)            -- 同名幂等的依据
);
-- 文档级内容幂等：同 kb 同内容（不看文件名）只保留一份
CREATE UNIQUE INDEX IF NOT EXISTS uq_kb_documents_kb_content_hash
  ON kb_documents (kb, content_hash);

CREATE TABLE IF NOT EXISTS kb_chunks (
  id           BIGSERIAL PRIMARY KEY,
  document_id  UUID NOT NULL REFERENCES kb_documents(id) ON DELETE CASCADE,
  chunk_index  INT  NOT NULL,
  content      TEXT NOT NULL,
  embedding    vector(__DIM__),
  meta         JSONB NOT NULL DEFAULT '{}',  -- 块级元数据（键值由调用方自由定义）
  content_hash TEXT,                         -- md5(参与 embedding 的完整文本)，块级去重
  created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_chunks_embedding ON kb_chunks
  USING hnsw (embedding vector_cosine_ops);
CREATE INDEX IF NOT EXISTS idx_chunks_trgm ON kb_chunks
  USING gin (content gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_chunks_content_hash ON kb_chunks (content_hash);