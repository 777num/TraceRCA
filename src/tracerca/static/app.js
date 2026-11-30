"use strict";

// The UI renders untrusted trace values with textContent, never with innerHTML.
const $ = (id) => document.getElementById(id);
const state = { view: "runs", runs: [], total: 0, offset: 0, limit: 12, selectedRun: null,
  diagnosis: null, detailTab: "diagnosis", cases: [], evaluations: [], scenarios: [],
  editingCase: null, caseSourceRun: null, approvingCase: null, health: {}, streamAbort: null,
  comparisonPair: null };
const names = {
  source: { live: "真实模型", offline: "离线执行", historical: "历史记录", fault_injection: "故障注入", imported: "导入记录", replay: "记录回放" },
  status: { completed: "执行完成", error: "执行错误", running: "执行中", cancelled: "已取消" },
  task: { passed: "验收通过", failed: "验收失败", unknown: "验收待确认" },
  layer: { model: "模型", context: "上下文", tool: "工具", orchestration: "编排", data: "数据" },
  certainty: { observed: "观察事实", hypothesis: "原因假设", validated: "已验证判断" },
  confidence: { high: "高", medium: "中", unknown: "证据不足" },
  gate: { pass: "门禁通过", fail: "发现退化", warning: "仅供参考", incomparable: "不可比较" },
};

function node(tag, attributes = {}, ...children) {
  const item = document.createElement(tag);
  for (const [key, value] of Object.entries(attributes)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") item.className = value;
    else if (key.startsWith("on") && typeof value === "function") item.addEventListener(key.slice(2).toLowerCase(), value);
    else if (key === "text") item.textContent = value;
    else if (key in item && !key.startsWith("aria") && !key.startsWith("data-")) item[key] = value;
    else item.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat(Infinity)) {
    if (child !== null && child !== undefined) item.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return item;
}
function replace(id, ...children) { const target = typeof id === "string" ? $(id) : id; target.replaceChildren(...children.flat()); }
function json(value) { return JSON.stringify(value, null, 2); }
function shortId(id) { return String(id || "—").slice(0, 10); }
function date(value) {
  if (!value) return "—";
  const parsed = new Date(value);
  return Number.isNaN(parsed.getTime()) ? String(value) : new Intl.DateTimeFormat("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false }).format(parsed);
}
function badge(value, text) { return node("span", { class: `badge badge-${value}` }, text || value); }
function empty(title, description) { return node("div", { class: "empty-state" }, node("div", { class: "empty-symbol" }, "⌁"), node("h3", {}, title), node("p", {}, description)); }
function toast(message) { $("toast").textContent = message; $("toast").hidden = false; clearTimeout(toast.timer); toast.timer = setTimeout(() => { $("toast").hidden = true; }, 4500); }
function reportError(error) {
  const message = error instanceof Error ? error.message : String(error);
  $("error-message").textContent = message;
  $("error-banner").hidden = false;
  const dialog = document.querySelector("dialog[open]");
  if (dialog) {
    let inline = dialog.querySelector(".dialog-error");
    if (!inline) { inline = node("p", { class: "inline-note amber dialog-error", role: "alert" }); dialog.querySelector("form").prepend(inline); }
    inline.textContent = message;
  }
}
async function task(callback, button) {
  if (button) { button.disabled = true; button.setAttribute("aria-busy", "true"); }
  try { return await callback(); }
  catch (error) { reportError(error); return null; }
  finally { if (button) { button.disabled = false; button.removeAttribute("aria-busy"); } }
}
async function api(path, options = {}) {
  const headers = { ...options.headers };
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(`/api${path}`, { ...options, headers, body: options.body === undefined ? undefined : JSON.stringify(options.body) });
  const type = response.headers.get("content-type") || "";
  const data = type.includes("application/json") ? await response.json() : await response.text();
  if (!response.ok) {
    let detail = typeof data === "object" ? data.detail : data;
    if (typeof detail !== "string") detail = json(detail);
    throw new Error(`${response.status} · ${detail || response.statusText}`);
  }
  return data;
}
function showDialog(id) { const target = $(id); target.querySelectorAll(".dialog-error").forEach((item) => item.remove()); target.showModal(); }
function showView(view) {
  if (!["runs", "cases", "evaluations"].includes(view)) view = "runs";
  state.view = view;
  const titles = { runs: ["执行记录", "执行证据，一目了然。", "沿执行轨迹定位异常，让已审核的验收规则持续检查每次改动。"], cases: ["回归用例", "把一次问题，变成长期检查。", "保留原始执行，独立确认预期，让失败经验成为可维护的验收规则。"], evaluations: ["版本评测", "每次改动，都经得起比较。", "真实重跑当前逻辑，检查哪些场景从通过变成失败。"] };
  document.querySelectorAll(".view-section").forEach((item) => { item.hidden = item.id !== `view-${view}`; });
  document.querySelectorAll(".nav-item").forEach((item) => { item.classList.toggle("active", item.dataset.view === view); item.setAttribute("aria-current", item.dataset.view === view ? "page" : "false"); });
  $("breadcrumb-name").textContent = titles[view][0]; $("page-title").textContent = titles[view][1]; $("page-description").textContent = titles[view][2];
  history.replaceState(null, "", `#${view}`);
}

async function loadHealth() {
  state.health = await api("/health");
  $("app-version").textContent = `v${state.health.version || "0.1.0"}`;
  $("connection-label").textContent = "本地服务已连接"; $("connection-dot").classList.remove("failed");
  $("environment-label").textContent = state.health.advisor_enabled ? "离线执行 · 顾问已配置" : "离线优先 · 无需 API Key";
}
async function loadStats() {
  const stats = await api("/stats");
  const cards = [["运行记录", stats.runs, "所有来源分别标记", "▥"], ["验收失败", stats.failures, "依据业务验收，非 HTTP 状态", "↘"], ["验收通过", stats.passed, "包含正确拒绝与恢复成功", "✓"], ["已审核用例", stats.approved_cases, `${stats.cases || 0} 个用例 · 草稿不进入门禁`, "▤"], ["版本评测", stats.evaluations, "重跑结果与逐例差异", "⇄"]];
  replace("stats-grid", cards.map(([title, value, foot, icon]) => node("div", { class: "stat-card" }, node("div", { class: "stat-top" }, title, node("span", { class: "stat-icon", "aria-hidden": "true" }, icon)), node("div", { class: "stat-value" }, value ?? "—"), node("div", { class: "stat-foot" }, foot))));
}
async function loadScenarios() {
  const result = await api("/scenarios"); state.scenarios = result.items || [];
  populateScenarios();
}
function populateScenarios() {
  const isRely = $("capture-runner").value === "relyquery";
  const items = isRely ? [{ id: "success", name: "已交付销售额查询" }, { id: "failure", name: "库存数据缺失与正确拒绝" }] : state.scenarios;
  replace("capture-scenario", items.map((item) => node("option", { value: item.id }, item.name || item.id)));
}
async function loadRuns() {
  const params = new URLSearchParams({ limit: state.limit, offset: state.offset });
  for (const [key, id] of [["q", "run-search"], ["source", "source-filter"], ["status", "status-filter"]]) if ($(id).value) params.set(key, $(id).value);
  const result = await api(`/runs?${params}`); state.runs = result.items || []; state.total = result.total || 0;
  $("run-count").textContent = `共 ${state.total} 条运行记录`;
  $("page-label").textContent = `${Math.floor(state.offset / state.limit) + 1} / ${Math.max(1, Math.ceil(state.total / state.limit))}`;
  $("previous-page").disabled = state.offset === 0; $("next-page").disabled = state.offset + state.limit >= state.total;
  renderRunList();
}
function renderRunList() {
  if (!state.runs.length) { replace("run-list", empty("暂时没有匹配的运行", "采集一次离线运行，导入记录，或清空筛选条件。")); return; }
  replace("run-list", state.runs.map((run) => {
    const taskStatus = run.task_status || run.diagnosis?.task_status || "unknown";
    return node("button", { type: "button", class: `run-row${state.selectedRun?.id === run.id ? " selected" : ""}`, onclick: () => task(() => loadRun(run.id)) }, node("div", { class: "run-row-top" }, badge(taskStatus, names.task[taskStatus] || taskStatus), node("span", { class: "run-id" }, shortId(run.id))), node("div", { class: "run-title" }, run.question), node("div", { class: "run-meta" }, badge(run.source, names.source[run.source] || run.source), node("span", {}, run.project), node("span", {}, date(run.started_at))));
  }));
}
async function loadRun(id) {
  if (state.streamAbort) state.streamAbort.abort();
  const [run, diagnosis] = await Promise.all([api(`/runs/${encodeURIComponent(id)}`), api(`/runs/${encodeURIComponent(id)}/diagnosis`)]);
  state.selectedRun = run; state.diagnosis = diagnosis; renderRunList(); renderRun();
}
function renderRun() {
  const run = state.selectedRun; if (!run) return;
  const diagnosis = state.diagnosis || {};
  const elapsed = run.finished_at ? Math.max(0, new Date(run.finished_at) - new Date(run.started_at)) : null;
  const header = node("header", { class: "detail-header" }, node("div", { class: "detail-kicker" }, node("span", {}, `RUN / ${shortId(run.id)}`), node("a", { href: `/api/runs/${encodeURIComponent(run.id)}/export`, download: `trace-${run.id}.json`, class: "button text" }, "导出 JSON ↗")), node("h2", {}, run.question), node("div", { class: "detail-badges" }, badge(diagnosis.task_status || "unknown", names.task[diagnosis.task_status] || "验收待确认"), badge(run.status, names.status[run.status] || run.status), badge(run.source, names.source[run.source] || run.source)), node("div", { class: "detail-summary" }, summaryCell("事件", `${run.events.length} 条`), summaryCell("总耗时", run.source === "historical" ? "原始耗时见元数据" : run.source === "replay" ? "记录回放，无新执行" : elapsed === null ? "未记录结束时间" : `${(elapsed / 1000).toFixed(3)} s`), summaryCell(run.source === "historical" ? "导入时间" : "开始时间", date(run.started_at))));
  const toolbar = node("div", { class: "detail-toolbar" }, action("↻ 重新诊断", async () => { state.diagnosis = await api(`/runs/${encodeURIComponent(run.id)}/diagnose`, { method: "POST", body: { use_llm: false } }); renderRun(); toast("已使用当前规则重新诊断"); }), action("◈ 顾问假设", async () => { state.diagnosis = await api(`/runs/${encodeURIComponent(run.id)}/diagnose`, { method: "POST", body: { use_llm: true } }); renderRun(); toast("顾问处理状态已更新；规则结论保持独立"); }, !state.health.advisor_enabled), action("▤ 创建回归用例", () => openCaseFromRun(run)), action("▷ 固定响应回放", () => replayRun("recorded")), action("↗ 重新执行", () => replayRun("rerun")));
  const tabs = node("div", { class: "detail-tabs", role: "tablist", "aria-label": "运行详情视图" });
  for (const [key, label] of [["diagnosis", "诊断与证据"], ["timeline", "执行时间线"], ["response", "答案与验收"], ["raw", "原始 JSON"]]) tabs.append(node("button", { type: "button", role: "tab", class: state.detailTab === key ? "active" : "", "aria-selected": String(state.detailTab === key), onclick: () => { state.detailTab = key; renderRun(); } }, label));
  const body = node("div", { class: "detail-body" });
  if (state.detailTab === "diagnosis") renderDiagnosis(body, run, diagnosis);
  if (state.detailTab === "timeline") renderTimeline(body, run);
  if (state.detailTab === "response") {
    body.append(node("div", { class: "section-label" }, "最终回答"), node("div", { class: "answer-box" }, run.final_response || "未记录最终回答"), node("div", { class: "section-label" }, "独立验收记录"), node("pre", { class: "json-panel" }, json(run.assessment)), node("div", { class: "section-label" }, "环境与版本"), node("pre", { class: "json-panel" }, json(run.metadata)));
  }
  if (state.detailTab === "raw") body.append(node("p", {}, "规范记录的完整 JSON。敏感字段在采集或入库时脱敏；导入前仍请检查业务数据。"), node("pre", { class: "json-panel" }, json(run)));
  replace("run-detail", header, toolbar, tabs, body);
}
function summaryCell(title, value) { return node("div", {}, node("label", {}, title), node("strong", {}, value)); }
function action(label, callback, disabled = false) { const button = node("button", { type: "button", class: "button text", disabled, title: disabled ? "服务端未配置可选顾问" : label }); button.textContent = label; button.addEventListener("click", () => task(callback, button)); return button; }
function renderDiagnosis(body, run, diagnosis) {
  const findings = diagnosis.findings || []; const hypotheses = diagnosis.hypotheses || [];
  body.append(node("p", { class: "inline-note" }, "规则报告可观测的异常与验收结果。原因假设单独列出；引用存在不代表因果关系已经成立。"));
  if (!findings.length) body.append(empty("没有命中已知诊断规则", "这不等于已经证明业务正确；请同时检查验收状态与证据缺口。"));
  else { body.append(node("div", { class: "section-label" }, `执行观察 · ${findings.length}`)); for (const finding of findings) body.append(findingCard(finding, run)); }
  if (hypotheses.length) { body.append(node("div", { class: "section-label" }, `待验证原因假设 · ${hypotheses.length}`)); for (const finding of hypotheses) body.append(findingCard(finding, run)); }
  if (diagnosis.unknown_reasons?.length) body.append(node("div", { class: "section-label" }, "证据缺口"), ...diagnosis.unknown_reasons.map((message) => node("p", { class: "inline-note amber" }, message)));
  body.append(node("p", { class: "inline-note" }, `规则版本 ${diagnosis.rule_version || "—"} · 顾问 ${diagnosis.advisor_status || "disabled"} · ${date(diagnosis.generated_at)}`));
}
function findingCard(finding, run) {
  const card = node("article", { class: "finding-card" }, node("div", { class: "finding-top" }, node("h4", {}, finding.title), badge(finding.layer === "model" ? "info" : finding.certainty, names.layer[finding.layer] || finding.layer)), node("div", { class: "finding-meta" }, badge(finding.certainty, names.certainty[finding.certainty] || finding.certainty), node("span", { class: "badge badge-info" }, `置信度：${names.confidence[finding.confidence] || finding.confidence}`), finding.recovered ? badge("passed", "已恢复") : null, finding.requires_experiment ? badge("hypothesis", "需对照验证") : null), node("p", {}, finding.explanation));
  const evidenceList = node("div", { class: "evidence-list" }); const preview = node("div", { class: "evidence-preview", hidden: true });
  for (const evidence of finding.evidence || []) evidenceList.append(node("button", { type: "button", class: "evidence-button", title: evidence.note || evidence.path, onclick: () => {
    try { const value = resolvePointer(run, evidence.path); replace(preview, node("div", { class: "field-label" }, evidence.path || "/"), evidence.note ? node("p", {}, evidence.note) : node("span"), node("pre", {}, json(value))); }
    catch { replace(preview, node("p", {}, "该证据路径当前不可解析，请检查导入记录与诊断版本。")); }
    preview.hidden = false;
  } }, "↳", evidence.path || "整个记录"));
  card.append(evidenceList, preview); return card;
}
function resolvePointer(document, path) {
  if (path === "") return document;
  if (!path.startsWith("/")) throw new Error("Invalid JSON pointer");
  return path.slice(1).split("/").reduce((value, part) => {
    if (/~(?![01])/u.test(part)) throw new Error("Invalid JSON pointer escape");
    const key = part.replace(/~1/g, "/").replace(/~0/g, "~");
    if (value === null || typeof value !== "object" || !Object.prototype.hasOwnProperty.call(value, key)) throw new Error("Missing evidence");
    return value[key];
  }, document);
}
function renderTimeline(body, run) {
  const select = node("select", { "aria-label": "筛选事件类型" }, node("option", { value: "" }, "全部事件"));
  for (const kind of [...new Set(run.events.map((event) => event.kind))]) select.append(node("option", { value: kind }, kind));
  const list = node("ol", { class: "timeline" });
  const draw = () => {
    const selected = select.value; const events = run.events.filter((event) => !selected || event.kind === selected);
    const origin = new Date(run.source === "replay" && run.metadata.original_started_at ? run.metadata.original_started_at : run.started_at).getTime();
    replace(list, events.map((event) => {
      const relative = new Date(event.timestamp).getTime() - origin;
      const timeText = event.data?.historical_timestamp_unknown ? "原始时间未知" : Number.isFinite(relative) ? `${(relative / 1000).toFixed(3)}s` : date(event.timestamp);
      const details = node("details", { class: "timeline-details" }, node("summary", {}, "查看事件数据"), node("pre", {}, json(event.data)));
      return node("li", { class: `timeline-item${/error|fail/i.test(event.kind) ? " is-error" : ""}` }, node("span", { class: "timeline-dot", "aria-hidden": "true" }), node("div", { class: "timeline-label" }, node("span", { class: "timeline-kind" }, event.kind), node("span", { class: "timeline-name" }, event.name || "—"), node("time", {}, `#${event.sequence} · ${timeText}`)), event.span_id ? node("span", { class: "timeline-span" }, `span ${shortId(event.span_id)}${event.parent_span_id ? ` ← ${shortId(event.parent_span_id)}` : " · 根调用"}`) : null, details);
    }));
    if (!events.length) list.append(empty("没有该类型的事件", "历史导入记录可能未采集完整的节点事件。"));
  };
  select.addEventListener("change", draw);
  body.append(node("div", { class: "event-filter" }, node("span", {}, `${run.events.length} 条事件 · 相对运行开始时间`), select), node("p", { class: "inline-note" }, run.source === "replay" ? "这是保存事件与响应的记录回放，不会重新请求模型或恢复 checkpoint。" : "事件按采集顺序展示。父子 span 来自采集信息，未记录的关系不会补造。"), list, action("读取持久事件流（SSE）", () => readEventStream(run)));
  draw();
}
async function readEventStream(run) {
  if (state.streamAbort) state.streamAbort.abort();
  const controller = new AbortController(); state.streamAbort = controller;
  const response = await fetch(`/api/runs/${encodeURIComponent(run.id)}/events?after=0`, { signal: controller.signal });
  if (!response.ok) throw new Error(`事件流读取失败：${response.status}`);
  const reader = response.body.getReader(); const decoder = new TextDecoder(); let buffer = ""; let count = 0;
  try {
    while (true) {
      const { value, done } = await reader.read(); buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      const blocks = buffer.replace(/\r\n/g, "\n").split("\n\n"); buffer = blocks.pop() || "";
      for (const block of blocks) {
        const data = block.split("\n").filter((line) => line.startsWith("data:")).map((line) => line.slice(5).trimStart()).join("\n");
        if (!data) continue;
        const event = JSON.parse(data);
        if (event.id && event.kind) { count += 1; if (!run.events.some((item) => item.id === event.id)) run.events.push(event); }
      }
      if (done) break;
    }
    if (state.selectedRun?.id === run.id) { state.selectedRun = run; renderRun(); }
    toast(`已读取 ${count} 条持久事件；没有重新执行 Agent`);
  } catch (error) { if (error.name !== "AbortError") throw error; }
  finally { if (state.streamAbort === controller) state.streamAbort = null; }
}
async function replayRun(mode) {
  const run = state.selectedRun;
  const result = await api(`/runs/${encodeURIComponent(run.id)}/replay`, { method: "POST", body: { mode, variant: "baseline" } });
  await Promise.all([loadRuns(), loadStats()]); await loadRun(result.id);
  toast(mode === "recorded" ? "已建立固定响应回放：未调用模型和工具" : "已重新执行当前逻辑并生成新记录");
}

async function loadCases() {
  const result = await api("/cases"); state.cases = result.items || []; renderCases();
}
function renderCases() {
  $("cases-empty").hidden = state.cases.length > 0;
  replace("case-list", state.cases.map((item) => node("tr", {}, node("td", {}, node("div", { class: "cell-title" }, item.name), node("div", { class: "cell-subtitle" }, item.question), node("div", { class: "cell-mono" }, `case ${shortId(item.id)}${item.dataset_sha256 ? ` · data ${shortId(item.dataset_sha256)}` : " · 未固定数据版本"}`)), node("td", {}, badge(item.approval, item.approval === "approved" ? "已审核" : "待审核"), item.approved_by ? node("div", { class: "cell-subtitle" }, item.approved_by) : null), node("td", { class: "cell-mono" }, `r${item.revision}`), node("td", {}, `${item.assertions.length} 条`), node("td", {}, node("div", { class: "button-row" }, action("编辑", () => openCaseEditor(item)), item.approval === "approved" ? null : action("审核", () => openApproval(item)), item.source_run_id ? action("源记录 ↗", async () => { showView("runs"); await loadRun(item.source_run_id); }) : null)))));
}
function openCaseFromRun(run) {
  state.editingCase = null; state.caseSourceRun = run;
  $("case-dialog-title").textContent = "创建回归用例草稿";
  $("case-name").value = `${run.question.slice(0, 70)} · 验收`;
  $("case-question").value = run.question; $("case-question").readOnly = true;
  $("case-data-hash").value = run.metadata.dataset_sha256 || "";
  $("case-assertions").value = json([{ kind: "protocol" }]);
  const config = { runner: run.metadata.runner || "demo", scenario: run.metadata.scenario || "success" };
  if (run.metadata.model_mode === "live") {
    config.mode = "live";
    config.provider = run.metadata.provider || "deepseek";
  }
  $("case-runner-config").value = json(config);
  updateCaseModeNote();
  showDialog("case-dialog");
}
function openCaseEditor(item) {
  state.editingCase = item; state.caseSourceRun = null;
  $("case-dialog-title").textContent = "编辑回归用例 · 保存后重新审核";
  $("case-name").value = item.name; $("case-question").value = item.question; $("case-question").readOnly = false;
  $("case-data-hash").value = item.dataset_sha256 || "";
  $("case-assertions").value = json(item.assertions); $("case-runner-config").value = json(item.runner_config);
  updateCaseModeNote();
  showDialog("case-dialog");
}
function updateCaseModeNote() {
  let live = false;
  try { live = JSON.parse($("case-runner-config").value).mode === "live"; } catch { /* JSON validation happens on submit. */ }
  $("case-mode-note").textContent = live ? "已保留真实模型模式和提供商。HTTP 不执行付费模型；审核后请使用 CLI evaluate --live。若要转为离线工程测试，请显式修改配置并重新确认断言。" : "这里只接受内置执行器与受支持配置。保存后为草稿，审核后才能评测。离线模型不会解释任意问题文本。";
  $("case-mode-note").classList.toggle("amber", live);
}
function openApproval(item) { state.approvingCase = item; $("approve-case-name").textContent = `${item.name} · r${item.revision}`; $("review-confirm").checked = false; showDialog("approve-dialog"); }

async function loadEvaluations() {
  const result = await api("/evaluations"); state.evaluations = result.items || []; renderEvaluations();
}
function renderEvaluations() {
  const baseline = $("baseline-select").value; const candidate = $("candidate-select").value;
  for (const [id, previous] of [["baseline-select", baseline], ["candidate-select", candidate]]) {
    replace(id, node("option", { value: "" }, "选择评测"), ...state.evaluations.map((item) => node("option", { value: item.id }, `${item.label} · ${item.variant} · ${shortId(item.id)}`)));
    if (state.evaluations.some((item) => item.id === previous)) $(id).value = previous;
  }
  if (state.comparisonPair && (state.comparisonPair.baseline !== $("baseline-select").value || state.comparisonPair.candidate !== $("candidate-select").value)) {
    clearComparison("评测选择已变化，请点击「比较」查看当前两个版本的结果。");
  }
  if (!state.evaluations.length) { replace("evaluation-list", empty("还没有版本评测", "审核用例后执行基线与候选版本，或建立完整演示。")); return; }
  replace("evaluation-list", state.evaluations.map((item) => {
    const passed = item.results.filter((result) => result.passed).length;
    const card = node("article", { class: "evaluation-card" }, node("div", { class: "evaluation-heading" }, node("h3", {}, item.label), badge(passed === item.results.length ? "passed" : "failed", `${passed} / ${item.results.length} 通过`)), node("div", { class: "evaluation-meta" }, badge(item.mode === "live" ? "live" : "offline", item.mode === "live" ? "真实模型" : "离线工程验证"), node("span", {}, `版本 ${item.variant}`), node("span", { class: "cell-mono" }, shortId(item.id)), node("span", {}, date(item.created_at))));
    const results = node("div", { class: "evaluation-results" });
    for (const result of item.results) {
      const caseName = state.cases.find((entry) => entry.id === result.case_id)?.name || shortId(result.case_id);
      const details = node("details", { class: "evaluation-case" });
      const summary = node("summary", {}, badge(result.passed ? "passed" : "failed", result.passed ? "通过" : "失败"), node("span", {}, caseName), node("span", { class: "cell-mono" }, `r${result.case_revision}`));
      if (result.run_id) { const button = action("查看运行 ↗", async () => { showView("runs"); await loadRun(result.run_id); }); button.addEventListener("click", (event) => event.preventDefault()); summary.append(button); }
      details.append(summary);
      if (result.error) details.append(node("p", { class: "inline-note amber" }, result.error));
      for (const check of result.checks || []) details.append(node("div", { class: `check-result${check.passed ? "" : " failed"}` }, node("strong", {}, `${check.passed ? "✓" : "×"} ${check.kind}`), node("p", {}, check.message), node("pre", {}, json({ expected: check.expected, actual: check.actual }))));
      results.append(details);
    }
    card.append(results); return card;
  }));
}
function clearComparison(message = "选择两次评测后，点击「比较」查看逐用例变化。") {
  state.comparisonPair = null;
  replace("comparison-result", node("p", { class: "inline-note" }, message));
}
function renderComparison(comparison) {
  const baseline = $("baseline-select").value;
  const candidate = $("candidate-select").value;
  // A request may finish after the user selects another pair. Never display a
  // verdict for IDs other than the two visible selects.
  if (comparison.baseline_id !== baseline || comparison.candidate_id !== candidate) {
    clearComparison("评测选择已变化，请重新点击「比较」；上一组结果未显示。");
    return;
  }
  state.comparisonPair = { baseline, candidate };
  const box = node("div", { class: "comparison-box" }, node("div", { class: "comparison-heading" }, badge(comparison.gate, names.gate[comparison.gate] || comparison.gate), node("h3", {}, comparison.comparable ? "逐用例比较结果" : "本次结果不满足可比条件")));
  for (const reason of comparison.reasons || []) box.append(node("p", { class: "inline-note amber" }, reason));
  const columns = node("div", { class: "comparison-columns" });
  for (const [key, label] of [["regressions", "通过 → 失败"], ["improvements", "失败 → 通过"], ["unchanged", "结果未变"]]) {
    const ids = comparison[key] || []; const list = node("ul");
    for (const id of ids) list.append(node("li", {}, state.cases.find((entry) => entry.id === id)?.name || id));
    columns.append(node("div", { class: `comparison-column ${key}` }, node("h4", {}, `${label} · ${ids.length}`), ids.length ? list : node("span", {}, "—")));
  }
  box.append(columns); replace("comparison-result", box);
}
function openEvaluation() {
  const approved = state.cases.filter((item) => item.approval === "approved");
  if (!approved.length) throw new Error("请先创建并审核至少一个回归用例。");
  $("evaluation-label").value = `回归评测 ${new Date().toLocaleDateString("zh-CN")}`;
  replace("evaluation-cases", approved.map((item) => {
    const live = item.runner_config.mode === "live";
    return node("label", { class: "checkbox-label" }, node("input", { type: "checkbox", value: item.id, checked: !live, disabled: live }), node("span", {}, `${item.name} · r${item.revision}${live ? " · 真实模型：请使用 CLI evaluate --live" : ""}`));
  }));
  $("evaluation-form").querySelector('button[type="submit"]').disabled = approved.every((item) => item.runner_config.mode === "live");
  showDialog("evaluation-dialog");
}
async function refreshAll() {
  const results = await Promise.allSettled([loadStats(), loadRuns(), loadCases(), loadEvaluations()]);
  const failures = results.filter((result) => result.status === "rejected");
  if (failures.length) throw new Error(failures.map((entry) => entry.reason.message).join("；"));
}

document.querySelectorAll("[data-view]").forEach((button) => button.addEventListener("click", () => { showView(button.dataset.view); task(() => button.dataset.view === "cases" ? loadCases() : button.dataset.view === "evaluations" ? loadEvaluations() : loadRuns()); }));
document.querySelectorAll("[data-close]").forEach((button) => button.addEventListener("click", () => $(button.dataset.close).close()));
$("dismiss-error").addEventListener("click", () => { $("error-banner").hidden = true; });
$("refresh-button").addEventListener("click", (event) => task(async () => { await refreshAll(); if (state.selectedRun) await loadRun(state.selectedRun.id); toast("已刷新工作空间"); }, event.currentTarget));
$("filter-form").addEventListener("submit", (event) => { event.preventDefault(); state.offset = 0; task(loadRuns, event.submitter); });
$("previous-page").addEventListener("click", () => { state.offset = Math.max(0, state.offset - state.limit); task(loadRuns); });
$("next-page").addEventListener("click", () => { state.offset += state.limit; task(loadRuns); });
$("capture-button").addEventListener("click", () => showDialog("capture-dialog"));
$("capture-runner").addEventListener("change", populateScenarios);
$("case-runner-config").addEventListener("input", updateCaseModeNote);
$("import-button").addEventListener("click", () => showDialog("import-dialog"));
$("refresh-cases").addEventListener("click", (event) => task(loadCases, event.currentTarget));
$("evaluate-button").addEventListener("click", () => task(openEvaluation));
$("seed-button").addEventListener("click", (event) => task(async () => {
  const seed = await api("/demo/seed", { method: "POST" }); await refreshAll();
  if (seed.run_ids?.length) await loadRun(seed.run_ids[0]);
  $("baseline-select").value = seed.baseline_id || ""; $("candidate-select").value = seed.candidate_id || "";
  if (seed.comparison) renderComparison(seed.comparison);
  toast("演示已建立：包含离线执行、故障注入和可比较的退化版本");
}, event.currentTarget));
$("capture-form").addEventListener("submit", (event) => {
  event.preventDefault(); task(async () => {
    const body = { runner: $("capture-runner").value, scenario: $("capture-scenario").value, variant: $("capture-variant").value };
    if ($("capture-question").value.trim()) body.question = $("capture-question").value.trim();
    const run = await api("/capture", { method: "POST", body }); $("capture-dialog").close(); await Promise.all([loadRuns(), loadStats()]); await loadRun(run.id); toast("执行记录已保存并诊断");
  }, event.submitter);
});
$("import-form").addEventListener("submit", (event) => {
  event.preventDefault(); task(async () => {
    const file = $("import-file").files[0]; if (!file) throw new Error("请选择 JSON 文件。");
    if (file.size > 5 * 1024 * 1024) throw new Error("单个文件请小于 5 MiB。");
    const parsed = JSON.parse(await file.text()); const records = Array.isArray(parsed) ? parsed : [parsed];
    if (!records.length || records.length > 20) throw new Error("一次导入 1–20 条记录；较大数据请使用 CLI。");
    let last = null;
    for (const record of records) last = await api($("import-format").value === "relyquery" ? "/imports/relyquery" : "/runs", { method: "POST", body: record });
    $("import-dialog").close(); await Promise.all([loadRuns(), loadStats()]); if (last) await loadRun(last.id); toast(`已导入 ${records.length} 条记录`);
  }, event.submitter);
});
$("case-form").addEventListener("submit", (event) => {
  event.preventDefault(); task(async () => {
    const assertions = JSON.parse($("case-assertions").value); const runner_config = JSON.parse($("case-runner-config").value);
    if (!Array.isArray(assertions) || !assertions.length) throw new Error("断言必须是非空 JSON 数组。");
    if (!runner_config || Array.isArray(runner_config) || typeof runner_config !== "object") throw new Error("执行器配置必须是 JSON 对象。");
    const body = { name: $("case-name").value.trim(), assertions, runner_config };
    const dataset_sha256 = $("case-data-hash").value.trim().toLowerCase() || null;
    if (state.editingCase) await api(`/cases/${encodeURIComponent(state.editingCase.id)}`, { method: "PUT", body: { ...body, dataset_sha256, question: $("case-question").value.trim(), expected_revision: state.editingCase.revision } });
    else {
      const created = await api(`/runs/${encodeURIComponent(state.caseSourceRun.id)}/cases`, { method: "POST", body });
      if (created.dataset_sha256 !== dataset_sha256) await api(`/cases/${encodeURIComponent(created.id)}`, { method: "PUT", body: { dataset_sha256, expected_revision: created.revision } });
    }
    $("case-dialog").close(); await Promise.all([loadCases(), loadStats()]); showView("cases"); toast("已保存草稿，请确认预期行为后审核");
  }, event.submitter);
});
$("approve-form").addEventListener("submit", (event) => {
  event.preventDefault(); task(async () => {
    if (!$("review-confirm").checked) throw new Error("请先确认断言与数据版本。");
    await api(`/cases/${encodeURIComponent(state.approvingCase.id)}/approve`, { method: "POST", body: { reviewer: $("reviewer-name").value.trim(), expected_revision: state.approvingCase.revision } });
    $("approve-dialog").close(); await Promise.all([loadCases(), loadStats()]); toast("用例已审核，可以进入回归评测");
  }, event.submitter);
});
$("evaluation-form").addEventListener("submit", (event) => {
  event.preventDefault(); task(async () => {
    const case_ids = [...$("evaluation-cases").querySelectorAll("input:checked")].map((input) => input.value);
    if (!case_ids.length) throw new Error("请选择至少一个已审核用例。");
    const result = await api("/evaluations", { method: "POST", body: { label: $("evaluation-label").value.trim(), case_ids, variant: $("evaluation-variant").value } });
    $("evaluation-dialog").close(); await Promise.all([loadEvaluations(), loadRuns(), loadStats()]); $("candidate-select").value = result.id; clearComparison("新评测已完成。请确认基线选择，再点击「比较」查看当前版本差异。"); toast("评测已完成，当前逻辑已真正执行");
  }, event.submitter);
});
$("compare-button").addEventListener("click", (event) => task(async () => {
  const baseline = $("baseline-select").value; const candidate = $("candidate-select").value;
  if (!baseline || !candidate) throw new Error("请选择基线和候选评测。");
  if (baseline === candidate) throw new Error("请选择两次不同的评测。");
  const params = new URLSearchParams({ baseline, candidate }); renderComparison(await api(`/comparisons?${params}`));
}, event.currentTarget));
for (const id of ["baseline-select", "candidate-select"]) {
  $(id).addEventListener("change", () => clearComparison("评测选择已变化，请点击「比较」查看当前两个版本的结果。"));
}
window.addEventListener("hashchange", () => showView(location.hash.slice(1)));
window.addEventListener("beforeunload", () => { if (state.streamAbort) state.streamAbort.abort(); });

showView(location.hash.slice(1));
clearComparison();
task(async () => {
  try { await loadHealth(); }
  catch (error) { $("connection-label").textContent = "服务暂不可用"; $("connection-dot").classList.add("failed"); throw error; }
  await Promise.all([loadScenarios(), refreshAll()]);
  if (state.runs.length) await loadRun(state.runs[0].id);
});
