# pdf_cleaner — PDF 文档清洗工具（独立运行，可整体复制）

把 PDF 文档转换成 **AgentFlow 知识库可灌入的块数组 .json**。
本目录自包含（依赖、提示词、代码齐全），与 AgentFlow 服务运行时无 import 关系，
`pip install -r requirements.txt` 后可整体拷贝到任意机器单独使用。
部署 AgentFlow 时**不需要**本目录，只需要它的产物。

## 目录结构

```
pdf_cleaner/
├── .env.example        # 模型配置示例（复制为 .env 填写）
├── prompt.txt          # 可编辑的 LLM 清洗提示词（按你的领域与 meta 字段定制）
├── requirements.txt    # pymupdf4llm / openai / python-dotenv / dashscope(可选 OCR)
├── inputs/             #   PDF 源文件放这里（支持子目录分类）
├── inputs_smoke/       #   冒烟测试输入
├── outputs/            #   产物输出（markdown / chunks / json 三级）
└── pdf_cleaner/        #   清洗流水线包
```

## 用法

```bash
cd tools/pdf_cleaner
pip install -r requirements.txt
cp .env.example .env                   # 填写 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL
# 编辑 prompt.txt，按自己的资料类型调整保留规则与 meta 字段

# 把待清洗 PDF 放到 inputs/（支持子目录分类）
python -m pdf_cleaner                        # 全量流水线（Step1→2→3）
python -m pdf_cleaner --step 1               # 单步: 1=PDF→MD 2=MD→Chunk 3=Chunk→JSON
python -m pdf_cleaner --file inputs/某文档.pdf            # 单个文件全流程
python -m pdf_cleaner.smoke_test             # 冒烟（inputs_smoke/ 下的测试文档）
```

产物在 `outputs/json/`（一个文档一个 .json），拷入 AgentFlow 仓库
`seed/kb/<知识库名>/` 后重新灌库；运行时上传走 `POST /api/kb/documents?kb=<知识库名>`
（见 `docs/API.md`）。

## 模型与配置

- 文本清洗走 OpenAI 兼容接口：`LLM_BASE_URL`（默认 `https://api.openai.com/v1`）、
  `LLM_API_KEY`（也兼容 `DASHSCOPE_API_KEY`）、`LLM_MODEL`（默认 `gpt-4o-mini`）。
- `LLM_BASE_URL` 可指向任意 OpenAI 兼容服务（DashScope 兼容入口、vLLM、Ollama 等）。
- Step 1 的扫描件兜底 OCR 使用 DashScope 视觉模型（`VLM_MODEL`，默认 `qwen-vl-plus`）；
  不需要 OCR 时无需配置 DashScope Key。
- 输入上限由 `LLM_MAX_INPUT_CHARS` 控制，默认 0 = 不截断；分节上限 `LLM_SECTION_MAX_CHARS`。
- 可选 `LLM_ENABLE_THINKING=true/false` 透传思考模式开关（部分模型支持）。

## 产物契约（与 AgentFlow 的唯一耦合点）

`[{"content": "块正文", "meta": {...}, "title": "可选标题"}]`：
- 顶层为块数组，每块 `content` 为非空字符串，`meta` 为对象，`title` 可选
- AgentFlow 解析器：`app/rag/formats.py` 的 `parse_json_doc`
- 需要把某个 meta 字段拼为标题行参与 embedding 时，可在 AgentFlow 的 `.env` 中设置
  `KB_TITLE_TEMPLATE`，例如 `KB_TITLE_TEMPLATE=【{category}】{title}`