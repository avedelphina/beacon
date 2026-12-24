// Host/agent data (and, via plugins/config-diff, data that ultimately comes
// from a remote agent host) gets rendered with innerHTML template literals
// throughout the page's scripts — escape anything that isn't a literal we wrote
// ourselves before it goes into one of those templates.
function esc(value) {
  return String(value ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

// ---- asking and telling ----
// The browser's own confirm, prompt and alert stop the whole page and look like another site's
// (on a phone's Home Screen, like the system's). One in-page dialog asks; toasts tell, and stop nothing.
const askDialog = document.getElementById("ask");
let askAnswer = null;
askDialog.addEventListener("close", () => {
  const answer = askAnswer;
  askAnswer = null;
  answer?.(askDialog.returnValue === "ok");
});

// Resolves true or false; with `value`, the text typed (or null for Cancel).
function ask(message, { ok = "OK", danger = false, value = null } = {}) {
  askAnswer?.(false);  // a question still open is answered no: the new one replaces it
  const input = document.getElementById("ask-input");
  const okButton = document.getElementById("ask-ok");
  document.getElementById("ask-text").textContent = message;
  okButton.textContent = ok;
  okButton.classList.toggle("danger-solid", danger);
  input.hidden = value === null;
  input.value = value ?? "";
  askDialog.returnValue = "";
  if (!askDialog.open) askDialog.showModal();
  // Something that cannot be undone opens on Cancel, so Enter alone never does it.
  (danger ? document.getElementById("ask-cancel") : value !== null ? input : okButton).focus();
  if (value !== null) input.select();
  return new Promise((resolve) => {
    askAnswer = (yes) => resolve(value === null ? yes : yes ? input.value : null);
  });
}
const askDanger = (ok, message) => ask(message, { ok, danger: true });
const askText = (message, value = "") => ask(message, { value });

// A notice that goes away by itself, after time enough to read it.
function toast(message) {
  const box = Object.assign(document.createElement("div"), { className: "toast", role: "status" });
  const close = Object.assign(document.createElement("button"), { className: "link-btn", type: "button", textContent: "×" });
  close.setAttribute("aria-label", "Dismiss");
  close.addEventListener("click", () => box.remove());
  box.append(Object.assign(document.createElement("span"), { textContent: String(message) }), close);
  document.getElementById("toasts").append(box);
  setTimeout(() => box.remove(), Math.max(6000, String(message).length * 60));
}

// Every API call goes through here: JSON body in, a non-2xx response's
// `detail` out as a thrown Error.
// A validation failure comes as a list of {loc, msg}, not a string: say which
// field and why, instead of "[object Object]".
function describe(detail) {
  if (typeof detail === "string" || detail == null) return detail;
  if (!Array.isArray(detail)) return JSON.stringify(detail);
  return detail.map((d) => {
    const field = (d.loc ?? []).filter((p) => p !== "body").join(".");
    const msg = String(d.msg ?? JSON.stringify(d)).replace(/^Value error, /, "");
    return field ? `${field}: ${msg}` : msg;
  }).join("\n");
}

async function request(path, method = "GET", body) {
  const init = { method };
  if (body !== undefined) {
    init.headers = { "Content-Type": "application/json" };
    init.body = JSON.stringify(body);
  }
  const r = await fetch(path, init);
  if (r.status === 401) {
    // The session ran out: go and sign in again instead of failing call by call.
    location.href = "/auth/login";
    throw new Error("Your session expired. Signing in again…");
  }
  if (!r.ok) {
    // An unhandled server exception is a plain-text 500, not JSON.
    const detail = await r.json().then((b) => b.detail, () => null);
    throw new Error(describe(detail) || r.statusText);
  }
  return r;
}

async function json(path, method, body) {
  return (await request(path, method, body)).json();
}

const api = {
  list: (kind) => json(`/api/${kind}`),
  get: (kind, id) => json(`/api/${kind}/${id}`),
  put: (kind, id, body) => json(`/api/${kind}/${id}`, "PUT", body),
  del: (kind, id) => json(`/api/${kind}/${id}`, "DELETE"),
  availability: () => json("/api/availability"),
  agentStatus: (id) => json(`/api/agents/${id}/status`).catch((err) => ({ state: "unreachable", detail: err.message })),
  agentLogs: async (id, lines = 200) => (await json(`/api/agents/${id}/logs?lines=${lines}`)).text,
  reconcile: (id) => json(`/api/agents/${id}/reconcile`),
  applyFix: (id, fix) => json(`/api/agents/${id}/reconcile`, "POST", { fix, confirm: true }),
  configDiff: (id) => json(`/api/agents/${id}/config-diff`),
  pushConfig: (id, workflow) => {
    const params = new URLSearchParams({ confirm: "true", workflow_request_id: String(workflow.workflow_request_id), plan_revision: workflow.plan_revision, plan_hash: workflow.plan_hash });
    return `/api/agents/${id}/config-diff?${params}`;
  },
  restart: (id) => json(`/api/agents/${id}/restart?confirm=true`, "POST"),
  listSecrets: (id) => json(`/api/agents/${id}/secrets`),
  putSecret: (id, name, value) => json(`/api/agents/${id}/secrets`, "POST", { name, value, confirm: true }),
  revealSecret: (id, name) => json(`/api/agents/${id}/secrets/${encodeURIComponent(name)}/reveal?confirm=true`, "POST"),
  vaultList: (id) => json(`/api/vault?agent=${encodeURIComponent(id)}`),
  vaultPut: (name, value) => json(`/api/vault/${encodeURIComponent(name)}`, "PUT", { value, confirm: true }),
  vaultGrant: (name, agent, env) => json(`/api/vault/${encodeURIComponent(name)}/grants/${encodeURIComponent(agent)}`, "PUT", { env, confirm: true }),
  vaultRevoke: (name, agent) => json(`/api/vault/${encodeURIComponent(name)}/grants/${encodeURIComponent(agent)}?confirm=true`, "DELETE"),
  restartInterrupting: (id) => json(`/api/agents/${id}/restart/interrupt?confirm=true`, "POST"),
  restartAgent: (id) => json(`/api/agents/${id}/restart-agent?confirm=true`, "POST"),
  listPlugins: (id) => json(`/api/agents/${id}/plugins`),
  updatePlugin: (id, plugin) => json(`/api/agents/${id}/plugins/${plugin}/update?confirm=true`, "POST"),
  applyTemplate: (name, agentIds) => json(`/api/templates/${name}/apply`, "POST", { agent_ids: agentIds, confirm: true }),
  listWorkflows: () => json("/api/workflows?include_done=false"),
  respondWorkflow: (id, body) => json(`/api/workflows/${id}/respond`, "POST", body),
  runCronJob: (id) => json(`/api/cron-jobs/${id}/run?confirm=true`, "POST"),
  dryRunCronJob: (id) => json(`/api/cron-jobs/${id}/dry-run`, "POST"),
};

const splitList = (value) => value.split(",").map((t) => t.trim()).filter(Boolean);

function statusPill(state, title = "") {
  const labels = { "not-installed": "not installed", crashlooping: "crash-looping", "sync-only": "sync only", "no-a2a": "no A2A", client: "client" };
  const safeState = ["loading", "active", "inactive", "failed", "unreachable", "not-installed", "crashlooping", "starting", "stopping",
    "online", "sync-only", "away", "offline", "no-a2a", "client"].includes(state) ? state : "unknown";
  const label = labels[safeState] || safeState;
  return `<span class="status-pill ${safeState}"${title ? ` title="${esc(title)}"` : ""}><span class="dot"></span>${esc(label)}</span>`;
}

// One finding row. `summary` and `extra` are markup — escape before passing.
function finding(severity, summary, extra = "") {
  return `<div class="finding ${esc(severity)}"><span class="sev"></span><span class="summary">${summary}</span>${extra}</div>`;
}

// Wire every [data-<attr>] button under `root` to handler(attrValue, button).
function bindActions(root, handlers) {
  for (const [attr, handler] of Object.entries(handlers)) {
    root.querySelectorAll(`[data-${attr}]`).forEach((b) =>
      b.addEventListener("click", () => handler(b.getAttribute(`data-${attr}`), b))
    );
  }
}

// Fill #<name>-body with one <tr> per item, toggle #<name>-empty.
function renderRows(name, items, rowHtml, handlers) {
  const body = document.getElementById(`${name}-body`);
  document.getElementById(`${name}-empty`).hidden = items.length > 0;
  body.innerHTML = items.map((item) => `<tr>${rowHtml(item)}</tr>`).join("");
  // On a phone each row becomes a card, and a card has no header row: every
  // cell carries its column's name (see styles.css, max-width 720px).
  const heads = [...document.querySelectorAll(`#${name}-view thead th`)].map((th) => th.textContent.trim());
  body.querySelectorAll("tr").forEach((tr) => tr.querySelectorAll("td").forEach((td, i) => { td.dataset.label = heads[i] ?? ""; }));
  bindActions(body, handlers);
}

// For a choice that cannot be undone: Enter on an empty box must not mean yes,
// so the operator types the name of what they are about to delete.
async function typedConfirm(message, expected) {
  return ((await askText(message, "")) ?? "").trim() === expected;
}

// POST to a text/plain streaming endpoint, appending output to `out` live.
async function streamInto(out, btn, path, body) {
  out.hidden = false;
  out.textContent = "";
  btn.disabled = true;
  try {
    const reader = (await request(path, "POST", body)).body.getReader();
    const decoder = new TextDecoder();
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      out.textContent += decoder.decode(value, { stream: true });
      out.scrollTop = out.scrollHeight;
    }
  } catch (err) {
    out.textContent += `${out.textContent && "\n"}[error] ${err.message}`;
  } finally {
    btn.disabled = false;
  }
}

// ---- tabs ----
document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    tab.classList.add("active");
    document.getElementById(`${tab.dataset.tab}-view`).classList.add("active");
  });
});

// ---- modal helpers ----
function openModal(id) { document.getElementById(id).classList.add("open"); }
function closeModal(id) { document.getElementById(id).classList.remove("open"); }
document.querySelectorAll("[data-close]").forEach((btn) => {
  btn.addEventListener("click", () => btn.closest(".modal-backdrop").classList.remove("open"));
});
