// Starts the page (who is looking decides what is drawn), then what was always loaded after it: links from outside, go-to (⌘K), theme, the status bar. One of the page's scripts: index.html loads them in order and they share one global scope.
// Who is looking decides what is drawn: a member (backend/members.py) sees their
// own agents and board and nothing else, and the server refuses the rest anyway.
let isMember = false;

async function start() {
  const user = await fetch("/auth/me").then((r) => (r.ok ? r.json() : null)).catch(() => null);
  isMember = user?.role === "member";  // no login (auth off): an operator
  myEmail = user?.email ?? "";
  if (user) {
    document.getElementById("whoami-name").textContent = user.name || user.email || user.sub;
    document.getElementById("whoami").hidden = false;
    setupPush().catch((err) => console.warn("notifications:", err));  // optional: the page works without them
  }
  if (isMember) {
    document.body.classList.add("member");
  } else {
    renderHosts();
    renderTemplates();
    renderCronJobs();
    populateHostSelect();
  }
  renderWorkflows();  // the page opens on Workflows
  if (!isMember) renderClients();
  renderDevices();
  const agents = renderAgents();
  renderBoard();
  await agents;  // a link to an agent needs the list
  await openLink();
}
start();
window.addEventListener("hashchange", openLink);

// ---- links from outside: /go/card/12 arrives here as #card/12 (backend/links.py) ----
async function openLink() {
  const [what, ref] = location.hash.slice(1).split("/");
  if (!what) return;
  history.replaceState(null, "", location.pathname);  // a reload does not open it again; the same link works twice
  const view = { card: "board", request: "workflows", project: "projects", agent: "agents", fleet: "fleet" }[what] ?? what;
  const tab = [...document.querySelectorAll(".tab")].find((t) => t.dataset.tab === view);
  if (!tab || (isMember && tab.classList.contains("op-only"))) return;
  tab.click();
  if (!ref) return;
  if (what === "card") await openCard(Number(ref));
  else if (what === "request") await openRequest(Number(ref));
  else if (what === "project") await openProject(Number(ref));
  else if (what === "agent") {
    if (allAgents.some((a) => a.id === ref)) await openInspect(ref);
    else toast(`No agent "${ref}" that you can see.`);
  } else if (what === "fleet") {
    await renderFleet();
    if (fleetRows.some((r) => r.id === ref)) await openFleetDetail(ref);
    else toast(`No agent "${ref}" in the fleet view.`);
  }
}

// "Copy link" on a dialog: the address that opens it again, for a ticket, a pull request or a message.
function offerLink(modal, what, ref) {
  const actions = document.querySelector(`#${modal} .modal-actions`);
  let button = actions.querySelector(".copy-link");
  if (!button) {
    button = Object.assign(document.createElement("button"), { type: "button", className: "btn copy-link" });
    actions.prepend(button);
    button.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(button.dataset.url);
        button.textContent = "Copied";
      } catch {
        askText("Copy this link", button.dataset.url);  // no clipboard without HTTPS
      }
    });
  }
  button.textContent = "Copy link";
  button.dataset.url = `${location.origin}/go/${what}/${ref}`;
  // Only where the app runs. It does nothing without it: a page cannot ask whether an app is installed.
  if (!/Mac|iPhone|iPad/.test(navigator.userAgent)) return;
  let app = actions.querySelector(".open-app");
  if (!app) {
    app = Object.assign(document.createElement("a"), { className: "btn open-app", textContent: "Open in app" });
    button.after(app);
  }
  app.href = `beacon://${what}/${ref}`;
}

setInterval(() => {
  updateWorkflowBadge();
  if (document.getElementById("agents-view").classList.contains("active")) renderAgents();
  // Agents change the board too; keep it current while it's open.
  if (document.getElementById("board-view").classList.contains("active")) renderBoard();
}, 30000);

// ---- go to (⌘K) ----
// One way to reach anything: each entry opens through the same link handler (openLink) an outside
// link uses, so a card opened here is opened exactly as one opened from a notice.
const palette = document.getElementById("palette");
const paletteInput = document.getElementById("palette-input");
const paletteList = document.getElementById("palette-list");
let paletteItems = [];
let paletteShown = [];
let paletteIndex = 0;

const goLink = (hash) => { location.hash = hash; };  // openLink clears it again, so the same link works twice
const tabLabel = (tab) => [...tab.childNodes].filter((n) => n.nodeType === Node.TEXT_NODE).map((n) => n.textContent).join("").trim();

async function openPalette() {
  paletteInput.value = "";
  palette.showModal();
  const views = [...document.querySelectorAll(".tab")].filter((t) => getComputedStyle(t).display !== "none")  // hidden, or not for members
    .map((t) => ({ label: tabLabel(t), kind: "View", go: () => t.click() }));
  paletteItems = views;
  showPalette();
  const [agents, cards, projects] = await Promise.all([
    (allAgents.length ? Promise.resolve(allAgents) : api.list("agents")).catch(() => []),
    json("/api/board").catch(() => []),
    json("/api/projects").catch(() => []),
  ]);
  paletteItems = [
    ...views,
    ...agents.map((a) => ({ label: a.id, kind: "Agent", go: () => goLink(`agent/${a.id}`) })),
    ...projects.map((p) => ({ label: p.name, kind: "Project", go: () => goLink(`project/${p.id}`) })),
    ...cards.map((c) => ({ label: `#${c.id} ${c.title}`, kind: c.state, go: () => goLink(`card/${c.id}`) })),
  ];
  if (palette.open) showPalette();
}

function showPalette() {
  const q = paletteInput.value.trim().toLowerCase();
  const number = q.match(/^([#!])(\d+)$/);
  const typed = number ? [number[1] === "#"
    ? { label: `Card #${number[2]}`, kind: "Open", go: () => goLink(`card/${number[2]}`) }
    : { label: `Request !${number[2]}`, kind: "Open", go: () => goLink(`request/${number[2]}`) }] : [];
  const hits = paletteItems.filter((i) => i.label.toLowerCase().includes(q));
  // What starts with the words typed comes first; the rest keeps its order (views, agents, projects, cards).
  hits.sort((a, b) => b.label.toLowerCase().startsWith(q) - a.label.toLowerCase().startsWith(q));
  paletteShown = [...typed, ...hits].slice(0, 30);
  paletteIndex = Math.min(paletteIndex, Math.max(paletteShown.length - 1, 0));
  paletteList.innerHTML = paletteShown.map((item, i) => `<li role="option" data-i="${i}" aria-selected="${i === paletteIndex}">
    <span>${esc(item.label)}</span><span class="hint">${esc(item.kind)}</span></li>`).join("")
    || '<li class="hint" aria-disabled="true">Nothing by that name.</li>';
  paletteList.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
}

function runPalette(i) {
  const item = paletteShown[i];
  if (!item) return;
  palette.close();
  item.go();
}

paletteInput.addEventListener("input", () => { paletteIndex = 0; showPalette(); });
paletteInput.addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown" || e.key === "ArrowUp") {
    e.preventDefault();
    const n = paletteShown.length || 1;
    paletteIndex = (paletteIndex + (e.key === "ArrowDown" ? 1 : n - 1)) % n;
    showPalette();
  } else if (e.key === "Enter") {
    e.preventDefault();
    runPalette(paletteIndex);
  }
});
paletteList.addEventListener("click", (e) => runPalette(Number(e.target.closest("[data-i]")?.dataset.i)));
paletteList.addEventListener("mousemove", (e) => {
  const i = Number(e.target.closest("[data-i]")?.dataset.i ?? paletteIndex);
  if (i !== paletteIndex) { paletteIndex = i; showPalette(); }
});
palette.addEventListener("click", (e) => { if (e.target === palette) palette.close(); });  // a click beside it
document.getElementById("palette-open").addEventListener("click", openPalette);
// ⌘K on a Mac, Ctrl+K elsewhere; Ctrl+K stays a text field's own on a Mac (it deletes to the line's end).
const onMac = /Mac|iPhone|iPad/.test(navigator.userAgent);
document.addEventListener("keydown", (e) => {
  if (e.key.toLowerCase() !== "k" || !(onMac ? e.metaKey : e.ctrlKey) || e.shiftKey || e.altKey || askDialog.open) return;
  e.preventDefault();
  if (palette.open) palette.close(); else openPalette();
});

// ---- theme (theme.js applies it before the first paint) ----
const themePick = document.getElementById("theme-pick");
themePick.value = document.documentElement.dataset.theme ?? "";
themePick.addEventListener("change", () => {
  if (themePick.value) localStorage.setItem("beacon-theme", themePick.value);
  else localStorage.removeItem("beacon-theme");
  applyTheme(themePick.value);
});

// ---- status bar ----
// The version this page was loaded at. A newer Beacon behind an open page is said, never acted on:
// the page reloads when the person says so, not under a half-typed form.
let pageVersion = null;
let laterVersion = null;
async function checkVersion() {
  const { version } = await json("/api/version");
  if (pageVersion === null) {
    pageVersion = version;
    document.getElementById("beacon-version").textContent = `v${version}`;
    return;
  }
  const newer = version !== pageVersion && version !== laterVersion;
  document.getElementById("sb-update").hidden = !newer;
  document.getElementById("sb-refresh").textContent = `v${version} is ready · Refresh`;
  document.getElementById("sb-later").dataset.version = version;
}
document.getElementById("sb-refresh").addEventListener("click", () => location.reload());
document.getElementById("sb-later").addEventListener("click", (e) => {
  laterVersion = e.currentTarget.dataset.version;
  document.getElementById("sb-update").hidden = true;
});

// Agents that do not answer, or sync with an older script: the same availability the Agents tab
// reads (no SSH), so the status bar adds one call every two minutes and none while the page is hidden.
function showFleetReadout(all) {
  const states = Object.values(all);
  const offline = states.filter((s) => s.state === "offline").length;
  const outdated = states.filter((s) => s.sync === "outdated").length;
  const words = [offline && `${offline} offline`, outdated && `${outdated} sync outdated`].filter(Boolean);
  const chip = document.getElementById("sb-agents");
  chip.textContent = words.join(" · ");
  chip.hidden = words.length === 0;
}

function refreshStatusBar() {
  if (document.hidden) return;
  checkVersion().catch(() => {});  // cosmetic: no version label beats a broken page
  api.availability().then(showFleetReadout).catch(() => {});
}
document.querySelectorAll(".statusbar [data-go]").forEach((chip) => chip.addEventListener("click", () =>
  document.querySelector(`.tab[data-tab="${chip.dataset.go}"]`).click()));
refreshStatusBar();
setInterval(refreshStatusBar, 120000);
