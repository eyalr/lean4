# Lean test runner

Run from a Lean checkout with a configured and built stage directory. Use
Python 3 and CTest 3.21 or newer. Combining `-R` with a suite selection other
than `all` requires CTest 3.29 or newer.

```sh
stage=build/release/stage1

python3 tests/bench/lean_test.py "$stage" --list
python3 tests/bench/lean_test.py "$stage" --suite server_interactive -R completion -j 4
python3 tests/bench/lean_test.py "$stage" -j 4 --junit results/drivers.xml --metrics results/drivers.json
python3 tests/bench/lean_test.py "$stage" -j 4 --stock --junit results/stock.xml --metrics results/stock.json
python3 tests/bench/lean_test.py "$stage" --suite docparse --batch-docparse -j 4
python3 tests/bench/lean_test.py "$stage" --suite elab --init-snapshot -j 4
python3 tests/bench/lean_test.py "$stage" --suite elab --lean-snapshot -j 4
python3 tests/bench/lean_test.py "$stage" --suite elab --workers -j 4
python3 tests/bench/lean_test.py "$stage" --suite elab --init-snapshot --lean-snapshot \
  --snapshot-cache "$stage/test-header-cache" -j 4
```

The default suite, `both`, selects the `docparse` and `server_interactive`
piles. Use either pile name to select it individually or use `--suite all`
for the full CTest suite. `--suite elab` selects the `elab`, `elab_bench`,
`elab_fail`, and `async/elab` piles. `-R` narrows the selection by CTest test name.
`--list` prints matching names and skips driver compilation.

The runner calls `tests/bench/build_test_driver.sh` once for each needed driver
and stores the executables in a temporary directory for the run. CTest tests
receive the executable paths through `LEAN_TEST_DOCPARSE_DRIVER` and
`LEAN_TEST_SERVER_DRIVER`. Use `--stock` to run with both paths unset.
CTest handles test fixtures, timeouts, failure output, and JUnit reporting.
`--fail-fast` stops scheduling after the first failure. Tests already running
may finish. Omit `-j` to let CTest choose its parallelism and use `--ctest`
to select a specific executable.

`--batch-docparse` runs the selected docparse cases in a single Lean process
before CTest starts. The batch includes the `coverage`, `format`, `nodeinfo`,
and `blankPara` cases, which read the parser registry and test inputs.
CTest checks the saved output and exit status of each case and reports
mismatches under the original test name. If any selected docparse name
fails validation, all selected docparse cases use stock execution.
`--stock` and `--list` skip batch preparation.

Batch results live in a private temporary directory for one invocation.
The batch cases share process state, so use `--stock` when investigating
a failure that depends on isolation. A preparation failure prints diagnostics
and stops the run before CTest reporting. CTest timeouts and `--fail-fast`
apply to the later CTest phase. They cannot stop preparation after an
individual case fails. CTest per-case timings show the reporting phase.
Use `--metrics` for end-to-end timings.

`--init-snapshot` prepares an Init header for eligible files without explicit
imports. `--lean-snapshot` prepares an `import Lean` header for eligible files
with that single import. Pass both switches to prepare both headers. The
runner uses the stage's Lean and a private temporary directory when CTest
selects enabled elab cases. The standard elab scripts decide which inputs
can reuse each header. To avoid unnecessary setup, the runner skips the
`import Lean` header if the first lines of all selected, enabled elab files
are readable and differ from `import Lean`. Existing CMake snapshot fixtures,
`--stock`, and `--list` skip runner-managed setup.

`--snapshot-cache DIR` requires Linux and Python 3.9 or newer. It opts into
reuse of runner-built header snapshots across invocations. Use a directory
owned by your user with mode `0700`.
The runner can create it if its parent exists. Treat its contents as trusted
local build artifacts and keep them separate from shared or untrusted data.
Each run still gets a private temporary directory. CMake-managed snapshots
keep their existing lifecycle.

The cache identifies the stage and records filesystem identities, sizes,
and nanosecond modification and change timestamps for the compiler, helper
scripts, shared libraries, and snapshot dependencies. It checks SHA-256
digests of cached snapshot and dependency files before reuse. Missing, stale,
or corrupt entries are rebuilt. Use a stable, fully built stage and avoid
modifying it during a run. Custom Lean paths or sysroots, loader settings,
and sanitizer overrides bypass persistence and build snapshots privately
for that run. The runner reports cache setup and access errors. Delete the
cache directory between runs to start fresh or reclaim its space.

`--workers` opts into a local experimental worker for the `elab` and
`elab_fail` piles. It requires Linux and a C compiler available as `cc`.
The runner builds the helper in a temporary directory. One server forks
a child per worker invocation, and CTest's `-j` controls concurrency.
The worker needs a CTest executable that passes the inherited transport
descriptor to its tests. Worker setup or transport errors fail the run.

Other piles and cases with init, before, or after hooks, custom Lean
arguments, or a different Lean executable use the normal test command.
Known cases that inspect process behavior, the executable path, or the
module search path also use the normal command. Worker children run from
the worker executable and include the stage library directory in their
Lean search path. Eligible cases keep the existing per-test output and exit
checks. Snapshot options can be used with workers. Use `--stock` when
investigating differences in process or module search behavior.
`--list` and `--stock` skip worker setup.

The optional metrics JSON includes elapsed wall time, child user and system
CPU time, peak child RSS in KiB, and the exit code. Wall time includes test
discovery, driver compilation, batch preparation, snapshot setup, cache
validation, and worker setup. Child CPU time excludes cache validation performed by the runner.
