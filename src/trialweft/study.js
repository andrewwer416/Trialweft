"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const rows = Array.from($("versions").querySelectorAll(".version"), node => ({
    node, check:node.querySelector("[type=checkbox]"), role:node.querySelector("[type=text]"),
    search:node.textContent.toLowerCase()
  }));
  function update() {
    const query = $("search").value.trim().toLowerCase();
    let count = 0, matches = 0;
    for (const item of rows) {
      const checked = item.check.checked;
      if (checked) count++;
      const match = item.search.includes(query) || item.role.value.toLowerCase().includes(query);
      if (match) matches++;
      item.node.hidden = !checked && !match;
      item.role.disabled = !checked;
    }
    $("no-hits").hidden = !query || !!matches;
    $("count").textContent = count + (count === 1 ? " input" : " inputs") + " selected";
    $("save").disabled = !count || count > 128;
    $("status").textContent = count > 128 ? "Choose up to 128 inputs." : "";
  }
  $("search").oninput = update;
  $("search").onkeydown = event => { if (event.key === "Enter") event.preventDefault(); };
  for (const row of rows) row.check.onchange = update;
  update();

  $("study").onsubmit = async event => {
    event.preventDefault();
    if ($("save").disabled) return;
    const inputs = Object.create(null);
    for (const {check, role} of rows) {
      if (!check.checked) continue;
      const key = role.value.trim();
      if (!key || Object.hasOwn(inputs, key)) {
        $("status").textContent = "Give every selected version a distinct role.";
        role.focus();
        return;
      }
      inputs[key] = check.value;
    }
    const seeds = $("seeds").value.trim().split(/\s*,\s*|\s+/);
    if (seeds.some(s => !/^-?[0-9]{1,19}$/.test(s)) || new Set(seeds.map(s => BigInt(s))).size !== seeds.length) {
      $("status").textContent = "Enter distinct integer seeds, separated by spaces or commas.";
      $("seeds").focus();
      return;
    }
    const body = {inputs, seeds, question:$("question").value.trim(), metric:$("metric").value.trim(),
      direction:$("direction").value, margin:$("margin").valueAsNumber};
    $("study").inert = true;
    $("status").textContent = "Checking the selected files and saving your study…";
    try {
      const response = await fetch(location.pathname, {method:"POST", mode:"same-origin",
        headers:{"Content-Type":"application/json","X-Trialweft":"workspace"},body:JSON.stringify(body)});
      const result = await response.json();
      if (!response.ok) { $("status").textContent = result.error; return; }
      location.assign(result.url);
    } catch {
      $("status").textContent = "Could not confirm the save. Check your project before retrying.";
    } finally {
      $("study").inert = false;
    }
  };
})();
