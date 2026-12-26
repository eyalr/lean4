# Lean kernel application checking · review notes

[Upstream master](https://github.com/leanprover/lean4/commit/fab9f898ebb0c54c5a8db112db256899264ea05c) · [Combined diff](https://github.com/eyalr/lean4/compare/fab9f898ebb0c54c5a8db112db256899264ea05c...aa8e27eda6e090373aa0d6586cf2d2efb49acf72)

Both patches apply independently on fab9f898. Applying them in either order gives the combined tree d72de3c198f3ba3ae8987f3621ef84c724943888. These notes live on a separate branch. No upstream submission has been made.

## Draft RFC — reducing kernel application overhead

Could we reuse the application nodes already collected during kernel checking to supply pending substitutions? The current second buffer takes ownership of arguments for the duration of a synchronous traversal. Keeping the original owners alive lets us avoid these copies while retaining the same shared-prefix cache boundary.

A separate change eliminates a temporary std::function at the Lean/C++ exception boundary. Is the additional native code size worth the cheaper dispatch? Would maintainers prefer a single generic substitution path over shortcuts for closed domains and covered variables?

Both proposals have targeted performance evidence. Measurements on a larger Mathlib subset remain inconclusive. Feedback on the ownership argument, acceptable code size and representative benchmarks would help determine whether to proceed.

## Draft PR 1 — perf: borrow pending arguments from kernel application spines

[Review the independent patch](https://github.com/eyalr/lean4/compare/fab9f898ebb0c54c5a8db112db256899264ea05c...29764c9075be1b390f7694c178eab1e683d61ee3)

Reuse the spine already collected by the kernel. Keep the input application and current function type alive while borrowing nodes and Pi bodies. The pending slice starts with the most recent argument, as required for de Bruijn substitution. Instantiate before reducing to expose another Pi, then start a fresh slice. Borrow closed domains and covered variables at offset zero. Use the existing substitution visitor for composite domains and the result.

Preserve shared-prefix stopping and the checked versus inference-only distinction. Checked applications still infer each argument's type and check definitional equality. Exercise partial and complete dependent applications, reductions exposing more binders, shared prefixes, overapplication, and every single-position corruption at widths 33, 63, 64, 65 and 66.

## Draft PR 2 — perf: deduce the kernel exception adapter's callable type

[Review the independent patch](https://github.com/eyalr/lean4/compare/fab9f898ebb0c54c5a8db112db256899264ea05c...e81aac90dad23d49a18b5d6ab631338fe9840074)

Call each lambda directly by deducing its type while retaining the explicit result type. The adapter invokes each callable synchronously and stores none. Preserve the success wrapper, catch order and exception constructors. Test kernel checks and declaration insertion, including the environment, local context, offending application and types returned on failure.

## Independent soundness reviews

The spine review traced ownership through substitution, reduction and return. The input owns the borrowed nodes, the current type owns the Pi bodies until substitution completes, and the result retains its referent. The bound-variable shortcut only applies to covered variables at depth zero. Resource use and reference-count-sensitive cache decisions can still change. The adapter review checked all seven callers, result ownership, exception order and payloads. No soundness defect was found. This is a source audit and empirical validation. It provides no formal proof or sanitizer coverage.

Each standalone release revision was relinked from its affected objects and matching stage1 artifacts. The executable revision and library resolution were checked. Each passed its own committed test and both external probes. Coverage included 291 malformed argument positions, dependent substitution and reduction, proof irrelevance, success and error payloads, cancellation and budget exhaustion. The budget probe reported 133 as the lowest successful setting in both standalone runs. Physical exhaustion and every C++ exception subtype were not exercised.

## Combined regression results

The combined stage1 release ran all 5,363 registered CTest cases with verification enabled, five jobs, two Lean threads and a 480-second timeout. 5,341 passed initially. Fourteen more passed on serial retry with a 1,800-second timeout. The async race test passed with the thread override removed, bringing the confirmed CTest count to 5,356.

- The unchanged Lake cacheTransfer fixture passed separately after relinking with LEAN_PLATFORM_TARGET set to x86_64-linux-gnu from cc -dumpmachine. The original GCC configuration left that value empty.
- async_dns, networkInterfaces and uv_net_addr_conversions produced matching failures on master and the candidate.
- Lake builtin-lint, pkg/code_quality_log and pkg/frontend exited 137. The host went offline during the final low-memory retry. These three remain unresolved.

## Benchmark comment

These comparisons use the combined changes. They cannot attribute a gain to either patch alone. An earlier six-order comparison on the same base measured median paired CPU reductions of 17.6% on wide dependent checks, 19.3% on wide shared-prefix checks and 11.7% on short invalid checks. The combined library grew by 10,048 bytes of .text under GCC 14.2.

The expanded workload used leanprover/downstream-lean4 at 4be5f4e711c9bbe021e65a99afe403124db269e9, built locally with the master toolchain and artifact caches disabled. Both frozen release builds report the base revision because the candidate was applied locally. Its full diff matched the combined branch byte for byte. SHA-256 of libleanshared.so:

- Master — 5774fa448e6f81c2a45c8ad6166e80728fe9d92d4a955b846a0add31bd267465
- Combined — 4b683ab4da419f64a47614c6d7d211b49f49b686b0827e372a8dd61a9ebede9e

Runs were adjacent on logical CPU 2 with balanced order on a shared Linux host. Each figure below is a median of paired combined/master ratios expressed as a change. Negative is lower. The raw range covers all complete pairs.

| Workload | Pairs | CPU | CPU range | Peak RSS | RSS range |
|---|---:|---:|---:|---:|---:|
| Eight source files | 6 | +4.6% | −8.2% to +17.5% | −1.1% | −4.5% to +0.1% |
| Same files, repeat | 6 | −6.7% | −19.3% to +463% | −1.9% | −10.3% to +0.1% |
| Native kernel replay | 4 | −7.2% | −17.4% to +15.1% | −0.08% | −1.9% to +2.4% |

Source CPU sums user and system time across eight processes in each round. RSS takes the largest process peak. The files were Algebra.Ring.Basic, Algebra.Group.Units.Basic, Algebra.Order.Group.Basic, Order.Interval.Set.Basic, Order.Hom.Basic, Data.Int.Basic, Data.Option.Basic and Logic.Equiv.Basic under Mathlib. The combined version won six of twelve rounds. The two runs disagree, and the second experienced severe paging. RSS under pressure is also sensitive to page eviction.

Native replay combined these roots with Algebra.Group.Basic, Data.Nat.Basic, Tactic.Simps.Basic, Basic.Logic.Basic, Order.Defs.LinearOrder, Algebra.Group.Monoid, Data.Set.Defs, Logic.Function.Basic, Tactic.DepRewrite, Tactic.GCongr.Core, Tactic.Linter.UnusedTactic and Tactic.Translate.Core. The closure grew from 111 to 259 Mathlib modules. Each repetition replayed 25,078 safe, nonpartial declarations and compared the results with the imported constants. All 24 completed repetitions agreed on declaration count and name digest 12311611383861532037. Each process reports median thread CPU over three replays, excluding import and validation. Peak RSS covers the entire process. The interpreter attempt was abandoned under memory pressure. The native fifth pair was interrupted twice, leaving four of six planned pairs.

| Pair | First | Master CPU ns | Combined CPU ns | Master RSS KiB | Combined RSS KiB |
|---|---|---:|---:|---:|---:|
| 1 | Combined | 8699167964 | 8849933624 | 1687568 | 1656164 |
| 2 | Master | 9982714546 | 8381345012 | 1669600 | 1709520 |
| 3 | Combined | 13036448860 | 10767601034 | 1631060 | 1651204 |
| 4 | Master | 9507163984 | 10939138961 | 1659320 | 1636128 |

The combined version won two of four replay pairs. The host went offline before the local logs and harnesses could be archived. Repeat on an isolated host with memory headroom, including each change individually, before claiming a Mathlib speedup or ruling out regressions.
