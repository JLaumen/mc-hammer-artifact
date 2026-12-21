# Artifact: mc-hammer

The artifact of the paper on **mc-hammer**, which turns the answers of the model checker rIC3 into Lean theorems about
AIGER circuits, SMV programs, and Lean state machines. This container image checks the paper's Lean developments and
repeats its evaluation (Section 9).

You need Podman or Docker on Linux or macOS (x86_64 or arm64), 8 CPU cores, 32 GB of memory, and about 8 GB of disk.
Smaller machines work too, but may decide fewer inputs. On macOS, give the Linux VM as many cores and as much memory
as you can.

## Evaluate the artifact

**1. Get the image** (minutes). Load the one for your machine, `amd64` or `arm64`:

```sh
podman load -i mc-hammer-artifact-amd64.tar.gz
```

Or build it, which takes about 20 minutes and downloads 2.5 GB: `podman build -t mc-hammer-artifact - < Dockerfile`

**2. Run the smoke test** (about 5 minutes, 8 GB of memory). In an empty directory:

```sh
podman run --rm -it --security-opt unmask=/sys/fs/cgroup --security-opt label=disable \
  -v "$PWD:/host" mc-hammer-artifact smoketest
```

It should end with two tables of results, with nothing listed above them. Runs out of time or
memory there mean that the machine is smaller or slower than the paper's.

**3. Run the medium evaluation** (about 5 hours on 8 cores). The same command with `medium` instead of `smoketest`. It
runs about a fifth of the paper's inputs. You can stop it with Ctrl-C and continue with the same command.

**With Docker**, write `docker` for `podman`, and replace `--security-opt unmask=/sys/fs/cgroup` with
`--security-opt writable-cgroups=true` (Docker 28 or later) or `--privileged` (older versions). The option lets the
artifact limit and measure the memory of each run with cgroups.

## Read the results

Each run writes to `mc-hammer-results/<mode>/`:

- **`summary.md`**, its tables also printed at the end: any problems, the main numbers of the paper's Section 9 as
  measured in this run, and ratios of times beside those of the paper on the same inputs. Ratios depend less on the
  machine than times do.
- `tables.md`: the paper's Tables 2 and 3, from this run and from the paper's results on the same inputs.
- `eval.pdf`: the paper's Figure 2, from this run.
- `hwmcc/`, `rers/`, `wbs/`: all measurements as CSV files. `logs/`: the output of every run.

| Claim in the paper | Where to find it | Modes |
| --- | --- | --- |
| The Lean developments are correct (Sections 3 to 8) | Built with the image | all |
| Listings 1 and 2: *handshake* is correct | In a [shell in the image](#contents-of-the-image): `cd mc-hammer && lake lean ../paper/Handshake.lean` | by hand |
| mc-hammer accepts every answer of rIC3, at a moderate cost (Section 9.1, Table 2, Figure 2a) | Summary, HWMCC'25 | all |
| It is faster than Certifaiger and Caketaiger on most certificates (Section 9.1) | Summary, HWMCC'25 | medium, full |
| It decides all RERS and wheel brake programs, and agrees with nuXmv (Section 9.2, Table 3, Figure 2b) | Summary, RERS and wheel brake | medium, full |
| How many circuits rIC3 answers, and on how many programs nuXmv fails (Section 9) | Summary | full |

Other numbers in the text of Section 9, such as the median memory on HWMCC'25, can be computed from the CSV files. Not
reproduced are the sizes of the circuits, the Caketaiger results on certificates that were generated again, and the
effect of gate hashing, which needs a modified checker (all in Section 9.1), and the measurements in the appendix.

nuXmv exists for x86_64 only. The arm64 image runs mc-hammer alone on RERS and the wheel brake.

**This version, v1.0, has no results of the paper yet.** `results/paper/` holds only a placeholder. The final numbers of
the paper are taken from a full run of this version, and the next version adds them. Until then, the comparisons with the
paper and the ratios of times are empty, and `medium`, which picks its inputs by the paper's results, does not run.

## Modes and options

| Mode | Inputs | Time with one run at a time |
| --- | --- | --- |
| `smoketest` | 4 circuits, 1 RERS program, 15 wheel brake components | about 5 minutes |
| `medium` | about 105 circuits, 10 RERS programs, 45 wheel brake programs | about 5 hours |
| `full` | all 594 circuits, 33 RERS programs, 184 wheel brake programs | about 80 hours |

The times are estimates for 8 cores of an AMD EPYC 7601. On larger machines, several inputs run side by side.

`medium` takes the paper's inputs in the order of their total time and picks every fourth circuit of each kind (unsafe,
not live, safe, live), every third RERS program, and every fourth wheel brake program. It leaves out inputs on which a
tool ran out of time or memory in the paper, so only `full` shows where rIC3 and nuXmv fail.

| Option | Meaning | Default |
| --- | --- | --- |
| `--cores N` | physical cores per run | 8, or all on a smaller machine |
| `--memory SIZE` | memory per run, such as `16G` | 32G, or 90% of the memory |
| `--jobs N` | inputs run side by side | as many as the machine allows |
| `--timeout S` | seconds per run | 1200 |
| `--only LIST` | experiments, of `hwmcc,rers,wbs` | all |

A stopped run continues only with the same `--cores`, `--memory`, and `--timeout`. To start afresh, remove its folder.
Do not start two containers at once: they would share cores.

## Contents of the image

To look around, open a shell: `podman run --rm -it --entrypoint bash mc-hammer-artifact`

| Path | Contents | Source |
| --- | --- | --- |
| `/artifact/mc-hammer/` | mc-hammer 4.37.1, built, with all proofs, demos, and examples | [JLaumen/mc-hammer](https://github.com/JLaumen/mc-hammer) |
| `/artifact/mc-hammer/.lake/build/bin/ric3` | rIC3-mc-hammer 1.0.0 | [JLaumen/rIC3-mc-hammer](https://github.com/JLaumen/rIC3-mc-hammer) |
| `/artifact/paper/Handshake.lean` | the paper's Listings 1 and 2 | this repository |
| `/artifact/benchmarks/` | the benchmarks below | |
| `/artifact/scripts/` | `run.py` runs the tools, `analyze.py` compares, `nuxmv_portfolio.py` runs eight nuXmv engines in parallel, `ric3_replay.py` gives every checker the same answer of rIC3 | this repository |
| `/artifact/results/paper/` | a placeholder for the paper's results | this repository |
| `/opt/checkers/` | Certifaiger and Caketaiger, with CaDiCaL, `cake_lrup`, and the AIGER tools | [10.5281/zenodo.23428206](https://doi.org/10.5281/zenodo.23428206) |
| `/opt/nuxmv/` | nuXmv 2.2.0 (x86_64 only) | [nuxmv.fbk.eu](https://nuxmv.fbk.eu/download.html) |

Every run of a tool has its own cgroup, with fixed cores, a memory limit without swap, and a time limit. On HWMCC'25,
rIC3 runs once per circuit, and every checker gets its recorded answer. The time of the tactic is that of a Lean file
with the theorem, less that of a file with only the imports.

## Benchmarks

- **HWMCC'25**: the bit-level safety and liveness tracks of the Hardware Model Checking Competition 2025
  (Biere, Froleyks, Preiner, FMCAD 2025), [10.5281/zenodo.17428464](https://doi.org/10.5281/zenodo.17428464),
  CC BY 4.0; downloaded unchanged.
- **RERS 2019**: the 33 ASML programs of the industrial LTL track of RERS 2019
  ([description](https://automata.cs.ru.nl/BenchmarkASMLRERS-YangEtAl2019/Description)), in NuSMV syntax. Each
  property is wrapped as `(G (output != error)) -> X φ`, and the comment before it records its verdict: from
  RERS for m34, m85, and m217; from NuSMV 2.7.1 for the others, except m65, m131, and m132, where NuSMV exceeds
  8 GB or 600 s and the verdicts are mc-hammer's own (which the analysis therefore does not count as evidence).
- **Wheel brake system**: the models of the AIR6110 wheel brake system (Bozzano, Cimatti, Fernandes Pires, Jones,
  Kimberly, Petri, Robinson, Tonetta, CAV 2015): the `benchmarks/` directory of its artifact package
  [`wbs_artifact_package.tar.gz`](https://es-static.fbk.eu/projects/air6110/download/wbs_artifact_package.tar.gz)
  (© 2014, 2015 Fondazione Bruno Kessler and Boeing), downloaded unchanged, with the package's `README.txt`.

## Licenses

The scripts of this repository are under the Apache License 2.0 (`LICENSE`), as is mc-hammer. The image contains
third-party software under its own licenses: Lean 4 (Apache 2.0), rIC3 (BSD 3-Clause), Certifaiger (MIT), CaDiCaL
(MIT), the AIGER tools (MIT), runlim (MIT), Caketaiger and `cake_lrup` (CakeML; see the Caketaiger artifact,
CC BY 4.0), nuXmv 2.2.0 (FBK's license, `/opt/nuxmv/LICENSE.txt`: academic and non-commercial use only, no
redistribution; by building or using the image you accept it), and Ubuntu 24.04 with Python, Matplotlib, and tqdm.
The benchmarks are under the terms of their sources above.
