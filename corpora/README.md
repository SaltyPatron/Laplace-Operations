# Mathematical sources

## Source preparation and admission

Set `LAPLACE_DATA` to the local source directory and select the development database before loading. The two Riemann collections are separate editions. Their project manifests pin different Lean and Mathlib versions. The Lean grammar records syntax, declarations, import names, identifiers, bodies and placeholder occurrences. An occurrence can include keywords and local variables. Only an elaborator can resolve it to a particular declaration in a particular environment.

From the Operations checkout, use the ordinary dataset names to prepare files on a download host. Use the Engine source names to plan and admit them. Deploying code does not load the datasets.

```sh
./data.sh fetch Alpoge OpenAI-Math OpenMath LaTeX-Math
laplace ingest --plan alpoge-rh-2026 openai-erh-2026
laplace ingest alpoge-rh-2026 openai-erh-2026
```

The two edition recipes require Unicode. ISO, OpenMath and the notation mapping are separate witnesses. To examine the effect of the mathematical vocabulary, take the initial measurements before running `laplace ingest openmath latex-math`. Use `--one` only when prerequisites are already admitted. On a pre-staged desktop, `python corpora/alpoge.py --offline --root "$env:LAPLACE_DATA"` and `python corpora/riemann.py --offline --root "$env:LAPLACE_DATA"` verify the local inputs. The Linux grammar build accepts a pinned local wheel via `LAPLACE_PDFIUM_WHEEL` and installs the PDF reader with its notices.

Capture the native file trunks during admission. Reuse the completed log to compare the source bytes with their manifests. `verify_riemann.py` compares those roots and observation totals with the published graph and verifies the original syntax of the entry file. A successful comparison establishes what was recorded. It supplies no Lean kernel verdict.

```powershell
$source = 'openai-erh-2026'  # or alpoge-rh-2026
laplace ingest --plan $source
laplace ingest --one --trunks --batch-mb 18 $source *> "$env:LAPLACE_WORK/$source.log"
if ($LASTEXITCODE) { throw "Admission failed for $source" }
python corpora/riemann_roots.py $source --read-log "$env:LAPLACE_WORK/$source.log" --output "$env:LAPLACE_WORK/$source.json"
python corpora/verify_riemann.py $source --host HART-DESKTOP --roots "$env:LAPLACE_WORK/$source.json"
```

For a new decomposition without admission, omit `--read-log`. The tool invokes the named source once and passes the batch size to the native reader. When comparing a build with an installed release, specify `--engine`, `--expect-grammars` and `--expect-recipes` so a different client configuration is detected before parsing.

The Lean recipe retains identifier occurrences in ordered syntax. It assigns declaration names, signatures, implementations, inductive constructor names and explicit placeholders. A named argument within parentheses can contain `:=`. Equation bodies can begin with patterns. Resolve dependencies with evidence from the Lean environment. The same spelling can refer to different declarations. The earlier recipe also emitted `referenced identifier` for lexical occurrences. A changed recipe can change the source trunk for identical files. Installing the recipe leaves previously published witnesses intact. Check for an existing reading before registering a changed trunk as another witness.

## Inspecting a reading

MCP `file_outline` accepts a file handle or path suffix. For a declaration outline, pass `relations` as `["imported module", "declared namespace", "declaration signature", "declares constructor"]`. For manuscript references use `["defines label", "references label", "cites"]`. Each returned reading identifies the claim and its three constituents. The occurrence number is the one-based order among the file's claims before selection. Source byte offsets are zero-based and exclude the end. The optional `include_text` field returns the original text. `compare_declarations.py` checks it against each file digest and checks the selected triples against the recorded placements.

To inspect a subject, its claim and an enclosing record together, pass their IDs in a PostgreSQL array. The query returns the ordered children with their run counts, direct testimony with registration, the projected series and any consensus row. A projected series can exist without a direct vote on the enclosing record. One witness can contribute many occurrences.

```powershell
$ids = "{$subject,$claim,$record}"
psql -XwqAt -h HART-DESKTOP -d laplace -v ids=$ids -f corpora/inspect_evidence.sql
```

Supply named witness sets to compare the native scoped standings for those same handles in one snapshot. Each `scoped` entry is null when the selected witnesses supply no standing. An empty set selects no witnesses. The `consensus` field always reads the stored row, even when the selected set is empty. A parent can have a scoped result through containment while its stored row is absent.

```powershell
$scopes = @{first=@($first); second=@($second); both=@($first,$second); neither=@()} | ConvertTo-Json -Compress
psql -XwqAt -h HART-DESKTOP -d laplace -v ids=$ids -v "scopes=$scopes" -f corpora/inspect_evidence.sql
```

Current inventories include the November PDF note and December PDF manuscript. Pass --legacy-without-pdf when verifying or rendering older receipts that omit those files. For an existing native run, give riemann_roots.py the completed --trunks log with --read-log. It checks every input checksum and requires an exact one-to-one correspondence of paths before accepting roots.

Use the installed engine and its matching client configuration for these checks. Run verify_project_readings.py with a Python installation containing pypdfium2. It checks every package against the JSON source, compares TOML settings with tomllib, and compares every PDF page handle with the native reading of a separate plain text extraction. verify_bibliography.py compares cited keys and referenced labels with the actual manuscript definitions and walks the cited item's subtree to the source URL. The URL-to-file check uses the locally staged acquisition manifest and digest. It does not grant that manifest the authority of a proof author.

```powershell
python verify_project_readings.py --data $env:LAPLACE_DATA --output "$env:LAPLACE_WORK/projects.json"
python verify_bibliography.py --data $env:LAPLACE_DATA --output "$env:LAPLACE_WORK/bibliography.json"
psql -XwqAt -h HART-DESKTOP -d laplace -v witness=$sourceId -f inspect_imports.sql -o "$env:LAPLACE_WORK/imports.psv"
python verify_imports.py "$env:LAPLACE_WORK/$source.json" "$env:LAPLACE_WORK/imports.psv" --data $env:LAPLACE_DATA --output "$env:LAPLACE_WORK/imports.json"
```

For Windows packaging, installation/prepare-pdfium.py accepts a local PDFium DLL, its SHA256 pin, its distribution license directory and a versioned destination. Set pdfium_runtime and pdfium_sha256 in the installation declaration. The client packager includes the library and notices in the release digest. PDF text extraction does not perform OCR or prove a formula.

Use `inspect_decomposition.sql` with a root ID to rehash each ordered path and check its leaves. `inspect_recovery.sql` compares grouped and individual native testimony for an ordinal range under a file collection. Both can expand large subgraphs. Choose a relevant subtree for large collections.

## Intersections across witnesses

From the Operations repository, set `$first` and `$second` to registered witness IDs and `$comparison` to a PostgreSQL array of registered IDs. A historical comparison needs a record of the earlier roots. The current registry alone cannot establish which handles existed at a previous time.

```powershell
psql -XwqAt -h HART-DESKTOP -d laplace -v first=$first -v second=$second -v comparison=$comparison -f corpora/witness_intersections.sql -o "$env:LAPLACE_WORK/shared.psv"
python -m corpora.inspect_witness_paths "$env:LAPLACE_WORK/shared.psv"
python -m corpora.inspect_witness_paths "$env:LAPLACE_WORK/shared.psv" --show $handle
```

The first command follows all three sets of witness DAGs. Reuse its output for further inspections of that snapshot. The summary counts each shared ID once per scope and each physicality in its stored tier. Leaves have no physicality and are counted separately. In text, singleton collapse means a tier measures the resulting tree height. Verify what a path represents through the ordered children and its use in the source. The last command uses the installed MCP reader to check tiers, show the selected handles and their children, and return their projected series. A record can inherit support even when it has no direct attestation row. Check the exact claim and witness against attestation for a direct vote.

For a disk round trip, supply the selected source ID and an unused destination outside the input tree. The native reader obtains both paths and bytes from the stored source. The check compares the closed output files with the input bytes and the manifest hashes, then records each comparison in a sidecar journal. It accepts inclusive `--first` and `--last` ranges for disjoint exports. A range is only evidence for its own files.

```powershell
python render_riemann.py $source --root $env:LAPLACE_DATA --host HART-DESKTOP --source-id $sourceId --roots "$env:LAPLACE_WORK/$source.json" --destination "$env:LAPLACE_WORK/export/$source"
```

## Checking the source of an apparent match

Run these checks from the Operations directory with `$env:PYTHONPATH = (Get-Location).Path`. Use the same release and source manifest throughout. Pass `--jobs N` to `render_riemann.py` for disjoint native readers. `--resume` with the same range and job count validates each ledger, the disk files and their merged order. A missing ledger entry requires a fresh database read.

`verify_comment_text.py --data DATA --readings READINGS --grammars GRAMMARS --output OUTPUT` checks the original Tree-sitter comment spans against native UAX #29 readings and their containment below the individual file roots. Use the directory containing the installed grammar libraries. For formula evidence, collect the Lean files with formula readings and the TeX manuscript in separate `ingest --no-load --entities --trunks -s SOURCE FILE...` runs. Keep stdout in a paths file and stderr in a roots file. Give `verify_comment_formulas.py` their `--paths`, `--roots`, `--paper-paths`, `--paper-roots`, plus `--root` (edition directory), `--readings`, `--witness`, `--export` (three columns from `verify_math.CLAIMS` using `psql -qAt`) and `--output`. It reconciles counts and checks shared expression handles through MCP.

Use `--entry MODULE` on `verify_imports.py` to follow the import placements verified against the original source headers. Repeat the flag to compare different roots. Imports outside the manifest terminate the walk. The report describes reachable files. It cannot identify the constants used in an elaborated proof.

For example, after the December export, compare the challenge files to the implementations. The reader checks the projected series, standing and ordered triples through the installed MCP. Keep all same-name candidates, including different signatures and different bodies. Name equality on its own does not establish the same reference.

```powershell
$work = $env:LAPLACE_WORK
$erh = 'lean/OAI/NumberTheory/ExtendedRiemannHypothesis'
python corpora/compare_declarations.py --readings "$work/openai-erh-2026.json" --verification "$work/imports.json" --export "$work/imports.psv" --left lean/ComparatorChallenges/ExtendedRiemannHypothesis.lean lean/ComparatorChallenges/HeckeArtin.lean --right "$erh/Main.lean" "$erh/FormalConjectures.lean" --output "$work/declarations.json"
psql -Xwq --csv -h HART-DESKTOP -d laplace -v first=$first -v second=$second -f corpora/compare_readings.sql -o "$work/objects.csv"
```

`compare_readings.sql` counts exact objects in the same predicate position across two witnesses. Reconcile each source's claim totals with `audit_math_testimony.sql`. Two distinct claims can share the same implementation body. To vary one child, pass `-v body=ID -v slot=ORDINAL -v roots=ARRAY` to `inspect_body_shape.sql`. The query checks every other ordered child, all runs and the witnessed implementation role. The changed child can be any handle. Inspect the source and binding context before concluding a variable was renamed.

Use `inspect_package.sql` with `-v package=mathlib -v roots=ARRAY` to compare revisions. The name and pin must share a package subject within the same witness. The casing of the package in a manifest can differ from the imported module name. The shared import alone cannot establish which dependency revision was selected.

For inputs that should stay outside the database, use `compare_candidate_paths.py --host HOST --first ID --second ID --candidate NAME PATHS ROOTS --output OUTPUT`. Supply native diagnostics for each file set as above. Repeat `--candidate` for other sets. Only descendants of the named file roots enter this comparison. It uses the native witness walk to count exact intersections with either or both published DAGs. A shared spelling gives no language or mathematical testimony by itself.

For the signed-in Explore graph tests, set `LAPLACE_DECEMBER_READING` and `LAPLACE_NOVEMBER_READING` to the two `verify_riemann.py` JSON reports for the selected dev release. The graph check reads witness and collection identities from these files so an older recipe cannot silently supply the expected root.

## Dictionary and notation

The projections are Laplace derivatives of the [OpenMath Content Dictionaries](https://openmath.org/cd/), distinct from the original documents. Their original licenses and attribution are in the accompanying verbatim XML files. Keep the originals, NOTICE and sources.json with the projections. Each symbol identifies the dictionary URL, version, name, role and description. Example and property XML in the projection is normalized for lookup. The original XML preserves spelling and whitespace. A referenced symbol can belong to a dictionary outside this selection.

```powershell
python openmath.py "$env:LAPLACE_DATA/OpenMath" --fetch
laplace ingest --one openmath
laplace ingest --one latex-math
```

Omit `--fetch` to regenerate from the local files. The two sources have separate authorities. Laplace supplies `notation.tsv` and the native rational operations. OpenMath supplies the symbol definitions. Every calculation requires a formula triple under the selected manuscript witness and affirmative testimony for the name and notation of each operation. The caller chooses the witness IDs. The command returns a calculation receipt without changing the source author's testimony.

```powershell
$paper = (Get-ChildItem "$env:LAPLACE_DATA/OpenAI-Math/erh-2026-12-12/preprints/*/build/main.tex").FullName
python verify_math.py --host HART-DESKTOP --paper $paper --receipts "$env:LAPLACE_WORK/math.jsonl"
$r = Get-Content "$env:LAPLACE_WORK/math.jsonl" | ForEach-Object { ConvertFrom-Json $_ } |
    Where-Object { $_.latex -ceq '$1/(2q)$' } | Select-Object -First 1
laplace math --source-id $r.source --dictionary-id $r.dictionary --notation-id $r.notation $r.claim q=3
```

The verifier counts all formula claims, checks raw integer fractions against the original manuscript, tests altered authorities and bindings, and checks the returned operator triples in the selected database. A receipt for a comparison reports the truth of that comparison under the supplied bindings. It cannot establish a universally quantified assertion.

### Recording checked calculations

This opt-in path materializes distinct, closed results and the symbols used to compute them. The verifier requires an independent check against the original for every computed form. It refuses to export results that depend on bindings. Keep the calculation lineage stable across runs.

```powershell
$file = "$env:LAPLACE_WORK/exact.statement"
python verify_math.py --host HART-DESKTOP --paper $paper --statements $file
if ($LASTEXITCODE) { throw 'Calculation validation failed' }
laplace witness --as 'Laplace exact arithmetic on December ERH' --class ToolchainVerification --lineage 'Laplace exact rational arithmetic' $file
if ($LASTEXITCODE) { throw 'Calculation witness admission failed' }
python verify_math.py --host HART-DESKTOP --paper $paper --verify-published
```

The last command checks that the expression and operation IDs match the corresponding manuscript and dictionary handles. It also checks that the manuscript witness does not claim the computed results.

## Locating a reading and checking single-slot variations

Keep one set of inputs per pair of editions. Use the same installed MCP and PostgreSQL target throughout. Set `$work` to the evidence folder, `$first` and `$second` to the two witness IDs and `$comparison` to the baseline witness array. Use the shared path export above. Save the five raw columns from `laplace_witness_overlap` as `counts.psv`. The formatted scope totals in `witness_overlap.sql` are a different projection.

```powershell
$db = @('-Xwq','-v','ON_ERROR_STOP=1','-h','HART-DESKTOP','-d','laplace')
$pair = @('-v',"first=$first",'-v',"second=$second",'-v',"comparison=$comparison")
"SELECT * FROM laplace_witness_overlap(ARRAY[:'first'::blake3],ARRAY[:'second'::blake3],:'comparison'::blake3[]);" | psql @db @pair -At -o "$work/counts.psv"
psql @db @pair --csv -v 'slots={4,6}' -f corpora/implementation_slots.sql -o "$work/bodies.csv"
python corpora/rank_implementations.py "$work/bodies.csv" "$work/ranked.json" --slots 4 6 --limit 25
python corpora/check_intersections.py --host HART-DESKTOP --ranked "$work/ranked.json" --rows "$work/shared.psv" --counts "$work/counts.psv" --output "$work/checked.json"
psql @db --csv -v "witness=$second" -f corpora/reading_index.sql -o "$work/index.csv"
python corpora/locate_readings.py --report "$work/imports.json" --inventory "$work/openai-erh-2026.json" --export "$work/imports.psv" --index "$work/index.csv" --ranked "$work/ranked.json" --checked "$work/checked.json" --output "$work/placements.csv"
```

The last command uses the second edition's verified file inventory, import report and ordered placements. To locate the selected shared claims and bodies for the first edition, pass its corresponding files and omit `--index`. The locator checks the complete ordered inventory and reconciles the selected occurrence totals with source paths. A repeated formula within one record can have several tokens per game. Join readings on witness and claim. Group name and signature by declaration subject within the same file placement. Filter the index by role to suppress implementations. An implementation row contains its handle without the tactic text.

Use the same slot order for extraction and ranking. The candidate key omits exactly one ordered child and retains the width and run vector. A key is a local grouping aid, never a stored entity or a new attestation. The reader rechecks every selected body against ordered native constituents, including all run lengths. Each group needs at least two different replacements. Groups can intersect, so their occurrence counts cannot be added. Whitespace alone can vary. For a single candidate use `inspect_body_shape.sql` as a separate check. The highest shared record check expects embedded claim triples and reports the wrapper's direct rows separately from the projected series and the enclosed claims.

For live API graph tests, set `LAPLACE_TEST_CONNINFO` and supply `LAPLACE_NOVEMBER_READING` and `LAPLACE_DECEMBER_READING` from `verify_riemann.py` for the selected release. These are also the two inputs of `verify-graph-walk.mjs`.

## Core mathematical, formal-proof, and algorithm corpora

The core mathematical estate decomposes symbols, notation crosswalks, ontologies, formulas, integer sequences, formal proofs, and polyglot algorithms losslessly into the shared 4-table substrate (zero blob storage):

| Engine source | Fetch name | Format / contents |
| :--- | :--- | :--- |
| `openmath` | `OpenMath` | OpenMath 2 Content Dictionaries (`*.ocd`, `symbols.tsv`, `properties.tsv`) — canonical symbol definitions, CMP/FMP properties, and roles |
| `unicode-math` | `Unicode-Math` | Unicode TR #25 (`MathClassEx.txt`, `unicode-math-table.tex`, `tex_aliases.tsv`) — math classes and Unicode ↔ LaTeX symbol crosswalks |
| `latex-math` | `LaTeX-Math` | Curated Laplace notation map (`notation.tsv`) binding LaTeX commands to OpenMath URIs and exact rational operations |
| `wikidata-catalog` | `Wikidata-Catalog` | All Wikidata properties (`P...`) and core mathematical/scientific ontology root classes |
| `wikidata-math` | `Wikidata-Math` | Curated Mathematics & Formula cartridge (`P2534` defining formulas, `P2159`/`P3752..P3756` complexity, author/discoverer `P61`/`P138`, DLMF/OEIS/ProofWiki/MathWorld/nLab/PlanetMath/EoM crosswalks) |
| `metamath` | `Metamath` | `set.mm` formal proof database (`$a` axioms, `$p` theorems, `$e`/`$f` hypotheses, proof steps, author/date attributions) |
| `oeis` | `OEIS` | Online Encyclopedia of Integer Sequences (`stripped.gz`, `names.gz`) — exact sequence terms, names, and cross-references |
| `mathlib4` | `Mathlib4` | Lean 4 `mathlib4` formal library decomposed via the `lean_laplace` Tree-sitter grammar |
| `the-algorithms` | `The-Algorithms` | Polyglot algorithm reference implementations (C, C++, Python, Rust, Go, Java, TypeScript) decomposed via native Tree-sitter grammars |

### ID-addressable Wikidata cartridges

`corpora/wikidata_cartridge.py` and `corpora/wikidata_cartridges.json` extract topic cartridges (`catalog`, `mathematics`, `formulas`, `physics`, `computer-science`) or arbitrary `Q...` / `P...` identifiers from either a local `latest-all.json.bz2` dump (`--dump`) or the Wikidata API (`--online`):

```powershell
python corpora/wikidata_cartridge.py --cartridge mathematics --out "$env:LAPLACE_DATA/wikidata-math" --online
python corpora/wikidata_cartridge.py --ids Q187235,Q205966,Q167 --out "$env:LAPLACE_DATA/wikidata-cartridges/custom" --online
laplace ingest --one wikidata-catalog
laplace ingest --one wikidata-math
```

The same cartridge list and custom Q/P ID extractor are exposed in the Admin Ingest UI (`/v1/admin/ingest/wikidata/cartridges` and `/v1/admin/ingest/wikidata/extract`).

### Math perfcache (`tier0.math`)

`laplace math-cache` compiles a deterministic binary ROM (`LPPC0001`, mmap'd via `LAPLACE_MATH_CACHE`, defaulting beside `tier0.bin` as `tier0.math`) covering mathematical constants, Unicode TR #25 classes, Unicode math symbols, LaTeX commands/aliases, OpenMath symbols, and bidirectional crosswalks with zero database trips:

```powershell
laplace math-cache --build
laplace math-cache --verify
laplace math-cache --lookup '\zeta'
```
