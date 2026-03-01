/* ===== RAG 知识库助手 — 前端逻辑 (增强版) ===== */

const state = {
  collection: "",
  files: [],
  lastResult: null,
  chatHistory: [],
  // Viewer state
  viewerDocId: null,
  viewerIsPdf: false,
  // Writing state
  writingOutline: "",
  writingSections: {},
  writingCurrentSection: "",
  writingDraftId: null,
  writingTitle: "未命名论文",
};

const $ = (id) => document.getElementById(id);

const ASK_HINT_TEMPLATES = [
  {
    label: "\u603b\u7ed3\u5168\u6587",
    prompt: "\u8bf7\u603b\u7ed3\u7814\u7a76\u95ee\u9898\u3001\u65b9\u6cd5\u3001\u5b9e\u9a8c\u7ed3\u679c\u3001\u7ed3\u8bba\uff0c\u6bcf\u9879 1-2 \u70b9\uff0c\u5e76\u9644\u5f15\u7528\u3002",
  },
  {
    label: "\u63d0\u53d6\u5b9e\u9a8c\u8bbe\u7f6e",
    prompt: "\u63d0\u53d6\u5b9e\u9a8c\u8bbe\u7f6e\uff08\u6570\u636e\u96c6\u3001\u8bc4\u4ef7\u6307\u6807\u3001\u8bad\u7ec3\u53c2\u6570\uff09\uff0c\u7528\u8868\u683c\u8f93\u51fa\uff0c\u5e76\u9644\u5f15\u7528\u3002",
  },
  {
    label: "\u89e3\u91ca\u6838\u5fc3\u65b9\u6cd5",
    prompt: "\u8bf7\u7528\u300c\u8f93\u5165-\u5904\u7406-\u8f93\u51fa\u300d\u89e3\u91ca\u6838\u5fc3\u65b9\u6cd5\uff0c\u4e0d\u8d85\u8fc7 6 \u53e5\uff0c\u5e76\u9644\u5f15\u7528\u3002",
  },
  {
    label: "\u603b\u7ed3\u7ed3\u8bba\u4e0e\u4e0d\u8db3",
    prompt: "\u53ea\u603b\u7ed3\u300c\u7ed3\u8bba\u4e0e\u4e0d\u8db3\u300d\uff0c\u6bcf\u90e8\u5206\u4e0d\u8d85\u8fc7 3 \u6761\uff0c\u5fc5\u987b\u9644\u5f15\u7528\u3002",
  },
];

/* ===== API Helper ===== */
async function api(path, options = {}) {
  const res = await fetch(path, options);
  if (!res.ok) {
    const txt = await res.text();
    throw new Error(txt || `HTTP ${res.status}`);
  }
  return res;
}

/* ===== Toast System ===== */
function showToast(message, type = "info", duration = 4000) {
  const container = $("toastContainer");
  const toast = document.createElement("div");
  toast.className = `toast ${type}`;

  const icons = {
    success: '<svg class="toast-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="20 6 9 17 4 12"/></svg>',
    error: '<svg class="toast-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>',
    warning: '<svg class="toast-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>',
    info: '<svg class="toast-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>',
  };

  toast.innerHTML = `${icons[type] || icons.info}<span>${message}</span><button class="toast-close" onclick="this.parentElement.remove()">✕</button>`;
  container.appendChild(toast);
  setTimeout(() => toast.remove(), duration);
}

/* ===== Utils ===== */
function fmtSize(bytes) {
  if (!bytes && bytes !== 0) return "-";
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function selectedCollection() {
  return $("collectionSelect").value;
}

function escapeHtml(text) {
  return String(text || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
}

function escapeAttr(text) {
  return escapeHtml(text)
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function renderInlineMarkdown(text) {
  let out = escapeHtml(text);
  out = out.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/`([^`]+)`/g, "<code>$1</code>");
  return out;
}

function decorateCitationTags(html) {
  return String(html || "").replace(/(^|>)([^<]+)(?=<|$)/g, (m, prefix, plainText) => {
    const replaced = plainText.replace(/\[(\d+)\]/g, '<span class="chat-ref-tag" data-ref="$1">[$1]</span>');
    return `${prefix}${replaced}`;
  });
}

function simpleMarkdownToHtml(markdown) {
  const codeBlocks = [];
  let src = String(markdown || "");

  src = src.replace(/```([\s\S]*?)```/g, (_, code) => {
    const marker = `@@CODE_BLOCK_${codeBlocks.length}@@`;
    codeBlocks.push(`<pre><code>${escapeHtml(code.trim())}</code></pre>`);
    return marker;
  });

  // Handle tables
  const tableBlocks = [];
  src = src.replace(/(\|.+\|[\r\n]+\|[-| :]+\|[\r\n]+((\|.+\|[\r\n]*)+))/g, (match) => {
    const marker = `@@TABLE_BLOCK_${tableBlocks.length}@@`;
    const rows = match.trim().split(/\r?\n/).filter(r => r.trim());
    let html = '<table>';
    rows.forEach((row, idx) => {
      if (idx === 1 && row.match(/^[\s|:-]+$/)) return; // skip separator
      const cells = row.split('|').filter((c, i, arr) => i > 0 && i < arr.length - 1);
      const tag = idx === 0 ? 'th' : 'td';
      html += '<tr>' + cells.map(c => `<${tag}>${renderInlineMarkdown(c.trim())}</${tag}>`).join('') + '</tr>';
    });
    html += '</table>';
    tableBlocks.push(html);
    return marker;
  });

  const lines = src.split(/\r?\n/);
  const html = [];
  let inUl = false;
  let inOl = false;

  function closeLists() {
    if (inUl) { html.push("</ul>"); inUl = false; }
    if (inOl) { html.push("</ol>"); inOl = false; }
  }

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) { closeLists(); continue; }

    const heading = line.match(/^(#{1,6})\s+(.*)$/);
    if (heading) {
      closeLists();
      const level = heading[1].length;
      html.push(`<h${level}>${renderInlineMarkdown(heading[2])}</h${level}>`);
      continue;
    }

    const ul = line.match(/^[-*]\s+(.*)$/);
    if (ul) {
      if (!inUl) { if (inOl) { html.push("</ol>"); inOl = false; } html.push("<ul>"); inUl = true; }
      html.push(`<li>${renderInlineMarkdown(ul[1])}</li>`);
      continue;
    }

    const ol = line.match(/^\d+\.\s+(.*)$/);
    if (ol) {
      if (!inOl) { if (inUl) { html.push("</ul>"); inUl = false; } html.push("<ol>"); inOl = true; }
      html.push(`<li>${renderInlineMarkdown(ol[1])}</li>`);
      continue;
    }

    if (line.startsWith(">")) {
      closeLists();
      html.push(`<blockquote>${renderInlineMarkdown(line.replace(/^>\s?/, ""))}</blockquote>`);
      continue;
    }

    closeLists();
    html.push(`<p>${renderInlineMarkdown(line)}</p>`);
  }
  closeLists();

  let out = html.join("\n");
  codeBlocks.forEach((block, idx) => { out = out.replace(`@@CODE_BLOCK_${idx}@@`, block); });
  tableBlocks.forEach((block, idx) => { out = out.replace(`@@TABLE_BLOCK_${idx}@@`, block); });
  return out;
}

function renderMarkdown(text) {
  let html = "";
  if (typeof marked !== "undefined" && marked.parse) {
    try { html = marked.parse(text || ""); } catch (e) { html = simpleMarkdownToHtml(text || ""); }
  } else {
    html = simpleMarkdownToHtml(text || "");
  }
  return decorateCitationTags(html);
}

/* ===== Panel Navigation ===== */
const panelTitles = {
  knowledge: "知识库",
  viewer: "文件预览",
  chat: "智能问答",
  summary: "论文总结",
  writing: "论文写作",
  settings: "设置",
};

function switchPanel(name) {
  document.querySelectorAll(".nav-item").forEach((n) => n.classList.remove("active"));
  document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));

  const navBtn = document.querySelector(`[data-panel="${name}"]`);
  const panel = $(`panel${name.charAt(0).toUpperCase() + name.slice(1)}`);

  if (navBtn) navBtn.classList.add("active");
  if (panel) panel.classList.add("active");
  $("topBarTitle").textContent = panelTitles[name] || "";
}

/* ===== Theme Toggle ===== */
function toggleTheme() {
  const html = document.documentElement;
  const current = html.getAttribute("data-theme");
  const next = current === "dark" ? "light" : "dark";
  html.setAttribute("data-theme", next);
  localStorage.setItem("theme", next);
  $("themeIconMoon").style.display = next === "dark" ? "" : "none";
  $("themeIconSun").style.display = next === "light" ? "" : "none";
}

function loadTheme() {
  const saved = localStorage.getItem("theme") || "dark";
  document.documentElement.setAttribute("data-theme", saved);
  $("themeIconMoon").style.display = saved === "dark" ? "" : "none";
  $("themeIconSun").style.display = saved === "light" ? "" : "none";
}

/* ===== Health ===== */
async function loadHealth() {
  try {
    const [res, verRes] = await Promise.all([api("/health"), api("/debug/version")]);
    const data = await res.json();
    const ver = await verRes.json();

    const dot = $("healthDot");
    const text = $("healthText");

    if (data.ok) {
      dot.className = "status-dot ok";
      text.textContent = "系统正常运行";
    } else {
      dot.className = "status-dot warn";
      text.textContent = "系统异常";
    }

    $("settingsHealth").innerHTML = `
      <div class="settings-item"><span class="settings-item-label">Ollama</span><span class="settings-item-value">${data.ollama_reachable ? "✅ 已连接" : "❌ 未连接"}</span></div>
      <div class="settings-item"><span class="settings-item-label">ChromaDB</span><span class="settings-item-value">${data.chroma_ready ? "✅ 就绪" : "❌ 不可用"}</span></div>
      <div class="settings-item"><span class="settings-item-label">Python</span><span class="settings-item-value">${data.python_version}</span></div>
      <div class="settings-item"><span class="settings-item-label">Build</span><span class="settings-item-value">${ver.build_id}</span></div>
    `;
    $("settingsModels").innerHTML = `
      <div class="settings-item"><span class="settings-item-label">LLM 模型</span><span class="settings-item-value">${data.required_models.llm}</span></div>
      <div class="settings-item"><span class="settings-item-label">Embedding 模型</span><span class="settings-item-value">${data.required_models.embedding}</span></div>
    `;
    $("settingsParams").innerHTML = `
      <div class="settings-item"><span class="settings-item-label">TOP_K</span><span class="settings-item-value">${ver.llm_model ? "按配置" : "-"}</span></div>
    `;

    if (data.errors && data.errors.length) {
      data.errors.forEach((e) => showToast(e, "warning", 6000));
    }
  } catch (err) {
    $("healthDot").className = "status-dot";
    $("healthText").textContent = "连接失败";
    showToast(`系统连接失败: ${err.message}`, "error");
  }
}

/* ===== Collections ===== */
async function loadCollections() {
  const res = await api("/collections");
  const data = await res.json();
  const sel = $("collectionSelect");
  sel.innerHTML = "";

  if (!data.collections.length) {
    const created = await api("/collections", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "default" }),
    });
    await created.json();
    return loadCollections();
  }

  for (const c of data.collections) {
    const op = document.createElement("option");
    op.value = c;
    op.textContent = c;
    sel.appendChild(op);
  }
  state.collection = sel.value;
  await loadFiles();
}

async function createCollection() {
  const name = $("collectionInput").value.trim();
  if (!name) return showToast("请输入 Collection 名称", "warning");
  try {
    await api("/collections", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
    });
    $("collectionInput").value = "";
    showToast(`Collection "${name}" 创建成功`, "success");
    await loadCollections();
  } catch (e) {
    showToast(e.message, "error");
  }
}

/* ===== Files ===== */
function refillDocSelects(files) {
  const indexed = files.filter((f) => f.status === "indexed");
  const selects = [$("askDocSelect"), $("summaryDocSelect"), $("viewerDocSelect")];
  for (const sel of selects) {
    if (!sel) continue;
    sel.innerHTML = "";
    const empty = document.createElement("option");
    empty.value = "";
    empty.textContent = "选择文档";
    sel.appendChild(empty);
    for (const f of indexed) {
      const op = document.createElement("option");
      op.value = f.doc_id;
      op.textContent = `${f.filename}`;
      sel.appendChild(op);
    }
  }
}

function getStatusBadge(status) {
  const map = {
    indexed: '<span class="badge badge-success">✓ 已索引</span>',
    indexing: '<span class="badge badge-warning">⟳ 索引中</span>',
    failed: '<span class="badge badge-danger">✗ 失败</span>',
    deleted: '<span class="badge badge-muted">已删除</span>',
    missing: '<span class="badge badge-danger">文件缺失</span>',
  };
  return map[status] || `<span class="badge badge-muted">${status}</span>`;
}

function renderFiles(files) {
  const grid = $("filesGrid");
  const emptyState = $("emptyFiles");
  const showable = files.filter((f) => f.status !== "deleted");
  grid.innerHTML = "";

  if (!showable.length) {
    grid.classList.add("hidden");
    emptyState.classList.remove("hidden");
    return;
  }
  grid.classList.remove("hidden");
  emptyState.classList.add("hidden");

  for (const f of showable) {
    const fileNameText = String(f.filename || "-");
    const safeFileName = escapeHtml(fileNameText);
    const safeFileNameAttr = escapeAttr(fileNameText);
    const safeDocId = escapeAttr(f.doc_id || "");
    const card = document.createElement("div");
    card.className = "file-card";
    card.innerHTML = `
      <div class="file-card-header">
        <div class="file-icon">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/></svg>
        </div>
        <div class="file-info">
          <div class="file-name" title="${safeFileNameAttr}">${safeFileName}</div>
          <div class="file-meta">
            ${getStatusBadge(f.status)}
            <span>${f.chunks ?? 0} chunks</span>
            <span>${fmtSize(f.size)}</span>
          </div>
        </div>
      </div>
      <div class="file-card-actions">
        <button class="btn btn-sm btn-primary" data-act="view" data-id="${safeDocId}">📄 查看</button>
        <button class="btn btn-sm" data-act="summary" data-id="${safeDocId}">📝 总结</button>
        <button class="btn btn-sm" data-act="reindex" data-id="${safeDocId}">🔄 重建</button>
        <button class="btn btn-sm btn-danger" data-act="delete" data-id="${safeDocId}">🗑 删除</button>
      </div>
    `;
    grid.appendChild(card);
  }

  grid.querySelectorAll("button[data-act]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const act = btn.dataset.act;
      const docId = btn.dataset.id;
      if (!docId) return;
      try {
        if (act === "view") {
          openFileViewer(docId);
        } else if (act === "delete") {
          if (!confirm("确认删除此文件？")) return;
          await api("/delete", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ collection: state.collection, doc_id: docId, delete_file: true }),
          });
          showToast("文件已删除", "success");
          await loadFiles();
        } else if (act === "reindex") {
          showToast("正在重建索引...", "info");
          await api("/reindex", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ collection: state.collection, doc_id: docId }),
          });
          showToast("索引重建完成", "success");
          await loadFiles();
        } else if (act === "summary") {
          $("summaryDocSelect").value = docId;
          switchPanel("summary");
          await runSummary();
        }
      } catch (err) {
        showToast(err.message, "error");
      }
    });
  });
}

async function loadFiles() {
  state.collection = selectedCollection();
  const res = await api(`/files?collection=${encodeURIComponent(state.collection)}`);
  const data = await res.json();
  state.files = data.files || [];
  renderFiles(state.files);
  refillDocSelects(state.files);
  refreshQuestionInputPlaceholder();
  renderChatInputHints();
}

/* ===== Upload ===== */
function setupUploadZone() {
  const zone = $("uploadZone");
  const fileInput = $("uploadFileInput");

  zone.addEventListener("click", () => fileInput.click());
  zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("drag-over"); });
  zone.addEventListener("dragleave", () => zone.classList.remove("drag-over"));
  zone.addEventListener("drop", (e) => {
    e.preventDefault();
    zone.classList.remove("drag-over");
    if (e.dataTransfer.files.length) processUpload(e.dataTransfer.files[0]);
  });
  fileInput.addEventListener("change", () => {
    if (fileInput.files.length) { processUpload(fileInput.files[0]); fileInput.value = ""; }
  });
}

async function processUpload(file) {
  const progress = $("uploadProgress");
  const fill = $("progressFill");
  const text = $("progressText");

  progress.classList.add("active");
  fill.style.width = "10%";
  text.textContent = `正在上传 ${file.name}...`;

  const form = new FormData();
  form.append("collection", state.collection);
  form.append("file", file);

  try {
    fill.style.width = "40%";
    text.textContent = `正在解析并入库 ${file.name}...`;
    const res = await api("/upload", { method: "POST", body: form });
    const data = await res.json();
    fill.style.width = "100%";

    if (data.skipped) {
      text.textContent = "文件已存在（去重跳过）";
      showToast("文件已存在，跳过上传", "warning");
    } else if (data.ok) {
      text.textContent = `上传成功！${data.chunks_added} 个 chunks 已入库`;
      showToast(`${file.name} 上传成功，${data.chunks_added} chunks`, "success");
    } else {
      text.textContent = `上传失败: ${data.error}`;
      showToast(`上传失败: ${data.error}`, "error");
    }
    await loadFiles();
  } catch (err) {
    fill.style.width = "0%";
    text.textContent = `上传错误: ${err.message}`;
    showToast(err.message, "error");
  }
  setTimeout(() => progress.classList.remove("active"), 3000);
}

/* ===== File Viewer ===== */
async function openFileViewer(docId) {
  switchPanel("viewer");
  state.viewerDocId = docId;

  $("viewerEmpty").classList.add("hidden");
  $("viewerContent").classList.remove("hidden");

  const body = $("viewerBody");
  body.innerHTML = '<div class="text-center" style="padding:60px;"><span class="spinner"></span> <span class="text-muted" style="margin-left:12px">加载文件中...</span></div>';

  try {
    const infoRes = await api(`/file/info?collection=${encodeURIComponent(state.collection)}&doc_id=${encodeURIComponent(docId)}`);
    const info = await infoRes.json();

    $("viewerFilename").textContent = info.record.filename || "文件";
    $("viewerFileExt").textContent = info.extension || "";
    state.viewerIsPdf = info.is_pdf;

    if (info.is_pdf) {
      // Use browser's built-in PDF viewer
      const pdfUrl = `/file/preview?collection=${encodeURIComponent(state.collection)}&doc_id=${encodeURIComponent(docId)}`;
      body.innerHTML = `<iframe src="${pdfUrl}" title="PDF Viewer"></iframe>`;
    } else {
      // Load text content
      const textRes = await api(`/file/text?collection=${encodeURIComponent(state.collection)}&doc_id=${encodeURIComponent(docId)}`);
      const textData = await textRes.json();
      const ext = info.extension;

      if (ext === ".md") {
        body.innerHTML = `<div class="text-viewer" style="font-family:inherit;">${renderMarkdown(textData.text)}</div>`;
      } else {
        body.innerHTML = `<div class="text-viewer">${escapeHtml(textData.text)}</div>`;
      }
    }
  } catch (err) {
    body.innerHTML = `<div style="color:var(--danger);padding:40px;">加载失败: ${err.message}</div>`;
    showToast(err.message, "error");
  }
}

function closeFileViewer() {
  state.viewerDocId = null;
  state.viewerIsPdf = false;
  $("viewerContent").classList.add("hidden");
  $("viewerEmpty").classList.remove("hidden");
  $("viewerBody").innerHTML = "";
  $("viewerFilename").textContent = "文件名";
  $("viewerFileExt").textContent = "";
  if ($("viewerDocSelect")) {
    $("viewerDocSelect").value = "";
  }
}

/* ===== Chat / Ask ===== */
function addChatMessage(role, content, meta) {
  const container = $("chatMessages");
  const msg = document.createElement("div");
  msg.className = `chat-message ${role}`;

  const avatar = role === "user" ? "你" : "AI";
  const bubbleContent = role === "ai" ? renderMarkdown(content) : content.replace(/</g, "&lt;").replace(/>/g, "&gt;");

  let metaHtml = "";
  if (meta) {
    metaHtml = `<div class="chat-meta">
      ${meta.checked !== undefined ? `<span>校验: ${meta.checked ? "✓" : "—"}</span>` : ""}
      ${meta.fixed !== undefined ? `<span>修正: ${meta.fixed ? "✓" : "—"}</span>` : ""}
      ${meta.hits ? `<span>引用: ${meta.hits}条</span>` : ""}
    </div>`;
  }

  msg.innerHTML = `
    <div class="chat-avatar">${avatar}</div>
    <div>
      <div class="chat-bubble">${bubbleContent}</div>
      ${metaHtml}
    </div>
  `;
  container.appendChild(msg);
  container.scrollTop = container.scrollHeight;
}

function addLoadingMessage() {
  const container = $("chatMessages");
  const msg = document.createElement("div");
  msg.className = "chat-message ai";
  msg.id = "chatLoading";
  msg.innerHTML = `<div class="chat-avatar">AI</div><div class="chat-bubble"><span class="spinner"></span> 正在检索并生成答案...</div>`;
  container.appendChild(msg);
  container.scrollTop = container.scrollHeight;
}

function removeLoadingMessage() {
  const loading = $("chatLoading");
  if (loading) loading.remove();
}

async function runAsk() {
  const question = $("questionInput").value.trim();
  if (!question) return showToast("请输入问题", "warning");

  let scope = $("askScope").value;
  const doc_id = $("askDocSelect").value || null;
  if (scope === "doc" && !doc_id) return showToast("指定文档模式需要选择一个文档", "warning");
  if (scope === "all" && doc_id) { scope = "doc"; $("askScope").value = "doc"; }

  addChatMessage("user", question);
  $("questionInput").value = "";
  $("questionInput").style.height = "auto";
  $("askBtn").disabled = true;
  addLoadingMessage();

  const payload = {
    collection: state.collection,
    question, scope, doc_id,
    mode: $("askMode").value,
  };

  try {
    const res = await api("/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    removeLoadingMessage();
    state.lastResult = data;
    addChatMessage("ai", data.answer || "空回答", {
      checked: data.checked, fixed: data.fixed,
      hits: (data.hits || []).length,
    });
    if (data.hits && data.hits.length) {
      renderRefSidebar(data.references || [], data.hits || [], state.collection);
      openRefSidebar();
    }
  } catch (err) {
    removeLoadingMessage();
    addChatMessage("ai", `⚠️ 请求失败: ${err.message}`);
    showToast(err.message, "error");
  } finally {
    $("askBtn").disabled = false;
  }
}

/* ===== Summary ===== */
async function runSummary() {
  const doc_id = $("summaryDocSelect").value;
  if (!doc_id) return showToast("请选择要总结的文档", "warning");

  const payload = {
    collection: state.collection, doc_id,
    format: "markdown", summary_type: "card",
    mode: $("summaryMode").value,
  };

  $("summaryBtn").disabled = true;
  $("summaryResult").classList.remove("hidden");
  $("emptySummary").classList.add("hidden");
  $("summaryResult").innerHTML = '<div class="text-center" style="padding:40px;"><span class="spinner"></span> <span class="text-muted" style="margin-left:12px">正在生成论文摘要卡片，请稍候...</span></div>';

  try {
    const res = await api("/paper/summary", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await res.json();
    state.lastResult = data;
    $("summaryResult").innerHTML = renderMarkdown(data.answer || "");
    showToast("论文卡片生成完成", "success");
    if (data.hits && data.hits.length) {
      renderRefSidebar(data.references || [], data.hits || [], state.collection);
      openRefSidebar();
    }
  } catch (err) {
    $("summaryResult").innerHTML = `<div style="color:var(--danger);padding:20px;">生成失败: ${err.message}</div>`;
    showToast(err.message, "error");
  } finally {
    $("summaryBtn").disabled = false;
  }
}

async function runSummaryAll() {
  $("summaryResult").classList.remove("hidden");
  $("emptySummary").classList.add("hidden");
  $("summaryResult").innerHTML = '<div class="text-center" style="padding:40px;"><span class="spinner"></span> <span class="text-muted" style="margin-left:12px">正在综合分析全部文档...</span></div>';

  try {
    const res = await api("/paper/summary_all", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ collection: state.collection, mode: $("summaryMode").value }),
    });
    const data = await res.json();
    if (data.ok) {
      $("summaryResult").innerHTML = renderMarkdown(data.answer || "");
      showToast(`已综合分析 ${data.doc_count} 个文档`, "success");
    } else {
      $("summaryResult").innerHTML = `<div style="color:var(--danger);padding:20px;">${data.error || "分析失败"}</div>`;
    }
  } catch (err) {
    $("summaryResult").innerHTML = `<div style="color:var(--danger);padding:20px;">失败: ${err.message}</div>`;
    showToast(err.message, "error");
  }
}

async function runCompare() {
  $("summaryResult").classList.remove("hidden");
  $("emptySummary").classList.add("hidden");
  $("summaryResult").innerHTML = '<div class="text-center" style="padding:40px;"><span class="spinner"></span> <span class="text-muted" style="margin-left:12px">正在生成多文档对比分析...</span></div>';

  try {
    const res = await api("/paper/compare", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ collection: state.collection }),
    });
    const data = await res.json();
    $("summaryResult").innerHTML = renderMarkdown(data.comparison || "");
    showToast(`已对比 ${data.doc_count} 篇文献`, "success");
  } catch (err) {
    $("summaryResult").innerHTML = `<div style="color:var(--danger);padding:20px;">对比失败: ${err.message}</div>`;
    showToast(err.message, "error");
  }
}

/* ===== Export ===== */
async function runExport() {
  if (!state.lastResult) return showToast("没有可导出的结果", "warning");
  const doc_id = $("summaryDocSelect").value || $("askDocSelect").value || null;
  let exportTitle = "";
  if (doc_id && $("summaryDocSelect")) {
    const op = $("summaryDocSelect").selectedOptions && $("summaryDocSelect").selectedOptions[0];
    if (op && op.value === doc_id) {
      exportTitle = (op.textContent || "").trim();
    }
  }
  if (!exportTitle && doc_id && $("askDocSelect")) {
    const op = $("askDocSelect").selectedOptions && $("askDocSelect").selectedOptions[0];
    if (op && op.value === doc_id) {
      exportTitle = (op.textContent || "").trim();
    }
  }
  const body = {
    collection: state.collection, doc_id,
    content: state.lastResult.answer || "",
    references: state.lastResult.references || [],
    title: exportTitle || null,
  };
  try {
    const res = await api("/export/markdown", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = "result.md"; a.click();
    URL.revokeObjectURL(url);
    showToast("Markdown 已导出", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

/* ===== Paper Writing (STORM-style) ===== */
async function generateOutline() {
  const template = $("writingTemplate").value;
  const topic = $("writingTopic").value.trim();

  $("outlineItems").innerHTML = '<div class="outline-empty"><span class="spinner"></span> 正在生成论文大纲...</div>';
  $("generateOutlineBtn").disabled = true;

  try {
    const res = await api("/paper/generate_outline", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        collection: state.collection,
        topic, template,
      }),
    });
    const data = await res.json();
    state.writingOutline = data.outline || "";
    showToast(`大纲已生成（基于 ${data.doc_count} 个文档）`, "success");

    // Parse outline into sections
    parseAndRenderOutline(data.outline);
  } catch (err) {
    $("outlineItems").innerHTML = `<div class="outline-empty" style="color:var(--danger);">生成失败: ${err.message}</div>`;
    showToast(err.message, "error");
  } finally {
    $("generateOutlineBtn").disabled = false;
  }
}

function parseAndRenderOutline(outlineText) {
  const container = $("outlineItems");
  container.innerHTML = "";

  const lines = (outlineText || "").split(/\r?\n/);
  const sections = [];

  for (const line of lines) {
    const match = line.match(/^(#{1,4})\s+(.+)$/);
    if (match) {
      const level = match[1].length;
      const title = match[2].trim();
      sections.push({ level, title });
    }
  }

  if (!sections.length) {
    // Fallback: use template sections
    const tmpl = $("writingTemplate").value;
    const defaultSections = ["摘要", "第1章 绪论", "第2章 理论基础", "第3章 研究方法", "第4章 实验设计", "第5章 结果分析", "第6章 结论", "参考文献"];
    for (const s of defaultSections) {
      sections.push({ level: 2, title: s });
    }
  }

  for (const sec of sections) {
    const item = document.createElement("div");
    item.className = `outline-item level-${Math.min(sec.level, 3)}`;
    item.textContent = sec.title;
    item.addEventListener("click", () => {
      // Save current section before switching
      if (state.writingCurrentSection) {
        state.writingSections[state.writingCurrentSection] = $("editorTextarea").value;
      }
      // Switch to new section
      document.querySelectorAll(".outline-item").forEach(i => i.classList.remove("active"));
      item.classList.add("active");
      state.writingCurrentSection = sec.title;
      $("currentSectionTitle").value = sec.title;
      $("editorTextarea").value = state.writingSections[sec.title] || "";
      updateEditorPreview();
    });
    container.appendChild(item);
  }
}

function updateEditorPreview() {
  const text = $("editorTextarea").value;
  const preview = $("editorPreview");
  if (!text.trim()) {
    preview.innerHTML = '<div class="preview-placeholder">预览区域 — 输入内容后实时预览</div>';
  } else {
    preview.innerHTML = renderMarkdown(text);
  }
}

async function aiWriteSection() {
  const sectionTitle = $("currentSectionTitle").value.trim();
  if (!sectionTitle) return showToast("请先在大纲中选择一个章节", "warning");

  $("aiWriteSectionBtn").disabled = true;
  showToast("AI 正在撰写章节内容...", "info");

  try {
    const res = await api("/paper/write_section", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        collection: state.collection,
        section_title: sectionTitle,
        outline: state.writingOutline,
        existing_content: $("editorTextarea").value,
        mode: "structure_guided",
      }),
    });
    const data = await res.json();
    $("editorTextarea").value = data.content || "";
    state.writingSections[sectionTitle] = data.content || "";
    updateEditorPreview();
    showToast(`「${sectionTitle}」已生成（引用 ${data.sources_used} 个片段）`, "success");
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    $("aiWriteSectionBtn").disabled = false;
  }
}

async function aiContinueWriting() {
  const currentText = $("editorTextarea").value.trim();
  if (!currentText) return showToast("请先输入一些内容再续写", "warning");

  $("aiContinueBtn").disabled = true;
  showToast("AI 正在续写...", "info");

  try {
    const res = await api("/paper/continue_writing", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        collection: state.collection,
        current_text: currentText,
        section_title: $("currentSectionTitle").value.trim(),
      }),
    });
    const data = await res.json();
    $("editorTextarea").value = currentText + "\n\n" + (data.continuation || "");
    const sect = $("currentSectionTitle").value.trim();
    if (sect) state.writingSections[sect] = $("editorTextarea").value;
    updateEditorPreview();
    showToast("续写完成", "success");
  } catch (err) {
    showToast(err.message, "error");
  } finally {
    $("aiContinueBtn").disabled = false;
  }
}

async function saveDraft() {
  // Save current section first
  if (state.writingCurrentSection) {
    state.writingSections[state.writingCurrentSection] = $("editorTextarea").value;
  }

  const title = prompt("请输入论文标题:", state.writingTitle) || state.writingTitle;
  state.writingTitle = title;

  try {
    const res = await api("/paper/save_draft", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        collection: state.collection,
        draft_id: state.writingDraftId,
        title: title,
        outline: state.writingOutline,
        sections: state.writingSections,
      }),
    });
    const data = await res.json();
    state.writingDraftId = data.draft_id;
    showToast(`草稿「${title}」已保存`, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function showDraftList() {
  const draftListEl = $("draftList");
  const body = $("draftListBody");
  draftListEl.classList.remove("hidden");

  body.innerHTML = '<div class="outline-empty"><span class="spinner"></span> 加载中...</div>';

  try {
    const res = await api(`/paper/list_drafts?collection=${encodeURIComponent(state.collection)}`);
    const data = await res.json();

    if (!data.drafts || !data.drafts.length) {
      body.innerHTML = '<div class="outline-empty">暂无保存的草稿</div>';
      return;
    }

    body.innerHTML = "";
    for (const d of data.drafts) {
      const item = document.createElement("div");
      item.className = "draft-item";
      item.innerHTML = `
        <div class="draft-item-title">${escapeHtml(d.title)}</div>
        <div class="draft-item-date">${d.updated_at || ""}</div>
      `;
      item.addEventListener("click", () => loadDraft(d.draft_id));
      body.appendChild(item);
    }
  } catch (err) {
    body.innerHTML = `<div class="outline-empty" style="color:var(--danger);">加载失败: ${err.message}</div>`;
  }
}

async function loadDraft(draftId) {
  try {
    const res = await api("/paper/load_draft", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ collection: state.collection, draft_id: draftId }),
    });
    const data = await res.json();
    const draft = data.draft;

    state.writingDraftId = draft.draft_id;
    state.writingTitle = draft.title || "未命名论文";
    state.writingOutline = draft.outline || "";
    state.writingSections = draft.sections || {};
    state.writingCurrentSection = "";

    if (draft.outline) {
      parseAndRenderOutline(draft.outline);
    }

    $("editorTextarea").value = "";
    $("currentSectionTitle").value = "";
    updateEditorPreview();

    $("draftList").classList.add("hidden");
    showToast(`草稿「${draft.title}」已加载`, "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

async function exportPaper() {
  // Save current section
  if (state.writingCurrentSection) {
    state.writingSections[state.writingCurrentSection] = $("editorTextarea").value;
  }

  try {
    const res = await api("/paper/export_docx", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        collection: state.collection,
        title: state.writingTitle,
        outline: state.writingOutline,
        sections: state.writingSections,
      }),
    });
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${state.writingTitle}.md`;
    a.click();
    URL.revokeObjectURL(url);
    showToast("论文已导出为 Markdown", "success");
  } catch (err) {
    showToast(err.message, "error");
  }
}

/* ===== References Sidebar ===== */
function renderRefSidebar(refs, hits, collection) {
  const body = $("refSidebarBody");
  body.innerHTML = "";

  refs.forEach((r) => {
    const hit = hits.find((h) => h.i === r.i);
    const item = document.createElement("div");
    item.className = "ref-item";

    const page = r.page === null || r.page === undefined || r.page === -1 ? "-" : r.page;
    const section = r.section_path || "-";
    const imageUrl = hit && hit.page_image_url ? hit.page_image_url : null;
    const safeImageUrl = imageUrl ? escapeAttr(imageUrl) : null;
    const textContent = hit ? (hit.text || "") : "";
    const safeFilename = escapeHtml(String(r.filename || "-"));
    const safeSection = escapeHtml(String(section));
    const safeChunk = escapeHtml(String(r.chunk ?? "-"));
    const safePage = escapeHtml(String(page));
    const safeAlt = escapeAttr(`evidence page ${page}`);

    item.innerHTML = `
      <div class="ref-header">
        <span>[${r.i}] ${safeFilename} | p${safePage} | chunk ${safeChunk} | ${safeSection}</span>
        <svg class="ref-header-chevron" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><polyline points="6 9 12 15 18 9"/></svg>
      </div>
      <div class="ref-body">
        ${safeImageUrl ? `<img class="ref-image" src="${safeImageUrl}" alt="${safeAlt}" loading="lazy">` : ""}
        <div class="ref-text" style="white-space:pre-wrap;">${textContent.replace(/</g, "&lt;").replace(/>/g, "&gt;")}</div>
      </div>
    `;

    const img = item.querySelector(".ref-image");
    const textNode = item.querySelector(".ref-text");
    if (img && textNode) {
      textNode.style.display = "none";
      img.addEventListener("load", () => { textNode.style.display = "none"; });
      img.addEventListener("error", () => { img.remove(); textNode.style.display = "block"; });
    }

    item.querySelector(".ref-header").addEventListener("click", () => item.classList.toggle("open"));
    body.appendChild(item);
  });
}

function openRefSidebar() {
  $("refSidebar").classList.add("open");
  $("overlay").classList.add("active");
}

function closeRefSidebar() {
  $("refSidebar").classList.remove("open");
  $("overlay").classList.remove("active");
}

/* ===== Reset & Reindex ===== */
async function resetCurrentCollection() {
  if (!confirm(`确认重置 Collection: ${state.collection}?\n将清除所有索引数据。`)) return;
  try {
    await api("/reset", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ collection: state.collection, confirm: true, delete_files: false }),
    });
    showToast("Collection 已重置", "success");
    await loadFiles();
  } catch (e) {
    showToast(e.message, "error");
  }
}

async function reindexAll() {
  showToast("正在重建全部索引...", "info");
  try {
    await api("/reindex_all", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ collection: state.collection }),
    });
    showToast("全部索引重建完成", "success");
    await loadFiles();
  } catch (e) {
    showToast(e.message, "error");
  }
}

/* ===== Auto-resize textarea ===== */
function autoResize(textarea) {
  textarea.style.height = "auto";
  textarea.style.height = Math.min(textarea.scrollHeight, 140) + "px";
}

function getAskSelectedDocLabel() {
  const sel = $("askDocSelect");
  if (!sel || !sel.value) return "";
  const op = sel.selectedOptions && sel.selectedOptions[0];
  return (op && op.textContent ? op.textContent : "").trim();
}

function buildHintPrompt(basePrompt, docLabel) {
  if (!docLabel) return basePrompt;
  return `\u8bf7\u4ec5\u57fa\u4e8e\u300a${docLabel}\u300b\u56de\u7b54\uff1a${basePrompt}`;
}

function fillQuestionInput(text) {
  const input = $("questionInput");
  if (!input) return;
  input.value = text;
  autoResize(input);
  input.focus();
}

function refreshQuestionInputPlaceholder() {
  const input = $("questionInput");
  if (!input) return;
  const scope = $("askScope") ? $("askScope").value : "all";
  const docLabel = getAskSelectedDocLabel();

  if (scope === "doc" && docLabel) {
    input.placeholder = `\u5df2\u9009\u6587\u6863\uff1a${docLabel}\u3002\u5efa\u8bae\u5199\u6e05\u201c\u8981\u70b9 + \u8f93\u51fa\u683c\u5f0f + \u5f15\u7528\u8981\u6c42\u201d\u3002`;
  } else {
    input.placeholder = "\u5efa\u8bae\uff1a\u5199\u660e\u201c\u5bf9\u8c61 + \u4efb\u52a1 + \u683c\u5f0f + \u5f15\u7528\u8981\u6c42\u201d\uff0c\u4f8b\u5982\uff1a\u603b\u7ed3\u65b9\u6cd5\u4e0e\u7ed3\u679c\uff0c\u5e76\u9644\u9875\u7801\u5f15\u7528\u3002";
  }
}

function renderChatInputHints() {
  const container = $("chatInputHints");
  if (!container) return;

  const scope = $("askScope") ? $("askScope").value : "all";
  const docLabel = scope === "doc" ? getAskSelectedDocLabel() : "";
  container.innerHTML = "";

  const title = document.createElement("div");
  title.className = "chat-hints-title";
  title.textContent = docLabel
    ? `\u4e0d\u77e5\u9053\u600e\u4e48\u95ee\uff1f\u70b9\u51fb\u793a\u4f8b\uff08\u5f53\u524d\u6587\u6863\uff1a${docLabel}\uff09`
    : "\u4e0d\u77e5\u9053\u600e\u4e48\u95ee\uff1f\u70b9\u51fb\u4e00\u4e2a\u793a\u4f8b";
  container.appendChild(title);

  ASK_HINT_TEMPLATES.forEach((item) => {
    const question = buildHintPrompt(item.prompt, docLabel);
    const chip = document.createElement("button");
    chip.type = "button";
    chip.className = "chat-hint-chip";
    chip.textContent = item.label;
    chip.title = question;
    chip.addEventListener("click", () => fillQuestionInput(question));
    container.appendChild(chip);
  });
}

/* ===== Event Bindings ===== */
function bindEvents() {
  // Navigation
  document.querySelectorAll(".nav-item[data-panel]").forEach((btn) => {
    btn.addEventListener("click", () => switchPanel(btn.dataset.panel));
  });

  // Theme
  $("themeToggle").addEventListener("click", toggleTheme);

  // Collection
  $("collectionSelect").addEventListener("change", () => loadFiles().catch((e) => showToast(e.message, "error")));
  $("createCollectionBtn").addEventListener("click", createCollection);
  $("refreshCollectionsBtn").addEventListener("click", () => loadCollections().catch((e) => showToast(e.message, "error")));

  // Files
  $("reindexAllBtn").addEventListener("click", reindexAll);
  $("resetBtn").addEventListener("click", resetCurrentCollection);

  // Chat
  $("askBtn").addEventListener("click", () => runAsk().catch((e) => showToast(e.message, "error")));
  $("askScope").addEventListener("change", () => {
    refreshQuestionInputPlaceholder();
    renderChatInputHints();
  });
  $("askDocSelect").addEventListener("change", () => {
    if ($("askDocSelect").value) {
      $("askScope").value = "doc";
    }
    refreshQuestionInputPlaceholder();
    renderChatInputHints();
  });
  $("questionInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); runAsk().catch((err) => showToast(err.message, "error")); }
  });
  $("questionInput").addEventListener("input", function () { autoResize(this); });

  // Summary
  $("summaryBtn").addEventListener("click", () => runSummary().catch((e) => showToast(e.message, "error")));
  $("summaryAllBtn").addEventListener("click", () => runSummaryAll().catch((e) => showToast(e.message, "error")));
  $("compareBtn").addEventListener("click", () => runCompare().catch((e) => showToast(e.message, "error")));
  $("exportBtn").addEventListener("click", () => runExport().catch((e) => showToast(e.message, "error")));

  // Viewer
  $("viewerOpenBtn").addEventListener("click", () => {
    const docId = $("viewerDocSelect").value;
    if (docId) openFileViewer(docId);
    else showToast("请先选择一个文件", "warning");
  });
  $("viewerCloseBtn").addEventListener("click", closeFileViewer);
  $("viewerSummaryBtn").addEventListener("click", () => {
    if (state.viewerDocId) {
      $("summaryDocSelect").value = state.viewerDocId;
      switchPanel("summary");
      runSummary().catch(e => showToast(e.message, "error"));
    }
  });
  $("viewerAskBtn").addEventListener("click", () => {
    if (state.viewerDocId) {
      $("askDocSelect").value = state.viewerDocId;
      $("askScope").value = "doc";
      refreshQuestionInputPlaceholder();
      renderChatInputHints();
      switchPanel("chat");
    }
  });
  $("viewerDownloadBtn").addEventListener("click", () => {
    if (state.viewerDocId) {
      window.open(`/file/download?collection=${encodeURIComponent(state.collection)}&doc_id=${encodeURIComponent(state.viewerDocId)}`);
    }
  });

  // Writing
  $("generateOutlineBtn").addEventListener("click", () => generateOutline().catch(e => showToast(e.message, "error")));
  $("aiWriteSectionBtn").addEventListener("click", () => aiWriteSection().catch(e => showToast(e.message, "error")));
  $("aiContinueBtn").addEventListener("click", () => aiContinueWriting().catch(e => showToast(e.message, "error")));
  $("saveDraftBtn").addEventListener("click", () => saveDraft().catch(e => showToast(e.message, "error")));
  $("loadDraftBtn").addEventListener("click", () => showDraftList().catch(e => showToast(e.message, "error")));
  $("exportPaperBtn").addEventListener("click", () => exportPaper().catch(e => showToast(e.message, "error")));
  $("closeDraftList").addEventListener("click", () => $("draftList").classList.add("hidden"));

  // Editor live preview
  $("editorTextarea").addEventListener("input", () => {
    updateEditorPreview();
    if (state.writingCurrentSection) {
      state.writingSections[state.writingCurrentSection] = $("editorTextarea").value;
    }
  });

  // Ref sidebar
  $("closeRefSidebar").addEventListener("click", closeRefSidebar);
  $("overlay").addEventListener("click", closeRefSidebar);

  // Listen for ref clicks in chat bubbles
  document.addEventListener("click", (e) => {
    const tag = e.target.closest(".chat-ref-tag");
    if (tag) openRefSidebar();
  });

  // Upload zone
  setupUploadZone();
}

/* ===== Init ===== */
async function init() {
  loadTheme();
  bindEvents();
  refreshQuestionInputPlaceholder();
  renderChatInputHints();
  await loadHealth();
  await loadCollections();
}

init().catch((err) => {
  showToast(err.message, "error");
});
