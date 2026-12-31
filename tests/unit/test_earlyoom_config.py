"""Drift guard: earlyoom's written configuration, and the host class it assumes (GH #225, #465).

Sessions here sit at ``oom_score_adj`` 0: since exe.dev's new-generation boot
chain (2026-12-08, #465) they start from a resident ``exe-init guestd``, which
alone keeps -1000. So the kernel's OOM killer and earlyoom can both take a
session, and the service's ``OOMScoreAdjust=-500`` puts it behind every session
process. (Until then they inherited -1000, an ``exe-init`` build bug, #238, and
no killer could pick one.) A dry run on 2026-09-24 showed stock earlyoom taking
libpostal first, the process ``docs/HOST-MEMORY.md`` ranks first to lose, but
postgres fifth. So it is kept, and ``deploy/earlyoom.default`` sets the order
with ``--prefer``/``--avoid`` rather than leaving it to RSS. Re-run at 0 on
2026-12-09 it still takes libpostal first; ``--prefer`` then names the session's
own processes, so the second pick is the heaviest of them, not the user's
session bus.

Five ways the file silently regresses, guarded here:

- a value gains a space, or a regex a backslash. Debian's unit expands
  ``$EARLYOOM_ARGS`` unquoted, so a space splits the value into a stray
  argument (earlyoom 1.7 then exits 13 and nothing runs) and a backslash is
  dropped with no error at all;
- ``--prefer`` stops matching libpostal's comm, which the kernel truncates to 15
  characters (a ``$``-anchored full binary name matches nothing);
- ``--prefer`` stops reaching a session's own processes (``MainThread``,
  ``claude``, ``npm exec socrat``), so a session no longer goes before the
  small daemons;
- ``--avoid`` stops covering the service, postgres or the user manager, or a
  process matches both regexes;
- ``-s 100,100`` goes, so swap added later makes earlyoom wait for it to drain.

Two checks read host state, so they run only on the host and skip elsewhere:

- the running daemon carries this file's arguments. ``apt install`` starts it on
  stock ``-r 3600``, and ``enable --now`` never restarts it, so a unit that
  reads active can be running something else;
- this session's root still sits at 0. Nothing in this repo sets that. If
  exe.dev's chain changes back to -1000, no killer can take a session, the
  service goes instead, and the premise above (and earlyoom's order) is wrong.
"""

import os
import re
import socket
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG = REPO_ROOT / "deploy" / "earlyoom.default"
SERVICE_UNIT = REPO_ROOT / "deploy" / "address-validator.service"
INSTALLED = Path("/etc/default/earlyoom")
HOST = "address-validator"

on_the_host = pytest.mark.skipif(socket.gethostname() != HOST, reason=f"not {HOST}")

# earlyoom's regexes match /proc/<pid>/comm, which the kernel truncates to 15 chars.
COMM_LEN = 15
LIBPOSTAL_COMM = "wof-libpostal-s"  # pelias/libpostal-service's wof-libpostal-server
# A session's own processes, as the kernel names them: node renames its main thread
# (VS Code Server, its extension hosts), and npx runs as `npm exec <pkg>`.
SESSION_COMMS = ("MainThread", "claude", "npm exec socrat")

# Userspace comms on the host, 2026-12-09: every /proc/<pid>/comm with a non-zero
# VmRSS (kernel threads have none), less one-off commands (ruff, sleep, sort, tr)
# and VS Code's versioned `code-<commit>` CLI. sshd and sshd-session left with the
# 2026-12-08 boot chain, which brought a resident exe-init (#465); SocratiCode's
# qdrant, ollama and llama-server left with the local store (#381).
HOST_COMMS = frozenset(
    {
        "(sd-pam)",
        "MainThread",
        "bash",
        "claude",
        "containerd",
        "containerd-shim",
        "cron",
        "dbus-daemon",
        "docker",
        "docker-proxy",
        "dockerd",
        "earlyoom",
        "exe-init",
        "npm exec socrat",
        "polkitd",
        "postgres",
        "sh",
        "systemd",
        "systemd-journal",
        "systemd-logind",
        "systemd-timesyn",
        "tailscaled",
        "uvicorn",
        LIBPOSTAL_COMM,
    }
)

# What a session's root reads since the 2026-12-08 new-gen chain (#465); -1000 was
# the old exe-init build bug (#238).
SESSION_ADJ = 0
# What exe.dev starts a session from: the resident `exe-init guestd` (root, -1000;
# its children do not inherit that). No sshd runs here since 2026-12-08.
SESSION_PARENTS = frozenset({"exe-init"})
# PID 1's own cgroup. exe-init guestd starts outside systemd and sits in it, as does
# anything it spawns, reparented or not; systemd never puts a unit's process there.
INIT_SCOPE = "0::/init.scope"


def _value() -> str:
    text = CONFIG.read_text(encoding="utf-8")
    lines = [ln for ln in text.splitlines() if ln.startswith("EARLYOOM_ARGS=")]
    assert len(lines) == 1, f"{CONFIG.name} must set EARLYOOM_ARGS exactly once, found {len(lines)}"
    m = re.fullmatch(r'EARLYOOM_ARGS="([^"]*)"', lines[0])
    assert m, f"{CONFIG.name}: EARLYOOM_ARGS is not one double-quoted value: {lines[0]!r}"
    return m.group(1)


def _args() -> list[str]:
    # What systemd hands earlyoom: EnvironmentFile= strips the double quotes, and
    # `ExecStart=/usr/bin/earlyoom $EARLYOOM_ARGS` splits the expansion on whitespace.
    return _value().split()


def _flag(name: str) -> str:
    args = _args()
    assert args.count(name) == 1, f"{CONFIG.name} must pass {name} exactly once"
    return args[args.index(name) + 1]


def _service_comm() -> str:
    unit = SERVICE_UNIT.read_text(encoding="utf-8")
    # The wrapper execs `.venv/bin/$0`, and $0 is the first word after its script.
    # An entry point's comm is its own name; `python -m uvicorn` would read "python".
    exec_start = re.search(r"^ExecStart=/bin/sh -c '[^']*' (\S+)", unit, re.MULTILINE)
    assert exec_start, f"{SERVICE_UNIT.name}'s ExecStart= is not the release wrapper"
    return exec_start.group(1)[:COMM_LEN]


def test_every_regex_reaches_earlyoom_as_one_argument() -> None:
    stray = sorted({c for c in _value() if c in "\\'"})
    assert not stray, (
        f"{CONFIG.name} contains {stray}: systemd splits $EARLYOOM_ARGS itself, so a "
        "backslash is dropped (\\. becomes ., matching anything) and quotes are not "
        "the shell's. Keep regexes free of spaces and escapes; a literal is [.]"
    )


# Each flag this file passes takes exactly one value.
FLAGS = frozenset({"-r", "-m", "-s", "--prefer", "--avoid"})
PERCENT_PAIR = re.compile(r"(\d+),(\d+)")


def test_every_argument_is_a_flag_and_its_value() -> None:
    # A space splits a value into a stray token; earlyoom 1.7 then exits 13
    # ("extra argument not understood") and the host has no early killer at all.
    args = _args()
    flags = args[0::2]
    assert len(args) % 2 == 0 and set(flags) <= FLAGS, (
        f"{CONFIG.name} does not read as flag/value pairs over {sorted(FLAGS)}: {args}. "
        "A space inside a value becomes a second argument, and earlyoom refuses to start"
    )
    for name in ("-m", "-s"):
        m = PERCENT_PAIR.fullmatch(_flag(name))
        assert m and int(m.group(2)) <= int(m.group(1)), (
            f"{name} {_flag(name)!r} is not PERCENT,KILL_PERCENT with KILL <= PERCENT"
        )
    for name in ("--prefer", "--avoid"):
        re.compile(_flag(name))


def test_memory_alone_decides() -> None:
    assert _flag("-s") == "100,100", (
        "earlyoom acts only when memory AND swap are both low; without -s 100,100 "
        "a swap added later makes it wait until swap is ~90% used (-s 100 alone "
        "still gates SIGKILL on half of it)"
    )


def test_libpostal_is_preferred() -> None:
    assert re.search(_flag("--prefer"), LIBPOSTAL_COMM), (
        f"--prefer does not match {LIBPOSTAL_COMM!r}. libpostal is what HOST-MEMORY.md "
        "loses first (it restarts on its own up to its #248 start limit). The match is "
        "against the 15-char comm, so never $-anchor a full binary name"
    )


@pytest.mark.parametrize("comm", SESSION_COMMS)
def test_session_processes_are_preferred(comm: str) -> None:
    # At adj 0 (#465) a killer can take a session. Preferring it makes the heaviest
    # session process the second pick after libpostal (dry run 2026-12-09), not the
    # user's 5 MiB session bus, which frees nothing and forces another round.
    assert re.search(_flag("--prefer"), comm), (
        f"--prefer does not match {comm!r}. Sessions sit at oom_score_adj 0 here, so "
        "a session process should go before the host's small daemons; if sessions "
        "are back at -1000, test_sessions_here_sit_at_0 fails too and --prefer "
        "reaches nothing of theirs"
    )


def test_every_preferred_name_runs_here() -> None:
    # A name nothing on the host carries is dead config that reads as an OOM
    # order: qdrant, ollama and llama-server outlived their removal (#381).
    m = re.fullmatch(r"\^\(([^()]*)\)", _flag("--prefer"))
    assert m, f"--prefer {_flag('--prefer')!r} is not one ^(a|b|...) alternation"
    stale = [alt for alt in m.group(1).split("|") if not any(re.match(alt, c) for c in HOST_COMMS)]
    assert not stale, (
        f"--prefer names {stale}, which no process on this host carries: drop them, "
        "or add the comm to HOST_COMMS if it runs here again"
    )


@pytest.mark.parametrize("comm", [_service_comm(), "postgres", "systemd", "(sd-pam)"])
def test_the_service_its_database_and_the_user_manager_are_avoided(comm: str) -> None:
    assert re.search(_flag("--avoid"), comm), (
        f"--avoid does not match {comm!r}. Unavoided, stock ordering puts postgres "
        "fifth (a 503) and the user manager third, and `systemd-run --user` caps need it"
    )


def test_tailscaled_is_avoided() -> None:
    # With libpostal the only preferred name, tailscaled (adj 0) went third, after
    # libpostal and dbus. Its unit is Restart=on-failure, and systemd counts a
    # SIGTERM exit as clean, so earlyoom's SIGTERM would leave DNS and the
    # notifier hop down for ~51 MB (HOST-MEMORY.md, #381 CR 1).
    assert re.search(_flag("--avoid"), "tailscaled"), (
        "--avoid does not match 'tailscaled'. It owns /etc/resolv.conf (MagicDNS) and "
        "carries the notifier hop, and nothing restarts it after a SIGTERM"
    )


def test_no_process_is_both_preferred_and_avoided() -> None:
    prefer, avoid = _flag("--prefer"), _flag("--avoid")
    comms = HOST_COMMS | {_service_comm()}
    both = sorted(c for c in comms if re.search(prefer, c) and re.search(avoid, c))
    assert not both, f"{both} match both --prefer and --avoid; the two ±300s cancel"


def _session_root_adj(proc: Path, pid: int) -> int | None:
    """``oom_score_adj`` of the process exe.dev started ``pid``'s session from.

    Walks the ancestry to the first process whose parent is in
    ``SESSION_PARENTS`` and reads that one, not ``pid`` itself: a leaf can be
    ``choom``'d (HOST-MEMORY.md's capped install is), the session root cannot.
    A session that outlives its parent is reparented to PID 1 with no
    ``exe-init`` left above it (#236, then under sshd); then the root is the
    child of PID 1, if it sits in ``INIT_SCOPE``. ``SESSION_PARENTS`` is checked
    first, so guestd itself (a child of PID 1 in ``INIT_SCOPE``, at -1000) is
    never read as the root. ``None`` when no ancestor is a session: CI, a systemd
    unit, cron.
    """
    while pid > 1:
        status = (proc / str(pid) / "status").read_text()
        ppid = int(re.search(r"^PPid:\s*(\d+)", status, flags=re.MULTILINE).group(1))
        if ppid < 1:
            return None
        if (proc / str(ppid) / "comm").read_text().strip() in SESSION_PARENTS or (
            ppid == 1 and INIT_SCOPE in (proc / str(pid) / "cgroup").read_text().splitlines()
        ):
            return int((proc / str(pid) / "oom_score_adj").read_text())
        pid = ppid
    return None


def _fake_process(
    proc: Path, pid: int, ppid: int, comm: str, adj: int, *, cgroup: str = INIT_SCOPE
) -> None:
    (proc / str(pid)).mkdir(parents=True)
    (proc / str(pid) / "status").write_text(f"Name:\t{comm}\nPPid:\t{ppid}\n")
    (proc / str(pid) / "comm").write_text(f"{comm}\n")
    (proc / str(pid) / "oom_score_adj").write_text(f"{adj}\n")
    (proc / str(pid) / "cgroup").write_text(f"{cgroup}\n")


def test_a_session_under_guestd_reports_its_root(tmp_path: Path) -> None:
    # The chain measured 2026-12-09 (#465): systemd → exe-init guestd (-1000, in
    # init.scope) → bash → VS Code server → claude, all at 0. The root is guestd's
    # child, not guestd, though both sit in init.scope under PID 1.
    _fake_process(tmp_path, 1, 0, "systemd", 0)
    _fake_process(tmp_path, 198, 1, "exe-init", -1000)
    _fake_process(tmp_path, 851, 198, "bash", 0)
    _fake_process(tmp_path, 881, 851, "code-c4453f8ea4", 0)
    _fake_process(tmp_path, 1040, 881, "MainThread", 0)
    _fake_process(tmp_path, 1220, 1040, "claude", 0)
    _fake_process(tmp_path, 1300, 1220, "npm", 500)  # a choom'd leaf
    assert _session_root_adj(tmp_path, 1300) == 0


def test_a_session_reparented_to_pid_1_reports_its_root(tmp_path: Path) -> None:
    # The VS Code server outlives what started it (#236, then sshd): no parent is
    # left in the chain, and the root is PID 1's child in init.scope.
    _fake_process(tmp_path, 1, 0, "systemd", 0)
    _fake_process(tmp_path, 1031, 1, "sh", 0)
    _fake_process(tmp_path, 1035, 1031, "node", 0)
    _fake_process(tmp_path, 1125, 1035, "claude", 0)
    _fake_process(tmp_path, 1200, 1125, "npm", 500)  # a choom'd leaf
    assert _session_root_adj(tmp_path, 1200) == 0


def test_a_session_under_exe_init_as_pid_1_reports_its_root(tmp_path: Path) -> None:
    # exe-init's child is the root wherever the child's cgroup is, and whatever it
    # reads: a -1000 root is reported as such, for the premise test to catch.
    _fake_process(tmp_path, 1, 0, "exe-init", -1000)
    _fake_process(tmp_path, 400, 1, "sh", -1000, cgroup="0::/exe.slice/session.scope")
    _fake_process(tmp_path, 401, 400, "npm", 500)  # a choom'd leaf
    assert _session_root_adj(tmp_path, 401) == -1000


@pytest.mark.parametrize(
    ("comm", "cgroup"),
    [
        # The user manager's cgroup also ends in init.scope; only PID 1's own counts.
        ("systemd", "0::/user.slice/user-1000.slice/user@1000.service/init.scope"),
        ("cron", "0::/system.slice/cron.service"),
    ],
)
def test_no_session_ancestor_is_none(tmp_path: Path, comm: str, cgroup: str) -> None:
    _fake_process(tmp_path, 1, 0, "systemd", 0)
    _fake_process(tmp_path, 300, 1, comm, 100, cgroup=cgroup)
    _fake_process(tmp_path, 301, 300, "python3", 0)
    assert _session_root_adj(tmp_path, 301) is None


@on_the_host
def test_the_running_daemon_has_this_files_arguments() -> None:
    install = f"sudo cp deploy/{CONFIG.name} {INSTALLED} && sudo systemctl restart earlyoom"
    assert INSTALLED.is_file(), (
        f"{INSTALLED} is missing — earlyoom is not installed here: "
        f"sudo apt-get install -y earlyoom && {install}"
    )
    assert INSTALLED.read_text(encoding="utf-8") == CONFIG.read_text(encoding="utf-8"), (
        f"{INSTALLED} differs from deploy/{CONFIG.name}: {install}"
    )
    pid = subprocess.run(
        ["systemctl", "show", "earlyoom", "-p", "MainPID", "--value"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert pid not in ("", "0"), "earlyoom is not running: sudo systemctl restart earlyoom"
    argv = [a.decode() for a in Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[:-1]]
    assert argv[1:] == _args(), (
        f"earlyoom runs {argv[1:]}, not deploy/{CONFIG.name}'s arguments. "
        "`enable --now` never restarts an active unit: sudo systemctl restart earlyoom"
    )


@on_the_host
def test_sessions_here_sit_at_0() -> None:
    adj = _session_root_adj(Path("/proc"), os.getpid())
    if adj is None:
        pytest.skip("not run from an exe.dev session")
    assert adj == SESSION_ADJ, (
        f"this session's root reads oom_score_adj={adj}, not {SESSION_ADJ}. Since "
        "2026-12-08 (#465) sessions start from a resident `exe-init guestd` (root, "
        "-1000) and read 0 themselves; -1000 is the old exe-init build bug (#238) "
        "back. Read `/exe.dev/bin/exe-init --version` and `pgrep -a exe-init` (is "
        "guestd still the session parent?), then revisit docs/HOST-MEMORY.md: at "
        "-1000 no killer can take a session, so the service goes instead, and "
        "earlyoom's --prefer reaches nothing of theirs (upstream init-socraticode "
        "host-memory.md §1, §4)"
    )
