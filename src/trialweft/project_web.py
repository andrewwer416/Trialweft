"""Browser workspace. Only opaque project identifiers cross the HTTP boundary."""

from base64 import b64encode
from hashlib import sha256
from html import escape
from importlib.resources import files
import logging
import os
from pathlib import Path
import re

from .project import Project
from .recovery import Recovery
from .project_tracking import ProjectTracking
from .publishing import Publications
from .report import page, render
from .viewer import POLICY
from .workspace import MAX_UPLOAD, Workspace


_LOG = logging.getLogger(__name__)
_WORKSPACE_WARNING = ("Project creation and imports are paused. Check read, write and directory access "
                      "for TRIALWEFT_WORKSPACE, then refresh.")
_IMPORTS_WARNING = ("Server imports are unavailable. Check read and directory access for "
                    "TRIALWEFT_IMPORTS, then refresh.")


def _asset(name):
    return files("trialweft").joinpath(name).read_text(encoding="utf-8")


class ProjectWeb:
    def __init__(self, root, mounted, imports, mlflow_profiles=None, *, authenticated=False):
        self.workspace = Workspace(Path(root), allow_read_only=True)
        self._warnings = set()
        self.root = self.workspace.root
        self.recovery = Recovery(self.workspace, os.environ.get("TRIALWEFT_RECOVERY"))
        self.tracking = ProjectTracking(self.root, mlflow_profiles)
        self.publications = Publications(self.workspace, os.environ.get("TRIALWEFT_RENDER_QUEUE"),
                                         os.environ.get("TRIALWEFT_PAGES_PROFILES"), authenticated=authenticated)
        self.mounted = mounted
        self.imports = Path(imports) if imports is not None else None
        if self.imports and self.imports.is_symlink():
            raise ValueError("Choose a directory without a symlink for --imports")
        self.script = _asset("workspace.js") + "\n" + _asset("tracking.js")
        self.dialog = _asset("tracking.html")
        digest = b64encode(sha256(self.script.encode()).digest()).decode()
        self.policy = POLICY + f"; script-src 'sha256-{digest}'; connect-src 'self'"
        script = _asset("publishing.js")
        digest = b64encode(sha256(script.encode()).digest()).decode()
        self.publish_policy = POLICY + f"; script-src 'sha256-{digest}'; connect-src 'self'; frame-src 'self'"
        self.publish_page = (_asset("publishing.html").replace("/*STYLE*/", _asset("report.css") + _asset("publishing.css"))
                             .replace("/*SCRIPT*/", script)).encode()
        self.style = _asset("workspace.css") + "\n" + _asset("tracking.css")

    def sources(self, warnings=None):
        if self.mounted:
            yield "mounted", self.mounted, "Current mount"
        if not self.imports:
            return
        # The imports directory is optional. Never require it to render a report.
        try:
            if self.imports.is_symlink() or not os.access(self.imports, os.R_OK | os.X_OK):
                raise PermissionError
            entries = sorted(self.imports.iterdir())
        except OSError:
            if warnings is not None:
                warnings.append(_IMPORTS_WARNING)
            return
        for path in entries:
            try:
                if path.name.startswith(".") or path.is_symlink() or not path.is_dir():
                    continue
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
            options["workspace_id"] = selected
            options["note"] += f"""<p><a href="/projects/{selected}/inputs">Version a data folder</a>
                · <a href="/projects/{selected}/study">Plan a study &amp; export DVC</a></p>"""
            if (self.recovery.store / selected / "converted/migration.json").is_file():
                options["note"] += f"""<p>Original recovery · <a href="/recovery/{selected}/summary">Trajectory summary</a>
                    · <a href="/recovery/{selected}/knowledge">Explore graph</a>
                    · <a href="/recovery/{selected}">Review choices</a></p>"""
        return render(project, **options)

    def controls(self, selected):
        warnings = []
        try:
            items = self.workspace.list()
        except OSError:
            items = []
            warnings.append("The project list is unavailable. Check TRIALWEFT_WORKSPACE and refresh.")
        disabled = ""
        if not self.workspace.writable:
            warnings.append(_WORKSPACE_WARNING)
            disabled = " disabled"
        title = f"{self.mounted.name} · Mounted" if self.mounted else "Choose a project"
        choices = [f'<option value="/">{escape(title)}</option>']
        for key, name in items:
            current = " selected" if key == selected else ""
            choices.append(f'<option value="/projects/{key}"{current}>{escape(name)} · {key[:8]}</option>')
        sources = "".join(f'<option value="{key}">{escape(p.name)} · {escape(label)}</option>'
                          for key, p, label in self.sources(warnings))
        if sources:
            sources = f"""<fieldset><legend>Or copy from the server</legend>
                <select name="source" aria-label="Server project"><option value="">Select a project…</option>{sources}</select>
                </fieldset>"""
        # Keep private paths, names and exception text out of the page and logs.
        for message in set(warnings) - self._warnings:
            _LOG.warning("Trialweft: %s (uid=%d gid=%d)", message, os.geteuid(), os.getegid())
        self._warnings = set(warnings)
        notices = "".join(f'<p class="mount-warning" role="status">{escape(msg)}</p>' for msg in warnings)
        return f"""<div class="projectbar"><div class="switcher">
          <label for="project">Project</label><select id="project">{''.join(choices)}</select>
          <a href="/recovery" class="publish-link">Recovery</a>
          <a href="/publishing" class="publish-link">Publishing</a>
          <button type="button" id="tracking-open">Project settings</button>
          <button type="button" data-dialog="load"{disabled}>Import project</button>
          <button type="button" class="primary" data-dialog="create"{disabled}>+ New project</button>
        </div>{notices}</div>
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
        {self.dialog}
        <script>{self.script}</script>"""
