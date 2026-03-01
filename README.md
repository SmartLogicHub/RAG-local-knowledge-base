# 本地网页版论文知识库问答（RAG）助手（Windows）

离线可用（除首次模型下载），后端 `FastAPI`，本地推理使用 `Ollama`，向量库 `ChromaDB`，支持：
- Collection/Project 分组
- 上传即入库（去重、结构索引、分块、向量化）
- 问答（`vector / structure_guided / tree_only`）
- 一键论文卡片总结（多主题检索聚合）
- 引用可展开证据片段
- 文件管理（列表、删除、重建索引、重置）
- 防胡编（Draft -> Check(JSON) -> Rewrite + 服务器引用覆盖检查）
- Markdown 导出

## 1. 环境准备（Windows）

1. 安装 Python 3.10~3.12（推荐 3.11，暂不建议 3.14）
2. 安装并启动 Ollama：<https://ollama.com/download>
3. 在项目目录执行：

```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -U pip
pip install -r requirements.txt
```

## 2. 模型拉取

```powershell
ollama pull deepseek-r1:1.5b
ollama pull nomic-embed-text
```

## 3. 配置

复制配置模板：

```powershell
copy config.example.json config.json
```

可修改项（无需改代码）：
- `LLM_MODEL`
- `EMBED_MODEL`
- `TOP_K`
- `CHUNK_SIZE`
- `CHUNK_OVERLAP`
- `TEMPERATURE`
- `MAX_UPLOAD_MB`
- `OLLAMA_HOST`

## 4. 启动

```powershell
uvicorn app:app --host 127.0.0.1 --port 8000
```

打开浏览器：<http://127.0.0.1:8000>

默认仅本机访问。  
若要局域网访问可改为 `--host 0.0.0.0`（请自行加鉴权和网络隔离）。

## 5. 快速使用流程（验收流程）

1. 新建/选择 collection
2. 上传 pdf/txt/md/docx 等文件
3. 查看 `/files` 列表
4. 点击“生成论文卡片”得到 Markdown 总结（含引用）
5. 提问得到答案（含引用 + 可展开证据）
6. `scope=doc` 时仅在单文档检索
7. 删除文件后该内容不再被检索
8. 导出 Markdown

## 6. /health 使用与排查

访问：<http://127.0.0.1:8000/health>

返回内容包含：
- Ollama 是否可连接
- 需要模型是否存在
- 修复建议（例如 `ollama pull ...`）

常见问题：
- Ollama 未启动：执行 `ollama serve`
- 端口不对：检查 `config.json` 的 `OLLAMA_HOST`
- 模型缺失：按提示执行 `ollama pull ...`
- Chroma 初始化失败（常见于 Python 3.14）：请改用 Python 3.10~3.12 后重装依赖

## 7. 扫描 PDF（OCR）说明

当前实现在 PDF 无文本时会返回友好提示：
- “PDF 无可提取文本，疑似扫描件。请启用 OCR 后再入库。”

已预留 OCR 增强位。你可后续接入：
- `pytesseract`（需安装 Tesseract）
- 或 `PaddleOCR`

## 8. 接口概览

- `GET /health`
- `GET /collections`
- `POST /collections`
- `POST /upload`（multipart/form-data：`collection` + `file`）
- `GET /files?collection=...`
- `GET/POST /delete`
- `GET/POST /reindex`
- `GET /reindex_all`
- `POST /reset`
- `POST /ask`
- `POST /paper/summary`
- `POST /export/markdown`

## 9. 常见问题（FAQ）

### Q1: Chroma 删除兼容性怎么处理？
A1: 删除逻辑优先 `where={"doc_id": ...}`；若版本不支持则回退到先 `get ids` 再 `delete(ids=...)`。

### Q2: 重复上传会怎样？
A2: 同一 collection 内按文件 `sha256` 去重。命中后 `skipped=true`，不重复入库。

### Q3: 如何切换 collection？
A3: 前端下拉框选择 collection；上传、问答、总结、导出、删除、重建都基于当前 collection。

### Q4: 为什么 fixed=true？
A4: 触发了防胡编修正（自检 fail 或缺引用）。系统已做保守改写并执行服务器端引用覆盖检查。

## 10. 目录结构

```text
.
├─ app.py
├─ index.html
├─ requirements.txt
├─ config.example.json
├─ .gitignore
├─ static/
│  ├─ app.js
│  └─ style.css
├─ uploads/        # 运行时生成
├─ vectordb/       # 运行时生成
└─ exports/        # 导出结果
```
