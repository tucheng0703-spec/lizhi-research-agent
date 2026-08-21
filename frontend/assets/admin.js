const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
let adminKey = window.sessionStorage.getItem("lizhi-admin-key") || "";
let refreshTimer = null;
const esc = (value = "") => String(value).replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#039;"}[c]));

async function adminApi(url) {
  const response = await fetch(url, { headers: { "X-Admin-Key": adminKey } });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.detail || `HTTP ${response.status}`);
  return body;
}

async function loadAdmin() {
  const days = $("#window-days").value;
  const [overview, audit, permissions, feedback] = await Promise.all([
    adminApi(`/api/observability/overview?days=${days}`),
    adminApi("/api/audit?limit=60"),
    adminApi("/api/permissions?limit=30"),
    adminApi("/api/evaluation/feedback/summary?limit=50"),
  ]);
  $("#overall-summary").textContent = overview.overall_summary;
  $("#data-basis").textContent = overview.data_basis;
  $("#metric-grid").innerHTML = overview.metrics.map((metric) => `
    <article class="metric ${esc(metric.judgement)}"><header><span>${esc(metric.label)}</span><i></i></header>
      <strong>${esc(metric.display)}</strong><p>${esc(metric.how_to_read)}</p><small>目标 ${esc(metric.target)}</small></article>`).join("");
  $("#status-distribution").innerHTML = overview.status_distribution.length
    ? overview.status_distribution.map((item) => `<div class="distribution-row"><span>${esc(item.label)}</span><div class="bar"><i style="width:${Math.round(item.share * 100)}%"></i></div><strong>${item.count}</strong></div>`).join("")
    : '<p class="empty">当前窗口暂无运行。</p>';
  const evaluation = overview.latest_evaluation;
  $("#evaluation").innerHTML = evaluation
    ? `<p class="evaluation-score">${(evaluation.metrics.overall_score * 100).toFixed(1)}%</p><p>${esc(evaluation.dataset_name)} · ${esc(evaluation.dataset_version)}</p><small>${evaluation.failed_cases.length} 个失败用例</small>`
    : '<p class="empty">暂无评测。运行固定黄金集后才能判断检索版本是否变好。</p>';
  $("#run-table").innerHTML = overview.recent_runs.length
    ? overview.recent_runs.map((run) => `<tr><td>${esc(run.question)}</td><td><span class="tag">${esc(run.status)}</span></td><td>${esc(run.intent)}</td><td>${esc(run.prompt_id || "确定性链路")}${run.prompt_version ? ` v${esc(run.prompt_version)}` : ""}</td><td>${run.structured_output_valid ? `${run.claim_count} 主张` : esc(run.fallback_reason || "未结构化")}</td><td>${run.verified_citation_count}/${run.citation_count}</td><td>${run.duration_seconds ?? "—"}s</td><td>${new Date(run.created_at).toLocaleString("zh-CN")}</td><td><button class="run-detail-button" data-run-id="${esc(run.id)}" type="button">下钻</button></td></tr>`).join("")
    : '<tr><td colspan="9">暂无运行</td></tr>';
  $("#task-list").innerHTML = overview.recent_tasks.length
    ? overview.recent_tasks.map((task) => `<div class="task-item"><div><strong>${esc(task.goal)}</strong><small>${esc(task.task_type)} · ${esc(task.status)}</small></div><span class="tag">${task.completed_steps}/${task.step_count}</span></div>`).join("")
    : '<p class="empty">暂无科研任务。</p>';
  $("#runs-updated").textContent = `更新于 ${new Date(overview.generated_at).toLocaleTimeString("zh-CN")}`;
  $("#permission-list").innerHTML = permissions.length
    ? permissions.map((item) => `<div class="permission-item">${esc(item.action)} · ${esc(item.target_display)}<span>${esc(item.status)}</span></div>`).join("")
    : '<p class="empty">暂无权限记录。</p>';
  $("#audit-log").textContent = audit.map((item) => JSON.stringify(item, null, 2)).join("\n\n") || "暂无审计日志";
  const score = (value) => value == null ? "—" : `${Number(value).toFixed(1)} / 5`;
  $("#feedback-kpis").innerHTML = [
    ["反馈数", feedback.response_count],
    ["任务完成", `${feedback.full_success_count} 完成 · ${feedback.partial_success_count} 部分`],
    ["回答帮助", score(feedback.average_helpfulness)],
    ["证据可信", score(feedback.average_evidence_trust)],
    ["操作容易", score(feedback.average_ease_of_use)],
    ["愿意再用", feedback.would_use_again_rate == null ? "—" : `${Math.round(feedback.would_use_again_rate * 100)}%`],
  ].map(([label, value]) => `<article><span>${esc(label)}</span><strong>${esc(value)}</strong></article>`).join("");
  const taskLabels = {
    find_literature: "查找文献", analyze_literature: "分析文献",
    research_task: "科研任务", other: "其他",
  };
  const successLabels = { yes: "完成", partial: "部分", no: "未完成" };
  $("#feedback-table").innerHTML = feedback.recent.length
    ? feedback.recent.map((item) => `<tr>
        <td>${esc(item.participant_name || item.participant_id.slice(0, 8))}</td>
        <td>${esc(taskLabels[item.task_kind] || item.task_kind)}</td>
        <td><span class="tag">${esc(successLabels[item.task_success] || item.task_success)}</span></td>
        <td>${item.helpfulness}/5</td><td>${item.evidence_trust}/5</td><td>${item.ease_of_use}/5</td>
        <td>${item.would_use_again ? "愿意" : "否"}</td>
        <td class="feedback-comment">${esc(item.comment || "—")}</td>
        <td>${new Date(item.created_at).toLocaleString("zh-CN")}</td>
      </tr>`).join("")
    : '<tr><td colspan="9">暂无用户评价。启动小范围评测后，反馈会显示在这里。</td></tr>';
}

async function showRunDetail(runId) {
  const run = await adminApi(`/api/observability/runs/${encodeURIComponent(runId)}`);
  const trace = run.trace || {};
  const prompt = trace.prompt || {};
  const budget = trace.budget || {};
  $("#run-detail").hidden = false;
  $("#run-detail").innerHTML = `<header><div><h3>运行 ${esc(run.id)}</h3><p>${esc(run.question)}</p></div><button id="close-run-detail" type="button">关闭</button></header>
    <div class="trace-grid">
      <div><span>Prompt</span><strong>${esc(prompt.prompt_id || "—")} · ${esc(prompt.prompt_version || "—")}</strong><small>${esc(prompt.intent_prompt_id || "—")}</small></div>
      <div><span>模型与 Token</span><strong>${esc(prompt.model_name || "确定性链路")}</strong><small>${prompt.prompt_tokens || 0} 输入 · ${prompt.completion_tokens || 0} 输出</small></div>
      <div><span>结构校验</span><strong>${prompt.structured_output_valid ? "通过" : "未通过/未调用"}</strong><small>${prompt.claim_count || 0} 主张 · ${prompt.uncited_claim_count || 0} 无引用</small></div>
      <div><span>预算与停止</span><strong>${budget.model_calls_used || 0}/${budget.max_model_calls || 0} 模型调用</strong><small>${esc(budget.stop_reason || run.stop_reason || "—")}</small></div>
    </div>
    <ol class="trace-steps">${run.steps.map((step) => `<li><span>${step.sequence}</span><div><strong>${esc(step.step_type)} · ${esc(step.status)}</strong><small>${esc(step.tool_name || "内部步骤")}${step.tool_version ? ` · v${esc(step.tool_version)}` : ""}</small></div></li>`).join("")}</ol>`;
  $("#close-run-detail").addEventListener("click", () => { $("#run-detail").hidden = true; });
}

$("#run-table").addEventListener("click", (event) => {
  const button = event.target.closest(".run-detail-button");
  if (button) showRunDetail(button.dataset.runId).catch((error) => { $("#login-error").textContent = error.message; });
});

async function unlock() {
  try {
    await loadAdmin();
    $("#locked").hidden = true;
    $("#admin-content").hidden = false;
    window.sessionStorage.setItem("lizhi-admin-key", adminKey);
    window.clearInterval(refreshTimer);
    refreshTimer = window.setInterval(() => loadAdmin().catch(() => {}), 5000);
  } catch (error) {
    $("#login-error").textContent = error.message;
    throw error;
  }
}

$("#admin-login").addEventListener("submit", async (event) => {
  event.preventDefault();
  adminKey = $("#admin-key").value;
  try { await unlock(); } catch { /* message shown above */ }
});

$$("[data-section]").forEach((button) => button.addEventListener("click", () => {
  const name = button.dataset.section;
  $$("[data-section]").forEach((item) => item.classList.toggle("active", item === button));
  $$(".admin-section").forEach((section) => section.classList.toggle("active", section.id === `section-${name}`));
  $("#page-title").textContent = button.textContent;
}));

$("#refresh").addEventListener("click", () => loadAdmin().catch((error) => { $("#login-error").textContent = error.message; }));
$("#window-days").addEventListener("change", () => loadAdmin().catch(() => {}));

if (adminKey) unlock().catch(() => { window.sessionStorage.removeItem("lizhi-admin-key"); });
