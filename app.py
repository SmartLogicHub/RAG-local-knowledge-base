from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Tuple
from urllib.parse import quote

import fitz
import requests
from docx import Document
from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

try:
    from chromadb import PersistentClient

    CHROMA_IMPORT_ERROR: Optional[Exception] = None
except Exception as chroma_exc:  # pragma: no cover - env specific
    PersistentClient = None  # type: ignore[assignment]
    CHROMA_IMPORT_ERROR = chroma_exc

APP_ROOT = Path(__file__).resolve().parent
UPLOADS_DIR = APP_ROOT / "uploads"
VECTORDB_DIR = APP_ROOT / "vectordb"
EXPORT_DIR = APP_ROOT / "exports"
STATIC_DIR = APP_ROOT / "static"
CONFIG_PATH = APP_ROOT / "config.json"

DEFAULT_CONFIG: Dict[str, Any] = {
    "OLLAMA_HOST": "http://127.0.0.1:11434",
    "LLM_MODEL": "deepseek-r1:1.5b",
    "EMBED_MODEL": "nomic-embed-text",
    "TOP_K": 6,
    "CHUNK_SIZE": 900,
    "CHUNK_OVERLAP": 150,
    "TEMPERATURE": 0.2,
    "MAX_UPLOAD_MB": 50,
    "ASK_MAX_PROMPT_HITS": 4,
    "ASK_EVIDENCE_CHARS": 420,
    "ASK_DRAFT_MAX_TOKENS": 360,
    "ASK_DRAFT_TIMEOUT_SEC": 90,
}

SUPPORTED_EXTENSIONS = {
    ".pdf",
    ".caj",
    ".docx",
    ".txt",
    ".md",
    ".py",
    ".json",
    ".yaml",
    ".yml",
    ".csv",
}

INVALID_PATH_CHARS = r'[<>:"/\\|?*\x00-\x1f]'


class ScanPdfNeedsOCRError(Exception):
    """PDF has no extractable text and likely needs OCR."""


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def load_config() -> Dict[str, Any]:
    config = DEFAULT_CONFIG.copy()
    if CONFIG_PATH.exists():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for key, value in loaded.items():
                    if key in config:
                        config[key] = value
        except Exception as exc:
            print(f"[WARN] Failed to load config.json: {exc}")

    for key in (
        "TOP_K",
        "CHUNK_SIZE",
        "CHUNK_OVERLAP",
        "MAX_UPLOAD_MB",
        "ASK_MAX_PROMPT_HITS",
        "ASK_EVIDENCE_CHARS",
        "ASK_DRAFT_MAX_TOKENS",
        "ASK_DRAFT_TIMEOUT_SEC",
    ):
        try:
            config[key] = int(config[key])
        except Exception:
            config[key] = int(DEFAULT_CONFIG[key])

    try:
        config["TEMPERATURE"] = float(config["TEMPERATURE"])
    except Exception:
        config["TEMPERATURE"] = float(DEFAULT_CONFIG["TEMPERATURE"])

    config["OLLAMA_HOST"] = str(config["OLLAMA_HOST"]).strip().rstrip("/")
    config["LLM_MODEL"] = str(config["LLM_MODEL"]).strip()
    config["EMBED_MODEL"] = str(config["EMBED_MODEL"]).strip()
    return config


CONFIG = load_config()
CONFIG_MTIME: Optional[float] = (
    CONFIG_PATH.stat().st_mtime if CONFIG_PATH.exists() else None
)
BUILD_ID = "2026-02-28-rag-fix-5"

for directory in (UPLOADS_DIR, VECTORDB_DIR, EXPORT_DIR, STATIC_DIR):
    directory.mkdir(parents=True, exist_ok=True)

CHROMA_CLIENT = PersistentClient(path=str(VECTORDB_DIR)) if PersistentClient else None

app = FastAPI(title="Local Paper RAG Assistant", version="1.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def refresh_config_if_needed(force: bool = False) -> None:
    global CONFIG, CONFIG_MTIME
    try:
        current_mtime = CONFIG_PATH.stat().st_mtime if CONFIG_PATH.exists() else None
    except Exception:
        current_mtime = None

    should_reload = force or current_mtime != CONFIG_MTIME
    if not should_reload:
        return

    CONFIG = load_config()
    CONFIG_MTIME = current_mtime
    print(
        f"[INFO] Config reloaded from {CONFIG_PATH} | "
        f"LLM_MODEL={CONFIG.get('LLM_MODEL')} | EMBED_MODEL={CONFIG.get('EMBED_MODEL')}"
    )


class CollectionCreateRequest(BaseModel):
    name: str


class AskRequest(BaseModel):
    collection: str
    question: str
    scope: Literal["all", "doc"] = "all"
    doc_id: Optional[str] = None
    mode: Literal["vector", "structure_guided", "tree_only"] = "vector"
    top_k: Optional[int] = None


class SummaryRequest(BaseModel):
    collection: str
    doc_id: str
    format: Literal["markdown"] = "markdown"
    summary_type: Literal["card"] = "card"
    mode: Literal["vector", "structure_guided", "tree_only"] = "structure_guided"
    top_k: Optional[int] = None


class DeleteRequest(BaseModel):
    collection: str
    doc_id: str
    delete_file: bool = True


class ReindexRequest(BaseModel):
    collection: str
    doc_id: Optional[str] = None


class ResetRequest(BaseModel):
    collection: str
    confirm: bool = False
    delete_files: bool = False


class ExportRequest(BaseModel):
    collection: str
    content: str
    references: List[Dict[str, Any]] = Field(default_factory=list)
    doc_id: Optional[str] = None
    title: Optional[str] = None


class CollectionRequest(BaseModel):
    collection: str


def sanitize_name(value: str, fallback: str) -> str:
    cleaned = Path(str(value)).name
    cleaned = cleaned.replace("\x00", "")
    cleaned = re.sub(INVALID_PATH_CHARS, "_", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    return cleaned or fallback


def sanitize_collection_name(name: str) -> str:
    cleaned = sanitize_name(name, "default")
    return cleaned.replace(" ", "_")


def safe_filename(name: str) -> str:
    return sanitize_name(name, "file")


def ensure_unique_filename(directory: Path, filename: str) -> str:
    candidate = filename
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    idx = 1
    while (directory / candidate).exists():
        candidate = f"{stem}({idx}){suffix}"
        idx += 1
    return candidate


def collection_dir(collection: str) -> Path:
    return UPLOADS_DIR / sanitize_collection_name(collection)


def collection_index_path(collection: str) -> Path:
    return collection_dir(collection) / "index.json"


def tree_path(collection: str, doc_id: str) -> Path:
    return collection_dir(collection) / f"{doc_id}_tree.json"


def evidence_cache_dir(collection: str) -> Path:
    return collection_dir(collection) / ".cache"


def clear_doc_evidence_cache(collection: str, doc_id: str) -> int:
    cdir = evidence_cache_dir(collection)
    if not cdir.exists():
        return 0
    removed = 0
    for item in cdir.glob(f"{doc_id}_p*.png"):
        try:
            item.unlink()
            removed += 1
        except Exception:
            continue
    return removed


def clear_collection_evidence_cache(collection: str) -> int:
    cdir = evidence_cache_dir(collection)
    if not cdir.exists():
        return 0
    removed = 0
    for item in cdir.glob("*.png"):
        try:
            item.unlink()
            removed += 1
        except Exception:
            continue
    return removed


def ensure_collection(collection: str) -> str:
    normalized = sanitize_collection_name(collection)
    cdir = collection_dir(normalized)
    cdir.mkdir(parents=True, exist_ok=True)
    idx = collection_index_path(normalized)
    if not idx.exists():
        payload = {"collection": normalized, "updated_at": now_iso(), "files": []}
        idx.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return normalized


def load_index(collection: str) -> Dict[str, Any]:
    normalized = ensure_collection(collection)
    idx_path = collection_index_path(normalized)
    try:
        payload = json.loads(idx_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("index.json is not an object")
    except Exception:
        payload = {"collection": normalized, "updated_at": now_iso(), "files": []}
    payload.setdefault("collection", normalized)
    payload.setdefault("files", [])
    payload.setdefault("updated_at", now_iso())
    return payload


def save_index(collection: str, payload: Dict[str, Any]) -> None:
    normalized = ensure_collection(collection)
    payload["collection"] = normalized
    payload["updated_at"] = now_iso()
    collection_index_path(normalized).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def vector_collection_name(collection: str) -> str:
    normalized = sanitize_collection_name(collection)
    base = re.sub(r"[^0-9A-Za-z_-]+", "_", normalized)[:40] or "default"
    digest = hashlib.sha1(normalized.encode("utf-8")).hexdigest()[:10]
    return f"kb_{base}_{digest}"


def ensure_chroma_ready() -> None:
    if CHROMA_CLIENT is not None:
        return

    detail = "ChromaDB 不可用，可能是 Python 与 chromadb 版本不兼容。"
    hint = (
        "建议使用 Python 3.10~3.12；若为 Python 3.14，请降级后重装依赖。"
        f" 导入错误: {CHROMA_IMPORT_ERROR}"
    )
    raise HTTPException(status_code=503, detail=f"{detail} {hint}")


def get_vector_collection(collection: str):
    ensure_chroma_ready()
    name = vector_collection_name(collection)
    assert CHROMA_CLIENT is not None
    return CHROMA_CLIENT.get_or_create_collection(name=name)


def list_collection_names() -> List[str]:
    if not UPLOADS_DIR.exists():
        return []
    names = [p.name for p in UPLOADS_DIR.iterdir() if p.is_dir()]
    names.sort()
    return names


def read_text_file(path: Path) -> str:
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
        try:
            return path.read_text(encoding=encoding)
        except Exception:
            continue
    raise ValueError(f"Cannot decode text file: {path.name}")


def clean_text(text: str) -> str:
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n")
    cleaned = cleaned.replace("\u200b", "")
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def base_root_node() -> Dict[str, Any]:
    return {
        "node_id": "root",
        "title": "Document",
        "level": 0,
        "start_page": None,
        "end_page": None,
        "children": [],
        "text_preview": "",
        "section_path": "",
    }


def parse_markdown_document(text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    root = base_root_node()
    nodes: List[Dict[str, Any]] = [root]
    stack: List[Dict[str, Any]] = [root]
    segments: List[Dict[str, Any]] = []
    buffer: List[str] = []
    current_path = ""
    node_counter = 0

    def flush_segment() -> None:
        nonlocal buffer
        body = clean_text("\n".join(buffer))
        if body:
            segments.append({"text": body, "page": None, "section_path": current_path})
        buffer = []

    for raw in text.splitlines():
        line = raw.rstrip()
        match = re.match(r"^(#{1,6})\s+(.*)$", line.strip())
        if match:
            flush_segment()
            level = len(match.group(1))
            title = clean_text(match.group(2)) or f"Section {node_counter + 1}"
            while len(stack) > 1 and stack[-1]["level"] >= level:
                stack.pop()
            parent = stack[-1]
            node_counter += 1
            path = " > ".join([n["title"] for n in stack[1:]] + [title])
            node = {
                "node_id": f"n{node_counter}",
                "title": title,
                "level": level,
                "start_page": None,
                "end_page": None,
                "children": [],
                "text_preview": "",
                "section_path": path,
            }
            parent["children"].append(node["node_id"])
            nodes.append(node)
            stack.append(node)
            current_path = path
        else:
            buffer.append(line)
    flush_segment()

    if not segments:
        fallback = clean_text(text)
        if fallback:
            segments.append({"text": fallback, "page": None, "section_path": ""})

    for node in nodes:
        if not node.get("text_preview"):
            node["text_preview"] = ""
    return nodes, segments


def parse_docx_document(path: Path) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    doc = Document(str(path))
    root = base_root_node()
    nodes: List[Dict[str, Any]] = [root]
    stack: List[Dict[str, Any]] = [root]
    segments: List[Dict[str, Any]] = []
    buffer: List[str] = []
    current_path = ""
    node_counter = 0

    def flush_segment() -> None:
        nonlocal buffer
        body = clean_text("\n".join(buffer))
        if body:
            segments.append({"text": body, "page": None, "section_path": current_path})
        buffer = []

    for para in doc.paragraphs:
        raw = para.text.strip()
        if not raw:
            continue
        style_name = (para.style.name or "").strip().lower()
        is_heading = style_name.startswith("heading")
        if is_heading:
            flush_segment()
            level_match = re.search(r"(\d+)", style_name)
            level = int(level_match.group(1)) if level_match else 1
            level = max(1, min(level, 6))
            title = clean_text(raw) or f"Section {node_counter + 1}"
            while len(stack) > 1 and stack[-1]["level"] >= level:
                stack.pop()
            parent = stack[-1]
            node_counter += 1
            path_str = " > ".join([n["title"] for n in stack[1:]] + [title])
            node = {
                "node_id": f"n{node_counter}",
                "title": title,
                "level": level,
                "start_page": None,
                "end_page": None,
                "children": [],
                "text_preview": "",
                "section_path": path_str,
            }
            parent["children"].append(node["node_id"])
            nodes.append(node)
            stack.append(node)
            current_path = path_str
        else:
            buffer.append(raw)

    flush_segment()
    if not segments:
        fallback = clean_text("\n".join([p.text for p in doc.paragraphs]))
        if fallback:
            segments.append({"text": fallback, "page": None, "section_path": ""})
    return nodes, segments


def detect_pdf_heading_candidates(page_texts: List[str]) -> List[Dict[str, Any]]:
    candidates: List[Dict[str, Any]] = []
    seen: set[Tuple[int, str]] = set()
    num_pattern = re.compile(r"^(\d+(?:\.\d+){0,3})\s+.+")
    cn_pattern = re.compile(r"^第[一二三四五六七八九十百千0-9]+[章节].*")

    for page_no, page_text in enumerate(page_texts, start=1):
        lines = [ln.strip() for ln in page_text.splitlines() if ln.strip()]
        for line in lines[:25]:
            if len(line) < 4 or len(line) > 90:
                continue
            level = 1
            matched = False
            num_match = num_pattern.match(line)
            if num_match:
                level = num_match.group(1).count(".") + 1
                matched = True
            elif cn_pattern.match(line):
                level = 1
                matched = True
            elif line.isupper() and len(line.split()) <= 8:
                level = 1
                matched = True

            if not matched:
                continue

            key = (page_no, line.lower())
            if key in seen:
                continue
            seen.add(key)
            candidates.append(
                {
                    "title": clean_text(line),
                    "level": max(1, min(level, 4)),
                    "start_page": page_no,
                }
            )
            break

    return candidates[:50]


def _build_page_map_from_nodes(
    node_entries: List[Dict[str, Any]], page_count: int
) -> Dict[int, str]:
    page_map: Dict[int, str] = {}
    for page in range(1, page_count + 1):
        best_path = ""
        best_level = -1
        for node in node_entries:
            start = node.get("start_page")
            end = node.get("end_page")
            level = int(node.get("level", 0))
            if isinstance(start, int) and isinstance(end, int) and start <= page <= end:
                if level >= best_level:
                    best_level = level
                    best_path = node.get("section_path", "")
        page_map[page] = best_path
    return page_map


def build_nodes_from_toc(
    toc: List[List[Any]], page_count: int, page_texts: List[str]
) -> Tuple[List[Dict[str, Any]], Dict[int, str]]:
    root = base_root_node()
    nodes: List[Dict[str, Any]] = [root]
    stack: List[Dict[str, Any]] = [root]
    node_entries: List[Dict[str, Any]] = []
    node_counter = 0

    for item in toc:
        if len(item) < 3:
            continue
        level = int(item[0])
        title = clean_text(str(item[1]))
        start_page = int(item[2]) if item[2] else 1
        if not title:
            continue
        level = max(1, min(level, 6))

        while len(stack) > 1 and stack[-1]["level"] >= level:
            stack.pop()

        parent = stack[-1]
        node_counter += 1
        path = " > ".join([n["title"] for n in stack[1:]] + [title])
        node = {
            "node_id": f"n{node_counter}",
            "title": title,
            "level": level,
            "start_page": start_page,
            "end_page": page_count,
            "children": [],
            "text_preview": "",
            "section_path": path,
        }
        parent["children"].append(node["node_id"])
        nodes.append(node)
        node_entries.append(node)
        stack.append(node)

    for i, node in enumerate(node_entries):
        end_page = page_count
        for j in range(i + 1, len(node_entries)):
            if node_entries[j]["level"] <= node["level"]:
                end_page = int(node_entries[j]["start_page"]) - 1
                break
        node["end_page"] = max(int(node["start_page"]), end_page)

    for node in node_entries:
        start = node.get("start_page")
        if isinstance(start, int) and 1 <= start <= len(page_texts):
            node["text_preview"] = page_texts[start - 1][:180]

    page_map = _build_page_map_from_nodes(node_entries, page_count)
    return nodes, page_map


def build_nodes_from_candidates(
    candidates: List[Dict[str, Any]], page_count: int, page_texts: List[str]
) -> Tuple[List[Dict[str, Any]], Dict[int, str]]:
    root = base_root_node()
    nodes: List[Dict[str, Any]] = [root]
    stack: List[Dict[str, Any]] = [root]
    node_entries: List[Dict[str, Any]] = []
    node_counter = 0

    for item in candidates:
        title = clean_text(str(item.get("title", "")))
        if not title:
            continue
        level = int(item.get("level", 1))
        start_page = int(item.get("start_page", 1))
        level = max(1, min(level, 6))

        while len(stack) > 1 and stack[-1]["level"] >= level:
            stack.pop()

        parent = stack[-1]
        node_counter += 1
        path = " > ".join([n["title"] for n in stack[1:]] + [title])
        node = {
            "node_id": f"n{node_counter}",
            "title": title,
            "level": level,
            "start_page": start_page,
            "end_page": page_count,
            "children": [],
            "text_preview": "",
            "section_path": path,
        }
        parent["children"].append(node["node_id"])
        nodes.append(node)
        node_entries.append(node)
        stack.append(node)

    for i, node in enumerate(node_entries):
        end_page = page_count
        for j in range(i + 1, len(node_entries)):
            if node_entries[j]["level"] <= node["level"]:
                end_page = int(node_entries[j]["start_page"]) - 1
                break
        node["end_page"] = max(int(node["start_page"]), end_page)

    for node in node_entries:
        start = node.get("start_page")
        if isinstance(start, int) and 1 <= start <= len(page_texts):
            node["text_preview"] = page_texts[start - 1][:180]

    page_map = _build_page_map_from_nodes(node_entries, page_count)
    return nodes, page_map


def parse_pdf_document(path: Path) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    page_texts: List[str] = []
    toc: List[List[Any]] = []

    with fitz.open(str(path)) as doc:
        for page in doc:
            page_texts.append(clean_text(page.get_text("text") or ""))
        try:
            toc = doc.get_toc(simple=True) or []
        except Exception:
            toc = []

    if not any(page_texts):
        raise ScanPdfNeedsOCRError(
            "PDF 无可提取文本，疑似扫描件。请启用 OCR 后再入库。"
        )

    page_count = len(page_texts)
    if toc:
        nodes, page_map = build_nodes_from_toc(toc, page_count, page_texts)
    else:
        candidates = detect_pdf_heading_candidates(page_texts)
        if candidates:
            nodes, page_map = build_nodes_from_candidates(candidates, page_count, page_texts)
        else:
            root = base_root_node()
            nodes = [root]
            page_map = {i: "" for i in range(1, page_count + 1)}

    segments: List[Dict[str, Any]] = []
    for page_no, text in enumerate(page_texts, start=1):
        if text:
            segments.append(
                {
                    "text": text,
                    "page": page_no,
                    "section_path": page_map.get(page_no, ""),
                }
            )
    return nodes, segments


def parse_plain_document(text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    root = base_root_node()
    nodes = [root]
    body = clean_text(text)
    segments: List[Dict[str, Any]] = []
    if body:
        segments.append({"text": body, "page": None, "section_path": ""})
    return nodes, segments


def find_mutool_path() -> Optional[str]:
    env_path = (os.getenv("MUTOOL_PATH") or os.getenv("CAJ2PDF_MUTOOL") or "").strip()
    if env_path and Path(env_path).exists():
        return env_path

    shell_path = shutil.which("mutool")
    if shell_path:
        return shell_path

    try:
        import cajCvtPdf  # type: ignore

        bundled_path = Path(cajCvtPdf.__file__).resolve().parent / "bin" / "mutool.exe"
        if bundled_path.exists():
            return str(bundled_path)
    except Exception:
        pass

    return None


def convert_caj_to_pdf(caj_path: Path) -> Path:
    pdf_path = caj_path.with_suffix(".pdf")
    if pdf_path.exists():
        return pdf_path

    mutool_path = find_mutool_path()
    convert_args = ["convert", str(caj_path), "-o", str(pdf_path)]
    if mutool_path:
        convert_args = ["convert", "-m", mutool_path, str(caj_path), "-o", str(pdf_path)]

    commands = [
        ["caj2pdf", *convert_args],
        [sys.executable, "-m", "cajCvtPdf.cli", *convert_args],
    ]
    errors: List[str] = []

    for cmd in commands:
        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=180,
            )
        except FileNotFoundError:
            continue
        except Exception as exc:
            errors.append(str(exc))
            continue

        if result.returncode == 0 and pdf_path.exists():
            return pdf_path
        err = (result.stderr or result.stdout or "").strip()
        if err:
            errors.append(err)

    detail = f" Details: {errors[0]}" if errors else ""
    raise ValueError(
        "CAJ conversion failed. Install `cajcvtpdf`, and configure mutool via "
        "`MUTOOL_PATH` / `CAJ2PDF_MUTOOL` if needed."
        + detail
    )


def parse_document(path: Path) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    ext = path.suffix.lower()
    if ext == ".caj":
        return parse_pdf_document(convert_caj_to_pdf(path))
    if ext == ".pdf":
        return parse_pdf_document(path)
    if ext == ".docx":
        return parse_docx_document(path)
    if ext == ".md":
        text = read_text_file(path)
        return parse_markdown_document(text)

    text = read_text_file(path)
    return parse_plain_document(text)


def split_chunks(text: str, chunk_size: int, overlap: int) -> List[str]:
    text = clean_text(text)
    if not text:
        return []
    if chunk_size <= 0:
        return [text]

    step = max(1, chunk_size - overlap)
    chunks: List[str] = []
    for start in range(0, len(text), step):
        part = text[start : start + chunk_size].strip()
        if part:
            chunks.append(part)
        if start + chunk_size >= len(text):
            break
    return chunks


def build_chunks_from_segments(
    segments: List[Dict[str, Any]], chunk_size: int, overlap: int
) -> List[Dict[str, Any]]:
    chunks: List[Dict[str, Any]] = []
    for segment in segments:
        text = segment.get("text") or ""
        for piece in split_chunks(text, chunk_size, overlap):
            chunks.append(
                {
                    "text": piece,
                    "page": segment.get("page"),
                    "section_path": segment.get("section_path") or "",
                }
            )
    return chunks


def ollama_generate(
    prompt: str,
    *,
    temperature: Optional[float] = None,
    system_prompt: Optional[str] = None,
    max_tokens: Optional[int] = None,
    read_timeout_sec: Optional[int] = None,
) -> str:
    refresh_config_if_needed()
    options: Dict[str, Any] = {
        "temperature": float(CONFIG["TEMPERATURE"] if temperature is None else temperature)
    }
    if isinstance(max_tokens, int) and max_tokens > 0:
        options["num_predict"] = int(max_tokens)

    payload: Dict[str, Any] = {
        "model": CONFIG["LLM_MODEL"],
        "prompt": prompt,
        "stream": False,
        "options": options,
    }
    if system_prompt:
        payload["system"] = system_prompt

    try:
        read_timeout = int(read_timeout_sec) if isinstance(read_timeout_sec, int) and read_timeout_sec > 0 else 600
        resp = requests.post(
            f"{CONFIG['OLLAMA_HOST']}/api/generate",
            json=payload,
            timeout=(10, read_timeout),
        )
        resp.raise_for_status()
        data = resp.json()
        return str(data.get("response", "")).strip()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ollama generate 失败: {exc}") from exc


def ollama_embedding(text: str) -> List[float]:
    refresh_config_if_needed()
    payload_old = {"model": CONFIG["EMBED_MODEL"], "prompt": text}
    try:
        resp = requests.post(
            f"{CONFIG['OLLAMA_HOST']}/api/embeddings",
            json=payload_old,
            timeout=(10, 300),
        )
        if resp.status_code < 400:
            data = resp.json()
            emb = data.get("embedding")
            if isinstance(emb, list):
                return emb
        payload_new = {"model": CONFIG["EMBED_MODEL"], "input": text}
        resp2 = requests.post(
            f"{CONFIG['OLLAMA_HOST']}/api/embed",
            json=payload_new,
            timeout=(10, 300),
        )
        resp2.raise_for_status()
        data2 = resp2.json()
        embs = data2.get("embeddings")
        if isinstance(embs, list) and embs and isinstance(embs[0], list):
            return embs[0]
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Ollama embedding 失败: {exc}") from exc

    raise HTTPException(status_code=503, detail="Ollama embedding 返回格式异常")


def list_ollama_models() -> List[str]:
    resp = requests.get(f"{CONFIG['OLLAMA_HOST']}/api/tags", timeout=10)
    resp.raise_for_status()
    payload = resp.json()
    models = payload.get("models") or []
    names = []
    for m in models:
        if isinstance(m, dict) and m.get("name"):
            names.append(str(m["name"]))
    return names


def model_exists(required: str, available: List[str]) -> bool:
    if required in available:
        return True
    if ":" not in required:
        return any(name.split(":")[0] == required for name in available)
    return any(name.startswith(required) for name in available)


def infer_doc_title(collection: str, doc_id: str, filename: str) -> str:
    tpath = tree_path(collection, doc_id)
    if tpath.exists():
        try:
            payload = json.loads(tpath.read_text(encoding="utf-8"))
            nodes = payload.get("nodes") or []
            for node in nodes:
                if int(node.get("level", 0)) > 0 and node.get("title"):
                    title = str(node["title"]).strip()
                    if title and title.lower() not in {"document", "contents"}:
                        return title
        except Exception:
            pass
    return Path(filename).stem


def write_tree_file(
    collection: str,
    doc_id: str,
    filename: str,
    nodes: List[Dict[str, Any]],
    mapping: Dict[str, str],
) -> None:
    payload = {
        "doc_id": doc_id,
        "filename": filename,
        "generated_at": now_iso(),
        "nodes": nodes,
        "mapping": mapping,
    }
    tree_path(collection, doc_id).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def ingest_document(
    *,
    collection: str,
    doc_id: str,
    filename: str,
    original_name: str,
    file_hash: str,
    file_path: Path,
) -> int:
    nodes, segments = parse_document(file_path)
    chunks = build_chunks_from_segments(
        segments,
        int(CONFIG["CHUNK_SIZE"]),
        int(CONFIG["CHUNK_OVERLAP"]),
    )
    if not chunks:
        raise ValueError("文档解析后无可入库文本")

    collection_obj = get_vector_collection(collection)
    created_at = now_iso()
    mapping: Dict[str, str] = {}

    batch_ids: List[str] = []
    batch_docs: List[str] = []
    batch_metas: List[Dict[str, Any]] = []
    batch_embs: List[List[float]] = []
    batch_size = 24

    for idx, chunk in enumerate(chunks):
        chunk_id = f"{doc_id}:{idx}"
        text = chunk["text"]
        raw_page = chunk.get("page")
        page = int(raw_page) if isinstance(raw_page, int) else -1
        section_path = chunk.get("section_path") or ""
        mapping[chunk_id] = section_path

        emb = ollama_embedding(text)
        metadata = {
            "doc_id": doc_id,
            "filename": filename,
            "source": str(file_path),
            "page": page,
            "chunk": idx,
            "collection": collection,
            "created_at": created_at,
            "section_path": section_path,
            "file_hash": file_hash,
            "original_name": original_name,
        }

        batch_ids.append(chunk_id)
        batch_docs.append(text)
        batch_metas.append(metadata)
        batch_embs.append(emb)

        if len(batch_ids) >= batch_size:
            collection_obj.add(
                ids=batch_ids,
                documents=batch_docs,
                metadatas=batch_metas,
                embeddings=batch_embs,
            )
            batch_ids, batch_docs, batch_metas, batch_embs = [], [], [], []

    if batch_ids:
        collection_obj.add(
            ids=batch_ids,
            documents=batch_docs,
            metadatas=batch_metas,
            embeddings=batch_embs,
        )

    write_tree_file(collection, doc_id, filename, nodes, mapping)
    return len(chunks)


def chroma_delete_doc(collection_obj: Any, doc_id: str) -> int:
    try:
        collection_obj.delete(where={"doc_id": doc_id})
        return 1
    except Exception:
        pass

    try:
        data = collection_obj.get(where={"doc_id": doc_id}, include=[])
        ids = data.get("ids") or []
        if ids:
            collection_obj.delete(ids=ids)
            return len(ids)
    except Exception:
        pass

    try:
        data = collection_obj.get(include=["metadatas"])
        ids = data.get("ids") or []
        metadatas = data.get("metadatas") or []
        target_ids = []
        for idx, meta in enumerate(metadatas):
            if isinstance(meta, dict) and str(meta.get("doc_id")) == doc_id:
                target_ids.append(ids[idx])
        if target_ids:
            collection_obj.delete(ids=target_ids)
            return len(target_ids)
    except Exception:
        pass

    return 0


def load_tree_payload(collection: str, doc_id: str) -> Optional[Dict[str, Any]]:
    path = tree_path(collection, doc_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def tokenize_query(text: str) -> List[str]:
    lowered = text.lower()
    tokens = re.findall(r"[a-z0-9_]{2,}|[\u4e00-\u9fff]{1,6}", lowered)
    deduped: List[str] = []
    for tok in tokens:
        if tok not in deduped:
            deduped.append(tok)
    return deduped[:24]


def is_meta_help_question(question: str) -> bool:
    q = (question or "").strip().lower()
    if not q:
        return False
    patterns = [
        "你能干什么",
        "你会什么",
        "你是谁",
        "怎么用",
        "如何使用",
        "help",
        "usage",
        "what can you do",
    ]
    return any(p in q for p in patterns)


def select_candidate_sections(
    collection: str,
    question: str,
    doc_id: Optional[str] = None,
    limit: int = 10,
) -> List[Dict[str, Any]]:
    tokens = tokenize_query(question)
    if not tokens:
        return []

    idx_payload = load_index(collection)
    records = idx_payload.get("files") or []
    if doc_id:
        records = [r for r in records if r.get("doc_id") == doc_id]
    records = [r for r in records if r.get("status") == "indexed"]

    scored: List[Dict[str, Any]] = []
    for record in records:
        did = str(record.get("doc_id"))
        tree = load_tree_payload(collection, did)
        if not tree:
            continue
        for node in tree.get("nodes") or []:
            level = int(node.get("level", 0))
            if level <= 0:
                continue
            title = str(node.get("title", "")).lower()
            section_path = str(node.get("section_path", ""))
            hay = f"{title} {section_path.lower()}"
            score = 0
            for tok in tokens:
                if tok in hay:
                    score += 2
            if score > 0:
                scored.append(
                    {
                        "doc_id": did,
                        "section_path": section_path,
                        "title": node.get("title", ""),
                        "score": score,
                    }
                )

    scored.sort(key=lambda x: x["score"], reverse=True)
    unique: List[Dict[str, Any]] = []
    seen: set[Tuple[str, str]] = set()
    for item in scored:
        key = (item["doc_id"], item["section_path"])
        if key in seen:
            continue
        seen.add(key)
        unique.append(item)
        if len(unique) >= limit:
            break
    return unique


def _normalize_hits_from_query(result: Dict[str, Any]) -> List[Dict[str, Any]]:
    docs = (result.get("documents") or [[]])[0]
    metas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]

    hits: List[Dict[str, Any]] = []
    for idx, text in enumerate(docs):
        meta = metas[idx] if idx < len(metas) and isinstance(metas[idx], dict) else {}
        dist = distances[idx] if idx < len(distances) else None
        hits.append(
            {
                "doc_id": str(meta.get("doc_id", "")),
                "text": str(text),
                "filename": str(meta.get("filename", "")),
                "page": meta.get("page"),
                "chunk": meta.get("chunk"),
                "section_path": str(meta.get("section_path", "")),
                "distance": dist,
            }
        )
    return hits


def _sort_hits_by_distance(hits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    def key_fn(hit: Dict[str, Any]) -> Tuple[int, float]:
        distance = hit.get("distance")
        if isinstance(distance, (int, float)):
            return (0, float(distance))
        return (1, float("inf"))

    hits.sort(key=key_fn)
    return hits


def cosine_distance(vec_a: List[float], vec_b: List[float]) -> Optional[float]:
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return None
    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0
    for a, b in zip(vec_a, vec_b):
        af = float(a)
        bf = float(b)
        dot += af * bf
        norm_a += af * af
        norm_b += bf * bf
    if norm_a <= 0.0 or norm_b <= 0.0:
        return None
    return 1.0 - (dot / (math.sqrt(norm_a) * math.sqrt(norm_b)))


def rank_doc_hits_locally(
    collection: str,
    *,
    doc_id: str,
    query_text: str,
    query_embedding: List[float],
    top_k: int,
) -> List[Dict[str, Any]]:
    hits = get_all_hits_from_collection(collection, doc_id=doc_id)
    if not hits:
        return []

    coll = get_vector_collection(collection)
    emb_by_chunk: Dict[str, List[float]] = {}
    try:
        raw = coll.get(where={"doc_id": doc_id}, include=["metadatas", "embeddings"])
    except Exception:
        raw = coll.get(include=["metadatas", "embeddings"])

    metadatas = raw.get("metadatas") or []
    embeddings = raw.get("embeddings") or []
    for idx, meta in enumerate(metadatas):
        if not isinstance(meta, dict):
            continue
        if str(meta.get("doc_id")) != doc_id:
            continue
        emb = embeddings[idx] if idx < len(embeddings) else None
        if isinstance(emb, list) and emb:
            emb_by_chunk[str(meta.get("chunk"))] = emb

    query_tokens = tokenize_query(query_text)
    for hit in hits:
        hit_chunk = str(hit.get("chunk"))
        emb = emb_by_chunk.get(hit_chunk)
        distance = cosine_distance(query_embedding, emb) if emb else None
        hit["distance"] = distance
        if distance is None:
            hay = f"{hit.get('section_path', '')} {hit.get('text', '')}".lower()
            hit["_fallback_score"] = sum(1 for tok in query_tokens if tok in hay)
        else:
            hit["_fallback_score"] = -1

    hits.sort(
        key=lambda h: (
            0 if isinstance(h.get("distance"), (int, float)) else 1,
            float(h.get("distance")) if isinstance(h.get("distance"), (int, float)) else 0.0,
            -int(h.get("_fallback_score", 0)),
        )
    )
    for hit in hits:
        hit.pop("_fallback_score", None)
    return hits[:top_k]


def query_vector_hits(
    collection: str,
    query_text: str,
    *,
    top_k: int,
    doc_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    coll = get_vector_collection(collection)
    embedding = ollama_embedding(query_text)

    n_results = max(top_k, 1)
    if doc_id:
        n_results = max(n_results, top_k * 4, 24)
    kwargs: Dict[str, Any] = {
        "query_embeddings": [embedding],
        "n_results": n_results,
        "include": ["documents", "metadatas", "distances"],
    }
    if doc_id:
        kwargs["where"] = {"doc_id": doc_id}

    try:
        result = coll.query(**kwargs)
        hits = _normalize_hits_from_query(result)
        if doc_id:
            hits = [h for h in hits if h.get("doc_id") == doc_id]
        if hits:
            return _sort_hits_by_distance(hits)[:top_k]
    except Exception:
        if not doc_id:
            kwargs.pop("where", None)
            result = coll.query(**kwargs)
            hits = _normalize_hits_from_query(result)
            return _sort_hits_by_distance(hits)[:top_k]

    if doc_id:
        # Chroma 某些版本 where 不可用时，先放大无过滤查询；若仍空则回退本地 doc 内排序。
        try:
            fallback_kwargs: Dict[str, Any] = {
                "query_embeddings": [embedding],
                "n_results": max(n_results * 8, 120),
                "include": ["documents", "metadatas", "distances"],
            }
            result = coll.query(**fallback_kwargs)
            hits = _normalize_hits_from_query(result)
            filtered = [h for h in hits if h.get("doc_id") == doc_id]
            if filtered:
                return _sort_hits_by_distance(filtered)[:top_k]
        except Exception:
            pass
        return rank_doc_hits_locally(
            collection,
            doc_id=doc_id,
            query_text=query_text,
            query_embedding=embedding,
            top_k=top_k,
        )

    return []


def get_all_hits_from_collection(
    collection: str,
    *,
    doc_id: Optional[str] = None,
) -> List[Dict[str, Any]]:
    coll = get_vector_collection(collection)
    kwargs: Dict[str, Any] = {
        "include": ["documents", "metadatas"],
    }
    if doc_id:
        kwargs["where"] = {"doc_id": doc_id}

    try:
        result = coll.get(**kwargs)
    except Exception:
        kwargs.pop("where", None)
        result = coll.get(**kwargs)

    docs = result.get("documents") or []
    metas = result.get("metadatas") or []

    hits: List[Dict[str, Any]] = []
    for idx, text in enumerate(docs):
        meta = metas[idx] if idx < len(metas) and isinstance(metas[idx], dict) else {}
        hit = {
            "doc_id": str(meta.get("doc_id", "")),
            "text": str(text),
            "filename": str(meta.get("filename", "")),
            "page": meta.get("page"),
            "chunk": meta.get("chunk"),
            "section_path": str(meta.get("section_path", "")),
            "distance": None,
        }
        if doc_id and hit["doc_id"] != doc_id:
            continue
        hits.append(hit)
    return hits


def section_match(hit_section: str, target_section: str) -> bool:
    hs = (hit_section or "").strip()
    ts = (target_section or "").strip()
    if not hs or not ts:
        return False
    return hs == ts or hs.startswith(ts) or ts.startswith(hs)


def retrieve_hits(
    *,
    collection: str,
    query_text: str,
    mode: str,
    scope: str,
    doc_id: Optional[str],
    top_k: int,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    debug: Dict[str, Any] = {"mode": mode, "scope": scope}
    filter_doc_id = doc_id if scope == "doc" else None

    if mode == "vector":
        raw_hits = query_vector_hits(
            collection,
            query_text,
            top_k=max(top_k * 3, top_k),
            doc_id=filter_doc_id,
        )
        hits = raw_hits[:top_k]
        debug["distances"] = [h.get("distance") for h in hits]
        return hits, debug

    if mode == "structure_guided":
        candidates = select_candidate_sections(collection, query_text, doc_id=filter_doc_id)
        debug["candidate_sections"] = candidates

        raw_hits = query_vector_hits(
            collection,
            query_text,
            top_k=max(top_k * 6, top_k),
            doc_id=filter_doc_id,
        )

        filtered: List[Dict[str, Any]] = []
        if candidates:
            for hit in raw_hits:
                for cand in candidates:
                    if hit.get("doc_id") != cand.get("doc_id"):
                        continue
                    if section_match(hit.get("section_path", ""), cand.get("section_path", "")):
                        filtered.append(hit)
                        break

        merged: List[Dict[str, Any]] = []
        seen = set()
        for hit in filtered + raw_hits:
            key = (hit.get("doc_id"), hit.get("chunk"))
            if key in seen:
                continue
            seen.add(key)
            merged.append(hit)
            if len(merged) >= top_k:
                break

        debug["distances"] = [h.get("distance") for h in merged]
        return merged, debug

    candidates = select_candidate_sections(collection, query_text, doc_id=filter_doc_id)
    debug["candidate_sections"] = candidates

    all_hits = get_all_hits_from_collection(collection, doc_id=filter_doc_id)
    tokens = tokenize_query(query_text)

    if candidates:
        scoped_hits: List[Dict[str, Any]] = []
        for hit in all_hits:
            for cand in candidates:
                if hit.get("doc_id") != cand.get("doc_id"):
                    continue
                if section_match(hit.get("section_path", ""), cand.get("section_path", "")):
                    scoped_hits.append(hit)
                    break
        if scoped_hits:
            all_hits = scoped_hits

    for hit in all_hits:
        hay = f"{hit.get('section_path', '')} {hit.get('text', '')}".lower()
        score = 0
        for tok in tokens:
            if tok in hay:
                score += 1
        hit["_score"] = score

    all_hits.sort(key=lambda h: h.get("_score", 0), reverse=True)
    hits = all_hits[:top_k]
    for h in hits:
        h.pop("_score", None)
    return hits, debug


def format_hits_for_prompt(hits: List[Dict[str, Any]], max_chars: int = 1000) -> str:
    blocks = []
    for idx, hit in enumerate(hits, start=1):
        page = hit.get("page")
        page_label = "-" if page in (None, "", -1) else str(page)
        section_path = hit.get("section_path") or "-"
        text = str(hit.get("text", "")).strip()
        if len(text) > max_chars:
            text = text[:max_chars] + "..."
        blocks.append(
            f"[{idx}] 文件={hit.get('filename')} | page={page_label} | chunk={hit.get('chunk')} | section={section_path}\n{text}"
        )
    return "\n\n".join(blocks)


def build_extractive_fallback_answer(
    *,
    task: Literal["ask", "summary"],
    question_or_instruction: str,
    hits: List[Dict[str, Any]],
) -> str:
    if not hits:
        return "资料不足：未检索到可用证据片段。"
    if task == "ask":
        lines = ["模型生成超时，以下为证据片段抽取结果："]
        for idx, hit in enumerate(hits[:4], start=1):
            text = clean_text(str(hit.get("text", "")))
            snippet = text[:140] + ("..." if len(text) > 140 else "")
            lines.append(f"{idx}. {snippet} [{idx}]")
        lines.append("如需更完整结论，请缩小问题范围或改为 scope=doc 后重试。")
        return "\n".join(lines)

    lines = [
        "# 标题（若片段中有）",
        "- 作者/机构（资料不足）",
        "- 关键词（资料不足）",
        "",
        "## 1. 研究问题与背景",
        "资料不足（模型生成超时，建议检索关键词：摘要 引言 背景）。",
        "",
        "## 2. 核心贡献（3~5条）",
        "资料不足（模型生成超时，建议检索关键词：贡献 创新）。",
        "",
        "## 3. 方法概述",
        "资料不足（模型生成超时，建议检索关键词：方法 架构）。",
        "",
        "## 4. 实验设置（数据集/指标/对比/实现细节）",
        "资料不足（模型生成超时，建议检索关键词：实验 数据集 指标）。",
        "",
        "## 5. 结果与结论（含消融/局限）",
        "资料不足（模型生成超时，建议检索关键词：结果 消融 局限）。",
        "",
        "## 6. 我能复现的最小清单",
        "- 资料不足（模型生成超时）。",
        "",
        "## 7. 引用片段索引（[1] 文件名 pX chunkY 章节路径）",
    ]
    lines.extend(build_reference_index_lines(hits))
    return "\n".join(lines)


def _safe_snippet(text: str, limit: int = 110) -> str:
    cleaned = clean_text(text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return "资料不足。"
    return cleaned[:limit] + ("..." if len(cleaned) > limit else "")


def is_noisy_placeholder_answer(answer: str) -> bool:
    text = (answer or "").strip()
    if not text:
        return True

    placeholder_mentions = len(re.findall(r"资料不足（[^）]{0,40}）", text))
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    placeholder_lines = sum(
        1
        for line in lines
        if re.match(r"^(?:[-*]\s+|\d+\.\s+)?资料不足（[^）]{0,40}）[。.]?$", line)
    )
    numbered_placeholder_lines = sum(
        1 for line in lines if re.match(r"^\d+\.\s+资料不足（[^）]{0,40}）[。.]?$", line)
    )
    ratio = placeholder_lines / max(len(lines), 1)

    if placeholder_mentions >= 10:
        return True
    if placeholder_lines >= 6 and ratio >= 0.45:
        return True
    if numbered_placeholder_lines >= 4:
        return True
    return False


def collapse_redundant_placeholder_lines(answer: str) -> str:
    text = (answer or "").strip()
    if not text:
        return text

    out: List[str] = []
    placeholder_run = 0

    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped:
            out.append("")
            placeholder_run = 0
            continue

        if stripped.startswith("## "):
            out.append(stripped)
            placeholder_run = 0
            continue

        if re.match(r"^(?:[-*]\s+|\d+\.\s+)?资料不足（[^）]{0,40}）[。.]?$", stripped):
            placeholder_run += 1
            if placeholder_run > 1:
                continue
            bullet = bool(re.match(r"^(?:[-*]\s+|\d+\.\s+)", stripped))
            out.append(("- " if bullet else "") + "资料不足（缺少证据引用）。")
            continue

        placeholder_run = 0
        out.append(raw.rstrip())

    return "\n".join(out).strip()


def should_force_structured_summary(answer: str) -> bool:
    text = (answer or "").strip()
    if not text:
        return True
    if is_noisy_placeholder_answer(text):
        return True

    excessive_placeholder = len(re.findall(r"资料不足（缺少证据引用）", text))
    if excessive_placeholder >= 8:
        return True

    noisy_numbered = len(re.findall(r"(?m)^\s*\d+\.\s+资料不足（", text))
    if noisy_numbered >= 4:
        return True
    return False


def build_structured_summary_from_hits(doc_title: str, hits: List[Dict[str, Any]]) -> str:
    if not hits:
        return build_extractive_fallback_answer(
            task="summary", question_or_instruction="summary", hits=hits
        )
    top = hits[: min(len(hits), 12)]

    def cite(idx: int) -> str:
        return f"[{idx}]"

    lines = [
        f"# {doc_title or '标题（若片段中有）'}",
        "- 作者/机构（资料不足）",
        "- 关键词（资料不足）",
        "",
        "## 1. 研究问题与背景",
        f"- {_safe_snippet(top[0].get('text', ''))} {cite(1)}",
        "",
        "## 2. 核心贡献（3~5条）",
    ]
    for i, hit in enumerate(top[1:4], start=2):
        lines.append(f"- {_safe_snippet(hit.get('text', ''))} {cite(i)}")

    lines.extend(
        [
            "",
            "## 3. 方法概述",
            f"- {_safe_snippet(top[min(4, len(top)-1)].get('text', ''))} {cite(min(5, len(top)))}",
            "",
            "## 4. 实验设置（数据集/指标/对比/实现细节）",
            f"- {_safe_snippet(top[min(5, len(top)-1)].get('text', ''))} {cite(min(6, len(top)))}",
            "",
            "## 5. 结果与结论（含消融/局限）",
            f"- {_safe_snippet(top[min(6, len(top)-1)].get('text', ''))} {cite(min(7, len(top)))}",
            "",
            "## 6. 我能复现的最小清单",
            f"- 复现实验脚本与参数按证据片段执行。{cite(1)}{cite(min(2, len(top)))}",
            "",
            "## 7. 引用片段索引（[1] 文件名 pX chunkY 章节路径）",
        ]
    )
    lines.extend(build_reference_index_lines(top))
    return "\n".join(lines)


ASK_SYSTEM_PROMPT = """你是严格遵循证据的本地RAG助手。
硬规则：
1) 只能依据给定的检索片段回答，不得使用外部知识补全。
2) 任何事实、数字、方法细节必须带引用编号，如 [1][2]。
3) 资料不足时必须明确写“资料不足”，并说明缺失的证据类型。
4) 禁止臆测。默认使用中文输出。"""

SUMMARY_SYSTEM_PROMPT = """你是严格遵循证据的论文总结助手。
硬规则：
1) 只能依据给定检索片段，不得外推。
2) 每条事实结论必须带引用编号。
3) 信息缺失写“资料不足”，并指出建议检索关键词。
4) 输出必须是中文 Markdown。"""

CHECK_SYSTEM_PROMPT = """你是证据一致性审查器。只允许输出严格 JSON，不得输出任何额外文本。"""
REWRITE_SYSTEM_PROMPT = """你是保守改写器。只可依据证据重写，不能引入新事实。删除无证据断言，缺失信息写资料不足。"""


def build_ask_prompt(
    question: str,
    hits: List[Dict[str, Any]],
    *,
    max_chars: Optional[int] = None,
) -> str:
    evidence = format_hits_for_prompt(
        hits,
        max_chars=max_chars if isinstance(max_chars, int) and max_chars > 0 else 1000,
    )
    return f"""用户问题：{question}

可用证据片段（只能使用这些片段）：
{evidence}

请回答：
- 结论清晰，尽量分点
- 每个事实句末尾带引用编号 [i]
- 若证据不够，明确写“资料不足”，并写出还需要什么关键词
"""


def build_summary_prompt(doc_title: str, hits: List[Dict[str, Any]]) -> str:
    evidence = format_hits_for_prompt(hits, max_chars=450)
    return f"""请基于证据生成论文卡片总结。

文档标题候选：{doc_title}

可用证据片段（只能使用这些片段）：
{evidence}

必须严格按以下 Markdown 模板输出：
# 标题（若片段中有）
- 作者/机构（若片段中有）
- 关键词（若片段中有）

## 1. 研究问题与背景
## 2. 核心贡献（3~5条）
## 3. 方法概述
## 4. 实验设置（数据集/指标/对比/实现细节）
## 5. 结果与结论（含消融/局限）
## 6. 我能复现的最小清单
## 7. 引用片段索引（[1] 文件名 pX chunkY 章节路径）

要求：
- 每条事实/结论必须带引用编号，例如 [1][3]
- 信息不足必须写“资料不足”，并给建议检索关键词
"""


def build_check_prompt(draft_answer: str, hits: List[Dict[str, Any]]) -> str:
    evidence_list = []
    for idx, hit in enumerate(hits, start=1):
        evidence_list.append(
            {
                "id": idx,
                "filename": hit.get("filename"),
                "page": hit.get("page"),
                "chunk": hit.get("chunk"),
                "section_path": hit.get("section_path"),
                "text": str(hit.get("text", ""))[:900],
            }
        )

    schema = {
        "verdict": "pass | fail",
        "unsupported_claims": [
            {
                "claim": "...",
                "reason": "...",
                "suggested_fix": "...",
                "missing_evidence": ["需要哪类片段/关键词"],
            }
        ],
        "citation_errors": [
            {
                "claim": "...",
                "problem": "no_citation|wrong_citation|insufficient_evidence",
                "expected": "[1][2]",
            }
        ],
        "safe_rewrite_needed": True,
    }

    return (
        "你需要检查回答是否和证据对齐。"
        "如果有任何无证据断言或引用错误，必须判定 fail。"
        "只输出 JSON。\n\n"
        f"Draft Answer:\n{draft_answer}\n\n"
        f"Evidence JSON:\n{json.dumps(evidence_list, ensure_ascii=False)}\n\n"
        f"输出格式示例（字段名必须一致）:\n{json.dumps(schema, ensure_ascii=False)}"
    )


def parse_check_json(raw: str) -> Tuple[Dict[str, Any], bool]:
    raw = (raw or "").strip()
    if not raw:
        return (
            {
                "verdict": "fail",
                "unsupported_claims": [
                    {
                        "claim": "",
                        "reason": "empty_check_output",
                        "suggested_fix": "使用保守改写",
                        "missing_evidence": ["更多可支持片段"],
                    }
                ],
                "citation_errors": [],
                "safe_rewrite_needed": True,
            },
            False,
        )

    candidate = raw
    try:
        parsed = json.loads(candidate)
    except Exception:
        match = re.search(r"\{[\s\S]*\}", raw)
        if not match:
            return (
                {
                    "verdict": "fail",
                    "unsupported_claims": [
                        {
                            "claim": "",
                            "reason": "json_parse_failed",
                            "suggested_fix": "使用保守改写",
                            "missing_evidence": ["更多可支持片段"],
                        }
                    ],
                    "citation_errors": [],
                    "safe_rewrite_needed": True,
                },
                False,
            )
        try:
            parsed = json.loads(match.group(0))
        except Exception:
            return (
                {
                    "verdict": "fail",
                    "unsupported_claims": [
                        {
                            "claim": "",
                            "reason": "json_parse_failed",
                            "suggested_fix": "使用保守改写",
                            "missing_evidence": ["更多可支持片段"],
                        }
                    ],
                    "citation_errors": [],
                    "safe_rewrite_needed": True,
                },
                False,
            )

    if not isinstance(parsed, dict):
        parsed = {}
    verdict = parsed.get("verdict", "fail")
    if verdict not in {"pass", "fail"}:
        verdict = "fail"

    result = {
        "verdict": verdict,
        "unsupported_claims": parsed.get("unsupported_claims")
        if isinstance(parsed.get("unsupported_claims"), list)
        else [],
        "citation_errors": parsed.get("citation_errors")
        if isinstance(parsed.get("citation_errors"), list)
        else [],
        "safe_rewrite_needed": bool(parsed.get("safe_rewrite_needed", False)),
    }
    return result, True


def build_rewrite_prompt(
    *,
    task: Literal["ask", "summary"],
    draft_answer: str,
    check_obj: Dict[str, Any],
    hits: List[Dict[str, Any]],
) -> str:
    evidence = format_hits_for_prompt(hits, max_chars=900)
    base = (
        "请执行保守改写：\n"
        "1) 不得引入新事实\n"
        "2) 删除无证据断言\n"
        "3) 每句必须带引用编号或明确写“资料不足”\n"
        "4) 只依据下方证据\n\n"
        f"原答案:\n{draft_answer}\n\n"
        f"自检结果:\n{json.dumps(check_obj, ensure_ascii=False)}\n\n"
        f"证据片段:\n{evidence}\n\n"
    )
    if task == "summary":
        base += (
            "输出必须保持论文卡片 Markdown 模板结构。"
            "如果某节信息不足，写“资料不足”，并给建议检索关键词。"
        )
    return base


def has_valid_citation(text: str, max_ref: int) -> bool:
    for match in re.findall(r"\[(\d+)\]", text):
        try:
            idx = int(match)
            if 1 <= idx <= max_ref:
                return True
        except ValueError:
            continue
    return False


def normalize_citation_ids(text: str, max_ref: int) -> str:
    def repl(match: re.Match[str]) -> str:
        try:
            idx = int(match.group(1))
            return f"[{idx}]" if 1 <= idx <= max_ref else ""
        except Exception:
            return ""

    normalized = re.sub(r"\[(\d+)\]", repl, text)
    normalized = re.sub(r"[ \t]{2,}", " ", normalized)
    return normalized


def fix_line_by_sentence(line: str, max_ref: int) -> Tuple[str, bool]:
    pieces = re.split(r"(?<=[。！？!?])\s*", line.strip())
    repaired: List[str] = []
    changed = False
    for piece in pieces:
        p = piece.strip()
        if not p:
            continue
        if "资料不足" in p or has_valid_citation(p, max_ref):
            repaired.append(p)
        else:
            repaired.append("资料不足（缺少证据引用）。")
            changed = True
    if not repaired:
        return line, False
    return " ".join(repaired), changed


def enforce_citation_coverage(
    answer: str,
    *,
    max_ref: int,
    markdown: bool,
) -> Tuple[str, bool]:
    text = normalize_citation_ids(answer or "", max_ref)
    lines = text.splitlines()
    changed = False
    output: List[str] = []

    for line in lines:
        raw = line.rstrip("\n")
        stripped = raw.strip()
        if not stripped:
            output.append(raw)
            continue

        if markdown and stripped.startswith("#"):
            output.append(raw)
            continue

        if has_valid_citation(stripped, max_ref) or "资料不足" in stripped:
            output.append(raw)
            continue

        bullet_match = re.match(r"^([-*]\s+|\d+\.\s+)(.*)$", stripped)
        if bullet_match:
            prefix = bullet_match.group(1)
            output.append(f"{prefix}资料不足（缺少证据引用）。")
            changed = True
            continue

        repaired, line_changed = fix_line_by_sentence(stripped, max_ref)
        if line_changed:
            changed = True
        output.append(repaired)

    fixed = "\n".join(output).strip()
    if not fixed:
        fixed = "资料不足：当前证据不足以支持可引用结论。"
        changed = True
    return fixed, changed


def run_guarded_generation(
    *,
    task: Literal["ask", "summary"],
    question_or_instruction: str,
    hits: List[Dict[str, Any]],
    doc_title: Optional[str] = None,
) -> Dict[str, Any]:
    if task == "summary" and len(hits) > 18:
        # 控制上下文体积，避免本地小模型在超长证据上耗时过久。
        hits = hits[:18]

    llm_hits = hits

    if not hits:
        fallback = "资料不足：未检索到可用证据片段，请调整关键词后重试。"
        return {
            "final_answer": fallback,
            "draft_answer": fallback,
            "checked": False,
            "fixed": False,
            "check_result": {
                "verdict": "fail",
                "unsupported_claims": [],
                "citation_errors": [],
                "safe_rewrite_needed": True,
            },
            "check_raw": "",
        }

    if task == "ask":
        ask_max_hits = max(1, int(CONFIG.get("ASK_MAX_PROMPT_HITS", 4)))
        ask_max_chars = max(160, int(CONFIG.get("ASK_EVIDENCE_CHARS", 420)))
        ask_max_tokens = max(160, int(CONFIG.get("ASK_DRAFT_MAX_TOKENS", 360)))
        ask_timeout = max(20, int(CONFIG.get("ASK_DRAFT_TIMEOUT_SEC", 90)))
        llm_hits = hits[:ask_max_hits]
        draft_prompt = build_ask_prompt(
            question_or_instruction,
            llm_hits,
            max_chars=ask_max_chars,
        )
        try:
            draft = ollama_generate(
                draft_prompt,
                system_prompt=ASK_SYSTEM_PROMPT,
                temperature=CONFIG["TEMPERATURE"],
                max_tokens=ask_max_tokens,
                read_timeout_sec=ask_timeout,
            )
        except Exception:
            # 轻量重试：进一步压缩证据和输出长度，避免直接进入抽取式降级。
            mini_hits = llm_hits[:2] if len(llm_hits) > 2 else llm_hits
            mini_prompt = build_ask_prompt(
                question_or_instruction,
                mini_hits,
                max_chars=max(140, ask_max_chars // 2),
            )
            try:
                draft = ollama_generate(
                    mini_prompt,
                    system_prompt=ASK_SYSTEM_PROMPT,
                    temperature=CONFIG["TEMPERATURE"],
                    max_tokens=max(120, ask_max_tokens // 2),
                    read_timeout_sec=max(15, min(ask_timeout, 45)),
                )
                llm_hits = mini_hits
            except Exception:
                fallback = build_extractive_fallback_answer(
                    task=task, question_or_instruction=question_or_instruction, hits=hits
                )
                return {
                    "final_answer": fallback,
                    "draft_answer": fallback,
                    "checked": False,
                    "fixed": True,
                    "check_result": {
                        "verdict": "fail",
                        "unsupported_claims": [],
                        "citation_errors": [],
                        "safe_rewrite_needed": False,
                    },
                    "check_raw": "draft_timeout_fallback",
                }
    else:
        summary_prompt = build_summary_prompt(doc_title or "未命名文档", hits)
        try:
            draft = ollama_generate(
                summary_prompt,
                system_prompt=SUMMARY_SYSTEM_PROMPT,
                temperature=CONFIG["TEMPERATURE"],
                max_tokens=1200,
                read_timeout_sec=70,
            )
        except Exception:
            fallback = build_extractive_fallback_answer(
                task=task, question_or_instruction=question_or_instruction, hits=hits
            )
            return {
                "final_answer": fallback,
                "draft_answer": fallback,
                "checked": False,
                "fixed": True,
                "check_result": {
                    "verdict": "fail",
                    "unsupported_claims": [],
                    "citation_errors": [],
                    "safe_rewrite_needed": False,
                },
                "check_raw": "draft_timeout_fallback",
            }

    draft = (draft or "").strip() or "资料不足：模型未返回有效内容。"

    check_prompt = build_check_prompt(draft, llm_hits)
    check_raw = ""
    check_result: Dict[str, Any]
    parsed_ok = False
    try:
        check_raw = ollama_generate(
            check_prompt,
            system_prompt=CHECK_SYSTEM_PROMPT,
            temperature=0.0,
            max_tokens=450,
            read_timeout_sec=25,
        )
        check_result, parsed_ok = parse_check_json(check_raw)
    except Exception:
        check_result = {
            "verdict": "fail",
            "unsupported_claims": [
                {
                    "claim": "",
                    "reason": "check_call_failed",
                    "suggested_fix": "使用保守改写",
                    "missing_evidence": ["更多可支持片段"],
                }
            ],
            "citation_errors": [],
            "safe_rewrite_needed": True,
        }
        parsed_ok = False

    final_answer = draft
    fixed = False
    if check_result.get("verdict") == "fail" or check_result.get("safe_rewrite_needed") or not parsed_ok:
        rewrite_prompt = build_rewrite_prompt(
            task=task,
            draft_answer=draft,
            check_obj=check_result,
            hits=llm_hits,
        )
        try:
            rewritten = ollama_generate(
                rewrite_prompt,
                system_prompt=REWRITE_SYSTEM_PROMPT,
                temperature=min(CONFIG["TEMPERATURE"], 0.2),
                max_tokens=900,
                read_timeout_sec=35,
            ).strip()
            if rewritten:
                final_answer = rewritten
                fixed = True
        except Exception:
            pass

    server_fixed, changed = enforce_citation_coverage(
        final_answer,
        max_ref=max(1, len(llm_hits)),
        markdown=(task == "summary"),
    )
    if changed:
        fixed = True
    final_answer = server_fixed

    return {
        "final_answer": final_answer,
        "draft_answer": draft,
        "checked": parsed_ok,
        "fixed": fixed,
        "check_result": check_result,
        "check_raw": check_raw,
    }


def build_response_references(hits: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    refs: List[Dict[str, Any]] = []
    for idx, hit in enumerate(hits, start=1):
        refs.append(
            {
                "i": idx,
                "filename": hit.get("filename"),
                "page": hit.get("page"),
                "chunk": hit.get("chunk"),
                "section_path": hit.get("section_path") or "",
                "doc_id": hit.get("doc_id"),
            }
        )
    return refs


def build_response_hits(hits: List[Dict[str, Any]], collection: str) -> List[Dict[str, Any]]:
    out = []
    for idx, hit in enumerate(hits, start=1):
        page_val = hit.get("page")
        try:
            page_int = int(page_val)
        except Exception:
            page_int = -1
        filename = str(hit.get("filename") or "")
        doc_id = str(hit.get("doc_id") or "")
        page_image_url = None
        if page_int > 0 and filename.lower().endswith((".pdf", ".caj")) and doc_id:
            page_image_url = (
                "/evidence/page_image"
                f"?collection={quote(collection)}"
                f"&doc_id={quote(doc_id)}"
                f"&page={page_int}"
            )

        out.append(
            {
                "i": idx,
                "text": hit.get("text"),
                "filename": filename,
                "page": page_int if page_int > 0 else hit.get("page"),
                "chunk": hit.get("chunk"),
                "section_path": hit.get("section_path") or "",
                "doc_id": doc_id,
                "page_image_url": page_image_url,
            }
        )
    return out


SUMMARY_REQUIRED_HEADINGS = [
    "## 1. 研究问题与背景",
    "## 2. 核心贡献（3~5条）",
    "## 3. 方法概述",
    "## 4. 实验设置（数据集/指标/对比/实现细节）",
    "## 5. 结果与结论（含消融/局限）",
    "## 6. 我能复现的最小清单",
    "## 7. 引用片段索引（[1] 文件名 pX chunkY 章节路径）",
]


def build_reference_index_lines(hits: List[Dict[str, Any]]) -> List[str]:
    lines = []
    for idx, hit in enumerate(hits, start=1):
        page = hit.get("page")
        page_label = "-" if page in (None, "", -1) else str(page)
        section = hit.get("section_path") or "-"
        lines.append(f"- [{idx}] {hit.get('filename')} p{page_label} chunk{hit.get('chunk')} {section}")
    if not lines:
        lines.append("- 无")
    return lines


def enforce_summary_template(answer: str, hits: List[Dict[str, Any]]) -> Tuple[str, bool]:
    text = (answer or "").strip()
    changed = False
    if not re.search(r"^\s*#\s+", text, flags=re.M):
        text = (
            "# 标题（若片段中有）\n"
            "- 作者/机构（资料不足）\n"
            "- 关键词（资料不足）\n\n"
            + text
        ).strip()
        changed = True

    for heading in SUMMARY_REQUIRED_HEADINGS[:-1]:
        if heading not in text:
            text += f"\n\n{heading}\n资料不足（建议检索关键词：{heading.replace('## ', '')}）。"
            changed = True

    heading7 = SUMMARY_REQUIRED_HEADINGS[-1]
    if heading7 not in text:
        text += f"\n\n{heading7}"
        changed = True
    ref_lines = build_reference_index_lines(hits)
    if not all(line in text for line in ref_lines):
        text += "\n" + "\n".join(ref_lines)
        changed = True

    fixed, coverage_changed = enforce_citation_coverage(text, max_ref=max(len(hits), 1), markdown=True)
    if coverage_changed:
        changed = True
    return fixed, changed


def get_record_by_doc_id(index_payload: Dict[str, Any], doc_id: str) -> Optional[Dict[str, Any]]:
    for record in index_payload.get("files", []):
        if str(record.get("doc_id")) == doc_id:
            return record
    return None


def get_indexed_records(index_payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    records = []
    for record in index_payload.get("files", []):
        if record.get("status") != "indexed":
            continue
        try:
            chunks = int(record.get("chunks", 0))
        except Exception:
            chunks = 0
        if chunks <= 0:
            continue
        records.append(record)
    return records


def run_reindex_for_doc(collection: str, record: Dict[str, Any]) -> Dict[str, Any]:
    doc_id = str(record.get("doc_id"))
    filename = str(record.get("filename"))
    fpath = collection_dir(collection) / filename
    if not fpath.exists():
        record["status"] = "missing"
        record["chunks"] = 0
        return {"doc_id": doc_id, "ok": False, "error": "文件不存在"}

    coll = get_vector_collection(collection)
    chroma_delete_doc(coll, doc_id)

    try:
        file_hash = hashlib.sha256(fpath.read_bytes()).hexdigest()
        chunks = ingest_document(
            collection=collection,
            doc_id=doc_id,
            filename=filename,
            original_name=str(record.get("original_name") or filename),
            file_hash=file_hash,
            file_path=fpath,
        )
        record["hash"] = file_hash
        record["chunks"] = chunks
        record["status"] = "indexed"
        record["created_at"] = now_iso()
        record["size"] = fpath.stat().st_size
        return {"doc_id": doc_id, "ok": True, "chunks": chunks}
    except ScanPdfNeedsOCRError as exc:
        record["status"] = "failed"
        record["chunks"] = 0
        return {"doc_id": doc_id, "ok": False, "error": str(exc)}
    except Exception as exc:
        record["status"] = "failed"
        record["chunks"] = 0
        return {"doc_id": doc_id, "ok": False, "error": str(exc)}


def ensure_doc_exists_and_indexed(collection: str, doc_id: str) -> Dict[str, Any]:
    idx = load_index(collection)
    record = get_record_by_doc_id(idx, doc_id)
    if not record:
        raise HTTPException(status_code=404, detail="doc_id 不存在")
    if record.get("status") != "indexed":
        raise HTTPException(status_code=400, detail="该文档未处于 indexed 状态")
    try:
        chunks = int(record.get("chunks", 0))
    except Exception:
        chunks = 0
    if chunks <= 0:
        raise HTTPException(status_code=400, detail="该文档 chunks=0，请先 reindex 或重新上传")
    return record


def get_doc_record_and_path(
    collection: str, doc_id: str
) -> Tuple[str, Dict[str, Any], Path, str]:
    normalized_collection = ensure_collection(collection)
    idx = load_index(normalized_collection)
    record = get_record_by_doc_id(idx, doc_id)
    if not record:
        raise HTTPException(status_code=404, detail="doc_id 不存在")

    filename = str(record.get("filename") or "").strip()
    if not filename:
        raise HTTPException(status_code=400, detail="记录缺少文件名")

    file_path = collection_dir(normalized_collection) / filename
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="文件不存在")

    ext = file_path.suffix.lower()
    return normalized_collection, record, file_path, ext


@app.get("/", response_class=HTMLResponse)
def home() -> FileResponse:
    index_path = APP_ROOT / "index.html"
    if not index_path.exists():
        return HTMLResponse("<h1>index.html not found</h1>", status_code=404)
    return FileResponse(index_path, headers={"Cache-Control": "no-store"})


@app.get("/debug/version")
def debug_version() -> Dict[str, Any]:
    refresh_config_if_needed()
    return {
        "build_id": BUILD_ID,
        "python_version": sys.version.split()[0],
        "chroma_ready": CHROMA_CLIENT is not None,
        "has_ask_fallback": "all_chunks_in_scope" in ask.__code__.co_consts,
        "has_summary_fallback": "all_chunks_in_doc" in paper_summary.__code__.co_consts,
        "llm_model": CONFIG.get("LLM_MODEL"),
        "embed_model": CONFIG.get("EMBED_MODEL"),
        "config_path": str(CONFIG_PATH),
    }


@app.get("/file/info")
def file_info(
    collection: str = Query(...),
    doc_id: str = Query(...),
) -> Dict[str, Any]:
    normalized_collection, record, file_path, ext = get_doc_record_and_path(collection, doc_id)
    is_pdf = ext in (".pdf", ".caj")
    return {
        "ok": True,
        "collection": normalized_collection,
        "doc_id": doc_id,
        "record": record,
        "extension": ext,
        "is_pdf": is_pdf,
    }


@app.get("/file/preview")
def file_preview(
    collection: str = Query(...),
    doc_id: str = Query(...),
) -> FileResponse:
    _normalized_collection, _record, file_path, ext = get_doc_record_and_path(collection, doc_id)

    if ext == ".caj":
        try:
            file_path = convert_caj_to_pdf(file_path)
            ext = ".pdf"
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"CAJ 转 PDF 失败: {exc}") from exc

    if ext != ".pdf":
        raise HTTPException(status_code=400, detail="该文件不支持 PDF 预览")

    return FileResponse(
        file_path,
        media_type="application/pdf",
        filename=file_path.name,
        content_disposition_type="inline",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/file/text")
def file_text(
    collection: str = Query(...),
    doc_id: str = Query(...),
) -> Dict[str, Any]:
    _normalized_collection, record, file_path, ext = get_doc_record_and_path(collection, doc_id)

    if ext in (".pdf", ".caj"):
        raise HTTPException(status_code=400, detail="该文件为 PDF/CAJ，请使用预览接口")

    if ext == ".docx":
        _nodes, segments = parse_docx_document(file_path)
        text = "\n\n".join(str(seg.get("text") or "").strip() for seg in segments if seg.get("text"))
    elif ext == ".md":
        text = read_text_file(file_path)
    else:
        text = read_text_file(file_path)

    return {
        "ok": True,
        "doc_id": doc_id,
        "filename": str(record.get("filename") or file_path.name),
        "extension": ext,
        "text": text,
    }


@app.get("/file/download")
def file_download(
    collection: str = Query(...),
    doc_id: str = Query(...),
) -> FileResponse:
    _normalized_collection, _record, file_path, _ext = get_doc_record_and_path(collection, doc_id)
    return FileResponse(file_path, filename=file_path.name)


@app.get("/evidence/page_image")
def evidence_page_image(
    collection: str = Query(...),
    doc_id: str = Query(...),
    page: int = Query(..., ge=1),
) -> FileResponse:
    normalized_collection = ensure_collection(collection)
    idx = load_index(normalized_collection)
    record = get_record_by_doc_id(idx, doc_id)
    if not record:
        raise HTTPException(status_code=404, detail="doc_id 不存在")

    filename = str(record.get("filename") or "")
    if filename.lower().endswith(".caj"):
        caj_path = collection_dir(normalized_collection) / filename
        sidecar_pdf = caj_path.with_suffix(".pdf")
        if sidecar_pdf.exists():
            filename = sidecar_pdf.name
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=404, detail="该证据不是 PDF 页面")

    pdf_path = collection_dir(normalized_collection) / filename
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail="PDF 文件不存在")

    cache_dir = collection_dir(normalized_collection) / ".cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    image_path = cache_dir / f"{doc_id}_p{page}.png"
    pdf_mtime = pdf_path.stat().st_mtime
    try:
        with fitz.open(str(pdf_path)) as doc:
            if page > len(doc):
                raise HTTPException(status_code=404, detail="page 超出范围")
            pg = doc[page - 1]
            has_raster_image = bool(pg.get_images(full=True))
            has_vector_graphics = bool(pg.get_drawings())
            if not has_raster_image and not has_vector_graphics:
                if image_path.exists():
                    try:
                        image_path.unlink()
                    except Exception:
                        pass
                raise HTTPException(status_code=404, detail="该页无图片证据")
            if image_path.exists() and image_path.stat().st_mtime < pdf_mtime:
                try:
                    image_path.unlink()
                except Exception:
                    pass
            if not image_path.exists():
                pix = pg.get_pixmap(matrix=fitz.Matrix(1.8, 1.8), alpha=False)
                pix.save(str(image_path))
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"页面渲染失败: {exc}") from exc

    return FileResponse(
        image_path,
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=3600"},
    )


@app.get("/health")
def health() -> Dict[str, Any]:
    refresh_config_if_needed()
    response: Dict[str, Any] = {
        "ok": True,
        "ollama_reachable": False,
        "python_version": sys.version.split()[0],
        "chroma_ready": CHROMA_CLIENT is not None,
        "required_models": {
            "llm": CONFIG["LLM_MODEL"],
            "embedding": CONFIG["EMBED_MODEL"],
        },
        "available_models": [],
        "errors": [],
        "suggestions": [],
    }

    if CHROMA_CLIENT is None:
        response["ok"] = False
        response["errors"].append(
            f"ChromaDB 初始化失败: {CHROMA_IMPORT_ERROR}"
        )
        response["suggestions"].append(
            "使用 Python 3.10~3.12 并重新安装 requirements.txt"
        )

    try:
        models = list_ollama_models()
        response["ollama_reachable"] = True
        response["available_models"] = models

        llm_ok = model_exists(CONFIG["LLM_MODEL"], models)
        emb_ok = model_exists(CONFIG["EMBED_MODEL"], models)

        if not llm_ok:
            response["errors"].append(f"缺少 LLM 模型: {CONFIG['LLM_MODEL']}")
            response["suggestions"].append(f"ollama pull {CONFIG['LLM_MODEL']}")
        if not emb_ok:
            response["errors"].append(f"缺少 Embedding 模型: {CONFIG['EMBED_MODEL']}")
            response["suggestions"].append(f"ollama pull {CONFIG['EMBED_MODEL']}")
    except Exception as exc:
        response["ok"] = False
        response["errors"].append(f"Ollama 连接失败: {exc}")
        response["suggestions"].append("确认 Ollama 已启动：ollama serve")
        response["suggestions"].append(
            f"确认 OLLAMA_HOST 配置正确（当前: {CONFIG['OLLAMA_HOST']}）"
        )
        return response

    if response["errors"]:
        response["ok"] = False
    return response


@app.get("/collections")
def collections_list() -> Dict[str, Any]:
    collections = list_collection_names()
    return {"ok": True, "collections": collections}


@app.post("/collections")
def collections_create(req: CollectionCreateRequest) -> Dict[str, Any]:
    if not req.name.strip():
        raise HTTPException(status_code=400, detail="collection 名称不能为空")
    collection = ensure_collection(req.name)
    return {"ok": True, "collection": collection}


@app.post("/upload")
async def upload_file(
    collection: str = Form(...),
    file: UploadFile = File(...),
) -> Dict[str, Any]:
    normalized_collection = ensure_collection(collection)
    ext = Path(file.filename or "").suffix.lower()
    if ext not in SUPPORTED_EXTENSIONS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的文件类型: {ext}. 允许: {sorted(SUPPORTED_EXTENSIONS)}",
        )

    blob = await file.read()
    max_bytes = int(CONFIG["MAX_UPLOAD_MB"]) * 1024 * 1024
    if len(blob) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"文件过大，限制 {CONFIG['MAX_UPLOAD_MB']}MB",
        )

    file_hash = hashlib.sha256(blob).hexdigest()
    idx = load_index(normalized_collection)

    for record in idx.get("files", []):
        if record.get("status") == "indexed" and record.get("hash") == file_hash:
            return {
                "ok": True,
                "doc_id": record.get("doc_id"),
                "file": record.get("filename"),
                "chunks_added": 0,
                "skipped": True,
                "error": None,
            }

    original_name = file.filename or "file"
    stored_name = safe_filename(original_name)
    stored_name = ensure_unique_filename(collection_dir(normalized_collection), stored_name)
    stored_path = collection_dir(normalized_collection) / stored_name
    stored_path.write_bytes(blob)

    doc_id = str(uuid.uuid4())
    record = {
        "doc_id": doc_id,
        "filename": stored_name,
        "original_name": original_name,
        "hash": file_hash,
        "chunks": 0,
        "size": len(blob),
        "created_at": now_iso(),
        "status": "indexing",
    }
    idx.setdefault("files", []).append(record)
    save_index(normalized_collection, idx)

    try:
        chunks = ingest_document(
            collection=normalized_collection,
            doc_id=doc_id,
            filename=stored_name,
            original_name=original_name,
            file_hash=file_hash,
            file_path=stored_path,
        )
        record["status"] = "indexed"
        record["chunks"] = chunks
        save_index(normalized_collection, idx)
        return {
            "ok": True,
            "doc_id": doc_id,
            "file": stored_name,
            "chunks_added": chunks,
            "skipped": False,
            "error": None,
        }
    except ScanPdfNeedsOCRError as exc:
        record["status"] = "failed"
        record["chunks"] = 0
        save_index(normalized_collection, idx)
        return {
            "ok": False,
            "doc_id": doc_id,
            "file": stored_name,
            "chunks_added": 0,
            "skipped": False,
            "error": f"{exc}（可选增强：开启 OCR）",
        }
    except Exception as exc:
        record["status"] = "failed"
        record["chunks"] = 0
        save_index(normalized_collection, idx)
        return {
            "ok": False,
            "doc_id": doc_id,
            "file": stored_name,
            "chunks_added": 0,
            "skipped": False,
            "error": str(exc),
        }


@app.get("/files")
def list_files(collection: str = Query(...)) -> Dict[str, Any]:
    normalized_collection = ensure_collection(collection)
    idx = load_index(normalized_collection)
    files = idx.get("files", [])
    files = sorted(files, key=lambda x: str(x.get("created_at", "")), reverse=True)
    return {"ok": True, "collection": normalized_collection, "files": files}


@app.get("/delete")
def delete_file_get(
    collection: str = Query(...),
    doc_id: str = Query(...),
    delete_file: bool = Query(True),
) -> Dict[str, Any]:
    return delete_file_post(
        DeleteRequest(collection=collection, doc_id=doc_id, delete_file=delete_file)
    )


@app.post("/delete")
def delete_file_post(req: DeleteRequest) -> Dict[str, Any]:
    collection = ensure_collection(req.collection)
    idx = load_index(collection)
    record = get_record_by_doc_id(idx, req.doc_id)
    if not record:
        raise HTTPException(status_code=404, detail="doc_id 不存在")

    coll = get_vector_collection(collection)
    deleted_vectors = chroma_delete_doc(coll, req.doc_id)

    if req.delete_file:
        file_path = collection_dir(collection) / str(record.get("filename"))
        if file_path.exists():
            try:
                file_path.unlink()
            except Exception:
                pass
        if file_path.suffix.lower() == ".caj":
            sidecar_pdf = file_path.with_suffix(".pdf")
            if sidecar_pdf.exists():
                try:
                    sidecar_pdf.unlink()
                except Exception:
                    pass

    tpath = tree_path(collection, req.doc_id)
    if tpath.exists():
        try:
            tpath.unlink()
        except Exception:
            pass
    clear_doc_evidence_cache(collection, req.doc_id)

    record["status"] = "deleted"
    record["chunks"] = 0
    save_index(collection, idx)

    return {
        "ok": True,
        "doc_id": req.doc_id,
        "deleted_vectors": deleted_vectors,
        "delete_file": req.delete_file,
    }


@app.get("/reindex")
def reindex_get(
    collection: str = Query(...),
    doc_id: Optional[str] = Query(None),
) -> Dict[str, Any]:
    return reindex_post(ReindexRequest(collection=collection, doc_id=doc_id))


@app.get("/reindex_all")
def reindex_all_get(collection: str = Query(...)) -> Dict[str, Any]:
    return reindex_post(ReindexRequest(collection=collection, doc_id=None))


@app.post("/reindex_all")
def reindex_all_post(req: CollectionRequest) -> Dict[str, Any]:
    return reindex_post(ReindexRequest(collection=req.collection, doc_id=None))


@app.post("/reindex")
def reindex_post(req: ReindexRequest) -> Dict[str, Any]:
    collection = ensure_collection(req.collection)
    idx = load_index(collection)

    records = idx.get("files", [])
    if req.doc_id:
        records = [r for r in records if str(r.get("doc_id")) == req.doc_id]
        if not records:
            raise HTTPException(status_code=404, detail="doc_id 不存在")
    else:
        records = [r for r in records if r.get("status") in {"indexed", "failed", "missing"}]

    results = []
    for record in records:
        result = run_reindex_for_doc(collection, record)
        results.append(result)

    save_index(collection, idx)
    return {"ok": True, "collection": collection, "results": results}


@app.post("/reset")
def reset_collection(req: ResetRequest) -> Dict[str, Any]:
    collection = ensure_collection(req.collection)
    ensure_chroma_ready()
    if not req.confirm:
        raise HTTPException(
            status_code=400,
            detail="reset 是危险操作，请设置 confirm=true",
        )

    cname = vector_collection_name(collection)
    assert CHROMA_CLIENT is not None
    try:
        CHROMA_CLIENT.delete_collection(name=cname)
    except Exception:
        pass
    CHROMA_CLIENT.get_or_create_collection(name=cname)

    idx = load_index(collection)
    idx["files"] = []
    save_index(collection, idx)

    cdir = collection_dir(collection)
    for item in cdir.iterdir():
        if item.name == "index.json":
            continue
        if item.suffix == ".json" and item.name.endswith("_tree.json"):
            try:
                item.unlink()
            except Exception:
                pass

    if req.delete_files:
        for item in cdir.iterdir():
            if item.name == "index.json":
                continue
            if item.is_file():
                try:
                    item.unlink()
                except Exception:
                    pass

    clear_collection_evidence_cache(collection)

    return {"ok": True, "collection": collection, "reset": True}


@app.post("/ask")
def ask(req: AskRequest) -> Dict[str, Any]:
    collection = ensure_collection(req.collection)
    top_k = int(req.top_k or CONFIG["TOP_K"])
    idx_payload = load_index(collection)
    indexed_records = get_indexed_records(idx_payload)

    if req.scope == "doc":
        if not req.doc_id:
            raise HTTPException(status_code=400, detail="scope=doc 时必须提供 doc_id")
        ensure_doc_exists_and_indexed(collection, req.doc_id)
    elif not indexed_records:
        return {
            "ok": True,
            "answer": "当前 collection 尚无可检索证据。请先上传文件并确认 /files 中 status=indexed 且 chunks>0。",
            "references": [],
            "hits": [],
            "checked": False,
            "fixed": False,
            "debug": {
                "mode": req.mode,
                "scope": req.scope,
                "reason": "no_indexed_files",
                "file_count": len(idx_payload.get("files", [])),
            },
        }

    if is_meta_help_question(req.question):
        return {
            "ok": True,
            "answer": (
                "我是本地 RAG 助手，主要能力：\n"
                "1. 基于你上传到当前 collection 的文档做问答（可切 `scope=doc` 限定单文档）。\n"
                "2. 生成论文卡片总结（带引用和可展开证据）。\n"
                "3. 删除/重建索引/导出 Markdown。\n\n"
                "建议提问方式：\n"
                "- 问具体内容：如“该计划书的核心目标是什么？”\n"
                "- 需要精确检索时，把 `scope` 设为 `doc` 并选中目标文档。"
            ),
            "references": [],
            "hits": [],
            "checked": False,
            "fixed": False,
            "debug": {"mode": req.mode, "scope": req.scope, "reason": "meta_help"},
        }

    hits, debug = retrieve_hits(
        collection=collection,
        query_text=req.question,
        mode=req.mode,
        scope=req.scope,
        doc_id=req.doc_id,
        top_k=top_k,
    )
    if not hits:
        fallback_doc_id = req.doc_id if req.scope == "doc" else None
        broad_hits = get_all_hits_from_collection(collection, doc_id=fallback_doc_id)
        if broad_hits:
            hits = broad_hits[: max(top_k, 6)]
            debug = {**debug, "fallback_strategy": "all_chunks_in_scope", "fallback_hits": len(hits)}
        else:
            return {
                "ok": True,
                "answer": (
                    "资料不足：检索未命中证据片段。"
                    "可尝试：1) 缩短问题关键词 2) 切换 mode=vector 3) 对目标文档执行 /reindex。"
                ),
                "references": [],
                "hits": [],
                "checked": False,
                "fixed": False,
                "debug": {
                    **debug,
                    "reason": "no_hits_after_retrieval",
                    "indexed_docs": len(indexed_records),
                },
            }

    guard = run_guarded_generation(
        task="ask",
        question_or_instruction=req.question,
        hits=hits,
    )
    if is_noisy_placeholder_answer(guard["final_answer"]):
        guard["final_answer"] = build_extractive_fallback_answer(
            task="ask", question_or_instruction=req.question, hits=hits
        )
        guard["fixed"] = True
        guard["checked"] = False

    references = build_response_references(hits)
    response_hits = build_response_hits(hits, collection)

    return {
        "ok": True,
        "answer": guard["final_answer"],
        "references": references,
        "hits": response_hits,
        "checked": guard["checked"],
        "fixed": guard["fixed"],
        "debug": debug,
    }


def gather_summary_hits(
    *,
    collection: str,
    doc_id: str,
    mode: str,
    top_k_each: int,
) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    themes = [
        ("background", ["abstract introduction contributions", "摘要 引言 贡献 研究问题"]),
        ("method", ["method approach architecture model", "方法 架构 模型 思路"]),
        ("experiments", ["experiments results ablation", "实验 结果 消融 对比 指标"]),
        ("limitations", ["limitations future work", "局限 未来工作 不足"]),
    ]

    aggregate: List[Dict[str, Any]] = []
    debug: Dict[str, Any] = {"theme_queries": themes, "mode": mode, "scope": "doc"}

    for _, queries in themes:
        for q in queries:
            hits, _ = retrieve_hits(
                collection=collection,
                query_text=q,
                mode=mode,
                scope="doc",
                doc_id=doc_id,
                top_k=max(top_k_each, 5),
            )
            aggregate.extend(hits)

    unique_hits: List[Dict[str, Any]] = []
    seen = set()
    for hit in aggregate:
        key = (hit.get("doc_id"), hit.get("chunk"))
        if key in seen:
            continue
        seen.add(key)
        unique_hits.append(hit)

    unique_hits = unique_hits[:60]
    debug["merged_hits"] = len(unique_hits)
    return unique_hits, debug


@app.post("/paper/summary")
def paper_summary(req: SummaryRequest) -> Dict[str, Any]:
    collection = ensure_collection(req.collection)
    record = ensure_doc_exists_and_indexed(collection, req.doc_id)

    top_k_each = int(req.top_k or CONFIG["TOP_K"])
    hits, debug = gather_summary_hits(
        collection=collection,
        doc_id=req.doc_id,
        mode=req.mode,
        top_k_each=max(top_k_each, 5),
    )
    if not hits:
        broad_hits = get_all_hits_from_collection(collection, doc_id=req.doc_id)
        if broad_hits:
            hits = broad_hits[:40]
            debug = {**debug, "fallback_strategy": "all_chunks_in_doc", "fallback_hits": len(hits)}
        else:
            return {
                "ok": True,
                "answer": "当前文档未检索到可用证据片段。请先对该 doc_id 执行 /reindex，或检查 embedding 模型与 Chroma 状态。",
                "markdown": "当前文档未检索到可用证据片段。请先对该 doc_id 执行 /reindex，或检查 embedding 模型与 Chroma 状态。",
                "references": [],
                "hits": [],
                "checked": False,
                "fixed": False,
                "debug": {**debug, "reason": "no_hits_for_summary"},
            }

    title = infer_doc_title(collection, req.doc_id, str(record.get("filename")))
    guard = run_guarded_generation(
        task="summary",
        question_or_instruction="paper_card",
        hits=hits,
        doc_title=title,
    )
    if should_force_structured_summary(guard["final_answer"]):
        guard["final_answer"] = build_structured_summary_from_hits(title, hits)
        guard["fixed"] = True
        guard["checked"] = False

    normalized_summary, template_changed = enforce_summary_template(guard["final_answer"], hits)
    collapsed_summary = collapse_redundant_placeholder_lines(normalized_summary)
    guard["final_answer"] = collapsed_summary
    if collapsed_summary != normalized_summary:
        guard["fixed"] = True
    if template_changed:
        guard["fixed"] = True
    if should_force_structured_summary(guard["final_answer"]):
        guard["final_answer"] = build_structured_summary_from_hits(title, hits)
        guard["fixed"] = True
        guard["checked"] = False

    references = build_response_references(hits)
    response_hits = build_response_hits(hits, collection)

    return {
        "ok": True,
        "answer": guard["final_answer"],
        "markdown": guard["final_answer"],
        "references": references,
        "hits": response_hits,
        "checked": guard["checked"],
        "fixed": guard["fixed"],
        "debug": debug,
    }


@app.post("/export/markdown")
def export_markdown(req: ExportRequest):
    collection = ensure_collection(req.collection)
    target_id = req.doc_id or req.title or "result"
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    safe_collection = sanitize_name(collection, "collection")
    safe_target = sanitize_name(target_id, "doc")
    output_name = f"{safe_collection}_{safe_target}_{stamp}.md"
    output_path = EXPORT_DIR / output_name

    lines = [req.content.strip(), "", "---", "", "## 引用索引"]
    if req.references:
        for ref in req.references:
            page = ref.get("page")
            page_label = "-" if page in (None, "", -1) else str(page)
            lines.append(
                f"- [{ref.get('i')}] {ref.get('filename')} p{page_label} chunk{ref.get('chunk')} {ref.get('section_path') or ''}".strip()
            )
    else:
        lines.append("- 无")

    output_path.write_text("\n".join(lines), encoding="utf-8")
    return FileResponse(
        output_path,
        media_type="text/markdown; charset=utf-8",
        filename=output_name,
    )


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="127.0.0.1", port=8000, reload=True)
