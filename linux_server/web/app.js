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
  overview: ["Status", "Overview", ""],
  nodes: ["Nodes", "Cluster nodes", "Check availability and resource usage on each server."],
  jobs: ["Jobs", "Job queue", "Run tasks across your cluster and inspect their results."],
  system: ["System", "System information", "Inspect operating system, storage and uptime across the cluster."],
  catalog: ["Services", "Modules", ""],
  cloud: ["Cloud", "File cloud", "Upload and download files stored on your coordinator."],
};
let data;
let csrf;
let refreshing = false;
let jobFilter = "All";
let viewedJob;
const modules = [
  { name: "Cluster monitor", description: "Connection status and resource usage for each node.", href: "#nodes" },
  { name: "System reports", description: "Collect hardware, memory and disk information from online nodes.", job: "diagnostics" },
  { name: "CPU benchmark", description: "Measure CPU throughput with tasks shared across the cluster.", job: "benchmark" },
  { name: "File checksums", description: "Calculate SHA-256 digests for uploaded files.", job: "sha256" },
  { name: "File cloud", description: "Store and retrieve files on the coordinator.", href: "#cloud" },
  { name: "Phone setup", description: "Connect an Android phone or open the panel in a mobile browser.", href: "/mobile" },
];
const library = { tab: "discover", items: [], saved: [], generation: 0 };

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
      '">View</button>' : job.status === "Queued" && data.mode === "live"
        ? '<button type="button" class="result-button" data-cancel="' + escapeHTML(job.id) + '">Cancel</button>'
        : "—") + '</td></tr>'), jobFilter === "All" ? "No jobs have been submitted yet." : "No matching jobs.");
}

function jobsView() {
  const choices = ["All", "Queued", "Running", "Completed", "Failed", "Cancelled"];
  return '<div class="toolbar"><div><label for="job-filter">Job status</label><select id="job-filter">' +
    choices.map((choice) => '<option' + (jobFilter === choice ? ' selected' : '') + '>' + choice + '</option>').join("") +
    '</select></div><button class="button secondary" data-export="jobs">Export jobs</button></div>' +
    panel("Tasks", "Active tasks and the most recent results",
      tableJobs(data.jobs.filter((job) => jobFilter === "All" || job.status === jobFilter)));
}

function panel(title, subtitle, body, href, linkText) {
  return '<section class="panel"><div class="panel-heading"><div><h2>' + title + '</h2>' +
    (subtitle ? '<p>' + subtitle + '</p>' : '') + '</div>' +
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
  const values = [
    ["Coordinator", escapeHTML(data.nodes.find((node) => node.role === "coordinator")?.name || "—")],
    ["Online nodes", online.length + " / " + data.nodes.length],
    ["CPU cores", cores],
    ["Job queue", active + " running, " + queued + " queued"],
    ["Task slots", slots + " online"],
  ];
  const summary = '<dl class="status-values">' + values.map(([label, value]) =>
    '<div><dt>' + label + '</dt><dd>' + value + '</dd></div>').join("") + '</dl>';
  const resources = '<div class="resources">' +
    resource("CPU utilization", cpu + "%", cpu, "cpu") +
    resource("Memory", gib(usedMemory) + " / " + gib(memory) + " GiB", percent(usedMemory, memory), "memory") +
    resource("Storage", gib(usedDisk) + " / " + gib(disk) + " GiB", percent(usedDisk, disk), "storage") + '</div>';
  return '<div class="overview-grid">' +
    panel("System", "", summary) +
    panel("Resources", "", resources) +
    panel("Nodes", "", tableNodes(data.nodes, false), "nodes", "All nodes") +
    panel("Recent jobs", "", tableJobs(data.jobs.slice(0, 6)), "jobs", "Job queue") + '</div>';
}

function system() {
  const tools = '<div class="toolbar"><a class="button secondary" href="/mobile">Phone setup</a>' +
    '<button class="button secondary" data-export="nodes">Export system status</button></div>';
  if (!data.nodes.length) return tools + '<p class="empty">No nodes have checked in yet.</p>';
  return tools +
    '<div class="system-grid">' + data.nodes.map((node) => {
    const metrics = node.metrics;
    const seconds = metrics.uptime;
    const uptime = Math.floor(seconds / 86400) + "d " + Math.floor(seconds / 3600 % 24) + "h " +
      Math.floor(seconds / 60 % 60) + "m";
    const fields = [
      ["Architecture", metrics.architecture], ["Kernel", metrics.kernel], ["Uptime", uptime],
      ["Disk", gib(metrics.disk_used) + " / " + gib(metrics.disk) + " GiB"], ["Task slots", node.slots],
    ];
    if (metrics.load) fields.push(["Load (1, 5, 15 min)", metrics.load]);
    if (metrics.swap !== undefined) fields.push(["Swap", gib(metrics.swap_used || 0) + " / " + gib(metrics.swap) + " GiB"]);
    const details = '<dl>' + fields.map(([label, value]) => '<dt>' + label + '</dt><dd>' +
      escapeHTML(value) + '</dd>').join("") + '</dl>';
    const actions = node.online && data.mode === "live"
      ? '<div class="card-actions"><button class="button secondary" data-report="' +
        escapeHTML(node.id) + '">Run system report</button></div>' : "";
    return panel(escapeHTML(node.name), node.online ? "Online" : "Offline · last reported values", details + actions);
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
  get("description").hidden = !detail;
  document.title = "Linux Server · " + crumb;
  for (const link of document.querySelectorAll("nav a")) {
    if (link.hash === "#" + page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const view = get("view");
  const enteringLibrary = get("catalog-view").hidden && page === "catalog";
  const enteringCloud = get("cloud-view").hidden && page === "cloud";
  get("catalog-view").hidden = page !== "catalog";
  get("cloud-view").hidden = page !== "cloud";
  get("new-job").hidden = page === "catalog" || page === "cloud";
  view.hidden = page === "catalog" || page === "cloud";
  if (enteringLibrary) loadLibrary();
  if (enteringCloud) loadCloud();
  if (!view.hidden && (!automatic || !view.contains(document.activeElement))) {
    if (page === "overview") view.innerHTML = overview();
    if (page === "nodes") view.innerHTML = panel("Registered nodes", "Nodes that have checked in",
      tableNodes(data.nodes, true));
    if (page === "jobs") view.innerHTML = jobsView();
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
      library.generation++;
      library.items = [];
      library.saved = [];
      get("catalog-view").hidden = true;
      get("cloud-view").hidden = true;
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
get("refresh-button").addEventListener("click", () => {
  notify("");
  if (!get("catalog-view").hidden) loadLibrary();
  else if (!get("cloud-view").hidden) loadCloud();
  else refresh();
});
function showJobInputs() {
  const job = get("job-kind").value;
  get("benchmark-input").hidden = job !== "benchmark";
  get("checksum-input").hidden = job !== "sha256";
}

function openJob(job) {
  if (job) get("job-kind").value = job;
  showJobInputs();
  get("job-error").textContent = data.mode === "demo" ? "Jobs can be queued on an installed coordinator." : "";
  get("submit-job").disabled = data.mode === "demo";
  get("job-dialog").showModal();
}

get("new-job").addEventListener("click", () => openJob());
get("cancel-job").addEventListener("click", () => get("job-dialog").close());
get("close-result").addEventListener("click", () => get("result-dialog").close());
get("job-kind").addEventListener("change", showJobInputs);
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
function saveJSON(name, value) {
  const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name + ".json";
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

get("download-result").addEventListener("click", () => saveJSON("linux-server-" + viewedJob.id, viewedJob));
get("view").addEventListener("change", ({ target }) => {
  if (target.id === "job-filter") {
    jobFilter = target.value;
    render();
    get("job-filter").focus();
  }
});
get("view").addEventListener("click", async ({ target }) => {
  const button = target.closest("button");
  if (!button) return;
  const { result, cancel, report } = button.dataset;
  if (result) {
    viewedJob = data.jobs.find((job) => job.id === result);
    if (!viewedJob) return;
    get("result-title").textContent = viewedJob.label;
    get("result-value").textContent = viewedJob.result.sha256 || JSON.stringify(viewedJob.result, null, 2);
    get("result-dialog").showModal();
  } else if (button.dataset.export) {
    const list = button.dataset.export === "jobs" ? "jobs" : "nodes";
    saveJSON("linux-server-" + list, data[list]);
  } else if (cancel || report) {
    button.disabled = true;
    try {
      if (cancel) {
        await request("/api/jobs/cancel", { id: cancel });
        notify("Queued job cancelled.");
        button.blur();
      } else {
        await request("/api/jobs", { kind: "diagnostics", node_id: report });
        notify("System report queued.");
        jobFilter = "All";
        location.hash = "jobs";
      }
      await refresh();
    } catch (error) {
      notify(error.message);
      button.disabled = false;
    }
  }
});

function repoKey(repo) {
  return repo.full_name.toLowerCase();
}

function renderLibrary() {
  get("catalog-results").classList.toggle("builtin-results", library.tab === "builtin");
  if (library.tab === "builtin") {
    const rows = modules.map(({ name, description, href, job }) =>
      '<tr><td><strong>' + name + '</strong></td><td>' + description + '</td><td>' +
      (href ? '<a class="button secondary" href="' + href + '">Open</a>' :
        '<button class="button secondary" type="button" data-module-job="' + job + '">Run</button>') + '</td></tr>');
    get("catalog-results").innerHTML = panel("Installed with Linux Server", "",
      wrapTable(["Module", "Function", "Actions"], rows, ""));
    return;
  }
  const items = library.tab === "saved" ? library.saved : library.items;
  const saved = new Set(library.saved.map(repoKey));
  const rows = items.map((item) => {
    const name = escapeHTML(item.full_name);
    const repoUrl = "https://github.com/" + item.full_name.split("/").map(encodeURIComponent).join("/");
    const bookmarked = saved.has(repoKey(item));
    const toggle = (bookmarked ? "Remove " : "Save ") + name;
    const facts = [item.stars ? item.stars.toLocaleString() + " stars" : "", item.language,
      item.license, item.updated].filter(Boolean);
    return '<tr><td><strong><a href="' + repoUrl + '" target="_blank" rel="noopener noreferrer">' + name +
      '</a></strong><small>' + escapeHTML(item.description || "") + '</small></td><td>' +
      '<span class="repo-meta">' + facts.map((fact) => '<span>' + escapeHTML(fact) + '</span>').join("") +
      '</span></td><td><button class="button secondary repo-save" type="button" data-repository="' +
      name + '" aria-pressed="' + bookmarked + '" aria-label="' + toggle + '">' +
      (bookmarked ? "Saved" : "Save") + '</button></td></tr>';
  });
  const title = library.tab === "saved" ? "Saved repositories" : "GitHub repositories";
  get("catalog-results").innerHTML = rows.length
    ? panel(title, "", wrapTable(["Repository", "Details", "Actions"], rows, "")) : "";
}

function localLibrary() {
  try {
    const saved = JSON.parse(localStorage.getItem("linux-server-demo-library") || "[]");
    return Array.isArray(saved) ? saved.filter((item) => item && typeof item.full_name === "string") : [];
  } catch {
    return [];
  }
}

async function loadLibrary() {
  const generation = ++library.generation;
  const status = get("catalog-status");
  const results = get("catalog-results");
  const discover = library.tab === "discover";
  for (const tab of ["discover", "builtin", "saved"]) {
    get("catalog-" + tab).setAttribute("aria-pressed", String(library.tab === tab));
  }
  get("catalog-form").hidden = !discover;
  get("catalog-topics").hidden = true;
  if (library.tab === "builtin") {
    status.textContent = "";
    results.setAttribute("aria-busy", "false");
    renderLibrary();
    return;
  }
  status.textContent = discover ? "Searching GitHub…" : "Loading library…";
  results.setAttribute("aria-busy", "true");
  results.replaceChildren();
  try {
    const saved = data.mode === "demo"
      ? Promise.resolve({ items: localLibrary() }) : request("/api/catalog/saved");
    const params = new URLSearchParams({
      category: get("catalog-category").value,
      q: get("catalog-query").value.trim(),
      sort: get("catalog-sort").value,
    });
    const [bookmarks, response] = await Promise.all([saved,
      library.tab === "saved" ? Promise.resolve(null) : request("/api/catalog?" + params)]);
    if (generation !== library.generation) return;
    library.saved = bookmarks.items;
    library.items = response?.items || [];
    renderLibrary();
    if (discover && response.topics?.length) {
      const topics = get("catalog-topics");
      topics.innerHTML = "GitHub topics " + response.topics.map((topic) => "<code>" + escapeHTML(topic) + "</code>").join("");
      topics.hidden = false;
    }
    if (library.tab === "saved") {
      const location = data.mode === "demo" ? "in this browser" : "on this server";
      status.textContent = library.saved.length
        ? library.saved.length + " saved projects " + location
        : "Save repositories to find them here later.";
    } else if (response.source === "unavailable") {
      status.textContent = response.message;
    } else if (response.count === 0) {
      status.textContent = "No matching repositories. Try another term or category.";
    } else {
      const note = response.source === "cached" ? " · showing the last available GitHub results" : " on GitHub";
      status.textContent = "Showing " + response.items.length + " of " + response.count.toLocaleString() + note;
    }
  } catch (error) {
    if (generation === library.generation) status.textContent = error.message;
  } finally {
    if (generation === library.generation) results.setAttribute("aria-busy", "false");
  }
}

for (const tab of ["discover", "builtin", "saved"]) {
  get("catalog-" + tab).addEventListener("click", () => { library.tab = tab; loadLibrary(); });
}
get("catalog-form").addEventListener("submit", (event) => { event.preventDefault(); loadLibrary(); });
get("catalog-category").addEventListener("change", loadLibrary);
get("catalog-sort").addEventListener("change", loadLibrary);
get("catalog-results").addEventListener("click", async ({ target }) => {
  const moduleButton = target.closest("button[data-module-job]");
  if (moduleButton) return openJob(moduleButton.dataset.moduleJob);
  const button = target.closest("button[data-repository]");
  if (!button) return;
  const name = button.dataset.repository;
  const selected = [...library.items, ...library.saved].find((item) => item.full_name === name);
  if (!selected) return;
  const remove = library.saved.some((item) => repoKey(item) === repoKey(selected));
  button.disabled = true;
  try {
    if (data.mode === "demo") {
      library.saved = remove ? library.saved.filter((item) => repoKey(item) !== repoKey(selected))
        : [selected, ...library.saved];
      localStorage.setItem("linux-server-demo-library", JSON.stringify(library.saved));
    } else {
      const response = await request("/api/catalog/saved", remove ? { full_name: name, remove: true } : selected);
      library.saved = response.items;
    }
    if (library.tab === "saved") await loadLibrary();
    else renderLibrary();
  } catch (error) {
    notify(error.message);
    button.disabled = false;
  }
});

const size = (bytes) => bytes < 1024 ? bytes + " B" :
  bytes < 1024 ** 2 ? (bytes / 1024).toFixed(1) + " KiB" : (bytes / 1024 ** 2).toFixed(1) + " MiB";
let cloudFiles = [];
let cloudLimit = 0;
let cloudBusy = false;

async function loadCloud() {
  try {
    const storage = await request("/api/files");
    cloudFiles = storage.files;
    cloudLimit = storage.file_limit;
    const demo = data.mode === "demo";
    get("cloud-upload").disabled = demo || cloudBusy;
    get("cloud-quota").textContent = demo ? "File transfers are available on an installed server." :
      size(storage.used) + " used of " + size(storage.limit) + " · up to " + size(cloudLimit) + " per file";
    get("cloud-results").innerHTML = wrapTable(["File", "Size", "Uploaded", "Actions"],
      cloudFiles.map((file) => '<tr><td><strong>' + escapeHTML(file.name) + '</strong></td><td>' +
        size(file.size) + '</td><td>' + escapeHTML(new Date(file.modified * 1000).toLocaleString()) +
        '</td><td><div class="inline-actions"><a class="quiet-link" href="/api/files/download/' +
        encodeURIComponent(file.id) + '" download="' + escapeHTML(file.name) +
        '">Download</a><button class="result-button" data-remove-file="' +
        escapeHTML(file.id) + '">Delete</button></div></td></tr>'), "No files have been uploaded.");
  } catch (error) {
    get("cloud-status").textContent = error.message;
  }
}

get("cloud-upload").addEventListener("click", () => get("cloud-input").click());
get("cloud-input").addEventListener("change", async ({ target }) => {
  const files = Array.from(target.files);
  target.value = "";
  if (!files.length || cloudBusy) return;
  const status = get("cloud-status");
  cloudBusy = true;
  get("cloud-upload").disabled = true;
  let uploaded = 0;
  try {
    for (const file of files) {
      if (file.size > cloudLimit) throw new Error(file.name + " exceeds the per-file limit.");
      status.textContent = "Uploading " + file.name + "…";
      const response = await fetch("/api/files", {
        method: "POST",
        headers: { "Content-Type": "application/octet-stream", "X-CSRF-Token": csrf,
          "X-Filename": encodeURIComponent(file.name) },
        body: file,
      });
      if (!response.ok) throw new Error((await response.json()).error);
      uploaded++;
    }
    status.textContent = files.length === 1 ? "File uploaded." : files.length + " files uploaded.";
  } catch (error) {
    status.textContent = (uploaded ? uploaded + " uploaded. " : "") + error.message;
  } finally {
    cloudBusy = false;
    await loadCloud();
  }
});
get("cloud-results").addEventListener("click", async ({ target }) => {
  const id = target.closest("button")?.dataset.removeFile;
  const file = cloudFiles.find((item) => item.id === id);
  if (!file || !window.confirm("Delete " + file.name + "?")) return;
  try {
    await request("/api/files/delete", { id });
    get("cloud-status").textContent = "File deleted.";
    await loadCloud();
  } catch (error) {
    get("cloud-status").textContent = error.message;
  }
});

window.addEventListener("hashchange", () => { render(); window.scrollTo(0, 0); });
setInterval(() => { if (data && !document.hidden) refresh(true); }, 5000);
setInterval(() => {
  if (data && !document.hidden && !get("catalog-view").hidden && library.tab === "discover") loadLibrary();
}, 300000);
refresh();
