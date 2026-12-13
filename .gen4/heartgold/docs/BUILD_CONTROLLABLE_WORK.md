# Work we control in the build

The build goal is to eliminate repeated:

- File discovery and path resolution.
- Parsing descriptions into separate objects.
- Reconstruction of dependency and ownership relationships.
- Hashing of overlapping inputs.
- Publication of intermediate files for another stage to consume.

Prepare one authoritative input snapshot and compact shared data, then pass it
directly between stages. Preserve correctness and validation. There is no fixed
total-build-time target. Repository consolidation is a separate task.

Historical trace directories named below are retained, with their original
repository-relative paths, inside the original HeartGold Silicon
`data silo/build-history.tar.gz`. Its README describes selective restoration.
Current validation logs remain in `build/game/logs/`.

We can optimize the data and coordination around compilation without claiming
that we can make Clang's frontend, LLVM code generator or the system linker
execute their existing workload faster. We control their inputs, invocation
frequency and batching. First-party analysis and asset code are also ours, but
timings that include LLVM internals must be split before claiming savings.

Measured source: cold trace `build/game/logs/run-trace-1795835202837526000`.
The native stage took 97.392 seconds. Tests and test-proof publication are
separate stages. Inclusive/process times below overlap and cannot be summed.

## Directly owned data work

| Work | Existing evidence | Code we can change | Concrete lever |
| --- | --- | --- | --- |
| Native IR fingerprints and receipt publication | **2.215 s wall**, publication phase | `compiler/guest32/closure.py:semantic_slots_census` | Hash each unchanged input once per run; batch receipt construction and writes; avoid rereading the receipt just written |
| Dependency-path resolution | **5.126 summed member-seconds**, concurrent | `semantic_slots.py`, `incremental.py:dependency_paths`, frontend dependency handling | Parse/normalize each distinct dependency once per immutable snapshot; index virtual-to-real paths |
| Member fingerprint/receipt work | **5.788 summed member-seconds**, concurrent; overlaps 2.215 s wall above | `semantic_slots.py`, `incremental.py` | Share verified file digests; reduce duplicate stat/read/hash/JSON work; preserve mutation detection |
| ABI setup | **1.327 s**, first-party setup phase | `semantic_slots.py` | Build source/command/tool indices once; avoid repeated path and environment normalization |
| Final IR verification | **0.290 s** | `semantic_slots.py` | Reuse current-run immutable evidence where equivalent; avoid duplicate scans |
| Assembly-data preparation | **84 calls**, median **131 ms**, **11.321 process-seconds inclusive** | `cmake/native_assembly_data.py`, `native_data_ir.py`, `native_storage.py` | Batch files; index records/relocations; avoid repeated suffix scans and emitted-prefix size calculation. Any compiler child stays excluded from savings |
| Source transformations | **0.758 s inclusive** | `native_source_batch.py`, `native_sources.py`, adaptation modules | Read/transform/publish in one batch; avoid parsing unchanged input multiple times |
| Data/ABI generation helpers | Individual rules about **0.08–0.65 s**; exact commands in ledger | `dwc_native_data.py`, `native_wifi_constants.py`, `native_wifi_bss_safe.py`, `native_dwc_download_data.py`, `native_hash1.py`, `native_wvr_arm7.py`, guest data/member generators | Consolidate Python startup, shared parsing and output writes; isolate any downstream compilation |
| Provider catalogs/import ownership | Overlay link-contract rule **5.394 s inclusive** | `native_overlay_link.py`, `native_provider_registry.py`, `guest32_closure.py` | Build ownership indices once; consume bulk symbol inventories; avoid redundant JSON/catalog reads. This rule includes tool work, so 5.394 s is not all removable |
| File movement between workspace and publication | **Not separately timed** | `discovery.py:compile_frontends`, `publish_object`, `publication.py:relocate/publish`, `archive.py` | Avoid copying and reserializing the same bytes multiple times; keep transactional publication and independent mutable files; investigate APFS clones where appropriate |
| Provider receipt validation/publication | Per-member metrics available; no single isolated wall total | `incremental.py`, `finish_cache.py`, `publication.py` | Share file snapshots within a run; batch writes; avoid full-tree rescans and path rebasing where layout can stay stable |
| Binding output generation | **0.514 s traced**, includes external inspection | `native_overlay_bindings.py` | Existing batched inspection retained; further reduce parsing/string-building/serialization after separating tool cost |
| Preflight section validation | Earlier isolated batch **2.4 ms**; current bindings rule includes it | `native_overlay_preflight.py` | Already direct in-process checks; retain as an example of the target behavior |
| Asset transformations/staging | Text **0.691 s**, graphics **1.369 s**, data **0.772 s** | `compiler/assets/`, asset plan generators | Batch parsing and writes, deduplicate input reads, avoid intermediate conversions; retain all declared outputs |
| Asset-plan JSON string construction | **29,983 calls**, **0.856 s outside nested CMake commands** | `cmake/assets/native_assets.cmake` and helper definitions | Serialize whole plans once rather than constructing JSON through many CMake calls |
| Asset-plan array construction | **4,111 calls**, **0.243 s outside nested commands** | Same CMake asset-plan path | Batch list/array encoding; avoid repeated growing-string operations |
| Test-proof file inventory/hashes/serialization | **8.037 s stage**, **7.991 s outside observed child intervals** | `cmake/profile_build.py:test_proofs_files/test_proofs_measure/test_proofs_perform` | Profile traversal vs hashing vs serialization; batch independent file work; avoid repeated full-tree metadata walks. This is after CTest, not part of the 97.392 s native stage |
| Runner source/pin checks and reporting | **2.305 s between measured stages**, mixed | `cmake/profile_build.py`, `build_trace/` | Separate required checks from inventory/report overhead; avoid repeated scans and expensive reporting on the production path |
| Trace record generation | Thousands of wrappers, separate from production | `trace_build.py`, `build_trace/sitecustomize.py`, `resources.py` | Reduce observer launches and record I/O. Report this as instrumentation improvement, not production compilation speedup |

## We control the calls, not the external computation

| External work | Observed repetition | Lever we own |
| --- | --- | --- |
| Symbol inspection (`llvm-nm`) | **294 calls**, **5.241 process-seconds** | One bulk request instead of one request per object; preserve exact artifact/owner validation |
| LLVM `opt` | **111 calls**, **2.743 process-seconds** | Batch modules/requests and remove duplicate passes where semantics permit; actual LLVM pass execution is not presumed removable |
| `ar` / `ranlib` | **156 + 156 calls**, **3.282 + 2.609 process-seconds** | Remove redundant index/utility launches, consolidate archive publication where graph semantics allow; archive format and indexing remain required |
| CMake utility commands | **469 calls**, **5.570 process-seconds** | Reduce redundant rm/touch/copy commands and per-file shells |
| Clang invocations | Exact command list in ledger | Prepare arguments/inputs once, batch independent actions, remove duplicate work; count actual frontend/backend execution separately |
| Native object compiler launcher | **1,260 calls**, median **108 ms inclusive** | Reduce per-object Python/approval/hash/depfile overhead in `semantic_slots.py:launch`; its **137.128 process-seconds includes compilation**, not available savings |
| Toolchain/package discovery | PkgConfig **0.924 s** across 6 execute_process calls, plus other explicit module calls | Avoid duplicate discovery and repeated subprocesses; retain required checks |
| Pinned upstream asset tools | Every invocation classified in CSV | Improve plan preparation and batching around the tools; do not count their internal computation as owned first-party work |
| Native CMake graph generation | **3.740 s outside nested commands** | Simplify our declared graph/inputs; CMake's generator implementation is external |

## Mixed timings requiring a split

These are locations we control in part, not budgets of removable overhead:

- **IR preparation: 5.056 s** includes fresh prefix/PCH compilation. Own flags,
  dependencies, grouping and snapshots are controllable; Clang PCH execution is not.
- **Guest state proof: 2.419 s inclusive** includes first-party input selection,
  hashing, parsing and comparison, plus compiler/storage-contract execution.
- **Provider codegen and publication: 4.209 s** includes actual LLVM code generation
  and first-party copying/receipts/publication.
- **Overlay frontend/lowering/codegen/archives: 2.795 s** is similarly mixed.
- **ABI analysis: 1.148 s** contains our analysis implementation and LLVM APIs;
  optimize our traversal/data structures only after identifying their cost.

## Complete classification and scope

`controllable-work.csv` in the trace directory classifies **all 231 observed
operation families**, representing **all 13,222 rule/child records**, with no
unclassified family. Each row includes phase, ownership boundary, frequency,
inclusive timing, outside-child timing where available, an example command and
an actionable lever. It includes both slow and already-fast work, and keeps
CTest harness/fixture work separate from native production work.

`controllable-configure.csv` classifies every source-location aggregate covering
**all 1,032,375 CMake commands/scopes** as our script/data, an external module
whose calls we control, or native CMake engine work. The underlying complete
configure ledger retains every command and its arguments.

Bootstrap is separately measured at **2 s** with shell precision. `build.sh` owns
its shell coordination and repeated discovery requests; brew/uv installation and
external tool execution are not assumed reducible to milliseconds. Source audit,
final symbol/architecture checks and optional runtime diagnostics are separately
listed in the parent inventory; their scripts and call frequency are ours, while
external tool/runtime work remains distinct.

This classification covers every recorded operation and every executed build
action. It does not assert that every directly owned routine is slow, or that
inclusive timings are available savings. Untimed file movement and opaque
substeps are explicitly marked rather than assigned compiler time.

## Implemented overhead reductions

Work log: `build/game/logs/overhead-reduction/`.

- Overlay contract generation now passes all archives and resident consumers to
  the existing native bulk symbol reader. The production CMake rule declares its
  lowerer dependency. Input hashes are validated before and after publication.
  Replaying the same complete contract action took **4.127 s before, 0.372 s
  after**; **355 contract/interface/registry files were byte-identical**. Seven
  provider-inventory tests passed, including strong/weak ownership and mutation
  checks. These warm action timings are separate from the cold stage comparison.
- Native receipt construction no longer creates a `Path` for every cached header
  fingerprint. It also returns the input map already used to create the receipt,
  removing a receipt-file read and JSON decode per translation unit. Per-object
  approvals and complete content-based input validation remain required.
- Proof inventory now retains `scandir` file metadata through the initial hash
  check instead of discarding it and issuing repeated file-type/symlink/stat
  queries. Hashing still verifies identity after reading changed content. All
  **40,556 input paths and their traversal order matched the original walk**.
  Warm inventory/validation scan: **0.571 s before, 0.320 s after**. Five evidence
  regressions passed (changes, additions, deletion, retained publication and
  explicit full-test behavior). This is not a claim that the entire earlier
  8-second proof stage is now 320 ms.
- Native assembly-data layout computes record ends in one reverse pass and
  partitions relocation entries in one forward pass per section. It removes
  record-suffix slicing, two whole-relocation-table scans per record, and their
  repeated dictionary construction. All **68 reviewed production recipes**
  matched their previous results. Same-process recipe evaluation was **0.268 s
  before, 0.223 s after**; this excludes interpreter/process overhead. The
  canonical native-data regression passed 17 tests.

The cold build uses the same `build/game` after cleanup, with runtime inputs
preserved and hash-verified outside it. Its trace and full-suite results are
recorded alongside this work; smaller action times are not added as elapsed
cold-stage savings because parallel work overlaps.

The next reductions use `cmake/native_assembly_batch.py` and remove redundant
standalone verification in `compiler/guest32/image.py`:

- Assembly recipes are now grouped across selected overlays and emitted by one
  interpreter per bounded group (up to 128 recipes). The current corpus uses
  **two launches instead of 84**. Warm serial replay of all original generation
  commands took **7.792 s**, versus **0.633 s** for the two batches, with all
  **84 outputs byte-identical**. Recipes are all rendered/validated before any
  output is published. Atomic per-file replacements preserve unchanged content;
  CMake touches the group's outputs on a successful regeneration. Consequently
  an edit/deletion can rebuild a group of up to 128 recipes rather than one
  recipe; the cold-build grouping is intentional for this fixed corpus.
- The lowerer already calls LLVM `verifyModule(Out)` and fails before writing
  `native.ll`; it checks stream errors after emission. Content receipts validate
  reused outputs. The separate per-member `opt -passes=verify` calls duplicated
  that validation and were removed; in-process verification remains mandatory.
- The first cold native stage after the earlier changes measured **94.5 s**, vs
  the 97.392 s inventory baseline. Its full suite caught an isolated fixture
  missing the newly required lowerer target (133/134 passed). The fixture now
  imports the canonical tool, and its focused incremental regression passed.
  The final cold run includes this fix and the later assembly/verification changes.
- Three new assembly-batch tests cover missing-output recovery, unchanged-output
  timestamps, duplicate/escaping output rejection, and validation failure before
  publication. All passed. Source graph and overlay manifest tests also passed.

### Final cold result for these changes

Trace: `build/game/logs/run-trace-1795836787992218000`.

| Measurement | Inventory baseline | Final cold run |
| --- | ---: | ---: |
| Native stage | 97.392 s | **90.657 s** |
| Native receipt publication | 2.215 s | **1.858 s** |
| Test-proof publication stage | 8.037 s | **7.366 s** |
| Executed Ninja actions | 2,328 | **2,246** |
| Native-stage llvm-nm invocations | 294 | **17** |
| Native-stage opt invocations | 111 | **3** |
| Assembly generation script invocations | 84 | **2** |

The cold native stage was **6.736 seconds shorter** in these runs. All **134
CTests passed**; the new batch tests also passed separately. All **2,246/2,246
executed actions mapped (100%)**, with zero unmatched. Native and guest frontend
reuse counts were both zero, and initial state records no cache or executable.
The full managed build/test runner reported 177.7 seconds. Native compilation
and remaining coordination still take seconds; this result does not claim the
whole overhead budget has reached milliseconds. Structured comparisons and
isolated warm action measurements are retained in
`build/game/logs/overhead-reduction/results.json` and its sibling reports.

## Second optimization round: process boundaries and shared data

The round covers the remaining launcher, receipt, file-publication, archive,
asset, source-adaptation, CMake-serialization and proof-publication paths.

- `compiler/guest32/native_object.cpp` is a lightweight, standalone launcher;
  CMake uses it for the 1,260 production object actions. It loads neither Python
  nor Clang libraries. It checks the versioned per-object approval's normalized
  arguments/source, hashes the approved IR, invokes the same Clang codegen
  command, and emits the original depfile and transformed-object receipt fields.
  The launcher's own binary identity is a per-object dependency. Python remains
  the reference implementation and handles nonproduction compiler fixtures.
- The first attempt reused the existing Clang-linked executable, but its library
  startup erased most of the gain (32 checks: Python 0.975 s, Clang-linked native
  0.935 s). The standalone executable took **0.220 s for the same 32 checks**,
  about **6.9 ms each**. The check-mode benchmark includes argument/IR validation
  and process startup, not compiler execution. At 1,260 calls, the difference is
  about 30 accumulated process-seconds; parallel overlap prevents converting
  that directly into elapsed savings.
- Native launchers write the actual child Clang PID, command and monotonic start/
  finish interval into the existing trace format. Tests verify command/object
  parity, changed-command rejection, missing/corrupt IR rejection, output receipt
  hashes, dependency escaping and trace clock compatibility.
- Static archives now use `ar qcs`/`ar qs`; the creating command emits the index.
  CMake still removes the previous archive first. The traced native stage has
  **156 ar calls and zero standalone ranlib calls**, compared with 156 of each.
- `frontend_prefix.py` returns the parsed dependency list when rewriting a
  depfile. The census consumes that list directly, removing a second file read
  and parse. Per-object receipts remain content validated and independently
  published.
- `artifact_io.py` uses independent APFS clones with a portable copy fallback.
  Fresh outputs clone directly into their final name; replacements use temporary
  files and atomic rename. A benchmark caught the initial temporary-file path
  costing more than plain copying, so that extra work was removed for fresh
  files. On 645 real IR files (98.4 MB), direct clones took **69–70 ms**, versus
  **96–110 ms** for copying. Tests verify independent inodes/mutations and
  preservation of an existing destination on fallback failure.
- Publication rebasing now walks directory entries, filters extensions before
  file inspection, and encodes the old/new paths once. It preserves receipt
  invalidation, byte-only text rewriting and transactional directory publication.
- `compiler/assets/io.h` replaces byte-at-a-time stream iteration with sized bulk
  reads and stream-based SHA hex formatting with fixed nibble lookup. Asset
  transformations, payload formats and required output ownership remain the same.
- CMake manifest quoting has a fast path for ordinary JSON-safe paths/flags;
  unusual strings retain the full escaping path. Twelve explicit empty/plain/
  escaped/control/Unicode cases matched JSON decoding expectations.
- Native source preparation canonicalizes each declared path once and calls a
  batch rendering entry point with those validated paths. The ordinary rendering
  API retains its path checks. New profiles separate render, input hashing and
  publication instead of presenting an opaque source-preparation window.
- Test-proof serialization uses the native JSON encoder and one buffered write.
  The same full receipt serialized in **29 ms**, versus **91 ms** using iterative
  `json.dump`, with identical content.
- Fresh-test proof publication additionally uses one native parallel fingerprint
  request, with content hashes and before/after identity checks. Warm proof reuse
  keeps the existing Python early-exit validation. All file paths are retained;
  native results must cover the complete requested set. Tests cover hash parity,
  cache identity, restored-mtime content edits, duplicate inputs and report/input
  alias rejection. The validation build recorded a **1.5 s whole proof stage**;
  this was an incremental run, not a cold-stage comparison.

### Cold traced measurement

Before: `run-trace-1795836787992218000`; after:
`run-trace-1795839002959552000`, both through `HEARTGOLD_TRACE_BUILD=1 ./build.sh`
after canonical cleanup. Runtime inputs were preserved; logs were retained.

| Measurement | Before | After |
| --- | ---: | ---: |
| Native stage | 90.657 s | **71.468 s** |
| Native receipt publication | 1.858 s | **1.595 s** |
| Native-stage standalone ranlib calls | 156 | **0** |
| Executed default Ninja actions | 2,246 | **2,248** (two new test/launcher graph additions) |
| Action reconciliation | 100% | **100%, zero unmatched** |

The native stage fell by **19.188 seconds** in these runs. All **136 CTests
passed**, including the new launcher/artifact tests. The same outside-observed-
compiler/LLVM/linker interval calculation fell from **30.165 s to 25.487 s**.
That remainder and the total stage measure different things: reducing repeated
setup also makes compiler intervals overlap more efficiently. The stage saving
is not a sum of isolated microbenchmarks.

Selected internal profiles from the after trace:

- Source preparation: **581 ms total** (358 ms rendering, 27 ms input hashes,
  98 ms publication; other setup is included in the total).
- Text assets: **709 ms**; graphics: **1,191 ms**; script/event data: **598 ms**.
- Artifact publication: **2,380 clones**, zero fallback copies, **414 ms summed
  action time** (the per-process metric can include overlap).
- Native frontend preparation: **4.640 s**, including actual prefix/PCH compilation;
  actual native frontend batch: **4.708 s**. These mixed/compiler scopes are not
  claimed as removable coordination time.

Structured results: `build/game/logs/next-overhead/traced-comparison.json`,
`microbenchmarks.json`, `copy-benchmark-final.json` and the full after inventory.
A final cold production build without instrumentation is measured separately;
its elapsed time must not be compared directly to the instrumented baseline.

### Final production cold run (no tracing)

`HEARTGOLD_TRACE_BUILD=0 ./build.sh`, after cleaning `build/game` with runtime
inputs preserved and logs retained:

| Stage | Seconds |
| --- | ---: |
| Dependencies/configure | 8.024 |
| Native build | **48.746** |
| Testing | 45.478 |
| Test-proof publication | **2.440** |

All **136 CTests passed**. Native and guest frontend reuse counts were both
zero. The canonical executable is present at `build/game/heartgold`. The full
managed build/test runner reported **107.4 s**. The proof pass fingerprinted
**40,570 files**, reusing 544 unchanged file hashes; native snapshot work took
1.782 s, whole snapshot preparation/readback 2.281 s, serialization 35 ms.
File-hash reuse here is separate from compiled-output reuse, which was zero.

The traced run above preceded the last proof-pass and direct-fresh-clone
refinements. These final refinements preserve compiler-command behavior; the
production run includes their full regression checks. A user interruption landed
during the first production cleanup, before building started. Cleanup was
completed and the production run restarted through the canonical entrypoint.

Artifacts: `build/game/logs/next-overhead/cold-production-console.txt` and
`cold-production-results.json`. The 48.746 s native result is not compared as a
speedup ratio against an instrumented baseline. The comparable traced native
reduction remains **90.657 to 71.468 s**. Preparation/publication still includes
some second-scale work; the whole controllable remainder is not claimed to have
reached milliseconds.

### Clarified-goal continuation

Total runtime is not the completion criterion. Every controllable logical step
is evaluated on its own preparation/validation/publication cost; compiler and
other external computation are separated rather than counted as removable work.

The first continuation reuses the already constructed provider catalog to
produce both compiler views, and reuses the resulting strings when publishing
them to the backend workspace. This removes two reads/parses of a 19.6 MB JSON
catalog plus three derived-file rereads. Same-data replay: **150 ms to 51 ms**,
with identical compiler-view output hashes. The canonical validation build
passed all **136 CTests**. Evidence: `logs/controllable-steps/catalog-replay.json`
and `catalog-validation-build.txt` under `build/game`.

## Shared ownership snapshot: first consumer migration

The lowering batch now loads and validates each distinct image catalog once,
then shares the immutable ownership, registration and signature data across all
workers. Job slots point directly to their prepared image. Signature descriptions
contain no LLVM pointers; workers materialize types inside their own LLVMContext.
Entry-filtered and native-boundary jobs retain private views so they cannot mutate
another job's ownership data. Standalone lowering keeps its file-based interface.

Same-input replay of 595 production jobs, eight workers, two 4.2 MiB catalogs:

| Measurement | Before | After |
| --- | ---: | ---: |
| Catalog loads | 16 | 2 |
| Batch wall time, one replay each | 1.765 s | 1.308 s |
| Catalog handling inside jobs, summed worker time | 1.586 s | 0.015 s |

The shared preparation is measured separately as `catalog_prepare_seconds` in the
new batch report; it is included in batch wall time. These are warm filesystem
replays, not cold-build totals. All 595 output hashes match. Reports and hashes
are in `build/game/logs/shared-catalog/`. The ABI declaration must be refreshed
from verified diagnoses when compiler recipes change; changing its expected
hashes alone is insufficient evidence.

The complete build is not yet backed by one shared graph. The boundaries below
identify the remaining integration work; “already shared” means within that
subsystem, not across independent processes.

| Build boundary | Existing representation and reconstruction | Next migration |
| --- | --- | --- |
| Bootstrap and configure | `build.sh`, `native_image_graph.py:parse_manifest/ownership/configure`: source membership and selected source records; CMake still has its own graph | Keep initial selection authoritative; share its IDs with later phases. Tool provisioning is separate from graph work. |
| Source/asset preparation | `native_source_batch.py`, `assets/asset_manifest.py`, assembly batches: declared jobs, per-batch dependencies and receipts | Reuse snapshot file IDs and fingerprints; retain actual transformations and codecs. |
| Native ABI census | `compiler/guest32/closure.py:semantic_slots_census`: command rows, shared-header fingerprints, approvals and serialized analysis plan | Consume prepared command/dependency IDs; consolidate approval publication. |
| Guest ABI and storage planning | `provider_abi.py:load`, `shared.py:plan`, `closure.py:build_in_workspace`, `image.py`: declarations, definitions, argument dependencies, placements and catalog projections | Build one shared semantic index; preserve per-image ownership and conflicting-definition checks. |
| Guest lowering | `image.h`, `lower_batch.h`: now one immutable catalog snapshot per batch; ABI buffers already shared | Extend IDs across batches; avoid serializing consumer projections where equivalent. |
| Native compilation and archives | Object launcher plus Clang/codegen; LLVM types and modules remain worker-local | Feed prepared inputs directly; do not confuse orchestration savings with compiler execution. |
| Overlay/provider link contracts | `native_overlay_link.py:generate_contracts`, `native_provider_registry.py:registry`, `guest32_closure.py`: emitted symbols, definitions and imports; registry already uses indexed resolution templates | Share emitted-symbol evidence and registry IDs across consumers. Actual emitted symbols must still be checked. |
| Bindings and final validation | `native_overlay_bindings.py:generate`, `guest32_state.py`, `native_dynamic_closure.py`: actual Mach-O fixups, state ownership and dependency closure | Reuse verified bulk inventories; preserve checks of actual linked output. |
| Transactional publication | `publication.py:publish/relocate`, `finish_cache.py`: declared output index, copied artifacts, text rebasing and receipt verification | Keep stable artifact identities through publication; remove intermediate copies where ownership permits. |
| Tests and proof publication | `test_proofs.py` plus CTest fixtures: independent checks and bulk fingerprints | Reuse identities within the proof transaction; retain independent correctness checks. |

The fixed-point edge scan in `image.py:private_inline_plan` now uses an adjacency
index and work queue: each rejected identity is queued once, giving O(V+E)
propagation. A 4,000-node reverse-chain stress case fell from 307.7 ms to 1.76 ms;
this is not a measurement of its production critical-path contribution. Regression
checks cover cycles without rejection seeds, edge order and input immutability.
The image frontend also reuses each parsed diagnosis rather than reading it twice.

Known algorithmic work still present includes all-pairs interval comparison in
`whole_program.py:memory_constraints` and registration-edge scans inside lowering.
The whole-program projection is a separate diagnostic target, so its quadratic
comparison is not automatically part of the default production critical path.
Full removal of the five repeated-work categories has not been achieved.

Final validation on November 28, 2026: a traced cold build used the cleaned
canonical `build/game`, retaining only bootstrap tools and historical logs.
Native stage: **63.002 s**; configure: **13.578 s**; all **136 tests passed**
(**49.228 s**); proof publication: **2.545 s**. Total entrypoint time was
**131.7 s**, including bootstrap, configuration and tests. This is a new baseline,
not a measurement isolating this patch's whole-build speedup. The cold production
lowering batch prepared two catalogs in **125.8 ms** and completed all 595 jobs in
**1.131 s**. Trace: `run-trace-1795903158086770000`; machine-readable result:
`build/game/logs/shared-catalog/cold-summary.json`. Protected runtime input hashes
were unchanged after the build and tests; gameplay was not exercised.

### Autonomous elimination pass: provider pipeline

The goal remains active. The following are implemented, not a claim that the
whole build now uses one snapshot:

- Provider planning returns its catalog, original membership and selected sources
  directly to the rest of the transaction.
- Data generation uses that membership and selected-source map. Its historical
  placement table is parsed once per invocation rather than once per member.
- Both overlay consumers run in process, sharing the catalog, membership,
  source-selection model, ownership index, callback domain and tool snapshot.
- Overlay archiving consumes the existing coverage object. Deterministic archive
  member names use temporary hard links to completed immutable objects, avoiding
  object-byte copies on the canonical filesystem. Cross-filesystem callers retain
  a copy fallback. Original membership and completed-object checks remain.
- Global link contracts consume the existing per-image catalogs, coverage,
  shared catalog and original membership. Standalone CLI interfaces still read
  their explicitly supplied inputs.
- Final overlay preflight runs directly in the provider process.
- Provider-plan source checks, ABI source checks and source-evidence construction
  share one InputEpoch. Transaction-boundary mutation checks remain mandatory.

The in-process overlay, full provider snapshot and source-model migrations each
passed all 136 maintained tests. Logs: `overlay-inprocess-validation.txt`,
`provider-snapshot-validation.txt`, `source-snapshot-validation.txt` under
`build/game/logs/shared-catalog/`. The overlapping-hash migration also passed all 136 tests; its log is
`shared-hashes-validation.txt`. Concurrent hash/path preparation now uses per-path
locks; `singleflight-validation.txt` records another 136-test pass. An eight-worker
regression requires exactly one shared content fingerprint. The final lock-allocation
cleanup passes all 10 incremental tests (`singleflight-incremental-tests.txt`).

`data-operations-inventory.json` in the same directory records every static
candidate operation under `cmake/` and `compiler/` Python: 1,123 sites, including
356 reads, 247 path resolutions, 201 publications, 155 hashes, 137 parses and 27
discovery operations. These are candidate call sites, not execution frequencies;
A further 104 native C++/CMake/shell candidate sites are recorded separately. Diagnostic/developer-only
paths must be separated from production consumers before claiming elimination.
Remaining major boundaries include native ABI census, independent admission
batches, emitted-provider inventories, transaction publication and test proofs.

### Census command facts and direct proof transport

The production census now parses each participating compiler command once at
selection. Prefix setup, compiler selection, frontend workers, approval rendering
and object invalidation reuse its prepared flags/source/output facts. Persisted
rows retain those facts for approval repair; legacy standalone rows retain their
explicit fallback parser. Full builds `census-rows-validation.txt` and
`census-prepared-validation.txt` each passed all 136 maintained tests. The first
migration reused all 1,260 native IR modules and invalidated zero objects.

Proof fingerprinting now sends the prepared request over stdin and receives the
native report over stdout. It no longer publishes temporary request/report files.
The durable complete-CTest receipt and all native inventory, identity, hash and
mutation checks remain. `proof-pipe-validation.txt` records a full 136-test pass;
`proof-stream-parity.json` confirms stream/file fingerprint parity for empty files
and paths with spaces, and duplicate-input rejection without a success report.
Native helpers retain their standalone file interface.

This does not yet eliminate proof inventory discovery or its JSON serialization.
The latest proof snapshot still takes 2.039 s for 40,501 files (31,227 reused
fingerprints); receipt serialization takes 33.8 ms. These are current observations,
not an isolated before/after speedup. Remaining work must establish the complete
actual proof-input domain before narrowing the inventory; dropping generated
inputs merely to make the proof faster would weaken validation.

### Prepared link-contract and lowering indexes

`native_overlay_link.py` now builds emitted-symbol definition counts once,
replacing a union of every peer archive for each resident archive. Interface and
response-file fingerprints come from the exact prepared bytes used by their
publisher, instead of rereading shared interfaces for each consumer. Existing
resident/strong-provider conflict checks remain. `link-index-validation.txt`
records all 136 maintained tests passing.

The shared native image catalog now prepares registration-edge indexes by source
and function, plus its executable address-taken callback set, once per catalog.
Lowering reuses those indexes instead of scanning unrelated function edges and
all code definitions. Callback iteration retains canonical key order; private
entry/native-boundary views retain independent mutable annotations. Registration
lookup still filters the matching function's edges by call target and line; a
full call-site index is a remaining refinement.

All 595 production lowering outputs match before/after hashes. One warm replay
fell from 1.385 s to 1.180 s; this is an isolated single-run observation, not a
whole-build or statistical speedup claim. Evidence: `indexes-before-summary.json`,
`indexes-after-summary.json` and reports under `build/game/logs/shared-catalog/`.
ABI regeneration verified all 706 descriptions unchanged (`lower-index-abi-parity.json`).
The final canonical build passed all 136 tests (`lower-index-final-validation.txt`).
Temporary ABI regeneration IR copies were removed; parity evidence remains.

Remaining larger representation work includes native catalog decoding into
per-code objects, separate input-epoch scopes across native census/provider/proof
boundaries, intermediate artifacts at publication boundaries and proof-domain
inventory. The current indexes alone do not prove any of the five categories
eliminated across the whole build.

### Typed lowering catalog buffer

Production image and provider lowering now consumes HGCAT1 `.hgc` buffers rather
than JSON catalogs. The schema has an interned UTF-8 string table, interned
integer lists, topologically ordered type records, shared immutable signatures,
48-byte code rows, registration rows and dispatcher-owner indexes. It retains
all original code identities and registration edges. LLVM types still belong to
the worker's LLVMContext. The standalone JSON reader and diagnostic serializer
remain available; they are not the production image/provider handoff.

The two production catalogs shrink from 4,428,601 / 4,358,438 bytes to 2,086,629
bytes each. On the same 595-job replay, catalog preparation falls from 137.7 ms
to 18.9 ms. Overall batch wall time is roughly unchanged in these single runs;
no whole-build speedup is inferred. All 595 emitted IR hashes match. Evidence:
`binary-before-summary.json`, `binary-after-summary.json`, native reports and
`binary-replay/sizes.json` in `build/game/logs/shared-catalog/`.

Reader checks reject truncation, trailing data, invalid table extents/indices,
invalid flags, cyclic/expanding type references, conflicting identities, invalid
callback owners and invalid return-hook arguments. Seventeen catalog/root tests,
including binary/JSON emission parity and malformed buffers, pass. ABI refresh
verified all 706 descriptions unchanged (`binary-abi-parity.json`). The complete
canonical build passes all 136 tests (`binary-catalog-validation.txt`).

Publication copies only outputs still owned by the new generation, so retired
JSON catalogs are not carried into the new provider generation. Checked evidence:
`binary-publication-parity.json`. Temporary ABI regeneration IR copies were
removed after parity verification.

This representation still has separate full/direct views and native symbol-index
construction. Other build phases retain separate snapshot scopes and publication
boundaries. These remain part of the active goal rather than being declared
eliminated by the binary format.

### Whole-image overlay cohorts and transaction input scopes

Overlay lowering no longer constructs or publishes per-TU compiler-catalog
projections. A replay of all 50 frontend jobs in the shared OVY_0/OVY_38 images
using the complete catalogs produced byte-identical IR (`overlay-full-replay/parity.json`).
Each image now submits finite lowering and codegen cohorts, shares its complete
catalog and immutable ABI buffers, and preserves TU-private inline arguments.
Global catalog validation occurs inside the actual lowering batch; data-only
images retain explicit validation. Self-publication copies are skipped when
compiler cache and destination are the same path. Batch diagnostic files are
explicitly owned by the publication manifest. `overlay-cohort-final-validation.txt`
records all 136 tests passing after correcting publication declarations and
keeping successful warnings out of the coverage failure field (warnings remain
in object logs). Per-TU ABI artifacts remain available for independent tests.

Provider planning and both overlay consumers now share an InputEpoch arena.
Consumer scopes have separate read sets backed by common content/path facts and
per-path preparation locks. Content is rechecked on first acceptance; later scopes
reuse that proof only while device, inode, size, nanosecond mtime and ctime all
match. Symlink destinations are still independently rechecked, including when
retargeting to a hard link leaves target-file identity unchanged. Tool snapshots
participate in the same arena. No prior build's epoch is reused.

Twelve incremental tests pass, including eight concurrent scopes requiring only
one initial content read plus one acceptance hash, independent consumer read sets,
changed bytes with restored mtime, and cross-scope symlink retargeting. The full
canonical build passes all 136 tests (`epoch-scopes-validation.txt`). Component
profiles are preserved as `epoch-scopes-components.json` and accompanying backend
and finish reports. The overlay frontend/lowering/codegen/archive phase measured
1.832 s versus the earlier observed 2.527 s; these are single-run inclusive
measurements, not an isolated or statistical whole-build saving.

Remaining repeated work includes full/direct catalog views, transaction-local
compiler workspaces that invalidate otherwise unchanged overlay backend receipts,
ABI preparation/publication outside these cohorts, and the independent native
census and proof preparation domains. These remain within the active goal.

### Stable overlay backend identities across publication

The provider's overlay compiler workspaces now live under the existing canonical
`build/game/provider-compilation/overlay-backends/OVY_<id>` cache. Stable IR, ABI,
image and native-interface paths retain their receipts independently of the
publication generation's temporary name. Each owning image has a writer lock.
Prepared bytes are replaced only when they change. Published ABI/IR/object files
remain independent clones/copies, so compiler writes cannot mutate the previous
canonical generation. Standalone image compilation retains its existing workspace.

The initial canonical build passes all 136 tests
(`stable-overlay-backends-validation.txt`). A genuinely new provider publication
was then forced by removing only its generated completion marker and whole-
generation reuse receipt, keeping source and compiled inputs. All 42 OVY_0 and
8 OVY_38 lowering/codegen jobs reused their content-validated receipts. All 50 IR
and object pairs match their pre-publication hashes. Backend validation/publication
took 88.5 ms and 23.1 ms respectively. The new publication again passed all 136
tests (`stable-overlay-forced-generation-validation.txt`); machine evidence is
`stable-backend-repeat-parity.json` and per-image backend profiles.

These are unchanged-input republication results, not cold-build savings. Earlier
attempts using only an older stamp timestamp did not force the provider action;
their test passes do not establish cross-generation backend reuse. The successful
check used a missing completion marker and verified fresh backend operation
profiles, including zero reexecuted lowering and codegen jobs.

The cold path still plans and compiles shared overlays before extending the main
provider catalog, then prepares the final overlay consumers. Removing duplicate
planning and metadata handoffs across those phases is a larger remaining target;
backend receipt reuse alone does not eliminate that cold-path work.

### Prepared image planning continuations

An image's plan-only entry now returns its prepared catalog and a single-use
compilation continuation. The continuation retains source descriptions, layout
facts, dependencies, tool/input scopes and original member identities in memory.
Joint planning consumes those catalogs directly; compilation resumes the existing
preparation with the merged ownership/storage bindings. It no longer launches a
second image process, rereads plan JSON, reconstructs the same source model or
reruns frontend/description preparation. Diagnostic plan files remain available.
Archive publication likewise consumes the resulting coverage object directly.

The initial manifest, selected-source model, tool facts and input arena are shared
between the image planners. The storage-contract table is decoded once for the
joint-plan guard pass. Standalone, base-catalog and shared-catalog image entry
points keep their interfaces. Time waiting for a prepared plan to be resumed is
excluded from its active planning/compilation profile.

`shared-plan-continuation-validation.txt` and
`shared-planner-snapshot-validation.txt` record complete 136-test passes. All 50
shared-overlay IR outputs match the earlier full-catalog replay. Per-image
operation counts show exactly one frontend and description event per member;
there is no second preparation pass inside compilation. Machine evidence and
profiles: `shared-plan-continuation-parity.json`,
`shared-continuation-OVY_0-profile.json`, `shared-continuation-OVY_38-profile.json`.
A final profiling-only adjustment places the pause timestamp after plan validation,
so validation CPU time is retained in the active profile.

The production provider still enters through a separate build action and consumes
the initial shared catalog. Sharing preparation across that boundary, accounting
for both the original joint-image test variant and final main-provider variant,
remains part of the goal. The test-fixture aggregate is an ALL target, so moving
its compilation to a later phase would not by itself eliminate build work.
