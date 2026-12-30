// MigrationLab UI: hash-routed read-only pages over /api/*.
"use strict";

const $ = (sel, root = document) => root.querySelector(sel);
const esc = (v) => String(v).replace(/[&<>"']/g, (c) =>
  ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const unknown = (label = "unknown") => `<span class="unknown">${esc(label)}</span>`;
const val = (v, label) => (v === null || v === undefined || v === "") ? unknown(label) : esc(v);
const nr = (v) => val(v, "not recorded");
const enc = encodeURIComponent;
const short = (attemptId) => attemptId ? attemptId.split("/").pop() : null;
const fmt = (n) => new Intl.NumberFormat().format(n || 0);

async function api(path) {
  const r = await fetch(path);
  if (!r.ok) {
    const err = new Error(r.status === 404 ? "not found in the evidence store" : `${path}: ${r.status}`);
    err.status = r.status;
    throw err;
  }
  return r.json();
}
const runCache = new Map();
const getRun = (id) => {
  // A failed load is not cached, so a run ingested later opens on the next visit.
  if (!runCache.has(id)) runCache.set(id, api(`/api/run?id=${enc(id)}`).catch((err) => { runCache.delete(id); throw err; }));
  return runCache.get(id);
};
const runTools = (id) => api(`/api/runs/${enc(id)}/tools`).catch(() => null);

// ---------- Pre-runner agent tools (schema profile, dry run): never a verdict ----------

const dryRunError = (a) => a.report?.first_error || a.event?.first_error || null;
const dryRunSummary = (tools) => {
  const attempts = tools?.attempts || [];
  if (!attempts.length) return null;
  return {dry_runs: attempts.length, errors_found: attempts.filter(dryRunError).length,
          fixes: attempts.filter((a) => a.fix).length, fixes_invalid: attempts.filter((a) => a.fix_invalid).length};
};
const dryRunText = (d) => d
  ? `${d.errors_found} of ${d.dry_runs} dry run${d.dry_runs === 1 ? "" : "s"} found an error · ${d.fixes} fix${d.fixes === 1 ? "" : "es"}${d.fixes_invalid ? ` · ${d.fixes_invalid} unusable fix${d.fixes_invalid === 1 ? "" : "es"}` : ""}`
  : null;
const cellText = (v) => v === null || v === undefined ? "—" : typeof v === "object" ? JSON.stringify(v) : String(v);

function schemaProfileCard(profile) {
  if (!profile) return "";
  const cols = profile.columns || [];
  return `<section class="tool-card start-db"><header><span class="eyebrow">STARTING DATABASE · READ-ONLY PROFILE</span><h2>${esc(profile.table)} · ${fmt(profile.rows)} rows</h2><p>Measured on a throwaway copy of the start state before planning, and given to the agents. Numbers only; not runner evidence.</p></header>
    <div class="table-wrap"><table><tr><th>Column</th><th>Type</th><th>NOT NULL</th><th>Default</th><th>NULL values</th><th>Distinct non-NULL</th><th>Longest value (chars)</th></tr>
    ${cols.map((c) => `<tr><td><code>${esc(c.column)}</code></td><td>${esc(cellText(c.type))}</td><td>${c.not_null ? "yes" : "no"}</td><td>${c.default == null ? "none" : `<code>${esc(c.default)}</code>`}</td><td class="num">${esc(cellText(c.null_values))}</td><td class="num">${esc(cellText(c.distinct_non_null_values))}</td><td class="num">${"max_char_length" in c ? esc(cellText(c.max_char_length)) : "—"}</td></tr>`).join("")}</table></div>
    ${(profile.constraints || []).length ? `<p><strong>Constraints</strong></p><ul>${profile.constraints.map((x) => `<li><code>${esc(x)}</code></li>`).join("")}</ul>` : ""}
    ${(profile.indexes || []).length ? `<p><strong>Indexes</strong></p><ul>${profile.indexes.map((x) => `<li><code>${esc(x)}</code></li>`).join("")}</ul>` : ""}</section>`;
}

function probeTable(probe) {
  const cols = probe.columns_present || [];
  const head = `<p class="probe-point"><strong>${esc(probe.point || "probe")}</strong>${probe.table ? ` · <code>${esc(probe.table)}</code>` : ""}</p>`;
  if (probe.skipped) return `${head}<p class="muted">Probe skipped: ${esc(probe.skipped)}</p>`;
  if (!(probe.writes || []).length) return `${head}<p class="muted">No probe writes recorded.</p>`;
  return `${head}<div class="table-wrap"><table class="probe-table"><tr><th>Scripted write (rolled back)</th>${cols.map((c) => `<th>${esc(c)} after</th>`).join("")}</tr>
    ${probe.writes.map((w) => `<tr><td><code>${esc(w.write)}</code></td>${w.error ? `<td colspan="${Math.max(cols.length, 1)}">error: ${esc(w.error)}</td>` : cols.map((c) => `<td>${esc(cellText(w.after?.[c]))}</td>`).join("")}</tr>`).join("")}</table></div>`;
}

function dryRunPanel(a) {
  const stages = a.report?.stages || [], first = dryRunError(a);
  const fix = a.fix ? `<div class="dry-run-fix"><strong>Plan fixed after dry run</strong> <code>${esc(a.fix.parent_plan_id || "?")}</code> → <code>${esc(a.fix.plan_id || "?")}</code>
      ${a.fix.diff ? (a.fix.diff.length ? `<details><summary>Stage SQL diff</summary><pre class="sql-diff">${a.fix.diff.map((line) => `<span class="${line.startsWith("+") && !line.startsWith("+++") ? "add" : line.startsWith("-") && !line.startsWith("---") ? "del" : ""}">${esc(line)}</span>`).join("\n")}</pre></details>` : `<p class="muted">The fixed plan's stage SQL is identical; other fields changed.</p>`) : `<p class="muted">Both plan files are needed for a diff; one is missing.</p>`}</div>`
    : a.fix_invalid ? `<div class="dry-run-fix"><strong>Fix after dry run was unusable; the original plan ran.</strong> <small>${esc(a.fix_invalid.error || "")}</small></div>` : "";
  return `<details class="tool-card dry-run" ${first || a.fix ? "open" : ""}><summary><span class="eyebrow">DRY RUN · NOT A VERDICT</span> Agent-side tool on a throwaway copy, before the runner · ${first ? `first error at <code>${esc(first.stage ?? "setup")}</code>` : "no stage error"}${a.fix ? " · plan fixed" : ""}</summary>
    <p class="muted">Runs the plan's SQL and the new version's Django migration on a throwaway copy of the start state, without app servers. It is not runner evidence; the runner's checks below decide this attempt.</p>
    ${first ? `<p><strong>First error</strong> (stage <code>${esc(first.stage ?? "setup")}</code>): <code>${esc(first.error)}</code></p>` : ""}
    ${stages.length ? `<div class="table-wrap"><table><tr><th>Stage</th><th>Kind / phase</th><th>Dry-run result</th></tr>${stages.map((st) => `<tr><td><code>${esc(st.stage)}</code></td><td>${esc(st.kind || "")} / ${esc(st.phase || "")}</td><td>${esc(st.result || "")}${st.batches ? ` · ${esc(st.batches)} batch${st.batches === 1 ? "" : "es"}` : ""}${st.error ? `<br><code>${esc(st.error)}</code>` : ""}</td></tr>`).join("")}</table></div>` : `<p class="muted">Dry-run report file not recorded.</p>`}
    ${(a.report?.probes || []).length ? `<h4>Write probe</h4><p class="muted">Each scripted write runs in a rolled-back transaction and shows the value of each column afterwards. Values only; not pass or fail.</p>${a.report.probes.map(probeTable).join("")}` : ""}
    ${fix}</details>`;
}

async function renderRunTools(id) {
  const tools = await runTools(id);
  if (!tools || location.hash !== `#/run/${enc(id)}`) return;
  const start = $("#run-start-db");
  if (start && tools.schema_profile) { start.innerHTML = schemaProfileCard(tools.schema_profile); start.hidden = false; }
  for (const a of tools.attempts || []) {
    const slot = document.querySelector(`.dry-run-slot[data-attempt="${a.attempt}"]`);
    if (slot) slot.innerHTML = dryRunPanel(a);
  }
}

function verdictBadge(v) {
  if (!v) return `<span class="badge">${unknown()}</span>`;
  const u = String(v).toUpperCase();
  const cls = ["PASS", "REPRODUCED"].includes(u) ? "pass"
    : ["FAIL", "ERROR", "REFUSED"].includes(u) ? "fail" : "";
  return `<span class="badge ${cls}">${esc(v)}</span>`;
}

// v1 outcome when recorded, else the v0 status. v0 FAIL stays FAIL (cause unknown, G2).
const kindOf = (x) => (x.outcome || x.status || "").toUpperCase().replace("SKIPPED", "SKIP");
const MARKS = { PASS: "✓", FAIL: "✗", REFUSED: "⊘", ERROR: "!", SKIP: "–" };
const isBad = (x) => ["FAIL", "REFUSED", "ERROR"].includes(kindOf(x));
const countsText = (c) => c ? Object.entries(c).map(([k, n]) => `${n} ${esc(k)}`).join(" · ") : "";

// The application as the runner recorded it. Older records do not say, so it stays unknown.
const APP_NAMES = {saleor: "Saleor", tickets: "Tickets"};
const appTitle = (run) => {
  const id = run.meta?.app_id;
  return id == null ? null : Object.hasOwn(APP_NAMES, id) ? APP_NAMES[id] : String(id);
};
const isOtherApp = (run) => run.meta?.app_id != null && run.meta.app_id !== "saleor";
function appBadges(run) {
  const judge = isOtherApp(run)
    ? ` <span class="badge" title="Only this project's runner and checks judged this run. It is not a Saleor result.">${run.meta.verdict === "PASS" ? "Runner PASS, no second judge" : "no second judge"}</span>` : "";
  return `<span class="badge">application: ${val(appTitle(run))}</span>${judge}`;
}

function typeBadges(run) {
  const m = run.meta || {};
  const source = run.source_kind === "fixture" ? "recorded fixture" : "local run";
  let model;
  if (m.dev_only_model) model = `<span class="badge warn" title="${esc(m.model)}">development run</span>`;
  else if (m.model) model = `<span class="badge">live: ${esc(m.model)}</span>`;
  else model = `<span class="badge">scripted, no model</span>`;
  const v1 = (m.contract_version || "").endsWith("/v1") ? ` <span class="badge">v1 scope</span>` : "";
  return `<span class="badge">${source}</span> ${appBadges(run)} ${model}${v1}`;
}

function kv(rows) {
  return `<table class="kv">${rows.map(([k, v, title]) =>
    `<tr><th${title ? ` title="${esc(title)}"` : ""}>${esc(k)}</th><td>${v}</td></tr>`).join("")}</table>`;
}

function crumbs(parts) {
  $("#crumbs").innerHTML = parts.map(([label, href]) =>
    href ? `<a href="${href}">${esc(label)}</a>` : esc(label)).join(" › ");
}

function runHeader(run, active) {
  const id = run.run_id;
  const first = short(run.attempts[0]?.attempt_id) || "a1";
  const tabs = [["Overview", `#/run/${enc(id)}`, "overview"],
                ["Plan", `#/run/${enc(id)}/plan/${first}`, "plan"],
                ["Compatibility checks", `#/run/${enc(id)}/matrix/${first}`, "matrix"]];
  return `<section class="run-page-header"><div class="row"><h1>${esc(id)}</h1>${verdictBadge(run.meta?.verdict)}</div>
    <div class="row">${typeBadges(run)}</div>
    <nav class="tabs" aria-label="Run pages">${tabs.map(([l, h, k]) => `<a href="${h}" ${k === active ? `class="active" aria-current="page"` : ""}>${l}</a>`).join("")}</nav></section>`;
}

function attemptPills(run, page, current) {
  return `<div class="pills">${run.attempts.map((a) => {
    const s = short(a.attempt_id);
    const cls = [s === current ? "active" : "", a.ok === 0 ? "bad" : a.ok === 1 ? "ok" : ""].join(" ");
    return `<a class="pill ${cls}" href="#/run/${enc(run.run_id)}/${page}/${s}">${esc(s)} ${a.status ? "· " + esc(a.status) : ""}</a>`;
  }).join("")}</div>`;
}

const findAttempt = (run, s) => run.attempts.find((a) => short(a.attempt_id) === s);
const humanize = (value) => String(value || "unknown").replace(/^case\./, "").replace(/[._-]+/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
const stageTitle = (stage) => {
  const id = (stage?.stage_id || stage?.id || "Recorded stage").replaceAll("-", " ");
  return id.replace(/\b\w/g, (c) => c.toUpperCase());
};

const APP_VERSIONS = {"old": "Old app", "new-staged": "New app", "new-unsafe": "New app (unsafe)"};
const appLabel = (version) => APP_VERSIONS[version] || "Unknown app";
function columnLabel(column) {
  if (column === "mixed") return "Both apps, taking turns";
  const [first, last] = column.split(" -> ");
  return first === last ? `${appLabel(first)} only` : `${appLabel(first)} → ${appLabel(last)}`;
}

// ---------- rollout timeline ----------

// Built by labels.py: the planned stages, what the runner recorded, and when each app ran.
function rolloutTable(attempt) {
  const r = attempt.rollout;
  if (!r) return "";
  const n = r.steps.length;
  const lane = (label, parts) => `<tr><th scope="row">${label}</th>${parts.filter(([span]) => span > 0).map(([span, text, cls]) => `<td colspan="${span}" class="lane ${cls}">${text}</td>`).join("")}</tr>`;
  return `<div class="table-wrap"><table class="rollout">
    <tr><th scope="row">Step</th>${r.steps.map((s, i) => `<th scope="col" title="${esc(s.id)}">${i + 1}. ${esc(s.label)}</th>`).join("")}</tr>
    ${lane("Old app", [[r.old_stops, "Running", "old"], [n - r.old_stops, "Stopped", "off"]])}
    ${lane("New app", [[r.new_starts, "Not started", "off"], [n - r.new_starts, "Running", "new"]])}
    <tr><th scope="row">Runner found</th>${r.steps.map((s) => `<td class="step ${s.tone}">${esc(s.result)}</td>`).join("")}</tr>
  </table></div>${r.elsewhere ? `<p class="muted">${r.elsewhere} more failed check${r.elsewhere === 1 ? "" : "s"} did not belong to one step.</p>` : ""}`;
}

// The home page opens with one recorded failure and its repair, when that example is loaded.
const EXAMPLE_RUN = "agent-repair-move-columns";
async function exampleSection() {
  const run = await getRun(EXAMPLE_RUN).catch(() => null);
  const intro = `<header class="page-head"><h1>Test a database change while the old and new app are both running</h1><p>In a rolling deploy, two versions of an app share one database. MigrationLab runs a migration plan step by step on a throwaway database, checks both versions at each step, and shows what breaks.</p></header>`;
  if (!run) return intro;
  return `${intro}<section class="card example"><h2>A recorded example</h2>
    <p>The change moves two columns to a new table. A model wrote the plan, and the runner tested it.</p>
    ${run.attempts.map((a, i) => `<h3>${i ? "Repaired plan" : "First plan"} ${verdictBadge(a.status)}</h3>
      ${a.failures?.length ? `<p>${esc(a.failures[0].title || a.failures[0].check_name)}.</p>` : ""}${rolloutTable(a)}`).join("")}
    <p><a class="button" href="#/run/${enc(EXAMPLE_RUN)}">See what broke and how it was fixed</a></p>
    <p class="muted">A pass covers only the recorded data, versions and checks.</p></section>`;
}

// ---------- pages ----------

async function pageRuns() {
  crumbs([["Runs"]]);
  const { runs } = await api("/api/runs");
  const rows = runs.map((d) => {
    const search = `${d.run_id} ${d.verdict || ""} ${d.source_kind} ${d.model || "scripted"}`.toLowerCase();
    return `<tr class="link run-row" data-href="#/run/${enc(d.run_id)}" data-search="${esc(search)}" data-verdict="${esc(d.verdict || "")}" data-kind="${esc(d.source_kind)}">
      <td><input type="checkbox" class="pick" value="${esc(d.run_id)}" aria-label="Select ${esc(d.run_id)} for compare" ${isOtherApp({meta: d}) ? `disabled title="Comparisons cover Saleor reviews only"` : ""}></td>
      <td><a href="#/run/${enc(d.run_id)}"><strong>${esc(d.run_id)}</strong></a><small class="cell-sub">${d.attempt_count} attempt${d.attempt_count === 1 ? "" : "s"}</small></td>
      <td>${verdictBadge(d.verdict)}</td><td>${typeBadges({source_kind: d.source_kind, meta: {model: d.model, app_id: d.app_id, verdict: d.verdict}})}</td>
      <td>${d.elapsed_s == null ? "—" : `${nr(d.elapsed_s)} s`}</td><td>${d.checks_total ?? "—"}</td><td>${d.checks_failed ?? "—"}</td><td><a class="open-run-link" href="#/run/${enc(d.run_id)}">Open <b aria-hidden="true">→</b></a></td></tr>`;
  }).join("");
  return `<header class="page-head"><h2>Recorded runs</h2><p>Open a run to see its plan, its compatibility checks and every attempt. The outcome comes from the runner, not from a model.</p></header>
    <div class="filterbar"><input id="run-search" type="search" placeholder="Search by run ID, model, source, or verdict" aria-label="Search runs">
      <select id="verdict-filter" aria-label="Filter by verdict"><option value="">All outcomes</option><option>PASS</option><option>FAIL</option><option>INCOMPLETE</option><option>REPRODUCED</option><option>ERROR</option></select>
      <select id="kind-filter" aria-label="Filter by source"><option value="">All sources</option><option value="fixture">Recorded fixtures</option><option value="local_run">Local runs</option></select></div>
    <div class="card table-wrap runs-card"><table>
      <tr><th scope="col"><span class="sr-only">Compare</span></th><th scope="col">review</th><th scope="col">recorded outcome</th><th scope="col">source & model</th><th scope="col">elapsed</th><th scope="col">checks</th><th scope="col" title="Includes every recorded attempt; the outcome column is the final recorded verdict.">failed checks*</th><th scope="col"><span class="sr-only">Open</span></th></tr>
      ${rows || `<tr><td colspan="8" class="muted">No finished runs in examples/ or runs/.</td></tr>`}
    </table></div>
    <p class="muted">* Counts failures in every recorded attempt. The outcome is the final one.</p>
    <div class="row"><button id="compare" disabled>Compare selected</button><span id="compare-selection" class="muted" role="status">Tick two runs to see them side by side.</span></div>`;
}

function filterRuns() {
  const q = ($("#run-search")?.value || "").toLowerCase();
  const verdict = $("#verdict-filter")?.value || "";
  const kind = $("#kind-filter")?.value || "";
  document.querySelectorAll(".run-row").forEach((row) => {
    row.hidden = !(row.dataset.search.includes(q) && (!verdict || row.dataset.verdict === verdict) && (!kind || row.dataset.kind === kind));
  });
}

function updateCompareSelection() {
  const picked = [...document.querySelectorAll(".pick:checked")].map((box) => box.value);
  const button = $("#compare");
  button.disabled = picked.length !== 2;
  button.onclick = () => { location.hash = `#/compare/${picked.map(enc).join("/")}`; };
  $("#compare-selection").textContent = picked.length === 2 ? "Ready to compare." : `${picked.length} selected. Tick exactly two runs.`;
}

async function pageOverview(id) {
  const run = await getRun(id);
  crumbs([["Runs", "#/"], [id]]);
  setTimeout(() => renderRunTools(id), 0);
  const m = run.meta || {};
  const intent = (attempt) => {
    const plan = attempt.plans?.[0]?.body || {};
    return plan.summary || plan.write_consistency || plan.revision_notes || "No plan summary was recorded for this attempt.";
  };
  const stageIds = (attempt) => (attempt.plans?.[0]?.body?.stages || []).map((stage) => stage.id || stage.kind).filter(Boolean);
  const planDelta = (attempt, previous) => {
    if (!previous) return ["Initial recorded plan; there is no earlier attempt to compare."];
    const before = new Set(stageIds(previous)), after = new Set(stageIds(attempt));
    const added = [...after].filter((stage) => !before.has(stage));
    const removed = [...before].filter((stage) => !after.has(stage));
    const notes = attempt.plans?.[0]?.body?.revision_notes;
    const changes = [];
    if (notes) changes.push(notes);
    if (added.length) changes.push(`Added stage${added.length === 1 ? "" : "s"}: ${added.map((stage) => stageTitle({stage_id: stage})).join(", ")}.`);
    if (removed.length) changes.push(`Removed stage${removed.length === 1 ? "" : "s"}: ${removed.map((stage) => stageTitle({stage_id: stage})).join(", ")}.`);
    if (!changes.length && intent(attempt) !== intent(previous)) changes.push("The plan summary changed; stage IDs stayed the same.");
    return changes.length ? changes : ["No structural plan change was recorded between these attempts."];
  };
  const assessment = (attempt, previous) => {
    if (attempt.ok === 1) return {tone: "verified", title: "All recorded checks passed", detail: "This covers only the checks, data and versions of this run."};
    if (!previous) return {tone: "initial", title: "First runner result", detail: "Later attempts are compared with this one."};
    if (attempt.checks_total !== previous.checks_total) return {tone: "coverage", title: "Different recorded check coverage", detail: "The runner executed a different number of checks, so failed-check counts are not directly comparable."};
    if (attempt.checks_failed < previous.checks_failed) return {tone: "partial", title: "Fewer recorded failed checks", detail: `The count changed from ${previous.checks_failed} to ${attempt.checks_failed}; inspect the named checks before treating this as a fix.`};
    if (attempt.checks_failed > previous.checks_failed) return {tone: "regressed", title: "More recorded failed checks", detail: `The count changed from ${previous.checks_failed} to ${attempt.checks_failed} with the same recorded check count.`};
    return {tone: "unchanged", title: "Same recorded failure count", detail: "The count did not change under the same recorded check coverage."};
  };
  const story = run.attempts.map((a, index) => {
    const s = short(a.attempt_id);
    const cause = a.claims.find((c) => c.role === "tester-report" && c.kind === "suspected_cause");
    const compare = assessment(a, run.attempts[index - 1]);
    const failures = a.failures || [];
    const failureRow = (f) => `<li><a href="#/obs/${enc(f.observation_id)}">${esc(f.title || f.check_name)}</a>${f.outcome === "refused" ? ` <span class="badge">refused</span>` : ""}${f.why ? `<p>${esc(f.why)}</p>` : ""}<code>${esc(f.check_name)}</code></li>`;
    return `<article class="card attempt ${compare.tone}"><header><div><h3>Attempt ${esc(s)} ${verdictBadge(a.status)}</h3><p>${esc(compare.title)}</p></div><div class="story-links"><a href="#/run/${enc(id)}/plan/${s}">Open plan</a><a href="#/run/${enc(id)}/matrix/${s}">Compatibility checks</a></div></header>${rolloutTable(a)}<div class="dry-run-slot" data-attempt="${esc(String(s).replace(/^a/, ""))}"></div><div class="story-grid"><section><h4>Proposed plan</h4><p>${esc(intent(a))}</p><small>A proposal, not evidence.</small></section><section><h4>What changed</h4><ul>${planDelta(a, run.attempts[index - 1]).map((change) => `<li>${esc(change)}</li>`).join("")}</ul></section><section class="runner-observed"><h4>Runner result</h4><strong>${a.outcome_counts ? esc(countsText(a.outcome_counts)) : `${a.checks_total} checks · ${a.checks_failed} failed`}</strong><p>${esc(compare.detail)}</p>${a.halted ? `<small>Stopped: ${esc(a.halted)}</small>` : ""}</section></div>${failures.length ? `<section class="failure-diagnosis"><h4>What broke, as the runner recorded it</h4><ol>${failures.slice(0, 5).map(failureRow).join("")}</ol>${failures.length > 5 ? `<details><summary>${failures.length - 5} more failed checks</summary><ol start="6">${failures.slice(5).map(failureRow).join("")}</ol></details>` : ""}</section>` : ""}${cause ? `<details class="story-diagnosis"><summary>The agent’s own diagnosis (a claim, not evidence)</summary><p>${esc(cause.text)}</p></details>` : ""}</article>`;
  }).join("");
  const man = run.manifest;
  const requested = m.scenario || run.runner_notes?.find((note) => note.kind === "scenario")?.title;
  return `${runHeader(run, "overview")}<section id="run-start-db" hidden></section>
    <p class="requested"><strong>Requested change:</strong> ${requested ? esc(requested) : unknown("not recorded in this run")}</p>
    <section class="attempts" aria-label="Attempts">${story || `<p class="muted">No attempt records were saved for this run.</p>`}</section>
    ${man ? `<details><summary>Fixture notes</summary><p>${val(man.note)}</p>
      <ul>${(man.sanitization || []).map((s) => `<li>${esc(s)}</li>`).join("")}</ul></details>` : ""}`;
}

async function pagePlan(id, s) {
  const run = await getRun(id);
  crumbs([["Runs", "#/"], [id, `#/run/${enc(id)}`], [`Plan ${s}`]]);
  const a = findAttempt(run, s);
  if (!a) return `${runHeader(run, "plan")}<p>${unknown("no such attempt")}</p>`;
  const plan = a.plans[0];
  let body;
  if (!plan) body = `<p>${unknown("no plan recorded for this attempt")}</p>`;
  else {
    const b = plan.body || {};
    body = `<p><code>${esc(plan.plan_id)}</code></p>
      ${b.summary ? `<p>${esc(b.summary)}</p>` : ""}
      ${b.revision_notes ? `<div class="card"><strong>Revision notes</strong><p>${esc(b.revision_notes)}</p></div>` : ""}
      <h2>Stages</h2>
      <ol class="stages">${(b.stages || []).map((st) => `<li>
        <code>${esc(st.id)}</code> <span class="badge">${esc(st.kind)}${st.phase ? " · " + esc(st.phase) : ""}</span>
        ${(st.sql || []).length ? `<details><summary>SQL</summary><pre>${esc(st.sql.join("\n\n"))}</pre></details>` : ""}
      </li>`).join("")}</ol>`;
  }
  const executed = a.stages.map((x) => esc(x.stage_id)).join(" → ");
  return `${runHeader(run, "plan")}${attemptPills(run, "plan", s)}${body}
    <h2>Executed</h2><p>${executed || unknown("no stage events")}</p>`;
}

async function pageMatrix(id, s) {
  const run = await getRun(id);
  crumbs([["Runs", "#/"], [id, `#/run/${enc(id)}`], [`Compatibility checks ${s}`]]);
  const a = findAttempt(run, s);
  if (!a) return `${runHeader(run, "matrix")}<p>${unknown("no such attempt")}</p>`;
  const m = await api(`/api/matrix?run=${enc(id)}&attempt=${enc(a.attempt_id)}`);
  const readableCheck = (check) => humanize(String(check || "").replace(/^case\./, ""));
  const failures = m.rows.filter(isBad);
  const passes = m.rows.filter((row) => kindOf(row) === "PASS").length;
  const grid = (rows, title) => {
    if (!rows.length) return `<p class="muted">No app-level cases with step scope in this attempt.</p>`;
    let body = "", last;
    for (const r of rows) {
      if (r.stage_id !== last) {
        body += `<tr class="stage-row"><td colspan="${m.columns.length + 1}">${val(r.stage_id)}</td></tr>`;
        last = r.stage_id;
      }
      body += `<tr><td title="${esc(r.label)}"><strong>${esc(readableCheck(r.check_name))}</strong><small>${esc(r.label)}</small></td>${
        m.columns.map((c) => `<td class="cell">${c === r.column
          ? `<button class="mark ${esc(kindOf(r))}" data-obs="${esc(r.observation_id)}" aria-label="${esc(r.outcome || r.status)}: open evidence" title="${esc(r.outcome || r.status)}">${MARKS[kindOf(r)] || "?"}</button>`
          : `<span class="dot">·</span>`}</td>`).join("")}</tr>`;
    }
    return `<section class="compat-detail"><h2>${title}</h2><div class="table-wrap"><table class="matrix">
      <tr><th>Compatibility check</th>${m.columns.map((c) => `<th class="col">${esc(columnLabel(c))}</th>`).join("")}</tr>
      ${body}</table>
      </div><p class="legend">✓ passed, ✗ failed, · not tested on that path. A check that stopped early lists only the steps that ran. Open a result to see its evidence.</p></section>`;
  };
  const failureCards = failures.slice(0, 6).map((row) => `<button class="compat-failure" data-obs="${esc(row.observation_id)}"><strong>${esc(row.label)}</strong><small>${esc(readableCheck(row.check_name))} · ${esc(stageTitle({stage_id: row.stage_id}))}</small><b>Open evidence</b></button>`).join("");
  const dbBad = m.db_checks.filter(isBad);
  const dbPass = m.db_checks.filter((d) => kindOf(d) === "PASS").length;
  const dbSkip = m.db_checks.filter((d) => kindOf(d) === "SKIP").length;
  const outcome = a.status || run.meta?.verdict || "not recorded";
  const caseNames = new Set(m.rows.map((row) => row.check_name));
  const otherFailures = [...new Set([...dbBad.map((d) => d.check_name), ...(a.failed || []).filter((name) => !caseNames.has(name))])];
  const overview = `<section class="compat-summary-grid"><article class="${outcome === "PASS" ? "success" : "problem"}"><span>Attempt ${esc(s)}</span><strong>${esc(outcome)}</strong><small>The runner's outcome over all its checks. A clean table below does not override a failed attempt outcome.</small></article><article class="${failures.length ? "problem" : "success"}"><span>App checks</span><strong>${failures.length ? `${failures.length} not passed` : "None failed"}</strong><small>${passes} passed. A gray dot means that path was not tested.</small></article><article class="${otherFailures.length ? "problem" : "success"}"><span>Other runner checks</span><strong>${otherFailures.length ? `${otherFailures.length} not passed` : "None failed"}</strong><small>${otherFailures.length ? esc(otherFailures.join(", ")) : "Stages, data preservation and the check before old columns are removed."}</small></article></section>`;
  const answer = failures.length ? `<h2>What broke</h2><div class="compat-failure-grid">${failureCards}</div>` : "";
  const db = m.db_checks.length ? `<h2>Other checks</h2>
    <p class="muted">${dbPass} passed${dbSkip ? `, ${dbSkip} skipped` : ""}${dbBad.length ? `, ${dbBad.length} not passed:` : ""}</p>
    <div class="chips">${dbBad.map((d) =>
      `<a class="chip ${esc(kindOf(d))}" href="#/obs/${enc(d.observation_id)}">${MARKS[kindOf(d)] || ""} ${esc(d.check_name)} (${val(d.stage_id)})</a>`).join("")}</div>
    <details><summary>Show all</summary><div class="chips">${m.db_checks.map((d) =>
      `<a class="chip ${esc(kindOf(d))}" href="#/obs/${enc(d.observation_id)}">${esc(d.check_name)}</a>`).join("")}</div></details>` : "";
  const details = grid(m.rows, "All app checks");
  return `${runHeader(run, "matrix")}${attemptPills(run, "matrix", s)}${overview}${answer}${details}${db}`;
}

async function pageEvidence(oid) {
  const o = await api(`/api/observation?id=${enc(oid)}`);
  if (!o) return `<p>${unknown("observation not found")}</p>`;
  const s = short(o.attempt_id);
  crumbs([["Runs", "#/"], [o.run_id, `#/run/${enc(o.run_id)}`],
          ...(s ? [[`Compatibility checks ${s}`, `#/run/${enc(o.run_id)}/matrix/${s}`]] : []), [o.check_name]]);
  const hist = await api(`/api/history?check=${enc(o.check_name)}`);
  const steps = o.steps.length ? `<div class="table-wrap"><table>
      <tr><th>#</th><th>app</th><th>op</th><th>ok</th><th>value / error</th></tr>
      ${o.steps.map((st) => `<tr><td>${st.step}</td><td>${val(st.app_version)}</td><td>${val(st.op)}</td>
        <td>${st.ok === 1 ? "✓" : st.ok === 0 ? "✗" : unknown()}</td>
        <td>${st.error ? esc(st.error) : st.value == null ? "" : `<code>${esc(st.value)}</code>`}</td></tr>`).join("")}
    </table></div>` : `<p class="muted">No steps (database- or runner-level check).</p>`;
  const others = hist.rows.filter((h) => h.observation_id !== o.observation_id);
  const json = (x) => x == null ? unknown() : `<code>${esc(JSON.stringify(x))}</code>`;
  const v1 = o.scope_source === "recorded_v1";
  const rows = [
    ["run", val(o.run_id)], ["attempt", val(s)], ["plan", val(o.plan_id)], ["stage", val(o.stage_id)],
    ["outcome", o.outcome ? verdictBadge(o.outcome) : unknown(),
      "v0 FAIL does not distinguish failed assertion, runner refusal and execution error (contracts G2)"],
  ];
  if (v1) rows.push(
    ["check type", val(o.check_type)],
    ["app scope (runner)", val(o.app_scope, "none")],
    ["app commit", json(o.app_commit)],
    ["database snapshot", val(o.database_snapshot_id)],
    ["expected", json(o.expected)], ["observed", json(o.observed)]);
  rows.push(
    ["schema state", json(o.schema_state)],
    ["defined by / executed by", `${val(o.definition_provenance)} / ${val(o.executed_by)}`],
    ["scope source", val(o.scope_source)]);
  return `<div class="row"><h1><code>${esc(o.check_name)}</code></h1>${verdictBadge(o.outcome || o.status)}</div>
    <div class="card">${kv(rows)}</div>
    <h2>Steps</h2>${steps}
    ${o.error ? `<h2>Error</h2><pre>${esc(o.error)}</pre>` : ""}
    <details><summary>Recorded line</summary><pre>${esc(JSON.stringify(o.raw, null, 2))}</pre></details>
    ${others.length ? `<h2>Same check elsewhere</h2><div class="table-wrap"><table>
      <tr><th>run</th><th>attempt</th><th>stage</th><th>status</th></tr>
      ${others.map((h) => `<tr class="link" data-href="#/obs/${enc(h.observation_id)}"><td>${esc(h.run_id)}</td>
        <td>${val(short(h.attempt_id))}</td><td>${val(h.stage_id)}</td><td>${verdictBadge(h.status)}</td></tr>`).join("")}
    </table></div>` : ""}`;
}

async function pageCompare(a, b) {
  crumbs([["Runs", "#/"], ["Compare"]]);
  const runs = await Promise.all([getRun(a), getRun(b)]);
  if (runs.some(isOtherApp)) {
    return `<h1>These runs are not compared</h1><p>Comparisons cover Saleor reviews only. Open each run on its own:</p><ul>${runs.map((run) =>
      `<li><a href="#/run/${enc(run.run_id)}">${esc(run.run_id)}</a> ${appBadges(run)}</li>`).join("")}</ul>`;
  }
  const tools = await Promise.all([runTools(a), runTools(b)]);
  const [left, right] = runs.map((run) => run.meta?.scenario);
  const warning = !left || !right ? "At least one run did not record its scenario, so these may be different changes."
    : left !== right ? "These runs are for different schema changes, so their results do not compare." : "";
  const row = (label, cell) => `<tr><th scope="row">${label}</th>${runs.map((run, i) => `<td>${cell(run, i)}</td>`).join("")}</tr>`;
  const names = (attempt) => attempt.failed?.length ? `<div class="chips">${attempt.failed.map((name) => `<code class="chip">${esc(name)}</code>`).join("")}</div>` : "";
  const attempts = (run) => run.attempts.map((x) => `<section><strong>${esc(short(x.attempt_id))}</strong> ${verdictBadge(x.status)} ${x.checks_failed} of ${x.checks_total} checks failed
      ${x.halted ? `<p class="muted">Stopped: ${esc(x.halted)}</p>` : ""}${names(x)}</section>`).join("") || unknown("not recorded");
  return `<header class="page-head"><h1>Compare two runs</h1><p>Two recorded runs side by side. This does not show that one approach is better.</p></header>
    ${warning ? `<div class="notice">${warning}</div>` : ""}
    <div class="card table-wrap"><table class="compare">
      <tr><td></td>${runs.map((run) => `<th scope="col"><a href="#/run/${enc(run.run_id)}">${esc(run.run_id)}</a></th>`).join("")}</tr>
      ${row("Final outcome", (run) => verdictBadge(run.meta?.verdict))}
      ${row("Scenario", (run) => nr(run.meta?.scenario))}
      ${row("Approach", (run) => nr(run.meta?.topology))}
      ${row("Source and model", typeBadges)}
      ${row("Dry runs (not a verdict)", (run, i) => { const dry = dryRunText(dryRunSummary(tools[i])); return dry ? esc(dry) : unknown("none recorded"); })}
      ${row("Attempts", attempts)}
    </table></div>`;
}

// ---------- evidence drawer ----------

let drawerOpener = null;  // focus goes back here when the drawer closes
async function openEvidence(oid) {
  drawerOpener = document.activeElement;
  const drawer = $("#evidence-drawer");
  const backdrop = $("#drawer-backdrop");
  const content = $("#drawer-content");
  content.innerHTML = `<div class="drawer-loading">Loading recorded evidence...</div>`;
  drawer.classList.add("open"); drawer.setAttribute("aria-hidden", "false"); backdrop.hidden = false;
  $("#drawer-close").focus();
  try {
    const o = await api(`/api/observation?id=${enc(oid)}`);
    const steps = o.steps.length ? `<div class="drawer-steps">${o.steps.map((s) => `<div class="drawer-step ${s.ok === 1 ? "ok" : s.ok === 0 ? "bad" : ""}"><span>${s.ok === 1 ? "✓" : s.ok === 0 ? "×" : "—"}</span><div><strong>${val(s.app_version)} / ${val(s.op)}</strong><small>${s.error ? esc(s.error) : s.value == null ? "No value recorded" : esc(s.value)}</small></div></div>`).join("")}</div>` : `<p class="muted">Database- or runner-level check; no app steps recorded.</p>`;
    const expected = o.expectation ?? o.raw?.expected ?? o.raw?.msg;
    const observed = o.outcome ?? o.error ?? o.raw?.observed ?? (o.raw?.old_alive !== undefined ? `old_alive=${o.raw.old_alive}` : null);
    const versions = o.app_versions?.length ? o.app_versions.join(", ") : null;
    content.innerHTML = `<div class="row drawer-title"><h2>${esc(o.check_name)}</h2>${verdictBadge(o.status)}</div>
      <div class="scope-grid"><div><span>Attempt</span><strong>${val(short(o.attempt_id))}</strong></div><div><span>Stage</span><strong>${val(o.stage_id)}</strong></div><div><span>Application version</span><strong>${val(versions, "not recorded")}</strong></div><div><span>Application commit</span><strong>${val(o.raw?.application_commit, "not recorded")}</strong></div><div><span>Schema fingerprint</span><strong>${val(o.raw?.schema_fingerprint ?? o.schema_state, "not recorded")}</strong></div><div><span>Snapshot ID</span><strong>${val(o.raw?.snapshot_id, "not recorded")}</strong></div><div><span>Scope</span><strong>${val(o.scope_source)}</strong></div><div><span>Provenance</span><strong>${val(o.executed_by)}</strong></div></div>
      <div class="evidence-outcomes"><div><span>Expected result</span><p>${val(expected, "not recorded")}</p></div><div><span>Observed result</span><p>${val(observed, "not recorded")}</p></div></div>
      <h3>Step trace</h3>${steps}${o.error ? `<h3>Error</h3><pre>${esc(o.error)}</pre>` : ""}
      <details><summary>Raw observation</summary><pre>${esc(JSON.stringify(o.raw, null, 2))}</pre></details>
      <div class="row"><a class="button ghost drawer-link" href="#/obs/${enc(o.observation_id)}">Open full evidence page</a>${o.raw?.log_link ? `<a class="button ghost drawer-link" href="${esc(o.raw.log_link)}">Open log</a>` : `<span class="muted drawer-link">Log link not recorded</span>`}</div>`;
  } catch (err) { content.innerHTML = `<div class="notice">Failed to load evidence: ${esc(err.message)}</div>`; }
}

function closeDrawer() {
  if (!$("#evidence-drawer").classList.contains("open")) return;
  $("#evidence-drawer").classList.remove("open");
  $("#evidence-drawer").setAttribute("aria-hidden", "true");
  $("#drawer-backdrop").hidden = true;
  drawerOpener?.focus();
}

// ---------- router ----------

const routeParts = () => location.hash.replace(/^#\/?/, "").split("/").filter(Boolean).map(decodeURIComponent);

async function route() {
  const parts = routeParts();
  const view = $("#view");
  closeDrawer();
  try {
    let html;
    if (!parts.length) html = (await Promise.all([exampleSection(), pageRuns()])).join("");
    else if (parts[0] === "run" && parts.length === 2) html = await pageOverview(parts[1]);
    else if (parts[0] === "run" && parts[2] === "plan") html = await pagePlan(parts[1], parts[3] || "a1");
    else if (parts[0] === "run" && parts[2] === "matrix") html = await pageMatrix(parts[1], parts[3] || "a1");
    else if (parts[0] === "obs") html = await pageEvidence(parts.slice(1).join("/"));
    else if (parts[0] === "compare" && parts.length === 3) html = await pageCompare(parts[1], parts[2]);
    else { crumbs([["Runs", "#/"]]); html = `<p>Page not found. <a href="#/">Back to runs</a></p>`; }
    view.innerHTML = html;
    window.scrollTo(0, 0);
  } catch (err) {
    view.innerHTML = err.status === 404
      ? `<div class="card"><p><b>${esc(parts[1] || parts.join("/"))}</b> is not in the evidence store. A run appears once its directory has a summary.json; reload after it finishes, or <a href="#/">browse recorded runs</a>.</p></div>`
      : `<div class="card">Failed to load: ${esc(err.message)}</div>`;
  }
}

document.addEventListener("click", (ev) => {
  const obs = ev.target.closest("[data-obs]");
  if (obs) { openEvidence(obs.dataset.obs); return; }
  if (ev.target.closest("#drawer-close") || ev.target.id === "drawer-backdrop") { closeDrawer(); return; }
  if (ev.target.closest("#theme-toggle")) {
    const root = document.documentElement;
    root.dataset.theme = root.dataset.theme === "light" ? "dark" : "light";
    try { localStorage.setItem("migrationlab-theme", root.dataset.theme); } catch (e) { /* storage blocked */ }
    syncThemeToggle(); return;
  }
  if (ev.target.closest("a, input, button, summary")) return;
  const row = ev.target.closest("[data-href]");
  if (row) location.hash = row.dataset.href;
});
document.addEventListener("change", (ev) => {
  if (["verdict-filter", "kind-filter"].includes(ev.target.id)) filterRuns();
  else if (ev.target.classList.contains("pick")) updateCompareSelection();
});
document.addEventListener("input", (ev) => { if (ev.target.id === "run-search") filterRuns(); });
document.addEventListener("keydown", (ev) => { if (ev.key === "Escape") closeDrawer(); });
window.addEventListener("hashchange", route);
function syncThemeToggle() {
  const button = document.querySelector("#theme-toggle");
  if (!button) return;
  const dark = document.documentElement.dataset.theme === "dark";
  button.textContent = dark ? "☀" : "☾";
  button.setAttribute("aria-label", dark ? "Use light theme" : "Use dark theme");
  button.title = dark ? "Use light theme" : "Use dark theme";
}
document.documentElement.dataset.theme = (() => { try { return localStorage.getItem("migrationlab-theme"); } catch (e) { return null; } })() || "light";
syncThemeToggle();
route();
