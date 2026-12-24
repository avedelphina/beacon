// Enrolling an existing agent. One of the page's scripts: index.html loads them in order and they share one global scope.
// ---- enrolling an existing agent ----
let enrollId = null;
let enrollTimer = null;

function openEnroll(id) {
  enrollId = id;
  document.getElementById("enroll-form").reset();
  document.getElementById("enroll-command").hidden = true;
  document.getElementById("enroll-title").textContent = `Bring ${id} into the mesh`;
  openModal("enroll-modal");
  clearInterval(enrollTimer);
  enrollTimer = setInterval(refreshEnroll, 5000);
  refreshEnroll();
}

async function refreshEnroll() {
  const modal = document.getElementById("enroll-modal");
  if (!modal.classList.contains("open")) { clearInterval(enrollTimer); return; }
  const el = document.getElementById("enroll-steps");
  try {
    const r = await json(`/api/agents/${encodeURIComponent(enrollId)}/onboarding`);
    el.innerHTML = r.steps.map((s) => finding(s.done ? "ok" : "info", `${esc(s.label)}${s.detail ? ` <span class="hint">— ${esc(s.detail)}</span>` : ""}`)).join("")
      + (r.done ? finding("ok", "<strong>Done.</strong> The agent is in the mesh.") : "");
  } catch (err) {
    el.innerHTML = finding("critical", esc(err.message));
  }
}

document.getElementById("enroll-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = e.target;
  const docker = f.docker.value.trim();
  try {
    const r = await json(`/api/agents/${encodeURIComponent(enrollId)}/enroll`, "POST", {
      docker: docker || null, docker_user: f.docker_user.value.trim() || "hermes", schedule: f.schedule.checked, confirm: true,
    });
    document.getElementById("enroll-cmd").textContent = r.command;
    document.getElementById("enroll-who").textContent = docker ? " as root" : ", as the user that runs the agent";
    document.getElementById("enroll-expires").textContent = new Date(r.expires_at * 1000).toLocaleTimeString();
    document.getElementById("enroll-command").hidden = false;
    refreshEnroll();
  } catch (err) {
    toast(err.message);
  }
});

document.getElementById("enroll-copy").addEventListener("click", async (e) => {
  try {
    await navigator.clipboard.writeText(document.getElementById("enroll-cmd").textContent);
    e.target.textContent = "Copied";
  } catch {
    e.target.textContent = "Select and copy it by hand";
  }
});
