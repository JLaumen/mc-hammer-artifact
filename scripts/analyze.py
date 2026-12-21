#!/usr/bin/env python3
"""Compares a run of `run.py` with the paper's results (`results/paper/`) on the same inputs. Writes into the run's
folder: `summary.md` (whether anything is wrong, and the main numbers), `tables.md` (the paper's Tables 2 and 3), and
`eval.pdf` (the paper's Figure 2). `analyze.py <folder>` repeats it."""

import csv
import json
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PAPER = ROOT / "results/paper"  # the folder of a full run
KEYS = {"hwmcc": "model", "rers": "program", "wbs": "file"}
# RERS programs whose recorded verdicts are mc-hammer's own (NuSMV exceeds 8 GB or 600 s on them): not evidence.
RECORDED_BY_MC_HAMMER = {"m65", "m131", "m132"}
LIMITS = ("TIMEOUT", "OOM")
WIDTH = 347.12 / 72  # the text width of llncs, in inches
BLUE, ORANGE, AQUA, NAVY = "#257de0", "#f47230", "#00a383", "#1b4f8a"
INK, MUTED, GRID = "#191919", "#666666", "#e4e4e4"


def rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def num(cell) -> float | None:
    try:
        return float(cell)
    except (TypeError, ValueError):
        return None


def median(values) -> float | None:
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def total(values) -> float:
    return sum(num(v) or 0 for v in values)


def kind(row: dict) -> str:
    return "live" if "-live/" in row["model"] else "safety"


def load(folder: Path, e: str, names=None) -> dict[str, list[dict]]:
    """The CSV files of the experiment `e` in `folder`, only the inputs `names` if given."""
    return {f: [r for r in rows(folder / e / f"{f}.csv") if names is None or r[KEYS[e]] in names]
            for f in ("results", "details", "properties")}


## The paper's tables

HWMCC_KINDS = [("Unsafe", "safety", "sat"), ("Not live", "live", "sat"), ("Safe", "safety", "unsat"),
               ("Live", "live", "unsat")]
CHECKS = ["cli", "tactic", "certifaiger", "caketaiger"]
NAMES = {"cli": "CLI", "tactic": "tactic", "certifaiger": "Certifaiger", "caketaiger": "Caketaiger",
         "nuxmv": "nuXmv", "mc-hammer": "mc-hammer"}


def amount(v: float) -> str:
    """Whole numbers, with a space between the thousands from 10 000 on, as in the paper."""
    return f"{v:,.0f}".replace(",", " ") if v >= 10_000 else f"{v:.0f}"


def cell(group: list[dict], tool: str) -> str:
    """A checker's total over the answers it accepts; `--` if it accepts none."""
    accepted = [r for r in group if r.get(f"{tool}_status") == "DECIDED"]
    return amount(total(r[f"{tool}_s"] for r in accepted)) if accepted else "--"


def table2(data: list[dict]) -> list[str]:
    body = [[label, [r for r in data if kind(r) == k and r["ric3_verdict"] == verdict]]
            for label, k, verdict in HWMCC_KINDS]
    every = [r for _, group in body for r in group]
    row = lambda label, group: [label, str(len(group)), amount(total(r["ric3_s"] for r in group)),
                                *(cell(group, t) for t in CHECKS)]
    lines = fenced(table(["Answer", "Models", "Time (s)", "CLI", "Tactic", "Certifaiger", "Caketaiger"],
                         [[row(*b) for b in body], [row("All", every)]],
                         spans=[("rIC3", 1, 2), ("mc-hammer (s)", 3, 4), ("Other checkers (s)", 5, 6)]))
    notes = []
    for tool, name in zip(CHECKS, ("the CLI", "the tactic", "Certifaiger", "Caketaiger")):
        if left := sum(r.get(f"{tool}_status") not in (None, "", "DECIDED") for r in every):
            notes.append(f"The times of {name} leave out {left} answer{'s' * (left > 1)} that it did not accept.")
    return lines + ([""] + notes if notes else [])


def decided(r: dict, tool: str) -> bool:
    """Whether the tool decided the program (on RERS, each of its properties)."""
    return num(r[f"{tool}_time_s"]) is not None and ("properties" not in r or r[f"{tool}_decided"] == r["properties"])


def both(data: list[dict]) -> list[dict]:
    return [r for r in data if decided(r, "mc-hammer") and decided(r, "nuxmv")]


def table3(name: str, data: list[dict], timeout: float) -> list[list[str]]:
    """The rows of one set of SMV programs."""
    found = []
    for tool in ("mc-hammer", "nuxmv"):
        if not any(r[f"{tool}_time_s"] for r in data):
            continue
        time = lambda r: num(r[f"{tool}_time_s"])
        par2 = sum(time(r) if decided(r, tool) else 2 * timeout for r in data) / len(data)
        common = ["--"] * 3
        if shared := both(data):
            common = [amount(sum(map(time, shared))),
                      format(median(map(time, shared)), ".1f" if "properties" in data[0] else ".2f"),
                      f"{median(num(r[f'{tool}_memory_mb']) for r in shared):.0f}"]
        found.append(["" if found else name, NAMES[tool], str(sum(decided(r, tool) for r in data)), f"{par2:.1f}",
                      *common])
    return found


## The summary: the numbers behind the main claims of the evaluation (Section 9)

def seconds(v: float | None) -> str:
    return "--" if v is None else f"{v:.2f} s" if v < 1 else f"{v:.1f} s" if v < 10 else f"{amount(v)} s"


Pairs = dict[str, tuple[float, float]]  # input → the two times that are compared on it
Numbers = tuple[list[tuple[str, str]], list[tuple[str, Pairs]]]  # (label, value), and (label, pairs) of the ratios


def wins(pairs: Pairs) -> str:
    """On how many inputs the second of the two times is the lower one."""
    return f"{sum(b < a for a, b in pairs.values())} of {len(pairs)}" if pairs else "--"


def ratio(pairs: Pairs, names: set[str]) -> list[str]:
    """The ratio of the total times on the inputs `names`, and the geometric mean of the ratios per input. There, a
    time counts as at least 1 ms: that of the tactic, a difference, can be 0."""
    chosen = [pairs[name] for name in sorted(names)]
    above, below = sum(a for a, _ in chosen), sum(b for _, b in chosen)
    mean = statistics.geometric_mean(max(a, 0.001) / max(b, 0.001) for a, b in chosen) if chosen else None
    return ["--" if v is None else f"{v:.2f}x" for v in (above / below if below else None, mean)]


def hwmcc_numbers(data: list[dict]) -> Numbers:
    answered = [r for r in data if r["ric3_verdict"] in ("sat", "unsat")]
    safe, live = ([r for r in answered if r["ric3_verdict"] == "unsat" and kind(r) == k] for k in ("safety", "live"))
    cli, tactic = ([r for r in answered if r[f"{t}_status"] == "DECIDED"] for t in ("cli", "tactic"))
    spent = lambda group, t: seconds(total(r[f"{t}_s"] for r in group) if group else None)
    pairs = lambda group, tool: {r["model"]: (num(r[f"{tool}_s"]), num(r["cli_s"])) for r in group
                                 if r[f"{tool}_status"] == r["cli_status"] == "DECIDED"}
    others = [(NAMES[tool], f"{k} certificates", pairs(group, tool)) for tool, k, group in (
        ("certifaiger", "safety", safe), ("caketaiger", "safety", safe), ("certifaiger", "liveness", live))]
    counts = [("Answered by rIC3", str(len(answered))),
              ("Answers accepted by the CLI", str(len(cli))),
              ("Answers proved by the tactic", str(len(tactic))),
              ("Total time of rIC3", spent(answered, "ric3")),
              ("Total time of the CLI", spent(cli, "cli")),
              ("Total time of the tactic", spent(tactic, "tactic")),
              *((f"CLI faster than {name}, {what}", wins(found)) for name, what, found in others)]
    ratios = [("rIC3 + CLI / rIC3", {r["model"]: (num(r["ric3_s"]) + num(r["cli_s"]), num(r["ric3_s"])) for r in cli}),
              ("Tactic / CLI", pairs(answered, "tactic")),
              *((f"{name} / CLI, {what}", found) for name, what, found in others)]
    return counts, ratios


def smv_numbers(data: list[dict], key: str) -> Numbers:
    """mc-hammer and nuXmv on SMV programs; times and ratios over the programs that both decide."""
    ran = {t for t in ("mc-hammer", "nuxmv") if any(r[f"{t}_time_s"] for r in data)}
    shared = both(data)
    count = lambda t: str(sum(decided(r, t) for r in data)) if t in ran else "--"
    spent = lambda t: seconds(total(r[f"{t}_time_s"] for r in shared) if shared else None)
    pairs = {r[key]: (num(r["nuxmv_time_s"]), num(r["mc-hammer_time_s"])) for r in shared}
    return ([("Decided by mc-hammer", count("mc-hammer")),
             ("Decided by nuXmv", count("nuxmv")),
             ("Total time of mc-hammer, where both decide", spent("mc-hammer")),
             ("Total time of nuXmv, where both decide", spent("nuxmv")),
             ("mc-hammer faster than nuXmv, where both decide", wins(pairs))],
            [("nuXmv / mc-hammer", pairs)])


def numbers(e: str, data: dict) -> Numbers:
    """The main numbers of an experiment: the absolute ones, and the ratios, which depend less on the machine."""
    return hwmcc_numbers(data["results"]) if e == "hwmcc" else smv_numbers(data["results"], KEYS[e])


def verdicts(e: str, data: dict) -> dict[str, str]:
    """Every answer given: what was asked of which tool → the verdict."""
    if e == "hwmcc":
        return {r["model"]: r["ric3_verdict"] for r in data["results"] if r["ric3_verdict"] in ("sat", "unsat")}
    if e == "rers":
        return {f"{r['program']} {r['property']}, {r['tool']}": r["verdict"] for r in data["properties"] if r["verdict"]}
    return {f"{r['file']}, {r['tool']}": r["verdict"] for r in data["details"] if r["verdict"]}


def failures(e: str, data: dict) -> dict[str, str]:
    """Every run without the answer it should give: the input and tool → its status."""
    if e == "hwmcc":
        found = {f"{r['model']}, rIC3": r["status"] for r in data["results"] if r["ric3_verdict"] not in ("sat", "unsat")}
        return found | {f"{r['model']}, {NAMES[tool]}": r[f"{tool}_status"] for r in data["results"] for tool in CHECKS
                        if r[f"{tool}_status"] not in ("", "DECIDED")}
    return {f"{r[KEYS[e]]}, {NAMES[r['tool']]}": r["status"] for r in data["details"] if r["status"] != "DECIDED"}


def compare(e: str, this: dict, paper: dict) -> tuple[list[str], list[str]]:
    """What is wrong in this run, and the runs that reached a limit where the paper's did not."""
    ours, theirs = verdicts(e, this), verdicts(e, paper)
    wrong = [f"{k}: {v}, but {theirs[k]} in the paper" for k, v in ours.items() if theirs.get(k, v) != v]
    wrong += [f"{r[KEYS[e]]}: the tools disagree" for r in this["results"] if r.get("verdict") == "DISAGREE"]
    wrong += [f"{r['program']} {r['property']}, {r['tool']}: {r['verdict']}, but recorded as {r['recorded']}"
              for r in this["properties"] if r["verdict"] and r["recorded"] and r["verdict"] != r["recorded"]
              and r["program"] not in RECORDED_BY_MC_HAMMER]
    known = failures(e, paper)
    new = {k: v for k, v in failures(e, this).items() if k not in known}
    return (wrong + [f"{k}: {v.lower()}" for k, v in new.items() if v not in LIMITS],
            [f"{k}: {'timeout' if v == 'TIMEOUT' else 'out of memory'}" for k, v in new.items() if v in LIMITS])


def fenced(lines: list[str]) -> list[str]:
    """A code block in Markdown."""
    return ["```", *lines, "```"]


def table(head: list[str], groups: list[list[list[str]]], left: int = 1, spans: list[tuple] = ()) -> list[str]:
    """A text table with rules around it, between its columns, below the head, and between the groups of rows. Its
    first `left` columns are aligned left, the others right. `spans`: titles (text, first and last column) above the
    head."""
    every = [head] + [row for group in groups for row in group]
    widths = [max(len(row[i]) for row in every) for i in range(len(every[0]))]
    for text, first, last in spans:
        widths[last] += max(0, len(text) - sum(widths[first:last + 1]) - 3 * (last - first))
    inner = set(range(len(widths) - 1))  # the boundaries between columns, each after the column of its number
    spanned = inner - {i for _, first, last in spans for i in range(first, last)}

    def rule(ends: str, above: set, below: set) -> str:
        """A horizontal rule between a row with the boundaries `above` and one with `below`."""
        cross = {(True, True): "┼", (True, False): "┴", (False, True): "┬", (False, False): "─"}
        return ends[0] + "".join("─" * (w + 2) + (cross[i in above, i in below] if i in inner else "")
                                 for i, w in enumerate(widths)) + ends[1]

    line = lambda row: "│" + "│".join(f" {c.ljust(w) if i < left else c.rjust(w)} "
                                      for i, (c, w) in enumerate(zip(row, widths))) + "│"
    lines = [rule("┌┐", set(), spanned)]
    if spans:
        untitled = set(range(len(widths))) - {i for _, first, last in spans for i in range(first, last + 1)}
        cells = sorted([*spans, *(("", i, i) for i in untitled)], key=lambda span: span[1])
        lines += ["│" + "│".join(text.center(sum(widths[first:last + 1]) + 3 * (last - first) + 2)
                                 for text, first, last in cells) + "│", rule("├┤", spanned, inner)]
    lines.append(line(head))
    for group in groups:
        lines += [rule("├┤", inner, inner), *map(line, group)]
    return [*lines, rule("└┘", inner, set())]


def figure(hwmcc_rows: list[dict] | None, smv_sets: dict[str, list[dict]], timeout: float, path: Path) -> None:
    """(a) The overhead of the check over rIC3 on HWMCC'25; (b) mc-hammer against nuXmv per SMV input."""
    import logging
    import matplotlib
    logging.getLogger("fontTools").setLevel(logging.ERROR)  # warnings about the timestamps of the font
    matplotlib.use("pdf")
    import matplotlib.pyplot as plt

    plt.rcParams.update({
        "font.family": "serif", "font.serif": ["cmr10"], "mathtext.fontset": "cm", "axes.unicode_minus": False,
        "axes.formatter.use_mathtext": True, "font.size": 8, "axes.labelsize": 8, "xtick.labelsize": 7,
        "ytick.labelsize": 7, "legend.fontsize": 7, "axes.edgecolor": MUTED, "axes.linewidth": 0.6,
        "xtick.color": MUTED, "ytick.color": MUTED, "xtick.labelcolor": INK, "ytick.labelcolor": INK,
        "xtick.major.width": 0.6, "ytick.major.width": 0.6, "xtick.minor.width": 0.4, "ytick.minor.width": 0.4,
        "axes.spines.top": False, "axes.spines.right": False, "legend.frameon": False, "pdf.fonttype": 42,
        "lines.linewidth": 1.2, "savefig.bbox": "tight", "savefig.pad_inches": 0.02})

    def loglog(ax, low: float = 0.01) -> None:
        ax.set_xscale("log")
        ax.set_yscale("log")
        ax.set_xlim(low, 2 * timeout)
        ax.set_ylim(low, 2 * timeout)
        ax.set_aspect("equal")
        ax.plot([low, timeout], [low, timeout], color=MUTED, linewidth=0.6, zorder=1)
        ax.grid(True, which="major", color=GRID, linewidth=0.5)
        ax.set_axisbelow(True)

    def dots(ax, points, name: str, color: str, marker: str) -> None:
        """Hollow circles or crosses, so that the kinds differ in shape as well as colour."""
        if points:
            style = {"facecolors": "none", "edgecolors": color} if marker == "o" else {"color": color}
            ax.scatter(*zip(*points), s=8, marker=marker, linewidths=0.6, label=name, zorder=2, **style)

    def tag(ax, text: str) -> None:
        ax.set_title(text, loc="left", fontsize=8, color=INK, pad=8)

    smv_sets = {k: v for k, v in smv_sets.items() if any(r["nuxmv_time_s"] for r in v)}
    panels = [p for p, there in (("a", hwmcc_rows), ("b", smv_sets)) if there]
    if not panels:
        return
    fig, axes = plt.subplots(1, len(panels), figsize=(WIDTH if len(panels) == 2 else WIDTH / 2, 1.95), squeeze=False,
                             gridspec_kw={"wspace": 0.42})
    axes = dict(zip(panels, axes[0]))
    if left := axes.get("a"):
        loglog(left)
        left.lines[0].set_label("no overhead")
        left.plot([0.005, timeout / 2], [0.01, timeout], color=MUTED, linewidth=0.6, linestyle=(0, (3, 2)),
                  zorder=1, label="twice the time")
        for verdict, name, color, marker in (("unsat", "certificate", BLUE, "o"), ("sat", "counterexample", ORANGE, "x")):
            dots(left, [(num(r["ric3_s"]), num(r["ric3_s"]) + num(r["cli_s"])) for r in hwmcc_rows
                        if r["ric3_verdict"] == verdict and r["status"] == "DECIDED" and num(r["cli_s"]) is not None],
                 name, color, marker)
        left.set_xlabel("rIC3 (s)")
        left.set_ylabel("rIC3 and check (s)")
        handles, labels = left.get_legend_handles_labels()  # the lines top left, the answers bottom right
        left.add_artist(left.legend(handles[:2], labels[:2], loc="upper left", borderaxespad=0.2))
        left.legend(handles[2:], labels[2:], loc="lower right", handletextpad=0.2, borderaxespad=0.2)
        tag(left, "(a) HWMCC'25: overhead over rIC3")
    if right := axes.get("b"):
        loglog(right, 0.03)
        right.axhline(timeout, color=MUTED, linewidth=0.6, linestyle=(0, (3, 2)), zorder=1)
        right.annotate("not decided", (0.04, timeout), xytext=(0, 3), textcoords="offset points", fontsize=7,
                       color=MUTED)
        for name, color, marker in (("WBS", AQUA, "o"), ("RERS", NAVY, "x")):
            # An input a tool did not decide (every property, on RERS) is beyond the timeout on its axis.
            time = lambda r, tool: num(r[f"{tool}_time_s"]) if decided(r, tool) else timeout * 1.3
            dots(right, [(time(r, "mc-hammer"), time(r, "nuxmv")) for r in smv_sets.get(name, [])], name, color,
                 marker)
        for text, x, y in (("mc-hammer\nfaster", 0.25, 150), ("nuXmv\nfaster", 150, 2)):
            right.text(x, y, text, fontsize=7, color=MUTED, ha="center", va="center")
        right.set_xlabel("mc-hammer (s)")
        right.set_ylabel("nuXmv (s)")
        right.legend(loc="lower right", handletextpad=0.2, borderaxespad=0.2)
        tag(right, "(b) SMV programs: against nuXmv")
    fig.savefig(path)
    plt.close(fig)


def report(out: Path) -> str:
    """Analyse the run in `out`, the folder of `run.py`; returns what to print: the tables of the
    summary and what follows them, after the problems and unfinished inputs if there are any."""
    config = json.loads((out / "config.json").read_text())
    memory = config["memory"] / 2**30
    paper_config = json.loads((PAPER / "config.json").read_text())
    wrong, limits, absolute, ratios, finished, runs = [], [], [], [], 0, {}
    tables2, tables3 = {}, {}  # whose results → the lines of Table 2, and the groups of rows of Table 3
    for e, title, unit in (("hwmcc", "HWMCC'25", "circuit"), ("rers", "RERS 2019", "program"),
                           ("wbs", "Wheel brake system", "program")):
        this = load(out, e)
        if not this["results"]:
            continue
        paper = load(PAPER, e, {r[KEYS[e]] for r in this["results"]})
        runs[e] = this["results"]
        finished += len(this["results"])
        bad, slow = compare(e, this, paper)
        wrong += bad
        limits += slow
        heading = f"{title} ({len(this['results'])} {unit}{'s' * (len(this['results']) > 1)})"
        (counts, ours), (_, theirs) = numbers(e, this), numbers(e, paper)
        absolute.append([[heading, ""], *counts])
        ratios.append([[heading, *[""] * 4]])
        for (label, a), (_, b) in zip(ours, theirs):
            shared = a.keys() & b.keys()
            ratios[-1].append([label, *ratio(a, shared), *ratio(b, shared)])
        for who, data, timeout in (("this run", this, config["timeout"]),
                                   ("the paper, same inputs", paper, paper_config["timeout"])):
            if e == "hwmcc":
                tables2[who] = table2(data["results"])
            else:
                tables3.setdefault(who, []).append(
                    table3("RERS" if e == "rers" else "WBS", data["results"], timeout))

    expected = sum(config["inputs"].values())
    listed = lambda items: [f"- {x}" for x in items[:20]] + [f"- ... and {len(items) - 20} more"] * (len(items) > 20)
    status = (f"{finished} of {expected} inputs finished"
              + (f"; run `{config['mode']}` again to continue" if finished < expected else "") + "."
              + (f" {len(wrong)} problem{'s' * (len(wrong) > 1)}, listed below." if wrong else
                 " No answer differs from the paper's." if finished else ""))
    problems = ["", "Problems:", "", *listed(wrong)] if wrong else []
    end = ["", f"Times depend on the machine, here {config['machine']['cpu']}, {config['cores']} cores and {memory:.0f} "
           f"GB per run, {config['jobs']} at a time."]

    lines = [f"# mc-hammer artifact: {config['mode']}", "", f"**{status}**", *problems]  # summary.md
    shown = [status, *problems, ""] if wrong or finished < expected else []  # what is printed
    if limits:
        shown += [f"{len(limits)} run{'s' * (len(limits) > 1)} out of time or memory here but not in the paper, listed "
                  "in summary.md.", ""]
    if runs:
        counts = table(["Absolute numbers", "This run"], absolute)
        compared = table(["Ratios of times", *["Total", "Geometric mean"] * 2], ratios,
                         spans=[("This run", 1, 2), ("Paper, same inputs", 3, 4)])
        note = ["", "nuXmv did not run: it needs the x86_64 (amd64) image."] if any(
            e != "hwmcc" and not any(r["nuxmv_time_s"] for r in data) for e, data in runs.items()) else []
        terms = ["", "rIC3 answers with a certificate (the property holds) or a counterexample (it does not). "
                 "mc-hammer checks the answer on the command line (CLI) or in a Lean proof (tactic)."] if "hwmcc" in runs else []
        lines += [*terms, "", *fenced(counts), "",
                  "`A / B` is A's time over B's: above 1x, A is slower. Both columns are over the inputs that count in "
                  "this run and in the paper's.", "", *fenced(compared), *note]
        shown += [*counts, "", *compared, *note]
        end += ["", "See also `tables.md` (the paper's Tables 2 and 3) and `eval.pdf` (its Figure 2)."]

        printed = ["# The paper's tables"]
        for who, found in tables2.items():
            printed += ["", f"## Table 2: {who}", "", *found]
        for who, groups in tables3.items():
            printed += ["", f"## Table 3: {who}", "", *fenced(table(
                ["Set", "Tool", "Decided", "PAR-2 (s)", "Total (s)", "Median (s)", "Memory (MB)"], groups, 2,
                spans=[("All inputs", 2, 3), ("Inputs that both decide", 4, 6)]))]
        if tables3:
            printed += ["", "PAR-2 is the mean time, with twice the timeout for an input that is not decided."]
        (out / "tables.md").write_text("\n".join(printed) + "\n", encoding="utf-8")
        figure(runs.get("hwmcc"), {n: runs[e] for n, e in (("RERS", "rers"), ("WBS", "wbs")) if e in runs},
               config["timeout"], out / "eval.pdf")
    if limits:
        lines += ["", "Out of time or memory here but not in the paper, as can happen on another machine:", "",
                  *listed(limits)]
    lines, shown = lines + end, shown + end
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return "\n".join(shown)


if __name__ == "__main__":
    print(report(Path(sys.argv[1])))
