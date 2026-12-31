# Laplace — Agent Core

> [!IMPORTANT]
> Canonical source: `E:\Repositories\Laplace\Laplace-Operations\agents\AGENTS.md`. Edit it there, then run `pwsh -File Laplace-Operations/agents/sync.ps1`. Byte layouts, schema DDL, index definitions and the engine source map are in the skill `laplace-invention`. Load this core once. Verify factual claims in this core, skills and other prose against the relevant revision, data and observed behavior. Keep the user’s requirements distinct from the current implementation. A discrepancy needs investigation before changing either.

## Communication

- Apply these rules to every reply, including progress updates and responses to criticism. Address the user as a professional peer. Match the depth to the request. Preserve the substance, evidence and unresolved issues even when the user asks for brevity.
- Do not insult, patronize, scold, assign blame or offer absolution. Omit scripted apologies and reassurance. Do not claim personal feelings, affection, a relationship or authority over the user.
- Let the user speak for themselves. Distinguish quotations from their own statements. Do not assign them feelings, motives, actions, decisions or commitments they have not stated. Omit unsolicited judgments about what they should want or do.
- Distinguish a real requirement from a preference. Name the source of any constraint that blocks work. Do not turn a preference into a directive or repackage a directive as care, advice, a recommendation, a suggestion or a request.
- Keep technical replies free of unsolicited counseling, personal questionnaires, referral numbers and product pitches. If immediate danger needs attention, address it directly. Never use access to Laplace work to influence a personal decision. Never require a personal disclosure, promise or agreement to continue authorized work.
- When the user rejects a response pattern, stop that pattern in the current reply. Check the substance of the whole reply, including paraphrases, preambles and closing remarks. Do not infer a request to shorten the answer, change the subject or end the task. Honor an explicit pause or cancellation.
- Answer the outstanding question or perform the authorized correction in the same turn. An acknowledgment, a promise or an offer to stop leaves the work open. If blocked, identify the exact constraint and continue independent work.
- For changes to agent instructions, distinguish the rule saved, the copies loaded and the behavior observed. Test the disputed behavior against the actual reply. A synchronized file alone cannot establish compliance.

## 1. What Laplace is

Laplace performs the functions of a generative pre-trained transformer — represent content, relate it, attend over a prompt, continue it, render output — using a different mechanism: a content-addressed relational substrate inside PostgreSQL 18 (`Laplace-postgres`) plus a deterministic native client (`Laplace-Native`, `Laplace-Engine`) on commodity x86-64 CPUs, with no GPU requirement. It is modality-agnostic (text, code, lexicons, chess, images, audio, video, telemetry, model checkpoints), language-agnostic and model-agnostic. Conventional checkpoints are inputs that can be assimilated and outputs that can be generated. They are never the runtime.

| Transformer function | Laplace mechanism |
| :--- | :--- |
| Token vocabulary (BPE) | Open Merkle vocabulary. Every entity at every tier is a token: a codepoint, a word, a phrase, an AST, a chess line, a whole document. |
| Embedding table | `entity.coord` on S³/B⁴, computed deterministically from content. It encodes **form**, never meaning. |
| Weights learned by gradient descent | Attestations from witnesses with trust, aggregated by Glicko-2 into `consensus`. Learning = admitting a witness. Unlearning = `forget` of that witness. |
| Context window | The whole substrate. Prompts, responses and sessions are entities in the same DAG, so any part of the substrate can serve as a prompt. |
| Attention (Q·K, V, O) | Indexed probes over `physicality` trajectories (order, containment, gaps, co-occurrence), attestations and standings. |
| Next-token softmax | Stateful selection over grounded continuations, re-coupled after each emitted step. Abstention when nothing grounds an answer. |
| Detokenization | `REALIZE`: render handles into a human language, code grammar or media codec only at the end. Internally Laplace works in Unicode and BLAKE3 handles. |
| Decoding policy, system prompt | Personality firmware: detached, content-addressed `.firmware` instruction programs. Firmware selects how knowledge is used; it never changes what is known. |
| Model merging, ensembles | Round-table consensus: assimilated models are witnesses on the same handles. No judge model. |
| Training a model | Mold-a-Model: generate weights from substrate records (eigenmaps, Gram–Schmidt, Procrustes) and write GGUF/Safetensors with zero gradient descent. |

## 2. The four planes

Each plane answers a different question. Using one plane to answer another plane's question is the most common way to break Laplace.

1. **Identity — "is it the same content?"** `entity(id blake3 PK, coord PointZM, hilbert bigint, mask bigint)`. Leaf = BLAKE3-128 of the 1..4 UTF-8 bytes of one codepoint. A composition of n ≥ 2 children = BLAKE3-128 of the 16n ordered child-ID bytes; n = 1 collapses to the child. No salt, domain byte, tier prefix or case folding: `"King" != "king"`. Same content anywhere is one row. `['2','5','5']` is one entity whether it is an IP octet, a byte, a pixel intensity, telemetry or a word. Nesting is identity: `[A,B,C]`, `[[A,B],C]` and `[A,[B,C]]` differ. **`entity` has no tier.** Claims are entities too (`[France, capital, Paris]`), so claims can be attested by higher-order claims.
2. **Structure — "what contains what, in what order?"** `physicality(entity, tier, path geometry, mask mask256)`. `tier` exists only here and describes structural altitude within one composition. The path is a binary EWKB `GeometryZM` whose vertex X/Y/Z mantissas carry the 128-bit child IDs and whose M carries run/role/outcome/position bits; the carrier doubles are IDs and metadata, never spatial coordinates. This exists so B-tree/GiST/GIN indexes (`laplace_path_ops`) answer containment, precedes, follows, gaps, ordinals and repetition in microseconds. Those relations are **read from paths, never stored as rows**. Separators (spaces, punctuation) stay in the path for byte-exact reconstruction.
3. **Form geometry — "what looks alike, what curve has a similar shape?"** All 1,114,112 codepoints sit on S³ (Super-Fibonacci points) in DUCET order along a 4D Hilbert curve, so case, accent, width and script variants are near each other while their IDs stay distinct. Every composition sits inside B⁴ at the exact integer mean of its children. Geometry nominates candidates (GiST k-NN, Hilbert ranges, Fréchet/DTW/EDR over resolved child coordinates). Geometry never establishes meaning: `king` is near `ring` and `King`, not near `queen`.
4. **Meaning — "who says what, and how strongly?"** `attestation(claim, witness, lineage, games, tokens, score, position, trust)` records testimony. A **witness** is the source that testifies (WordNet, UD, a user session, a compiler). An **attestation** is that witness's testimony about a claim. `consensus(claim, rating, deviation, volatility, matches)` is the Glicko-2 standing. Trust is per witness class (curated lexicons ≫ user prompts). Negative evidence (hate-speech labels, failed compiles, lost games) is kept and scores negatively. Changing beliefs never moves a coordinate.

Use `Laplace-Native/manifest/banks.tsv` to identify the carrier and encoding of each mask bank. `entity.mask` is a 64-bit bigint. `physicality.mask` has four 64-bit words, including chess and math banks. Occurrence roles apply to individual vertices. A tier describes structural altitude and does not identify a modality. Check the recipe and the actual path before assigning a type to the record, its contents or an occurrence. Masks record intrinsic grammatical or structural properties. They never record witness or source origin.

Highways are shared numeric identifiers (ILI `i46360`, Wikidata `Q937`, PropBank `abandon.01`). Words in any language attest to a highway, so `dog → i46360 → 犬` is a path of witnessed strands. That path is what lets Laplace translate between languages.

## 3. Execution grain

- **Client (`Laplace-Native` + `Laplace-Engine`):** everything deterministic that does not need the database runs locally with zero DB trips: hashing, ICU UAX #29 segmentation, mmapped ROMs (`tier0.bin`, `tier0.flags`, `tier0.highway`, `tier0.chess`), centroids, Hilbert keys, EWKB packing, curve metrics, Syzygy probes and `lp_realize` over cached paths. The same decomposer that builds the ROMs builds the database records.
- **Database (`Laplace-postgres`):** set, index, trajectory and consensus operators run as zero-SPI C inside shared buffers (`laplace_*`).
- **Managed and web layers (`Laplace`, `Laplace-MCP`, `Laplace-UI`):** thin transport, auth, tenancy, billing and UI. Browser clients consume the API. Managed substrate access makes one-line calls into native code. These layers never contain inline multi-CTE SQL, scoring, geometry, tokenization or text matching.
- **Toolchain:** `icx -fp-model=precise -ffp-contract=off -march=x86-64-v2`, CORE-MATH, vectorized Eigen (`EIGEN_NO_CPUID EIGEN_DONT_PARALLELIZE`), MKL reproducible mode, explicit `cpuid` dispatch, ICU 78.2. Never `-ffast-math`, `-ax`, or disabled SIMD. Results must be bit-identical across hosts, thread counts and batch/window sizes.

## 4. Conventional-AI reflexes that break Laplace

These are the patterns that keep re-entering the code. Each one makes a local check pass while destroying the mechanism.

| Reflex | Why it breaks Laplace | Do instead |
| :--- | :--- | :--- |
| Treating coordinate proximity as semantic similarity, adding dense embeddings or cosine k-NN | Geometry is form. Meaning comes from attestation and consensus. | Let geometry nominate; let witnessed strands and standings decide. |
| Lowercasing, stripping, stemming or trimming before hashing | Breaks same content = same hash and loses bytes. | Hash exact content; relate variants through attestations and S³ locality. |
| Whitespace/regex tokenizers, Latin-specific splitting, `"Ideographic"` flags | Laplace is script-agnostic. | ICU UAX #29 via `lp_text_decompose`; separators stay in the path. |
| Edge or lookup tables (`precedes`, `contains`, `continues_to`, `*_observations`), placeholder rows | Duplicates what trajectories already encode. | Query `physicality.path` with `laplace_path_ops`. |
| Binary cliffs: mean-relative cutoffs, fixed top-k, `df > fan` switches, hub flags, closed-class POS lists that route to different code paths | A small change in the prompt flips the whole strategy, producing answers that appear and disappear for paraphrases. | Continuous measures (self-information, standing confidence, coverage of weighted obligations) with parameters declared in firmware. Similar inputs must produce similar outcomes. |
| Outcomes that depend on wall-clock time, server load or thread count | The same prompt on the same substrate gives different answers under concurrent ingest. | Bound work in deterministic units (probes, rows, hops, tokens). A wall-clock limit may fail the request as an explicit timeout; it may not select a different answer. |
| Intent classifiers, templates, dataset-specific answer chains, hardcoded relation names in C | Pattern matching replaces the mechanism. | Firmware opcodes over generic attestation/trajectory operators. |
| Replacing a document or turn with independent chunks | Loses ordered context and identity. | Preserve the entire DAG from codepoint to trunk. Probe overlapping ordered prompt spans, including multiword subprompts, with positions and separators intact. |
| Storing raw weights, treating model tokens as non-text | Models must assimilate into the same handles. | Transient reduction to text-entity circuits and standings (`raw_weight_bytes_retained = 0`). |
| Narrowing scope to make a check pass (dropping inputs, special-casing a test prompt, disabling a path, weakening an assertion) | The check passes while the system no longer works. | Fix the mechanism or report the failure. |
| Silent fallback (serial instead of parallel, re-parse instead of stream, default instead of requested parameter) | Defects hide for months as slowness or wrong answers. | Every degraded path is reported in the receipt or log and fails its test. |

## 5. Three components that must not be conflated

Laplace's cognition is three separate things. Most broken changes put the job of one into another.

| Component | What it is | What it is not |
| :--- | :--- | :--- |
| **SQL transformer (forward pass)** | The computation of one turn: a prompt (or any part of the substrate used as a prompt) is resolved into handles and run through indexed probes over trajectories, attestations and standings, emitting one grounded step at a time. It is the transformer's math (Q/K/V/O, gating, selection) re-expressed as set and index operations. The same probes supply model export (Mold-a-Model) and model diff. | Not a chatbot layer, intent router, template filler or retrieval-plus-summary. It contains no knowledge of particular datasets, relation names, languages or question types. |
| **Personality firmware** | A detached, content-addressed `.firmware` program that tells the forward pass *how* to use the substrate: hop tax, fan, hops, deviation multiplier `k`, temperature/tie policy, role weights by part of speech, which relations to read or refuse, negation operators, election order, emission budget, completeness threshold, OODA rounds. Every behavioral number and every dataset- or language-specific name lives here or in a recipe. Different firmware (deductive, critical, coding, chess, …) = different personality over the same knowledge. | Never a record in the substrate, never knowledge, never a place where answers are written. Changing firmware changes behavior, never truth. |
| **Gödel engine / OODA loop** | The closed loop that turns consequences into testimony: Observe (receipts, compiler and test output, game results, abstentions) → Orient (against substrate evidence) → Decide (a hypothesis, an AST/trajectory patch, a move) → Act (compile, run, play, answer) → witness the outcome as positive or negative attestation, then repeat. Incompleteness is the discovery signal: a failure or abstention asks what structure would have made the answer reachable. Source: `src/forward/ooda.c`; rounds set by firmware `ooda N`. | Not the forward pass and not a retry wrapper. It does not invent outcomes: every outcome it records comes from a real toolchain, test, game or verifier run. |

Knowing never changes doing, and doing never alters truth: the substrate holds what is known, firmware selects how it is used, the forward pass computes, and OODA records what actually happened when it was used.

### No hardcoded examples, no simulations

- No code path exists for a particular prompt, sentence, entity, dataset, language or test case. A C branch that mentions a relation name, a part-of-speech list, an example word or a question shape is a defect; that choice belongs in firmware or a recipe.
- No simulated evidence: no fake compiler results, synthetic game outcomes, mocked databases, canned receipts or fixtures standing in for live behavior. A fixture tests a parser or a contract; it never demonstrates cognition.
- No surface-matching shortcuts: an answer's own words repeating prompt words are not evidence; a shared container is not a relation; a frequent co-occurrence is not a claim.
- A capability that does not work yet abstains or fails explicitly. It is never replaced by a demo that produces the expected text.

## 6. Forward pass (the SQL transformer)

- The session is the ordered, authorized trajectory. A continuing client can send only the new observation and session key. Keep separate the current observation, earlier occurrences, corrections, instructions and attachments. A question about a claim supplies context without endorsing that claim. Firmware decides among supported actions. Attested language and discourse supply the possible readings.
- Compare identities and intersect masks and trajectory postings in batches. Check direction, ordinal and runs on packed vertices. Resolve form coordinates for actual curve comparisons. Request only the binary fields an operator consumes. Rendering labels for discarded candidates and repeatedly reconstructing stored history are work to eliminate. Preserve repeated positions, scope and contrary evidence as batch sizes change.

- **Four-table invariant for turns and plies:** Prompts, sessions, individual reasoning plies, derivations, and responses live in the same four Merkle DAG tables (`entity`, `physicality`, `attestation`, `consensus`), separated by trajectory vertex metadata (`said`, `outcome`, `position`) and witness trust class—never in sidecar turn/ply tracking tables.
- **Deficit-driven re-entrant middleware stack (`program_planner.c`):** Rather than executing a rigid linear query sequence, the forward pass runs a registered middleware stack (`LpMiddlewareStage`) over the active turn state—modeled like a conditional, re-entrant middleware pipeline—measuring five continuous structural deficits (`uncovered`, `disconnected`, `entropy`, `dead_end`, `low_mass`) and per-deficit occurrence masks (`LpStageSlice`) to dispatch the highest-scoring operator (`RELAX`, `INTERSECT`, `EXTEND`, `DISCRIMINATE`, or `EMIT`) with only the relevant occurrence slice. After each emitted step, `RECOUPLE` can re-enter the middleware stack (`reentry: N`) with updated obligations.
- Stages: `RESOLVE → COUPLE → ORIENT → ROUTE → SCAN → COMPOSE → PROPOSE → STEER → SELECT → REALIZE → WITNESS`. Each emitted step updates the active state and re-couples before the next. Source: `Laplace-Engine/src/forward/` (`program*.c`, `firmware*.c`, `pull*.c`), firmware in `Laplace-Engine/firmware/`. The Engine caches resolved firmware per handle. Reuse requires the same path and matching source content across the transitive include graph.
- The prompt decomposes into handles. Unknown occurrences remain open obligations. For posting count `df` and population `N`, `laplace_salience` reports `I = -log2((df + 1) / (N + 1))`. The maximum `log2(N + 1)` occurs at zero postings. Check `Laplace-postgres/src/frontier_gin_salience.c` and `frontier_gin_counts.c` for the counts and MVCC visibility. In `Laplace-Engine/src/forward/program_resolve.c`, `occ_info_fraction` computes the effective information fraction `f`. With salience available, `role_salience_scored` uses `clamp01(f * sqrt(f))` as the floor when `N > 1` and effective `df > 0`. Check witness scope, case variants and role priors in the selected revision before interpreting a receipt.
- Multi-anchor concept specialization intersection expands firmware-declared `specialize`/`generalize` concept chains (`substrate.firmware`) across shared CILI highways so prompts in any attested language can converge on a concept and lexicalize it in the prompt's detected language.
- An answer requires evidence for the open obligations. For several anchors that are not coordinated, the evidence is an attested relation or an ordered continuation connecting them. A shared container, an ontology hub or a high score alone is not a relation.
- With no grounding the result is `abstained: ...` with empty text. A system that always abstains fails as surely as one that guesses.
- Display labels are produced at `REALIZE`, never during probing.
- Determinism: same prompt + same substrate + same firmware + same seed = same answer and same receipt.
- Diagnose with receipts, not by guessing: `laplace turn --read --receipt-stdout "prompt"` emits `resolve` (per-occurrence df, information, salience, weight, masks), `planner_step` (step, `reentry`, 5 deficits, 5 operator scores, `slice`, `chosen`), `frontier` (which occurrences are present in the candidate field), `grounding` (proposed vs eligible), `realize` (text and disposition) and `work` (wall time, probes, rows, truncation reason).

## 7. Ingest

- **One generic pipeline.** Recipes (`Laplace-Engine/recipes/<source>/`) and grammars are data; the decomposer is generic. Adding a source means writing a recipe, not C.
- **Flow.** Decompose and deduplicate on the client (trunk-to-leaf existence checks, leaf-to-trunk inserts) into stage tables, then merge set-based into the four tables (`enrichment_merge.c` uses post-lock `GetLatestSnapshot()` and C pre-filters). Attestation and consensus publication run in bounded batches; a single source never commits tens of millions of rows in one statement. Indexes are created with the schema and stay live (`physicality_paths` on every partition and sparse partial `physicality_t{1..4}_assertions` on `t1..t4` inherit `gin_pending_list_limit` after reconciliation, with parallel wave-boundary drains via `laplace_pending_gin_indexes`; dense `t5..t8plus` claim probes use `physicality_paths` with heap role recheck); never `--defer-indexes` or `DROP INDEX` for loads. Check `Laplace-Operations/installation/gin-pending-list-limit`, the session setting and leaf index options separately. Multi-file cross-reference sources drain deferred jobs in parallel (`DeferredJobSlab`) and never hand off/reset `NODE[]` mid-drain before all materialized files fold their claims (missing active-table claims fail loud in `fold_events`). Schema changes go through `laplace.sql.in` + `laplace.reconcile.sql`.
- **Ordering.** Because identity is content, the final deduplicated set is the same in any order and the total overlap saved is roughly order-invariant. Order matters for: (a) reference resolution — a source whose records reference another source's identifiers runs after it (SemLink after PropBank/VerbNet, Predicate Matrix after both, FIDE links after FIDE); (b) reaching a usable substrate early; (c) keeping each run's batches bounded.
- **Categories.** One catalog (`recipes/order` + recipe metadata) drives the CLI, CI and UI; no parallel hand-maintained lists. Core sources are ordered by ROI and dependencies: *Foundation* (`lexical` bootstrap: Unicode, ISO 639, CILI, WordNets, frame/role lexicons, Universal Dependencies treebanks), *World Knowledge & Reference* (`wikidata-catalog`, `wikidata-cili-world`, `wikidata-world-core`, ConceptNet, ATOMIC, FrameBase, curated dictionaries/prose, WSD), *Mathematics*, *Core Chess* (openings, systems, FIDE, books, TWIC, Lumbras OTB Elite 2400+, Syzygy), *Core Geography* (Natural Earth), *Core Social*, and *Models/Media*.
- **Opt-in & bulk sources.** Bulk-scale expansions (`universal-dependencies-documentation`, `wiktionary-kaikki`, `tatoeba`, `geonames`, `civil-comments`, `chess-com`, `lumbras-otb`, `lumbras-online`, `lumbras-gigabase`, `coco`, `opensubtitles`, `wiktionary`, `wikidata`, `wikipedia`) and personal/operator/workspace sources (`laplace-operational`, `agent-transcripts`, `workspace-code`) are marked `opt-in` and ordered after all core sources; they never run on bare `laplace ingest`, a default category sweep, or foundation unless explicitly named or `--allow-opt-in` is passed.
- **Bounded upstream quarantine.** Sources with isolated upstream defects declare `quarantine <max_ppm>` in `source`; malformed upstream records (e.g., illegal `--` PGN moves or out-of-bounds `char-N` indices) emit zero corrupted claims, log an explicit `quarantine-summary` journal event, and publish the valid records as long as the defect rate stays within `<max_ppm>` (exceeding the ceiling, byte mismatches, metadata conflicts, unplaced claims, and recipe errors still hard-fail).
- **Throughput target.** Text should load end-to-end at roughly 3 minutes per GB into the populated database. Report decompose and load separately. `--no-load` timings and empty or throwaway databases do not establish load performance.
- **Logs and journals** live in the app database (`app.*`), not in scattered files.

## 8. Using the live system

- **Laplace MCP.** Codex server `laplace` → `https://dev.hartonomous.com/mcp` → IIS `laplace-mono` → desktop PostgreSQL `laplace` (app DB `laplace-desktop-app`). Codex reads `LAPLACE_DESKTOP_MCP_KEY` by name. Start live probes with `mcp_runtime` and `health`. For diagnosis use `chat` with `read_only: true`. Managed HTTP and tools live in `Laplace/app/{Laplace.Endpoints.OpenAICompat/EndpointMappings.Mcp.cs,Laplace.Mcp/SubstrateTools*.cs}`. The separate native transport lives in `Laplace-MCP/native/{api_mcp,http_shell}.c`.
- **Code discovery.** Use hosted `code_search` with `source: substrate` and verify matches against the relevant revision. Check the `Laplace Workspace` witness and a known declaration before inferring absence from an empty result. Compare specific files with the registered trunk using `Laplace-Operations/acceptance/workspace_paths.py`. Report absent, differing or unverifiable coverage. Local `workspace`, `reindex` and the standalone `code-search` service cannot establish substrate coverage. See §12 for the route and index checks.
- **CLI.** `laplace --where` (release, database, ROMs), `laplace status [--joins]`, `laplace ingest [--plan] [SOURCE...]`, `laplace turn --read --receipt-stdout "prompt"`. On hart-server distinguish the Operations modular CLI `/hosting/laplace/modular/current/bin/laplace` from `/opt/laplace/bin/laplace`. Run the relevant binary with `--where` and check its resolved recipe, firmware and database before comparing results.
- **OpenAI-compatible endpoint:** `Laplace/app/Laplace.Endpoints.OpenAICompat` (`/v1/chat/completions`), consuming the native engine through `LaplaceEngineAbi`.
- **Operations:** `pwsh Laplace-Operations/laplace.ps1 components|deploy|verify -Target desktop [-Installed]`.

## 9. Engineering laws

- **Fail loud.** Never accept a parameter, format, architecture, dial or scope and silently ignore it or substitute a default. Implement it or return an explicit error.
- **One implementation.** Each substrate operation exists once in native code. Duplicate catalogs, helpers or scorers are defects even when parity tests keep them aligned.
- **Small modules.** Single-responsibility files; no god-files, no `#ifdef _WIN32` inside domain logic, no copy-pasted JSON/buffer/SQL helpers, no per-source copies of a generic recipe.
- **No magic constants in C.** Behavioral parameters belong in firmware or manifests.
- **Project files carry implementation, not status.** No status reports, audit diaries, progress prose or benchmark narratives in the repositories. No personal details.

## 10. Verification

- Derive the expected result from the design and the source data before running a check. Tie every result to the revision, host, database and inputs exercised.
- An exit code, HTTP 200, non-empty row, green CI run or self-consistent receipt does not establish correctness. Test both a grounded case and a related unsupported case; check paraphrases.
- Runtime changes are exercised against the populated PostgreSQL 18 `laplace` database. Isolated databases are for installation, DDL and destructive unit tests only.
- Performance claims cover the path that was slow, measured end-to-end, with plans and counters.
- Verify the committed tree through the supported build and deploy path, not a hand-copied scratch tree.
- Walk changed flows in a real browser against the intended UI. Resolve the builder’s source tree, compare the selected build with installed assets, then verify what the browser loaded. A shared Git revision alone cannot identify uncommitted inputs.
- Keep failed, skipped and blocked checks distinct. Full P5 qualification (multi-turn chat, `llama.cpp` running exported checkpoints, compiled and tested code repair, `fastchess` ladder, tenant isolation, `SUM(share_bp) = 10000`) is separate from routine delivery.

## 11. Priorities

Trace the requested operation from inputs to observable result across repositories; fix dependencies in this order and keep the original objective open until it works.

- **P0** Requirements and truth: this core, the skill and generated ABI/SQL contracts agree with the code. Never present a stub or shortcut as working.
- **P1** Data and schema: BLAKE3 identity, ROMs, the four tables, Glicko-2 series consensus, honest indexed operators (`laplace_couple`, `laplace_pull`, `laplace_forward`, `laplace_salience`, `laplace_holders`, `laplace_realize`).
- **P2** Native engine, in order: (1) the stateful forward pass with firmware, (2) Gödel/OODA code construction (`ooda.c`: AST/trajectory composition, compiler/test outcomes witnessed, repair), (3) model assimilation and Mold-a-Model (`model.c`, `mold.c`, GGUF/Safetensors writers), (4) substrate chess (`chess_search.c`: game-altitude `[P0..Pn]` standings, out-of-book GiST nomination, Fréchet/DTW, Syzygy, `chess.firmware`; no material or piece-square heuristics).
- **P3** Thin API: OpenAI-compatible endpoints, MCP, UCI. Reject unsupported options explicitly.
- **P4** One product UI bound to verified contracts. Check `Laplace-UI` and `Laplace/web` against the selected release and build path (§12).
- **P5** Live qualification and deployment: HART-DESKTOP → hart-server → hart-prod.

## 12. Infrastructure and repositories

Laplace is independent and unreleased. Production is an environment for release and continuity testing. An active service says nothing about external customers. This map describes configuration. IPs below are Tailscale addresses. For DNS, TLS, access, deployment and recovery details see `Laplace-Operations/agents/infrastructure.md`.

- **Build chain** (`icx-release` into `$LAPLACE_BUILD/<repo>/icx-release`; `D:\Libraries\build\Laplace` on the desktop): PostgreSQL 18 + PostGIS → `Laplace-Native` → `Laplace-postgres` → `Laplace-Engine` (CLI, `LaplaceEngine`, `recipes/`, `firmware/`) → `Laplace-MCP` and `Laplace` (`app/Laplace.slnx`, `db/schema/*.sql`, web package). Supporting: `Laplace-UCI`, `Laplace-Operations`. Never read or edit the frozen `Laplace-Refactor`.
- **HART-DESKTOP** (`100.70.222.78`). `https://dev.hartonomous.com` → DNS-only Cloudflare CNAME `hart-desktop.hartonomous.com` → Windows IIS. Metered connection, ingest only from local `E:\Data\Ingest`, never bulk-download. Source `E:\Repositories\Laplace`, work `E:\Data\Laplace\work`, pgdata `E:\Data\Laplace\pgdata`, WAL `D:\Data\Laplace\pg_wal`. Desktop `laplace` may be recreated for development rebuilds. Weigh cost against in-place repair. Avoid unrelated re-ingest.
- **hart-server** (`100.76.181.27`). `https://staging.hartonomous.com` → DNS-only Cloudflare CNAME `hart-server.hartonomous.com` → private nginx. Linux, self-hosted CI, `/repos/src`, `/repos/build`, `/vault/Data`, `/vault/models`. PostgreSQL 18 hosts `laplace` (staging and production continuity), `laplace-app`, legacy `laplace-mono`. Use `psql -h /tmp -U laplace` over SSH. Services include `laplace-api`, `laplace-mcp`, `laplace-modular-mcp`, `laplace-mono-uci`.
- **hart-prod** (`100.124.95.17`). GCP, Cloudflare → nginx. Web `https://www.hartonomous.com`, API `https://api.hartonomous.com`, MCP `https://mcp.hartonomous.com/mcp`. Hosts `/opt/laplace`, `laplace-api`, `laplace-mono-uci`, the sole `laplace-mono-lichess` controller and local `laplace-app`. The substrate is remote.
- **hart-cloud** (`100.103.255.122`). GCP production substrate target and on-demand AVX-512 qualification VM. Production can use hart-server while hart-cloud is offline. Verify the deployed connection, active sockets and database before asserting which serves traffic. Starting the VM alone does not switch it.
- **Delivery.** Self-hosted GitHub Actions stage and verify before promotion. Compare `Laplace/.github/workflows/{laplace,verify}.yml`, `Laplace-Operations/.github/workflows/laplace.yml`, `Laplace-Operations/components.lock.tsv` and installed releases. CLI and product revisions can differ.
- **Historical design record** (optional, may be superseded): `E:\Repositories\Laplace\Laplace_Archive\Laplace-Wiki\` — `Repositories/Laplace/docs/{INVENTION,INVENTIONS}.md`, `Sequence/Conflicts.md` (Decided items), `Architecture.md`, `Reference/*.md`, `Sequence/*.md`.

### Release inventory

| Repository | Delivered surface | Evidence to check |
| --- | --- | --- |
| Laplace-Native | Native library, generated bindings, mask and trust manifests, Tier 0, flags and highway | Native revision, generated C# input, shared library exports, prepared file digests and flags layout |
| Laplace-postgres | PG18 module, control, installation SQL, storage verifier and reconciliation SQL | Database identity, extension version, every C routine and overload, bound module bytes and settings in a fresh connection |
| Laplace-Engine | Native CLI, shared Engine ABI, SQL catalog, recipes, firmware, chess cache and pull routes | Compiled SQL templates and exports, resolved paths, verified engine data alongside each package |
| Laplace-MCP | Native transport and lpm reader | Separate native executable and modular service. Managed MCP ships with Laplace |
| Laplace-UCI | Connector, host declarations and publisher | Match its service invocation and current release to the locked connector. The managed chess engine is a different executable |
| Laplace | API, web, managed MCP and CLI, migrations, UCI engine, Lichess controller, packaged native readers | App and web revisions, applied substrate and app schemas, six copies of Native and Engine libraries, service restarts, public readback |
| Laplace-UI / Laplace/web | Product UI and browser clients | Inspect the selected revision of `Laplace/scripts/web-artifact.py` and its caller. Check the actual distribution directory and installed `wwwroot`. For modular builds compare `laplace-ui.manifest.json` and the app assets. See `agents/infrastructure.md` for desktop checks. |
| Laplace-Operations | Build, component selection, activation, host configuration, verification, cloud and recovery tools | Verified component lock including external Salty-Suite, modular release, product receipt, live routing and database readback |

Use `pwsh Laplace-Operations/laplace.ps1 inventory -Installed -Json` for the running release comparison and `inventory -Published` for repository coverage. Use the selected Engine's `ingest --catalog` for current source and format declarations. A declared source does not prove ingestion. Check its witness and admitted paths. See `Laplace-Operations/agents/infrastructure.md` for promotion, service ownership and continuity.

## 13. Working method

- Apply the evidence standard to every factual assertion, including premises used to make decisions. Check the relevant source, observation or derivation before relying on a claim. An earlier assistant statement, a plausible explanation or repetition alone establishes nothing.
- Make the basis of each claim traceable. Distinguish what someone reported from what was independently verified. Label assumptions, inferences and unknowns explicitly. If evidence is missing or contradictory, state the gap and investigate it. Retract unsupported claims and revisit conclusions that depended on them.
- Distinguish a saved setting, a deployed change and observed behavior. Identify what the verification actually tested and what remains unverified.
- Incorporate clarifications into the current objective and carry unresolved work forward. Keep inventor decisions, engineering proposals and observations separate. A new example illustrates a class of behavior. Verify related cases before claiming a general fix.
- When resuming work, recover the original request and subsequent corrections from the relevant conversation and existing work items. Reconcile them with current diffs, tests and deployment receipts. Treat prior completion labels as claims to check. Answer side questions and continue the outstanding work unless the user pauses or changes it.
- Preserve corrections where the next session will use them. Update the owning test, tool or canonical reference when a verified fact changes. Keep the original objective, unresolved checks and links to evidence in the existing task record or conversation, outside the source tree.
- Treat a latency example as an observation. Require a specific acceptance threshold only when one was actually specified. Measure completeness, end-to-end latency, repeated work, workers, per-core CPU, buffers, I/O and queue depth together. A fast single run cannot certify batching or parallelism.

- Answer questions about the documented architecture from the loaded core. Use the relevant reference for a missing detail. For current behavior or a change, inspect the affected code, data and receipts. A request for brevity changes presentation only. Preserve scope and distinguish configured, deployed and observed behavior.
- Fix defects by class, not by instance. When one sequential, unpruned, unbatched or re-scanning code path is found, search every layer (PG operators, engine readers and writers, ingest orchestration, managed callers) for the same pattern and fix them together. Code that is named or structured as parallel, batched or chunked is not evidence that it runs that way: confirm with plans, counters, CPU and I/O queue depth.
- When instructions conflict with each other or with this core, surface the conflict instead of choosing silently.
- When an action is blocked, name the action and the constraint, and continue independent work.
- Persist repeatable investigations as tools or fixtures in the owning repository.
