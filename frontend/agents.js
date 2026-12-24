// Agents: the list, the inspect panel (status, logs, secrets, vault, config, restart, deploy, plugins) and the bulk actions. One of the page's scripts: index.html loads them in order and they share one global scope.
// ---- agents ----
async function populateHostSelect() {
  const hosts = await api.list("hosts");
  const select = document.getElementById("agent-host-select");
  const current = select.value;
  select.replaceChildren(...hosts.map((h) => {
    const option = document.createElement("option");
    option.value = h.id;
    option.textContent = h.id;
    return option;
  }));
  if (hosts.some((h) => h.id === current)) select.value = current;
}

// ---- agents ----
let allAgents = [];
let agentFilter = null;            // null = all, "" = untagged, otherwise one tag
const agentSelection = new Set();  // ids ticked for bulk tagging; survives the 30 s refresh

const tagsOf = (a) => a.tags ?? [];
const uniqueTags = (agents) => [...new Set(agents.flatMap(tagsOf))].sort();
const tagChips = (tags) => (tags.length ? tags.map((t) => `<span class="chip">${esc(t)}</span>`).join(" ") : '<span class="hint">–</span>');

function renderTagBar() {
  const bar = document.getElementById("agent-tag-bar");
  const tags = uniqueTags(allAgents);
  const untagged = allAgents.filter((a) => !tagsOf(a).length).length;
  if (!tags.length) { bar.innerHTML = ""; return; }
  const chip = (value, label, count) =>
    `<button type="button" class="chip chip-btn${agentFilter === value ? " active" : ""}" data-filter="${esc(value ?? "__all__")}">${esc(label)} <span class="hint">${count}</span></button>`;
  bar.innerHTML = chip(null, "all", allAgents.length)
    + tags.map((t) => chip(t, t, allAgents.filter((a) => tagsOf(a).includes(t)).length)).join("")
    + (untagged ? chip("", "untagged", untagged) : "");
  bar.querySelectorAll("[data-filter]").forEach((b) => b.addEventListener("click", () => {
    const v = b.getAttribute("data-filter");
    agentFilter = v === "__all__" ? null : v;
    renderAgentTable();
  }));
}

function updateBulkBar() {
  const bar = document.getElementById("agent-bulk-bar");
  bar.hidden = agentSelection.size === 0;
  document.getElementById("agent-bulk-count").textContent = `${agentSelection.size} selected`;
}

// The agent's host reports chat settings that let anyone message it; Beacon
// then withholds the board from it even with reach.board on.
function openChatChip(a) {
  if (!a.chat_open?.length) return "";
  const withheld = a.reach?.board;
  return ` <span class="chip chip-warn" title="Open to anyone: ${esc(a.chat_open.join(", "))}${withheld ? ". Board withheld until it is locked down." : ""}">${withheld ? "board withheld" : "open chat"}</span>`;
}

// Agents' names and pictures (backend/profiles.py). The id is always shown too.
let agentProfiles = {};

async function loadProfiles() {
  agentProfiles = await json("/api/profiles").catch(() => ({}));
}

function agentFace(id) {
  const p = agentProfiles[id];
  return p?.avatar ? `<img class="agent-face" alt="" src="/api/profiles/${encodeURIComponent(id)}/avatar?v=${p.avatar}">` : "";
}

function agentName(id) {
  const name = agentProfiles[id]?.name;
  return name ? `${esc(name)} <span class="hint">${esc(id)}</span>` : esc(id);
}

// A picked picture as a small square JPEG, so that what is stored is small whatever was chosen.
async function squareJpeg(file) {
  const image = await createImageBitmap(file);
  const side = Math.min(image.width, image.height);
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = Math.min(side, 256);
  canvas.getContext("2d").drawImage(image, (image.width - side) / 2, (image.height - side) / 2, side, side, 0, 0, canvas.width, canvas.height);
  return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", 0.85));
}

async function saveProfile(id, f) {
  const name = f.display_name.value.trim();
  if (name !== (f.display_name.dataset.original ?? "")) await json(`/api/profiles/${encodeURIComponent(id)}`, "PUT", { name: name || null });
  const file = f.display_avatar.files[0];
  const url = `/api/profiles/${encodeURIComponent(id)}/avatar`;
  if (file) {
    const r = await fetch(url, { method: "PUT", body: await squareJpeg(file) });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || r.statusText);
  } else if (f.remove_avatar.checked) {
    await json(url, "DELETE");
  }
}

function renderAgentTable() {
  renderTagBar();
  const shown = allAgents.filter((a) => agentFilter === null || (agentFilter === "" ? !tagsOf(a).length : tagsOf(a).includes(agentFilter)));
  renderRows("agents", shown, (a) => `
      <td class="sel op-only"><input type="checkbox" data-select="${esc(a.id)}" aria-label="Select ${esc(a.id)}"${agentSelection.has(a.id) ? " checked" : ""}></td>
      <td id="status-${esc(a.id)}">${statusPill("loading")}</td>
      <td>${agentFace(a.id)}${agentName(a.id)}${openChatChip(a)}${yoloChip(a.id)}</td>
      <td>${tagChips(tagsOf(a))}</td>
      <td>${esc(a.type)}</td>
      <td>${esc(a.host)}</td>
      <td>${esc(a.profile ?? "")}</td>
      <td>${esc(a.owner ?? "")}</td>
      <td class="row-actions">
        <button class="link-btn" data-inspect="${esc(a.id)}">Inspect</button>
        ${a.reach ? `<button class="link-btn op-only" data-enroll="${esc(a.id)}">Enroll</button>` : ""}
        <button class="link-btn op-only" data-edit="${esc(a.id)}">Edit</button>
        <button class="link-btn danger op-only" data-del="${esc(a.id)}">Delete</button>
      </td>`, { inspect: openInspect, enroll: openEnroll, edit: editAgent, del: deleteAgent });
  document.querySelectorAll("#agents-body [data-select]").forEach((cb) => cb.addEventListener("change", () => {
    if (cb.checked) agentSelection.add(cb.dataset.select); else agentSelection.delete(cb.dataset.select);
    updateBulkBar();
  }));
  updateBulkBar();
  refreshStatuses(shown);
}

// Yolo mode (backend/yolo.py): which agents have it on, and until when.
let yoloUntil = {};
let myEmail = "";
const yoloTime = (t) => new Date(t * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" });
const yoloChip = (id) => yoloUntil[id] > Date.now() / 1000
  ? ` <span class="chip chip-warn" title="Beacon answers this agent's approvals by itself">yolo until ${esc(yoloTime(yoloUntil[id]))}</span>` : "";

function renderYolo(id) {
  const a = allAgents.find((x) => x.id === id);
  const on = yoloUntil[id] > Date.now() / 1000;
  const mine = !!a?.owner && a.owner.toLowerCase() === myEmail.toLowerCase();
  const section = document.getElementById("inspect-yolo");
  section.hidden = !mine && !(on && !isMember);  // an operator can stop it, only the owner starts it
  if (section.hidden) return;
  document.getElementById("inspect-yolo-state").textContent = (on
    ? `Yolo mode is on until ${yoloTime(yoloUntil[id])}: Beacon answers for the owner.`
    : "Yolo mode: for a long job, Beacon says yes for you.")
    + (mine && !a.reach?.chat_approvals ? " This agent's held commands do not reach Beacon, so only its requests are answered." : "");
  const button = (label, hours) => {
    const b = document.createElement("button");
    b.type = "button";
    b.className = "link-btn" + (hours ? "" : " danger");
    b.textContent = label;
    b.addEventListener("click", async () => {
      if (hours && !await ask(`Yolo mode for ${id}, ${hours} h?\n\nWithout showing you anything, Beacon will approve in your name `
        + "the commands its Hermes holds and its approval requests up to CL4. While it is on, anyone this agent takes "
        + "instructions from can get a held command run.")) return;
      try {
        const answer = await json(`/api/agents/${encodeURIComponent(id)}/yolo`, "PUT", { hours });
        if (answer.until) yoloUntil[id] = answer.until; else delete yoloUntil[id];
      } catch (err) {
        toast(err.message);
      }
      renderYolo(id);
      renderAgentTable();
    });
    return b;
  };
  document.getElementById("inspect-yolo-buttons").replaceChildren(
    ...(mine ? [1, 4, 24].map((h) => button(`${on ? "Reset to" : "On for"} ${h} h`, h)) : []),
    ...(on ? [button("Switch off", 0)] : []));
}

async function renderAgents() {
  allAgents = await api.list("agents");
  yoloUntil = await json("/api/yolo").catch(() => ({}));
  await loadProfiles();
  for (const id of [...agentSelection]) if (!allAgents.some((a) => a.id === id)) agentSelection.delete(id);
  document.getElementById("tag-names").innerHTML = uniqueTags(allAgents).map((t) => `<option value="${esc(t)}">`).join("");
  renderAgentTable();
}

document.getElementById("agent-bulk-clear").addEventListener("click", () => { agentSelection.clear(); renderAgentTable(); });
document.getElementById("agent-bulk-tag").addEventListener("click", () => {
  document.getElementById("bulk-tag-targets").textContent = `For: ${[...agentSelection].join(", ")}`;
  document.getElementById("bulk-tag-form").reset();
  openModal("bulk-tag-modal");
});
document.getElementById("bulk-tag-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const tag = e.target.tag.value.trim();
  const adding = e.submitter?.value !== "remove";
  const failures = [];
  for (const id of agentSelection) {
    const a = allAgents.find((x) => x.id === id);
    if (!a) continue;
    const tags = adding ? [...new Set([...tagsOf(a), tag])] : tagsOf(a).filter((t) => t !== tag);
    if (tags.length === tagsOf(a).length && tags.every((t) => tagsOf(a).includes(t))) continue;  // already so
    try {
      await api.put("agents", id, { ...a, tags });  // the whole record, so nothing else changes
    } catch (err) {
      failures.push(`${id}: ${err.message}`);
    }
  }
  closeModal("bulk-tag-modal");
  agentSelection.clear();
  await renderAgents();
  if (failures.length) toast(`Some agents were not changed:\n${failures.join("\n")}`);
});

// The pill is whether the agent answers over A2A (or its host still syncs),
// not whether Beacon can SSH in: one call for the whole fleet.
async function refreshStatuses(agents) {
  let all = {};
  try {
    all = await api.availability();
    showFleetReadout(all);
  } catch (err) {
    all = {};
  }
  for (const a of agents) {
    const cell = document.getElementById(`status-${a.id}`);
    const s = all[a.id];
    if (cell) cell.innerHTML = s ? statusPill(s.state, s.detail) + (s.sync === "outdated"
      ? ' <span class="chip chip-warn" title="This host runs an older sync script than Beacon serves. Turn on update_sync in the policy, or install it again.">sync outdated</span>' : "")
      : statusPill("unknown", "availability could not be loaded");
  }
}

let currentInspectId = null;
let currentConfigWorkflow = null;

async function openInspect(id) {
  currentInspectId = id;
  currentConfigWorkflow = null;
  document.getElementById("inspect-title").textContent = id;
  document.getElementById("inspect-logs").textContent = "—";
  document.getElementById("inspect-status").textContent = "loading…";
  for (const action of ["deploy", "restart", "update-agent", "config-push", "decommission"]) {
    const out = document.getElementById(`inspect-${action}-output`);
    out.hidden = true;
    out.textContent = "";
  }
  clearSecrets();
  for (const panel of ["plugins", "reconcile", "config"]) {
    document.getElementById(`inspect-${panel}-results`).innerHTML = "";
  }
  const mine = isMember ? allAgents.find((x) => x.id === id) : null;
  document.getElementById("inspect-logs-section").hidden = !!mine && !mine.member_logs;
  renderYolo(id);
  openModal("inspect-modal");
  offerLink("inspect-modal", "agent", id);
  const terminal = document.getElementById("inspect-terminal");
  terminal.hidden = true;
  terminal.removeAttribute("href");
  json(`/api/agents/${id}/terminal`).then(({ url }) => {
    if (url && currentInspectId === id) {
      terminal.href = url;
      terminal.hidden = false;
    }
  }).catch(() => {});
  const [s, avail] = await Promise.all([api.agentStatus(id), api.availability().then((all) => all[id]).catch(() => null)]);
  document.getElementById("inspect-status").textContent = [
    avail ? `A2A         ${avail.state}${avail.detail ? ` (${avail.detail})` : ""}` : null,
    s.runtime === "served" ? `service     none of its own` : `service     ${s.state} (${s.runtime ? `${s.runtime}, ` : ""}over SSH)`,
    s.active_state ? `active      ${s.active_state} / ${s.sub_state ?? ""}` : null,
    s.pid ? `pid         ${s.pid}` : null,
    s.since ? `since       ${s.since}` : null,
    s.detail ? `detail      ${s.detail}` : null,
  ].filter(Boolean).join("\n");
}

// Show a placeholder in #<elId>, then render load(currentInspectId) into it,
// or the error if it throws.
async function loadInto(elId, loadingMsg, load, render) {
  if (!currentInspectId) return;
  const el = document.getElementById(elId);
  el.innerHTML = finding("info", loadingMsg);
  try {
    render(await load(currentInspectId));
  } catch (err) {
    el.innerHTML = finding("critical", esc(err.message));
  }
}

document.getElementById("inspect-load-logs").addEventListener("click", async () => {
  if (!currentInspectId) return;
  const el = document.getElementById("inspect-logs");
  el.textContent = "loading…";
  try {
    el.textContent = (await api.agentLogs(currentInspectId)) || "(empty)";
  } catch (err) {
    el.textContent = `[error] ${err.message}`;
  }
});

// A secret stays on the page only while its agent's dialog is open and the page is in front.
function clearSecrets() {
  const shown = document.getElementById("inspect-secret-value");
  shown.textContent = "";
  shown.hidden = true;
  document.getElementById("inspect-secrets-results").innerHTML = "";
  document.getElementById("inspect-secret-form").reset();
  document.getElementById("inspect-vault-form").reset();
  document.getElementById("inspect-vault-results").innerHTML = "";
}
document.querySelectorAll("#inspect-modal [data-close]").forEach((b) => b.addEventListener("click", clearSecrets));
document.addEventListener("visibilitychange", () => { if (document.hidden) clearSecrets(); });

document.getElementById("inspect-secrets-list").addEventListener("click", () =>
  loadInto("inspect-secrets-results", "asking the host…", api.listSecrets, ({ names }) => {
    const el = document.getElementById("inspect-secrets-results");
    el.innerHTML = names.length
      ? names.map((n) => finding("info", esc(n), `<button type="button" class="link-btn" data-reveal="${esc(n)}">Reveal</button>`)).join("")
      : finding("ok", "nothing waiting");
    el.querySelectorAll("[data-reveal]").forEach((b) => b.addEventListener("click", async () => {
      const name = b.dataset.reveal;
      if (!await askDanger("Show", `Show ${name} and remove it from the agent's host? It cannot be shown again.`)) return;
      const shown = document.getElementById("inspect-secret-value");
      try {
        shown.textContent = (await api.revealSecret(currentInspectId, name)).value;
        shown.hidden = false;
        b.remove();
      } catch (err) {
        toast(err.message);
      }
    }));
  }));

document.getElementById("inspect-secret-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  const id = currentInspectId;
  try {
    const { path } = await api.putSecret(id, form.elements.name.value.trim(), form.elements.value.value);
    form.reset();
    document.getElementById("inspect-secrets-results").innerHTML = finding("ok", `saved as ${esc(path)}`);
  } catch (err) {
    toast(err.message);
  }
});

// What the agent gets from Beacon's vault: names and whether its host reported the current value, never a value.
async function showVault() {
  const id = currentInspectId;
  const el = document.getElementById("inspect-vault-results");
  try {
    const { enabled, secrets } = await api.vaultList(id);
    if (id !== currentInspectId) return;
    const rows = secrets.flatMap((s) => s.grants.map((g) => finding(g.delivered ? "ok" : "warn",
      `${esc(s.name)} → ${esc(g.env)}`,
      `<span class="hint">${g.delivered ? "on its host" : "not on its host yet"}</span> <button type="button" class="link-btn" data-revoke="${esc(s.name)}">Take away</button>`)));
    el.innerHTML = (enabled ? "" : finding("warn", "the vault is off: set BEACON_SECRETS_KEY and restart Beacon")) +
      (rows.join("") || finding("ok", "nothing from the vault"));
    bindActions(el, { revoke: async (name) => {
      if (!await askDanger("Take away", `Take ${name} away from ${id}? Its host removes it on the next sync.`)) return;
      try { await api.vaultRevoke(name, id); showVault(); } catch (err) { toast(err.message); }
    } });
  } catch (err) {
    el.innerHTML = finding("critical", esc(err.message));
  }
}
document.getElementById("inspect-vault-list").addEventListener("click", showVault);

document.getElementById("inspect-vault-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const form = e.target;
  const id = currentInspectId;
  const { name, env, value } = Object.fromEntries(new FormData(form));
  try {
    if (value) await api.vaultPut(name.trim(), value);
    await api.vaultGrant(name.trim(), id, env.trim());
    form.reset();
    showVault();
  } catch (err) {
    toast(err.message);
  }
});

const CONFIG_SEVERITY = { match: "ok", "missing-live": "warn", drift: "warn", present: "ok", missing: "warn" };

function renderConfigFindings(result) {
  currentConfigWorkflow = result.workflow || null;
  const el = document.getElementById("inspect-config-results");
  if (!result.reachable) {
    el.innerHTML = finding("critical", esc(result.detail));
    return;
  }
  const rows = [
    ...result.config.map((c) => {
      const detail = c.status === "match" ? "" : ` — live: ${esc(JSON.stringify(c.live))}, desired: ${esc(JSON.stringify(c.desired))}`;
      // Schema guardrail: an "error" finding names a path push will refuse —
      // escalate it past plain drift so it can't be mistaken for a pushable
      // change; a "warn" (unknown top-level key) at least surfaces the detail.
      const schemaSev = c.schema === "error" ? "critical" : c.schema === "warn" ? "warn" : null;
      const schemaNote = c.schema_detail ? ` — ⚠ ${esc(c.schema_detail)}` : "";
      return finding(schemaSev || CONFIG_SEVERITY[c.status] || "info", `<code>${esc(c.path)}</code> ${esc(c.status)}${detail}${schemaNote}`);
    }),
    ...result.env.map((e) => finding(CONFIG_SEVERITY[e.status] || "info", `<code>${esc(e.key)}</code> ${esc(e.status)} in .env`)),
  ];
  el.innerHTML = rows.length ? rows.join("") : finding("info", "nothing declared in desired.config / env_keys");
}

async function loadConfigDiff(id) {
  const result = await api.configDiff(id);
  const requests = await api.listWorkflows();
  const approved = requests.find((w) => w.state === "approved"
    && w.capability === "push_config"
    && w.plan_revision === result.workflow?.plan_revision
    && w.plan_hash === result.workflow?.plan_hash);
  if (approved) result.workflow = { ...result.workflow, workflow_request_id: approved.id };
  return result;
}

function runConfigCheck() {
  return loadInto("inspect-config-results", "checking…", loadConfigDiff, renderConfigFindings);
}

document.getElementById("inspect-config-diff").addEventListener("click", runConfigCheck);

document.getElementById("inspect-config-push").addEventListener("click", async (e) => {
  if (!currentInspectId) return;
  if (!await ask(`Push desired config to ${currentInspectId}? Runs "hermes config set" for every declared key, then restarts the gateway if it's active.`)) return;
  if (!currentConfigWorkflow?.workflow_request_id) {
    toast("Approve the exact push plan in Workflows before pushing config.");
    return;
  }
  await streamInto(document.getElementById("inspect-config-push-output"), e.target, api.pushConfig(currentInspectId, currentConfigWorkflow));
  runConfigCheck();
});

function renderFindings(findings) {
  const el = document.getElementById("inspect-reconcile-results");
  el.innerHTML = findings.map((f) => finding(f.severity, esc(f.summary),
    f.fix ? `<button type="button" class="link-btn" data-fix="${esc(f.fix)}">Fix: ${esc(f.fix)}</button>` : ""
  )).join("");
  bindActions(el, { fix: runFix });
}

function runCheck() {
  return loadInto("inspect-reconcile-results", "checking…", api.reconcile, renderFindings);
}

async function runFix(fix, btn) {
  if (!currentInspectId) return;
  if (!await ask(`Apply fix "${fix}" to ${currentInspectId}?`)) return;
  btn.disabled = true;
  btn.textContent = "applying…";
  try {
    const result = await api.applyFix(currentInspectId, fix);
    if (!result.ok) toast(`Fix ran but reported an error:\n${result.output}`);
  } catch (err) {
    toast(err.message);
  }
  await runCheck();
  refreshStatuses(await api.list("agents"));
}

document.getElementById("inspect-reconcile").addEventListener("click", runCheck);

document.getElementById("inspect-deploy").addEventListener("click", async (e) => {
  if (!currentInspectId) return;
  if (!await ask(`Deploy ${currentInspectId}? This runs install/config/service commands on the host.`)) return;
  await streamInto(document.getElementById("inspect-deploy-output"), e.target, `/api/agents/${currentInspectId}/deploy?confirm=true`);
  refreshStatuses(await api.list("agents"));
});

// Run one restart call and show its answer in `out`; the one place the restart panel is written to.
// Hermes refuses a restart while sessions are live, and says which: the refusal is the default,
// and the "Restart anyway" button it offers is the deliberate second step that drops them.
async function runRestart(out, id, call) {
  out.hidden = false;
  out.textContent = "restarting…";
  try {
    const result = await call(id);
    out.textContent = result.output || (result.ok ? "done" : "failed");
    if (result.refused) offerInterrupt(out, id);
  } catch (err) {
    out.textContent = `[error] ${err.message}`;
  } finally {
    refreshStatuses(await api.list("agents"));
  }
}

function offerInterrupt(out, id) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "link-btn danger";
  btn.textContent = "Restart anyway (drops live sessions)";
  btn.addEventListener("click", async () => {
    if (!await ask(`Restart ${id}'s gateway anyway? The live sessions listed above are interrupted.`)) return;
    btn.disabled = true;
    await runRestart(out, id, api.restartInterrupting);
  });
  out.append(document.createElement("br"), btn);
}

function wireRestart(btnId, question, call) {
  document.getElementById(btnId).addEventListener("click", async (e) => {
    if (!currentInspectId) return;
    if (!await ask(question(currentInspectId))) return;
    const btn = e.target;
    btn.disabled = true;
    try {
      await runRestart(document.getElementById("inspect-restart-output"), currentInspectId, call);
    } finally {
      btn.disabled = false;
    }
  });
}

wireRestart("inspect-restart", (id) => `Restart ${id}'s gateway?`, api.restart);
wireRestart("inspect-restart-agent",
  (id) => `Hard-restart ${id}? Restarts its Docker container (desired.container) or its systemd unit, without a graceful drain. Live sessions are dropped.`,
  api.restartAgent);

const PLUGIN_SEVERITY = { enabled: "ok", disabled: "warn" };

function renderPlugins(plugins) {
  const el = document.getElementById("inspect-plugins-results");
  el.innerHTML = plugins.length
    ? plugins.map((p) => finding(PLUGIN_SEVERITY[p.status] || "info",
        `<code>${esc(p.name)}</code> v${esc(p.version)} — ${esc(p.status)} (${esc(p.source)})`,
        p.source === "git" ? `<button type="button" class="link-btn" data-update-plugin="${esc(p.name)}">Update</button>` : ""
      )).join("")
    : finding("info", "no plugins");
  bindActions(el, { "update-plugin": runUpdatePlugin });
}

function runListPlugins() {
  return loadInto("inspect-plugins-results", "loading…", api.listPlugins, renderPlugins);
}

document.getElementById("inspect-plugins-list").addEventListener("click", runListPlugins);

async function runUpdatePlugin(plugin, btn) {
  if (!currentInspectId) return;
  if (!await ask(`Update plugin "${plugin}" on ${currentInspectId}? Note: if the update trips Hermes's own security scan, it can auto-disable the plugin — including a live messaging platform.`)) return;
  btn.disabled = true;
  btn.textContent = "updating…";
  try {
    const result = await api.updatePlugin(currentInspectId, plugin);
    if (result.disabled_by_scan) {
      toast(`Update ran, but Hermes's security scan flagged the new code and auto-disabled "${plugin}". If it served a messaging platform, that platform is now down. Review the findings on the host, then re-enable manually if you trust them.\n\n${result.output}`);
    } else if (!result.ok) {
      toast(`Update failed:\n${result.output}`);
    }
  } catch (err) {
    toast(err.message);
  }
  await runListPlugins();
}

document.getElementById("inspect-update-agent").addEventListener("click", async (e) => {
  if (!currentInspectId) return;
  if (!await ask(`Update hermes itself on ${currentInspectId}'s host? This updates the shared code checkout — every profile on that install is affected, not just this one.`)) return;
  await streamInto(document.getElementById("inspect-update-agent-output"), e.target, `/api/agents/${currentInspectId}/update?confirm=true`);
});

document.getElementById("inspect-decommission").addEventListener("click", async (e) => {
  if (!currentInspectId) return;
  const id = currentInspectId;
  if (!await askDanger("Decommission", `Decommission ${id}? This stops and uninstalls its gateway service on the host, then archives its Beacon record.`)) return;

  const agent = await api.get("agents", id);
  let purge = false;
  if (agent.profile && agent.profile !== "default") {
    purge = await typedConfirm(
      `Also delete ${id}'s profile data (memory, sessions, skills)? This cannot be undone.\n\n` +
      `Type the agent id to delete the data too. Anything else keeps the data and only removes the service.`, id);
  }
  let removeUser = false;
  if (agent.desired && agent.desired.os_user) {
    removeUser = await typedConfirm(
      `This agent runs under OS user "${agent.desired.os_user}". Also delete that user account entirely (userdel -r)?\n\n` +
      `Type the user name to delete the account. Anything else leaves the account and only removes the service.`,
      agent.desired.os_user);
  }

  await streamInto(document.getElementById("inspect-decommission-output"), e.target,
    `/api/agents/${id}/decommission`, { purge, remove_user: removeUser, confirm: true });
  // The modal stays open: its output says whether the teardown worked, and the
  // operator has to be able to read it. They close it themselves.
  renderAgents();
});
