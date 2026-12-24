// Workflow requests: the list and answering them. One of the page's scripts: index.html loads them in order and they share one global scope.
// ---- workflows ----
function workflowWhen(t) {
  return t ? new Date(t * 1000).toLocaleString() : "-";
}

const WORKFLOW_KIND_LABEL = { decision: "Decision", question: "Question", review: "Review", approval: "Approval", handoff: "Handoff" };

// "#12" is a card, "!12" a workflow request and "%12" a project: each is numbered on its own, so the sign
// says which. "request #12" is how older text wrote a request. Other things have numbers too ("Mantis #3",
// "PR #15", and "project #3" from before the "%"): those are left as text rather than opening the wrong card.
const NUMBER_REF = /(^|[\s(\[])([#!%])(\d{1,7})\b/g;
function refKind(sign, before) {
  if (sign === "!") return "request";
  if (sign === "%") return "project";
  if (/\b(project|milestone|issue|ticket|bug|mantis|pr|pull request|merge request)\s+$/i.test(before)) return null;
  return /\b(workflow|request|handoff)\s+$/i.test(before) ? "request" : "card";
}

// Make the numbers in what someone wrote open what they name. Only these links are made: Beacon's own.
function linkNumbers(root) {
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  const texts = [];
  while (walker.nextNode()) {
    if (!walker.currentNode.parentElement?.closest("a, code, pre, [data-plain]")) texts.push(walker.currentNode);
  }
  for (const node of texts) {
    const text = node.textContent, parts = [];
    let done = 0;
    for (const m of text.matchAll(NUMBER_REF)) {
      const at = m.index + m[1].length;
      const kind = refKind(m[2], text.slice(0, at));
      if (!kind) continue;
      const link = Object.assign(document.createElement("a"), { href: "#", textContent: m[2] + m[3] });
      link.setAttribute(`data-ref-${kind}`, m[3]);
      parts.push(text.slice(done, at), link);
      done = at + m[2].length + m[3].length;
    }
    if (parts.length) node.replaceWith(...parts, text.slice(done));
  }
}
const linkNumbersIn = (root) => root.querySelectorAll(".card-body, .card-text, .wf-plan, .wf-note, .project-text").forEach(linkNumbers);

document.addEventListener("click", (e) => {
  const link = e.target.closest?.("[data-ref-card], [data-ref-request], [data-ref-project]");
  if (!link) return;
  e.preventDefault();
  if (link.dataset.refRequest) return openRequest(link.dataset.refRequest);
  closeModal("request-modal");  // the card or project opens where the request was
  if (link.dataset.refProject) {
    closeModal("card-modal");
    return openProject(link.dataset.refProject);
  }
  openCard(link.dataset.refCard);
});

// One request by its number, to read. Answering stays on the Workflows tab, with all it shows there.
async function openRequest(id) {
  let w;
  try {
    w = await json(`/api/workflows/${encodeURIComponent(id)}`);
  } catch (err) {
    toast(err.message);
    return;
  }
  const answer = w.response?.text || w.response?.note || w.response?.option;
  const box = document.getElementById("request-detail");
  box.innerHTML = `
    <h2>!${esc(w.id)} ${esc(w.title)}</h2>
    <p class="hint">${esc(WORKFLOW_KIND_LABEL[w.kind] || w.kind)} · CL${esc(w.clearance)} · ${esc(w.state)} · from ${esc(w.requester)} to ${
      esc(w.eligible_responder === "human" ? "any operator" : w.eligible_responder)} · on card <a href="#" data-ref-card="${esc(w.card_id)}">#${esc(w.card_id)}</a></p>
    <div class="wf-plan">${renderMarkdown(w.summary)}</div>
    ${answer ? `<div class="wf-note"><strong>Answer</strong>${renderMarkdown(answer)}</div>` : ""}`;
  linkNumbersIn(box);
  document.getElementById("request-answer").hidden = w.state !== "pending";
  openModal("request-modal");
  offerLink("request-modal", "request", w.id);
}
document.getElementById("request-answer").addEventListener("click", () => {
  document.querySelectorAll(".modal-backdrop.open").forEach((m) => m.classList.remove("open"));
  document.querySelector('.tab[data-tab="workflows"]').click();
});

// Summaries are Markdown written by agents, so they are escaped before any markup
// is added. Only a small subset is drawn: headings, lists, bold, code and code blocks.
// No links and no images: a link from an agent is text, not something to follow. (linkNumbers, run
// on the result, makes only Beacon's own links to cards and requests.)
function renderMarkdown(source) {
  const out = [];
  let para = [], list = null, code = null;
  const inline = (t) => esc(t)
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  const flush = () => { if (para.length) { out.push(`<p>${para.map(inline).join("<br>")}</p>`); para = []; } };
  const closeList = () => { if (list) { out.push(`</${list}>`); list = null; } };
  for (const raw of String(source ?? "").replace(/\r\n?/g, "\n").split("\n")) {
    const line = raw.trimEnd();
    if (code !== null) {
      if (line.trim().startsWith("```")) { out.push(`<pre><code>${esc(code.join("\n"))}</code></pre>`); code = null; }
      else code.push(raw);
      continue;
    }
    if (line.trim().startsWith("```")) { flush(); closeList(); code = []; continue; }
    if (!line.trim()) { flush(); closeList(); continue; }
    const heading = line.match(/^#{1,6}\s+(.*)$/);
    const bullet = line.match(/^\s*[-*]\s+(.*)$/);
    const numbered = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (heading) { flush(); closeList(); out.push(`<h4>${inline(heading[1])}</h4>`); }
    else if (bullet || numbered) {
      flush();
      const tag = bullet ? "ul" : "ol";
      if (list !== tag) { closeList(); out.push(`<${tag}>`); list = tag; }
      out.push(`<li>${inline((bullet || numbered)[1])}</li>`);
    } else { closeList(); para.push(line.trim()); }
  }
  if (code !== null) out.push(`<pre><code>${esc(code.join("\n"))}</code></pre>`);
  flush(); closeList();
  return out.join("");
}

// One card per request, in the order a reader needs it: what is asked, the plan,
// the answer box or choice, then the technical details the approver signs against.
// The badge counts requests waiting for an answer from this viewer: pending ones.
function setWorkflowBadge(items) {
  const badge = document.getElementById("workflows-badge");
  const open = items.filter((w) => w.state === "pending").length;
  badge.textContent = String(open);
  badge.hidden = open === 0;
  const chip = document.getElementById("sb-requests");
  chip.textContent = `${open} to answer`;
  chip.hidden = open === 0;
}

async function updateWorkflowBadge() {
  try {
    setWorkflowBadge(await api.listWorkflows());
  } catch (err) {
    // no badge when the list cannot be read; the page itself shows the error
  }
}

let workflowCards = {};
// The requests as they are on screen, by id. An answer must name the plan the person read, not the
// one Beacon has by the time they click: the requester may have updated it since.
let shownWorkflows = new Map();

// What waits for an answer comes first, the soonest to expire at the very top; then what waits for its
// requester, then what is approved and not yet done; the rest by recency, as the server sends them.
const WORKFLOW_RANK = { pending: 0, changes_requested: 1, approved: 2, claimed: 2 };
function sortWorkflows(items) {
  return [...items].sort((a, b) => {
    const ra = WORKFLOW_RANK[a.state] ?? 3, rb = WORKFLOW_RANK[b.state] ?? 3;
    if (ra !== rb) return ra - rb;
    return ra === 0 ? !!b.urgent_reason - !!a.urgent_reason || a.expires_at - b.expires_at : 0;
  });
}

function renderWorkflowItems(items) {
  const list = document.getElementById("workflow-list");
  document.getElementById("workflows-empty").hidden = items.length > 0;
  setWorkflowBadge(items);
  items = sortWorkflows(items);
  shownWorkflows = new Map(items.map((w) => [String(w.id), w]));
  list.innerHTML = items.map((w) => {
    const card = workflowCards[w.card_id];
    // Where to look, from the card: what an agent pointed it at, outside Beacon. The state on a reference is
    // what whoever added it typed, so it is worded as a claim. The request's own text is never linked.
    const sources = card ? [
      ...(card.references || []).map((r) => `<li><a href="${esc(r.url)}" target="_blank" rel="noopener noreferrer"><span class="chip">${esc(r.provider)}</span>
        ${esc(r.kind.replace(/_/g, " "))} ${esc(r.label)} <code>${esc(r.external_id)}</code></a>${
        r.last_seen_state ? ` <span class="hint">last seen “${esc(r.last_seen_state)}”, typed ${esc(workflowWhen(r.last_seen_at))}; not checked by Beacon</span>` : ""}</li>`),
      ...(card.links || []).map((l) => `<li><a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${esc(l.label || l.url)}</a></li>`),
    ] : [];
    const aboutCard = card ? `<details class="wf-card-more"><summary>About this card</summary>
        <dl class="card-plan">
          <dt>State</dt><dd>${esc(card.state)} · ${esc(card.assignee ?? "unassigned")}${card.project ? ` · ${esc(card.project)}` : ""} · made by ${esc(card.created_by)}</dd>
          ${card.next_action ? `<dt>Next action</dt><dd>${esc(card.next_action)}</dd>` : ""}
          ${card.done_when ? `<dt>Done when</dt><dd>${esc(card.done_when)}</dd>` : ""}
        </dl>
        ${card.body ? `<p class="card-body">${esc(card.body)}</p>` : '<p class="hint">The card has no description.</p>'}
      </details>` : "";
    const pending = w.state === "pending";
    const isQuestion = w.kind === "question";
    const isDecision = w.kind === "decision";
    const id = esc(w.id);
    const buttons = !pending ? "" : isQuestion ? [
      `<button class="btn primary" data-workflow-action="answered" data-workflow-id="${id}">Send answer</button>`,
      `<button class="btn danger" data-workflow-action="rejected" data-workflow-id="${id}">Decline</button>`,
    ].join("") : [
      isDecision
        ? `<button class="btn primary" data-workflow-action="choose_option" data-workflow-id="${id}">Choose this option</button>`
        : `<button class="btn primary" data-workflow-action="approved" data-workflow-id="${id}">${w.kind === "handoff" ? "Accept handoff" : "Approve"}</button>`,
      `<button class="btn" data-workflow-action="changes_requested" data-workflow-id="${id}">Request changes</button>`,
      `<button class="btn danger" data-workflow-action="rejected" data-workflow-id="${id}">${w.kind === "handoff" ? "Decline" : "Reject"}</button>`,
    ].join("");
    // Options are the labels the plan explains; the first one starts selected.
    const choice = isDecision && pending ? `<fieldset class="wf-choice"><legend>Pick one</legend>${
      w.options.map((o, i) => `<label><input type="radio" name="wf-option-${id}" data-workflow-option="${id}" value="${esc(o)}"${i === 0 ? " checked" : ""}> ${esc(o)}</label>`).join("")
    }</fieldset>` : "";
    const answerBox = isQuestion && pending
      ? `<label class="wf-answer">Your answer <textarea rows="3" data-workflow-answer="${id}"></textarea></label>` : "";
    const answered = w.state === "answered" && w.response?.text
      ? `<div class="wf-note"><strong>Answer</strong>${renderMarkdown(w.response.text)}</div>` : "";
    const note = w.state === "changes_requested" && w.response?.note
      ? `<div class="wf-note"><strong>Changes requested</strong>${renderMarkdown(w.response.note)}</div>` : "";
    const waiting = w.state === "changes_requested"
      ? '<p class="hint">Waiting for the requester to send a changed plan.</p>' : "";
    const responder = w.eligible_responder === "human" ? "any operator"
      : w.eligible_responder.startsWith("role:") ? `any ${w.eligible_responder.slice(5)} agent (or an operator)` : w.eligible_responder;
    // Whether the requester asked a peer before asking a person: its own account, shown so the
    // person can judge the question. A request that did neither is flagged.
    const consulted = (w.consulted || []).length
      ? `<div class="wf-consulted"><strong>Consulted first</strong><ul>${w.consulted.map((c) =>
        `<li><strong>${esc(c.agent)}</strong>: ${esc(c.said)}${c.context_id ? ` <code>${esc(c.context_id)}</code>` : ""}</li>`).join("")}</ul></div>`
      : w.consult_skipped ? `<p class="hint">No peer consulted: ${esc(w.consult_skipped)}</p>`
      : w.consult_flag ? '<p class="wf-flag">No peer was consulted before asking.</p>' : "";
    return `<article class="workflow-item">
      <header class="wf-head">
        <div>
          <div class="wf-kind">!${esc(w.id)} · ${esc(WORKFLOW_KIND_LABEL[w.kind] || w.kind)} · CL${esc(w.clearance)}${w.urgent_reason ? ' · <strong class="wf-urgent">URGENT</strong>' : ""}</div>
          <h3 class="wf-title">${esc(w.title)}</h3>
        </div>
        <span class="chip">${esc(w.state)}</span>
      </header>
      <p class="wf-from">From <strong>${agentFace(w.requester)}${agentName(w.requester)}</strong> to <strong>${esc(responder)}</strong> · expires ${esc(workflowWhen(w.expires_at))}</p>
      ${w.replaces_id ? `<details class="wf-card-more" data-replaces="${esc(w.replaces_id)}"><summary>Replaces !${esc(w.replaces_id)}: what it said</summary><div></div></details>` : ""}
      <p class="wf-card">On card <a href="#" data-open-card="${esc(w.card_id)}">#${esc(w.card_id)}${card ? ` ${esc(card.title)}` : ""}</a>${
        card ? ` <span class="chip">${esc(card.state)}</span>` : ""}</p>
      ${card ? (sources.length ? `<ul class="wf-sources">${sources.join("")}</ul>`
        : '<p class="hint">The card links to nothing outside Beacon. Ask the requester to add the PR or ticket to it.</p>') : ""}
      ${aboutCard}
      ${w.urgent_reason ? `<p class="wf-flag">Urgent: ${esc(w.urgent_reason)}</p>` : ""}
      <div class="wf-plan">${renderMarkdown(w.summary)}</div>
      ${consulted}
      ${w.answered_by === "yolo" ? `<p class="wf-flag">Approved by yolo mode, switched on by ${esc(w.on_behalf_of)}. Nobody read it.</p>`
        : w.answered_by ? `<p class="hint">Answered by <strong>${esc(w.answered_by)}</strong>, an AI client, for ${esc(w.on_behalf_of)}.</p>` : ""}
      ${w.require_human ? `<p class="wf-flag">Needs a person: ${esc(w.escalated_reason || "")} <span class="hint">(sent by ${esc(w.escalated_by || "a reviewer")})</span></p>` : ""}
      ${note}${answered}${waiting}
      ${choice}${answerBox}
      ${buttons ? `<div class="workflow-actions">${buttons}</div>` : ""}
      <details class="wf-tech"><summary>Technical details</summary>
        <div class="workflow-binding"><span class="hint">Plan revision and hash the answer must name</span><code>${esc(w.plan_revision)}</code><code>${esc(w.plan_hash)}</code></div>
        <pre>${esc(JSON.stringify(w.target, null, 2))}</pre>
      </details>
    </article>`;
  }).join("");
  linkNumbersIn(list);
  list.querySelectorAll("[data-workflow-action]").forEach((button) => button.addEventListener("click", () => respondWorkflow(button)));
  list.querySelectorAll("[data-replaces]").forEach((d) => d.addEventListener("toggle", async () => {
    const box = d.querySelector("div");
    if (!d.open || box.innerHTML) return;
    try {
      const old = await json(`/api/workflows/${d.dataset.replaces}`);
      const approved = (old.events || []).some((e) => e.kind === "responded" && e.to_state === "approved");
      box.innerHTML = `<p class="hint">${approved ? "It had been approved. " : ""}Now ${esc(old.state)}.</p>
        <p><strong>${esc(old.title)}</strong></p><div class="wf-plan">${renderMarkdown(old.summary)}</div>`;
      linkNumbersIn(box);
    } catch (err) {
      box.textContent = err.message;
    }
  }));
  list.querySelectorAll("[data-open-card]").forEach((a) => a.addEventListener("click", (e) => {
    e.preventDefault();
    openCard(a.dataset.openCard);  // the card opens over this page: nothing to navigate back from
  }));
}

async function renderWorkflows() {
  await loadProfiles();
  const list = document.getElementById("workflow-list");
  list.innerHTML = '<p class="hint">Loading…</p>';
  try {
    // The cards the requests are about, so each shows its title and opens in place. A request still
    // lists without them if the board cannot be read.
    workflowCards = {};
    (await json("/api/board?include_done=true").catch(() => [])).forEach((c) => { workflowCards[c.id] = c; });
    renderWorkflowItems(await api.listWorkflows());
  } catch (err) {
    list.innerHTML = `<p class="finding critical"><span class="sev"></span><span class="summary">${esc(err.message)}</span></p>`;
  }
}

async function respondWorkflow(button) {
  const id = button.dataset.workflowId;
  const item = shownWorkflows.get(String(id));
  if (!item) return;
  const action = button.dataset.workflowAction;
  let response = {};
  if (action === "changes_requested") response = { note: await askText("What needs to change?", "") || "" };
  if (action === "rejected" && !await askDanger(item.kind === "question" ? "Decline" : "Reject", `${item.kind === "question" ? "Decline" : "Reject"} “${item.title}”?`)) return;
  if (action === "answered") {
    const text = document.querySelector(`[data-workflow-answer="${CSS.escape(id)}"]`)?.value.trim();
    if (!text) return toast("Write an answer first.");
    response = { text };
  }
  if (action === "approved" || action === "choose_option") {
    if (!await ask(`${action === "choose_option" ? "Choose an option for" : item.kind === "handoff" ? "Accept the handoff:" : "Approve"} “${item.title}”?`)) return;
  }
  if (action === "choose_option" && item.kind === "decision") {
    response.option = document.querySelector(`input[data-workflow-option="${CSS.escape(id)}"]:checked`)?.value;
  }
  button.disabled = true;
  try {
    await api.respondWorkflow(id, { action, response, plan_revision: item.plan_revision, plan_hash: item.plan_hash });
    await renderWorkflows();
  } catch (err) {
    toast(err.message);
    await renderWorkflows();  // the plan may have changed: show what there is to answer now
  }
}

document.getElementById("workflows-refresh").addEventListener("click", renderWorkflows);
document.querySelector('[data-tab="workflows"]').addEventListener("click", renderWorkflows);
