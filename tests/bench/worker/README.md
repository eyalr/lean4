# Lean test worker benchmark

Run a configured stage’s full regression suite with native parallel CTest.
CTest continues to run each registered test, including its fixtures, timeouts,
and result checks.

Use Python 3.10 or newer and CTest 3.21 or newer. Configure and build stage 1
with `LEAN_HEADER_SNAPSHOTS=OFF` so the benchmark controls snapshot creation.
For worker runs, use the accompanying experimental `tests/elab/run_test.sh` in
the checkout referenced by the build. The worker launcher builds its native
helper in a temporary directory and requires a dynamically linked Lean binary,
Linux with glibc and pidfd support, and a C compiler.

From the Lean checkout, set `stage` to the configured stage 1 build directory,
and choose a results directory and CTest job count:

```sh
stage=build/release/stage1
jobs=8
results=bench-results

python3 tests/bench/worker/bench.py "$stage" baseline "$jobs" "$results"
python3 tests/bench/worker/bench.py "$stage" snapshots "$jobs" "$results" \
  --snapshots --reference "$results/baseline.xml"
python3 tests/bench/worker/bench.py "$stage" workers "$jobs" "$results" \
  --workers "$jobs" --reference "$results/baseline.xml"
python3 tests/bench/worker/bench.py "$stage" combined "$jobs" "$results" \
  --snapshots --workers "$jobs" --reference "$results/baseline.xml"
```

Use `--ctest PATH` to select a specific CTest executable. With `--workers`,
the launcher uses `STAGE/bin/lean` unless you give `--lean PATH`. Use
`--source PATH` to locate the generated stage 1 environment script and snapshot
builder when the stage directory has no CMake cache. The generated environment
must point to the same Lean stage used by the tests.

`--snapshots` builds Lean and Init header snapshots in a private temporary
directory for each invocation and supplies the two snapshot paths to CTest.
Eligible tests reuse them through the usual Lean test helper. The worker pool
preloads the Lean executable, and a child handles each eligible `tests/elab`
invocation. Tests with init, before, or after hooks, or a shell-defined `lean`,
use the normal invocation.

CTest maintains `STAGE/Testing/Temporary/CTestCostData.txt`. When that file is
absent, pass `--seed-junit PATH` to initialize scheduling costs from a prior
CTest JUnit report. Parallel CTest uses the sorted costs to start longer tests
early. For repeated comparisons, start each configuration from the same cost
file or use a separate configured stage for each run and seed each from the
same JUnit. Run one benchmark at a time on a shared stage.

Each label yields a CTest log (`.log`), a JUnit report (`.xml`), and metrics
(`.json`). The metrics include end-to-end wall time, child user and system CPU
time, and the maximum resident set size of a child in KiB. The measured region
includes snapshot creation and worker startup and shutdown when enabled.
`--reference PATH` checks the full set of JUnit test names and outcomes,
including skips and disabled tests. A mismatch or failing CTest command makes
the wrapper exit nonzero.

## Worker smoke test

Run this from the checkout after building Lean:

```sh
python3 tests/bench/worker/smoke.py "$stage/bin/lean"
```

The smoke test checks stdout, stderr, and exit status against ordinary Lean
invocations. It also confirms that two workers can run concurrently, killing
their clients cancels and reaps both Lean children, and loader overrides
trigger an ordinary invocation. It uses only Python, the C compiler, and the
built Lean binary.

## Worker scope

Workers reuse the executable and shared-library mappings established before
`lean_main`. Each child still runs the normal Lean initialization, import, and
elaboration code. The pool supplies an inherited Unix socket descriptor to
CTest. A wrapper inserted between the launcher and CTest must preserve that
descriptor. The launcher reports the number of invocations handled by its
workers on stderr.

The client forwards the test's working directory, environment, arguments,
standard streams, and soft stack limit. Unsupported loader or sanitizer
settings, other resource-limit differences, and a different executable cause
an ordinary invocation. Tests that inspect process ancestry, process groups,
or `/proc/self/cmdline` should use the stock runner. Shell tracing shows the
worker client command, while the regression harness checks the captured Lean
output as usual.
