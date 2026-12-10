#!/usr/bin/env python3
"""First-run setup: a connection form, in the spirit of an FTP client's site
manager. Fill it in, point at a key file, test, save.

Standard library only. Run it directly to edit the configuration at any time:

    ./setup_dialog.py
"""
from __future__ import annotations

import json
import os
import sys
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as cfg                                            # noqa: E402

PAD = {"padx": 8, "pady": 4}


class SetupDialog(tk.Toplevel):
    """Returns the saved config in .result, or None if cancelled."""

    def __init__(self, master, conf: dict | None = None, first_run: bool = False):
        super().__init__(master)
        self.title("Cluster connection setup")
        self.resizable(True, False)
        self.result: dict | None = None
        self.conf = dict(conf or cfg.load())
        self.vars: dict[str, tk.Variable] = {}
        self._build(first_run)
        # Only tie this to a parent that is actually on screen: a transient of a
        # withdrawn root is never laid out by some window managers, and comes up
        # as a 1x1 speck.
        try:
            if master is not None and master.winfo_viewable():
                self.transient(master)
        except tk.TclError:
            pass
        self.update_idletasks()
        self.minsize(560, self.winfo_reqheight())
        self.grab_set()
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.lift()
        self.focus_force()

    # ----------------------------------------------------------------- layout
    def _build(self, first_run: bool) -> None:
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        row = 0

        if first_run:
            intro = ("No configuration found, so let us make one. Only the first two\n"
                     "boxes are required; the rest can be filled in later.")
            ttk.Label(outer, text=intro, justify="left").grid(
                row=row, column=0, sticky="w", pady=(0, 8))
            row += 1

        conn = ttk.LabelFrame(outer, text="Connection", padding=8)
        conn.grid(row=row, column=0, sticky="ew"); row += 1
        conn.columnconfigure(1, weight=1)
        self._entry(conn, 0, "user", "Username", "your account on the cluster")
        self._entry(conn, 1, "login_host", "Login / submit host", "runs squeue and sbatch")
        self._entry(conn, 2, "transfer_host", "Transfer host",
                    "data transfer node; blank reuses the login host")
        self._entry(conn, 3, "port", "Port", "22 unless your site differs", width=8)

        auth = ttk.LabelFrame(outer, text="Authentication", padding=8)
        auth.grid(row=row, column=0, sticky="ew", pady=(8, 0)); row += 1
        auth.columnconfigure(1, weight=1)
        self.vars["use_ssh_config"] = tk.BooleanVar(
            value=bool(self.conf.get("use_ssh_config", True)))
        ttk.Radiobutton(auth, text="Use my ~/.ssh/config for this host (recommended)",
                        variable=self.vars["use_ssh_config"], value=True,
                        command=self._toggle_auth).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(auth, text="    keeps the key, any jump host and the shared "
                             "connection in one place", foreground="#666"
                  ).grid(row=1, column=0, columnspan=3, sticky="w")
        ttk.Radiobutton(auth, text="Use this key file:",
                        variable=self.vars["use_ssh_config"], value=False,
                        command=self._toggle_auth).grid(row=2, column=0, sticky="w", pady=(6, 0))
        self.vars["ssh_key"] = tk.StringVar(value=str(self.conf.get("ssh_key") or ""))
        self.key_entry = ttk.Entry(auth, textvariable=self.vars["ssh_key"])
        self.key_entry.grid(row=3, column=0, columnspan=2, sticky="ew", padx=(20, 4))
        self.key_btn = ttk.Button(auth, text="Browse...", command=self._pick_key)
        self.key_btn.grid(row=3, column=2, sticky="e")
        self._toggle_auth()

        paths = ttk.LabelFrame(outer, text="Directories", padding=8)
        paths.grid(row=row, column=0, sticky="ew", pady=(8, 0)); row += 1
        paths.columnconfigure(1, weight=1)
        self._entry(paths, 0, "local_root", "Local project", "the tree on this machine",
                    browse=self._pick_local)
        self._entry(paths, 1, "remote_root", "Remote mirror", "where it lands on the cluster")
        self._entry(paths, 2, "log_dirs", "Log fallback",
                    "optional; searched only when Slurm recorded no output path")

        extra = ttk.LabelFrame(outer, text="Storage and history", padding=8)
        extra.grid(row=row, column=0, sticky="ew", pady=(8, 0)); row += 1
        extra.columnconfigure(1, weight=1)
        self._entry(extra, 0, "lab_group", "Shared group",
                    "unix group billed for lab storage; blank to leave ownership alone")
        self._entry(extra, 1, "sacct_window", "Finished jobs",
                    "how far back to list completed jobs")

        self.test_label = ttk.Label(outer, text="", justify="left")
        self.test_label.grid(row=row, column=0, sticky="w", pady=(10, 0)); row += 1

        bar = ttk.Frame(outer)
        bar.grid(row=row, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(bar, text="Load from JSON...", command=self._load_json).pack(side="left")
        ttk.Button(bar, text="Save to JSON...", command=self._export_json).pack(side="left", padx=6)
        ttk.Button(bar, text="Test connection", command=self._test).pack(side="left", padx=6)
        ttk.Button(bar, text="Cancel", command=self._cancel).pack(side="right")
        ttk.Button(bar, text="Save", command=self._save).pack(side="right", padx=6)

    def _entry(self, parent, r, key, label, hint, width=None, browse=None):
        ttk.Label(parent, text=label + ":").grid(row=r * 2, column=0, sticky="w", **PAD)
        value = self.conf.get(key, cfg.DEFAULTS.get(key, ""))
        if isinstance(value, list):
            value = " ".join(value)
        var = tk.StringVar(value=str(value))
        self.vars[key] = var
        entry = ttk.Entry(parent, textvariable=var, width=width or 44)
        entry.grid(row=r * 2, column=1, sticky="ew", **PAD)
        if browse:
            ttk.Button(parent, text="Browse...", command=browse).grid(row=r * 2, column=2, padx=4)
        ttk.Label(parent, text=hint, foreground="#666").grid(
            row=r * 2 + 1, column=1, columnspan=2, sticky="w", padx=8)

    # --------------------------------------------------------------- actions
    def _toggle_auth(self) -> None:
        on = not self.vars["use_ssh_config"].get()
        state = "normal" if on else "disabled"
        self.key_entry.configure(state=state)
        self.key_btn.configure(state=state)

    def _pick_key(self) -> None:
        start = str(Path.home() / ".ssh")
        path = filedialog.askopenfilename(
            parent=self, title="Choose your SSH private key",
            initialdir=start if Path(start).is_dir() else str(Path.home()),
            filetypes=[("SSH keys", "id_* *.pem *.key"), ("All files", "*")])
        if path:
            if path.endswith(".pub"):
                messagebox.showwarning(
                    "Public key chosen",
                    "That is the public half. Pick the file without the .pub suffix.",
                    parent=self)
                return
            self.vars["ssh_key"].set(path)

    def _pick_local(self) -> None:
        path = filedialog.askdirectory(parent=self, title="Choose the local project directory",
                                       initialdir=self.vars["local_root"].get() or str(Path.home()))
        if path:
            self.vars["local_root"].set(path)

    def _collect(self) -> dict:
        conf = dict(self.conf)
        for key, var in self.vars.items():
            value = var.get()
            if key == "log_dirs":
                conf[key] = str(value).split()
            elif key == "port":
                conf[key] = int(value) if str(value).isdigit() else 22
            elif key == "use_ssh_config":
                conf[key] = bool(value)
            elif key == "ssh_key":
                conf[key] = os.path.expanduser(str(value)) if value else ""
            else:
                conf[key] = str(value).strip()
        if not conf.get("transfer_host"):
            conf["transfer_host"] = conf.get("login_host", "")
        return conf

    def _test(self) -> None:
        conf = self._collect()
        if not cfg.is_configured(conf):
            self.test_label.config(text="Fill in the username and login host first.",
                                   foreground="#a33")
            return
        self.test_label.config(text="testing...", foreground="#666")
        self.update_idletasks()
        ok, detail = cfg.test_connection(conf)
        if ok:
            self.test_label.config(text="Connected. Remote host answered: %s" % detail,
                                   foreground="#272")
        else:
            self.test_label.config(
                text="Not connected: %s\nIf you have not authenticated yet this is normal "
                     "-- run `hpcq connect` in a terminal." % detail.splitlines()[0],
                foreground="#a33")

    def _load_json(self) -> None:
        path = filedialog.askopenfilename(parent=self, title="Load configuration",
                                          filetypes=[("JSON", "*.json"), ("All files", "*")])
        if not path:
            return
        try:
            blob = json.loads(Path(path).read_text())
        except (OSError, ValueError) as exc:
            messagebox.showerror("Could not read it", str(exc), parent=self)
            return
        if not isinstance(blob, dict):
            messagebox.showerror("Not a configuration", "Expected a JSON object.", parent=self)
            return
        for key, var in self.vars.items():
            if key not in blob:
                continue
            value = blob[key]
            var.set(" ".join(value) if isinstance(value, list) else value)
        self._toggle_auth()
        self.test_label.config(text="Loaded %s -- review, then Save." % path, foreground="#666")

    def _export_json(self) -> None:
        path = filedialog.asksaveasfilename(parent=self, title="Save configuration",
                                            defaultextension=".json",
                                            initialfile="hpc-queue-monitor.json",
                                            filetypes=[("JSON", "*.json")])
        if not path:
            return
        try:
            Path(path).write_text(json.dumps(self._collect(), indent=2) + "\n")
        except OSError as exc:
            messagebox.showerror("Could not write it", str(exc), parent=self)
            return
        self.test_label.config(text="Wrote %s" % path, foreground="#272")

    def _save(self) -> None:
        conf = self._collect()
        if not cfg.is_configured(conf):
            messagebox.showwarning("Not enough to connect",
                                   "A username and a login host are needed.", parent=self)
            return
        self.result = conf
        cfg.save(conf)
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()


def run_setup(master=None, first_run: bool = False) -> dict | None:
    """Open the dialog. Creates its own root when called standalone."""
    own_root = master is None
    if own_root:
        master = tk.Tk()
        master.withdraw()
        try:
            ttk.Style(master).theme_use("clam")
        except tk.TclError:
            pass
    dialog = SetupDialog(master, cfg.load(), first_run=first_run)
    master.wait_window(dialog)
    if own_root:
        master.destroy()
    return dialog.result


if __name__ == "__main__":
    saved = run_setup(first_run=not cfg.is_configured(cfg.load()))
    print("saved %s" % cfg.config_path() if saved else "cancelled")
