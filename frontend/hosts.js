// Hosts: the list and the add/edit form. One of the page's scripts: index.html loads them in order and they share one global scope.
// ---- hosts ----
async function renderHosts() {
  renderRows("hosts", await api.list("hosts"), (h) => `
      <td>${esc(h.id)}</td>
      <td>${esc(h.address)}</td>
      <td>${h.ssh ? esc(h.ssh.user) : '<span class="hint">no SSH (A2A only)</span>'}</td>
      <td>${esc(h.ssh?.key ?? h.ssh?.config_file ?? "")}</td>
      <td>${esc(h.ssh?.port ?? "")}</td>
      <td>${esc(h.tags.join(", "))}</td>
      <td class="row-actions">
        <button class="link-btn" data-edit="${esc(h.id)}">Edit</button>
        <button class="link-btn danger" data-del="${esc(h.id)}">Delete</button>
      </td>`, { edit: editHost, del: deleteHost });
}

function fillHostForm(h) {
  const f = document.getElementById("host-form");
  f.id.value = h?.id ?? "";
  f.id.readOnly = !!h;
  f.address.value = h?.address ?? "";
  f.ssh_user.value = h?.ssh?.user ?? "";
  f.ssh_port.value = h?.ssh?.port ?? 22;
  f.ssh_key.value = h?.ssh?.key ?? "";
  f.ssh_config_file.value = h?.ssh?.config_file ?? "";
  f.terminal_node.value = h?.terminal_node ?? "";
  f.tags.value = h?.tags.join(", ") ?? "";
  document.getElementById("host-modal-title").textContent = h ? `Edit ${h.id}` : "Add host";
}

document.getElementById("add-host").addEventListener("click", () => {
  fillHostForm(null);
  openModal("host-modal");
});

async function editHost(id) {
  fillHostForm(await api.get("hosts", id));
  openModal("host-modal");
}

async function deleteHost(id) {
  if (!await askDanger("Delete", `Delete host ${id}?`)) return;
  try {
    await api.del("hosts", id);  // refused while live agents still use it
  } catch (err) {
    toast(err.message);
  }
  renderHosts();
}

document.getElementById("host-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const body = {
    id: f.id.value,
    address: f.address.value,
    // No SSH user: a host Beacon only reaches its agents on over A2A.
    // Exactly one of key and config file (a Teleport tbot host has the file); empty means none.
    ssh: f.ssh_user.value ? {
      user: f.ssh_user.value, key: f.ssh_key.value.trim() || null,
      config_file: f.ssh_config_file.value.trim() || null, port: Number(f.ssh_port.value),
    } : null,
    terminal_node: f.terminal_node.value.trim() || null,
    tags: splitList(f.tags.value),
  };
  try {
    await api.put("hosts", body.id, body);
    closeModal("host-modal");
    renderHosts();
    populateHostSelect();
  } catch (err) {
    toast(err.message);
  }
});
