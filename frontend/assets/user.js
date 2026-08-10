const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];

let spaces = [];
let mode = "question";
let sessionId = window.localStorage.getItem("lizhi-session") || null;
let activeRunId = null;
let pendingPermission = null;
let approvedImport = null;
let pollTimer = null;
let browserPollTimer = null;
let activeBrowserSessionId = null;
let selectedDiscoveryCandidateId = null;
let sessions = [];
let selectingSessions = false;
const selectedSessionIds = new Set();
let evaluationConfig = null;
let evaluationAccessCode = window.sessionStorage.getItem("lizhi-evaluation-key") || "";
let evaluationParticipantId = window.localStorage.getItem("lizhi-evaluation-participant") || "";
let evaluationUnlockResolve = null;

function ensureEvaluationParticipant() {
  if (!evaluationParticipantId) {
    evaluationParticipantId = window.crypto?.randomUUID?.()
      || `tester_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
    window.localStorage.setItem("lizhi-evaluation-participant", evaluationParticipantId);
  }
  return evaluationParticipantId;
}

function sessionStorageKey() {
  return evaluationConfig?.evaluation_mode
    ? "lizhi-evaluation-session"
    : "lizhi-session";
}

const labels = {
  completed: "已完成", failed: "运行失败", needs_clarification: "需要补充信息",
  insufficient_evidence: "本地证据不足", received: "已接收问题",
  recognizing_intent: "正在识别意图", filling_slots: "正在补充词槽",
  detecting_intent_switch: "正在检测意图切换", selecting_workflow: "正在选择工作流",
  resolving_memory: "正在恢复研究记忆", routing_team: "正在调度研究团队",
  locating_documents: "正在定位候选文献", deep_reading: "正在逐页精读",
  analyzing: "正在分析文献",
  planning_retrieval: "正在规划检索", retrieving: "正在多轮召回",
  fusing_results: "正在融合结果", reviewing_evidence: "正在审查证据",
  synthesizing: "正在生成回答", validating_citations: "正在校验引用",
  evidence_lookup: "证据查找", mechanism_analysis: "机制分析", comparison: "比较分析",
  method_review: "方法梳理", research_gap: "研究空白", document_specific: "指定文献",
  start: "新意图", continue: "延续", refine: "细化", switch: "已切换", ambiguous: "待确认",
  evidence_only: "仅本地证据", model: "模型生成",
};

function esc(value = "") {
  return String(value).replace(/[&<>"']/g, (char) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#039;",
  }[char]));
}

async function api(url, options = {}) {
  const evaluationHeaders = evaluationConfig?.evaluation_mode
    ? {
        "X-Evaluation-Key": evaluationAccessCode,
        "X-Evaluation-Participant": ensureEvaluationParticipant(),
      }
    : {};
  const response = await fetch(url, {
    ...options,
    headers: {
      "Content-Type": "application/json",
      ...evaluationHeaders,
      ...(options.headers || {}),
    },
  });
  if (response.status === 204) return null;
  const type = response.headers.get("content-type") || "";
  const body = type.includes("application/json") ? await response.json() : null;
  if (!response.ok) {
    throw new Error(body?.detail || `请求失败（HTTP ${response.status}）`);
  }
  return body;
}

async function verifyEvaluationAccess(code) {
  const response = await fetch("/api/evaluation/access", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      access_code: code,
      participant_id: ensureEvaluationParticipant(),
    }),
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(body.detail || "无法验证评测访问码。");
  }
  return body;
}

async function initializeEvaluationMode() {
  const response = await fetch("/api/evaluation/config");
  evaluationConfig = await response.json();
  if (!evaluationConfig.evaluation_mode) return;

  document.body.classList.add("evaluation-mode");
  $("#evaluation-badge").hidden = false;
  $("#admin-link").hidden = true;
  mode = "question";
  sessionId = window.localStorage.getItem(sessionStorageKey()) || null;

  if (evaluationConfig.evaluation_profile === "personal_local") {
    document.body.classList.add("personal-evaluation");
    $("#evaluation-badge").textContent = "个人本地评测";
    $("#export-feedback").hidden = !evaluationConfig.feedback_export_enabled;
    ensureEvaluationParticipant();
    return;
  }

  $("#evaluation-badge").textContent = "局域网评测";
  if (evaluationAccessCode) {
    try {
      await verifyEvaluationAccess(evaluationAccessCode);
      return;
    } catch {
      evaluationAccessCode = "";
      window.sessionStorage.removeItem("lizhi-evaluation-key");
    }
  }

  $("#evaluation-access-dialog").showModal();
  await new Promise((resolve) => {
    evaluationUnlockResolve = resolve;
  });
}

function toast(message) {
  const node = $("#toast");
  node.textContent = message;
  node.classList.add("show");
  window.setTimeout(() => node.classList.remove("show"), 2600);
}

function setService(ok, text) {
  $("#service-state").classList.toggle("ok", ok);
  $("#service-state").lastChild.textContent = text;
}

function switchView(name) {
  if (
    evaluationConfig?.evaluation_mode
    && !evaluationConfig.local_library_enabled
    && name === "library"
  ) {
    toast("小范围评测模式不开放服务端本地目录操作。");
    name = "chat";
  }
  $$(".view").forEach((view) => view.classList.toggle("active", view.id === `view-${name}`));
  $$(".nav-item").forEach((item) => item.classList.toggle("active", item.dataset.view === name));
  if (name === "database") loadDatabase();
  if (name === "discovery") loadBrowserSessions();
}

$$(".nav-item").forEach((item) => item.addEventListener("click", () => switchView(item.dataset.view)));

async function loadSpaces() {
  const loadedSpaces = await api("/api/spaces");
  spaces = evaluationConfig?.evaluation_profile === "personal_local"
    ? loadedSpaces.filter((space) => !(
        space.name === "默认研究空间"
        && !space.discipline
        && !space.research_question
      ))
    : loadedSpaces;
  const select = $("#space-select");
  select.innerHTML = spaces.length
    ? spaces.map((space) => `<option value="${esc(space.id)}">${esc(space.name)}</option>`).join("")
    : '<option value="">暂无研究空间</option>';
  const saved = window.localStorage.getItem("lizhi-space");
  if (saved && spaces.some((space) => space.id === saved)) select.value = saved;
  const requiresSetup = (
    evaluationConfig?.evaluation_profile === "personal_local"
    && spaces.length === 0
  );
  $("#personal-space-setup").hidden = !requiresSetup;
  $("#new-space-name").required = requiresSetup;
  $("#library-step-number").textContent = requiresSetup ? "2" : "1";
  $("#preview-step-number").textContent = requiresSetup ? "3" : "2";
  $("#preview-button").textContent = requiresSetup
    ? "创建空间、授权并预览"
    : "授权并预览";
  updateSpace();
  if (requiresSetup) switchView("library");
}

function updateSpace() {
  const current = spaces.find((space) => space.id === $("#space-select").value);
  $("#space-description").textContent = current
    ? current.research_question || current.discipline || "只检索此空间中的文献"
    : "请先导入文献";
  if (current) window.localStorage.setItem("lizhi-space", current.id);
}

$("#space-select").addEventListener("change", () => {
  updateSpace();
  resetSession();
});

function addUserMessage(text) {
  $("#messages").insertAdjacentHTML("beforeend", `
    <article class="message user"><div><small>你</small><p>${esc(text)}</p></div></article>
  `);
  scrollMessages();
}

function addThinking() {
  $("#messages").insertAdjacentHTML("beforeend", `
    <article class="message assistant" id="thinking"><span class="avatar">砺</span>
      <div><small>砺知科研智能体</small><p class="thinking">正在理解问题并检索本地文献…</p></div>
    </article>
  `);
  scrollMessages();
}

function scrollMessages() {
  const node = $("#messages");
  node.scrollTop = node.scrollHeight;
}

function answerHtml(answer = "") {
  return esc(answer)
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/〔(\d+)〕/g, '<span class="citation-ref">〔$1〕</span>');
}

function renderRun(run, { restore = false } = {}) {
  $("#thinking")?.remove();
  const citations = run.citations.length ? `
    <div class="citations">${run.citations.map((item) => `
      <article class="citation">
        <strong>〔${item.marker}〕${esc(item.title)}</strong>
        <span>p. ${item.page_number} · ${item.verified ? "已验证" : "待验证"}</span>
        <blockquote>${esc(item.quote)}</blockquote>
      </article>`).join("")}</div>` : "";
  const augment = run.steps.find((step) => step.step_type === "query_augmentation");
  const queryTrace = augment ? `
    <details>
      <summary>查看 Query 增强与停止原因</summary>
      <p>${esc(augment.output.augmented_query || "未增强")}</p>
      <small>${esc(run.stop_reason || "正常完成")}</small>
    </details>` : "";
  $("#messages").insertAdjacentHTML("beforeend", `
    <article class="message assistant"><span class="avatar">砺</span><div>
      <small>砺知科研智能体</small>
      <div class="answer-meta"><span>${esc(labels[run.intent] || run.intent)}</span><span>${esc(labels[run.mode] || run.mode)}</span><span>${run.citations.filter((x) => x.verified).length} 条验证引用</span></div>
      <div class="answer-copy">${answerHtml(run.answer || "本次没有生成回答。")}</div>
      ${citations}${queryTrace}
    </div></article>
  `);
  activeRunId = run.id;
  sessionId = run.session_id;
  window.localStorage.setItem(sessionStorageKey(), sessionId);
  $("#conversation-title").textContent = run.question.slice(0, 34);
  renderLive(run);
  scrollMessages();
  if (!restore) loadSessions();
}

function renderLive(run) {
  const terminal = ["completed", "failed", "needs_clarification", "insufficient_evidence"];
  const activeAgent = {
    received: "research_coordinator", recognizing_intent: "research_coordinator",
    detecting_intent_switch: "research_coordinator", routing_team: "research_coordinator",
    resolving_memory: "research_coordinator", filling_slots: "research_coordinator",
    selecting_workflow: "research_coordinator", planning_retrieval: "research_coordinator",
    locating_documents: "literature_researcher", retrieving: "literature_researcher",
    fusing_results: "literature_researcher", deep_reading: "literature_researcher",
    reviewing_evidence: "literature_researcher", analyzing: "research_analyst",
    synthesizing: "research_analyst", validating_citations: "research_analyst",
  }[run.status];
  const route = run.steps.find((step) => step.step_type === "team_routing");
  const roleAliases = {
    coordinator: "research_coordinator",
    memory: "research_coordinator",
    literature_scout: "literature_researcher",
    document_reader: "literature_researcher",
    citation_verifier: "research_analyst",
  };
  const roles = [...new Set(
    (route?.output?.roles || []).map((role) => roleAliases[role] || role)
  )];
  $("#run-status").textContent = labels[run.status] || run.status;
  $("#run-summary").textContent = run.stop_reason ? `停止原因：${run.stop_reason}` : `工作流：${run.plan.workflow}`;
  $("#run-intent").textContent = labels[run.intent] || run.intent;
  $("#run-transition").textContent = labels[run.intent_transition] || run.intent_transition;
  $("#run-mode").textContent = labels[run.mode] || run.mode;
  $("#run-citations").textContent = run.citations.filter((item) => item.verified).length;
  $("#live-state").textContent = terminal.includes(run.status) ? "已同步" : "执行中";
  $("#live-state").classList.toggle("running", !terminal.includes(run.status));
  $$("#timeline li").forEach((item) => {
    const agent = item.dataset.agent;
    let state = "pending";
    const ordered = ["research_coordinator", "literature_researcher", "research_analyst"];
    if (terminal.includes(run.status)) {
      state = roles.includes(agent) ? "complete" : "skipped";
      if (run.status === "failed" && agent === activeAgent) state = "failed";
    } else if (agent === activeAgent) {
      state = "active";
    } else if (activeAgent && ordered.indexOf(agent) < ordered.indexOf(activeAgent)) {
      state = roles.includes(agent) ? "complete" : "skipped";
    }
    item.dataset.state = state;
  });
  const slotEntries = Object.entries(run.slots || {}).filter(([, value]) => value);
  $("#slot-list").innerHTML = slotEntries.length
    ? slotEntries.map(([key, value]) => `<span>${esc(key)} · ${esc(value)}</span>`).join("")
    : "<span>暂无</span>";
  const memoryStep = run.steps.find((step) => step.step_type === "memory_resolution");
  const memoryUsed = memoryStep?.output?.memory_used || [];
  $("#memory-topic").textContent = run.slots?.topic || memoryStep?.output?.current_topic || "尚未形成研究主题";
  $("#memory-context").textContent = memoryUsed.length
    ? `本轮使用：${memoryUsed.join("、")}`
    : "本轮为新主题，完成后会保存研究目标、实体和关键文献。";
  const feedbackReady = (
    evaluationConfig?.evaluation_mode
    && terminal.includes(run.status)
  );
  $("#feedback-invite").hidden = !feedbackReady;
  if (feedbackReady) {
    $("#open-feedback").hidden = false;
    $("#export-feedback").hidden = !evaluationConfig.feedback_export_enabled;
  }
}

function renderMemory(memory = {}) {
  const listText = (values) => (values || []).length
    ? values.join("、")
    : "暂无";
  $("#memory-goal").textContent = memory.research_goal || "尚未形成";
  $("#memory-full-topic").textContent = memory.current_topic || "尚未形成";
  $("#memory-entities").textContent = listText(memory.entities);
  $("#memory-constraints").textContent = listText(memory.constraints);
  $("#memory-preferences").textContent = listText(memory.preferences);
  const questions = memory.recent_questions || [];
  $("#memory-questions").innerHTML = questions.length
    ? questions.map((question) => `<li>${esc(question)}</li>`).join("")
    : "<li>暂无</li>";
  $("#memory-documents").textContent = `${(memory.key_document_ids || []).length} 篇`;
}

async function refreshSessionMemory() {
  if (!sessionId) return;
  const detail = await api(`/api/agent/sessions/${encodeURIComponent(sessionId)}`);
  renderMemory(detail.memory);
}

function sessionItem(session) {
  const active = session.id === sessionId ? " active" : "";
  const selected = selectedSessionIds.has(session.id) ? " selected" : "";
  const date = new Date(session.updated_at).toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" });
  return `<button class="session-item${active}${selected}" type="button" data-session="${esc(session.id)}" aria-pressed="${selectedSessionIds.has(session.id)}">
    <span class="session-check" aria-hidden="true">✓</span>
    <strong>${esc(session.title)}</strong>
    <span>${date} · ${Math.ceil(session.message_count / 2)} 轮</span>
  </button>`;
}

function updateSessionSelectionUi() {
  $("#session-list").classList.toggle("selecting", selectingSessions);
  $("#history-bulk").hidden = !selectingSessions;
  $("#select-sessions").textContent = selectingSessions ? "选择中" : "选择";
  $("#selected-session-count").textContent = `已选择 ${selectedSessionIds.size} 项`;
  $("#delete-sessions").disabled = selectedSessionIds.size === 0;
}

function setSessionSelection(enabled) {
  selectingSessions = enabled;
  if (!enabled) selectedSessionIds.clear();
  $("#session-list").innerHTML = sessions.length
    ? sessions.map(sessionItem).join("")
    : "<p>还没有历史对话</p>";
  updateSessionSelectionUi();
}

async function loadSessions() {
  const spaceId = $("#space-select").value;
  if (!spaceId) return;
  try {
    sessions = await api(`/api/agent/sessions?limit=30&space_id=${encodeURIComponent(spaceId)}`);
    [...selectedSessionIds].forEach((id) => {
      if (!sessions.some((session) => session.id === id)) selectedSessionIds.delete(id);
    });
    $("#session-list").innerHTML = sessions.length
      ? sessions.map(sessionItem).join("")
      : "<p>还没有历史对话</p>";
    updateSessionSelectionUi();
  } catch (error) {
    $("#session-list").innerHTML = `<p>${esc(error.message)}</p>`;
  }
}

async function openSession(id) {
  try {
    const detail = await api(`/api/agent/sessions/${encodeURIComponent(id)}`);
    sessionId = id;
    window.localStorage.setItem(sessionStorageKey(), id);
    $("#messages").innerHTML = "";
    detail.runs.forEach((run) => {
      addUserMessage(run.question);
      renderRun(run, { restore: true });
    });
    $("#conversation-title").textContent = detail.session.title;
    $("#memory-topic").textContent = detail.memory.current_topic || "尚未形成研究主题";
    const entities = detail.memory.entities || [];
    $("#memory-context").textContent = entities.length
      ? `记住的研究实体：${entities.slice(-6).join("、")}`
      : "该会话还没有形成稳定的研究实体。";
    renderMemory(detail.memory);
    await loadSessions();
    switchView("chat");
  } catch (error) {
    toast(error.message);
  }
}

$("#session-list").addEventListener("click", (event) => {
  const item = event.target.closest("[data-session]");
  if (!item) return;
  if (selectingSessions) {
    const id = item.dataset.session;
    if (selectedSessionIds.has(id)) selectedSessionIds.delete(id);
    else selectedSessionIds.add(id);
    item.classList.toggle("selected", selectedSessionIds.has(id));
    item.setAttribute("aria-pressed", String(selectedSessionIds.has(id)));
    updateSessionSelectionUi();
    return;
  }
  openSession(item.dataset.session);
});
$("#refresh-sessions").addEventListener("click", loadSessions);
$("#select-sessions").addEventListener("click", () => {
  setSessionSelection(!selectingSessions);
});
$("#cancel-session-selection").addEventListener("click", () => {
  setSessionSelection(false);
});
$("#delete-sessions").addEventListener("click", async () => {
  const ids = [...selectedSessionIds];
  if (!ids.length) return;
  if (!window.confirm(`确定从历史列表删除选中的 ${ids.length} 个聊天吗？删除后不会影响文献数据库，管理员仍可从 SQLite 恢复。`)) return;
  try {
    const result = await api("/api/agent/sessions/archive", {
      method: "POST",
      body: JSON.stringify({ session_ids: ids }),
    });
    const deletedActive = sessionId
      && ids.includes(sessionId)
      && !result.skipped_active.includes(sessionId);
    setSessionSelection(false);
    if (deletedActive) resetSession();
    else await loadSessions();
    const skipped = result.skipped_active.length
      ? `，${result.skipped_active.length} 个执行中的聊天未删除`
      : "";
    toast(`已删除 ${result.archived} 个聊天${skipped}`);
  } catch (error) {
    toast(error.message);
  }
});

async function pollActiveRun() {
  try {
    if (activeRunId) {
      renderLive(await api(`/api/agent/runs/${activeRunId}`));
      return;
    }
    const query = $("#messages .message.user:last-child p")?.textContent;
    if (!query) return;
    const runs = await api("/api/agent/runs?limit=8");
    const candidate = runs.find((run) => run.question === query);
    if (candidate) {
      activeRunId = candidate.id;
      renderLive(candidate);
    }
  } catch {
    // The main request reports user-visible errors.
  }
}

async function waitForRun(runId, maxWaitMs = 300000) {
  const terminal = new Set(["completed", "failed", "needs_clarification", "insufficient_evidence"]);
  const startedAt = Date.now();
  while (Date.now() - startedAt < maxWaitMs) {
    const run = await api(`/api/agent/runs/${runId}`);
    renderLive(run);
    if (terminal.has(run.status)) return run;
    await new Promise((resolve) => window.setTimeout(resolve, 800));
  }
  throw new Error("智能体仍在后台执行，请稍后从历史对话重新打开结果。");
}

function startPolling() {
  window.clearInterval(pollTimer);
  pollTimer = window.setInterval(pollActiveRun, 900);
}

$("#chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const question = $("#query").value.trim();
  const spaceId = $("#space-select").value;
  if (question.length < 3) return;
  if (!spaceId) return toast("请先选择一个研究空间");
  addUserMessage(question);
  addThinking();
  $("#query").value = "";
  $("#send").disabled = true;
  activeRunId = null;
  $("#live-state").classList.add("running");
  $("#live-state").textContent = "执行中";
  try {
    if (mode === "task") {
      const task = await api("/api/tasks", {
        method: "POST",
        body: JSON.stringify({ goal: question, task_type: $("#task-type").value, space_id: spaceId, max_evidence: 8 }),
      });
      $("#thinking")?.remove();
      $("#messages").insertAdjacentHTML("beforeend", `
        <article class="message assistant"><span class="avatar">砺</span><div><small>科研任务 Agent</small>
          <div class="answer-meta"><span>${esc(task.task_type)}</span><span>${esc(task.status)}</span></div>
          <div class="answer-copy">${esc(task.artifact_markdown || task.plan_rationale)}</div></div></article>`);
      scrollMessages();
    } else {
      const started = await api("/api/agent/runs/async", {
        method: "POST",
        body: JSON.stringify({ question, session_id: sessionId, space_id: spaceId, max_evidence: 8 }),
      });
      activeRunId = started.id;
      sessionId = started.session_id;
      window.localStorage.setItem(sessionStorageKey(), sessionId);
      renderLive(started);
      await loadSessions();
      const run = await waitForRun(started.id);
      renderRun(run);
      await refreshSessionMemory();
    }
  } catch (error) {
    $("#thinking")?.remove();
    $("#messages").insertAdjacentHTML("beforeend", `
      <article class="message assistant"><span class="avatar">!</span><div><small>运行未完成</small><p>${esc(error.message)}</p></div></article>`);
    $("#run-status").textContent = "运行失败";
    $("#run-summary").textContent = error.message;
    scrollMessages();
  } finally {
    $("#send").disabled = false;
    $("#live-state").classList.remove("running");
  }
});

$("#query").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    $("#chat-form").requestSubmit();
  }
});

$$("[data-mode]").forEach((button) => button.addEventListener("click", () => {
  mode = button.dataset.mode;
  $$("[data-mode]").forEach((item) => item.classList.toggle("active", item === button));
  $("#task-options").hidden = mode !== "task";
  $("#query").placeholder = mode === "task" ? "描述需要智能体执行的科研任务…" : "输入你的科研问题…";
}));

$(".prompts").addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (button) { $("#query").value = button.textContent.trim(); $("#query").focus(); }
});

function resetSession() {
  sessionId = null;
  activeRunId = null;
  window.localStorage.removeItem(sessionStorageKey());
  $("#messages").innerHTML = `
    <article class="message assistant welcome"><span class="avatar">砺</span><div><small>砺知科研智能体</small>
      <p>新对话已建立。直接提出问题，我只使用当前研究空间中的本地文献。</p></div></article>`;
  $("#run-status").textContent = "等待问题";
  $("#run-summary").textContent = "提交后，这里会显示后端的实时执行过程。";
  $("#conversation-title").textContent = "和你的科研文献对话";
  $("#memory-topic").textContent = "等待新的研究问题";
  $("#memory-context").textContent = evaluationConfig?.evaluation_mode
    ? "评测会话之间相互隔离，新对话不会继承其他测试者的研究记忆。"
    : "新对话会继承当前研究空间中已确认的长期研究记忆。";
  $("#feedback-invite").hidden = true;
  renderMemory();
  $$("#timeline li").forEach((item) => { item.dataset.state = "pending"; });
  loadSessions();
}

$("#new-session").addEventListener("click", () => { resetSession(); switchView("chat"); });

async function loadDatabase() {
  try {
    const spaceId = $("#space-select").value;
    const [stats, documents, taxonomy] = await Promise.all([
      api("/api/library/stats"),
      api(`/api/documents?limit=150&query=${encodeURIComponent($("#document-search").value.trim())}`),
      spaceId
        ? api(`/api/classification/tree?space_id=${encodeURIComponent(spaceId)}`).catch(() => null)
        : Promise.resolve(null),
    ]);
    $("#db-documents").textContent = stats.documents;
    $("#db-pages").textContent = stats.total_pages.toLocaleString("zh-CN");
    $("#db-failed").textContent = stats.failed;
    renderDocuments(documents);
    renderTaxonomy(taxonomy);
  } catch (error) {
    $("#document-list").innerHTML = `<p class="empty">${esc(error.message)}</p>`;
  }
}

function renderDocuments(documents, classified = false) {
  $("#document-list").innerHTML = documents.length
    ? documents.map((doc) => `<button class="document-item" data-document="${esc(doc.id)}" type="button">
        <strong>${esc(doc.title || doc.file_name)}</strong>
        <span>${esc(doc.doi || "无 DOI")} · ${doc.year || "年份未知"}${
          classified
            ? ` · ${esc(doc.language || "unknown")} · 置信度 ${Math.round(doc.confidence * 100)}%`
            : ` · ${doc.page_count} 页 · ${esc(doc.status)}`
        }</span>
      </button>`).join("")
    : '<p class="empty">没有匹配文献。</p>';
}

function taxonomyBranch(node) {
  const children = node.children?.length
    ? `<div class="taxonomy-children">${node.children.map(taxonomyBranch).join("")}</div>`
    : "";
  return `<div class="taxonomy-node level-${node.level}">
    <button type="button" data-taxonomy-code="${esc(node.code)}">
      <span>${esc(node.name_zh)}</span><small>${node.document_count}</small>
    </button>${children}
  </div>`;
}

function renderTaxonomy(taxonomy) {
  $("#taxonomy-tree").innerHTML = taxonomy?.nodes?.length
    ? taxonomy.nodes.map(taxonomyBranch).join("")
    : '<p class="empty">尚未生成分类数据。</p>';
}

$("#taxonomy-tree").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-taxonomy-code]");
  if (!button) return;
  const spaceId = $("#space-select").value;
  try {
    const documents = await api(
      `/api/classification/nodes/${encodeURIComponent(button.dataset.taxonomyCode)}/documents?space_id=${encodeURIComponent(spaceId)}`
    );
    $$("[data-taxonomy-code]").forEach((item) => item.classList.toggle("active", item === button));
    renderDocuments(documents, true);
  } catch (error) {
    toast(error.message);
  }
});

$("#taxonomy-clear").addEventListener("click", () => {
  $("#document-search").value = "";
  loadDatabase();
});

$("#document-list").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-document]");
  if (!button) return;
  try {
    const spaceId = $("#space-select").value;
    const [doc, classification] = await Promise.all([
      api(`/api/documents/${button.dataset.document}`),
      api(`/api/documents/${button.dataset.document}/classification?space_id=${encodeURIComponent(spaceId)}`).catch(() => null),
    ]);
    $("#document-detail").innerHTML = `
      <span class="eyebrow">文献详情</span><h2>${esc(doc.title || doc.file_name)}</h2>
      ${classification ? `<div class="classification-path">
        <strong>${classification.path_zh.map(esc).join(" › ")}</strong>
        <span>${classification.path_en.map(esc).join(" › ")}</span>
        <small>分类置信度 ${Math.round(classification.confidence * 100)}%${classification.reviewed ? " · 已人工复核" : " · 待人工复核"}</small>
      </div>` : ""}
      <p>${esc(doc.abstract || "暂无摘要")}</p>
      <ul class="detail-list">
        <li><strong>DOI</strong><br>${esc(doc.doi || "暂无")}</li>
        <li><strong>作者</strong><br>${esc(doc.authors.join("；") || "暂无")}</li>
        <li><strong>解析</strong><br>${esc(doc.status)} · ${doc.page_count} 页 · ${doc.text_char_count.toLocaleString("zh-CN")} 字符</li>
        <li><strong>来源文件</strong><br>${doc.sources.map((s) => esc(s.relative_path)).join("<br>") || "暂无"}</li>
      </ul>`;
  } catch (error) { toast(error.message); }
});

$("#document-search-button").addEventListener("click", loadDatabase);
$("#document-search").addEventListener("keydown", (event) => {
  if (event.key === "Enter") loadDatabase();
});

function renderCandidates(candidates) {
  $("#candidate-list").innerHTML = candidates.length
    ? candidates.map((candidate) => `
      <article class="candidate-item">
        <div><strong>${esc(candidate.title)}</strong>
          <p>${esc(candidate.authors.join("；") || "作者未知")} · ${candidate.year || "年份未知"} · ${esc(candidate.venue || candidate.source)}</p>
          <small>${esc(candidate.doi || "无 DOI")} · ${esc(candidate.access_route)}</small>
        </div>
        <button type="button" data-open-candidate="${esc(candidate.id)}">用本人账号打开</button>
      </article>`).join("")
    : '<p class="empty">没有找到候选文献，请尝试完整题名或 DOI。</p>';
}

$("#discovery-search-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const query = $("#discovery-query").value.trim();
  const source = $("#discovery-source").value;
  $("#discovery-message").textContent = "正在查询公开书目元数据…";
  try {
    const result = await api("/api/discovery/search", {
      method: "POST",
      body: JSON.stringify({ query, sources: [source], limit: 12, require_open_access: false }),
    });
    renderCandidates(result.candidates);
    $("#discovery-message").textContent = result.warnings.join("；") || `找到 ${result.candidates.length} 条候选`;
  } catch (error) {
    $("#discovery-message").textContent = error.message;
  }
});

$("#candidate-list").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-open-candidate]");
  if (!button) return;
  if (!$("#account-rights-confirmed").checked) {
    return toast("请先确认使用本人账号或本人机构订阅权限");
  }
  button.disabled = true;
  selectedDiscoveryCandidateId = button.dataset.openCandidate;
  try {
    const session = await api("/api/discovery/browser-sessions", {
      method: "POST",
      body: JSON.stringify({
        candidate_id: selectedDiscoveryCandidateId,
        account_rights_confirmed: true,
      }),
    });
    activeBrowserSessionId = session.id;
    renderBrowserSession(session);
    pollBrowserSession();
    toast("已打开专用浏览器，请在浏览器中完成登录和下载");
  } catch (error) {
    toast(error.message);
  } finally {
    button.disabled = false;
  }
});

function browserStatusText(status) {
  return ({
    starting: "正在启动浏览器",
    awaiting_user: "等待你登录或点击下载",
    download_detected: "已检测到下载",
    closed: "浏览器已关闭",
    failed: "浏览器会话失败",
  })[status] || status;
}

function renderBrowserSession(session) {
  const latest = session.downloads.at(-1);
  $("#browser-session").innerHTML = `
    <div class="session-status"><span class="session-dot ${esc(session.status)}"></span><div>
      <strong>${esc(browserStatusText(session.status))}</strong><small>${esc(session.site_name)} · 专用登录状态会保留</small>
    </div></div>
    <p class="session-url">${esc(session.current_url)}</p>
    <ol>${session.instructions.map((item) => `<li>${esc(item)}</li>`).join("")}</ol>
    ${session.error ? `<p class="browser-error">${esc(session.error)}</p>` : ""}
    ${latest ? `<div class="download-detected"><strong>已捕获 PDF</strong><span>${esc(latest.file_name)} · ${(latest.size_bytes / 1024 / 1024).toFixed(2)} MB</span>
      <label><input id="download-rights-attested" type="checkbox"> 我确认该文件由本人合法访问权限取得，仅用于个人科研/教学</label>
      <button id="import-authenticated-download" type="button">校验并导入当前研究空间</button></div>` : ""}
    <button class="secondary browser-close" id="close-browser-session" type="button">关闭专用浏览器</button>`;
}

async function pollBrowserSession() {
  window.clearTimeout(browserPollTimer);
  if (!activeBrowserSessionId) return;
  try {
    const session = await api(`/api/discovery/browser-sessions/${activeBrowserSessionId}`);
    renderBrowserSession(session);
    if (["starting", "awaiting_user", "download_detected"].includes(session.status)) {
      browserPollTimer = window.setTimeout(pollBrowserSession, 1200);
    }
  } catch (error) {
    $("#browser-session").innerHTML = `<p class="empty">${esc(error.message)}</p>`;
  }
}

async function loadBrowserSessions() {
  try {
    const sessions = await api("/api/discovery/browser-sessions?limit=1");
    if (sessions.length && ["starting", "awaiting_user", "download_detected"].includes(sessions[0].status)) {
      activeBrowserSessionId = sessions[0].id;
      selectedDiscoveryCandidateId = sessions[0].candidate_id;
      renderBrowserSession(sessions[0]);
      pollBrowserSession();
    }
  } catch (error) {
    $("#browser-session").innerHTML = `<p class="empty">${esc(error.message)}</p>`;
  }
}

$("#browser-session").addEventListener("click", async (event) => {
  if (event.target.closest("#close-browser-session")) {
    try {
      const session = await api(`/api/discovery/browser-sessions/${activeBrowserSessionId}/close`, { method: "POST" });
      renderBrowserSession(session);
      activeBrowserSessionId = null;
      window.clearTimeout(browserPollTimer);
    } catch (error) { toast(error.message); }
    return;
  }
  const importButton = event.target.closest("#import-authenticated-download");
  if (!importButton) return;
  if (!$("#download-rights-attested")?.checked) {
    return toast("请确认文件来自本人合法访问权限");
  }
  const spaceId = $("#space-select").value;
  if (!spaceId) return toast("请先选择研究空间");
  importButton.disabled = true;
  try {
    const job = await api("/api/discovery/authenticated-imports", {
      method: "POST",
      body: JSON.stringify({
        session_id: activeBrowserSessionId,
        candidate_id: selectedDiscoveryCandidateId,
        space_id: spaceId,
        rights_attested: true,
        intended_use: "personal_research",
      }),
    });
    toast(job.status === "imported" ? "PDF 已校验、导入并重建索引" : `导入状态：${job.status}`);
  } catch (error) {
    toast(error.message);
  } finally {
    importButton.disabled = false;
  }
});

$("#import-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const path = $("#library-path").value.trim();
  let spaceId = $("#space-select").value;
  $("#import-message").textContent = "";
  try {
    if (!spaceId && evaluationConfig?.evaluation_profile === "personal_local") {
      const name = $("#new-space-name").value.trim();
      if (name.length < 2) {
        $("#import-message").textContent = "请先填写至少 2 个字的研究空间名称。";
        return;
      }
      const created = await api("/api/spaces", {
        method: "POST",
        body: JSON.stringify({
          name,
          discipline: $("#new-space-discipline").value.trim(),
          research_question: $("#new-space-question").value.trim(),
        }),
      });
      spaceId = created.id;
      await loadSpaces();
      $("#space-select").value = spaceId;
      updateSpace();
    }
    if (!spaceId) return toast("请先选择研究空间");
    pendingPermission = await api("/api/permissions/request", {
      method: "POST",
      body: JSON.stringify({ action: "import", target: path, reason: "预检并导入本地文献到研究空间" }),
    });
    pendingPermission.context = { path, spaceId, recursive: $("#library-recursive").checked };
    $("#permission-target").textContent = pendingPermission.target_display;
    $("#permission-risks").innerHTML = pendingPermission.risks.map((risk) => `<li>${esc(risk)}</li>`).join("");
    $("#permission-dialog").showModal();
  } catch (error) {
    $("#import-message").textContent = error.message;
  }
});

$("#permission-dialog").addEventListener("close", async () => {
  if (!pendingPermission) return;
  const permission = pendingPermission;
  pendingPermission = null;
  const approved = $("#permission-dialog").returnValue === "approve";
  try {
    const decision = await api(`/api/permissions/${permission.id}/decision`, {
      method: "POST", body: JSON.stringify({ approved }),
    });
    if (!approved) return toast("已取消，未读取任何文件");
    const preview = await api("/api/library/preview", {
      method: "POST",
      body: JSON.stringify({ permission_id: decision.id, path: permission.context.path, recursive: permission.context.recursive }),
    });
    approvedImport = { permissionId: decision.id, ...permission.context };
    $("#preview-result").innerHTML = `
      <div class="step-label"><span>2</span><div><strong>确认范围并开始导入</strong><small>${esc(preview.directory_name)}</small></div></div>
      <div class="preview-stats">
        <div><strong>${preview.total_files}</strong><span>全部文件</span></div>
        <div><strong>${preview.supported_files}</strong><span>可解析</span></div>
        <div><strong>${preview.estimated_minutes_low}–${preview.estimated_minutes_high}</strong><span>预计分钟</span></div>
      </div>
      <button id="start-import" type="button">开始导入正文</button>
      <p class="form-message" id="batch-message"></p>`;
    $("#start-import").addEventListener("click", startImport);
    toast("预览完成，尚未读取正文");
  } catch (error) {
    $("#import-message").textContent = error.message;
  }
});

async function startImport() {
  if (!approvedImport) return;
  const button = $("#start-import");
  button.disabled = true;
  try {
    const batch = await api("/api/library/import", {
      method: "POST",
      body: JSON.stringify({
        permission_id: approvedImport.permissionId, path: approvedImport.path,
        space_id: approvedImport.spaceId, recursive: approvedImport.recursive,
      }),
    });
    while (true) {
      const current = await api(`/api/imports/${batch.id}`);
      $("#batch-message").textContent = `${current.status} · ${current.processed}/${current.total} · 新增 ${current.imported} · 重复 ${current.duplicates} · 失败 ${current.failed}`;
      if (["completed", "failed"].includes(current.status)) break;
      await new Promise((resolve) => window.setTimeout(resolve, 900));
    }
    toast("导入流程已结束");
    await loadSpaces();
    await loadDatabase();
  } catch (error) {
    $("#batch-message").textContent = error.message;
  } finally { button.disabled = false; }
}

$("#evaluation-access-dialog").addEventListener("cancel", (event) => {
  event.preventDefault();
});

$("#evaluation-access-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const code = $("#evaluation-code").value.trim();
  const button = event.submitter || $("#evaluation-access-form button[type=submit]");
  $("#evaluation-access-error").textContent = "";
  button.disabled = true;
  try {
    await verifyEvaluationAccess(code);
    evaluationAccessCode = code;
    window.sessionStorage.setItem("lizhi-evaluation-key", code);
    $("#evaluation-access-dialog").close();
    evaluationUnlockResolve?.();
    evaluationUnlockResolve = null;
  } catch (error) {
    $("#evaluation-access-error").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

$("#open-feedback").addEventListener("click", () => {
  $("#feedback-error").textContent = "";
  $("#feedback-dialog").showModal();
});

$("#close-feedback").addEventListener("click", () => {
  $("#feedback-dialog").close();
});

$("#cancel-feedback").addEventListener("click", () => {
  $("#feedback-dialog").close();
});

$("#feedback-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const taskSuccess = new FormData(event.currentTarget).get("task-success");
  if (!taskSuccess) {
    $("#feedback-error").textContent = "请选择这次任务是否完成。";
    return;
  }
  const button = event.submitter || $("#feedback-form button[type=submit]");
  button.disabled = true;
  $("#feedback-error").textContent = "";
  try {
    await api("/api/evaluation/feedback", {
      method: "POST",
      body: JSON.stringify({
        participant_name: $("#participant-name").value.trim(),
        session_id: sessionId,
        run_id: activeRunId,
        task_kind: $("#feedback-task-kind").value,
        task_success: taskSuccess,
        helpfulness: Number($("#feedback-helpfulness").value),
        evidence_trust: Number($("#feedback-trust").value),
        ease_of_use: Number($("#feedback-ease").value),
        would_use_again: $("#feedback-reuse").value === "true",
        comment: $("#feedback-comment").value.trim(),
      }),
    });
    $("#feedback-dialog").close();
    const canExport = evaluationConfig?.feedback_export_enabled;
    $("#feedback-invite").hidden = !canExport;
    $("#open-feedback").hidden = canExport;
    $("#export-feedback").hidden = !canExport;
    event.currentTarget.reset();
    toast(
      canExport
        ? "评价已保存，可以导出本机评测结果"
        : "评价已保存，谢谢你的反馈",
    );
  } catch (error) {
    $("#feedback-error").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

$("#export-feedback").addEventListener("click", async () => {
  try {
    const payload = await api("/api/evaluation/feedback/export");
    const blob = new Blob(
      [JSON.stringify(payload, null, 2)],
      { type: "application/json;charset=utf-8" },
    );
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `砺知科研智能体-评测反馈-${new Date().toISOString().slice(0, 10)}.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(link.href);
    toast("评测结果已下载，不包含文献正文和目录路径");
  } catch (error) {
    toast(error.message);
  }
});

async function boot() {
  try {
    await initializeEvaluationMode();
    await api("/api/health");
    setService(true, "后端已连接");
    await loadSpaces();
    const urlParams = new URLSearchParams(window.location.search);
    const requestedSession = urlParams.get("session");
    if (requestedSession) sessionId = requestedSession;
    await loadSessions();
    const memoryPreview = urlParams.get("preview") === "memory";
    if (memoryPreview && !sessionId && sessions.length) {
      sessionId = sessions[0].id;
    }
    if (sessionId && sessions.some((item) => item.id === sessionId)) {
      await openSession(sessionId);
    }
    const requestedView = urlParams.get("view");
    if (["chat", "database", "discovery", "library"].includes(requestedView)) {
      switchView(requestedView);
    }
    if (urlParams.get("memory") === "open" || memoryPreview) {
      $("#memory-details").open = true;
    }
    if (urlParams.get("select") === "1" || memoryPreview) {
      setSessionSelection(true);
    }
    startPolling();
  } catch (error) {
    setService(false, "后端未连接");
    toast(error.message);
  }
}

boot();
