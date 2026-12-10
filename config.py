#!/usr/bin/env python3
"""Configuration for hpc-queue-monitor: load, save, prompt, and expose to shell.

The config is one JSON file, kept outside the repository so a clone never
carries anybody's account details:

    $XDG_CONFIG_HOME/hpc-queue-monitor/config.json   (default ~/.config/...)

Nothing here imports anything outside the Python standard library.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

APP = "hpc-queue-monitor"

DEFAULTS: dict = {
    # who and where
    "user": "",
    "login_host": "",            # submit host: squeue/sacct/sbatch
    "transfer_host": "",         # data transfer host; falls back to login_host
    "port": 22,
    # authentication
    "use_ssh_config": True,      # let ~/.ssh/config decide key, jump host, multiplexing
    "ssh_key": "",               # explicit identity file, used when the above is off
    "login_alias": "",           # optional ~/.ssh/config Host alias for the login host
    "transfer_alias": "",
    # paths
    "local_root": "",            # local tree that is mirrored
    "remote_root": "",           # where it lands on the cluster
    "path_map": {},              # {"local/rel/path": "/absolute/remote/path"}
    "log_dirs": [],              # fallback only; sacct StdOut/StdErr comes first
    # behaviour
    "lab_group": "",             # group that owns shared storage; "" to leave alone
    "sacct_window": "now-14days",
    "rsync_extra": "",
    "scheduler": "slurm",
    # Optional: absolute path to the python that runs the window. Useful when
    # the desktop launcher starts with a PATH that has no suitable interpreter.
    "python": "",
}

FIELDS = [
    ("user", "Cluster username", "your account name on the cluster"),
    ("login_host", "Login / submit host", "where squeue and sbatch run"),
    ("transfer_host", "Transfer host", "data transfer node; blank to reuse the login host"),
    ("port", "SSH port", "22 unless your site says otherwise"),
    ("use_ssh_config", "Use ~/.ssh/config", "yes lets ssh pick the key, jump host and shared connection"),
    ("ssh_key", "SSH key file", "only used when the answer above is no"),
    ("local_root", "Local project directory", "the tree on this machine to push from"),
    ("remote_root", "Remote directory", "where that tree is mirrored on the cluster"),
    ("log_dirs", "Log directory fallback",
     "optional, space separated; only searched when Slurm recorded no output path"),
    ("lab_group", "Shared storage group", "unix group billed for lab storage; blank to skip"),
    ("sacct_window", "Finished-job window", "how far back to look for completed jobs"),
    ("python", "Python for the window",
     "optional; leave blank to search automatically, set it if the desktop icon does nothing"),
]


def config_path(override: str | None = None) -> Path:
    if override:
        return Path(override).expanduser()
    if os.environ.get("HPCQ_CONFIG"):
        return Path(os.environ["HPCQ_CONFIG"]).expanduser()
    base = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
    return Path(base) / APP / "config.json"


def cache_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache")
    return Path(base) / APP / "jobs.json"


def load(override: str | None = None) -> dict:
    """Defaults, overlaid with the file, overlaid with HPCQ_* environment."""
    conf = dict(DEFAULTS)
    conf["path_map"] = {}
    conf["log_dirs"] = []
    path = config_path(override)
    if path.is_file():
        try:
            stored = json.loads(path.read_text())
            if isinstance(stored, dict):
                conf.update({k: v for k, v in stored.items() if k in DEFAULTS})
        except (OSError, ValueError) as exc:
            print("warning: could not read %s (%s); using defaults" % (path, exc),
                  file=sys.stderr)
    for key in DEFAULTS:
        env = os.environ.get("HPCQ_" + key.upper())
        if env is None:
            continue
        if key == "log_dirs":
            conf[key] = env.split()
        elif key == "port":
            conf[key] = int(env) if env.isdigit() else conf[key]
        elif key == "use_ssh_config":
            conf[key] = env.strip().lower() in ("1", "true", "yes", "on")
        else:
            conf[key] = env
    if isinstance(conf.get("log_dirs"), str):
        conf["log_dirs"] = conf["log_dirs"].split()
    if not conf.get("transfer_host"):
        conf["transfer_host"] = conf.get("login_host", "")
    return conf


def save(conf: dict, override: str | None = None) -> Path:
    path = config_path(override)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = {k: conf.get(k, v) for k, v in DEFAULTS.items()}
    path.write_text(json.dumps(clean, indent=2) + "\n")
    try:
        path.chmod(0o600)          # hostnames and account names are nobody's business
    except OSError:
        pass
    return path


def is_configured(conf: dict) -> bool:
    return bool(conf.get("user") and conf.get("login_host"))


def ssh_args(conf: dict, role: str = "login", batch: bool = True) -> list[str]:
    """Build the ssh command prefix for the login or transfer host."""
    alias = conf.get("%s_alias" % role) or ""
    host = conf.get("%s_host" % role) or conf.get("login_host") or ""
    cmd = ["ssh"]
    if batch:
        cmd += ["-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    if not conf.get("use_ssh_config", True):
        key = str(conf.get("ssh_key") or "").strip()
        if key:
            cmd += ["-i", os.path.expanduser(key), "-o", "IdentitiesOnly=yes"]
    port = conf.get("port") or 22
    if int(port) != 22:
        cmd += ["-p", str(port)]
    if alias:
        cmd.append(alias)
    else:
        cmd.append("%s@%s" % (conf.get("user", ""), host) if conf.get("user") else host)
    return cmd


def target(conf: dict, role: str = "login") -> str:
    """Just the host part, for rsync and ssh -O check."""
    alias = conf.get("%s_alias" % role) or ""
    if alias:
        return alias
    host = conf.get("%s_host" % role) or conf.get("login_host") or ""
    return "%s@%s" % (conf["user"], host) if conf.get("user") else host


def test_connection(conf: dict, role: str = "login", timeout: int = 15) -> tuple[bool, str]:
    """One batch-mode ssh. Never prompts, so it cannot hang on a password."""
    cmd = ssh_args(conf, role) + ["echo ok; hostname"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return False, "timed out after %ss" % timeout
    except OSError as exc:
        return False, str(exc)
    if proc.returncode == 0:
        return True, (proc.stdout.strip().splitlines() or ["ok"])[-1]
    return False, (proc.stderr.strip() or "ssh exited %d" % proc.returncode)


# --------------------------------------------------------------- shell export
def as_shell(conf: dict) -> str:
    """Emit the config for `eval` in the bash front end."""
    out = []
    simple = ("user", "login_host", "transfer_host", "remote_root", "local_root",
              "lab_group", "sacct_window", "rsync_extra", "port", "ssh_key")
    for key in simple:
        out.append("HPCQ_%s=%s" % (key.upper(), shlex.quote(str(conf.get(key, "")))))
    out.append("HPCQ_USE_SSH_CONFIG=%s" % ("1" if conf.get("use_ssh_config", True) else "0"))
    out.append("HPCQ_LOG_DIRS=%s" % shlex.quote(" ".join(conf.get("log_dirs") or [])))
    out.append("HPCQ_LOGIN_TARGET=%s" % shlex.quote(target(conf, "login")))
    out.append("HPCQ_XFER_TARGET=%s" % shlex.quote(target(conf, "transfer")))
    out.append("HPCQ_SSH=(%s)" % " ".join(shlex.quote(a) for a in ssh_args(conf, "login", batch=False)))
    out.append("HPCQ_XFER_SSH=(%s)" % " ".join(shlex.quote(a) for a in ssh_args(conf, "transfer", batch=False)))
    pairs = ["%s=%s" % (k, v) for k, v in (conf.get("path_map") or {}).items()]
    out.append("HPCQ_PATH_MAP=(%s)" % " ".join(shlex.quote(p) for p in pairs))
    out.append("HPCQ_CONFIG_FILE=%s" % shlex.quote(str(config_path())))
    return "\n".join(out)


# ------------------------------------------------------------ terminal set-up
def _ask(prompt: str, hint: str, current) -> str:
    shown = current if not isinstance(current, list) else " ".join(current)
    if isinstance(current, bool):
        shown = "yes" if current else "no"
    suffix = " [%s]" % shown if shown != "" else ""
    print("\n  %s" % hint)
    try:
        answer = input("%s%s: " % (prompt, suffix)).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        raise SystemExit("setup cancelled")
    return answer if answer else str(shown)


def interactive_setup(override: str | None = None) -> int:
    conf = load(override)
    print("hpc-queue-monitor setup")
    print("Press enter to keep the value in brackets.")
    for key, label, hint in FIELDS:
        answer = _ask(label, hint, conf.get(key, DEFAULTS[key]))
        if key == "log_dirs":
            conf[key] = answer.split()
        elif key == "port":
            conf[key] = int(answer) if str(answer).isdigit() else 22
        elif key == "use_ssh_config":
            conf[key] = str(answer).strip().lower() in ("1", "true", "yes", "y", "on")
        elif key == "ssh_key":
            conf[key] = os.path.expanduser(answer) if answer else ""
        else:
            conf[key] = answer
    if not conf.get("transfer_host"):
        conf["transfer_host"] = conf["login_host"]
    path = save(conf, override)
    print("\nwrote %s" % path)
    ok, detail = test_connection(conf)
    print("connection test: %s (%s)" % ("ok" if ok else "not connected", detail))
    if not ok:
        print("That is expected if you have not authenticated yet: run `hpcq connect`.")
    return 0


def main(argv: list[str]) -> int:
    override = None
    if "--config" in argv:
        override = argv[argv.index("--config") + 1]
        argv = [a for i, a in enumerate(argv)
                if i not in (argv.index("--config"), argv.index("--config") + 1)]
    conf = load(override)
    if "--shell" in argv:
        print(as_shell(conf))
    elif "--setup" in argv:
        return interactive_setup(override)
    elif "--get" in argv:
        key = argv[argv.index("--get") + 1]
        value = conf.get(key, "")
        print(" ".join(value) if isinstance(value, list) else value)
    elif "--path" in argv:
        print(config_path(override))
    elif "--configured" in argv:
        return 0 if is_configured(conf) else 1
    elif "--test" in argv:
        ok, detail = test_connection(conf)
        print(detail)
        return 0 if ok else 1
    else:
        print(json.dumps(conf, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
