# hpc-queue-monitor

![licence MIT](https://img.shields.io/badge/licence-MIT-blue)
![python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue)
![dependencies none](https://img.shields.io/badge/dependencies-none-brightgreen)
![platform Linux](https://img.shields.io/badge/platform-Linux-lightgrey)
![scheduler Slurm](https://img.shields.io/badge/scheduler-Slurm-orange)

Look at your cluster jobs in a window, and move work to and from the cluster,
without a monitor daemon, a web service, or anything to install.

It does nothing on its own. One `ssh` call when you press **Refresh**, one when
you select a job to read the end of its log. Nothing runs when the window is
closed.

![The queue window: one row per job, coloured by state, with the end of the selected job's log below](docs/screenshot.png)

*Sample data. The selected job is the case this tool exists for: Slurm calls it
`FAILED`, but the log shows it caught `SIGUSR1` at the wall-time cap,
checkpointed and exited 75, so the window reads it as resumable rather than
broken.*

```
./hpcq setup        # fill in your cluster details (terminal or --gui)
./hpcq connect      # authenticate once per session
./hpcq queue        # open the window
```

## Why it exists

`squeue` tells you a job's state, which is not the same as what happened to it.
A job that trapped `SIGUSR1` at the wall-time cap, checkpointed cleanly and
exited 75 is recorded as plain `FAILED`, which reads like a crash. The window
adds a **Reading** column that says *interrupted at walltime -- checkpointed,
resubmit to resume*. `PREEMPTED`, `TIMEOUT` and `OUT_OF_MEMORY` get the same
treatment, so a red row means something.

## Standalone build

```bash
./build_executable.sh          # produces dist/hpc-queue-monitor, ~25 MB, one file
./hpcq install-launcher        # points the desktop icon at it
```

The result needs **nothing** on the machine that runs it: no Python, no tkinter,
no conda, no environment to activate. Copy it to another workstation and it
runs. It carries its own Tk, built against Xft, so it also sidesteps the font
problem described below.

Building needs `mamba` or `conda` once, to make a small build environment
(python, `tk=*=xft_*`, pyinstaller). That environment is only for rebuilds and
can be deleted afterwards. `dist/`, `build/` and `*.spec` are gitignored: the
binary is an artefact, not source.

The binary is Linux x86_64 and links the glibc of the machine that built it, so
it runs on that distribution and newer, not on anything older or on macOS.

## Requirements

For the standalone binary: nothing. For running from source: `bash`, `ssh`,
`rsync`, coreutils, and `python3` with `tkinter`. All of it is
either already on a Linux workstation or part of the Python standard library.
There is nothing to `pip install`, no virtual environment, and no build step.
Clone it and run `./hpcq`.

The queue window needs `tkinter`. If `import tkinter` fails, install your
distribution's package for it (`python3-tk` on Debian and Ubuntu). Everything
except `hpcq queue` works without it.

## Configuration

One JSON file, kept out of the repository so a clone never carries anyone's
account details:

```
$XDG_CONFIG_HOME/hpc-queue-monitor/config.json      # default ~/.config/...
```

Three ways to create it, whichever you prefer:

| | |
|---|---|
| `./hpcq setup` | questions in the terminal, one per setting |
| `./hpcq setup --gui` | a connection form, with Browse buttons for your key and project directory |
| copy `config.example.json` | edit it by hand, then point `HPCQ_CONFIG` at it |

The form also has **Load from JSON** and **Save to JSON**, so a site or a lab can
pass round a prepared file and everyone else just loads it and changes the
username. Any setting can also be overridden for one command through the
environment: `HPCQ_SACCT_WINDOW=now-60days ./hpcq queue`.

### Settings

| Key | Meaning |
|---|---|
| `user`, `login_host` | the account and the host that runs `squeue`/`sbatch`. Required. |
| `transfer_host` | data transfer node, if your site has one. Blank reuses the login host. |
| `port` | SSH port, if not 22. |
| `use_ssh_config` | true lets `~/.ssh/config` supply the key, any jump host and the shared connection. Recommended. |
| `ssh_key` | an explicit identity file, used when `use_ssh_config` is false. |
| `local_root` | the directory on this machine that `push`/`pull` mirror. |
| `remote_root` | where that tree lives on the cluster. |
| `path_map` | exceptions to the 1:1 mirror: `{"local/rel": "/absolute/remote"}`. |
| `log_dirs` | optional fallback: directories to search when Slurm recorded no output path. |
| `lab_group` | the group that owns shared storage. Blank leaves ownership alone. |
| `sacct_window` | how far back to list finished jobs. Default `now-14days`. |

## Commands

```
hpcq setup [--gui]       create or edit the configuration
hpcq config              print the current configuration as JSON
hpcq ssh-setup           write an ~/.ssh/config block: shared connection, key, hosts

hpcq connect             authenticate once; later commands reuse the connection
hpcq disconnect          close the shared connections
hpcq shell               interactive login shell
hpcq run <cmd>...        run one command on the login host
hpcq status              queue and recent jobs, as text

hpcq queue               open the job queue window
hpcq install-launcher [--desktop]
                         add it to the application grid, and optionally the desktop

hpcq push [-y] [--with-traj] [--delete] [path ...]
hpcq pull [-y] [--with-traj] [path ...]
hpcq fix-perms <path>...
```

`push` and `pull` are **dry runs unless you pass `-y`**: they overwrite the
destination silently, which on a pull means your local edits and on a push means
results that exist only on the cluster. With no path they act on the current
directory. Trajectories and checkpoints (`*.nc`, `*.dcd`, `*.xtc`, `*.chk`, ...)
are excluded unless you pass `--with-traj`; `.git/`, `__pycache__/` and friends
always are.

## How it authenticates

Clusters that require two-factor approval, or a passphrase on every key, make one
prompt per TCP connection. `hpcq ssh-setup` writes a `ControlMaster` block, so
`hpcq connect` authenticates once and every later `ssh`, `rsync` and `scp` rides
over that connection for the rest of the day (`ControlPersist 8h`).

The queue window never authenticates. Every call it makes sets `BatchMode=yes`,
so an expired connection makes it report "not connected" rather than firing a
two-factor push at your phone from a window you left open yesterday. Its
**Connect** button opens a terminal, which is where a passphrase prompt belongs.

## Shared storage, group quotas and setgid

On shared filesystems quota is charged per group, not per directory, so a
`Disk quota exceeded` error can appear while the lab allocation is nearly empty:
the files carry your personal group. `rsync -a` causes exactly this, because it
preserves the source's group and permissions.

With `lab_group` set, `push` uses `--no-perms --no-group --chown=:<group>
--chmod=D2770,Fug=rwX,Fo=`: the shared group, group-private, executable bits kept
on scripts. rsync cannot set the setgid bit while `--no-perms` is in effect, so
after a live push `hpcq` runs `chgrp -R` and `find -type d -exec chmod g+s` over
ssh. Setgid is what makes files a *job* writes there later inherit the right
group. `hpcq fix-perms <path>` re-runs just that.

## Fonts

The standalone build has no font problem: it bundles its own Xft-enabled Tk.
This section is about running from source.

If the window looks coarse, the cause is the Tk your Python was built against.
conda-forge ships `tk` in two flavours and the Linux default is `noxft_*`, built
without Xft: it cannot reach fontconfig, so every font request falls back to an
X11 core bitmap face whatever the code asks for. The window prints a note on
stderr when it detects this.

```bash
mamba install -n <env> -c conda-forge "tk=8.6.13=xft_*"     # same version, Xft build
```

Or make a small dedicated environment (`mamba create -n hpcq python=3.12 "tk=*=xft_*"`),
or use a system Python with `python3-tk`. `hpcq queue` probes the interpreters it
can find and uses the first whose Tk renders real fonts; force one with
`HPCQ_PYTHON=/path/to/python`. Size follows `HPCQ_FONT_SIZE` (default 10).

## What it reads

`squeue` for queued and running work, `sacct` for what has finished, merged into
`$XDG_CACHE_HOME/hpc-queue-monitor/jobs.json`. The cache is what you see the
instant the window opens, before any refresh, and it keeps jobs visible after
they age out of the `sacct` window; those are marked `ARCHIVED`. Jobs are picked
up however they were submitted, by hand or in bulk by a script.

Log files come from Slurm itself: `sacct` reports each job's `StdOut` and
`StdErr`. It stores them exactly as the batch script wrote them, patterns
included (`.../slurm-%x.%j.out`), so the window expands `%j`, `%x`, `%u`, `%A`,
`%a` and `%N` the way Slurm would have at submit time, zero-padding widths like
`%8j` and resolving a relative path against the job's `WorkDir`.

`scontrol show job` reports the same paths already expanded, but only while the
controller still remembers the job -- `MinJobAge`, commonly 300 seconds -- so it
is no use for anything you want to look at later. `sacct` covers the whole
accounting window.

`log_dirs` is only a fallback, for jobs submitted before this tool existed or
with no `StdOut` recorded at all; it is searched for `slurm-*.<jobid>.out` and
other names containing the job id. When neither source finds anything, the
window says what Slurm recorded and where it looked, rather than just coming up
empty. An interactive `srun` session legitimately has no log file.

## Licence

MIT. See [LICENSE](LICENSE).

## Scope

Slurm only, and tested against one site (UCI's HPC3). The `sacct` field list and
the log-name patterns are the parts most likely to need adjusting elsewhere; both
are in `queue_monitor.py` near the top. Patches welcome.
