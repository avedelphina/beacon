// The access policy. One of the page's scripts: index.html loads them in order and they share one global scope.
// ---- policy ----
let policyHash = "";

function policyMatrixHtml(grid, added = [], removed = []) {
  const ids = Object.keys(grid).sort();
  if (!ids.length) return '<p class="empty">No agents with a reach block.</p>';
  const isAdded = (c, t) => added.some(([a, b]) => a === c && b === t);
  const wasRemoved = (c, t) => removed.some(([a, b]) => a === c && b === t);
  const cell = (c, t) => {
    if (c === t) return '<td class="pm-self">·</td>';
    if (grid[c].includes(t)) return `<td class="pm-yes${isAdded(c, t) ? " pm-new" : ""}">${isAdded(c, t) ? "+" : "yes"}</td>`;
    return `<td class="pm-no${wasRemoved(c, t) ? " pm-gone" : ""}">${wasRemoved(c, t) ? "−" : ""}</td>`;
  };
  return `<table class="policy-matrix"><thead><tr><th>caller ↓ / target →</th>${ids.map((i) => `<th>${esc(i)}</th>`).join("")}</tr></thead><tbody>${
    ids.map((c) => `<tr><th>${esc(c)}</th>${ids.map((t) => cell(c, t)).join("")}</tr>`).join("")}</tbody></table>`;
}

function showPolicyResult(r, extra = "") {
  const out = document.getElementById("policy-result");
  const parts = [];
  r.errors.forEach((e) => parts.push(`<div class="finding critical"><span class="sev"></span><span class="summary">${esc(e)}</span></div>`));
  r.problems.forEach((p) => parts.push(`<div class="finding warn"><span class="sev"></span><span class="summary">${esc(p)}</span></div>`));
  if (!r.errors.length) {
    const restarts = r.restarts.length ? `Restarts on next sync: ${r.restarts.map(esc).join(", ")}.` : "No agent restarts.";
    parts.push(`<p>${r.added.length} call path(s) added (+), ${r.removed.length} removed (−). ${restarts}${extra}</p>`);
  }
  out.innerHTML = parts.join("");
  document.getElementById("policy-matrix-wrap").innerHTML = r.matrix ? policyMatrixHtml(r.matrix, r.added, r.removed) : "";
  document.getElementById("policy-health-wrap").innerHTML = r.health ? policyHealthHtml(r.health) : "";
}

// What each agent ends up with from the policy's `health` list.
function policyHealthHtml(health) {
  const ids = Object.keys(health).sort();
  if (!ids.length) return "";
  const span = (s) => s == null ? "never" : s % 86400 === 0 ? `${s / 86400} d` : s % 3600 === 0 ? `${s / 3600} h` : `${Math.round(s / 60)} min`;
  return `<table class="policy-health"><thead><tr><th>agent</th><th>self-healing</th><th>tell people after</th><th>mailbox holds</th><th>card reminder after</th><th>sync self-update</th></tr></thead><tbody>${
    ids.map((id) => `<tr><td>${esc(id)}</td><td>${health[id].heal ? "on" : "off"}</td><td>${esc(span(health[id].quiet_after))}</td><td>${esc(span(health[id].mailbox_ttl))}</td><td>${esc(span(health[id].remind_after))}</td><td>${health[id].update_sync ? "on" : "off"}</td></tr>`).join("")
  }</tbody></table>`;
}

async function renderPolicyTags() {
  const el = document.getElementById("policy-tags");
  const agents = (await api.list("agents")).filter((a) => a.reach);
  const tags = uniqueTags(agents);
  const untagged = agents.filter((a) => !tagsOf(a).length);
  const group = (title, members) => `<div class="tag-group"><span class="chip">${esc(title)}</span> ${members.map((a) => esc(a.id)).join(", ") || "–"}</div>`;
  el.innerHTML = (tags.map((t) => group(t, agents.filter((a) => tagsOf(a).includes(t)))).join("")
    + (untagged.length ? group("no tag", untagged) : "")) || '<p class="empty">No agents in the mesh yet.</p>';
}

async function renderPolicy() {
  renderPolicyTags().catch(() => {});
  try {
    const p = await json("/api/policy");
    document.getElementById("policy-text").value = p.text;
    policyHash = p.hash;
    showPolicyResult({ errors: [], problems: p.problems, matrix: p.matrix, health: p.health, added: [], removed: [], restarts: [] });
  } catch (err) {
    document.getElementById("policy-result").textContent = `Could not load the policy: ${err.message}`;
  }
}

document.getElementById("policy-check").addEventListener("click", async () => {
  try {
    showPolicyResult(await json("/api/policy/preview", "POST", { text: document.getElementById("policy-text").value }));
  } catch (err) {
    toast(err.message);
  }
});

document.getElementById("policy-save").addEventListener("click", async () => {
  const text = document.getElementById("policy-text").value;
  try {
    const first = await json("/api/policy", "PUT", { text, base_hash: policyHash, confirm: false });
    const checked = await json("/api/policy/preview", "POST", { text });
    showPolicyResult({ errors: [], problems: first.problems, matrix: checked.matrix, health: checked.health,
                       added: first.added, removed: first.removed, restarts: first.restarts });
    if (!await ask(`${first.detail}\n\nSave this policy?`)) return;
    const done = await json("/api/policy", "PUT", { text, base_hash: policyHash, confirm: true });
    policyHash = done.hash;
    showPolicyResult(done, " Saved.");
  } catch (err) {
    toast(err.message);
  }
});

document.querySelector('[data-tab="policy"]').addEventListener("click", renderPolicy);
