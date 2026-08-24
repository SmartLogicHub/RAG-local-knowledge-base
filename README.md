# 本地论文知识库

一个在 Windows 本机运行的论文与资料问答工具。后端使用 FastAPI，通过 Ollama 完成本地推理和向量化，并使用 ChromaDB 保存检索索引。

除首次下载模型外，默认流程可以离线运行；文档、索引、导出结果和模型请求都保留在本机。

## 核心能力

- 按 Collection / Project 隔离不同课题或资料集。
- 上传后自动去重、解析结构、分块并建立向量索引。
- 支持 PDF、CAJ、DOCX、TXT、Markdown、Python、JSON、YAML 和 CSV。
- 提供 `vector`、`structure_guided`、`tree_only` 三种问答策略。
- 生成带引用的论文卡片和 Markdown 总结。
- 在答案中提供可展开的证据片段。
- 支持按单篇文档限制检索范围。
- 管理文件、删除内容、重建索引、重置资料库和导出 Markdown。
- 使用“草稿 → JSON 自检 → 保守改写 → 服务器端引用覆盖检查”降低无依据回答。

## 工作流程

```mermaid
flowchart LR
    A[上传资料] --> B[解析与去重]
    B --> C[结构索引与分块]
    C --> D[Ollama 向量化]
    D --> E[ChromaDB]
    Q[用户提问] --> R[检索证据]
    E --> R
    R --> L[Ollama 生成草稿]
    L --> V[自检与引用覆盖检查]
    V --> O[答案与证据片段]
```

## 环境要求

- Windows
- Python `3.10`～`3.12`，推荐 `3.11`
- [Ollama](https://ollama.com/download)

Python `3.14` 下 ChromaDB 兼容性可能有问题，当前不建议使用。

## 安装

```powershell
git clone https://github.com/SmartLogicHub/RAG-local-knowledge-base.git
cd RAG-local-knowledge-base
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

启动 Ollama，并拉取默认模型：

```powershell
ollama pull deepseek-r1:1.5b
ollama pull nomic-embed-text
```

## 配置

复制示例配置：

```powershell
Copy-Item config.example.json config.json
```

| 配置 | 作用 |
| --- | --- |
| `OLLAMA_HOST` | Ollama 服务地址 |
| `LLM_MODEL` | 生成答案使用的模型 |
| `EMBED_MODEL` | 向量化模型 |
| `TOP_K` | 每次检索返回的候选数量 |
| `CHUNK_SIZE` | 文本分块大小 |
| `CHUNK_OVERLAP` | 相邻分块重叠长度 |
| `TEMPERATURE` | 生成温度 |
| `MAX_UPLOAD_MB` | 单文件上传上限 |

其余问答长度和超时参数也可以在 `config.json` 中调整。

## 启动

```powershell
uvicorn app:app --host 127.0.0.1 --port 8000
```

打开 <http://127.0.0.1:8000>。

默认只允许本机访问。如果改用 `--host 0.0.0.0` 对局域网开放，请自行添加鉴权、主机防火墙和网络隔离；项目本身不提供账号系统。

## 使用流程

1. 新建或选择 Collection。
2. 上传资料并等待解析与索引完成。
3. 在文件列表中确认入库结果。
4. 生成论文卡片，或直接提出带范围的研究问题。
5. 检查答案引用和可展开证据。
6. 按需导出 Markdown。
7. 删除资料后，可通过检索验证它已不再参与回答。

同一 Collection 内使用文件 `sha256` 去重；重复文件不会再次入库。

## CAJ 与扫描 PDF

Windows 下通过 `cajcvtpdf` 将 CAJ 转换为 PDF 后再解析。如果转换失败，请确认依赖安装完整，并按照错误信息配置 `mutool`。

PDF 没有可提取文本时，程序会提示“疑似扫描件，需要 OCR”。当前仓库尚未内置 OCR，可后续接入 Tesseract 或 PaddleOCR。

## 健康检查与排错

访问 <http://127.0.0.1:8000/health>，可以查看：

- Ollama 是否可连接；
- 配置的生成模型与向量模型是否存在；
- 对应修复建议。

常见情况：

- Ollama 未启动：运行 `ollama serve`。
- 模型缺失：运行页面提示的 `ollama pull ...`。
- 端口或地址错误：检查 `config.json` 中的 `OLLAMA_HOST`。
- Chroma 初始化失败：换用 Python `3.10`～`3.12` 后重新创建虚拟环境。

## 接口

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `GET` | `/health` | 健康检查 |
| `GET` / `POST` | `/collections` | 查询或创建资料集 |
| `POST` | `/upload` | 上传并索引文件 |
| `GET` | `/files` | 查询资料集文件 |
| `GET` / `POST` | `/delete` | 删除文件 |
| `GET` / `POST` | `/reindex` | 重建单个资料集 |
| `GET` | `/reindex_all` | 重建全部资料集 |
| `POST` | `/reset` | 重置资料库 |
| `POST` | `/ask` | 提问 |
| `POST` | `/paper/summary` | 生成论文卡片 |
| `POST` | `/export/markdown` | 导出 Markdown |

## 本地数据

```text
uploads/    上传文件
vectordb/   ChromaDB 索引
exports/    Markdown 导出结果
config.json 本机配置
```

这些运行目录均不应提交到 GitHub。删除或重置前请先自行备份重要资料。

## 测试

```powershell
python -m unittest discover -s tests -v
```

## 许可证

当前仓库尚未包含 `LICENSE`，因此尚未明确授予复制、修改或分发许可。请在使用或再分发前与仓库所有者确认授权。
