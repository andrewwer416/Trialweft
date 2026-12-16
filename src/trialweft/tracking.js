(() => {
  const dialog = document.getElementById("tracking");
  const field = id => document.getElementById("tracking-" + id);
  const managed = /^\/projects\/[a-f0-9]{32}$/.test(location.pathname);
  const server = field("server");
  const experiment = field("experiment");
  const source = document.querySelector("#load [name=source]");
  const mounted = source?.querySelector('[value="mounted"]');
  const labels = new Map();
  let settings, pages, more, currentPage, nextPage, busy = false;
  const id = () => server.value;
  const pageIds = () => Array.from(field("rows").querySelectorAll("input"), box => box.value);
  const selection = () => ({id: id(), experiment: experiment.value});
  const checked = group => Array.from(field(group).querySelectorAll("input:checked"), box => box.value);

  function message(text, error = false) {
    field("message").classList.toggle("error", error);
    field("message").textContent = text;
  }

  async function request(action, payload, done) {
    if (busy) return;
    busy = field("main").inert = field("close").disabled = field("view").disabled = true;
    message("Working…");
    try {
      const response = await fetch(location.pathname + "/mlflow/" + action, {
        method: "POST", mode: "same-origin",
        headers: {"X-Trialweft": "workspace", "Content-Type": "application/json"},
        body: JSON.stringify(payload)
      });
      if (!response.headers.get("Content-Type")?.includes("application/json")) {
        throw new Error("Request failed. Check workspace permissions and reload the project.");
      }
      const result = await response.json();
      if (!response.ok) throw new Error(result.error);
      message("");
      done(result);
    } catch (error) {
      message(error.message || "Could not complete this operation.", true);
    } finally {
      busy = field("main").inert = field("close").disabled = field("view").disabled = false;
    }
  }

  function choice(group, key, name, details, selected, disabled = false) {
    const label = document.createElement("label");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.value = key;
    box.checked = selected;
    box.disabled = disabled;
    const text = document.createElement("span");
    text.textContent = name;
    const note = document.createElement("small");
    note.textContent = details;
    text.append(note);
    label.append(box, text);
    field(group).append(label);
  }

  function resetRuns() {
    field("runs").hidden = true;
    field("rows").replaceChildren();
    currentPage = nextPage = null;
    message("");
  }

  function changeServer() {
    resetRuns();
    field("experiments").hidden = true;
    field("options").replaceChildren();
    const profile = settings.profiles.find(item => item.id === id());
    const saved = settings.connections.find(item => item.id === id());
    const unavailable = saved && !saved.available;
    field("uri").textContent = profile?.uri || "";
    field("test").disabled = !profile || !!unavailable;
    field("saved").hidden = !saved;
    field("list").disabled = !!unavailable;
    experiment.replaceChildren();
    for (const key of saved?.experiments || []) {
      experiment.add(new Option(labels.get(key) || "Experiment " + key, key));
      choice("options", key, "Experiment " + key, "Saved selection", true);
    }
    if (unavailable) message("This server or its allowed experiments changed. Restore the profile or disconnect before reconnecting.", true);
  }

  function showSettings(data, preferred) {
    settings = data;
    const saved = data.connections.map(item => item.id);
    server.replaceChildren();
    for (const key of saved) server.add(new Option(key + " · connected", key));
    for (const profile of data.profiles) {
      if (!saved.includes(profile.id)) server.add(new Option(profile.id, profile.id));
    }
    server.disabled = !server.length;
    field("setup").hidden = !!data.profiles.length;
    if (Array.from(server.options).some(option => option.value === preferred)) server.value = preferred;
    if (preferred !== id()) labels.clear();
    changeServer();
  }

  function discover(token) {
    request("experiments", {id: id(), token}, page => {
      if (!token) {
        changeServer();
        pages = 0;
      }
      pages++;
      field("experiments").hidden = false;
      for (const item of page.items) {
        labels.set(item.id, item.name + " · " + item.id);
        const previous = field("options").querySelector('input[value="' + item.id + '"]');
        const saved = Array.from(experiment.options).find(option => option.value === item.id);
        if (saved) saved.textContent = labels.get(item.id);
        previous?.closest("label").remove();
        choice("options", item.id, item.name, "Experiment " + item.id, previous?.checked || false);
      }
      more = pages < 10 && page.next;
      field("more").hidden = !more;
      field("save").disabled = !field("options").childElementCount;
      message(page.items.length ? "Connection successful. Select up to 32 experiments." :
        "Connected. No accessible experiments on this page.");
    });
  }

  function browse(token) {
    request("runs", {...selection(), token}, page => {
      resetRuns();
      field("runs").hidden = false;
      for (const item of page.items) {
        const time = item.start_ms == null ? "" : " · " + new Date(item.start_ms).toLocaleString();
        choice("rows", item.id, item.name, item.status + time + " · " + item.id, false, item.status !== "FINISHED");
      }
      currentPage = token;
      nextPage = page.next;
      field("next").hidden = !nextPage;
      field("import").disabled = true;
      field("sync").disabled = !page.items.length;
      if (!page.items.length) message("No runs on this page.");
    });
  }

  function report(result) {
    message(result.imported + " imported · " + result.reused + " already saved · " +
      result.changed + " changed upstream · " + result.skipped + " skipped." +
      (result.changed ? " The original snapshots were kept." : ""));
    if (result.imported || result.reused || result.changed) field("view").hidden = false;
  }

  field("open").onclick = () => {
    field("title").textContent = document.querySelector("h1").textContent;
    field("mounted").hidden = managed;
    field("main").hidden = !managed;
    field("copy").textContent = mounted ? "Import a copy" : "Create project";
    field("copy").disabled = document.querySelector('[data-dialog="create"]').disabled;
    dialog.showModal();
    if (managed) request("settings", {}, data => showSettings(data, id()));
  };
  field("copy").onclick = () => {
    dialog.close();
    if (mounted) source.value = "mounted";
    document.getElementById(mounted ? "load" : "create").showModal();
  };
  field("close").onclick = () => dialog.close();
  dialog.oncancel = event => { if (busy) event.preventDefault(); };
  field("refresh").onclick = () => request("settings", {}, data => showSettings(data, id()));
  server.onchange = () => { labels.clear(); changeServer(); };
  field("test").onclick = () => discover(null);
  field("more").onclick = () => discover(more);
  field("save").onclick = () => request("save", {id: id(), experiments: checked("options")}, data => {
    showSettings(data, id());
    message("Connection saved. Choose an experiment to browse runs.");
  });
  field("remove").onclick = () => {
    if (confirm("Disconnect " + id() + " from this project? Imported datasets will stay.")) {
      request("remove", {id: id()}, data => {
        showSettings(data, id());
        message("Disconnected. Existing snapshots were preserved.");
      });
    }
  };
  experiment.onchange = resetRuns;
  field("list").onclick = () => browse(null);
  field("next").onclick = () => browse(nextPage);
  field("rows").onchange = () => { field("import").disabled = !checked("rows").length; };
  field("import").onclick = () => request("import", {...selection(), runs: checked("rows")}, report);
  field("sync").onclick = () => request("sync", {...selection(), token: currentPage, page: pageIds()}, report);
  field("view").onclick = () => {
    location.hash = "data";
    location.reload();
  };
})();
