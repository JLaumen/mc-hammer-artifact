#!/usr/bin/env python3
"""nuXmv 2.2.0 as a portfolio: race its LTL engines on one model, combining their verdicts per specification.

Each engine is one interactive nuXmv process that builds its model and then checks one specification at a time:
the first one that is still undecided and that it has not given up on. The first engine to decide a specification
decides it; the others checking it are interrupted (SIGINT) and go on with the next in a new process, which builds
the model again: an interrupted nuXmv may answer wrongly afterwards (its `sbmc` engine has claimed a false
specification true). An engine gives up on a specification when its check ends without a verdict (a bounded engine
at its bound) or is interrupted. The model is decided at its first false specification (with
`--each`: when every specification is decided), or when every specification is true; then every engine is killed.
An engine that dies (killed for memory at the run's cap) leaves the others running. A model that nuXmv rejects,
that has no specification, or that has one other than an `LTLSPEC` gets no verdict. nuXmv's own portfolio (`-Y`)
needs an executable that it does not ship.

Prints, as they come, `portfolio: spec <index> <true|false> <engine> <seconds since the start>`, then
`portfolio: winner=<engines> verdict=<true|false> specifications=<n>` (or `portfolio: no verdict`).
"""

import argparse
import re
import signal
import subprocess
import sys
import threading
import time

LOAD = "read_model\nflatten_hierarchy\nshow_property\n"
BOOLEAN = "encode_variables\nbuild_boolean_model\n"
BDD = "encode_variables\nbuild_flat_model\nbuild_model\n"
BMC = BOOLEAN + "bmc_setup\n"
BOUND = 100000  # bounded engines: no bound in practice (nuXmv's default `bmc_length` is 10)
# name: (setup after LOAD, the check of specification {i})
ENGINES = {
    "ic3-klive": (BOOLEAN, "check_ltlspec_ic3 -K 1 -n {i}"),
    "ic3-rlive": (BOOLEAN, "check_ltlspec_ic3 -K 2 -n {i}"),
    "ic3-invar": (BOOLEAN, "check_property_as_invar_ic3 -l -n {i}"),
    "bdd": (BDD, "check_ltlspec -n {i}"),
    "bdd-coi": ("set cone_of_influence 1\nset dynamic_reorder 1\n" + BDD, "check_ltlspec -n {i}"),
    "sbmc": (BMC, f"check_ltlspec_sbmc_inc -c -k {BOUND} -n {{i}}"),
    "bmc": (BMC, f"check_ltlspec_bmc_inc -k {BOUND} -n {{i}}"),
    "coi-bdd": (BDD, "check_ltlspec_inc_coi -v bdd -e bdd -n {i}"),
}
# A result can span lines (nuXmv wraps long formulas) and follow prompts on its first; the incremental COI
# engines write `Property` for `specification`.
RESULT = re.compile(r"^(?:nuXmv > )*-- .*?(?:specification|Property) [\s\S]*? is (true|false)\s*$", re.M)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--each", action="store_true", help="decide every specification, not only the model")
    parser.add_argument("--engines", default=",".join(ENGINES), help="the engines to race (default: all)")
    parser.add_argument("nuxmv")
    parser.add_argument("model")
    args = parser.parse_args()
    each, names, nuxmv, model = args.each, args.engines.split(","), args.nuxmv, args.model
    started = time.monotonic()
    lock = threading.Condition()
    specs: list[int] = []  # the number of specifications, once an engine has listed them
    decided: dict[int, tuple[str, str]] = {}  # specification: verdict, engine
    current: dict[str, tuple[int, subprocess.Popen]] = {}  # engine: the specification it checks, its process
    interrupted: set[subprocess.Popen] = set()
    procs: list[subprocess.Popen] = []
    tails: dict[str, str] = {}
    running = set(names)

    def answered() -> bool:
        false = any(v == "false" for v, _ in decided.values())
        return bool(specs) and (len(decided) == specs[0] or false and not each)

    def finished() -> bool:
        return answered() or not running

    def engine(name: str) -> None:
        setup, check = ENGINES[name]
        given_up: set[int] = set()
        out = ""
        # A process that was interrupted or died while checking (some crash when interrupted; a memory kill) is
        # replaced, and the specification it checked given up; one that dies while building its model ends the
        # engine.
        while True:
            proc = subprocess.Popen([nuxmv, "-int", model], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, errors="replace", start_new_session=True)
            with lock:
                procs.append(proc)
                if finished():  # after the processes were killed
                    break

            def command(text: str) -> str | None:
                """Send `text`, return the output up to its end (None if the process ended)."""
                nonlocal out
                got = ""
                try:
                    proc.stdin.write(text + "\necho @@done\n")
                    proc.stdin.flush()
                    for line in proc.stdout:
                        got += line
                        if "@@done" in line:
                            return got
                    return None
                except OSError:
                    return None
                finally:
                    out = (out + got)[-2000:]

            listed = command(LOAD)
            if listed is None:
                break
            count = len(re.findall(r"^\d+ :", listed, re.M))
            if not count or len(re.findall(r"^\s*\[LTL ", listed, re.M)) != count:
                break  # nuXmv rejects the model, or it has specifications that are not LTL
            with lock:
                if not specs:
                    specs.append(count)
            if command(setup) is None:
                break
            got, restart = "", False
            while True:
                with lock:
                    i = next((j for j in range(specs[0]) if j not in decided and j not in given_up), None)
                    if finished() or i is None:
                        break
                    current[name] = (i, proc)
                got = command(check.format(i=i))
                with lock:
                    del current[name]
                    found = RESULT.search(got or "")
                    if found and i not in decided and not finished():
                        decided[i] = (found.group(1), name)
                        print(f"portfolio: spec {i} {found.group(1)} {name} {time.monotonic() - started:.3f}",
                              flush=True)
                        for j, p in current.values():
                            if j == i:
                                p.send_signal(signal.SIGINT)
                                interrupted.add(p)
                    given_up.add(i)
                    restart = proc in interrupted
                if got is None or restart:
                    break
            if finished() or got is not None and not restart:
                break
            proc.kill()
            proc.wait()
            if got is None:
                with lock:
                    print(f"portfolio: {name} restarted: signal {-proc.returncode} in specification {i}",
                          flush=True)
        died = proc.poll()  # before the kill: an engine that ended by itself (a crash, or killed for memory)
        proc.kill()
        proc.wait()
        with lock:
            if died is not None and died < 0 and not finished():
                print(f"portfolio: {name} killed by signal {-died}", flush=True)
            running.discard(name)
            tails[name] = out
            lock.notify_all()

    threads = [threading.Thread(target=engine, args=(name,)) for name in names]
    for t in threads:
        t.start()
    with lock:
        lock.wait_for(finished)
        for p in procs:
            p.kill()
    for t in threads:
        t.join()
    if not answered():
        print(f"portfolio: no verdict ({len(decided)} of {specs[0] if specs else '?'} specifications decided)")
        for name, tail in tails.items():
            print(f"---- {name}:\n{tail}")
        return 1
    engines = "+".join(sorted({e for _, e in decided.values()}))
    false = any(v == "false" for v, _ in decided.values())
    print(f"portfolio: winner={engines} verdict={'false' if false else 'true'} specifications={specs[0]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
