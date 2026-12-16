"""Browser workspace. Only opaque project identifiers cross the HTTP boundary."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from importlib.resources import files
from pathlib import Path
import re

from .project import Project
from .report import page, render
from .viewer import POLICY
from .workspace import MAX_UPLOAD, Workspace


def _asset(name):
    return files("trialweft").joinpath(name).read_text(encoding="utf-8")


class ProjectWeb:
    def __init__(self, root, mounted, imports):
        self.workspace = Workspace(Path(root))
        self.root = self.workspace.root
        self.mounted = mounted
        self.imports = Path(imports) if imports is not None else None
        if self.imports and (self.imports.is_symlink() or not self.imports.is_dir()):
            raise ValueError("Choose an existing directory of projects for --imports")
        self.script = _asset("workspace.js")
        digest = b64encode(sha256(self.script.encode()).digest()).decode()
        self.policy = POLICY + f"; script-src 'sha256-{digest}'; connect-src 'self'"
        self.style = _asset("workspace.css")

    def sources(self):
        if self.mounted:
            yield "mounted", self.mounted, "Current mount"
        if self.imports:
            for path in sorted(self.imports.iterdir()):
                if path.name.startswith(".") or path.is_symlink() or not path.is_dir():
                    continue
                try:
                    project = Project(path)
                    key = sha256(path.name.encode()).hexdigest()
                except (OSError, ValueError, TypeError, AttributeError, RecursionError):
                    continue
                yield key, project, path.name

    def copy(self, source, expected):
        for key, project, _ in self.sources():
            if key == source:
                return self.workspace.import_project(project, expected=expected)
        raise ValueError("Source unavailable. Refresh and select a listed project.")

    def view(self, path):
        selected = ""
        if path == "/":
            project = self.mounted
        elif re.fullmatch(r"/projects/[a-f0-9]{32}", path):
            selected = path.split("/")[-1]
            project = self.workspace.get(selected)
        else:
            raise KeyError(path)
        toolbar = self.controls(selected)
        options = dict(toolbar=toolbar, policy=self.policy, extra_css=self.style)
        if project is None:
            return page("Projects", "<h1>Your projects</h1><p>Select a project above, create a new one or import an existing study.</p>",
                        **options)
        if selected:
            # Expose a relative identifier only, never a host filesystem path.
            options["note"] = f"""<details class="location"><summary>Use this project from the CLI</summary>
                <p>Inside the Compose container, this project lives at <code>/workspace/{selected}</code>.
                With Python, look for <code>{selected}</code> under your workspace directory.</p>
                <pre>docker compose exec trialweft trialweft --project /workspace/{selected} status</pre>
                </details>"""
        return render(project, **options)

    def controls(self, selected):
        items = self.workspace.list()
        title = f"{self.mounted.name} · Mounted" if self.mounted else "Choose a project"
        choices = [f'<option value="/">{escape(title)}</option>']
        for key, name in items:
            current = " selected" if key == selected else ""
            choices.append(f'<option value="/projects/{key}"{current}>{escape(name)} · {key[:8]}</option>')
        sources = "".join(f'<option value="{key}">{escape(p.name)} · {escape(label)}</option>'
                          for key, p, label in self.sources())
        if sources:
            sources = f"""<fieldset><legend>Or copy from the server</legend>
                <select name="source" aria-label="Server project"><option value="">Select a project…</option>{sources}</select>
                </fieldset>"""
        return f"""<div class="projectbar"><div class="switcher">
          <label for="project">Project</label><select id="project">{''.join(choices)}</select>
          <button type="button" data-dialog="load">Import project</button>
          <button type="button" class="primary" data-dialog="create">+ New project</button>
        </div></div>
        <dialog id="create" aria-labelledby="create-title"><form>
          <h2 id="create-title">New project</h2>
          <p>Start an empty research notebook in this workspace.</p>
          <label for="name">Project name</label>
          <input id="name" name="title" maxlength="100" placeholder="e.g. Retrieval evaluation" required autofocus>
          <p role="alert"></p>
          <div class="actions"><button type="button">Cancel</button><button class="primary">Create project</button></div>
        </form></dialog>
        <dialog id="load" aria-labelledby="load-title"><form>
          <h2 id="load-title">Import project</h2>
          <p>Make an independent copy of a Trialweft project. The original stays unchanged.</p>
          <label for="file">Project ZIP · up to {MAX_UPLOAD // (1024 * 1024)} MiB</label>
          <input id="file" name="archive" type="file" accept=".zip" data-limit="{MAX_UPLOAD}">
          <small>Include the hidden <code>.trialweft</code> folder with its records and data.</small>
          {sources}
          <label for="digest">Handoff SHA-256 <small>(optional)</small></label>
          <input id="digest" name="digest" pattern="[0-9A-Fa-f]{{64}}" title="64 hexadecimal digits" spellcheck="false">
          <p role="alert"></p>
          <div class="actions"><button type="button">Cancel</button><button class="primary">Import copy</button></div>
        </form></dialog>
        <script>{self.script}</script>"""
