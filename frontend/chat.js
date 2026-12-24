// Chat with your own agents, in the page (backend/chat.py; docs/chat-plan.md). Same API as the
// app. The browser's session is enough: it lasts hours, not months as a device's login does.
// Everything an agent wrote goes into the page as text, never as markup, and is never a link.
(() => {
  const $ = (id) => document.getElementById(id);
  const view = $("chat-view");

  let agents = [], profiles = {}, threads = [];
  let open = null;          // {agent, thread}: thread is null until the first message
  let messages = [], questions = [], replying = null, attachment = null;
  let reading = null;       // aborts the running long poll
  let sending = false;
  let me = null;            // this person's email, to tell a guest's conversation from their own
  let helpUntil = null;     // how long the operator may still help in the open guest conversation

  const name = (id) => profiles[id]?.name || id;
  const mine = (id) => agents.some((a) => a.id === id && !a.guest);
  // A guest conversation (docs/guest-help.md): `own` when I am the guest, else I am the owner reading it.
  const guestView = () => {
    if (!open) return null;
    const thread = threads.find((t) => t.id === open.thread);
    if (thread) return thread.guest ? { own: thread.guest === me, who: thread.guest } : null;
    return open.thread || mine(open.agent) ? null : { own: true, who: me };
  };
  const shown = () => view.classList.contains("active") && !document.hidden;

  function el(tag, props = {}, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children.filter((c) => c !== null && c !== undefined && c !== ""));
    return node;
  }

  // ``` blocks, `code` and **bold**: enough to read an agent, built as nodes from text.
  function formatted(text) {
    const out = document.createDocumentFragment();
    text.split("```").forEach((part, i) => {
      if (i % 2) {
        out.append(el("pre", { textContent: part.replace(/^[a-z]*\n/, "").replace(/\n$/, "") }));
        return;
      }
      for (const piece of part.split(/(`[^`\n]+`|\*\*[^*\n]+\*\*)/)) {
        if (/^`.+`$/.test(piece)) out.append(el("code", { textContent: piece.slice(1, -1) }));
        else if (/^\*\*.+\*\*$/.test(piece)) out.append(el("strong", { textContent: piece.slice(2, -2) }));
        else out.append(piece);
      }
    });
    linkNumbers(out);  // "#12" opens the card, "!12" the request (app.js)
    return out;
  }

  function face(id) {
    const version = profiles[id]?.avatar;
    if (version) return el("img", { className: "chat-face", src: `/api/profiles/${encodeURIComponent(id)}/avatar?v=${version}`, alt: "" });
    return el("span", { className: "chat-face", textContent: name(id).slice(0, 1).toUpperCase(), ariaHidden: "true" });
  }

  function problem(text) {
    $("chat-problem").textContent = text || "";
  }

  async function run(work) {
    try {
      problem("");
      await work();
    } catch (err) {
      problem(err.message);
    }
  }

  // ---- the list ----
  async function loadList() {
    me ??= (await fetch("/auth/me").then((r) => (r.ok ? r.json() : null)).catch(() => null))?.email?.toLowerCase() ?? null;
    [agents, profiles, threads] = await Promise.all([
      json("/api/chat/agents"), json("/api/profiles").catch(() => profiles), json("/api/chat/threads"),
    ]);
    $("chat-tab").hidden = agents.length === 0;
    const unread = threads.filter((t) => t.unread > 0 && !t.guest).length;
    $("chat-badge").textContent = unread;
    $("chat-badge").hidden = unread === 0;
    if (searched()) await search();
    else drawList();
  }

  // ---- search ----
  let found = [];
  const searched = () => $("chat-search").value.trim();
  async function search() {
    const asked = searched();
    const answer = asked ? await json(`/api/chat/search?q=${encodeURIComponent(asked)}`) : [];
    if (asked !== searched()) return;  // typed on meanwhile: that search answers
    found = answer;
    drawList();
  }

  // ---- elsewhere: each agent's other conversations (the terminal, Telegram…), asked of it live ----
  // Beacon keeps none of them: a conversation is read from the agent and continued as a copy.
  const PLATFORMS = { cli: "Terminal", tui: "Terminal", local: "Terminal", oneshot: "Terminal", desktop: "Desktop",
    telegram: "Telegram", deltachat: "Delta Chat", discord: "Discord", slack: "Slack", whatsapp: "WhatsApp",
    signal: "Signal", matrix: "Matrix", email: "Email", sms: "SMS" };
  const platform = (source) => PLATFORMS[source] ?? (source ? source[0].toUpperCase() + source.slice(1) : "Other");
  let elsewhere = [], other = null;

  async function loadElsewhere() {
    elsewhere = await json("/api/chat/elsewhere").catch(() => elsewhere);
    drawElsewhere();
  }

  function drawElsewhere() {
    const box = $("chat-elsewhere");
    const rows = elsewhere.flatMap((a) => a.sessions.map((s) => ({ ...s, agent: a.agent })))
      .sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0));
    const away = elsewhere.filter((a) => a.problem).map((a) => name(a.agent));
    if (searched() || (!rows.length && !away.length)) return box.replaceChildren();
    const groups = new Map();
    for (const s of rows) groups.set(platform(s.source), [...(groups.get(platform(s.source)) ?? []), s]);
    box.replaceChildren(el("h2", { textContent: "Elsewhere" }),
      ...[...groups].flatMap(([title, list]) => [el("h3", { textContent: title }), el("ul", {}, ...list.map((s) => {
        const button = el("button", { type: "button",
          className: "chat-thread" + (other?.session.id === s.id && other?.agent === s.agent ? " current" : "") },
          face(s.agent),
          el("span", { className: "chat-thread-text" },
            el("span", { className: "chat-thread-name", textContent: name(s.agent) }),
            el("span", { className: "chat-thread-title", textContent: s.title || s.preview || "Untitled" }),
            s.updated_at ? el("span", { className: "hint", textContent: ago(Math.max(0, Math.round(Date.now() / 1000 - s.updated_at))) }) : null));
        button.addEventListener("click", () => run(() => showOther(s.agent, s)));
        return el("li", {}, button);
      }))]),
      ...(rows.length ? [] : [el("p", { className: "hint", textContent: "Nothing from other places yet." })]),
      ...(away.length ? [el("p", { className: "hint", textContent: `Not listed while away: ${away.join(", ")}.` })] : []));
  }

  async function showOther(agent, session) {
    if (open) close();
    other = { agent, session };
    view.querySelector(".chat").classList.add("opened");
    $("chat-empty").hidden = true;
    $("chat-other").hidden = false;
    $("chat-other-problem").textContent = "";
    $("chat-other-title").replaceChildren(face(agent), el("strong", { textContent: name(agent) }),
      el("span", { className: "hint", textContent: `${platform(session.source)} · ${session.title || session.preview || "Untitled"}` }));
    $("chat-other-messages").replaceChildren(el("p", { className: "hint", textContent: "Asking the agent…" }));
    drawElsewhere();
    try {
      const said = await json(`/api/chat/agents/${encodeURIComponent(agent)}/sessions/${encodeURIComponent(session.id)}`);
      if (other?.session !== session) return;  // another was opened meanwhile
      $("chat-other-messages").replaceChildren(...said.messages.map((m) => el("div",
        { className: "chat-message " + (m.role === "user" ? "mine" : "theirs") },
        el("div", { className: "chat-bubble" }, m.role === "user" ? m.text : formatted(m.text)))));
      if (!said.messages.length) $("chat-other-messages").replaceChildren(el("p", { className: "hint", textContent: "Nothing said in it." }));
    } catch (err) {
      $("chat-other-messages").replaceChildren();
      $("chat-other-problem").textContent = err.message;
    }
  }

  function closeOther() {
    other = null;
    view.querySelector(".chat").classList.remove("opened");
    $("chat-other").hidden = true;
    $("chat-empty").hidden = false;
    drawElsewhere();
  }

  $("chat-other-back").addEventListener("click", closeOther);
  $("chat-other-continue").addEventListener("click", async () => {
    const { agent, session } = other ?? {};
    if (!agent) return;
    const button = $("chat-other-continue");
    button.disabled = true;
    try {
      const thread = await json(`/api/chat/agents/${encodeURIComponent(agent)}/sessions/${encodeURIComponent(session.id)}/continue`,
        "POST", { title: session.title || session.preview || "" });
      closeOther();
      await loadList();
      show(agent, thread.id);
    } catch (err) {
      $("chat-other-problem").textContent = err.message;
    } finally {
      button.disabled = false;
    }
  });

  function drawList() {
    const select = $("chat-agent");
    const chosen = select.value;
    const option = (a) => el("option", { value: a.id, textContent: name(a.id) === a.id ? a.id : `${name(a.id)} (${a.id})` });
    const own = agents.filter((a) => !a.guest), others = agents.filter((a) => a.guest);
    select.replaceChildren(...own.map(option),
      ...(others.length ? [el("optgroup", { label: "As a guest (someone else's agent)" }, ...others.map(option))] : []));
    if (agents.some((a) => a.id === chosen)) select.value = chosen;
    $("chat-models").hidden = !agents.some((a) => a.id === select.value && a.models);
    const listed = searched() ? found : threads;
    $("chat-threads").replaceChildren(...listed.map((t) => {
      const unread = !t.guest && t.unread > 0;
      const button = el("button", { type: "button",
        className: "chat-thread" + (open?.thread === t.id ? " current" : "") + (unread ? " unread" : "") },
        face(t.agent),
        el("span", { className: "chat-thread-text" },
          el("span", { className: "chat-thread-name" },
            name(t.agent),
            t.pinned ? el("span", { className: "chat-pinned", textContent: "pinned" }) : "",
            unread ? el("span", { className: "tab-badge", textContent: t.unread, ariaLabel: `${t.unread} unread` }) : ""),
          t.guest ? el("span", { className: "chat-note", textContent: t.guest === me ? "you, as a guest" : `with ${t.guest}` }) : null,
          el("span", { className: "chat-thread-title", textContent: t.title }),
          el("span", { className: "hint", textContent: t.match ?? t.last })));
      button.addEventListener("click", () => show(t.agent, t.id));
      return el("li", {}, button);
    }));
    if (!listed.length) $("chat-threads").replaceChildren(
      el("li", { className: "hint", textContent: searched() ? "Nothing found in the last 30 days." : "No conversations yet." }));
    drawElsewhere();
  }

  // ---- one conversation ----
  function show(agent, thread) {
    if (other) closeOther();
    open = { agent, thread };
    messages = [];
    questions = [];
    replying = null;
    attachment = null;
    helpUntil = agents.find((a) => a.id === agent)?.help_until ?? null;
    problem("");
    view.querySelector(".chat").classList.add("opened");
    $("chat-empty").hidden = true;
    $("chat-pane").hidden = false;
    // append skips nothing: leave the second name out rather than pass nothing, which prints "null".
    $("chat-title").replaceChildren(face(agent), el("strong", { textContent: name(agent) }));
    if (name(agent) !== agent) $("chat-title").append(el("span", { className: "hint", textContent: agent }));
    $("chat-text").placeholder = `Message ${name(agent)}`;
    drawList();
    draw();
    follow();
    $("chat-text").focus();
  }

  function close() {
    open = null;
    reading?.abort();
    view.querySelector(".chat").classList.remove("opened");
    $("chat-empty").hidden = false;
    $("chat-pane").hidden = true;
    drawList();
  }

  // The long poll, only while the conversation is in front: reading marks it read, and Beacon
  // holds back notices for a conversation someone is reading.
  async function follow() {
    reading?.abort();
    const mine = reading = new AbortController();
    const target = open;
    let rev = null;
    while (target?.thread && open === target && shown() && !mine.signal.aborted) {
      try {
        const answer = await (await fetch(`/api/chat/threads/${target.thread}` + (rev === null ? "" : `?since=${rev}`), { signal: mine.signal })).json();
        if (!answer.messages) throw new Error(answer.detail || "could not read the conversation");
        if (open !== target) return;
        const byId = new Map((rev === null ? [] : messages).map((m) => [m.id, m]));
        answer.messages.forEach((m) => byId.set(m.id, m));
        messages = [...byId.values()].sort((a, b) => a.id - b.id);
        rev = answer.rev;
        helpUntil = answer.help_until;
        draw();
      } catch (err) {
        if (mine.signal.aborted) return;
        problem(err.message);
        await new Promise((done) => setTimeout(done, 5000));
      }
    }
  }

  const note = (m, newest) => (!m.final && newest ? "writing…"
    : { queued: "waiting for the agent", cancelled: "not sent: you took it back", expired: "not delivered: the agent was away too long" }[m.state]);

  // Hermes's own prompt also offers "always", which Beacon refuses: two buttons while it is the latest thing said.
  const awaitsApproval = () => {
    const last = [...messages].reverse().find((m) => m.kind !== "activity");
    return !!last && last.sender === "agent" && last.text.includes("requires approval") && last.text.includes("/approve");
  };

  function bubble(m, newest) {
    if (m.kind === "activity") {
      const steps = m.text.split("\n");
      return el("details", { className: "chat-activity" },
        el("summary", { textContent: steps.length === 1 ? steps[0] : `${steps.length} steps` }),
        el("pre", { textContent: m.text }));
    }
    const owner = m.sender === "owner";
    const body = el("div", { className: "chat-bubble" });
    const quoted = m.reply_to && messages.find((x) => x.id === m.reply_to);
    if (quoted) body.append(el("div", { className: "chat-quote", textContent: quoted.text.slice(0, 120) }));
    if (m.file) {
      const get = el("button", { type: "button", className: "link-btn", textContent: `${m.file.name} · ${Math.ceil(m.file.size / 1024)} KB` });
      get.addEventListener("click", () => run(() => download(m)));
      body.append(get);
      if (owner && m.text) body.append(el("div", { textContent: m.text }));
    } else {
      body.append(owner ? m.text : formatted(m.text));
    }
    const actions = el("div", { className: "chat-note" });
    const said = note(m, newest);
    if (said) actions.append(el("span", { textContent: said }));
    const guest = guestView();
    const reading = !!guest && !guest.own;  // the owner reads the operator's conversation: nothing to do to it
    const answer = el("button", { type: "button", className: "link-btn", textContent: "Reply" });
    answer.addEventListener("click", () => { replying = m; draw(); $("chat-text").focus(); });
    if (!reading) actions.append(answer);
    if (m.state === "queued" && !reading) {
      const back = el("button", { type: "button", className: "link-btn", textContent: "Take back" });
      back.addEventListener("click", () => run(() => request(`/api/chat/messages/${m.id}`, "DELETE")));
      actions.append(back);
    }
    const who = owner && reading ? guest.who
      : !m.agent ? null : owner ? `to ${m.agent.split(",").map(name).join(", ")}` : name(m.agent);
    return el("div", { className: "chat-message " + (owner ? "mine" : "theirs") },
      who ? el("div", { className: "chat-note", textContent: who }) : null, body, actions);
  }

  function draw() {
    const box = $("chat-messages");
    const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
    box.replaceChildren(...messages.map((m, i) => bubble(m, i === messages.length - 1)));
    if (!messages.length && open?.thread) box.append(el("p", { className: "hint", textContent: "What was said before stays with the agent and is not shown here; it remembers it." }));
    if (atEnd || messages.length < 2) box.scrollTop = box.scrollHeight;
    const guest = guestView();
    const reading = !!guest && !guest.own;  // the owner, in the operator's conversation
    $("chat-delete").hidden = !open?.thread;
    $("chat-pin").hidden = $("chat-rename").hidden = !open?.thread || reading;
    $("chat-pin").textContent = current()?.pinned ? "Unpin" : "Pin";
    $("chat-stop").hidden = !open?.thread || reading;
    $("chat-model").hidden = !open?.thread || !!guest || !agents.find((a) => a.id === open.agent)?.models;
    $("chat-send").hidden = reading;
    $("chat-attach").hidden = !!guest;  // a guest sends no files
    $("chat-approval").hidden = !!guest || !awaitsApproval();
    drawGuest(guest);
    const context = $("chat-context");
    context.replaceChildren();
    const drop = (label, clear) => {
      const x = el("button", { type: "button", className: "link-btn", textContent: "Remove" });
      x.addEventListener("click", () => { clear(); draw(); });
      context.append(el("div", { className: "chat-note" }, el("span", { textContent: label }), x));
    };
    if (replying) drop(`Replying to: ${replying.text.slice(0, 80)}`, () => { replying = null; });
    if (attachment) drop(`Attached: ${attachment.name}`, () => { attachment = null; $("chat-file").value = ""; });
    drawQuestion();
  }

  const until = () => (helpUntil && helpUntil * 1000 > Date.now()
    ? new Date(helpUntil * 1000).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" }) : null);

  function drawGuest(guest) {
    const box = $("chat-guest");
    box.hidden = !guest;
    if (!guest) return;
    const yes = until();
    if (guest.own) {
      box.replaceChildren(el("span", { textContent: yes
        ? `You are a guest, and the owner lets you help until ${yes}: the agent uses its tools for you.`
        : "You are a guest: the agent uses no tools for you. Its owner can let you help. They can read this." }));
      return;
    }
    const help = (hours) => run(async () => {
      helpUntil = (await json(`/api/chat/agents/${encodeURIComponent(open.agent)}/help`, "PUT", { hours })).help_until;
      draw();
    });
    const buttons = el("div", { className: "chat-buttons" });
    if (yes) {
      const stop = el("button", { type: "button", className: "btn", textContent: "Stop helping" });
      stop.addEventListener("click", () => help(0));
      buttons.append(stop);
    } else {
      for (const hours of [1, 4, 24]) {
        const button = el("button", { type: "button", className: "btn", textContent: `${hours} h` });
        button.addEventListener("click", async () => {
          if (await ask(`Let the operator help for ${hours} h? Your agent will use its tools for them.`)) help(hours);
        });
        buttons.append(button);
      }
    }
    box.replaceChildren(el("span", { textContent: `${guest.who}'s conversation with your agent. ` + (yes
      ? `You let them help until ${yes}.` : "The agent uses no tools for them. Let them help:") }), buttons);
  }

  // A question of Hermes asked in this conversation; typing an answer works too.
  function drawQuestion() {
    const box = $("chat-question");
    const q = questions.filter((x) => x.thread_id === open?.thread && x.state === "pending" && x.expires_at * 1000 > Date.now()).pop();
    if (!q) { box.replaceChildren(); box.dataset.id = ""; return; }
    if (box.dataset.id === String(q.id)) return;  // keep what is ticked
    box.dataset.id = q.id;
    const reply = (body) => run(async () => {
      await request(`/api/hermes-questions/${q.id}`, "POST", body);
      questions = questions.filter((x) => x.id !== q.id);
      drawQuestion();
    });
    const choices = q.choices.map((choice, i) => {
      if (q.multi) return el("label", { className: "chat-choice" }, el("input", { type: "checkbox", value: String(i) }), choice);
      const button = el("button", { type: "button", className: "chat-choice", textContent: choice });
      button.addEventListener("click", () => reply({ picked: [i], text: "", skip: false }));
      return button;
    });
    const row = el("div", { className: "chat-buttons" });
    if (q.multi) {
      const send = el("button", { type: "button", className: "btn primary", textContent: "Send selected" });
      send.addEventListener("click", () => {
        const picked = [...box.querySelectorAll("input:checked")].map((c) => Number(c.value));
        if (picked.length) reply({ picked, text: "", skip: false });
      });
      row.append(send);
    }
    const skip = el("button", { type: "button", className: "link-btn", textContent: "Skip" });
    skip.addEventListener("click", () => reply({ picked: [], text: "", skip: true }));
    row.append(skip);
    box.replaceChildren(...choices, row);
  }

  async function download(m) {
    const blob = await (await request(`/api/chat/messages/${m.id}/file`)).blob();
    const link = el("a", { href: URL.createObjectURL(blob), download: m.file.name });
    link.click();
    URL.revokeObjectURL(link.href);
  }

  async function upload(agent, thread, file, text) {
    const params = new URLSearchParams({ agent, name: file.name, text });
    if (thread) params.set("thread", thread);
    const r = await fetch(`/api/chat/files?${params}`, { method: "POST", headers: { "Content-Type": "application/octet-stream" }, body: file });
    const answer = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(describe(answer.detail) || r.statusText);
    return answer;
  }

  async function send(words) {
    const command = words.startsWith("/");
    const file = command ? null : attachment;  // a command goes alone; the file stays picked
    if (!open || sending || (!words && !file)) return;
    sending = true;
    const target = open;
    await run(async () => {
      let started = null;
      if (file) started = await upload(target.agent, target.thread, file, words);
      else if (target.thread) await json(`/api/chat/threads/${target.thread}/messages`, "POST", { text: words, reply_to: command ? null : replying?.id ?? null });
      else started = await json("/api/chat/threads", "POST", { agent: target.agent, text: words });
      if (file) { attachment = null; $("chat-file").value = ""; }
      if ($("chat-text").value.trim() === words) $("chat-text").value = "";
      replying = null;
      if (!target.thread && started) { target.thread = started.id; follow(); }
      draw();
      await loadList();
    });
    sending = false;
  }

  // A file pasted or dropped on the conversation is attached as a picked one is: nothing goes until Send.
  function attach(file) {
    if (!file || !open || $("chat-attach").hidden || $("chat-send").hidden) return;  // a guest sends no files
    attachment = file;
    $("chat-file").value = "";
    draw();
    $("chat-text").focus();
  }

  const current = () => threads.find((t) => t.id === open?.thread);
  const changeThread = (change) => run(async () => {
    await json(`/api/chat/threads/${open.thread}`, "PATCH", change);
    await loadList();
    draw();
  });

  // ---- wiring ----
  $("chat-pin").addEventListener("click", () => changeThread({ pinned: !current()?.pinned }));
  $("chat-rename").addEventListener("click", async () => {
    const title = (await askText("Name this conversation", current()?.title ?? ""))?.trim();
    if (title) changeThread({ title });
  });
  $("chat-text").addEventListener("paste", (e) => {
    const file = e.clipboardData.files[0];
    const words = e.clipboardData.getData("text/plain");
    if (!file || (words && words !== file.name)) return;  // words paste as words
    e.preventDefault();
    attach(file);
  });
  const carriesFiles = (e) => e.dataTransfer.types.includes("Files");
  // Always taken, even where nothing may be attached: otherwise the browser leaves the page for the file.
  $("chat-pane").addEventListener("dragover", (e) => { if (carriesFiles(e)) e.preventDefault(); });
  $("chat-pane").addEventListener("drop", (e) => {
    if (!carriesFiles(e)) return;
    e.preventDefault();
    attach(e.dataTransfer.files[0]);
  });
  let typing;
  $("chat-search").addEventListener("input", () => {
    clearTimeout(typing);
    typing = setTimeout(() => run(search), 250);
  });
  $("chat-new").addEventListener("submit", (e) => {
    e.preventDefault();
    if ($("chat-agent").value) show($("chat-agent").value, null);
  });
  $("chat-send").addEventListener("submit", (e) => {
    e.preventDefault();
    send($("chat-text").value.trim());
  });
  $("chat-text").addEventListener("keydown", (e) => {
    // Return sends, Shift+Return makes a new line; not while a word is still being composed.
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      send($("chat-text").value.trim());
    }
  });
  $("chat-file").addEventListener("change", () => { attachment = $("chat-file").files[0] || null; draw(); });
  $("chat-stop").addEventListener("click", () => send("/stop"));
  $("chat-model").addEventListener("click", () => window.beaconModels(open.agent, name(open.agent), send));
  $("chat-agent").addEventListener("change", () => {
    $("chat-models").hidden = !agents.some((a) => a.id === $("chat-agent").value && a.models);
  });
  $("chat-models").addEventListener("click", () => window.beaconModels($("chat-agent").value, name($("chat-agent").value)));
  $("chat-approve").addEventListener("click", async () => {
    if (await ask("Let the agent run this command once?")) send("/approve");
  });
  $("chat-deny").addEventListener("click", () => send("/deny"));
  $("chat-back").addEventListener("click", close);
  $("chat-delete").addEventListener("click", async () => {
    if (!open?.thread || !await askDanger("Delete", "Delete this conversation here? The agent keeps what it remembers.")) return;
    run(async () => {
      await request(`/api/chat/threads/${open.thread}`, "DELETE");
      close();
      await loadList();
    });
  });
  $("chat-tab").addEventListener("click", () => run(async () => { await loadList(); if (open) follow(); loadElsewhere(); }));
  document.querySelectorAll(".tab").forEach((tab) => tab.addEventListener("click", () => { if (tab.id !== "chat-tab") reading?.abort(); }));
  document.addEventListener("visibilitychange", () => { if (document.hidden) reading?.abort(); else if (shown() && open) follow(); });
  // "Discuss with" from another view (a project): a new conversation with the agent, the draft in the box.
  // The caller offers it only for an agent in the chat list, as the app does (ChatCards.swift).
  window.beaconDiscuss = (agent, draft) => {
    $("chat-tab").click();
    show(agent, null);
    $("chat-text").value = draft;
  };

  setInterval(async () => {
    if (!shown() || !open?.thread) return;
    questions = await json("/api/hermes-questions").catch(() => questions);
    drawQuestion();
  }, 3000);
  // The tab appears once there is an agent of yours to talk with; no login or no chat: it stays away.
  const refresh = () => loadList().catch(() => {});
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 30000);
})();
