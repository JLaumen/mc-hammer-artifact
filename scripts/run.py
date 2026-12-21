#!/usr/bin/env python3
"""Runs the evaluation and compares it with the paper's results.

  smoketest   a few inputs of each experiment (minutes)
  medium      a representative subset of the paper's inputs (hours)
  full        every input of the paper (days on 8 cores)

The experiments:

  hwmcc   rIC3 on the circuits of HWMCC'25, its answers checked by mc-hammer (CLI and tactic), Certifaiger,
          and Caketaiger
  rers    mc-hammer against nuXmv on the RERS 2019 programs
  wbs     mc-hammer against nuXmv on the AIR6110 wheel brake system

The results go to mc-hammer-results/<mode>/ in the directory mounted at /host; read summary.md first. A medium or full
run continues where an earlier one stopped; a smoketest starts afresh."""

import argparse
import csv
import datetime
import hashlib
import itertools
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from tqdm import tqdm

import analyze

ROOT = Path(__file__).resolve().parent.parent
MC_HAMMER = ROOT / "mc-hammer"
BIN = MC_HAMMER / ".lake/build/bin"
BENCH = ROOT / "benchmarks"
CHECKERS = Path("/opt/checkers")
NUXMV = Path("/opt/nuxmv/usr/local/bin/nuXmv")
CGROUP = Path("/sys/fs/cgroup")
HOST = Path("/host")
SCRATCH = Path("/var/tmp/mc-hammer")  # on disk: files on a tmpfs would count towards the runs' memory
GiB = 2**30
EXPERIMENTS = ["hwmcc", "rers", "wbs"]
NO_CGROUPS = """The container cannot limit and measure the runs. Start it with one of these options:
  Podman:              --security-opt unmask=/sys/fs/cgroup
  Docker 28 or later:  --security-opt writable-cgroups=true
  older Docker:        --privileged
The host needs cgroup v2 and Linux 5.19 or later."""

# Runs in the cgroup of the run: reports the exit code and wall time of the command under `timeout`, then kills what is
# left in the cgroup (nuXmv's engines have sessions of their own, and would run on into the next runs).
SCOPE = r"""cg=$1 limit=$2; shift 2
echo $$ > "$cg/cgroup.procs" && ulimit -s unlimited || exit 125
t0=$EPOCHREALTIME; timeout -k 5 "$limit" "$@"; echo "scope rc=$? wall=$t0-$EPOCHREALTIME" >&2
echo 1 > "$cg/cgroup.kill"
"""
_runs = itertools.count()
_active: set[Path] = set()
_lock = threading.Lock()
_stop = threading.Event()


## Runs

def scoped(cmd: list[str], job, env: dict | None = None) -> dict:
    """Run `cmd` in a cgroup of its own on `job.cpus`: outcome (ok, timeout, oom, error), exit code, wall and CPU
    seconds (`time_s`, `cpu_s`), peak MB (`memory_mb`), processes killed for memory (`oom_kills`), output."""
    cg = CGROUP / f"run-{os.getpid()}-{next(_runs)}"
    cg.mkdir()
    with _lock:
        _active.add(cg)
        if _stop.is_set():  # interrupted: no new runs
            _active.discard(cg)
            cg.rmdir()
            raise KeyboardInterrupt
    try:
        (cg / "memory.max").write_text(f"{job.memory}\n")
        if (cg / "memory.swap.max").exists():
            (cg / "memory.swap.max").write_text("0\n")
        cmd = ["taskset", "-c", ",".join(map(str, job.cpus)), *cmd]
        started = time.monotonic()
        # In a session of its own, Ctrl-C reaches only this script, which ends the runs through their cgroups.
        proc = subprocess.run(["bash", "-c", SCOPE, "scope", str(cg), str(job.timeout), *cmd], cwd=MC_HAMMER,
                              env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                              text=True, errors="replace", start_new_session=True)
        wall, rc = time.monotonic() - started, proc.returncode
        cpu = int(re.search(r"^usage_usec (\d+)", (cg / "cpu.stat").read_text(), re.M).group(1))
        peak = int((cg / "memory.peak").read_text())
        oom = int(re.search(r"^oom_kill (\d+)", (cg / "memory.events").read_text(), re.M).group(1))
    finally:
        with _lock:
            _active.discard(cg)
        remove(cg)
    if info := re.search(r"scope rc=(\d+) wall=(\d+)[.,](\d+)-(\d+)[.,](\d+)", proc.stdout):
        rc, s0, u0, s1, u1 = map(int, info.groups())
        wall = s1 - s0 + (u1 - u0) / 1e6
    # 137 is also a process the kernel killed for memory; an engine killed for memory while the run still answers
    # (exit 0, or mc-hammer's 10 for false) is no failure. No report: the run could not start, or the kernel killed
    # the reporting script for memory.
    outcome = ("error" if not info and not oom else "timeout" if rc == 124 or rc == 137 and wall >= job.timeout
               else "oom" if oom and rc not in (0, 10) else "ok")
    return {"rc": rc, "outcome": outcome, "time_s": round(wall, 3), "cpu_s": round(cpu / 1e6, 3),
            "memory_mb": peak // 2**20, "oom_kills": oom, "out": proc.stdout}


def remove(cg: Path) -> None:
    """Kill what is left in the cgroup `cg` and remove it once it is empty."""
    try:
        (cg / "cgroup.kill").write_text("1\n")
    except OSError:
        pass
    for _ in range(200):
        try:
            cg.rmdir()
            return
        except OSError:
            time.sleep(0.05)
    tqdm.write(f"warning: could not remove {cg}")


def result(r: dict, verdict: str, undecided: str) -> dict:
    """The fields of a scoped run `r` with the tool's verdict (empty if none): `status` is `DECIDED`, `OOM`,
    `TIMEOUT`, or else `undecided`; `reason` the end of the output of an undecided run."""
    lines = [l for l in r["out"].strip().splitlines() if not l.startswith("scope rc=")]
    why = [l for l in lines if l.startswith("portfolio:")] or lines[-3:]
    status = "DECIDED" if verdict else r["outcome"].upper() if r["outcome"] in ("oom", "timeout") else undecided
    return {"verdict": verdict, "status": status, "time_s": r["time_s"], "cpu_s": r["cpu_s"],
            "memory_mb": r["memory_mb"], "oom_kills": r["oom_kills"], "rc": r["rc"],
            "reason": "" if verdict else " | ".join(why)[-300:]}


def run_mchammer(path: Path, job, each: bool = False, env: dict | None = None) -> dict:
    """mc-hammer on `path` (with `each`: `--each`, its verdict that of the program once every specification is
    decided); undecided: `UNKNOWN` (rIC3 gave no answer), `REJECTED` (its answer failed a check: exit 1 after it
    answered), or `ERROR`. `specs`: index → verdict, seconds since the start, engine (empty), as decided."""
    r = scoped([str(BIN / "mc-hammer"), *["--each"] * each, str(path)], job, env)
    out = r["out"]
    verdict = {0: "true", 10: "false"}.get(r["rc"], "") if r["outcome"] == "ok" else ""
    undecided = ("UNKNOWN" if "did not establish" in out else "REJECTED" if r["rc"] == 1 and "mc-hammer rIC3:" in out
                 else "ERROR")
    # `--each` checks the specifications in order: the time of each is the program's load and the ones before it.
    specs, i, at = {}, None, 0.0
    for line in out.splitlines():
        if m := re.match(r"checking \S+ (\d+)", line):
            i = int(m.group(1))
        elif m := re.match(r"mc-hammer (load program|specification): (\d+) ms$", line):
            at += int(m.group(2)) / 1000
            if i in specs:
                specs[i] = (specs[i][0], round(at, 3), "")
        elif line.startswith(("verified: ", "verified counterexample: ")) and i is not None:
            specs[i] = ("false" if "counterexample" in line.split(":")[0] else "true", "", "")
    ric3 = re.findall(r"^mc[-_]hammer rIC3: ([\d.]+) ms$", out, re.M)
    return result(r, verdict, undecided) | {"ric3_s": round(sum(map(float, ric3)) / 1000, 3) if ric3 else "",
                                            "specs": specs, "out": out}


def run_nuxmv(path: Path, job, each: bool = False) -> dict:
    """The nuXmv portfolio on `path` (with `each`: `--each`, deciding every specification); undecided: `UNKNOWN`
    (every engine ended without a verdict), or `ERROR`. `specs` as in `run_mchammer`, with the deciding engine."""
    portfolio = Path(__file__).with_name("nuxmv_portfolio.py")
    r = scoped([sys.executable, str(portfolio), *["--each"] * each, str(NUXMV), str(path)], job, job.nuxmv_env)
    # An engine killed for memory does not stop the others: the winner's verdict counts.
    won = re.search(r"^portfolio: winner=(\S+) verdict=(true|false)", r["out"], re.M)
    gave_up = "portfolio: no verdict" in r["out"] and "killed by signal" not in r["out"]
    specs = {int(i): (v, float(t), e) for i, v, e, t in
             re.findall(r"^portfolio: spec (\d+) (true|false) (\S+) ([\d.]+)$", r["out"], re.M)}
    return result(r, won.group(2) if won else "", "UNKNOWN" if gave_up else "ERROR") | {
        "engine": won.group(1) if won else "", "specs": specs, "out": r["out"]}


## HWMCC'25: rIC3 once per model, its answer checked by four tools

HWMCC_SETS = ["hwmcc25-benchmarks-bitlevel-safety", "hwmcc25-benchmarks-bitlevel-live"]
CHECKS = ["cli", "tactic", "caketaiger", "certifaiger"]
CHECKER_FILES = ["caketaiger.sh", "certifaiger.sh", "check_sat", "aigsim", "caketaiger", "certifaiger", "cadical",
                 "cake_lrup"]
HWMCC_HEAD = (["model", "ric3_verdict", "status", "time_s", "ric3_s", "cpu_s", "memory_mb", "oom_kills", "rc",
               "reason"] + [f"{tool}_{m}" for tool in CHECKS for m in ("s", "mb", "status")])
LEAN = "import MCHammer.ModelCheck\nopen MCHammer\n{goal}\n"


def check_status(r: dict, ok: bool) -> str:
    return ("DECIDED" if ok else r["outcome"].upper() if r["outcome"] in ("oom", "timeout")
            else "REJECTED" if "check failed" in r["out"] else "ERROR")


def hwmcc(model: str, job) -> tuple[dict, list[str]]:
    """The CLI runs first with rIC3 replaced by `ric3_replay.py`, which runs the real rIC3 and records its model,
    answer, and time; whatever the CLI does after that, the record decides. Each check then runs on the recorded
    answer: the CLI again (`cli`), the tactic (`tactic`: `mc_hammer` in a Lean file, less the same file with only the
    imports), and for certificates Caketaiger's and Certifaiger's scripts as in Caketaiger's artifact, for
    counterexamples Certifaiger's `check_sat` (Caketaiger has no trace checker). Returns the row and the outputs."""
    scratch = Path(tempfile.mkdtemp(dir=SCRATCH, prefix="hwmcc-"))
    logs = []

    def note(label: str, r: dict) -> dict:
        logs.append(f"==== {label}: {r.get('status', r.get('outcome'))}, {r['time_s']} s, {r['memory_mb']} MB\n"
                    + r["out"])
        return r

    def checked(tool: str, r: dict, status: str) -> dict:
        note(tool, r)
        return {f"{tool}_s": r["time_s"], f"{tool}_mb": r["memory_mb"], f"{tool}_status": status}

    try:
        record = scratch / "record"
        env = os.environ | {"MC_HAMMER_RIC3": str(Path(__file__).with_name("ric3_replay.py")),
                            "RIC3_RECORD": str(record), "RIC3_REAL": str(BIN / "ric3"), "TMPDIR": str(scratch)}
        row = note("mc-hammer with rIC3", run_mchammer(BENCH / model, job, env=env))
        row = row | {"model": model, "ric3_verdict": "", "ric3_s": ""}
        if not (record / "done").exists():
            return row, logs
        row["ric3_s"] = float((record / "ric3_s").read_text())
        lines = [l.strip() for l in (record / "stdout").read_text(errors="replace").splitlines() if l.strip()]
        verdict = {"UNSAT": "unsat", "SAT": "sat"}.get(lines[-1], "unknown") if (
            (record / "done").read_text() == "0" and lines) else ""
        row["ric3_verdict"] = verdict
        if verdict not in ("unsat", "sat"):
            return row, logs
        cli = run_mchammer(BENCH / model, job, env=env)
        row |= checked("cli", cli, cli["status"])
        goal = ("c.IsSafe ∧ c.IsLive" if verdict == "unsat" else "c.IsUnsafe" if model.startswith(HWMCC_SETS[0])
                else "c.IsNotLive")
        lean = scratch / "Check.lean"
        lean.write_text(LEAN.format(goal=""), encoding="utf-8")
        base = scoped(["lake", "lean", str(lean)], job, env)
        lean.write_text(LEAN.format(goal=f'def c : Aiger.Circuit := by\n  load_aiger "{BENCH / model}"\n\n'
                                         f'theorem t : {goal} := by\n  mc_hammer'), encoding="utf-8")
        t = scoped(["lake", "lean", str(lean)], job, env)
        t["time_s"] = round(max(t["time_s"] - base["time_s"], 0), 3)
        row |= checked("tactic", t, check_status(t, t["rc"] == 0))
        cert = "Certificate check passed"
        checks = ([("caketaiger", "caketaiger.sh", cert), ("certifaiger", "certifaiger.sh", cert)]
                  if verdict == "unsat" else [("certifaiger", "check_sat", "Trace simulation passed")])
        for tool, script, passed in checks:
            c = scoped([str(CHECKERS / script), str(record / "model.aag"), str(record / "result.aag")], job, env)
            row |= checked(tool, c, check_status(c, c["rc"] == 0 and passed in c["out"]))
        return row, logs
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


## SMV programs: mc-hammer against the nuXmv portfolio

TOOLS = ["mc-hammer", "nuxmv"]
SMV_TIMES = [f"{tool}_{m}" for m in ("time_s", "memory_mb") for tool in TOOLS]
DETAILS = ["tool", "recorded", "verdict", "status", "time_s", "cpu_s", "memory_mb", "oom_kills", "rc", "ric3_s",
           "engine", "reason"]
PROPERTIES = ["property", "tool", "recorded", "verdict", "decided_at_s", "engine"]


def rers_properties(path: Path) -> list[tuple[str, str]]:
    """The program's properties in order: name and the verdict on the comment line before it."""
    lines = path.read_text(errors="replace").splitlines()
    found = []
    for i, line in enumerate(lines):
        if m := re.match(r"\s*LTLSPEC\s+NAME\s+(\w+)", line):
            v = re.match(r"\s*--\s*(true|false)\s*$", lines[i - 1]) if i else None
            found.append((m.group(1), v.group(1) if v else ""))
    return found


def smv(name: str, path: Path, job, key: str, each: bool) -> tuple[dict, list[str], list[str]]:
    """Both tools on one program, with `each` deciding every specification in one run: the rows of `results.csv`,
    `details.csv`, and `properties.csv`, the disagreements, and the outputs."""
    properties = rers_properties(path) if each else []
    known = [v for _, v in properties]
    recorded = "" if not known or "" in known else "false" if "false" in known else "true"
    row, verdicts, found = {key: name}, set(), {}
    details, props, notes, logs = [], [], [], []
    for tool, run in [("mc-hammer", run_mchammer)] + [("nuxmv", run_nuxmv)] * (job.nuxmv_env is not None):
        d = {key: name, "tool": tool, "recorded": recorded} | run(path, job, each)
        logs.append(f"==== {tool}: {d['status']}, {d['time_s']} s, {d['memory_mb']} MB\n{d['out']}")
        decided = d["status"] == "DECIDED"
        row |= {f"{tool}_time_s": d["time_s"] if decided else d["status"],
                f"{tool}_memory_mb": d["memory_mb"] if decided else d["status"]}
        if decided and recorded and d["verdict"] != recorded:
            notes.append(f"{name} {tool} {d['verdict']}, recorded {recorded}")
        verdicts |= {d["verdict"]} - {""}
        details.append(d)
        if each:
            row[f"{tool}_decided"] = len(d["specs"])
            for i, (prop, expected) in enumerate(properties):
                v, at, engine = d["specs"].get(i, ("", "", ""))
                found.setdefault(prop, set()).update({v} - {""})
                props.append({key: name, "property": prop, "tool": tool, "recorded": expected,
                              "verdict": v, "decided_at_s": at, "engine": engine})
                if v and expected and v != expected:
                    notes.append(f"{name} {prop} {tool} {v}, recorded {expected}")
    row["verdict"] = "DISAGREE" if len(verdicts) > 1 else "".join(verdicts)
    if each:
        row["properties"] = len(properties)
    split = [name] * (len(verdicts) > 1) + [f"{name} {q}" for q, vs in found.items() if len(vs) > 1]
    notes += [f"{what} between the tools" for what in split]
    return {"results": [row], "details": details, "properties": props}, notes, logs


## The experiments

SMOKETEST = {
    "hwmcc": ["hwmcc25-benchmarks-bitlevel-safety/bitlevel/safety/2019/wolf/2019C/qspiflash_dualflexpress_divfive-p162.aig",
              "hwmcc25-benchmarks-bitlevel-safety/bitlevel/safety/2025/ntu/sat/microban/microban_149.aig",
              "hwmcc25-benchmarks-bitlevel-live/bitlevel/live/2017/culock.aig",
              "hwmcc25-benchmarks-bitlevel-live/bitlevel/live/2017/6s307j00.aig"],
    "rers": ["m22"],
    "wbs": r"arch1/model/[A-Z]",  # the components of the first architecture
}
EVERY = {"hwmcc": 4, "rers": 3, "wbs": 4}  # medium: every n-th input


def medium(e: str) -> list[str]:
    """The inputs of a medium run: every n-th in the order of the time that all tools took in the paper, among those
    on which no tool ran out of time or memory there; for HWMCC'25, of each kind of answer (unsafe, not live, safe,
    live)."""
    kinds: dict[tuple, dict[str, float]] = {}
    paper = analyze.load(analyze.PAPER, e)
    if e == "hwmcc":
        for r in paper["results"]:
            statuses = {r["status"], *(r[f"{tool}_status"] for tool in CHECKS)}
            if r["ric3_verdict"] in ("sat", "unsat") and not statuses & set(analyze.LIMITS):
                kinds.setdefault((analyze.kind(r), r["ric3_verdict"]), {})[r["model"]] = analyze.total(
                    r[k] for k in ["time_s", *(f"{tool}_s" for tool in CHECKS)])
    else:
        key = analyze.KEYS[e]
        limited = {r[key] for r in paper["details"] if r["status"] in analyze.LIMITS}
        times = kinds[()] = {r[key]: 0 for r in paper["details"] if r[key] not in limited}
        for r in paper["details"]:
            if r[key] in times:
                times[r[key]] += float(r["time_s"])
    n = EVERY[e]
    return [name for times in kinds.values() for name in sorted(times, key=lambda x: (times[x], x))[n // 2::n]]


def inputs(e: str, mode: str) -> dict[str, tuple]:
    """The inputs of the experiment in this mode: name → what its run takes."""
    if e == "hwmcc":
        found = {str(f.relative_to(BENCH)): f for s in HWMCC_SETS for f in (BENCH / s).rglob("*.aig")}
    elif e == "rers":
        found = {f.stem: f for f in (BENCH / "rers").glob("*.nusmv")}
    else:
        found = {str(f.relative_to(BENCH / "wbs")): f for f in (BENCH / "wbs").rglob("*.smv") if f.is_file()}
    chosen = found if mode == "full" else medium(e) if mode == "medium" else SMOKETEST[e]
    if isinstance(chosen, str):
        chosen = [name for name in found if re.match(chosen, name)]
    if not chosen or set(chosen) - set(found):
        sys.exit(f"inputs of {e} are missing below {BENCH}")
    return {name: found[name] for name in sorted(chosen)}


EACH = ["properties"] + [f"{tool}_decided" for tool in TOOLS]
FILES = {  # per experiment, its CSV files and their columns; `results` is written last
    "hwmcc": {"results": HWMCC_HEAD},
    "rers": {"details": ["program"] + DETAILS, "properties": ["program"] + PROPERTIES,
             "results": ["program", "verdict"] + EACH + SMV_TIMES},
    "wbs": {"details": ["file"] + DETAILS, "results": ["file", "verdict"] + SMV_TIMES},
}


def experiment(e: str, name: str, path: Path, job) -> tuple[dict, list[str], list[str]]:
    """Run one input: its rows per CSV file, the disagreements between verdicts, and the outputs."""
    if e == "hwmcc":
        row, logs = hwmcc(name, job)
        return {"results": [row]}, [], logs
    return smv(name, path, job, analyze.KEYS[e], each=e == "rers")


## Configuration

def size(text: str) -> int:
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([KMGT]?)i?B?", text.strip(), re.I)
    if not m:
        raise argparse.ArgumentTypeError(f"not a size: {text} (write 32G or 512M)")
    return int(float(m.group(1)) * {"": 1, "K": 2**10, "M": 2**20, "G": 2**30, "T": 2**40}[m.group(2).upper()])


def physical_cores() -> list[list[int]]:
    """The machine's physical cores as their hardware threads, those sharing a last-level cache adjacent."""
    cores: dict[tuple, list[int]] = {}
    for cpu in sorted(os.sched_getaffinity(0)):
        sys_cpu = Path(f"/sys/devices/system/cpu/cpu{cpu}")
        key = []
        for part in ("topology/physical_package_id", "cache/index3/id", "topology/core_id"):
            try:
                key.append(int((sys_cpu / part).read_text()))
            except (OSError, ValueError):
                key.append(cpu)
        cores.setdefault(tuple(key), []).append(cpu)
    return [cores[k] for k in sorted(cores)]


def command(cmd: list[str], env: dict | None = None) -> str:
    try:
        return subprocess.run(cmd, cwd=MC_HAMMER, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, stdin=subprocess.DEVNULL).stdout.strip()
    except OSError as error:
        return f"unavailable ({error})"


def configure(args) -> dict:
    """The resources per run and the jobs: given, or derived from the machine (at most 8 physical cores and 32 GiB
    per run, as many jobs as the cores, 90% of the memory, and the CPU quota allow)."""
    total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    quota = len(os.sched_getaffinity(0))
    # The container's limits bound all jobs together.
    if (limit := (CGROUP / "memory.max").read_text().strip()) != "max":
        total = min(total, int(limit))
    if (CGROUP / "cpu.max").exists() and (cpu := (CGROUP / "cpu.max").read_text().split())[0] != "max":
        quota = min(quota, int(cpu[0]) / int(cpu[1]))
    cores = physical_cores()
    per = args.cores or min(8, len(cores))
    if per > len(cores):
        sys.exit(f"--cores {per}: the machine has {len(cores)} physical cores")
    threads = len(sum(cores[:per], []))
    budget = int(0.9 * total)
    memory = args.memory or min(32 * GiB, budget // (args.jobs or 1)) // 2**20 * 2**20
    jobs = args.jobs or max(1, min(len(cores) // per, budget // memory, int(quota) // threads))
    if jobs * per > len(cores):
        sys.exit(f"--jobs {jobs} of --cores {per}: the machine has {len(cores)} physical cores")
    if jobs * memory > total:
        sys.exit(f"--jobs {jobs} of --memory {memory / GiB:.1f}G: the container has {total / GiB:.1f} GiB")
    return {"cores": per, "threads": threads, "memory": memory, "timeout": args.timeout, "jobs": jobs,
            "groups": [sum(cores[i * per:(i + 1) * per], []) for i in range(jobs)],
            "machine": {"cpu": (re.search(r"^model name\s*: (.*)$", Path("/proc/cpuinfo").read_text(), re.M)
                                or re.match("(.*)", platform.machine())).group(1),
                        "architecture": platform.machine(), "kernel": platform.release(),
                        "physical cores": len(cores), "hardware threads": len(sum(cores, [])),
                        "memory GiB": round(total / GiB, 1), "cpu quota": quota}}


def nuxmv_env() -> tuple[dict | None, str]:
    """The environment for nuXmv and its version, or None and why it is missing."""
    if not NUXMV.exists():
        return None, "not installed (x86_64 only: the amd64 image has it)"
    # nuXmv's bundled libc clashes with the system's libstdc++: link only the libraries the system lacks.
    libs = Path(tempfile.mkdtemp(dir=SCRATCH, prefix="nuxmv-"))
    bundled = NUXMV.resolve().parent.parent / "lib/x86_64-linux-gnu"
    for lib in ("libnuxmv.so", "libedit.so.2", "libbsd.so.0", "libmd.so.0", "libstdc++.so.6", "libgcc_s.so.1"):
        if (bundled / lib).exists():
            (libs / lib).symlink_to(bundled / lib)
    env = os.environ | {"LD_LIBRARY_PATH": str(libs)}
    if not (version := re.search(r"This is (nuXmv \S+)", command([str(NUXMV), "-h"], env))):
        sys.exit(f"{NUXMV} does not run")
    return env, version.group(1)


def own_cgroups() -> None:
    """Prepare the container's cgroup for one cgroup per run. A cgroup with controllers for its children may hold no
    processes: move the container's into a leaf, `init`, and enable the controllers."""
    try:
        (CGROUP / "init").mkdir(exist_ok=True)
        for pid in (CGROUP / "cgroup.procs").read_text().split():
            try:
                (CGROUP / "init/cgroup.procs").write_text(pid)
            except ProcessLookupError:  # it has ended
                pass
        for controller in (CGROUP / "cgroup.controllers").read_text().split():
            (CGROUP / "cgroup.subtree_control").write_text(f"+{controller}")
        probe = CGROUP / f"probe-{os.getpid()}"
        probe.mkdir()
        ok = (probe / "memory.peak").exists() and (probe / "memory.max").exists()
        probe.rmdir()
    except OSError:
        ok = False
    if not ok:
        sys.exit(NO_CGROUPS)


## Main

class Table:
    """A CSV file that rows are appended to. `rows`: those already in it that `keep` keeps; the others are removed."""

    def __init__(self, path: Path, head: list[str], keep=lambda row: True):
        old = analyze.rows(path)
        if old and list(old[0]) != head:
            sys.exit(f"{path} is from another version of the artifact: remove its folder to start afresh")
        self.rows = [row for row in old if keep(row)]
        self.file = open(path, "w", newline="")
        self.writer = csv.DictWriter(self.file, head, extrasaction="ignore")
        self.writer.writeheader()
        self.add(self.rows)

    def add(self, rows: list[dict]) -> None:
        self.writer.writerows(rows)
        self.file.flush()


def run_all(tasks: list[tuple], tables: dict, config: dict, groups: list[list[int]], env: dict | None, out: Path,
            log) -> None:
    """Run the tasks `(experiment, name, path)`, one per group of CPUs at a time, writing the rows of each once it is
    complete."""
    free = list(groups)

    def one(e: str, name: str, path: Path):
        with _lock:
            cpus = free.pop()
        try:
            return e, name, experiment(e, name, path, argparse.Namespace(
                cpus=cpus, memory=config["memory"], timeout=config["timeout"], nuxmv_env=env))
        finally:
            with _lock:
                free.append(cpus)

    total = sum(config["inputs"].values())
    with (tqdm(total=total, initial=total - len(tasks), desc=config["mode"], unit="input", dynamic_ncols=True) as bar,
          ThreadPoolExecutor(len(groups)) as pool):
        futures = [pool.submit(one, *task) for task in tasks]
        try:
            for future in as_completed(futures):
                e, name, (rows, notes, logs) = future.result()
                (out / "logs" / e / (re.sub(r"[^\w.-]+", "_", name) + ".log")).write_text("\n".join(logs))
                for file, table in tables[e].items():
                    table.add(rows[file])
                log.write("".join(f"  disagreement: {n}\n" for n in notes))
                log.flush()
                bar.update()
        except BaseException:  # unfinished inputs run again when continued: end the runs now, and start no others
            with _lock:
                _stop.set()
            for future in futures:
                future.cancel()
            while not all(future.done() for future in futures):
                with _lock:
                    for cg in _active:
                        try:
                            (cg / "cgroup.kill").write_text("1\n")
                        except OSError:
                            pass
                time.sleep(0.2)
            raise


def give_back(out: Path) -> None:
    """The results belong to the owner of the mounted directory, not to the container's root."""
    owner = HOST.stat()
    if os.getuid() == 0 and owner.st_uid != 0:
        for path in [out.parent, *out.parent.rglob("*")]:
            os.lchown(path, owner.st_uid, owner.st_gid)


def interrupt(*_) -> None:
    raise KeyboardInterrupt


def now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def main() -> int:
    p = argparse.ArgumentParser(prog="mc-hammer-artifact", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("mode", choices=["smoketest", "medium", "full"])
    p.add_argument("--cores", type=int, help="physical cores per run (default: 8, or all on a smaller machine)")
    p.add_argument("--memory", type=size, help="memory per run, such as 16G (default: 32G, or 90%% of the memory)")
    p.add_argument("--jobs", type=int, help="inputs run side by side (default: as many as the machine allows)")
    p.add_argument("--timeout", type=int, default=1200, help="wall time per run in seconds (default: %(default)s)")
    p.add_argument("--only", default=",".join(EXPERIMENTS), help="experiments to run, separated by commas (default: %(default)s)")
    args = p.parse_args()
    if unknown := set(args.only.split(",")) - set(EXPERIMENTS):
        p.error(f"--only: unknown {', '.join(sorted(unknown))}")
    if not HOST.is_dir():  # the image has no /host
        sys.exit('Mount the directory for the results at /host: -v "$PWD:/host"')
    own_cgroups()
    signal.signal(signal.SIGTERM, interrupt)

    out = HOST / "mc-hammer-results" / args.mode
    if args.mode == "smoketest":
        shutil.rmtree(out, ignore_errors=True)
    config_file = out / "config.json"
    previous = json.loads(config_file.read_text()) if config_file.exists() else {}
    config = configure(args)
    if previous and any(previous[k] != config[k] for k in ("cores", "memory", "timeout")):
        sys.exit(f"{out.relative_to(HOST)} has a run with --cores {previous['cores']} --memory "
                 f"{previous['memory'] // 2**20}M --timeout {previous['timeout']}: continue it with these, or remove "
                 "the folder to start afresh")
    (out / "logs").mkdir(parents=True, exist_ok=True)
    SCRATCH.mkdir(parents=True, exist_ok=True)
    groups = config.pop("groups")
    env, nuxmv = nuxmv_env()
    config |= {"mode": args.mode, "inputs": previous.get("inputs", {}), "invocations": [
                   *previous.get("invocations", []), {"started": now(), "command": sys.argv[1:]}],
               "versions": {
                   "artifact": (ROOT / "COMMIT").read_text().strip() if (ROOT / "COMMIT").exists() else "unknown",
                   "mc-hammer": command([str(BIN / "mc-hammer"), "--version"]), "lean": command(["lean", "--version"]),
                   "ric3": command([str(BIN / "ric3"), "--version"]), "nuxmv": nuxmv,
                   "checkers": {c: hashlib.sha256((CHECKERS / c).read_bytes()).hexdigest()[:12]
                                for c in CHECKER_FILES}}}
    save = lambda: config_file.write_text(json.dumps(config, indent=1))
    interrupted = False
    with open(out / "run.log", "a") as log:
        log.write(f"{now()} started: {' '.join(sys.argv[1:])}\n")
        try:
            tasks, tables = [], {}
            for e in (e for e in EXPERIMENTS if e in args.only.split(",")):
                (out / e).mkdir(exist_ok=True)
                (out / "logs" / e).mkdir(exist_ok=True)
                todo, key = inputs(e, args.mode), analyze.KEYS[e]
                config["inputs"][e] = len(todo)
                results = Table(out / e / "results.csv", FILES[e]["results"], lambda row: row[key] in todo)
                done = {row[key] for row in results.rows}
                # The details of an input without its row in results.csv are of a run that was stopped in it.
                tables[e] = {file: Table(out / e / f"{file}.csv", head, lambda row: row[key] in done)
                             for file, head in FILES[e].items() if file != "results"} | {"results": results}
                tasks += [(e, name, path) for name, path in todo.items() if name not in done]
            save()
            print(f"{args.mode}: {len(tasks)} of {sum(config['inputs'].values())} inputs to run, {config['jobs']} at "
                  f"a time, each with {config['cores']} cores, {config['memory'] / GiB:.0f} GiB, and "
                  f"{config['timeout']} s; nuXmv: {nuxmv}", flush=True)
            run_all(tasks, tables, config, groups, env, out, log)
        except KeyboardInterrupt:
            interrupted = True
        finally:
            config["invocations"][-1] |= {"finished": now(), "interrupted": interrupted}
            save()
            log.write(f"{now()} {'interrupted' if interrupted else 'finished'}\n")
            give_back(out)
    print("\n" + analyze.report(out))
    give_back(out)
    return 130 if interrupted else 0


if __name__ == "__main__":
    sys.exit(main())
