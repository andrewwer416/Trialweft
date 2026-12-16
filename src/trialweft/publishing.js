"use strict";
(() => {
  const el = id => document.getElementById(id);
  const make = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  const link = (text, url) => {
    const a = make("a", text);
    a.href = url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    return a;
  };
  let state, selected, dirty, busy = false;
  const date = value => new Date(value).toLocaleString();
  const slug = () => el("slug").value.trim();
  const label = id => id === "archive" ? "Static ZIP" : id === "local" ? "This workspace" : "GitLab · " + id.slice(7);
  const target = dest => {
    if (dest.id === "local") return "This workspace · " + dest.base_path + "/";
    if (dest.id === "archive") return "Static ZIP for hosting at the root of a website.";
    return dest.uri + " · project " + dest.project_id + " · " + dest.branch + " → " + dest.pages_url;
  };
  function message(text, error = false) {
    el("message").classList.toggle("error", error);
    el("message").textContent = text;
    if (error) el("message").scrollIntoView({block:"nearest"});
  }
  async function call(action, data) {
    const response = await fetch("/publishing/" + action, {
      mode: "same-origin", method: "POST",
      headers: {"X-Trialweft": "workspace", "Content-Type": "application/json"},
      body: JSON.stringify(data)
    });
    if (!response.headers.get("Content-Type")?.includes("application/json")) throw new Error("Request failed. Reload and check viewer access.");
    const result = await response.json();
    if (!response.ok) throw new Error(result.error);
    return result;
  }
  async function run(task) {
    if (busy) return;
    busy = true;
    el("editor").inert = el("sites").disabled = el("new").disabled = el("reload").disabled = true;
    el("history").inert = el("publish").disabled = true;
    try {
      message("Working…");
      await task();
    } catch (error) {
      message(error.message || "Publishing request failed.", true);
    } finally {
      busy = false;
      el("editor").inert = !state?.writable;
      el("sites").disabled = el("new").disabled = el("reload").disabled = el("history").inert = false;
      el("publish").disabled = !state?.writable || !selected || dirty ||
        !state.destinations.some(d => d.id === selected.destination.id && d.fingerprint === selected.destination.fingerprint);
    }
  }
  function showTarget() {
    const dest = state.destinations.find(item => item.id === el("destination").value);
    el("check").hidden = !dest?.id.startsWith("gitlab:");
    el("target").textContent = dest?.id === "local" ? "Open at /sites/" + slug() + "/ with the same access as this workspace." :
      dest ? target(dest) : "Saved destination unavailable. Select a target or check the server profile.";
    el("access").textContent = !state.authenticated ? "GitLab publishing requires a viewer login. See Publishing setup." :
      state.destinations.length === 2 ? "To enable GitLab, add a Pages profile and refresh." : "";
  }
  function checkbox(parent, text, value, checked) {
    const label = make("label");
    const box = make("input");
    box.type = "checkbox";
    box.value = value;
    box.checked = checked;
    label.append(box, make("span", text));
    parent.append(label);
    return box;
  }
  function projects(config) {
    const list = el("projects");
    list.replaceChildren();
    if (!state.inventory.length) {
      const info = make("p", "Create or import a workspace project first. ");
      info.append(link("Open workspace", "/"));
      list.append(info);
    }
    const items = [...state.inventory];
    for (const old of config.projects) {
      if (!items.some(p => p.id === old.id)) items.push({id:old.id, name:"Unavailable project", records:[]});
    }
    for (const project of items) {
      const saved = config.projects.find(p => p.id === project.id);
      const row = make("div", null, "project");
      const box = checkbox(row, project.name + " · " + project.id.slice(0,8), project.id, !!saved);
      const panel = make("div");
      panel.hidden = !saved;
      box.onchange = () => { panel.hidden = !box.checked; };
      for (const [title, tag, key, limit] of [["Program","input","program",80],["Public summary","textarea","summary",1200]]) {
        const field = make("label", title);
        const input = make(tag, null, key);
        input.value = saved?.[key] ?? (key === "program" ? "Research" : "");
        input.maxLength = limit;
        field.append(input);
        panel.append(field);
      }
      const records = make("div", null, "records");
      const available = [...project.records];
      for (const id of saved?.records || []) {
        if (!available.some(item => item.id === id)) available.push({kind:"missing",id,title:"Unavailable · " + id.slice(0,20)});
      }
      for (const [kind, title] of [["study","Studies"],["decision","Decisions"],["dataset","Dataset versions"],["missing","Remove unavailable selections"]]) {
        const rows = available.filter(item => item.kind === kind);
        if (rows.length) records.append(make("small",title));
        for (const item of rows) checkbox(records, item.title, item.id, saved?.records.includes(item.id) || false);
      }
      panel.append(records);
      row.append(panel);
      list.append(row);
    }
    count();
  }
  function selection() {
    const result = [];
    for (const row of document.querySelectorAll(".project")) {
      const box = row.querySelector("input");
      if (box.checked) result.push({id:box.value, program:row.querySelector(".program").value.trim(),
        summary:row.querySelector(".summary").value.trim(),
        records:Array.from(row.querySelectorAll(".records input:checked"), item => item.value)});
    }
    return result;
  }
  function count() {
    const items = selection();
    el("count").textContent = items.length + " projects · " + items.reduce((n,item) => n + item.records.length, 0) + " records";
    el("build").disabled = !items.length || !state.renderer;
  }
  function showEdition(edition) {
    selected = edition;
    el("empty").hidden = !!edition;
    el("edition").hidden = el("open").hidden = !edition;
    el("frame").removeAttribute("src");
    for (const row of el("history").children) row.classList.toggle("current", row.dataset.id === edition?.revision);
    if (!edition) return;
    const base = state.site + "/" + edition.revision;
    el("open").href = el("frame").src = "/publishing/preview/" + base + "/";
    el("download").href = "/publishing/archive/" + base + ".zip";
    el("caption").textContent = edition.title + " · " + edition.revision.slice(0,8) + " · " + date(edition.created);
    el("scope").textContent = target(edition.destination) + (edition.draft_sha256 === state.expected ? "" : " · Earlier draft");
    el("publish").textContent = edition.destination.id === "archive" ? "Release ZIP" :
      edition.destination.id === "local" ? "Publish to workspace" : "Publish to GitLab Pages";
    el("publish").disabled = !state.writable || dirty || !state.destinations.some(d =>
      d.id === edition.destination.id && d.fingerprint === edition.destination.fingerprint);
  }
  function logs() {
    el("history").replaceChildren();
    for (const e of state.editions) {
      const row = make("div",null,"entry");
      row.dataset.id = e.revision;
      const text = make("div",e.title + " · " + e.revision.slice(0,8));
      text.append(make("small",date(e.created) + " · " + label(e.destination.id) + " · " + e.counts.projects + " projects · " + e.counts.records + " records"));
      const button = make("button","Preview");
      button.onclick = () => { showEdition(e); el("proof").scrollIntoView({block:"start"}); };
      row.append(text,button);
      el("history").append(row);
    }
    el("releases").replaceChildren();
    if (!state.releases.length) el("releases").append(make("p","No releases yet."));
    const seen = new Set();
    for (const r of state.releases) {
      const row = make("div",null,"entry");
      const text = make("div",label(r.destination) + " · " + r.revision.slice(0,8));
      text.append(make("small",date(r.created) + (r.commit ? " · GitLab commit " + r.commit.slice(0,12) + " · Check CI for deployment" : "")));
      row.append(text);
      if (!seen.has(r.destination) || r.destination === "archive") row.append(link(r.commit ? "Pages URL ↗" : r.destination === "archive" ? "Download" : "Open site ↗", r.url));
      seen.add(r.destination);
      el("releases").append(row);
    }
  }
  async function load(site, revision) {
    state = await call("state",{site});
    dirty = false;
    history.replaceState(null,"","#" + site);
    const draft = state.draft;
    const config = draft?.config || {title:"Research portfolio",theme:"light",description:"",projects:[]};
    el("sites").replaceChildren();
    for (const name of new Set([site,...state.sites])) el("sites").add(new Option(name, name));
    el("slug").disabled = !!draft;
    el("slug").value = site;
    el("saved").textContent = draft ? "Saved" : "New draft";
    for (const key of ["title","theme","description"]) el(key).value = config[key];
    el("destination").replaceChildren();
    for (const d of state.destinations) el("destination").add(new Option(label(d.id),d.id));
    if (draft) el("destination").value = draft.destination.id;
    showTarget();
    projects(config);
    logs();
    showEdition(revision ? state.editions.find(e=>e.revision === revision) :
      state.editions.find(e => e.draft_sha256 === state.expected));
    el("setup").open = !state.renderer;
    message(!state.writable ? "This workspace is read-only." :
      !state.renderer ? "Save drafts here. Enable the MndSite worker to build previews." :
      state.building ? "A build is running for " + state.building.site + "." : "");
  }
  async function save() {
    if (!/^[a-z][a-z0-9-]{0,47}$/.test(slug())) throw new Error("Choose a valid site ID.");
    const config = {title:el("title").value.trim(),description:el("description").value.trim(),
      theme:el("theme").value,projects:selection()};
    const result = await call("save",{site:slug(),config,destination:el("destination").value,expected:state.expected});
    state.expected = result.expected;
    dirty = false;
    await load(slug());
    message("Draft saved.");
  }
  async function waitForBuild(site,revision) {
    message("Building your preview… You can leave this page and return to Version history.");
    for (;;) {
      await new Promise(resolve=>setTimeout(resolve,1800));
      const status = await call("status",{site,revision});
      if (!status.pending) break;
    }
    await load(site,revision);
    message("Preview ready. Review the content and destination before publishing.");
    el("proof").scrollIntoView({block:"nearest"});
  }
  const discard = () => !dirty || confirm("Discard unsaved changes?");
  el("editor").oninput = event => {
    dirty = true;
    el("saved").textContent = "Unsaved";
    el("publish").disabled = true;
    if (["slug","destination"].includes(event.target.id)) showTarget();
    count();
  };
  el("save").onclick = () => run(save);
  el("build").onclick = () => run(async () => {
    await save();
    const build = await call("build",{site:state.site, expected:state.expected});
    await waitForBuild(state.site, build.revision);
  });
  el("check").onclick = () => run(async () => {
    const result = await call("check",{site:slug(),destination:el("destination").value});
    el("access").replaceChildren("Branch verified. ",link("Open GitLab project ↗",result.url));
    message("GitLab branch is readable. Publishing also requires write access.");
  });
  el("sites").onchange = () => {
    if (!discard()) return void (el("sites").value = state.site);
    run(()=>load(el("sites").value));
  };
  el("new").onclick = () => {
    if (!discard()) return;
    let n = 1;
    while (state?.sites.includes("site-" + n)) n++;
    run(async () => { await load("site-" + n); el("slug").select(); });
  };
  el("reload").onclick = () => { if (discard()) run(()=>load(state?.site || "research")); };
  el("publish").onclick = () => {
    el("review").textContent = selected.title + " · " + selected.revision.slice(0,8) + " → " + target(selected.destination);
    el("digest").textContent = "Archive SHA-256 · " + selected.sha256;
    el("warning").textContent = selected.destination.id === "archive" ? "Record a release and download the reviewed ZIP." :
      selected.destination.id === "local" ? "This replaces the local site for everyone with workspace access." :
      "This commits the reviewed ZIP to the configured branch and can trigger GitLab Pages deployment. Confirm the audience and access settings.";
    el("approval").showModal();
  };
  el("cancel").onclick = () => el("approval").close();
  el("approve").onclick = () => {
    el("approval").close();
    run(async () => {
      const receipt = await call("publish",{site:state.site,revision:selected.revision,
        sha256:selected.sha256,confirm:true,previous:state.releases[0]?.id || ""});
      await load(state.site,receipt.revision);
      if (receipt.destination === "archive") el("download").click();
      message(receipt.commit ? "Committed to GitLab. Check the Pages job before sharing the URL." : "Release recorded. See the publication log.");
      el("releases").scrollIntoView({block:"nearest"});
    });
  };
  run(async () => {
    const initial = location.hash.slice(1);
    await load(/^[a-z][a-z0-9-]{0,47}$/.test(initial) ? initial : "research");
    if (state.building?.site === state.site) await waitForBuild(state.site,state.building.revision);
  });
})();
