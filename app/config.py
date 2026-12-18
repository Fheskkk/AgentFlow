"""应用配置：全部来自环境变量 / .env。

默认按 OpenAI 兼容协议配置模型服务；更换服务商时只需修改 .env，不要写进代码。
"""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # ---- LLM（任意 OpenAI 兼容接口）----
    llm_api_key: str = ""
    dashscope_api_key: str = ""          # 兼容使用 DASHSCOPE_API_KEY 的部署
    llm_base_url: str = "https://api.openai.com/v1"
    llm_answer_model: str = "gpt-4o-mini"
    llm_intent_model: str = "gpt-4o-mini"
    llm_max_concurrency: int = 20        # 同时在途 LLM 调用闸门，防 429 雪崩
    llm_max_retries: int = 2
    llm_timeout: float = 60.0

    # ---- Embedding ----
    embedding_model: str = "text-embedding-3-small"
    embedding_dimensions: int = 1536     # 必须与模型输出维度一致（首次建表后不可直接修改）
    embedding_batch_size: int = 10       # 单次 embedding 请求的文本条数上限
    embedding_base_url: str = ""         # 留空复用 LLM_BASE_URL（模型与对话服务不同地址时可单独配置）
    embedding_api_key: str = ""          # 留空复用 LLM_API_KEY
    embedding_send_dimensions: bool = True  # 是否向 embedding 接口传 dimensions 参数

    # ---- Rerank（可选；RERANK_API_URL 留空即不启用）----
    rerank_api_url: str = ""             # 完整 rerank 接口地址
    rerank_api_key: str = ""             # 留空时复用主 LLM Key
    rerank_model: str = ""
    rerank_protocol: str = "standard"    # standard | dashscope
    llm_rerank_timeout: float = 5.0      # rerank 短超时：失败自动降级 RRF
    llm_rerank_concurrency: int = 8
    llm_rerank_request_concurrency: int = 3

    # ---- RAG 检索（全局默认，工作流 kb_search 节点 config 可逐节点覆盖）----
    rag_top_k: int = 5                   # 最终送入回答模型的块数上限
    rag_per_intent_top_k: int = 5        # 多意图检索：每个意图各取前 N 块
    rag_expand_max_intents: int = 9      # 意图拆解上限（受 embedding 批量上限约束）
    rag_expand_prompt: str = ""          # 全局自定义意图拆解提示词；留空用内置通用提示词
    rag_rerank_min_score: float = 0.0    # rerank 低分过滤阈值；0 = 不过滤
    rag_vector_min_score: float = 0.0    # 向量相似度下限；0 = 不过滤
    text_route: str = "bm25"             # 词面路算法：bm25 | trgm
    rag_vector_weight: float = 1.0       # 加权 RRF：向量路权重
    rag_text_weight: float = 1.0         # 加权 RRF：词面路权重

    # ---- 决策模型后端（可选；系统默认用普通 LLM 完成结构化决策）----
    # llm：任意 OpenAI 兼容模型；systemone：TypeSafe System One 协议
    decision_backend: str = "llm"
    decision_api_url: str = ""           # systemone 完整接口地址（形如 .../compatible-mode/v1/systemone）
    decision_api_key: str = ""           # 留空复用 LLM_API_KEY
    decision_model: str = "decision-model-preview"
    decision_timeout: float = 60.0

    # ---- 语音识别（可选；使用 asr 节点时配置）----
    tencent_secret_id: str = ""
    tencent_secret_key: str = ""
    transcribe_model: str = "whisper-1"  # asr 节点 provider=openai 时的模型名
    transcribe_base_url: str = ""        # 留空复用 LLM_BASE_URL
    transcribe_api_key: str = ""         # 留空复用 LLM_API_KEY

    # ---- 知识库灌库 ----
    # 可选：为块生成参与 embedding 的标题行模板，例如 "【{category}】{topic}"。
    # 空字符串表示不自动生成标题（块也可自带 title 字段）。
    kb_title_template: str = ""
    seed_dir: str = ""                   # 种子数据目录；留空使用项目内 seed/

    # ---- 扩展节点 ----
    # 逗号分隔的 Python 模块路径，启动时自动导入并注册其中的节点类型
    extra_node_modules: str = ""

    # ---- Postgres ----
    pg_dsn: str = "postgresql://agentflow:agentflow@localhost:5432/agentflow"
    pg_pool_min: int = 2
    pg_pool_max: int = 16

    # ---- MinIO / S3 兼容对象存储 ----
    minio_endpoint: str = "localhost:9000"
    minio_access_key: str = "agentflow"
    minio_secret_key: str = "agentflow-secret"
    minio_bucket: str = "agentflow"
    minio_secure: bool = False

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @property
    def effective_llm_api_key(self) -> str:
        return self.llm_api_key or self.dashscope_api_key

    @property
    def effective_embedding_base_url(self) -> str:
        return self.embedding_base_url or self.llm_base_url

    @property
    def effective_embedding_api_key(self) -> str:
        return self.embedding_api_key or self.effective_llm_api_key

    @property
    def effective_rerank_api_key(self) -> str:
        return self.rerank_api_key or self.effective_llm_api_key

    @property
    def effective_decision_api_key(self) -> str:
        return self.decision_api_key or self.effective_llm_api_key

    @property
    def effective_transcribe_base_url(self) -> str:
        return self.transcribe_base_url or self.llm_base_url

    @property
    def effective_transcribe_api_key(self) -> str:
        return self.transcribe_api_key or self.effective_llm_api_key

    @property
    def rerank_enabled(self) -> bool:
        return bool(self.rerank_api_url and self.rerank_model)


settings = Settings()