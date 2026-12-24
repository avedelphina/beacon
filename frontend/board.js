// The board: cards, filters, the card panel. One of the page's scripts: index.html loads them in order and they share one global scope.
// ---- board ----
const BOARD_STATES = ["todo", "doing", "blocked", "review", "done"];

// Who besides operators may see intake cards. Changed only from this page's session.
async function renderIntakeVisibility() {
  const box = document.getElementById("intake-visibility");
  try {
    const v = await json("/api/intake/visibility");
    document.getElementById("intake-see-members").checked = v.members;
    document.getElementById("intake-see-agents").checked = v.agents;
    box.hidden = false;
  } catch (err) {
    box.hidden = true;  // no visibility setting to show: the board still works
  }
}

async function changeIntakeVisibility() {
  const body = {
    members: document.getElementById("intake-see-members").checked,
    agents: document.getElementById("intake-see-agents").checked,
  };
  try {
    await json("/api/intake/visibility", "PUT", body);
  } catch (err) {
    toast(err.message);
  }
  renderIntakeVisibility();
}
document.getElementById("intake-see-members").addEventListener("change", changeIntakeVisibility);
document.getElementById("intake-see-agents").addEventListener("change", changeIntakeVisibility);

const ARCHIVE_AFTER_SECONDS = 48 * 3600;  // a done card stays in the Done column this long after its last change
const NONE = "__none";                    // the filter value for "no assignee" and "no project"
let boardCards = [], boardWaiting = {};

async function renderBoard() {
  renderIntakeVisibility();
  const el = document.getElementById("board-columns");
  let cards;
  try {
    cards = await json("/api/board?include_done=true");
  } catch (err) {
    el.innerHTML = `<p class="empty">Could not load the board: ${esc(err.message)}</p>`;
    return;
  }
  // Requests that wait for an answer, or for the requester after "changes requested".
  // The workflow list is already cut to what this viewer may see.
  const waiting = {};
  (await api.listWorkflows().catch(() => []))
    .filter((w) => w.state === "pending" || w.state === "changes_requested")
    .forEach((w) => { waiting[w.card_id] = (waiting[w.card_id] || 0) + 1; });
  boardCards = cards;
  boardWaiting = waiting;
  fillBoardFilters();
  drawBoard();
  // Who the viewer may give a card to: a member, their own agents and the ones
  // the policy opens to members; an operator, every agent in the mesh.
  json("/api/board/assignees").then((ids) => {
    assigneeIds = ids;
    document.querySelectorAll("select[data-assignees]").forEach((select) => setAssignee(select, select.value));
  }, () => {});
}

function boardCardHtml(c) {
  return `<button type="button" class="board-card" data-card="${esc(c.id)}">
        <span>#${esc(c.id)} ${esc(c.title)}</span>
        <span class="board-card-meta">${esc(c.assignee ?? "unassigned")}${c.project ? ` · ${esc(c.project)}` : ""}${
          c.help_by ? ' <span class="chip chip-warn">help wanted</span>' : ""}${
          c.stuck ? ' <span class="chip chip-warn" title="Reminders did not move it, or only a person can; nothing has changed since">stuck</span>' : ""}${
          boardWaiting[c.id] ? ` <span class="chip chip-warn">${boardWaiting[c.id]} open request${boardWaiting[c.id] > 1 ? "s" : ""}</span>` : ""}${
          c.blocked_by_count ? ` <span class="chip chip-warn" title="unfinished dependencies">blocked by ${esc(c.blocked_by_count)}</span>` : ""}${
          c.state === "blocked" ? ` <span class="chip${c.blocked_reason === "cannot" ? " chip-warn" : ""}"${c.waiting_on ? ` title="${esc(c.waiting_on)}"` : ""}>${esc(c.blocked_reason ?? "no reason")}</span>` : ""}${
          c.state !== "done" ? c.help_by ? "" : deliveryChip(c.delivery) : ""}</span>
      </button>`;
}

// The filter's dropdowns list what the cards have. A choice that is no longer there falls back to "any".
function fillBoardFilters() {
  const fill = (id, label, none, values) => {
    const select = document.getElementById(id);
    const chosen = select.value;
    select.innerHTML = `<option value="">${label}</option><option value="${NONE}">${none}</option>${
      [...values].sort().map((v) => `<option value="${esc(v)}">${esc(v)}</option>`).join("")}`;
    select.value = [...select.options].some((o) => o.value === chosen) ? chosen : "";
  };
  fill("board-filter-assignee", "any assignee", "unassigned", new Set(boardCards.map((c) => c.assignee).filter(Boolean)));
  fill("board-filter-project", "any project", "no project", new Set(boardCards.map((c) => c.project).filter(Boolean)));
}

function boardFilter() {
  return {
    terms: document.getElementById("board-search").value.toLowerCase().split(/\s+/).filter(Boolean),
    assignee: document.getElementById("board-filter-assignee").value,
    project: document.getElementById("board-filter-project").value,
    blocked: document.getElementById("board-filter-blocked").checked,
  };
}

// Every word typed must appear somewhere on the card: its number, title, text, agent, project, state, why
// it is blocked, or what it waits on. Cheap to do here: the board already holds every card.
function boardMatches(c, f) {
  if (f.assignee && (c.assignee ?? "") !== (f.assignee === NONE ? "" : f.assignee)) return false;
  if (f.project && (c.project ?? "") !== (f.project === NONE ? "" : f.project)) return false;
  if (f.blocked && c.state !== "blocked") return false;
  if (!f.terms.length) return true;
  const text = [`#${c.id}`, c.title, c.body, c.assignee, c.project, c.state, c.blocked_reason, c.waiting_on,
    c.next_action, c.done_when].filter(Boolean).join(" ").toLowerCase();
  return f.terms.every((t) => text.includes(t));
}

function drawBoard() {
  const f = boardFilter();
  const active = Boolean(f.terms.length || f.assignee || f.project || f.blocked);
  const now = Date.now() / 1000;
  const archived = (c) => c.state === "done" && now - c.updated_at >= ARCHIVE_AFTER_SECONDS;
  const shown = boardCards.filter((c) => boardMatches(c, f));
  const el = document.getElementById("board-columns");
  el.innerHTML = BOARD_STATES.map((state) => {
    const items = shown.filter((c) => c.state === state && !archived(c));
    return `<div class="board-col"><h2>${state} <span class="hint">${items.length}</span></h2>${items.map(boardCardHtml).join("")}</div>`;
  }).join("");

  const old = shown.filter(archived);
  const everOld = boardCards.filter(archived).length;
  const archive = document.getElementById("board-archive");
  archive.hidden = everOld === 0;
  document.getElementById("board-archive-count").textContent = active ? `${old.length} of ${everOld}` : `${everOld}`;
  document.getElementById("board-archive-list").innerHTML = old.length
    ? old.map(boardCardHtml).join("") : '<p class="hint">No archived card matches.</p>';
  if (active && old.length) archive.open = true;  // a search that finds something there should show it

  document.getElementById("board-filter-clear").hidden = !active;
  document.getElementById("board-filter-count").textContent = active ? `${shown.length} of ${boardCards.length} cards` : "";
  document.querySelectorAll("#board-columns [data-card], #board-archive-list [data-card]")
    .forEach((b) => b.addEventListener("click", () => openCard(b.dataset.card)));
}

["board-search", "board-filter-assignee", "board-filter-project", "board-filter-blocked"].forEach((id) =>
  document.getElementById(id).addEventListener(id === "board-search" ? "input" : "change", drawBoard));
document.getElementById("board-filter-clear").addEventListener("click", () => {
  document.getElementById("board-search").value = "";
  document.getElementById("board-filter-assignee").value = "";
  document.getElementById("board-filter-project").value = "";
  document.getElementById("board-filter-blocked").checked = false;
  drawBoard();
});

let assigneeIds = [];

// A dropdown of the agents to choose from. A card's current assignee that is not
// among them (a person, or an agent this viewer may not assign to) stays
// selectable, so saving the card never silently unassigns it.
function setAssignee(select, current) {
  const ids = current && !assigneeIds.includes(current) ? [...assigneeIds, current] : assigneeIds;
  select.innerHTML = `<option value="">unassigned</option>${ids.map((id) => `<option value="${esc(id)}">${esc(id)}</option>`).join("")}`;
  select.value = current || "";
}

async function openCard(id) {
  let c;
  try {
    c = await json(`/api/board/cards/${encodeURIComponent(id)}`);
  } catch (err) {
    toast(err.message);
    return;
  }
  const requests = await json(`/api/workflows?card_id=${encodeURIComponent(id)}`).catch(() => []);
  const when = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  const unset = '<span class="hint">not set</span>';
  // Links are pointers the card's editors typed, not something Beacon checked.
  const links = c.links.map((l) => `<li><a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${
    esc(l.label || l.url)}</a></li>`).join("");
  // References are pointers to work elsewhere. The state on one is a hint that whoever added it
  // typed, with its age: Beacon does not fetch or check it, so it is worded as a claim, not as state.
  const refs = (c.references || []).map((r) => {
    const wf = r.workflow_id ? requests.find((w) => w.id === r.workflow_id) : null;
    const hint = r.last_seen_state
      ? ` <span class="hint">· last seen “${esc(r.last_seen_state)}”, typed ${esc(when(r.last_seen_at))}; Beacon has not checked it</span>` : "";
    const request = r.workflow_id
      ? ` <span class="hint">· workflow <a href="#" data-ref-request="${esc(r.workflow_id)}">!${esc(r.workflow_id)}</a>${wf ? ` (${esc(wf.state)})` : ""}</span>` : "";
    return `<li><span class="chip">${esc(r.provider)}</span> ${esc(r.kind.replace(/_/g, " "))}
      <a href="${esc(r.url)}" target="_blank" rel="noopener noreferrer">${esc(r.label)}</a>
      <code>${esc(r.external_id)}</code>${hint}${request}</li>`;
  }).join("");
  // What a request says now, without opening it: who it waits on, until when, and its result.
  const resultOf = (r) => (r == null ? "" : typeof r === "string" ? r : r.text || r.option || r.note || "");
  // Related cards: each opens in place. Beacon computes "blocked by" from the dependencies and their
  // states each time; it is not something anyone typed.
  const related = (cards) => cards.map((r) => `<li><a href="#" data-open-card="${esc(r.id)}">#${esc(r.id)} ${esc(r.title)}</a>
    <span class="chip">${esc(r.state)}</span></li>`).join("");
  const reqs = requests.map((w) => {
    const waiting = w.state === "pending" ? ` · waiting for ${w.eligible_responder === "human" ? "an operator" : w.eligible_responder}, expires ${when(w.expires_at)}`
      : w.state === "changes_requested" ? ` · waiting for ${w.requester} to send a changed plan` : ` · responder ${w.eligible_responder}`;
    const result = resultOf(w.response);
    return `<li><span class="chip">${esc(w.state)}</span> <a href="#" data-ref-request="${esc(w.id)}">!${esc(w.id)}</a> ${esc(WORKFLOW_KIND_LABEL[w.kind] || w.kind)}: ${esc(w.title)}
      <span class="hint">${esc(waiting)}${result ? ` · ${w.state === "changes_requested" ? "asked for" : "answer"}: ${esc(result)}` : ""}</span></li>`;
  }).join("");
  document.getElementById("card-detail").innerHTML = `
    <h2>#${esc(c.id)} ${esc(c.title)}</h2>
    <p class="hint">${esc(c.state)} · ${esc(c.assignee ?? "unassigned")} · ${esc(c.project ?? "no project")} · created by ${esc(c.created_by)} · ${when(c.created_at)}</p>
    <dl class="card-plan">
      <dt>Next action</dt><dd>${c.next_action ? esc(c.next_action) : unset}</dd>
      <dt>Done when</dt><dd>${c.done_when ? esc(c.done_when) : unset}</dd>
      ${c.state === "blocked" ? `<dt>Blocked</dt><dd>${c.blocked_reason ? esc(c.blocked_reason) : '<span class="hint">no reason given (blocked before reasons existed)</span>'}${
        c.waiting_on ? ` · ${esc(c.waiting_on)}` : ""}</dd>` : ""}
      ${reqs ? `<dt>Requests</dt><dd><ul class="card-list">${reqs}</ul><span class="hint">Answer in the Workflows tab.</span></dd>` : ""}
      ${c.blocked_by.length ? `<dt>Blocked by</dt><dd><ul class="card-list">${related(c.blocked_by)}</ul></dd>` : ""}
      ${c.parent ? `<dt>Part of</dt><dd><ul class="card-list">${related([c.parent])}</ul></dd>` : ""}
      ${c.children.length ? `<dt>Child cards</dt><dd><ul class="card-list">${related(c.children)}</ul></dd>` : ""}
      ${c.blocks.length ? `<dt>Blocks</dt><dd><ul class="card-list">${related(c.blocks)}</ul></dd>` : ""}
      ${refs ? `<dt>References</dt><dd><ul class="card-list">${refs}</ul></dd>` : ""}
      ${links ? `<dt>Links</dt><dd><ul class="card-list">${links}</ul></dd>` : ""}
    </dl>
    ${c.body ? `<p class="card-body">${esc(c.body)}</p>` : ""}
    <h3 class="card-section">History <span class="hint">${c.events.length}</span></h3>
    <ol class="card-history">${c.events.map((e) => cardEvent(e, when)).join("")}</ol>`;
  linkNumbersIn(document.getElementById("card-detail"));
  document.querySelectorAll("#card-detail [data-open-card]").forEach((a) => a.addEventListener("click", (e) => {
    e.preventDefault();
    openCard(a.dataset.openCard);
  }));
  const form = document.getElementById("card-update-form");
  form.dataset.card = c.id;
  form.state.value = c.state;
  setAssignee(form.assignee, c.assignee);
  form.next_action.value = c.next_action ?? "";
  form.done_when.value = c.done_when ?? "";
  form.blocked_reason.value = c.blocked_reason ?? "";
  form.waiting_on.value = c.waiting_on ?? "";
  showBlockedFields(form);
  form.links.value = c.links.map((l) => `${l.url} ${l.label}`.trim()).join("\n");
  form.note.value = "";
  // Milestones come from the card's project; help is asked for an unassigned open card in one.
  const projectRef = c.project ? (await json("/api/projects?include_closed=true").catch(() => [])).find((p) => p.name === c.project) : null;
  const milestones = projectRef ? (await json(`/api/projects/${projectRef.id}`).catch(() => ({ milestones: [] }))).milestones : [];
  const open = milestones.filter((m) => m.state === "open" || m.id === c.milestone_id);
  document.getElementById("card-milestone").hidden = !open.length;
  form.milestone.innerHTML = `<option value="0">no milestone</option>${open.map((m) => `<option value="${esc(m.id)}">${esc(m.title)}</option>`).join("")}`;
  form.milestone.value = String(c.milestone_id ?? 0);
  document.getElementById("card-help").hidden = !(c.help_by || (projectRef?.state === "active" && !c.assignee && c.state !== "done"));
  form.help_wanted.checked = !!c.help_by;
  const roles = document.getElementById("card-help").hidden ? [] : await json("/api/roles").catch(() => []);
  form.help_roles.innerHTML = roles.map((r) => `<option value="${esc(r.role)}"${c.help_roles.includes(r.role) ? " selected" : ""}${
    r.agents.length ? "" : " disabled"}>${esc(r.role)}: ${esc(r.description)}${r.agents.length ? "" : " (nobody you may ask)"}</option>`).join("");
  form.help_roles.disabled = !!c.help_by;  // an open call keeps the classes it was made with
  document.getElementById("card-help-roles").hidden = !roles.length;
  form.dataset.milestone = String(c.milestone_id ?? 0);
  form.dataset.help = c.help_by ? "1" : "";
  openModal("card-modal");
  offerLink("card-modal", "card", id);
  // Where the history scrolls on its own (wide screens), start at the newest entry.
  const history = document.querySelector("#card-detail .card-history");
  history.scrollTop = history.scrollHeight;
}

// Where the card's latest notice is: still waiting for the agent's sync, being
// worked on, answered, or lost. While testing, this is what tells "has not
// synced yet" from "is on it" from "something is wrong".
const NOTICE_WORDS = {
  queued: (to) => `waiting for ${to}'s sync`, delivering: (to) => `delivering to ${to}`,
  working: (to) => `${to} is on it`, delivered: (to) => `${to} has it`,
  failed: () => "notice failed", expired: () => "notice expired", uncertain: (to) => `${to} has it`,
};

function deliveryChip(d) {
  if (!d) return "";
  const words = d.answered_at ? `${d.to} answered` : (NOTICE_WORDS[d.state] || (() => d.state))(d.to);
  const warn = d.state === "failed" || d.state === "expired";
  return ` <span class="chip${warn ? " chip-warn" : ""}"${d.error ? ` title="${esc(d.error)}"` : ""}>${esc(words)}</span>`;
}

// Comments and answers are what people and agents wrote, so they read as text;
// moves, edits, notices and reminders are Beacon's record and stay one quiet line.
function cardEvent(e, when) {
  const comment = e.kind === "comment" || e.kind === "answer" || e.kind === "steer";
  const notice = e.notice && (NOTICE_WORDS[e.notice.state] || (() => e.notice.state))(e.notice.to);
  return `<li class="${comment ? "card-comment" : "card-event"}">
    <div class="card-event-head"><strong>${esc(e.author)}</strong>${e.kind === "comment" ? "" : `<span>${esc(e.kind === "steer" ? "steering note" : e.kind.replace("_", " "))}</span>`}<time>${
      when(e.created_at)}</time>${e.notice ? `<span class="chip${["failed", "expired"].includes(e.notice.state) ? " chip-warn" : ""}"${
        e.notice.last_error ? ` title="${esc(e.notice.last_error)}"` : ""}>${esc(notice)}</span>` : ""}${
      e.context_id ? `<code title="A2A context">${esc(e.context_id)}</code>` : ""}</div>
    <div class="card-text"${e.kind === "milestone" ? " data-plain" : ""}>${esc(e.body)}</div></li>`;  // its "#1" is a milestone
}

// One link per line: the URL, then the rest of the line as its label.
function parseLinks(text) {
  return text.split("\n").map((line) => line.trim()).filter(Boolean).map((line) => {
    const [url, ...label] = line.split(/\s+/);
    return { url, label: label.join(" ") };
  });
}

function showBlockedFields(form) {
  document.getElementById("blocked-fields").hidden = form.state.value !== "blocked";
}
document.getElementById("card-update-form").state.addEventListener("change", (e) => showBlockedFields(e.target.form));

document.getElementById("card-update-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  try {
    await json(`/api/board/cards/${encodeURIComponent(f.dataset.card)}`, "PATCH",
      { state: f.state.value, assignee: f.assignee.value.trim(), next_action: f.next_action.value,
        done_when: f.done_when.value, links: parseLinks(f.links.value), note: f.note.value.trim() || null,
        // Only a blocked card has a reason; the server refuses a move to blocked without one.
        blocked_reason: f.state.value === "blocked" ? f.blocked_reason.value || null : null,
        waiting_on: f.state.value === "blocked" ? f.waiting_on.value.trim() || null : null,
        // Only when changed: asking for help again, or re-pointing, is an action of its own.
        milestone: f.milestone.value !== f.dataset.milestone ? Number(f.milestone.value) : null,
        help_wanted: f.help_wanted.checked !== !!f.dataset.help ? f.help_wanted.checked : null,
        help_roles: f.help_wanted.checked && !f.dataset.help ? [...f.help_roles.selectedOptions].map((o) => o.value) : null });
    closeModal("card-modal");
    renderBoard();
  } catch (err) {
    toast(err.message);
  }
});

document.getElementById("refresh-board").addEventListener("click", renderBoard);
document.getElementById("add-card").addEventListener("click", async () => {
  document.getElementById("card-create-form").reset();
  const open = await json("/api/projects").catch(() => []);
  document.querySelector("[data-projects]").innerHTML = `<option value="">no project</option>${
    open.map((p) => `<option value="${esc(p.name)}">${esc(p.name)}</option>`).join("")}`;
  openModal("card-create-modal");
});

document.getElementById("card-create-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  try {
    await json("/api/board/cards", "POST", {
      title: f.title.value, body: f.body.value,
      project: f.project.value || null, assignee: f.assignee.value.trim() || null,
      next_action: f.next_action.value || null, done_when: f.done_when.value || null,
    });
    closeModal("card-create-modal");
    renderBoard();
  } catch (err) {
    toast(err.message);
  }
});
