#!/usr/bin/env python3
"""Stands in for rIC3 (`MC_HAMMER_RIC3`) in the HWMCC experiment of `run.py`, so that every checker gets the same
answer. The first call runs the real rIC3 (`RIC3_REAL`) and records in the directory `RIC3_RECORD` the model it received
(`model.aag`), its certificate or trace (`result.aag`), its output and exit code, and its wall time (`ric3_s`). Later
calls replay the record. `done` is written last: without it, rIC3 did not finish."""

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

record = Path(os.environ["RIC3_RECORD"])
args = sys.argv[1:]
model, result = Path(args[1]), Path(args[args.index("--cert") + 1])
if not (record / "done").exists():
    started = time.monotonic()
    run = subprocess.run([os.environ["RIC3_REAL"], *args], stdout=subprocess.PIPE)
    wall = time.monotonic() - started
    record.mkdir(parents=True, exist_ok=True)
    shutil.copy(model, record / "model.aag")
    if result.exists():
        shutil.copy(result, record / "result.aag")
    (record / "stdout").write_bytes(run.stdout)
    (record / "ric3_s").write_text(f"{wall:.3f}")
    (record / "done").write_text(str(run.returncode))
if (record / "result.aag").exists():
    shutil.copy(record / "result.aag", result)
sys.stdout.buffer.write((record / "stdout").read_bytes())
sys.stdout.flush()
sys.exit(int((record / "done").read_text()))
