# Task 12: root cause of the yada crash (`TMmesh_insert: Assertion 'sharerPtr' failed`)

Date: 2026-11-30. Host: Skysail (Intel i9-14900, 32 HW threads, gcc 11.4.0, Linux 6.8.0-136).
Code: branch `revision/parco-experiments`, base 8ddf536.
Raw data: `results/revision/yada_crash/Skysail/<label>[_<tag>]/` (not in git): `runs.tsv`, stdout of the
crashing runs, cores, `build.log`. The debug instrumentation used below (never committed) is saved as
`results/revision/yada_crash/Skysail/t12-debug-instrumentation.diff`.
Reproducer: `scripts/revision/repro_yada.sh <label> <runs> [threads=32]`.

## Read first

1. **The root cause is a latent ordering bug in STAMP yada. It is not in SwitchSTM and not in TinySTM.**
   yada stays correct only if an *encroached* element (a triangle with an obtuse angle opposite a
   boundary segment) is refined, which splits that segment, soon after a thread takes it from the work
   heap. If that refinement is delayed, the segment stays encroached while other threads insert
   circumcentres. Some of those circumcentres lie on the far side of the segment but outside its
   diametral circle. `TMgrowRegion` only checks the diametral circle, so it treats the segment as an
   ordinary border, and `TMretriangulate` builds triangles that cross the domain boundary. The mesh
   still has the right neighbour links, but its geometry is now invalid. Later, a cavity has a pinched
   border (one vertex on four border edges), an edge ends up in three new triangles, and the assertion
   fires.
2. **SwitchSTM triggers the bug because a parked coroutine holds the element it took from the heap.**
   Under laf (the published build, which orders by epoch-GC slot, see E2 §0), coroutines 1–4 of every
   thread start once, take one element, abort, and stay parked until the drain phase. 73–90 % of those
   elements are encroached, because the heap hands out encroached elements first. rnd parks for shorter
   times but much more often. maf never starts coroutines 1–4 in the first phase, so nothing is held and
   it never crashes. Plain TinySTM crashes too when holds become long: 1/30 runs at 128 threads on 32 HW
   threads, 10/20 when each thread holds its first 4 elements, and 4/4 **single-threaded** (deterministic)
   when every third encroached element is held back.
3. **Fix, committed:** a boundary-side test in `TMgrowRegion` (`stamp-master/yada/region.c`, STAMP
   application code only). It splits the segment first when the new point is on its line or beyond it.
   With the fix: laf 0/60 (was 17/60), laf_CI 0/60, rnd 0/60, suicide with held encroached elements 0/20
   (was 11/20), single-threaded hold 0/3 (was 4/4). The time is unchanged within noise. libstm and the
   policy 0–3 switcher are untouched. The fix changes yada's work slightly for **every** configuration
   (about 200 extra segment splits per run, +0.01 % mesh size), so all yada numbers must be rerun with it.
   `-DYADA_NO_BOUNDARY_FIX` restores the original code.
4. **Published yada numbers:** `tables/generate_csv.py` silently drops a run with no `Elapsed time`. The
   published yada means for laf, laf_CI and rnd are therefore over surviving runs: 55–75 % of runs on this
   host at 32 threads. The only trace is the `Samples` column.

## 1. Crash rate (Step 1)

Published builds (`simulation.py` flags, cmax 5, no debug flag), 32 threads, `repro_yada.sh`:

| configuration | crashes / runs |
|---|---|
| switch_laf | 5/20; second sample 17/60 |
| switch_laf_CI | 9/20 |
| switch_rnd | 5/20 |
| switch_maf | 0/20 |
| suicide | 0/20; second sample 0/100 |
| switch_laf, build B (STAMP also `-DEPOCH_GC`, layouts match) | 8/20 |
| switch_laf, `-g` debug build | 7/42 |

Every crash is the same assertion (`mesh.c:229`, or line 244/247 in the instrumented builds). E2 reported
"0 of 12 maf/rnd runs". That sample was too small: rnd crashes about as often as laf.

## 2. Backtraces (Step 2)

Published build (core `switch_laf/core.run6.*`, no `-g`):

```
#6  __GI___assert_fail (assertion="sharerPtr", file="mesh.c", line=229, function="TMmesh_insert")
#7  TMmesh_insert ()
#8  TMretriangulate ()
#9  TMregion_refine ()
#10 process ()
#11 aco_save_fpucw_mxcsr ()      <- libaco coroutine entry; the crash runs on a coroutine stack
```

Four `-g` cores (`switch_laf_g_part1/core.run3`, `switch_laf_g/core.run{8,10,11}`), analysed with
`gdb -batch -x core.gdb` (bt, info threads, plus libstm-layout reads of `cur_cor`/`cor_array`). All four
have the same shape:

```
#7  TMmesh_insert (meshPtr=..., elementPtr=<new triangle>, edgeMapPtr=...) at mesh.c:229
#8  TMretriangulate (elementPtr=E, ...) at region.c:229        <- TMMESH_INSERT of a new triangle
#9  TMregion_refine (regionPtr=..., elementPtr=E, ...) at region.c:364
#10 process () at yada.c:230                                    <- the refine transaction
```

| core | crashing coroutine | its abort_count | coroutines 1–4: is_end / abort_count | E->isGarbage / isReferenced | numProcess |
|---|---|---|---|---|---|
| part1 run3 | 0 | 1584 | 0,0,0,0 / 1,1,1,1 | 0 / 1 | 288 |
| run8 | 0 | 2117 | 0,0,0,0 / 1,1,1,1 | 0 / 1 | 475 |
| run10 | 0 | 1754 | 0,0,0,0 / 1,1,0,1 | 0 / 1 | 255 |
| run11 | 0 | 8427 | 0,0,0,0 / 1,0,1,0 | 0 / 1 | 3104 |

In all four cores the crash happens during the first phase (no coroutine has finished, and
`thread_barrier_exist` is false), in coroutine 0, while it refines a live element. In the same thread,
coroutines 1–4 have aborted at most once each and are parked. The other 31 threads are busy (malloc,
`stm_store`, `jsw_avlinsert`, and so on) or wait on the libc lock that `abort()` takes. So the crashing
transaction is a normal one. The question was what corrupted the mesh before it ran.

## 3. Hypotheses (Step 3)

All experiments are switch_laf at 32 threads unless noted. Each changes one thing, through a debug-only
`-D` flag passed as `STAMP_CFLAGS` (it reaches both libstm and STAMP).

| | hypothesis | experiment | result | verdict |
|---|---|---|---|---|
| (a) | Per-thread state that the coroutines of one thread share | grep: yada and the STAMP lib it uses never call `thread_getId()`; the binary's TLS is only libaco, `cur_cor`, `cor_array` and the stat counters. Decisive: the crash reproduces **without coroutines** (rows S2–S5 below) | 10/20 plain TinySTM; 4/4 single-threaded | **ruled out** |
| (b) | Shared `static int decision` race (E2 §4(f)) | `static __thread int decision` in `switcher_decide` (`-DDBG_TLS_DECISION`) | 13/60 (base 17/60) | **ruled out** |
| (c) | `coroutine_t` layout mismatch (E2 §4(h)) | build B, where STAMP also gets `-DEPOCH_GC` | 8/20 (base 5/20) | **ruled out** |
| (d) | Epoch-GC reclamation with parked coroutines | no memory is ever reused: `TM_FREE` and `P_FREE` are no-ops and `epoch_free` never frees (`-DDBG_NOFREE_TM -DDBG_NOFREE_P -DDBG_GC_LEAK`) | 19/60 | **ruled out** |
| (e) | Latent STM opacity issue exposed by long parks | V: at the failing insert, re-validate the transaction's whole read set (`-DDBG_VALIDATE_ON_ASSERT`). R: on the failure, `TM_RESTART()` instead of asserting, and run `mesh_check` at the end | V: 9/9 crashes have a fully valid read set (changed=0, locked=0; start/end within about 100 clock ticks of now). R: 18/20 complete with a valid mesh. In 1/20 the same cavity re-failed on every retry once the other threads were idle (livelock, killed). In 1/20 the run finished after 69,871 restarts with `Final mesh is INVALID`. Also reproduces single-threaded (S5) | **ruled out**: the transaction sees a consistent snapshot, and that snapshot is already corrupt |

The wrong state is therefore **committed** mesh state, and it appears without coroutines and without
concurrency. The next experiments locate it.

### 3.1 What kind of corruption

- **Combinatorial post-check** (`-DDBG_POSTCHECK`): after every `TMretriangulate`, inside the
  transaction, each new triangle must have exactly 3 neighbours and no garbage neighbour. Result: 0
  violations in 12 laf runs (3 of them crashed) and 46 suicide runs. The neighbour links stay closed, so
  the defect is geometric.
- **Cavity dump** (`-DDBG_DUMP`): before `TMretriangulate` changes anything, check whether the cavity
  border is a simple cycle (every vertex on exactly 2 border edges). If not, dump the centre, the cavity
  and the border neighbours with `%.17g`, then abort. 4/12 laf runs dumped. In every dump one vertex lies
  on 4 border edges (for example 12 edges and 11 vertices). Exact rational arithmetic on the complete dump
  (`run8`, 10 cavity elements): all 10 cavity triangles strictly contain the new point in their
  circumcircle, and all border neighbours strictly exclude it. The double-precision decisions agree with
  the exact ones. **So the predicates are correct, and the pinched cavity means the mesh was already
  invalid.** A valid Delaunay mesh cannot have a pinched cavity.

### 3.2 Delayed refinement of popped elements, without SwitchSTM

New debug option `-DDBG_STASH` in `process()`: a thread keeps some popped elements, still marked
referenced, and refines them only when the heap is empty (or after K more pops). This mimics a parked
coroutine. All rows use **suicide, i.e. plain TinySTM**, CONFIG `SWITCH_STM=0`:

| row | variant | crashes / runs |
|---|---|---|
| S0 | suicide, published build, 32 threads | 0/120 |
| S1 | suicide, published build, **128 threads on 32 HW threads** (OS preemption makes holds long) | 1/30 |
| S2 | each thread holds its first 4 popped elements until the heap is empty | 10/20 |
| S3 | same, only **encroached** elements are held | 11/20 |
| S4 | same, only **non-encroached** elements are held | 0/20 |
| S4b | holds 4 elements but releases each after 8 more pops (short holds) | 0/20 |
| S5 | **1 thread**, every 3rd encroached element held (up to 128) | 4/4 (deterministic) |
| S5b | 1 thread, other subsets (every 1st/2nd/5th/7th; 128 or 1024 held) | 0 crashes (one deterministic sample each) |
| S6 | 2 threads, the first 64 encroached elements of each thread held | 3/4 |

(The suicide debug build with validate and post-check also crashed once in 46 runs; that transaction had
aborted 19 times before.)

Holding encroached elements is enough to cause the crash, even with one thread. Holding non-encroached
elements, or holding briefly, is not.

Under laf (`-DDBG_FIRSTPOP`), each coroutine's first popped element: coroutines 1–4 took 99–106 first
elements per run, of which 77–93 (73–90 %) were encroached. That is the element they then hold while
parked. The input has 39 encroached elements initially, and refinement near the boundary keeps creating
more. Under rnd, 86–111 of 128–132 were encroached.

### 3.3 The mechanism: new points beyond a boundary segment

Debug counter (`-DDBG_FARSIDE`) in `TMgrowRegion`: a boundary segment borders the region (it is not in the
circle), and the new point is on the segment's line or on the far side of it from the region's triangle.
Such an insertion creates triangles across the boundary. Counts per completed run:

| configuration | far-side insertion attempts per run (min–max, mean) |
|---|---|
| suicide | 0–317, 71 |
| suicide + held encroached elements (S3) | 395–2071, 1242 |
| switch_laf | 123–444, 249 |

Holding encroached elements raises the far-side insertions by about 17×. That fits the standard
Delaunay-refinement argument (Ruppert): circumcentres stay inside the domain only while no segment is
encroached, which is why yada's heap hands out encroached elements first. This is the textbook argument,
not something measured here. What was measured is the counts above and the effect of blocking these
insertions (§4). Even plain suicide makes some far-side insertions and usually survives. A crash needs one
of them to produce a pinched cavity later, and the probability rises with their number.

## 4. Root cause and confirmation (Step 4)

**Root cause.** yada's `process()` takes an element from the work heap in one transaction and refines it
in later ones, and the element stays referenced in between. Correctness silently depends on encroached
elements being refined soon after they are taken, because `TMgrowRegion` only detects encroachment by a
segment's diametral circle and never checks which side of a bordering segment the new point is on. When
an encroached element is held for long, circumcentres of other triangles are inserted across its
still-unsplit boundary segment. The mesh becomes geometrically invalid. A later cavity is pinched, and
`TMmesh_insert` finds an edge shared by three triangles. SwitchSTM's parked coroutines hold elements for
long periods: laf until the drain, rnd for shorter times but often. That raises the crash rate from
about 0 (suicide, 32 threads) to 25–45 % per run.

**Minimal confirming change** (`-DDBG_FARSIDE_FIX`, then committed as the fix): when the new point is on
or beyond a bordering boundary segment, return that segment as encroached so that it is split first. This
is the same path yada already uses for segments whose diametral circle contains the point.

| configuration | without fix | with fix |
|---|---|---|
| switch_laf | 17/60 | **0/60** (debug flag) and **0/60** (committed code) |
| switch_laf_CI | 9/20 | **0/60** (committed code) |
| switch_rnd | 5/20 | **0/60** (committed code) |
| switch_laf build B | 8/20 | **0/20** (committed code) |
| switch_maf | 0/20 | 0/20 (committed code) |
| suicide, 32 threads | 0/120 | 0/20 (committed); 0/20 (debug flag) |
| suicide, 128 threads | 1/30 | **0/30** (committed) |
| suicide + held encroached elements (S3) | 11/20 | **0/20** |
| 1 thread, held encroached elements (S5) | 4/4 | **0/3** |
| switch_laf with `-DYADA_NO_BOUNDARY_FIX` (original code restored) | — | 5/20 (the crash comes back) |

`mesh_check` (enabled with `-DDBG_MESH_CHECK`) reports `Final mesh is valid.` in 5/5 laf runs with the fix.

Cost of the fix (completed runs, 32 threads):

| configuration | elapsed time, s (mean ± sd) | final mesh size | elements processed |
|---|---|---|---|
| suicide, original (20 runs) | 1.035 ± 0.023 | 2,841,907 | 491,067 |
| suicide, fix (20 runs) | 1.037 ± 0.028 | 2,842,193 | 491,088 |
| switch_laf, original (43 survivors of 60) | 0.902 ± 0.025 | | |
| switch_laf, fix (60 of 60) | 0.897 ± 0.023 | | |

The guard fired 0–2183 times per suicide run (mean 198).

## 5. Fix (Step 5)

Committed, because it touches only STAMP application code. `tinySTM/` is untouched, so libstm and the
preprocessed policy 0–3 switcher are byte-identical.

`stamp-master/yada/region.c`:
- new `static bool_t isBeyondSegment(segment, triangle, point)`: the sign of the point's orientation
  relative to the segment, compared with the sign of the triangle's third vertex. Computed in
  `long double`, so it is not exact. A point exactly on the line counts as beyond.
- in `TMgrowRegion`, in the "element borders region" branch: if `!isBoundary`, the neighbour is a segment,
  and `isBeyondSegment(...)` holds, `return neighborElementPtr`, i.e. split the segment first.
- both are inside `#ifndef YADA_NO_BOUNDARY_FIX`, so the original code can be rebuilt with
  `-DYADA_NO_BOUNDARY_FIX`.

## 6. What this means for the published yada numbers

- `tables/generate_csv.py` (`parse_log_files`) cuts each log into one chunk per benchmark run and does
  `if not time_match: continue`. A run that crashed before printing `Elapsed time` is **silently
  dropped**, and the mean and std are computed over the remaining runs. The only trace is the `Samples`
  column. yada prints `Elapsed time` only after the parallel phase, and every crash observed here happens
  during it.
- On this host at 32 threads, 55–75 % of laf, laf_CI and rnd runs survive. If the published runs crashed
  at similar rates, their yada means are over the survivors, and the survivors are not a random sample of
  the runs. The size of that bias is unknown. No published logs are on this machine, so the `Samples`
  counts behind the paper's yada figures could not be checked. That is worth doing.
- The 13 laf survivors that were checked all pass yada's own `mesh_check`. But `mesh_check` checks
  neighbour links, angles and element count, not geometric overlap. Completed runs still contain far-side
  insertions (laf 123–444 per run, plain suicide 0–317). So even surviving runs, in every configuration,
  measured a benchmark that sometimes inserts triangles across the boundary.
- At 128 threads (the EPYC profile), plain suicide already crashes when oversubscribed (1/30 here). With
  more threads and coroutines the unfixed benchmark will crash more often. **All yada runs for the
  revision (E8 and the other EPYC runs) should use the fixed `region.c`, for every configuration.** The
  fix does not change the elapsed time measurably on this host.
