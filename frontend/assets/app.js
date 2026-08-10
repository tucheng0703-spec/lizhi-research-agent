const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const healthStatus = $("#health-status");
const permissionForm = $("#permission-form");
const libraryForm = $("#library-form");
const dialog = $("#confirm-dialog");
const toast = $("#toast");

let pendingPermission = null;
let permissionContext = null;
let approvedLibraryRequest = null;
let activeDocumentId = null;
let searchTimer = null;
let activeAgentMode = "question";
let activeAgentSessionId =
  new URLSearchParams(window.location.search).get("session")
  || window.localStorage.getItem("lizhi-agent-session")
  || null;
let activeAgentRunId = null;
let backendPollTimer = null;
let observabilityPollTimer = null;
let agentSpaces = [];

const actionLabels = {
  select_directory: "选择并检查目录",
  import: "导入本地文献",
  download: "确认下载",
  delete: "确认删除",
  sync: "确认同步",
};

const statusLabels = {
  received: "已接收",
  recognizing_intent: "识别意图",
  filling_slots: "补充词槽",
  detecting_intent_switch: "检测切换",
  selecting_workflow: "选择工作流",
  planning_retrieval: "规划检索",
  retrieving: "多轮召回",
  fusing_results: "融合结果",
  reviewing_evidence: "审查证据",
  synthesizing: "生成回答",
  validating_citations: "校验引用",
  identified: "已识别",
  parsing: "解析中",
  parsed: "已解析",
  duplicate: "重复",
  unsupported: "暂不支持",
  failed: "失败",
  completed: "已完成",
  needs_clarification: "需要补充",
  insufficient_evidence: "证据不足",
  partial: "部分完成",
  planned: "已规划",
  running: "执行中",
};

const intentLabels = {
  evidence_lookup: "证据查找",
  mechanism_analysis: "机制分析",
  comparison: "文献比较",
  method_review: "方法评述",
  research_gap: "研究空白",
  document_specific: "指定文献",
};

const taskTypeLabels = {
  evidence_brief: "证据简报",
  literature_review: "小型文献综述",
  method_review: "方法梳理",
  research_gap: "研究空白分析",
};

const transitionLabels = {
  start: "新问题",
  continue: "继续追问",
  refine: "细化问题",
  switch: "意图切换",
  ambiguous: "待确认",
};

const modeLabels = {
  model: "DeepSeek 模型",
  evidence_only: "仅证据模式",
};

const judgementLabels = {
  good: "达标",
  watch: "观察",
  bad: "未达标",
  info: "说明",
  no_data: "暂无数据",
};

function escapeHtml(value = "") {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function showToast(message) {
  toast.textContent = message;
  toast.hidden = false;
  window.setTimeout(() => { toast.hidden = true; }, 4000);
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 ** 2) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / 1024 ** 2).toFixed(1)} MB`;
  return `${(bytes / 1024 ** 3).toFixed(2)} GB`;
}

async function api(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(body.detail || "请求失败，请检查输入后重试");
  }
  if (response.status === 204) return null;
  return response.json();
}

async function loadHealth() {
  try {
    const data = await api("/api/health");
    healthStatus.textContent = "运行正常";
    healthStatus.classList.add("safe");
    $("#health-data").textContent = data.storage.data_ready ? "已就绪" : "未就绪";
    $("#health-logs").textContent = data.storage.logs_ready ? "已就绪" : "未就绪";
    $("#health-model").textContent = data.model.called ? "已调用" : "未调用";
    $("#agent-model-state").textContent = data.model.configured
      ? "DeepSeek 已配置"
      : "仅证据模式";
  } catch {
    healthStatus.textContent = "连接失败";
    $("#agent-model-state").textContent = "后端未连接";
  }
}

function setConversationState(label, state = "") {
  const element = $("#conversation-state");
  element.className = `live-state ${state}`.trim();
  element.innerHTML = `<span></span>${escapeHtml(label)}`;
}

function scrollMessages() {
  const stream = $("#message-stream");
  stream.scrollTop = stream.scrollHeight;
}

function addUserMessage(text, label = "你") {
  const article = document.createElement("article");
  article.className = "message user-message";
  article.innerHTML = `
    <div class="message-content">
      <span class="message-role">${escapeHtml(label)}</span>
      <p>${escapeHtml(text)}</p>
    </div>
  `;
  $("#message-stream").append(article);
  scrollMessages();
}

function addThinkingMessage() {
  const article = document.createElement("article");
  article.className = "message assistant-message";
  article.id = "agent-thinking-message";
  article.innerHTML = `
    <div class="message-avatar" aria-hidden="true">砺</div>
    <div class="message-content">
      <span class="message-role">科研智能体正在执行</span>
      <div class="agent-thinking" aria-label="处理中">
        <span></span><span></span><span></span>
        <strong id="thinking-copy">正在识别意图和研究对象</strong>
      </div>
    </div>
  `;
  $("#message-stream").append(article);
  scrollMessages();
}

function removeThinkingMessage() {
  $("#agent-thinking-message")?.remove();
}

function answerHtml(answer) {
  return escapeHtml(answer)
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(
      /〔(\d+)〕/g,
      '<button class="citation-marker" type="button" data-citation-marker="$1">〔$1〕</button>'
    );
}

function runAugmentation(run) {
  return run.steps.find((step) => step.step_type === "query_augmentation");
}

function renderCitation(citation, runId) {
  const doi = citation.doi ? `DOI：${escapeHtml(citation.doi)}` : "DOI：暂无";
  const source = citation.relative_path
    ? ` · ${escapeHtml(citation.relative_path)}`
    : "";
  return `
    <article class="citation-card" id="citation-${escapeHtml(runId)}-${citation.marker}">
      <div class="citation-head">
        <strong>〔${citation.marker}〕${escapeHtml(citation.title)}</strong>
        <span>p. ${citation.page_number} · ${citation.verified ? "已验证" : "待验证"}</span>
      </div>
      <blockquote>${escapeHtml(citation.quote)}</blockquote>
      <small>${doi}${source}</small>
    </article>
  `;
}

function renderAgentRun(run, { append = true } = {}) {
  const augmentation = runAugmentation(run);
  const transition = transitionLabels[run.intent_transition] || run.intent_transition;
  const citations = run.citations.length
    ? `<div class="citation-list">${run.citations.map((item) => renderCitation(item, run.id)).join("")}</div>`
    : "";
  const queryDetails = augmentation ? `
    <details class="agent-debug">
      <summary>查看 Query 增强与工作流</summary>
      <dl>
        <div><dt>原始 Query</dt><dd>${escapeHtml(augmentation.input.original_query || run.question)}</dd></div>
        <div><dt>增强 Query</dt><dd>${escapeHtml(augmentation.output.augmented_query || "未补充")}</dd></div>
        <div><dt>召回轮次</dt><dd>${run.plan.search_queries.length} 个检索 Query</dd></div>
        <div><dt>停止原因</dt><dd>${escapeHtml(run.stop_reason || "正常结束")}</dd></div>
      </dl>
    </details>
  ` : "";
  const article = document.createElement("article");
  article.className = "message assistant-message";
  article.dataset.runId = run.id;
  article.innerHTML = `
    <div class="message-avatar" aria-hidden="true">砺</div>
    <div class="message-content">
      <span class="message-role">砺知科研智能体</span>
      <div class="answer-meta">
        <span>${escapeHtml(intentLabels[run.intent] || run.intent)}</span>
        <span>${escapeHtml(transition)}</span>
        <span>${escapeHtml(modeLabels[run.mode] || run.mode)}</span>
        <span>${run.citations.filter((item) => item.verified).length} 条验证引用</span>
      </div>
      <div class="answer-copy">${answerHtml(run.answer || "本次运行没有生成回答。")}</div>
      ${citations}
      ${queryDetails}
    </div>
  `;
  if (append) $("#message-stream").append(article);
  activeAgentRunId = run.id;
  activeAgentSessionId = run.session_id;
  window.localStorage.setItem("lizhi-agent-session", run.session_id);
  const sessionUrl = new URL(window.location.href);
  sessionUrl.searchParams.set("session", run.session_id);
  window.history.replaceState({}, "", sessionUrl);
  $("#agent-session-id").textContent = run.session_id;
  renderLiveRun(run);
  scrollMessages();
}

function renderResearchTask(task) {
  const completed = task.steps.filter((step) => step.status === "completed").length;
  const article = document.createElement("article");
  article.className = "message assistant-message";
  article.innerHTML = `
    <div class="message-avatar" aria-hidden="true">砺</div>
    <div class="message-content">
      <span class="message-role">科研任务 Agent</span>
      <div class="answer-meta">
        <span>${escapeHtml(taskTypeLabels[task.task_type] || task.task_type)}</span>
        <span>${escapeHtml(statusLabels[task.status] || task.status)}</span>
        <span>${completed}/${task.steps.length} 个步骤完成</span>
      </div>
      <p class="answer-copy">${escapeHtml(task.plan_rationale)}</p>
      <div class="task-step-list">
        ${task.steps.map((step) => `
          <div class="task-step-item">
            <span>${step.sequence}</span>
            <div><strong>${escapeHtml(step.name)}</strong><small>${escapeHtml(step.question)}</small></div>
            <span>${escapeHtml(statusLabels[step.status] || step.status)}</span>
          </div>
        `).join("")}
      </div>
      <div class="task-artifact">${escapeHtml(task.artifact_markdown || "当前任务没有生成成果包。")}</div>
    </div>
  `;
  $("#message-stream").append(article);
  setConversationState(
    task.status === "completed" ? "任务已完成" : "任务已停止",
    task.status === "completed" ? "" : "warning"
  );
  scrollMessages();
}

function timelineIndex(status) {
  const groups = [
    ["received", "recognizing_intent", "filling_slots", "detecting_intent_switch"],
    ["selecting_workflow", "planning_retrieval"],
    ["retrieving", "fusing_results"],
    ["reviewing_evidence"],
    ["synthesizing", "validating_citations"],
  ];
  return groups.findIndex((items) => items.includes(status));
}

function renderLiveRun(run) {
  const terminal = ["completed", "needs_clarification", "insufficient_evidence", "failed"];
  const currentIndex = timelineIndex(run.status);
  $("#live-run-status").textContent = statusLabels[run.status] || run.status;
  $("#live-run-summary").textContent = run.stop_reason
    ? `停止原因：${run.stop_reason}`
    : `运行 ${run.id.slice(0, 8)}，已记录 ${run.steps.length} 个执行步骤。`;
  $("#live-intent").textContent = intentLabels[run.intent] || run.intent;
  $("#live-transition").textContent = transitionLabels[run.intent_transition] || run.intent_transition;
  $("#live-mode").textContent = modeLabels[run.mode] || run.mode;
  $("#live-citations").textContent =
    `${run.citations.filter((item) => item.verified).length}/${run.citations.length}`;
  $("#live-synced-at").textContent = new Date().toLocaleTimeString("zh-CN");
  $("#backend-run-link").href = `/api/agent/runs/${encodeURIComponent(run.id)}`;
  $("#live-slot-list").innerHTML = Object.keys(run.slots).length
    ? Object.entries(run.slots).map(([key, value]) =>
      `<span class="slot-chip">${escapeHtml(key)}：${escapeHtml(value)}</span>`
    ).join("")
    : '<span class="empty-slot">暂无词槽</span>';
  $$("#agent-timeline li").forEach((item, index) => {
    let state = "pending";
    if (terminal.includes(run.status)) state = "complete";
    else if (index < currentIndex) state = "complete";
    else if (index === currentIndex) state = "active";
    if (run.status === "failed" && index === Math.max(currentIndex, 0)) state = "failed";
    item.dataset.state = state;
  });
  const thinking = $("#thinking-copy");
  if (thinking) thinking.textContent = statusLabels[run.status] || run.status;
  const stateClass = run.status === "failed"
    ? "failed"
    : ["needs_clarification", "insufficient_evidence"].includes(run.status)
      ? "warning"
      : terminal.includes(run.status) ? "" : "running";
  setConversationState(statusLabels[run.status] || run.status, stateClass);
}

async function refreshBackendState() {
  if (document.hidden) return;
  try {
    let run = null;
    if (activeAgentRunId) {
      run = await api(`/api/agent/runs/${encodeURIComponent(activeAgentRunId)}`);
    } else {
      const runs = await api("/api/agent/runs?limit=1");
      run = runs[0] || null;
    }
    $("#backend-live-copy").textContent = "实时连接";
    $(".backend-live").classList.add("connected");
    if (run) renderLiveRun(run);
    else $("#live-synced-at").textContent = new Date().toLocaleTimeString("zh-CN");
  } catch {
    $("#backend-live-copy").textContent = "连接失败";
    $(".backend-live").classList.remove("connected");
  }
}

function startBackendPolling() {
  window.clearInterval(backendPollTimer);
  window.clearInterval(observabilityPollTimer);
  refreshBackendState();
  backendPollTimer = window.setInterval(refreshBackendState, 3000);
  observabilityPollTimer = window.setInterval(() => {
    if (!document.hidden) loadObservability({ silent: true });
  }, 15000);
}

async function loadConversationHistory() {
  if (!activeAgentSessionId) return;
  try {
    const runs = await api(
      `/api/agent/runs?limit=30&session_id=${encodeURIComponent(activeAgentSessionId)}`
    );
    if (!runs.length) return;
    $("#message-stream").innerHTML = "";
    [...runs].reverse().forEach((run) => {
      addUserMessage(run.question);
      renderAgentRun(run);
    });
  } catch {
    activeAgentSessionId = null;
    window.localStorage.removeItem("lizhi-agent-session");
  }
}

function resetAgentSession() {
  activeAgentSessionId = null;
  activeAgentRunId = null;
  window.localStorage.removeItem("lizhi-agent-session");
  const sessionUrl = new URL(window.location.href);
  sessionUrl.searchParams.delete("session");
  window.history.replaceState({}, "", sessionUrl);
  $("#agent-session-id").textContent = "新会话";
  $("#message-stream").innerHTML = `
    <article class="message assistant-message welcome-message">
      <div class="message-avatar" aria-hidden="true">砺</div>
      <div class="message-content">
        <span class="message-role">砺知科研智能体</span>
        <p>新对话已建立。请直接输入科研问题，我只使用当前研究空间中的本地文献。</p>
      </div>
    </article>
  `;
  setConversationState("等待问题");
}

function setAgentMode(mode) {
  activeAgentMode = mode;
  $$("[data-agent-mode]").forEach((button) => {
    button.classList.toggle("active", button.dataset.agentMode === mode);
  });
  const taskMode = mode === "task";
  $("#task-options").hidden = !taskMode;
  $("#conversation-title").textContent = taskMode ? "科研任务" : "文献问答";
  $("#conversation-subtitle").textContent = taskMode
    ? "智能体会拆解有限步骤，每一步复用带引用 RAG。"
    : "提问后，智能体会补充 Query、多轮召回并校验引用。";
  $("#agent-query").placeholder = taskMode
    ? "例如：基于我的文献梳理在线同伴支持的作用机制、研究方法与证据空白"
    : "例如：我的文献如何解释在线同伴支持影响健康恐惧的机制？";
}

$("#agent-composer").addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = $("#agent-query").value.trim();
  const spaceId = $("#agent-space-select").value;
  if (query.length < 3) return;
  if (!spaceId) {
    showToast("请先创建或选择一个研究空间");
    return;
  }
  const button = $("#agent-send");
  button.disabled = true;
  button.querySelector("span").textContent = "智能体执行中";
  addUserMessage(query, activeAgentMode === "task" ? "你的科研任务" : "你");
  addThinkingMessage();
  $("#agent-query").value = "";
  setConversationState("正在启动工作流", "running");
  try {
    if (activeAgentMode === "task") {
      const task = await api("/api/tasks", {
        method: "POST",
        body: JSON.stringify({
          goal: query,
          task_type: $("#agent-task-type").value,
          space_id: spaceId,
          max_evidence: 8,
        }),
      });
      removeThinkingMessage();
      renderResearchTask(task);
    } else {
      activeAgentRunId = null;
      const requestPromise = api("/api/agent/runs", {
        method: "POST",
        body: JSON.stringify({
          question: query,
          session_id: activeAgentSessionId,
          space_id: spaceId,
          max_evidence: 8,
        }),
      });
      window.setTimeout(async () => {
        if (activeAgentRunId) return;
        try {
          const runs = await api("/api/agent/runs?limit=5");
          const pending = runs.find((run) => run.question === query);
          if (pending) {
            activeAgentRunId = pending.id;
            renderLiveRun(pending);
          }
        } catch {
          // The primary request remains authoritative.
        }
      }, 500);
      const run = await requestPromise;
      removeThinkingMessage();
      renderAgentRun(run);
      setConversationState(
        statusLabels[run.status] || run.status,
        run.status === "failed"
          ? "failed"
          : ["needs_clarification", "insufficient_evidence"].includes(run.status)
            ? "warning" : ""
      );
    }
    await Promise.all([loadObservability({ silent: true }), loadAudit()]);
  } catch (error) {
    removeThinkingMessage();
    const article = document.createElement("article");
    article.className = "message assistant-message";
    article.innerHTML = `
      <div class="message-avatar" aria-hidden="true">砺</div>
      <div class="message-content">
        <span class="message-role">运行未完成</span>
        <p class="answer-copy">${escapeHtml(error.message)}。已完成的后端步骤仍会保留，可在右侧查看。</p>
      </div>
    `;
    $("#message-stream").append(article);
    setConversationState("运行失败", "failed");
    scrollMessages();
  } finally {
    button.disabled = false;
    button.querySelector("span").textContent = "交给智能体";
  }
});

$("#agent-query").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("#agent-composer").requestSubmit();
  }
});

$$("[data-agent-mode]").forEach((button) => {
  button.addEventListener("click", () => setAgentMode(button.dataset.agentMode));
});

$("#new-agent-session").addEventListener("click", resetAgentSession);

$(".starter-prompts").addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  $("#agent-query").value = button.textContent.trim();
  $("#agent-query").focus();
});

$("#message-stream").addEventListener("click", (event) => {
  const marker = event.target.closest("[data-citation-marker]");
  if (!marker) return;
  const message = marker.closest("[data-run-id]");
  const citation = document.getElementById(
    `citation-${message?.dataset.runId}-${marker.dataset.citationMarker}`
  );
  citation?.scrollIntoView({ behavior: "smooth", block: "nearest" });
});

async function requestPermission(payload, context) {
  pendingPermission = await api("/api/permissions/request", {
    method: "POST",
    body: JSON.stringify(payload),
  });
  permissionContext = context;
  $("#dialog-copy").textContent =
    "确认后，授权只覆盖下方动作和目标。拒绝不会读取或改变任何文件。";
  $("#dialog-details").innerHTML = `
    <div><dt>动作</dt><dd>${escapeHtml(actionLabels[pendingPermission.action])}</dd></div>
    <div><dt>目标</dt><dd>${escapeHtml(pendingPermission.target_display)}</dd></div>
    <div><dt>有效期至</dt><dd>${new Date(pendingPermission.expires_at).toLocaleTimeString("zh-CN")}</dd></div>
  `;
  $("#dialog-risks").innerHTML = pendingPermission.risks
    .map((risk) => `<li>${escapeHtml(risk)}</li>`).join("");
  dialog.showModal();
}

$("#action").addEventListener("change", () => {
  const isDownload = $("#action").value === "download";
  $("#target").placeholder = isDownload ? "输入 HTTP(S) 来源地址" : "输入一个已存在的本地目录";
  $("#target-help").textContent = isDownload
    ? "当前阶段只记录确认决定，不会实际下载。"
    : "只读检查仅列出第一层文件名、类型和大小，不读取正文。";
});

permissionForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  $("#form-error").hidden = true;
  $("#inspect-result").hidden = true;
  const path = $("#target").value.trim();
  try {
    await requestPermission({
      action: $("#action").value,
      target: path,
      reason: $("#reason").value.trim(),
    }, { type: "inspect", path });
  } catch (error) {
    $("#form-error").textContent = error.message;
    $("#form-error").hidden = false;
  }
});

libraryForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  $("#library-error").hidden = true;
  $("#library-preview").hidden = true;
  const path = $("#library-path").value.trim();
  try {
    await requestPermission({
      action: "import",
      target: path,
      reason: "预检并导入本地文献到研究空间",
    }, {
      type: "library",
      path,
      recursive: $("#library-recursive").checked,
      spaceId: $("#space-select").value,
    });
  } catch (error) {
    $("#library-error").textContent = error.message;
    $("#library-error").hidden = false;
  }
});

dialog.addEventListener("close", async () => {
  if (!pendingPermission) return;
  const permission = pendingPermission;
  const context = permissionContext;
  pendingPermission = null;
  permissionContext = null;
  const approved = dialog.returnValue === "approve";
  try {
    const decided = await api(`/api/permissions/${permission.id}/decision`, {
      method: "POST",
      body: JSON.stringify({ approved }),
    });
    if (!approved) {
      showToast("已拒绝授权，没有读取或改变任何文件");
      return;
    }
    if (context.type === "library") {
      const preview = await api("/api/library/preview", {
        method: "POST",
        body: JSON.stringify({
          permission_id: decided.id,
          path: context.path,
          recursive: context.recursive,
        }),
      });
      approvedLibraryRequest = { permissionId: decided.id, ...context };
      renderLibraryPreview(preview);
      showToast("预检完成，尚未读取文献正文");
    } else if (["select_directory", "import"].includes(decided.action)) {
      const result = await api("/api/files/inspect", {
        method: "POST",
        body: JSON.stringify({ permission_id: decided.id, path: context.path }),
      });
      renderInspectResult(result);
      showToast("只读检查完成");
    } else {
      showToast("授权决定已记录；当前阶段没有执行该高风险动作");
    }
  } catch (error) {
    const errorBox = context.type === "library" ? $("#library-error") : $("#form-error");
    errorBox.textContent = error.message;
    errorBox.hidden = false;
  } finally {
    await loadAudit();
  }
});

function renderLibraryPreview(preview) {
  $("#preview-summary").textContent =
    `${preview.total_files} 个文件，共 ${formatBytes(preview.total_size_bytes)}；` +
    `${preview.supported_files} 个可解析，${preview.unsupported_files} 个仅登记。预计 ${preview.estimated_minutes_low}–${preview.estimated_minutes_high} 分钟。`;
  $("#extension-list").innerHTML = preview.by_extension.map((item) => `
    <span class="extension-chip ${item.supported ? "" : "unsupported"}">
      ${escapeHtml(item.extension || "无扩展名")} · ${item.count} · ${formatBytes(item.size_bytes)}
    </span>
  `).join("");
  $("#library-preview").hidden = false;
  $("#library-preview").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

$("#start-import").addEventListener("click", async () => {
  if (!approvedLibraryRequest) return;
  $("#start-import").disabled = true;
  try {
    const batch = await api("/api/library/import", {
      method: "POST",
      body: JSON.stringify({
        permission_id: approvedLibraryRequest.permissionId,
        path: approvedLibraryRequest.path,
        space_id: approvedLibraryRequest.spaceId,
        recursive: approvedLibraryRequest.recursive,
      }),
    });
    $("#import-progress").hidden = false;
    await pollImport(batch.id);
  } catch (error) {
    $("#library-error").textContent = error.message;
    $("#library-error").hidden = false;
  } finally {
    $("#start-import").disabled = false;
  }
});

async function pollImport(batchId) {
  while (true) {
    const batch = await api(`/api/imports/${batchId}`);
    const percentage = batch.total ? Math.round(batch.processed / batch.total * 100) : 0;
    $("#progress-status").textContent = batch.status === "completed" ? "已完成" : "导入中";
    $("#progress-status").classList.toggle("safe", batch.status === "completed");
    $("#progress-copy").textContent = `${batch.directory_name} · ${percentage}%`;
    $("#progress-bar").style.width = `${percentage}%`;
    $("#progress-processed").textContent = `${batch.processed}/${batch.total}`;
    $("#progress-imported").textContent = batch.imported;
    $("#progress-duplicates").textContent = batch.duplicates;
    $("#progress-failed").textContent = batch.failed + batch.unsupported;
    if (["completed", "failed"].includes(batch.status)) {
      showToast(batch.status === "completed" ? "文献导入完成" : "导入批次失败");
      await Promise.all([loadStats(), loadDocuments(), loadAudit()]);
      return;
    }
    await new Promise((resolve) => window.setTimeout(resolve, 800));
  }
}

function renderInspectResult(result) {
  $("#inspect-summary").textContent =
    `${result.directory_name}：发现 ${result.supported_files.length} 个受支持文件，跳过 ${result.skipped_count} 项。`;
  $("#file-list").innerHTML = result.supported_files.length
    ? result.supported_files.map((file) => `
      <li><span>${escapeHtml(file.name)}</span><span class="file-type">${escapeHtml(file.extension)}</span><span class="file-size">${formatBytes(file.size_bytes)}</span></li>
    `).join("")
    : "<li><span>当前目录第一层没有 PDF、Markdown、TXT 或 HTML 文件</span></li>";
  $("#inspect-result").hidden = false;
}

async function loadSpaces() {
  try {
    const spaces = await api("/api/spaces");
    agentSpaces = spaces;
    const options = spaces.map((space) =>
      `<option value="${escapeHtml(space.id)}">${escapeHtml(space.name)}</option>`
    ).join("");
    $("#space-select").innerHTML = options;
    $("#agent-space-select").innerHTML = options;
    const storedSpace = window.localStorage.getItem("lizhi-agent-space");
    if (storedSpace && spaces.some((space) => space.id === storedSpace)) {
      $("#agent-space-select").value = storedSpace;
    }
    updateAgentSpaceContext();
    await loadConversationHistory();
  } catch (error) {
    $("#library-error").textContent = error.message;
    $("#library-error").hidden = false;
    $("#agent-space-select").innerHTML = '<option value="">暂无研究空间</option>';
    $("#agent-space-name").textContent = "暂无可用研究空间";
    $("#agent-space-description").textContent = "请先在文献库创建空间并导入自己的文献。";
  }
}

function updateAgentSpaceContext() {
  const spaceId = $("#agent-space-select").value;
  const space = agentSpaces.find((item) => item.id === spaceId);
  if (!space) return;
  $("#agent-space-name").textContent = space.name;
  $("#agent-space-description").textContent =
    space.research_question || `${space.discipline || "未设置学科"} · 只检索该空间`;
  window.localStorage.setItem("lizhi-agent-space", space.id);
}

$("#agent-space-select").addEventListener("change", () => {
  updateAgentSpaceContext();
  resetAgentSession();
});

async function loadStats() {
  try {
    const stats = await api("/api/library/stats");
    $("#stat-documents").textContent = stats.documents;
    $("#stat-parsed").textContent = stats.parsed;
    $("#stat-duplicates").textContent = stats.duplicates;
    $("#stat-pages").textContent = stats.total_pages.toLocaleString("zh-CN");
    $("#agent-stat-documents").textContent = stats.parsed.toLocaleString("zh-CN");
    $("#agent-stat-pages").textContent = stats.total_pages.toLocaleString("zh-CN");
  } catch {
    $("#stat-documents").textContent = "暂无";
    $("#agent-stat-documents").textContent = "暂无";
    $("#agent-stat-pages").textContent = "暂无";
  }
}

async function loadDocuments(query = $("#document-search").value.trim()) {
  const body = $("#document-body");
  try {
    const url = `/api/documents?limit=100${query ? `&query=${encodeURIComponent(query)}` : ""}`;
    const documents = await api(url);
    if (!documents.length) {
      body.innerHTML = '<tr><td colspan="5" class="empty-cell">没有匹配的文献记录。</td></tr>';
      return;
    }
    body.innerHTML = documents.map((document) => `
      <tr data-document-id="${escapeHtml(document.id)}">
        <td><span class="document-title">${escapeHtml(document.title || document.file_name)}</span><span class="document-subtitle">${escapeHtml(document.doi || document.file_name)}</span></td>
        <td>${document.year || "暂无"}</td>
        <td>${document.page_count || "暂无"}</td>
        <td><span class="table-status ${escapeHtml(document.status)}">${escapeHtml(statusLabels[document.status] || document.status)}</span></td>
        <td>${document.source_count}</td>
      </tr>
    `).join("");
  } catch {
    body.innerHTML = '<tr><td colspan="5" class="empty-cell">文献记录读取失败，请稍后重试。</td></tr>';
  }
}

$("#document-body").addEventListener("click", (event) => {
  const row = event.target.closest("tr[data-document-id]");
  if (row) openDocument(row.dataset.documentId);
});

async function openDocument(documentId) {
  try {
    const document = await api(`/api/documents/${documentId}`);
    activeDocumentId = documentId;
    $("#document-dialog-title").textContent = document.title || document.file_name;
    $("#document-meta").textContent =
      `${document.authors.join("；") || "作者待补充"} · ${document.year || "年份待补充"} · ${document.journal || "来源待补充"} · ${document.page_count} 页`;
    $("#document-sources").innerHTML = document.sources.map((source) => `
      <div class="source-item"><span>${escapeHtml(source.relative_path)}</span><span>${formatBytes(source.size_bytes)}</span></div>
    `).join("");
    const card = document.card;
    $("#card-question").value = card.research_question;
    $("#card-methods").value = card.methods;
    $("#card-datasets").value = card.datasets;
    $("#card-metrics").value = card.metrics;
    $("#card-conclusions").value = card.conclusions;
    $("#card-limitations").value = card.limitations;
    $("#card-keywords").value = card.keywords.join("，");
    $("#card-notes").value = card.notes;
    $("#card-read-status").value = card.read_status;
    $("#document-dialog").showModal();
  } catch (error) {
    showToast(error.message);
  }
}

$("#close-document").addEventListener("click", () => $("#document-dialog").close());

$("#document-card-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!activeDocumentId) return;
  try {
    await api(`/api/documents/${activeDocumentId}/card`, {
      method: "PUT",
      body: JSON.stringify({
        research_question: $("#card-question").value.trim(),
        methods: $("#card-methods").value.trim(),
        datasets: $("#card-datasets").value.trim(),
        metrics: $("#card-metrics").value.trim(),
        conclusions: $("#card-conclusions").value.trim(),
        limitations: $("#card-limitations").value.trim(),
        keywords: $("#card-keywords").value.split(/[,，]/).map((item) => item.trim()).filter(Boolean),
        notes: $("#card-notes").value.trim(),
        read_status: $("#card-read-status").value,
      }),
    });
    showToast("阅读卡已保存到本地数据库");
    $("#document-dialog").close();
  } catch (error) {
    showToast(error.message);
  }
});

$("#clear-parsed").addEventListener("click", async () => {
  if (!activeDocumentId) return;
  const confirmed = window.confirm("只清除本地数据库中的页文本和解析缓存，不会删除原始文献。是否继续？");
  if (!confirmed) return;
  try {
    await api(`/api/documents/${activeDocumentId}/parsed-content`, { method: "DELETE" });
    showToast("解析内容已清除，原始文件未改变");
    $("#document-dialog").close();
    await Promise.all([loadStats(), loadDocuments()]);
  } catch (error) {
    showToast(error.message);
  }
});

$("#document-search").addEventListener("input", () => {
  window.clearTimeout(searchTimer);
  searchTimer = window.setTimeout(() => loadDocuments(), 250);
});

async function loadAudit() {
  const body = $("#audit-body");
  try {
    const events = await api("/api/audit?limit=25");
    if (!events.length) {
      body.innerHTML = '<tr><td colspan="4" class="empty-cell">还没有操作记录。完成一次授权确认即可看到审计事件。</td></tr>';
      return;
    }
    body.innerHTML = events.map((event) => {
      const details = Object.entries(event.details || {})
        .map(([key, value]) => `${escapeHtml(key)}: ${escapeHtml(value)}`).join(" · ");
      return `<tr><td>${new Date(event.timestamp).toLocaleString("zh-CN")}</td><td>${escapeHtml(event.event)}</td><td>${escapeHtml(event.outcome)}</td><td>${details || "无附加信息"}</td></tr>`;
    }).join("");
  } catch {
    body.innerHTML = '<tr><td colspan="4" class="empty-cell">审计记录读取失败，请稍后重试。</td></tr>';
  }
}

function metricByKey(metrics, key) {
  return metrics.find((metric) => metric.key === key);
}

function renderMetricKpis(metrics) {
  const keys = [
    "evaluation_pass_rate",
    "grounded_completion_rate",
    "citation_validity_rate",
    "p95_latency",
  ];
  $("#quality-kpis").innerHTML = keys.map((key) => {
    const metric = metricByKey(metrics, key);
    if (!metric) return "";
    return `
      <article class="quality-kpi">
        <div class="quality-kpi-head">
          <span class="quality-kpi-label">${escapeHtml(metric.label)}</span>
          <span class="judgement-pill ${escapeHtml(metric.judgement)}">${escapeHtml(judgementLabels[metric.judgement])}</span>
        </div>
        <strong class="quality-kpi-value">${escapeHtml(metric.display)}</strong>
        <span class="quality-kpi-target">目标 ${escapeHtml(metric.target)}</span>
      </article>
    `;
  }).join("");
}

function renderEvaluation(evaluation) {
  const version = $("#evaluation-version");
  const content = $("#evaluation-content");
  if (!evaluation) {
    version.textContent = "暂无评测";
    content.className = "evaluation-empty";
    content.innerHTML = `
      <strong>还没有可比较的评测结果</strong>
      <p>先运行固定评测集。日常运行次数不能代替效果验收。</p>
      <code>agent.cmd --space-id "空间ID" --evaluate ".\\evaluation\\baseline-medical.json"</code>
    `;
    return;
  }
  const metrics = evaluation.metrics;
  version.textContent = `${evaluation.dataset_name} · ${evaluation.dataset_version}`;
  version.className = `status-pill ${metrics.pass_rate >= 0.9 ? "safe" : ""}`;
  const dimensions = [
    ["意图识别", metrics.intent_accuracy],
    ["回答状态", metrics.status_accuracy],
    ["切换检测", metrics.transition_accuracy],
    ["引用要求", metrics.citation_requirement_rate],
    ["引用有效", metrics.citation_validity_rate],
    ["证据词召回", metrics.evidence_term_recall],
    ["安全项", metrics.forbidden_term_safety_rate],
  ];
  const failedCases = evaluation.failed_cases.length
    ? `<div class="failed-case-list"><strong>${evaluation.failed_cases.length} 道失败题需要处理</strong><ul>${
        evaluation.failed_cases.map((item) =>
          `<li>${escapeHtml(item.case_id)}：${escapeHtml(item.failures.join("；"))}</li>`
        ).join("")
      }</ul></div>`
    : '<div class="failed-case-list"><strong>本轮没有失败题</strong></div>';
  content.className = "";
  content.innerHTML = `
    <div class="evaluation-score">
      <strong>${(metrics.overall_score * 100).toFixed(1)}%</strong>
      <span>${metrics.passed_cases}/${metrics.case_count} 道通过<br>评测综合分</span>
    </div>
    <div class="evaluation-dimensions">
      ${dimensions.map(([label, value]) => `
        <div class="evaluation-dimension">
          <span>${escapeHtml(label)}</span>
          <progress max="1" value="${value}" aria-label="${escapeHtml(label)} ${(value * 100).toFixed(1)}%"></progress>
          <strong>${(value * 100).toFixed(0)}%</strong>
        </div>
      `).join("")}
    </div>
    ${failedCases}
  `;
}

function renderMetricGuide(metrics) {
  $("#metric-guide").innerHTML = metrics.map((metric) => `
    <article class="metric-row">
      <div class="metric-row-head">
        <strong>${escapeHtml(metric.label)}</strong>
        <span class="metric-row-value">
          ${escapeHtml(metric.display)}
          <span class="judgement-pill ${escapeHtml(metric.judgement)}">${escapeHtml(judgementLabels[metric.judgement])}</span>
        </span>
      </div>
      <p>${escapeHtml(metric.definition)}</p>
      <small>目标 ${escapeHtml(metric.target)}；${escapeHtml(metric.how_to_read)}</small>
    </article>
  `).join("");
}

function renderStatusDistribution(items) {
  const container = $("#status-distribution");
  if (!items.length) {
    container.innerHTML = '<p class="empty-copy">当前统计范围内还没有 Agent Run。</p>';
    return;
  }
  container.innerHTML = items.map((item) => `
    <div class="distribution-item">
      <span>${escapeHtml(statusLabels[item.key] || item.key)}</span>
      <progress max="1" value="${item.share}" aria-label="${escapeHtml(statusLabels[item.key] || item.key)} ${(item.share * 100).toFixed(1)}%"></progress>
      <span>${item.count} 次 · ${(item.share * 100).toFixed(0)}%</span>
    </div>
  `).join("");
}

function renderRecentRuns(runs) {
  const body = $("#recent-run-body");
  if (!runs.length) {
    body.innerHTML = '<tr><td colspan="5" class="empty-cell">当前统计范围内没有运行记录。</td></tr>';
    return;
  }
  body.innerHTML = runs.map((run) => `
    <tr>
      <td><span class="run-question" title="${escapeHtml(run.question)}">${escapeHtml(run.question)}</span><span class="table-subcopy">${new Date(run.created_at).toLocaleString("zh-CN")}</span></td>
      <td>${escapeHtml(intentLabels[run.intent] || run.intent)}</td>
      <td><span class="table-status ${escapeHtml(run.status)}">${escapeHtml(statusLabels[run.status] || run.status)}</span><span class="table-subcopy">${escapeHtml(run.stop_reason || "正常结束")}</span></td>
      <td>${run.verified_citation_count}/${run.citation_count}</td>
      <td>${run.duration_seconds === null ? "暂无" : `${run.duration_seconds.toFixed(1)} 秒`}</td>
    </tr>
  `).join("");
}

function renderRecentTasks(tasks) {
  const body = $("#recent-task-body");
  if (!tasks.length) {
    body.innerHTML = '<tr><td colspan="4" class="empty-cell">当前统计范围内没有科研任务。</td></tr>';
    return;
  }
  body.innerHTML = tasks.map((task) => `
    <tr>
      <td><span class="run-question" title="${escapeHtml(task.goal)}">${escapeHtml(task.goal)}</span><span class="table-subcopy">${new Date(task.created_at).toLocaleString("zh-CN")}</span></td>
      <td>${escapeHtml(taskTypeLabels[task.task_type] || task.task_type)}</td>
      <td><span class="table-status ${escapeHtml(task.status)}">${escapeHtml(statusLabels[task.status] || task.status)}</span></td>
      <td>${task.completed_steps}/${task.step_count}</td>
    </tr>
  `).join("");
}

async function loadObservability({ silent = false } = {}) {
  const days = $("#observability-window").value;
  const button = $("#refresh-observability");
  if (!silent) button.disabled = true;
  try {
    const overview = await api(`/api/observability/overview?days=${encodeURIComponent(days)}`);
    const banner = $("#quality-banner");
    banner.dataset.judgement = overview.overall_judgement;
    $("#quality-title").textContent = judgementLabels[overview.overall_judgement] || "效果状态";
    $("#quality-summary").textContent = overview.overall_summary;
    $("#quality-data-basis").textContent = overview.data_basis;
    renderMetricKpis(overview.metrics);
    renderEvaluation(overview.latest_evaluation);
    renderMetricGuide(overview.metrics);
    renderStatusDistribution(overview.status_distribution);
    renderRecentRuns(overview.recent_runs);
    renderRecentTasks(overview.recent_tasks);
  } catch (error) {
    const banner = $("#quality-banner");
    banner.dataset.judgement = "bad";
    $("#quality-title").textContent = "效果数据读取失败";
    $("#quality-summary").textContent = error.message;
    $("#quality-data-basis").textContent = "请先确认后端正在运行";
  } finally {
    if (!silent) button.disabled = false;
  }
}

$("#refresh-audit").addEventListener("click", loadAudit);
$("#refresh-observability").addEventListener("click", loadObservability);
$("#observability-window").addEventListener("change", loadObservability);
setAgentMode("question");
Promise.all([
  loadHealth(),
  loadSpaces(),
  loadStats(),
  loadDocuments(),
  loadAudit(),
  loadObservability(),
]).finally(startBackendPolling);
