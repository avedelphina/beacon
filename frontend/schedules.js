// Schedules (cron jobs), with their schedule said in words. One of the page's scripts: index.html loads them in order and they share one global scope.
// ---- schedules (cron jobs) ----
// Grouped as the Hermes app groups routines: what went wrong first, then what runs, then what is paused.
const SCHEDULE_GROUPS = [["attention", "Needs attention"], ["scheduled", "Scheduled"], ["paused", "Paused"]];
const scheduleGroup = (j) => !j.enabled ? "paused" : j.last_run_status === "failed" ? "attention" : "scheduled";

// The common shapes of a cron expression, in words; anything else is shown as written.
function scheduleWords(expr) {
  const [m, h, dom, mon, dow, extra] = expr.trim().split(/\s+/);
  const num = (x) => /^\d+$/.test(x ?? "");
  const every = (x) => /^\*\/\d+$/.test(x ?? "") ? x.slice(2) : null;
  if (extra !== undefined || mon !== "*") return null;
  const mm = num(m) ? m.padStart(2, "0") : null;
  if (m === "*" && h === "*" && dom === "*" && dow === "*") return "Every minute";
  if (every(m) && h === "*" && dom === "*" && dow === "*") return `Every ${every(m)} minutes`;
  if (mm && h === "*" && dom === "*" && dow === "*") return `Every hour at :${mm}`;
  if (mm && every(h) && dom === "*" && dow === "*") return `Every ${every(h)} hours at :${mm}`;
  if (!mm || !num(h)) return null;
  const at = `${h.padStart(2, "0")}:${mm}`;
  const days = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
  if (dom === "*" && dow === "*") return `Every day at ${at}`;
  if (dom === "*" && dow === "1-5") return `Weekdays at ${at}`;
  if (dom === "*" && (dow === "0,6" || dow === "6,0")) return `Weekends at ${at}`;
  if (dom === "*" && /^[0-7]$/.test(dow)) return `Every ${days[Number(dow) % 7]} at ${at}`;
  if (num(dom) && dow === "*") return `Monthly on day ${dom} at ${at}`;
  return null;
}

const agoAt = (iso) => ago(Math.max(0, Math.round((Date.now() - Date.parse(iso)) / 1000)));

function scheduleRow(j) {
  const group = scheduleGroup(j);
  const words = scheduleWords(j.schedule);
  const last = j.last_run_at ? `last ran ${agoAt(j.last_run_at)}, ${j.last_run_status || "outcome unknown"}` : "not run yet";
  // The reason a run failed is the first line its agents wrote, past the "=== agent ===" headers.
  const reason = (j.last_run_output ?? "").split("\n").find((l) => l.trim() && !l.startsWith("===")) ?? "";
  return `<article class="sched ${group}">
    <span class="sched-dot" aria-hidden="true"></span>
    <div class="sched-main">
      <div class="sched-name">${esc(j.id)} <span class="chip">${esc(j.command?.action ?? "")}</span></div>
      <div class="sched-meta">${words ? `${esc(words)} <code title="cron expression">${esc(j.schedule)}</code>` : `<code>${esc(j.schedule)}</code>`}
        ${esc(j.timezone ?? "UTC")} · ${esc((j.target_agent_ids ?? []).join(", ") || "no agents")} · ${esc(last)}</div>
      ${group === "attention" ? `<div class="sched-failed"><strong>The run ${esc(agoAt(j.last_run_at))} failed.</strong>
        <span>${esc(reason.slice(0, 200))}</span>
        <button class="link-btn" data-run="${esc(j.id)}">Retry</button><button class="link-btn" data-view="${esc(j.id)}">Details</button></div>` : ""}
    </div>
    <div class="sched-actions">
      <input type="checkbox" role="switch" class="switch" data-toggle="${esc(j.id)}" ${j.enabled ? "checked" : ""}
        aria-label="${j.enabled ? "On: click to pause" : "Paused: click to resume"}" title="${j.enabled ? "Pause" : "Resume"}">
      ${group === "attention" ? "" : `<button class="link-btn" data-run="${esc(j.id)}">Run now</button>`}
      <button class="link-btn" data-edit="${esc(j.id)}">Edit</button>
      <details class="sched-more"><summary class="link-btn" aria-label="More">⋯</summary><div>
        <button class="link-btn" data-view="${esc(j.id)}">Last output</button>
        <button class="link-btn" data-dry="${esc(j.id)}">Is it due now?</button>
        <button class="link-btn danger" data-del="${esc(j.id)}">Delete</button>
      </div></details>
    </div>
  </article>`;
}

async function renderCronJobs() {
  const jobs = await api.list("cron-jobs");
  const body = document.getElementById("cron-jobs-body");
  document.getElementById("cron-jobs-empty").hidden = jobs.length > 0;
  body.innerHTML = SCHEDULE_GROUPS.map(([group, title]) => {
    const rows = jobs.filter((j) => scheduleGroup(j) === group);
    return rows.length ? `<section class="sched-group"><h2 class="sched-title">${title} <span class="hint">${rows.length}</span></h2>
      <div class="sched-list">${rows.map(scheduleRow).join("")}</div></section>` : "";
  }).join("");
  bindActions(body, { toggle: toggleCronJob, run: runCronJobNow, dry: dryRunCronJob, view: openCronJobView, edit: editCronJob, del: deleteCronJob });
}

// The switch moves at once; a refused save puts it back and says why.
async function toggleCronJob(id, box) {
  const on = box.checked;
  try {
    const j = await api.get("cron-jobs", id);
    await api.put("cron-jobs", id, { ...j, enabled: on });
    toast(`${id} ${on ? "resumed" : "paused"}.`);
  } catch (err) {
    box.checked = !on;
    toast(err.message);
  }
  renderCronJobs();
}

function fillCronJobForm(j) {
  const f = document.getElementById("cron-job-form");
  f.id.value = j?.id ?? "";
  f.id.readOnly = !!j;
  f.schedule.value = j?.schedule ?? "";
  f.timezone.value = j?.timezone ?? "UTC";
  f.enabled.value = String(j?.enabled ?? true);
  f.action.value = j?.command?.action ?? "restart";
  f.target_agent_ids.value = (j?.target_agent_ids ?? []).join(", ");
  f.timeout.value = j?.timeout ?? "";
  f.owner.value = j?.owner ?? "";
  f.notes.value = j?.notes ?? "";
  document.getElementById("cron-job-modal-title").textContent = j ? `Edit ${j.id}` : "Add schedule";
}

document.getElementById("add-cron-job").addEventListener("click", () => {
  fillCronJobForm(null);
  openModal("cron-job-modal");
});

async function editCronJob(id) {
  fillCronJobForm(await api.get("cron-jobs", id));
  openModal("cron-job-modal");
}

async function deleteCronJob(id) {
  if (!await askDanger("Delete", `Delete the schedule ${id}?`)) return;
  await api.del("cron-jobs", id);
  renderCronJobs();
}

async function openCronJobView(id) {
  document.getElementById("cron-job-view-title").textContent = id;
  const meta = document.getElementById("cron-job-view-meta");
  const out = document.getElementById("cron-job-view-output");
  out.textContent = "loading…";
  openModal("cron-job-view-modal");
  try {
    const j = await api.get("cron-jobs", id);
    meta.textContent = [
      `enabled: ${j.enabled}`,
      `schedule: ${j.schedule} (${j.timezone ?? "UTC"})`,
      `action: ${j.command?.action ?? ""}`,
      `targets: ${(j.target_agent_ids ?? []).join(", ")}`,
      `last_run_status: ${j.last_run_status ?? "—"}`,
      j.last_run_at ? `last_run_at: ${new Date(j.last_run_at).toISOString()}` : null,
      j.owner ? `owner: ${j.owner}` : null,
      j.notes ? `notes: ${j.notes}` : null,
    ].filter(Boolean).join("\n");
    out.textContent = j.last_run_output || "No run output yet.";
  } catch (err) {
    meta.textContent = "";
    out.textContent = `[error] ${err.message}`;
  }
}

document.getElementById("cron-job-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const body = {
    id: f.id.value,
    enabled: f.enabled.value === "true",
    schedule: f.schedule.value,
    timezone: f.timezone.value || "UTC",
    command: { action: f.action.value },
    target_agent_ids: splitList(f.target_agent_ids.value),
    owner: f.owner.value.trim() || null,
    member_logs: f.member_logs.checked,
    notes: f.notes.value || null,
  };
  const timeout = f.timeout.value.trim();
  if (timeout) body.timeout = Number(timeout);
  try {
    await api.put("cron-jobs", body.id, body);
    closeModal("cron-job-modal");
    renderCronJobs();
  } catch (err) {
    toast(err.message);
  }
});

async function runCronJobNow(id, btn) {
  if (!await ask(`Run ${id} now? It acts on its agents at once.`, { ok: "Run now" })) return;
  const label = btn.textContent;  // Run now, or Retry: the button keeps its own word
  btn.disabled = true;
  btn.textContent = "running…";
  try {
    const result = await api.runCronJob(id);
    openCronJobView(id);
    if (result.status !== "ok") toast(`${id} finished: ${result.status}`);
  } catch (err) {
    toast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = label;
    renderCronJobs();
  }
}

async function dryRunCronJob(id, btn) {
  const label = btn.textContent;  // Run now, or Retry: the button keeps its own word
  btn.disabled = true;
  btn.textContent = "checking…";
  try {
    const result = await api.dryRunCronJob(id);
    toast(`"${id}" is ${result.due ? "due" : "not due"} right now (${result.schedule}).`);
  } catch (err) {
    toast(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = label;
  }
}

document.querySelector('[data-tab="cron-jobs"]').addEventListener("click", renderCronJobs);

async function fillAgentForm(a) {
  await populateHostSelect();
  const f = document.getElementById("agent-form");
  f.id.value = a?.id ?? "";
  f.id.readOnly = !!a;
  f.type.value = a?.type ?? "hermes";
  f.profile.value = a?.profile ?? "";
  f.host.value = a?.host ?? f.host.value;
  f.owner.value = a?.owner ?? "";
  f.member_logs.checked = !!a?.member_logs;
  f.notes.value = a?.notes ?? "";
  f.tags.value = (a?.tags ?? []).join(", ");
  f.templates.value = (a?.templates ?? []).join(", ");
  f.reach_endpoint.value = a?.reach?.endpoint ?? "";
  f.reach_network.value = a?.reach?.network ?? "";
  f.reach_bind.value = a?.reach?.bind ?? "";
  f.reach_board.checked = !!a?.reach?.board;
  f.reach_chat.checked = !!a?.reach?.chat;
  f.reach_chat_ids.value = (a?.reach?.chat_ids ?? []).join(", ");
  f.reach_chat_local.checked = !!a?.reach?.chat_local;
  f.reach_chat_approvals.checked = !!a?.reach?.chat_approvals;
  await loadProfiles();
  const profile = (a && agentProfiles[a.id]) || {};
  // Only what was set here is filled in; the agent's own name shows as the placeholder.
  f.display_name.value = profile.set_here ? profile.name ?? "" : "";
  f.display_name.dataset.original = f.display_name.value;
  f.display_name.placeholder = profile.set_here ? "" : profile.name ?? "the agent's own, or its id";
  f.display_avatar.value = "";
  f.remove_avatar.checked = false;
  // The record as loaded: saving must keep what the form doesn't show
  // (reach, and whatever fields come later), not rebuild the agent from scratch.
  f.dataset.original = JSON.stringify(a ?? {});
  f.desired.value = JSON.stringify(
    a?.desired ?? { install_mode: "simple", os_user: "", service: "", log_path: "", config: {}, env_keys: [] },
    null, 2
  );
  document.getElementById("agent-modal-title").textContent = a ? `Edit ${a.id}` : "Add agent";
}

document.getElementById("add-agent").addEventListener("click", async () => {
  await fillAgentForm(null);
  openModal("agent-modal");
});

async function editAgent(id) {
  // From the list, not GET /api/agents/{id}: that one resolves templates, so
  // an agent naming a deleted template would 404 exactly when it needs fixing.
  const agents = await api.list("agents");
  await fillAgentForm(agents.find((a) => a.id === id));
  openModal("agent-modal");
}

async function deleteAgent(id) {
  if (!await askDanger("Delete", `Delete Beacon's record of agent ${id}?\n\nThis does not touch the host: if the agent was deployed, its gateway keeps running with nothing tracking it. To stop and uninstall it, cancel and use Decommission instead.`)) return;
  try {
    await api.del("agents", id);
  } catch (err) {
    toast(err.message);
  }
  renderAgents();
}

document.getElementById("agent-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  let desired;
  try {
    desired = JSON.parse(f.desired.value);
  } catch {
    toast("Desired config must be valid JSON.");
    return;
  }
  const original = JSON.parse(f.dataset.original || "{}");
  const endpoint = f.reach_endpoint.value.trim();
  const body = {
    ...original,
    id: f.id.value,
    type: f.type.value,
    host: f.host.value,
    profile: f.profile.value || null,
    owner: f.owner.value || null,
    notes: f.notes.value || null,
    tags: splitList(f.tags.value),
    templates: splitList(f.templates.value),
    desired,
    // Keeps what the form doesn't show (callers, capabilities); no endpoint means not in the mesh.
    reach: endpoint ? {
      ...(original.reach ?? {}),
      endpoint,
      network: f.reach_network.value.trim() || null,
      bind: f.reach_bind.value.trim() || null,
      board: f.reach_board.checked,
      chat: f.reach_chat.checked,
      chat_local: f.reach_chat_local.checked,
      chat_approvals: f.reach_chat_approvals.checked,
      chat_ids: f.reach_chat_ids.value.split(",").map((s) => s.trim()).filter(Boolean),
    } : null,
  };
  try {
    await api.put("agents", body.id, body);
    await saveProfile(body.id, f);
    closeModal("agent-modal");
    renderAgents();
    renderTemplates();
    if (body.reach && !original.reach) openEnroll(body.id);  // a new member of the mesh: bring it in
  } catch (err) {
    toast(err.message);
  }
});
