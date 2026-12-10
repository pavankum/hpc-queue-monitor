#!/usr/bin/env python3
"""On-demand cluster job queue window. See README.md.

Nothing happens here unless you ask for it: one ssh call when you press Refresh,
one when you select a job to see its log tail. No polling, no background work.
All ssh calls use BatchMode, so this window can never trigger a passphrase or a
two-factor push -- if the shared connection is down it says so and leaves the
authenticating to you, in a terminal.

Standard library only. Deliberately not named queue.py: that would shadow the
standard library's queue module for every script run from this directory.
"""
from __future__ import annotations

import json
import os
import re
import queue as queuelib  # stdlib; see the note above about this file's name
import shlex
import subprocess
import sys
import threading
import time
import tkinter as tk
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

PKG_DIR = Path(__file__).resolve().parent
# When frozen by PyInstaller the data files live in a temporary extraction
# directory, and this file's parent is inside it.
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", PKG_DIR))
FROZEN = getattr(sys, "frozen", False)
sys.path.insert(0, str(PKG_DIR))
import config as cfg                                            # noqa: E402
import setup_dialog                                             # noqa: E402

CACHE = cfg.cache_path()
SACCT_FIELDS = ("JobID,JobName,State,Elapsed,Timelimit,Start,End,ExitCode,"
                "Partition,NodeList,WorkDir,StdOut,StdErr")

# One remote command per refresh: the live queue (which alone knows why a job is
# pending) plus accounting (which alone knows about jobs that already ended).
REMOTE_QUERY = """
squeue -u {user} -h -o '%i|%j|%T|%M|%L|%R|%P' 2>/dev/null
echo '===SACCT==='
sacct -X -u {user} --starttime {window} -P -n -o {fields} 2>/dev/null
"""

SLURM_PATTERN = re.compile(r"%(\d*)([A-Za-z%])")


def expand_slurm_path(path: str, job, user: str) -> str:
    """Resolve a Slurm output pattern into a real path.

    sacct stores StdOut/StdErr as written in the batch script, patterns and all
    (`.../slurm-%x.%j.out`), so the substitutions Slurm would have made at submit
    time have to be made here. Width digits (`%8j`) zero-pad, and `%%` is a
    literal percent.
    """
    if not path:
        return ""
    array_master, _, array_task = job.jobid.partition("_")
    values = {
        "j": job.jobid.split("_")[0] if "_" in job.jobid else job.jobid,
        "J": job.jobid,
        "x": job.name or "",
        "u": user or "",
        "A": array_master,
        "a": array_task,
        "N": (job.where or "").split(",")[0].split("[")[0],
        "n": "0",
        "t": "0",
        "s": "0",
    }

    def sub(match: "re.Match") -> str:
        width, letter = match.group(1), match.group(2)
        if letter == "%":
            return "%"
        if letter not in values:
            return match.group(0)        # leave anything unknown visible
        value = values[letter]
        if width and value.isdigit():
            value = value.zfill(int(width))
        return value

    expanded = SLURM_PATTERN.sub(sub, path)
    if not expanded.startswith("/") and job.workdir:
        expanded = "%s/%s" % (job.workdir.rstrip("/"), expanded)
    return expanded


REMOTE_TAIL = """
set -u
shown=0
for f in {files}; do
    [ -f "$f" ] || continue
    shown=1
    printf '\\n===== %s =====\\n' "$f"
    tail -n {n} -- "$f"
done
if [ "$shown" = 0 ]; then
    dirs={dirs}
    if [ -n "$dirs" ]; then
        while IFS= read -r f; do
            [ -f "$f" ] || continue
            shown=1
            printf '\\n===== %s =====\\n' "$f"
            tail -n {n} -- "$f"
        done <<EOF
$(find $dirs -maxdepth 1 \\( -name "slurm-*.{jobid}.out" -o -name "slurm-*.{jobid}.err" \\
    -o -name "*{jobid}*.out" -o -name "*{jobid}*.err" -o -name "*{jobid}*.log" \\) 2>/dev/null | sort -u)
EOF
    fi
fi
if [ "$shown" = 0 ]; then
    echo "(no log file found for job {jobid})"
    echo "Slurm recorded: {recorded}"
    [ -n "$dirs" ] && echo "Also searched: $dirs"
fi
"""


STATE_TAGS = {
    "COMPLETED": "ok", "RUNNING": "running", "PENDING": "pending",
    "FAILED": "bad", "NODE_FAIL": "bad", "OUT_OF_MEMORY": "bad", "BOOT_FAIL": "bad",
    "TIMEOUT": "warn", "PREEMPTED": "warn", "REQUEUED": "warn", "SUSPENDED": "warn",
    "CANCELLED": "muted", "ARCHIVED": "muted",
}
TAG_COLOURS = {
    "ok": "#dff0d8", "running": "#d9edf7", "pending": "#fcf8e3",
    "bad": "#f2dede", "warn": "#fce5cd", "muted": "#eeeeee",
}


ICON_DIR = BUNDLE_DIR / "icons"
# Scalable faces only. "Helvetica" and "Courier" are deliberately absent: they
# are X11 core bitmap aliases that always resolve, which would mask the very
# fallback this list exists to detect.
UI_FAMILIES = ("Ubuntu Sans", "Ubuntu", "Cantarell", "DejaVu Sans", "Noto Sans",
               "Liberation Sans")
MONO_FAMILIES = ("Ubuntu Sans Mono", "Ubuntu Mono", "DejaVu Sans Mono",
                 "Liberation Mono", "Noto Sans Mono")


def _first_real(root, families, fallback):
    """Pick the first family this Tk can actually render.

    A Tk built without Xft (conda-forge's tk=*=noxft_* is one) resolves every
    request to the bitmap core font 'fixed', which is what makes the window look
    coarse. Detect that rather than silently accepting it.
    """
    listed = {f.lower() for f in tkfont.families(root)}
    for fam in families:
        if fam.lower() in listed:
            return fam, True
        actual = tkfont.Font(root=root, family=fam, size=10).actual("family")
        if actual.lower() == fam.lower():
            return fam, True
    return fallback, False


def setup_fonts(root) -> bool:
    """Point Tk's named fonts at real system faces. False if Tk has no Xft."""
    size = int(os.environ.get("HPCQ_FONT_SIZE", "10"))
    ui, ui_ok = _first_real(root, UI_FAMILIES, "TkDefaultFont")
    mono, mono_ok = _first_real(root, MONO_FAMILIES, "TkFixedFont")
    if ui_ok:
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont",
                     "TkHeadingFont", "TkTooltipFont", "TkIconFont"):
            try:
                tkfont.nametofont(name, root=root).configure(family=ui, size=size)
            except tk.TclError:
                pass
    if mono_ok:
        try:
            tkfont.nametofont("TkFixedFont", root=root).configure(family=mono, size=size)
        except tk.TclError:
            pass
    style = ttk.Style(root)
    style.configure("Treeview", rowheight=int(size * 2.4) + 4)
    style.configure("Treeview.Heading", font=(ui, size, "bold") if ui_ok else "TkHeadingFont")
    if not (ui_ok and mono_ok):
        print("note: this Tk has no Xft support, so only coarse bitmap fonts are\n"
              "      available. See 'Fonts' in README.md for the one-line fix.",
              file=sys.stderr)
    return ui_ok and mono_ok


def setup_icon(root) -> None:
    icons = [ICON_DIR / ("hpc-queue-monitor-%d.png" % n) for n in (16, 24, 32, 48, 64, 128)]
    images = []
    for path in icons:
        if path.is_file():
            try:
                images.append(tk.PhotoImage(file=str(path), master=root))
            except tk.TclError:
                pass
    if images:
        root._icon_refs = images          # keep a reference or Tk drops them
        try:
            root.iconphoto(True, *images)
        except tk.TclError:
            pass


PLACEHOLDERS = {"Unknown", "None assigned", "None", "(null)", "N/A"}


def clean(value: str) -> str:
    """Slurm prints placeholders for fields that do not apply yet."""
    value = value.strip()
    return "" if value in PLACEHOLDERS else value


def short_time(stamp: str) -> str:
    """2026-12-10T08:00:12 -> 12-10 08:00"""
    stamp = clean(stamp)
    if "T" in stamp and len(stamp) >= 16:
        date, _, clock = stamp.partition("T")
        return "%s %s" % (date[5:], clock[:5])
    return stamp


@dataclass
class Job:
    jobid: str
    name: str = ""
    state: str = ""
    elapsed: str = ""
    timelimit: str = ""
    start: str = ""
    end: str = ""
    exitcode: str = ""
    partition: str = ""
    where: str = ""
    remaining: str = ""
    workdir: str = ""
    log_out: str = ""
    log_err: str = ""
    first_seen: float = field(default_factory=time.time)
    last_seen: float = field(default_factory=time.time)

    @property
    def active(self) -> bool:
        return self.state.split()[0] in ("PENDING", "RUNNING", "CONFIGURING",
                                         "COMPLETING", "SUSPENDED", "REQUEUED")

    def verdict(self) -> str:
        """Plain reading of state + exit code: did this work, or not, and why."""
        state = self.state.split()[0] if self.state else "?"
        code = self.exitcode.split(":")[0] if self.exitcode else ""
        if state == "COMPLETED":
            return "finished ok"
        if state == "RUNNING":
            return "running - %s left" % self.remaining if self.remaining else "running"
        if state == "PENDING":
            return "queued - %s" % (self.where or "waiting")
        if state == "TIMEOUT":
            return "hit the walltime cap"
        if state == "PREEMPTED":
            return "preempted -- resubmit to resume"
        if state.startswith("CANCELLED"):
            return "cancelled"
        if state == "OUT_OF_MEMORY":
            return "out of memory"
        if state == "NODE_FAIL":
            return "node failure -- resubmit"
        if state == "FAILED":
            # The openfe run scripts trap USR1, checkpoint to DFS and exit 75,
            # which Slurm records as FAILED. That is a clean interruption.
            if code == "75":
                return "interrupted at walltime -- checkpointed, resubmit to resume"
            return "failed (exit %s)" % (code or "?")
        return state.lower()


class App:
    def __init__(self, root: tk.Tk, conf: dict, auto_refresh: bool = True):
        self.root = root
        self.conf = conf
        self.jobs: dict[str, Job] = {}
        self.tails: dict[str, str] = {}
        self.results: queuelib.Queue = queuelib.Queue()
        self.busy = False
        self.connected: bool | None = None
        self.sort_col = "jobid"
        self.sort_desc = True

        root.title(self._title())
        root.geometry("1180x660")
        root.minsize(760, 400)
        self._build_ui()
        self._load_cache()
        self._redraw()
        self._show_text("\n  Select a job above to read the last lines of its Slurm\n"
                        "  output. Nothing is fetched until you do.\n")
        self.root.after(80, self._drain)
        self.check_connection()
        if auto_refresh:
            self.root.after(150, lambda: self.refresh(quiet=True))

    # ---------------------------------------------------------------- UI setup
    def _title(self) -> str:
        who = self.conf.get("user") or "not configured"
        host = self.conf.get("login_host") or ""
        return "Cluster job queue -- %s%s" % (who, "@" + host if host else "")

    def _build_ui(self) -> None:
        bar = ttk.Frame(self.root, padding=(8, 6))
        bar.pack(fill="x")
        self.refresh_btn = ttk.Button(bar, text="Refresh", command=self.refresh)
        self.refresh_btn.pack(side="left")
        self.connect_btn = ttk.Button(bar, text="Connect...", command=self.open_connect)
        self.connect_btn.pack(side="left", padx=(6, 0))
        ttk.Button(bar, text="Settings...", command=self.open_settings).pack(side="left", padx=(6, 0))
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=10)
        self.active_only = tk.BooleanVar(value=False)
        ttk.Checkbutton(bar, text="Active only", variable=self.active_only,
                        command=self._redraw).pack(side="left")
        ttk.Label(bar, text="Filter:").pack(side="left", padx=(12, 4))
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *_: self._redraw())
        ttk.Entry(bar, textvariable=self.filter_var, width=24).pack(side="left")
        self.status = ttk.Label(bar, text="", anchor="e")
        self.status.pack(side="right", fill="x", expand=True, padx=(12, 0))

        split = ttk.PanedWindow(self.root, orient="vertical")
        split.pack(fill="both", expand=True, padx=8, pady=(0, 8))

        top = ttk.Frame(split)
        cols = ("jobid", "name", "state", "verdict", "elapsed", "limit", "partition", "end")
        heads = {"jobid": "Job", "name": "Name", "state": "State", "verdict": "Reading",
                 "elapsed": "Elapsed", "limit": "Limit", "partition": "Partition", "end": "Ended"}
        widths = {"jobid": 90, "name": 290, "state": 130, "verdict": 300,
                  "elapsed": 80, "limit": 80, "partition": 90, "end": 110}
        self.tree = ttk.Treeview(top, columns=cols, show="headings", selectmode="browse")
        for col in cols:
            self.tree.heading(col, text=heads[col], command=lambda c=col: self._sort_by(c))
            self.tree.column(col, width=widths[col], anchor="w",
                             stretch=(col in ("name", "verdict")))
        for tag, colour in TAG_COLOURS.items():
            self.tree.tag_configure(tag, background=colour)
        vsb = ttk.Scrollbar(top, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        split.add(top, weight=3)

        bottom = ttk.Frame(split)
        logbar = ttk.Frame(bottom)
        logbar.pack(fill="x", pady=(6, 4))
        self.log_label = ttk.Label(logbar, text="Select a job to see the end of its Slurm output")
        self.log_label.pack(side="left")
        ttk.Button(logbar, text="Reload tail", command=self.reload_tail).pack(side="right")
        self.tail_n = tk.IntVar(value=40)
        ttk.Spinbox(logbar, from_=10, to=500, increment=10, width=5,
                    textvariable=self.tail_n).pack(side="right", padx=6)
        ttk.Label(logbar, text="lines:").pack(side="right")
        self.text = tk.Text(bottom, height=14, wrap="none", font="TkFixedFont",
                            background="#1e1e1e", foreground="#e6e6e6",
                            insertbackground="#e6e6e6")
        tsb = ttk.Scrollbar(bottom, orient="vertical", command=self.text.yview)
        hsb = ttk.Scrollbar(bottom, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=tsb.set, xscrollcommand=hsb.set, state="disabled")
        hsb.pack(side="bottom", fill="x")
        tsb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        split.add(bottom, weight=2)

        self.root.bind("<F5>", lambda _e: self.refresh())
        self.root.bind("<Control-r>", lambda _e: self.refresh())
        self.root.bind("<Escape>", lambda _e: self.root.destroy())

    # ------------------------------------------------------------------- cache
    def _load_cache(self) -> None:
        if not CACHE.is_file():
            return
        try:
            blob = json.loads(CACHE.read_text())
        except (OSError, ValueError):
            return
        for row in blob.get("jobs", []):
            try:
                self.jobs[row["jobid"]] = Job(**row)
            except TypeError:
                continue
        self.fetched_at = blob.get("fetched_at", 0)

    def _save_cache(self) -> None:
        try:
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            CACHE.write_text(json.dumps(
                {"fetched_at": getattr(self, "fetched_at", 0),
                 "jobs": [vars(j) for j in self.jobs.values()]}, indent=1))
        except OSError as exc:
            print("warning: could not save the job cache to %s (%s)" % (CACHE, exc),
                  file=sys.stderr)

    # ------------------------------------------------------------------ remote
    def _ssh(self, script: str, timeout: int) -> tuple[bool, str]:
        cmd = cfg.ssh_args(self.conf, "login") + ["bash -s"]
        try:
            proc = subprocess.run(cmd, input=script, capture_output=True, text=True,
                                  timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return False, "timed out after %ss" % timeout
        except OSError as exc:
            return False, str(exc)
        if proc.returncode != 0 and not proc.stdout.strip():
            return False, (proc.stderr.strip() or "ssh exited %d" % proc.returncode)
        return True, proc.stdout

    def check_connection(self) -> None:
        target = cfg.target(self.conf, "login")
        try:
            ok = subprocess.run(["ssh", "-O", "check", target], capture_output=True,
                                timeout=10, check=False).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        self.connected = ok
        self.connect_btn.state(["!disabled"] if not ok else ["disabled"])
        self._set_status()

    def open_connect(self) -> None:
        """Hand authentication to a real terminal: it needs a passphrase or a
        two-factor approval, and this window deliberately never prompts.

        The ssh command is built here rather than delegated to the hpcq script,
        so a standalone build needs nothing else on disk.
        """
        login = cfg.target(self.conf, "login")
        xfer = cfg.target(self.conf, "transfer")
        steps = ["ssh -fN %s" % shlex.quote(login)]
        if xfer and xfer != login:
            steps.append("ssh -fN %s" % shlex.quote(xfer))
        cmd = "; ".join(steps)
        inner = cmd + "; echo; read -rp 'done -- press enter '"
        for term in (["gnome-terminal", "--", "bash", "-lc", inner],
                     ["x-terminal-emulator", "-e", "bash -lc %s" % shlex.quote(inner)],
                     ["xterm", "-e", "bash", "-lc", inner]):
            try:
                subprocess.Popen(term)
                self._set_status("authenticate in the terminal window, then Refresh")
                return
            except OSError:
                continue
        self._show_text("Could not open a terminal. Run this, then press Refresh:\n\n    %s\n" % cmd)

    def open_settings(self) -> None:
        saved = setup_dialog.run_setup(self.root)
        if saved:
            self.conf = saved
            self.root.title(self._title())
            self.check_connection()
            self.refresh(quiet=True)

    def refresh(self, quiet: bool = False) -> None:
        if self.busy:
            return
        if not cfg.is_configured(self.conf):
            self._show_text("Not configured yet. Press Settings to fill in your "
                            "cluster details.\n")
            return
        self.busy = True
        self.refresh_btn.state(["disabled"])
        self._set_status("checking...")
        script = REMOTE_QUERY.format(user=shlex.quote(self.conf["user"]),
                                     window=shlex.quote(self.conf["sacct_window"]),
                                     fields=SACCT_FIELDS)
        threading.Thread(target=self._worker, args=("refresh", script, 45, quiet),
                         daemon=True).start()

    def reload_tail(self) -> None:
        jobid = self._selected()
        if jobid:
            self.tails.pop(jobid, None)
            self._fetch_tail(jobid)

    def _fetch_tail(self, jobid: str) -> None:
        if self.busy:
            return
        dirs = " ".join(self.conf.get("log_dirs") or [])
        job = self.jobs[jobid]
        # Paths Slurm itself recorded come first; the directory search is only
        # for jobs that predate this tool or never had StdOut set.
        known = [p for p in (job.log_out, job.log_err) if p]
        files = " ".join(shlex.quote(p) for p in dict.fromkeys(known))
        self.busy = True
        self._set_status("reading log for %s..." % jobid)
        # "''" and not "": an empty expansion would leave `for f in ; do`.
        script = REMOTE_TAIL.format(files=files or "''", dirs=shlex.quote(dirs),
                                    jobid=jobid,
                                    recorded=", ".join(known) or "nothing",
                                    n=max(10, int(self.tail_n.get() or 40)))
        threading.Thread(target=self._worker, args=("tail:%s" % jobid, script, 30, True),
                         daemon=True).start()

    def _worker(self, kind: str, script: str, timeout: int, quiet: bool) -> None:
        ok, out = self._ssh(script, timeout)
        self.results.put((kind, ok, out, quiet))

    def _drain(self) -> None:
        try:
            while True:
                kind, ok, out, quiet = self.results.get_nowait()
                self.busy = False
                self.refresh_btn.state(["!disabled"])
                if kind == "refresh":
                    self._on_refresh_done(ok, out, quiet)
                elif kind.startswith("tail:"):
                    jobid = kind.split(":", 1)[1]
                    self.tails[jobid] = out if ok else "could not read the log:\n\n%s\n" % out
                    if self._selected() == jobid:
                        self._show_text(self.tails[jobid])
                    self._set_status()
        except queuelib.Empty:
            pass
        self.root.after(120, self._drain)

    def _on_refresh_done(self, ok: bool, out: str, quiet: bool) -> None:
        if not ok:
            self.connected = False
            self.connect_btn.state(["!disabled"])
            hint = ("Not connected to %s.\n\n%s\n\nPress Connect... (or run "
                    "`hpcq connect` in a terminal), then Refresh.\n"
                    % (self.conf["login_host"], out.strip()))
            self._set_status("not connected")
            if not quiet or not self.jobs:
                self._show_text(hint)
            return
        self.connected = True
        self.connect_btn.state(["disabled"])
        live, acct = (out.split("===SACCT===") + [""])[:2]
        now = time.time()
        seen: set[str] = set()

        for line in acct.strip().splitlines():
            parts = line.split("|")
            if len(parts) < 10 or not parts[0].strip():
                continue
            jid = parts[0].strip()
            job = self.jobs.get(jid) or Job(jobid=jid)
            (job.name, job.state, job.elapsed, job.timelimit, job.start,
             job.end, job.exitcode, job.partition, nodelist) = [clean(p) for p in parts[1:10]]
            # A cancellation records who did it; the uid adds nothing here.
            if job.state.startswith("CANCELLED"):
                job.state = "CANCELLED"
            job.where = nodelist
            if len(parts) >= 13:
                job.workdir = clean(parts[10])
                job.log_out = expand_slurm_path(clean(parts[11]), job, self.conf.get("user", ""))
                job.log_err = expand_slurm_path(clean(parts[12]), job, self.conf.get("user", ""))
            job.last_seen = now
            self.jobs[jid] = job
            seen.add(jid)

        for line in live.strip().splitlines():
            parts = line.split("|")
            if len(parts) < 7 or not parts[0].strip():
                continue
            jid = parts[0].strip()
            job = self.jobs.get(jid) or Job(jobid=jid)
            job.name, job.state, job.elapsed = clean(parts[1]), clean(parts[2]), clean(parts[3])
            job.remaining = clean(parts[4])
            # squeue's %R is the node list once running, the wait reason while pending.
            job.where = clean(parts[5])
            job.partition = clean(parts[6])
            job.last_seen = now
            self.jobs[jid] = job
            seen.add(jid)

        # A job we knew as active but neither source mentions has left the
        # accounting window; keep the row, mark it so it is not read as live.
        for jid, job in self.jobs.items():
            if jid not in seen and job.active:
                job.state = "ARCHIVED"
        self.fetched_at = now
        self._save_cache()
        self._redraw()
        self._set_status()

    # -------------------------------------------------------------- rendering
    def _sort_by(self, col: str) -> None:
        self.sort_desc = not self.sort_desc if self.sort_col == col else True
        self.sort_col = col
        self._redraw()

    def _visible(self) -> list[Job]:
        needle = self.filter_var.get().strip().lower()
        rows = list(self.jobs.values())
        if self.active_only.get():
            rows = [j for j in rows if j.active]
        if needle:
            rows = [j for j in rows
                    if needle in j.name.lower() or needle in j.jobid.lower()
                    or needle in j.state.lower() or needle in j.verdict().lower()]

        def key(job: Job):
            if self.sort_col == "jobid":
                head = job.jobid.split("_")[0]
                return (int(head) if head.isdigit() else 0, job.jobid)
            if self.sort_col == "verdict":
                return job.verdict()
            return getattr(job, {"limit": "timelimit", "end": "end"}.get(self.sort_col, self.sort_col), "")
        return sorted(rows, key=key, reverse=self.sort_desc)

    def _redraw(self) -> None:
        keep = self._selected()
        self.tree.delete(*self.tree.get_children())
        for job in self._visible():
            tag = STATE_TAGS.get(job.state.split()[0] if job.state else "", "muted")
            self.tree.insert("", "end", iid=job.jobid, tags=(tag,), values=(
                job.jobid, job.name, job.state, job.verdict(), job.elapsed,
                job.timelimit, job.partition, short_time(job.end)))
        if keep and self.tree.exists(keep):
            self.tree.selection_set(keep)

    def _selected(self) -> str | None:
        sel = self.tree.selection()
        return sel[0] if sel else None

    def _on_select(self, _event=None) -> None:
        jobid = self._selected()
        if not jobid:
            return
        job = self.jobs[jobid]
        self.log_label.config(text="%s  %s  --  %s" % (jobid, job.name, job.verdict()))
        if jobid in self.tails:
            self._show_text(self.tails[jobid])
        else:
            self._show_text("fetching the last lines of %s's log...\n" % jobid)
            self._fetch_tail(jobid)

    def _show_text(self, body: str) -> None:
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", body)
        self.text.see("end")
        self.text.configure(state="disabled")

    def _set_status(self, override: str | None = None) -> None:
        if override:
            self.status.config(text=override)
            return
        stamp = getattr(self, "fetched_at", 0)
        when = time.strftime("%H:%M:%S", time.localtime(stamp)) if stamp else "never"
        active = sum(1 for j in self.jobs.values() if j.active)
        self.status.config(text="%s - %d jobs (%d active) - checked %s" % (
            "connected" if self.connected else "not connected",
            len(self.jobs), active, when))


def main() -> int:
    conf = cfg.load()
    # className sets WM_CLASS, which is how the desktop matches this window to
    # its launcher icon in the dash/taskbar.
    root = tk.Tk(className="HpcQueue")
    try:
        ttk.Style().theme_use("clam")
    except tk.TclError:
        pass
    setup_fonts(root)
    setup_icon(root)
    if not cfg.is_configured(conf):
        # Nothing to connect to yet: ask before building a window of empty columns.
        root.withdraw()
        saved = setup_dialog.run_setup(root, first_run=True)
        if not saved:
            print("setup cancelled; nothing to show", file=sys.stderr)
            return 1
        conf = saved
        root.deiconify()
    App(root, conf, auto_refresh="--no-refresh" not in sys.argv)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
