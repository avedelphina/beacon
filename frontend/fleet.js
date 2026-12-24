// Config templates and the fleet inventory. One of the page's scripts: index.html loads them in order and they share one global scope.
// ---- templates ----
async function renderTemplates() {
  renderRows("templates", await api.list("templates"), (t) => `
      <td>${esc(t.name)}</td>
      <td>${t.used_by.length ? esc(t.used_by.join(", ")) : '<span class="hint">—</span>'}</td>
      <td class="row-actions">
        <button class="link-btn" data-view="${esc(t.name)}">View</button>
        <button class="link-btn" data-apply="${esc(t.name)}">Apply to…</button>
      </td>`, { view: openTemplateView, apply: openTemplateApply });
}

async function openTemplateView(name) {
  document.getElementById("template-view-title").textContent = name;
  const el = document.getElementById("template-view-body");
  el.textContent = "loading…";
  openModal("template-view-modal");
  try {
    el.textContent = JSON.stringify((await api.get("templates", name)).content, null, 2);
  } catch (err) {
    el.textContent = `[error] ${err.message}`;
  }
}

let applyTemplateName = null;

async function openTemplateApply(name) {
  applyTemplateName = name;
  document.getElementById("template-apply-title").textContent = `Apply "${name}" to agents`;
  const list = document.getElementById("template-apply-list");
  list.textContent = "loading…";
  openModal("template-apply-modal");
  try {
    const [agents, tpl] = await Promise.all([api.list("agents"), api.get("templates", name)]);
    const using = new Set(tpl.used_by);
    list.innerHTML = agents.length
      ? agents.map((a) => `
        <label>
          <input type="checkbox" value="${esc(a.id)}" ${using.has(a.id) ? "checked disabled" : ""}>
          ${esc(a.id)}
          <span class="mut">${esc(a.host)}${a.profile ? " / " + esc(a.profile) : ""}${using.has(a.id) ? " — already applied" : ""}</span>
        </label>`).join("")
      : '<span class="hint">no agents</span>';
  } catch (err) {
    list.textContent = `[error] ${err.message}`;
  }
}

document.getElementById("template-apply-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const ids = [...document.querySelectorAll("#template-apply-list input:checked:not(:disabled)")].map((c) => c.value);
  if (!ids.length) { toast("Pick at least one agent."); return; }
  if (!await ask(`Add template "${applyTemplateName}" to ${ids.length} agent(s): ${ids.join(", ")}?`)) return;
  try {
    await api.applyTemplate(applyTemplateName, ids);
    closeModal("template-apply-modal");
    renderTemplates();
  } catch (err) {
    toast(err.message);
  }
});

document.querySelector('[data-tab="templates"]').addEventListener("click", renderTemplates);

// ---- fleet inventory (what each host's sync reports) ----
let fleetRows = [];
const gib = (mb) => (mb == null ? "unknown" : mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb} MB`);
const ago = (seconds) => (seconds == null ? "never" : seconds < 120 ? `${seconds} s ago`
  : seconds < 7200 ? `${Math.round(seconds / 60)} min ago` : seconds < 172800 ? `${Math.round(seconds / 3600)} h ago`
  : `${Math.round(seconds / 86400)} days ago`);

// No stamp is no evidence either way: not "never".
const backupAge = (seconds) => (seconds == null ? "unknown" : ago(seconds));

async function renderFleet() {
  try {
    fleetRows = await json("/api/inventory");
  } catch (err) {
    fleetRows = [];
    document.getElementById("fleet-summary").textContent = `Could not load: ${err.message}`;
    document.getElementById("fleet-body").innerHTML = "";
    return;
  }
  renderFleetTable();
}

// What the record declares against what the host reported. "—": the record declares nothing.
function recordCheck(drift) {
  if (drift.error) return "unknown";
  const verdicts = [drift.hermes?.status, ...Object.values(drift.settings ?? {})].filter(Boolean);
  if (!verdicts.length) return "—";
  if (verdicts.some((v) => v === "differs" || v === "missing")) return "differs";
  return verdicts.includes("unknown") ? "unknown" : "matches";
}

function driftText(drift) {
  if (drift.error) return drift.error;
  const lines = drift.hermes ? [`Hermes commit ${drift.hermes.wanted}: ${drift.hermes.status}`] : [];
  lines.push(...Object.entries(drift.settings ?? {}).map(([name, status]) => `${name}: ${status}`));
  return lines.join("\n") || "the record declares nothing to compare";
}

function renderFleetTable() {
  const flagged = fleetRows.filter((r) => r.attention.length);
  document.getElementById("fleet-summary").textContent = `${flagged.length} of ${fleetRows.length} need attention`;
  const only = document.getElementById("fleet-attention-only").checked;
  renderRows("fleet", only ? flagged : fleetRows, (r) => `
      <td>${esc(r.id)}<br><span class="hint">${esc(r.host)}${r.via ? ` · through ${esc(r.via)}` : ""}</span></td>
      <td>${r.attention.map((why) => `<span class="chip chip-warn">${esc(why)}</span>`).join(" ") || '<span class="hint">—</span>'}</td>
      <td>${statusPill(r.state)}<br><span class="hint">${esc(r.runtime ?? "")}</span></td>
      <td>${esc(r.hermes ?? "unknown")}<br><code>${esc(r.commit ?? "")}</code></td>
      <td>${esc(recordCheck(r.drift))}</td>
      <td>${r.plugins ? r.plugins.length : "unknown"}</td>
      <td>${esc(gib(r.disk_free_mb))}</td>
      <td>${esc(gib(r.mem_free_mb))}</td>
      <td class="nowrap">local ${esc(backupAge(r.backup_local_age))}<br><span class="hint">off-host ${esc(backupAge(r.backup_offhost_age))}</span></td>
      <td>${esc(ago(r.age))}</td>
      <td class="row-actions"><button class="link-btn" data-fleet="${esc(r.id)}">Details</button></td>`,
    { fleet: openFleetDetail });
}

async function openFleetDetail(id) {
  const row = fleetRows.find((r) => r.id === id);
  const plugins = document.getElementById("fleet-detail-plugins");
  const changes = document.getElementById("fleet-detail-changes");
  document.getElementById("fleet-detail-title").textContent = id;
  document.getElementById("fleet-detail-drift").textContent = driftText(row.drift);
  plugins.textContent = !row.plugins ? "unknown"
    : row.plugins.map((p) => `${p.name} ${p.version} ${p.status} (${p.source})`).join("\n") || "none installed";
  changes.textContent = "loading…";
  openModal("fleet-detail-modal");
  offerLink("fleet-detail-modal", "fleet", id);
  try {
    // A served profile has no history of its own: its gateway's is shown.
    const list = await json(`/api/agents/${encodeURIComponent(row.via ?? id)}/inventory/changes`);
    changes.textContent = list.map((c) => `${new Date(c.at * 1000).toLocaleString()}  ${c.field}: ${c.old ?? "—"} → ${c.new ?? "removed"}`)
      .join("\n") || "no change seen yet";
  } catch (err) {
    changes.textContent = `[error] ${err.message}`;
  }
}

document.getElementById("fleet-attention-only").addEventListener("change", renderFleetTable);
document.querySelector('[data-tab="fleet"]').addEventListener("click", renderFleet);
