"use strict";

const get = (id) => document.getElementById(id);
const icon = (name) => '<svg aria-hidden="true"><use href="#' + name + '"></use></svg>';
const escapeHTML = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[char]);
const unit = 1024 ** 3;
const gib = (bytes) => new Intl.NumberFormat("en", { maximumFractionDigits: 1 }).format(bytes / unit);
const percent = (part, whole) => whole ? Math.min(100, Math.round(100 * part / whole)) : 0;
const clock = new Intl.DateTimeFormat([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
const sections = {
  overview: ["Overview", "Cluster overview", "Monitor your servers and manage the work they share."],
  nodes: ["Nodes", "Cluster nodes", "Check availability and resource usage on each server."],
  jobs: ["Jobs", "Job queue", "Run tasks across your cluster and inspect their results."],
  system: ["System", "System information", "Inspect operating system, storage and uptime across the cluster."],
};
let data;
let csrf;
let refreshing = false;

function metric(name, value, note, symbol, color) {
  return '<article class="metric"><div class="metric-head"><span class="metric-icon ' + color + '">' + icon(symbol) +
    '</span>' + name + '</div><strong class="metric-value">' + value + '</strong><p class="metric-note">' + note + '</p></article>';
}

function status(label) {
  return '<span class="status ' + label.toLowerCase() + '">' + label + '</span>';
}

function wrapTable(headings, rows, empty) {
  if (!rows.length) return '<p class="empty">' + empty + '</p>';
  return '<div class="table-wrap" tabindex="0" role="region" aria-label="' + empty.replace(/^No /, "") +
    '"><table><thead><tr>' + headings.map((label) => '<th scope="col">' + label + '</th>').join("") +
    '</tr></thead><tbody>' + rows.join("") + '</tbody></table></div>';
}

function tableNodes(nodes, full) {
  const headings = ["Node", "Status", "CPU", "Memory"];
  if (full) headings.push("Disk", "Slots", "Last seen");
  return wrapTable(headings, nodes.map((node) => {
    const metrics = node.metrics;
    const usage = (part, total) => node.online ? percent(part, total) + "%" : "—";
    return '<tr><td><strong>' + escapeHTML(node.name) + '</strong><small>' +
      (node.role === "coordinator" ? "Coordinator" : "Worker") + ' · ' + escapeHTML(node.address) +
      '</small></td><td>' + status(node.online ? "Online" : "Offline") + '</td><td>' +
      (node.online ? metrics.cpu + "%" : "—") + '</td><td>' + usage(metrics.memory_used, metrics.memory) + '</td>' +
      (full ? '<td>' + usage(metrics.disk_used, metrics.disk) + '</td><td>' + node.slots +
        '</td><td>' + clock.format(new Date(node.last_seen * 1000)) + '</td>' : "") + '</tr>';
  }), "No nodes have checked in yet.");
}

function tableJobs(jobs) {
  return wrapTable(["Task", "Status", "Node", "Created", "Result"], jobs.map((job) =>
    '<tr><td><strong>' + escapeHTML(job.label) + '</strong></td><td>' + status(job.status) + '</td><td>' +
    escapeHTML(job.node || "—") + '</td><td>' + clock.format(new Date(job.created * 1000)) + '</td><td>' +
    (job.result ? '<button type="button" class="result-button" data-result="' + escapeHTML(job.id) +
      '">View</button>' : "—") + '</td></tr>'), "No jobs have been submitted yet.");
}

function panel(title, subtitle, body, href, linkText) {
  return '<section class="panel"><div class="panel-heading"><div><h2>' + title + '</h2><p>' + subtitle + '</p></div>' +
    (href ? '<a class="quiet-link" href="#' + href + '">' + linkText + icon("arrow") + '</a>' : "") +
    '</div>' + body + '</section>';
}

function resource(label, detail, value, tone) {
  return '<div class="resource"><div class="resource-label"><span>' + label + '</span><span>' + detail +
    '</span></div><progress class="' + tone + '" max="100" value="' + value + '" aria-label="' + label + '"></progress></div>';
}

function overview() {
  const online = data.nodes.filter((node) => node.online);
  const total = (key) => online.reduce((sum, node) => sum + node.metrics[key], 0);
  const cores = total("cores");
  const cpu = cores ? Math.round(online.reduce((sum, node) =>
    sum + node.metrics.cpu * node.metrics.cores, 0) / cores) : 0;
  const memory = total("memory");
  const usedMemory = total("memory_used");
  const disk = total("disk");
  const usedDisk = total("disk_used");
  const active = data.jobs.filter((job) => job.status === "Running").length;
  const queued = data.jobs.filter((job) => job.status === "Queued").length;
  const slots = online.reduce((sum, node) => sum + node.slots, 0);
  const cards = '<div class="metrics">' +
    metric("Online nodes", online.length + ' <small>/ ' + data.nodes.length + '</small>',
      (data.nodes.length - online.length) + " offline", "nodes", "") +
    metric("CPU capacity", cores + ' <small>cores</small>', cpu + "% average usage", "cpu", "aqua") +
    metric("Cluster memory", gib(memory) + ' <small>GiB</small>', gib(usedMemory) + " GiB in use", "memory", "violet") +
    metric("Active jobs", active, queued + " queued", "jobs", "slate") + '</div>';
  const resources = '<div class="resources">' +
    resource("CPU utilization", cpu + "%", cpu, "cpu") +
    resource("Memory", gib(usedMemory) + " / " + gib(memory) + " GiB", percent(usedMemory, memory), "memory") +
    resource("Storage", gib(usedDisk) + " / " + gib(disk) + " GiB", percent(usedDisk, disk), "storage") + '</div>' +
    '<div class="resource-divider">' + icon("activity") + ' ' + slots + ' concurrent task slots online</div>';
  return cards + '<div class="overview-grid">' +
    panel("Cluster nodes", "Coordinator and workers", tableNodes(data.nodes, false), "nodes", "All nodes") +
    panel("Resource usage", "Combined resources of online nodes", resources) + '</div>' +
    panel("Recent jobs", "Work queued or completed across the cluster", tableJobs(data.jobs.slice(0, 6)), "jobs", "Job queue");
}

function system() {
  if (!data.nodes.length) return '<p class="empty">No nodes have checked in yet.</p>';
  return '<div class="system-grid">' + data.nodes.map((node) => {
    const metrics = node.metrics;
    const seconds = metrics.uptime;
    const uptime = Math.floor(seconds / 86400) + "d " + Math.floor(seconds / 3600 % 24) + "h " +
      Math.floor(seconds / 60 % 60) + "m";
    const fields = [
      ["Architecture", metrics.architecture], ["Kernel", metrics.kernel], ["Uptime", uptime],
      ["Disk", gib(metrics.disk_used) + " / " + gib(metrics.disk) + " GiB"], ["Task slots", node.slots],
    ];
    const details = '<dl>' + fields.map(([label, value]) => '<dt>' + label + '</dt><dd>' +
      escapeHTML(value) + '</dd>').join("") + '</dl>';
    return panel(escapeHTML(node.name), node.online ? "Online" : "Offline · last reported values", details);
  }).join("") + '</div>';
}

function render(automatic = false) {
  if (!data) return;
  const name = location.hash.slice(1);
  const page = Object.hasOwn(sections, name) ? name : "overview";
  const [crumb, title, detail] = sections[page];
  get("crumb").textContent = crumb;
  get("heading").textContent = title;
  get("description").textContent = detail;
  document.title = "Linux Server · " + crumb;
  for (const link of document.querySelectorAll("nav a")) {
    if (link.hash === "#" + page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const view = get("view");
  if (!automatic || !view.contains(document.activeElement)) {
    if (page === "overview") view.innerHTML = overview();
    if (page === "nodes") view.innerHTML = panel("Registered nodes", "Nodes that have checked in",
      tableNodes(data.nodes, true));
    if (page === "jobs") view.innerHTML = panel("Tasks", "Active tasks and the most recent results", tableJobs(data.jobs));
    if (page === "system") view.innerHTML = system();
  }
  get("mode").textContent = data.mode === "demo" ? "Demo data" : "Connected";
  get("mode").classList.toggle("live", data.mode !== "demo");
  get("mode").hidden = false;
  get("logout").hidden = data.mode === "demo";
  get("last-updated").textContent = "Updated " + clock.format(new Date(data.time * 1000));
}

async function request(path, body) {
  const options = body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf || "" },
    body: JSON.stringify(body),
  };
  const response = await fetch(path, options);
  const result = await response.json();
  if (!response.ok) {
    const error = new Error(result.error || "Request failed.");
    error.status = response.status;
    throw error;
  }
  return result;
}

function notify(message) {
  get("notice").textContent = message;
  get("notice").hidden = !message;
}

async function refresh(automatic = false) {
  if (refreshing) return;
  refreshing = true;
  try {
    data = await request("/api/status");
    csrf = data.csrf;
    get("sign-in").hidden = true;
    get("dashboard").hidden = false;
    render(automatic);
  } catch (error) {
    if (error.status === 401) {
      data = null;
      csrf = null;
      get("dashboard").hidden = true;
      get("mode").hidden = true;
      get("logout").hidden = true;
      get("sign-in").hidden = false;
    } else {
      notify("Connection to the panel failed. " + error.message);
    }
  } finally {
    refreshing = false;
  }
}

get("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const password = get("password");
  const button = event.currentTarget.querySelector("button");
  button.disabled = true;
  get("login-error").textContent = "";
  try {
    await request("/api/login", { password: password.value });
    password.value = "";
    await refresh();
  } catch (error) {
    get("login-error").textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

get("logout").addEventListener("click", async () => {
  try {
    await request("/api/logout", {});
    notify("");
    await refresh();
  } catch (error) {
    notify(error.message);
  }
});
get("refresh-button").addEventListener("click", () => { notify(""); refresh(); });
get("new-job").addEventListener("click", () => {
  get("job-error").textContent = data.mode === "demo" ? "Jobs can be queued on an installed coordinator." : "";
  get("submit-job").disabled = data.mode === "demo";
  get("job-dialog").showModal();
});
get("cancel-job").addEventListener("click", () => get("job-dialog").close());
get("close-result").addEventListener("click", () => get("result-dialog").close());
get("job-kind").addEventListener("change", ({ target }) => {
  get("benchmark-input").hidden = target.value !== "benchmark";
  get("checksum-input").hidden = target.value !== "sha256";
});
get("job-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = get("submit-job");
  submit.disabled = true;
  get("job-error").textContent = "";
  try {
    const kind = get("job-kind").value;
    const body = { kind };
    if (kind === "benchmark") body.count = Number(get("job-count").value);
    if (kind === "sha256") {
      const files = Array.from(get("job-files").files);
      if (!files.length || files.length > 16 || files.reduce((sum, file) => sum + file.size, 0) > 2 * 1024 * 1024) {
        throw new Error("Select 1 to 16 files, with a combined size of up to 2 MiB.");
      }
      body.files = await Promise.all(files.map((file) => new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve({ name: file.name, content: reader.result.split(",")[1] });
        reader.onerror = () => reject(new Error("Could not read " + file.name + "."));
        reader.readAsDataURL(file);
      })));
    }
    await request("/api/jobs", body);
    get("job-dialog").close();
    get("job-files").value = "";
    notify("Jobs added to the queue.");
    location.hash = "jobs";
    await refresh();
  } catch (error) {
    get("job-error").textContent = error.message;
  } finally {
    submit.disabled = data?.mode === "demo";
  }
});
get("view").addEventListener("click", ({ target }) => {
  if (!target.dataset.result) return;
  const job = data.jobs.find((item) => item.id === target.dataset.result);
  if (!job) return;
  get("result-title").textContent = job.label;
  get("result-value").textContent = job.result.sha256 || JSON.stringify(job.result, null, 2);
  get("result-dialog").showModal();
});
window.addEventListener("hashchange", () => { render(); window.scrollTo(0, 0); });
setInterval(() => { if (data && !document.hidden) refresh(true); }, 5000);
refresh();
