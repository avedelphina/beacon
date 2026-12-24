// Projects and activities, their milestones and history. One of the page's scripts: index.html loads them in order and they share one global scope.
// ---- projects ----
// The server says what the viewer may do with each (`can`); the page only offers that, and the
// server refuses the rest anyway (backend/projects.py).
let openedProject = null;

const projectOwner = (p) => p.owner ?? "the operators";
// An activity never ends: it has a purpose and objectives, is reviewed weekly, and is retired, not abandoned.
const isActivity = (p) => p.kind === "activity";
const projectState = (p) => (isActivity(p) && p.state === "abandoned" ? "retired" : p.state);

async function renderProjects() {
  const el = document.getElementById("project-list");
  let items;
  try {
    items = await json(`/api/projects?include_closed=${document.getElementById("projects-closed").checked}`);
  } catch (err) {
    el.innerHTML = `<p class="empty">Could not load projects: ${esc(err.message)}</p>`;
    return;
  }
  const kind = document.getElementById("projects-kind").value;
  if (kind) items = items.filter((p) => p.kind === kind);
  document.getElementById("projects-empty").hidden = items.length > 0;
  el.innerHTML = items.map((p) => {
    const total = Object.values(p.cards).reduce((a, b) => a + b, 0);
    const counts = BOARD_STATES.filter((s) => p.cards[s]).map((s) => `${p.cards[s]} ${s}`).join(", ");
    return `<article class="workflow-item">
      <header class="wf-head">
        <div><div class="wf-kind">%${esc(p.id)} · ${isActivity(p) ? "activity · " : ""}<span class="nocase">${esc(projectOwner(p))}</span></div>
          <h3 class="wf-title"><a href="#" data-open-project="${esc(p.id)}">${esc(p.name)}</a></h3></div>
        <span class="chip${p.state === "paused" ? " chip-warn" : ""}">${esc(projectState(p))}</span>
      </header>
      <p>${p.goal ? esc(p.goal) : `<span class="hint">No ${isActivity(p) ? "purpose" : "goal"} set.</span>`}</p>
      ${p.status ? `<p class="hint">${esc(p.status)}</p>` : ""}
      <p class="wf-from">${total ? `Cards: ${esc(counts)}` : "No cards."}</p>
    </article>`;
  }).join("");
  el.querySelectorAll("[data-open-project]").forEach((a) => a.addEventListener("click", (e) => {
    e.preventDefault();
    openProject(a.dataset.openProject);
  }));
}

async function openProject(id) {
  let p;
  try {
    p = await json(`/api/projects/${encodeURIComponent(id)}`);
  } catch (err) {
    toast(err.message);
    return;
  }
  openedProject = p;
  const when = (t) => new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });
  const links = p.links.map((l) => `<li><a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${esc(l.label || l.url)}</a></li>`).join("");
  const cards = p.card_list.map((c) => `<li><a href="#" data-open-card="${esc(c.id)}">#${esc(c.id)} ${esc(c.title)}</a>
    <span class="chip">${esc(c.state)}</span> <span class="hint">${esc(c.assignee ?? "unassigned")}</span></li>`).join("");
  // Offered only for an agent you chat with, as in the app (ChatCards.swift, DiscussButton).
  const chatAgents = (await json("/api/chat/agents").catch(() => [])).map((a) => a.id);
  const discuss = p.owner && chatAgents.includes(p.owner)
    ? `<p><button class="btn" id="project-discuss">Discuss with ${esc(p.owner)}</button></p>` : "";
  document.getElementById("project-detail").innerHTML = `
    <h2>${esc(p.name)}</h2>
    <p class="hint">%${esc(p.id)} · ${isActivity(p) ? "activity · " : ""}${p.merged_into ? `merged into project %${esc(p.merged_into)}` : esc(projectState(p))} · owner ${esc(projectOwner(p))} · started by ${esc(p.created_by)} · ${when(p.created_at)}</p>
    ${discuss}
    <dl class="card-plan">
      <dt>${isActivity(p) ? "Purpose" : "Goal"}</dt><dd class="project-text">${p.goal ? esc(p.goal) : '<span class="hint">not set</span>'}${p.goal_by ? ` <span class="hint">(set by ${esc(p.goal_by)})</span>` : ""}</dd>
      ${isActivity(p) ? "" : `<dt>Done when</dt><dd class="project-text">${p.done_when ? esc(p.done_when) : '<span class="hint">not set</span>'}</dd>`}
      <dt>${isActivity(p) ? "Last review" : "Status"}</dt><dd class="project-text">${p.status ? `${esc(p.status)} <span class="hint">(${when(p.status_at)})</span>${p.can.steer && p.state === "active" ? ' <button type="button" class="link-btn" id="project-confirm-status" title="Say it again: it is still true">Still true</button>' : ""}` : '<span class="hint">none yet</span>'}</dd>
      ${links ? `<dt>Links</dt><dd><ul class="card-list">${links}</ul></dd>` : ""}
      <dt>${isActivity(p) ? "Objectives" : "Milestones"}</dt><dd>${milestoneList(p, when)}</dd>
      <dt>Cards</dt><dd>${cards ? `<ul class="card-list">${cards}</ul>` : '<span class="hint">none</span>'}</dd>
      ${p.evidence ? `<dt>Evidence</dt><dd>${evidenceHtml(p.evidence)} <span class="hint">(claimed; Beacon has not checked it)</span></dd>` : ""}
    </dl>
    <h3 class="card-section">History <span class="hint">${p.events.length}</span></h3>
    <ol class="card-history">${p.events.map((e) => cardEvent(e, when)).join("")}</ol>`;
  linkNumbersIn(document.getElementById("project-detail"));
  // The same draft the app writes (ChatCards.draft(project:)).
  // The same text again is an update: Beacon asks owners for one at each check-in.
  document.getElementById("project-confirm-status")?.addEventListener("click", async () => {
    try {
      await json(`/api/projects/${p.id}`, "PATCH", { status: p.status });
      await openProject(p.id);
    } catch (err) {
      toast(err.message);
    }
  });
  document.getElementById("project-discuss")?.addEventListener("click", () =>
    window.beaconDiscuss(p.owner, `About Beacon ${isActivity(p) ? "activity" : "project"} %${p.id}: `));
  document.querySelectorAll("#project-detail [data-open-card]").forEach((a) => a.addEventListener("click", (e) => {
    e.preventDefault();
    openCard(a.dataset.openCard);
  }));
  document.querySelectorAll("#project-detail [data-ms]").forEach((b) => b.addEventListener("click", () =>
    changeMilestone(Number(b.dataset.id), b.dataset.ms)));
  const form = document.getElementById("project-form");
  document.getElementById("milestone-add").hidden = !p.can.steer || p.state === "done" || p.state === "abandoned";
  form.ms_title.value = form.ms_done_when.value = form.ms_due.value = "";
  form.status.value = p.status ?? "";
  form.elements.name.value = p.name;
  form.elements.name.disabled = !p.can.steer;
  // Merging is for a person who steers both: offered when this one can be steered, and Beacon checks both.
  const others = p.can.steer && !p.merged_into
    ? (await json("/api/projects").catch(() => [])).filter((o) => o.id !== p.id && o.can.steer && o.kind === p.kind) : [];  // only its own kind
  document.getElementById("project-merge").hidden = !others.length;
  form.merge_into.innerHTML = `<option value="">choose the project that stays</option>${
    others.sort((a, b) => a.name.localeCompare(b.name)).map((o) => `<option value="${esc(o.id)}">${esc(o.name)}</option>`).join("")}`;
  form.goal.value = p.goal;
  form.done_when.value = p.done_when ?? "";
  form.kind.value = p.kind;
  form.kind.disabled = !p.can.steer || p.state === "done" || p.state === "abandoned";
  showProjectKind(form.kind.value);
  form.owner.value = p.owner ?? "";
  form.note.value = "";
  form.status.disabled = form.owner.disabled = !p.can.steer;
  form.goal.disabled = form.done_when.disabled = !p.can.goal;
  document.getElementById("project-edit").hidden = !p.can.steer && !p.can.goal;
  form.querySelector('[type="submit"]').hidden = !p.can.steer && !p.can.goal;
  const closed = p.state === "done" || p.state === "abandoned";
  const offered = { paused: p.state === "active", active: p.state !== "active", done: !closed && !isActivity(p), abandoned: !closed };
  form.querySelectorAll("[data-project-state]").forEach((b) => {
    b.hidden = !p.can.steer || !offered[b.dataset.projectState];
    if (b.dataset.projectState === "active") b.textContent = closed ? "Reopen" : "Resume";
    if (b.dataset.projectState === "abandoned") b.textContent = isActivity(p) ? "Retire" : "Abandon";
  });
  openModal("project-modal");
  offerLink("project-modal", "project", p.id);
}

// The labels follow the kind: what the edit form says, and whether it asks for a done-when, depends on it.
function showProjectKind(kind) {
  const act = kind === "activity";
  const f = document.getElementById("project-form");
  document.getElementById("project-edit-done").hidden = act;
  document.getElementById("project-edit-goal").firstChild.textContent = act ? "Purpose " : "Goal ";
  document.getElementById("project-edit-status").firstChild.textContent = act ? "Review " : "Status ";
  document.getElementById("milestone-add-title").textContent = act ? "Add an objective" : "Add a milestone";
  document.getElementById("milestone-add-when").textContent = act ? "Met when" : "Done when";
  f.status.placeholder = act ? "What you checked or did this week, and how each objective stands" : "";
}
document.getElementById("project-form").kind.addEventListener("change", (e) => showProjectKind(e.target.value));

function evidenceHtml(e) {
  if (!e.links.length) return `none: ${esc(e.none_because ?? "")}`;
  return e.links.map((l) => `<a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${esc(l.label || l.url)}</a>`).join(", ");
}

function milestoneList(p, when) {
  if (!p.milestones.length) return `<span class="hint">${isActivity(p) ? "none: say what the activity should keep true" : "none"}</span>`;
  const closed = p.state === "done" || p.state === "abandoned", act = isActivity(p);
  const button = (m, action, label) => `<button type="button" class="link-btn" data-ms="${action}" data-id="${esc(m.id)}">${label}</button>`;
  return `<ul class="card-list">${p.milestones.map((m) => {
    const n = p.card_list.filter((c) => c.milestone_id === m.id).length;
    return `<li><span class="chip">${esc(act && m.state === "done" ? "met" : m.state)}</span> ${esc(m.title)} <span class="hint">${act ? "met" : "done"} when: ${esc(m.done_when)}${
      m.due ? ` · ${esc(m.due)}` : ""} · ${n} card${n === 1 ? "" : "s"} · set by ${esc(m.set_by)}</span>${
      m.evidence ? `<br><span class="hint">closed by ${esc(m.closed_by)}, ${when(m.closed_at)}:</span> ${evidenceHtml(m.evidence)}` : ""}${
      closed || !p.can.steer ? "" : ` ${m.state === "open" ? button(m, "done", act ? "Met" : "Close") : button(m, "open", "Reopen")}`}${
      !closed && m.can_change ? ` ${button(m, "remove", "Remove")}` : ""}</li>`;
  }).join("")}</ul>`;
}

// Closing something takes a link to follow, or the reason there is none. One question for both.
async function askEvidence(what) {
  const text = await askText(`Evidence that ${what} is done: link(s) to the ticket, pull request or commit.\nIf there is none, say why.`);
  if (!text?.trim()) return null;
  const words = text.trim().split(/\s+/);
  return words.every((w) => /^https?:\/\//.test(w))
    ? { evidence_links: words.map((url) => ({ url, label: "" })) } : { no_evidence_because: text.trim() };
}

async function changeMilestone(id, action) {
  const p = openedProject;
  let body = action === "remove" ? { remove: true } : { state: action };
  if (action === "remove" && !await askDanger("Remove", "Remove this milestone? Its cards stay in the project.")) return;
  if (action === "done") {
    const evidence = await askEvidence("this milestone");
    if (!evidence) return;
    body = { ...body, ...evidence };
  }
  try {
    await json(`/api/projects/${p.id}/milestones/${id}`, "PATCH", body);
    await openProject(p.id);
  } catch (err) {
    toast(err.message);
  }
}

document.getElementById("milestone-add-button").addEventListener("click", async () => {
  const f = document.getElementById("project-form");
  try {
    await json(`/api/projects/${openedProject.id}/milestones`, "POST",
      { title: f.ms_title.value, done_when: f.ms_done_when.value, due: f.ms_due.value || null });
    await openProject(openedProject.id);
  } catch (err) {
    toast(err.message);
  }
});

// Only what changed is sent: sending an untouched goal would read as an attempt to set it.
async function changeProject(extra) {
  const f = document.getElementById("project-form"), p = openedProject;
  const body = { ...extra };
  if (p.can.steer && f.elements.name.value.trim() !== p.name) body.name = f.elements.name.value.trim();
  if (p.can.steer && f.status.value.trim() !== (p.status ?? "")) body.status = f.status.value;
  if (p.can.steer && f.owner.value.trim() !== (p.owner ?? "")) body.owner = f.owner.value.trim();
  if (p.can.goal && f.goal.value.trim() !== p.goal) body.goal = f.goal.value;
  if (p.can.steer && f.kind.value !== p.kind) body.kind = f.kind.value;
  // An activity has none; changing into a project needs one, so it is sent then.
  if (p.can.goal && f.kind.value === "project" && f.done_when.value.trim() !== (p.done_when ?? "")) body.done_when = f.done_when.value;
  if (f.note.value.trim()) body.note = f.note.value.trim();
  try {
    await json(`/api/projects/${p.id}`, "PATCH", body);
    await openProject(p.id);
    renderProjects();
  } catch (err) {
    toast(err.message);
  }
}

document.getElementById("project-form").addEventListener("submit", (e) => { e.preventDefault(); changeProject({}); });
document.querySelectorAll("[data-project-state]").forEach((b) => b.addEventListener("click", async () => {
  const state = b.dataset.projectState;
  if (state === "abandoned" && !await askDanger(isActivity(openedProject) ? "Retire" : "Abandon", `${isActivity(openedProject) ? "Retire" : "Abandon"} ${openedProject.name}? Agents on it are told to stop.`)) return;
  const evidence = state === "done" ? await askEvidence(openedProject.name) : {};
  if (evidence) changeProject({ state, ...evidence });
}));
document.getElementById("project-merge-button").addEventListener("click", async () => {
  const select = document.getElementById("project-form").merge_into, into = Number(select.value);
  if (!into) return;
  const kept = select.selectedOptions[0].textContent;
  if (!await ask(`Merge “${openedProject.name}” into “${kept}”? Its cards and milestones move there and it is closed.`)) return;
  try {
    await json(`/api/projects/${openedProject.id}/merge`, "POST", { into });
    await openProject(into);
    renderProjects();
  } catch (err) {
    toast(err.message);
  }
});
document.querySelector("[data-project-comment]").addEventListener("click", async () => {
  const note = document.getElementById("project-form").note.value.trim();
  if (!note) return;
  try {
    await json(`/api/projects/${openedProject.id}/comments`, "POST", { text: note });
    await openProject(openedProject.id);
  } catch (err) {
    toast(err.message);
  }
});
document.getElementById("refresh-projects").addEventListener("click", renderProjects);
document.getElementById("projects-closed").addEventListener("change", renderProjects);
document.getElementById("projects-kind").addEventListener("change", renderProjects);
document.querySelector('[data-tab="projects"]').addEventListener("click", renderProjects);
let creatingKind = "project";
async function newProject(kind) {
  creatingKind = kind;
  const act = kind === "activity", form = document.getElementById("project-create-form");
  form.reset();
  document.getElementById("project-create-title").textContent = act ? "New activity" : "New project";
  document.getElementById("project-create-goal").innerHTML = act
    ? 'Purpose <span class="hint">(what it keeps in order, and what good looks like)</span>' : 'Goal <span class="hint">(what it is for)</span>';
  document.getElementById("project-create-done").hidden = act;
  form.done_when.required = !act;
  const ids = await json("/api/board/assignees").catch(() => []);
  document.getElementById("project-owners").innerHTML = ids.map((id) => `<option value="${esc(id)}">`).join("");
  openModal("project-create-modal");
}
document.getElementById("add-project").addEventListener("click", () => newProject("project"));
document.getElementById("add-activity").addEventListener("click", () => newProject("activity"));
document.getElementById("project-create-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const body = { name: f.name.value, goal: f.goal.value, kind: creatingKind, links: parseLinks(f.links.value) };
  if (creatingKind === "project") body.done_when = f.done_when.value;
  if (f.owner.value.trim()) body.owner = f.owner.value.trim();
  try {
    try {
      await json("/api/projects", "POST", body);
    } catch (err) {
      // A person decides whether a similar project is the same one.
      if (!err.message.includes("similar open projects") || !await ask(`${err.message}\n\nCreate it anyway?`)) throw err;
      await json("/api/projects", "POST", { ...body, confirm_new: true });
    }
    closeModal("project-create-modal");
    renderProjects();
  } catch (err) {
    toast(err.message);
  }
});
