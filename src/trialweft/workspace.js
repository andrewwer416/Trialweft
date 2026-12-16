"use strict";
document.querySelector("#project").addEventListener("change", event => {
  window.location.assign(event.target.value);
});
for (const button of document.querySelectorAll("[data-dialog]")) {
  button.addEventListener("click", () => document.getElementById(button.dataset.dialog).showModal());
}
for (const dialog of document.querySelectorAll("dialog#create,dialog#load")) {
  const form = dialog.querySelector("form");
  const fields = form.elements;
  const message = form.querySelector('[role="alert"]');
  const submit = form.querySelector(".primary");
  const cancel = form.querySelector('[type="button"]');
  cancel.addEventListener("click", () => dialog.close());
  dialog.addEventListener("cancel", event => {
    if (submit.disabled) event.preventDefault();
  });
  dialog.addEventListener("close", () => {
    form.reset();
    message.textContent = "";
  });
  if (fields.source) {
    fields.source.onchange = () => {
      if (fields.source.value) fields.archive.value = "";
    };
    fields.archive.onchange = () => {
      if (fields.archive.files.length) fields.source.value = "";
    };
  }
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const original = submit.textContent;
    try {
      let path = "/projects";
      let body;
      const headers = {"X-Trialweft": "workspace", "Content-Type": "application/json"};
      if (dialog.id === "create") {
        const name = fields.title.value.trim();
        if (!name) throw new Error("Enter a project name.");
        body = JSON.stringify({name});
      } else {
        const file = fields.archive.files[0];
        const source = fields.source?.value;
        const expected = fields.digest.value.toLowerCase();
        if (expected) headers["X-Handoff-SHA256"] = expected;
        if (file) {
          if (file.size > Number(fields.archive.dataset.limit)) throw new Error("This ZIP is too large. Use a server copy.");
          path += "/upload";
          headers["Content-Type"] = "application/zip";
          body = file;
        } else if (source) {
          path += "/copy";
          body = JSON.stringify({source});
        } else {
          throw new Error(fields.source ? "Choose a ZIP or a server project." : "Choose a project ZIP.");
        }
      }
      message.textContent = "";
      submit.disabled = cancel.disabled = true;
      submit.textContent = dialog.id === "create" ? "Creating…" : "Checking records…";
      const response = await fetch(path, {method: "POST", headers, body, mode: "same-origin"});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error);
      window.location.assign(result.url);
    } catch (error) {
      message.textContent = error.message || "Could not save this project.";
      submit.disabled = cancel.disabled = false;
      submit.textContent = original;
    }
  });
}
