// An agent's models, picked by its owner (backend/agent_models.py): the provider and default model,
// each task's, and in a conversation a model for that conversation only. The list is the agent's own,
// asked of it live, so it holds only what the agent has a key or a login for. A model typed by hand
// is taken too: a provider's list here is its curated one, not all it serves.
(() => {
  const $ = (id) => document.getElementById(id);
  const dialog = $("models");
  const MODEL = /^[A-Za-z0-9][A-Za-z0-9._:@/+-]{0,199}$/;
  let agent = null, list = null, send = null, made = 0;

  function el(tag, props = {}, ...children) {
    const node = Object.assign(document.createElement(tag), props);
    node.append(...children.filter((c) => c !== null && c !== undefined && c !== ""));
    return node;
  }
  const say = (text) => { $("models-problem").textContent = text || ""; };

  // A provider and a model of it: the model box offers the provider's list and takes any name.
  function picker(providers, provider, model, auto) {
    const select = el("select", { ariaLabel: "Provider" },
      ...(auto ? [el("option", { value: "auto", textContent: "Auto (Hermes picks)" })] : []),
      ...providers.map((p) => el("option", { value: p.slug, disabled: p.login,
        textContent: p.login ? `${p.name} (log in again on the host)` : p.name })));
    if (provider && ![...select.options].some((o) => o.value === provider)) {
      select.append(el("option", { value: provider, disabled: true, textContent: `${provider} (no key or login now)` }));
    }
    select.value = provider || (auto ? "auto" : providers.find((p) => !p.login)?.slug ?? "");
    const options = el("datalist", { id: `models-list-${++made}` });
    const input = el("input", { value: model || "", placeholder: "Model", autocomplete: "off", spellcheck: false, ariaLabel: "Model" });
    input.setAttribute("list", options.id);
    const fill = () => {
      const chosen = providers.find((p) => p.slug === select.value);
      options.replaceChildren(...(chosen?.models ?? []).map((m) => el("option", { value: m })));
      input.disabled = select.value === "auto";
      const more = chosen && chosen.total > chosen.models.length ? `${chosen.models.length} of ${chosen.total} listed; type another` : "";
      input.title = more;
    };
    select.addEventListener("change", () => { input.value = ""; fill(); });
    fill();
    return { select, input, options, value: () => ({ provider: select.value, model: select.value === "auto" ? "" : input.value.trim() }) };
  }

  async function save(task, choice) {
    if (choice.model && !MODEL.test(choice.model)) throw new Error("That is not a model name.");
    list = await json(`/api/chat/agents/${encodeURIComponent(agent)}/models`, "PUT", { task, ...choice, confirm: true });
    if (list.warning) toast(list.warning);
    else toast(task === "default" ? "Default model saved: new conversations use it." : "Saved.");
    draw();
  }

  function line(label, about, task, providers, provider, model, auto) {
    const pick = picker(providers, provider, model, auto);
    const button = el("button", { type: "button", className: "btn", textContent: "Save" });
    button.addEventListener("click", () => run(() => save(task, pick.value())));
    return el("div", { className: "models-row" },
      el("div", { className: "models-label" }, el("strong", { textContent: label }), about ? el("span", { className: "hint", textContent: about }) : null),
      pick.select, pick.input, pick.options, button);
  }

  function draw() {
    const box = $("models-body");
    const usable = list.providers;
    const parts = [];
    if (send) {
      const pick = picker(usable.filter((p) => p.chat), list.provider, list.model, false);
      const use = el("button", { type: "button", className: "btn primary", textContent: "Use here" });
      use.addEventListener("click", () => {
        const { provider, model } = pick.value();
        if (!MODEL.test(model)) return say("Pick or type a model.");
        send(`/model ${model} --provider ${provider} --session`);
        dialog.close();
      });
      const reset = el("button", { type: "button", className: "btn", textContent: "Back to the default" });
      reset.addEventListener("click", () => { send("/model reset"); dialog.close(); });
      parts.push(el("h3", { textContent: "This conversation" }),
        el("p", { className: "hint", textContent: "Only this conversation; the agent's default stays as it is." }),
        el("div", { className: "models-row" }, pick.select, pick.input, pick.options, use, reset));
    }
    parts.push(el("h3", { textContent: "Default" }),
      line("Main model", "what every new conversation starts with", "default", usable, list.provider, list.model, false));
    if (list.tasks.length) {
      parts.push(el("h3", { textContent: "Tasks" }),
        el("p", { className: "hint", textContent: "Auto: Hermes picks, usually the main model or a cheap one of its provider." }),
        ...list.tasks.map((t) => t.custom
          ? el("div", { className: "models-row" }, el("div", { className: "models-label" }, el("strong", { textContent: t.name }),
              el("span", { className: "hint", textContent: "a custom endpoint, set on the host" })))
          : line(t.name, t.about, t.task, usable.filter((p) => p.tasks), t.provider, t.model, true)));
    }
    box.replaceChildren(...parts);
  }

  async function run(work) {
    try { say(""); await work(); } catch (err) { say(err.message); }
  }

  // `chatSend`: from a conversation, a function that sends there; the dialog then offers a model for it.
  window.beaconModels = (agentId, title, chatSend = null) => {
    agent = agentId;
    send = chatSend;
    list = null;
    $("models-title").textContent = `${title}: models`;
    $("models-body").replaceChildren(el("p", { className: "hint", textContent: "Asking the agent…" }));
    say("");
    if (!dialog.open) dialog.showModal();
    run(async () => {
      list = await json(`/api/chat/agents/${encodeURIComponent(agentId)}/models`);
      if (agent === agentId) draw();
    });
  };
  $("models-close").addEventListener("click", () => dialog.close());
})();
