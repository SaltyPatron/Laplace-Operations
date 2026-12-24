"""Contract checks for read-only comparisons. Live checks use acceptance/corpus_effect.py."""
import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "acceptance"))
import corpus_effect as effect
import corpus_delta
import role_evidence
import installed_parity
import highway_slots
import grounding


class CorpusEffect(unittest.TestCase):
    def test_subtitle_coverage_keeps_duplicate_and_archive_only_lines_separate(self):
        paths = ["OpenSubtitles/en-ja.txt.zip", "OpenSubtitles/en-it.txt.zip", "OpenSubtitles/README"]
        plan = dict(host="hart-server", release="r", planned=dict(opensubtitles=dict(uncovered_paths=paths)))
        side = dict(sha256="a" * 64, lines=10)
        ja = dict(en=side, ja=side)
        pairs = {"en-it": dict(archive=dict(en=side, it=side), extracted={}, status="archive_only"),
                 "en-ja": dict(archive=ja, extracted=ja, status="identical")}
        report = dict(host="hart-server", revisions={"Laplace-Engine": "r"}, pairs=pairs)
        summary = corpus_delta.subtitle_coverage(plan, report)
        self.assertEqual(summary["archive_only"], dict(pairs={"en-it": 10}, line_pairs=10))
        self.assertEqual(summary["identical"]["line_pairs"], 10)
        for invalid in (dict(report, host="other"), dict(report, pairs={}), dict(report, revisions={}),
                        dict(revisions=report["revisions"], pairs=pairs)):
            with self.assertRaises(ValueError):
                corpus_delta.subtitle_coverage(plan, invalid)
        pairs["en-it"]["archive"]["it"] = dict(bytes=4)
        with self.assertRaisesRegex(ValueError, "verified aligned"):
            corpus_delta.subtitle_coverage(plan, report)

    def test_active_modular_client(self):
        with TemporaryDirectory() as root:
            current = Path(root).resolve() / "current"
            release = current.parent / "candidate"
            db = dict(operator_client=dict(role="laplace", command="laplace"), prefix=str(release.parent),
                      installed_config=str(release.parent / "client.json"), host="hart-server",
                      database="laplace", port=5432, socket="/tmp")
            Path(db["installed_config"]).write_text(json.dumps(db))
            revisions = {"Laplace-Engine": "a" * 40}
            files = {}
            for name in ("bin/laplace", "share/prepared/tier0.bin", "share/prepared/tier0.flags",
                         "share/prepared/tier0.highway", "share/firmware/program.firmware"):
                path = release / name
                path.parent.mkdir(exist_ok=True, parents=True)
                path.write_text(name)
                files[name] = installed_parity.sha256(path)
            manifest = dict(schema="laplace.modular-package/v1", revisions=revisions, files=files)
            (release / "package.json").write_text(json.dumps(manifest))
            digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
            release = release.rename(release.with_name(digest))
            if sys.platform == "win32":
                import _winapi
                _winapi.CreateJunction(str(release), str(current))
            else:
                current.symlink_to(release, target_is_directory=True)
            selected = dict(release=str(release), executable=str(release / "bin/laplace"),
                            installation=db["installed_config"], database_host="/tmp", database="laplace",
                            database_role="laplace", data="/vault/Data", inputs={"models": "/vault/models"},
                            revisions=revisions)
            with patch.object(installed_parity, "run", return_value=json.dumps(selected)) as run:
                client = installed_parity.modular_client(db)
                run.assert_called_once_with(["laplace", "--where"])
                self.assertEqual(client["engine"], release / "bin/laplace")
                self.assertEqual(client["revisions"], revisions)
                native = dict(selected)
                del native["revisions"]
                run.return_value = json.dumps(native)
                self.assertEqual(installed_parity.modular_client(db)["revisions"], revisions)
                for change in (dict(database="other"), dict(executable="/opt/laplace/bin/laplace"),
                               dict(revisions={}), dict(database_role="other")):
                    run.return_value = json.dumps(dict(selected, **change))
                    with self.assertRaises(ValueError):
                        installed_parity.modular_client(db)
                run.return_value = json.dumps(selected)
                (release / "share/prepared/tier0.highway").write_text("stale")
                with self.assertRaisesRegex(ValueError, "tier0.highway"):
                    installed_parity.modular_client(db)

    def test_grounding_distinguishes_exact_answer_from_buried_mentions(self):
        case = dict(work=dict(truncated=False), trace=[{}], disposition="complete: answer", text="Paris")
        self.assertTrue(grounding.check(case, "Paris"))
        for change in (dict(text="definition mentioning Paris"), dict(trace=[]), dict(work=dict(truncated=True))):
            self.assertFalse(grounding.check(dict(case, **change), "Paris"))

    def test_trace_selection_cannot_change_the_prompt_or_the_witness_scope(self):
        watched, witness = "a" * 32, "b" * 32
        prompt = "A question"
        policy = dict(scoped=True, scope_count=1)
        def read(case, events, ordinal):
            case.update(policy=policy)
        def probe(entries):
            lines = [dict(event="watch", entries=entries), dict(event="work")]
            with patch.object(effect, "run", return_value="\n".join(map(json.dumps, lines))) as run, \
                    patch.object(effect, "read_turn", read):
                result, = effect.probe("engine", {"LAPLACE_FIRMWARE": "program"}, "db",
                                       [(prompt, None, None)], [witness], [watched])
                command = run.call_args.args[0]
                self.assertIn("--read", command)
                self.assertEqual(command[command.index("--witness-ids")+1], witness)
                self.assertEqual(command[command.index("--watch-ids")+1], watched)
                self.assertEqual(command[command.index("--")+1:], [prompt])
                return result
        self.assertEqual(probe([{"id": watched}])["watch"][0]["entries"], [{"id": watched}])
        for invalid in ([], [{"id": witness}], [{"id": watched}, {"id": watched}]):
            with self.assertRaisesRegex(ValueError, "incomplete candidate trace"):
                probe(invalid)

    def test_slot_retirement_preserves_identity_but_reassignment_does_not(self):
        bank = {"role": {"offset": "8", "list": "upos"}}
        slot = {"key": "NOUN", "id": "a" * 32, "status": "live"}
        original = bank, {"upos": {"0": slot}}
        retired = bank, {"upos": {"0": dict(slot, status="retired")}}
        report = highway_slots.compare(original, retired)
        self.assertTrue(report["identities_preserved"])
        self.assertEqual(report["lists"]["upos"]["status_changes"], [["0", "live", "retired"]])
        for changed in ((bank, {"upos": {"0": dict(slot, id="b" * 32)}}),
                        (bank, {}), ({"role": dict(bank["role"], offset="9")}, original[1])):
            self.assertFalse(highway_slots.compare(original, changed)["identities_preserved"])

    def test_group_omits_all_versions(self):
        sources = {v: {"source": k} for v, k in
                   (("d", "x"), ("a", "x"), ("b", "y"), ("c", "z"))}
        self.assertEqual(list(effect.scopes(sources, None, [["x", "z"], ["y"]])),
                         [([], ["a", "b", "c", "d"]), (["x", "z"], ["b"]), (["y"], ["a", "c", "d"])])
        for selected, omit in [(["x"], [["x"]]), (["x"], [["y"]]), (["unknown"], []),
                               (None, [["x", "x"]]), (None, [["unknown"]])]:
            with self.assertRaises(ValueError):
                list(effect.scopes(sources, selected, omit))

    def test_shared_label_uses_filename_evidence(self):
        a, b = "a" * 32, "b" * 32
        def query(sql):
            if "laplace_witnesses_named()" in sql:
                return [["UD", a, None], ["UD", b, a]]
            return [[w, names] for w, names in ((a, ["first.conllu", "last.conllu"]), (b, ["index.md"])) if w in sql]

        with TemporaryDirectory() as root:
            recipes = Path(root)
            rows = []
            for name, pattern in (("treebanks", "*.conllu"), ("docs", "*.md")):
                rows.append(dict(source=name, purpose="grammar"))
                path = recipes / name
                path.mkdir()
                (path / "source").write_text("witness UD\n")
                (path / "parse.recipe").write_text("match " + pattern + "\n")
            with patch.object(effect, "read_list", return_value=rows):
                self.assertEqual(effect.registry(query, recipes),
                                 {a: {"source": "treebanks", "lineage": a}, b: {"source": "docs", "lineage": a}})
                (recipes / "docs/parse.recipe").write_text("match *\n")
                with self.assertRaisesRegex(ValueError, "Ambiguous"):
                    effect.registry(query, recipes)

    def test_missing_and_excluded_testimony(self):
        case = dict(binding=None, disposition="complete", trace=[{"claim_id": "x"}])
        for rows in ([], [{"witness": "outside"}], [{"witness": "inside"}, {"witness": "outside"}]):
            with patch.object(effect, "read_claims", return_value={"x": dict(testimony=rows)}):
                with self.assertRaisesRegex(ValueError, "in-scope testimony"):
                    effect.evaluate([case], None, ["inside"], {})

    def test_shared_lineage_is_not_an_independent_replacement(self):
        sources = {"a": dict(source="one"), "b": dict(source="two")}
        def testimony(witness):
            return dict(witness=witness, lineage="copied")
        a, b = testimony("a"), testimony("b")
        base = dict(occurrences=[], binding={"focus": 2}, trace=[], obligations=[], text="value",
                    passed=True, expected="value", disposition="complete", work=dict(truncated=False),
                    support={"link": [a, b], "role": [a]})
        variant = dict(base, support={"link": [b]}, binding=None, passed=False, text="", disposition="abstained: gap")
        summary = corpus_delta.contributions(base, sources)
        self.assertEqual(summary["one"]["sole_source"], ["role"])
        self.assertEqual(summary["two"]["sole_source"], [])
        change, = corpus_delta.delta([3], [base], [variant], ["a", "b"], ["b"], sources)
        self.assertEqual(change["first_difference"], "focus")
        self.assertEqual(change["retained_shared_lineages"], ["copied"])
        self.assertEqual(change["all_testimony_withheld"], ["role"])
        self.assertEqual(change["selected_claims_dropped"], ["role"])
        self.assertEqual(change["changed_testimony"], ["link"])
        self.assertEqual(change["after"], "missing_answer")
        self.assertEqual(corpus_delta.outcome(dict(variant, text="unrelated")), "incorrect_output")
        self.assertEqual(corpus_delta.outcome(dict(variant, trace=[{}], work={"truncated": True})),
                         "truncated_with_output")

    def test_receipt_replay_rejects_mixed_targets_and_changed_inputs(self):
        inputs = dict(event="inputs", sources={"a": dict(source="one"), "b": dict(source="two")},
                      revisions={"Laplace-Engine": "v1"}, host="hart-server", engine="engine",
                      suite="transfer", case_numbers=[4])
        case = dict(occurrences=[], trace=[], obligations=[], text="", expected=None, passed=True,
                    work={"truncated": False}, support={}, disposition="abstained: missing")
        baseline = dict(event="baseline", cases=[case], scope=["a","b"], omit=[])
        trial = dict(baseline, event="omit", scope=["a"], omit=["two"])
        repeat = dict(baseline, event="repeat")
        plan = dict(host="hart-server", release="v1", planned={"one": {"status": "planned"}})
        records = [inputs, baseline, trial, repeat]
        result = corpus_delta.analyze(records, plan)
        self.assertTrue(result["reproduced"])
        self.assertIsNone(result["sources"]["two"]["plan"])
        self.assertEqual(result["sources"]["one"]["selected_claims"], {})
        with self.assertRaisesRegex(ValueError, "different corpus selections"):
            corpus_delta.analyze(records, dict(plan, selections={"one": {"release": "changed"}}))
        with self.assertRaisesRegex(ValueError, "same installed"):
            corpus_delta.analyze(records, dict(plan, release="v2"))
        with self.assertRaisesRegex(ValueError, "witness set"):
            corpus_delta.analyze([inputs, baseline, dict(trial, scope=["b"])])
        with self.assertRaisesRegex(ValueError, "failed to reproduce"):
            corpus_delta.analyze([inputs, baseline, trial, dict(repeat, cases=[dict(case, text="different")])])

    def test_common_scope_keeps_matching_trunks_and_lineages_only(self):
        a, b, c = ("a" * 32, "b" * 32, "c" * 32)
        sources = {k: dict(source="same-recipe", lineage=k) for k in (a, b, c)}
        inputs = dict(event="inputs", sources=sources, engine="client", host="desktop",
                      revisions={"Laplace-Engine": "version", "Laplace-Native": "native"}, case_numbers=[1],
                      server=dict(highway="highway", tier0="rom", extension="ext", pg=18),
                      suite="transfer", seed=1, firmware="program", highway="file")
        case = dict(occurrences=[dict(index=0, exact_df=5)], trace=[], obligations=[], text="",
                    passed=True, expected=None, policy={"fan": 8}, work={"truncated": False},
                    support={}, disposition="abstained: missing")
        one = dict(event="baseline", scope=[a, b], cases=[case], omit=[])
        two = dict(one, scope=[a, c])
        left, right = [inputs, one], [dict(inputs, host="server"), two]
        scope = corpus_delta.common_scope(left, right)
        self.assertEqual(effect.selected_sources(sources, scope), {a: sources[a]})
        for changed in ({}, {a: dict(sources[a], lineage=c)}, {a: dict(sources[a], source="other")}):
            with self.assertRaises(ValueError):
                effect.selected_sources(changed, scope)
        with self.assertRaisesRegex(ValueError, "Witness populations differ"):
            corpus_delta.compare_installed(left, right)
        with self.assertRaises(ValueError):
            effect.selected_sources(sources, dict(scope, prompt="do not forward"))
        left[1] = dict(one, scope=[a])
        right[1] = dict(two, scope=[a], cases=[dict(case, occurrences=[dict(index=0, exact_df=7)])])
        trial, = corpus_delta.compare_installed(left, right)["trials"]
        self.assertEqual(trial["matching_text"], 1)
        self.assertEqual(trial["matching_decision_ids"], 0)  # Neither receipt supplied one.
        self.assertEqual(trial["db_probes"], [None, None])
        self.assertEqual(trial["matching_recorded_stages"], 0)
        self.assertEqual(trial["cases"][0]["first_difference"], "frequency")
        with self.assertRaisesRegex(ValueError, "firmware"):
            corpus_delta.compare_installed(left, [dict(inputs, firmware="changed"), right[1]])
        with self.assertRaisesRegex(ValueError, "lineage"):
            corpus_delta.common_scope(left, [dict(inputs, sources={a: dict(sources[a], lineage=c)}), right[1]])

    def test_shared_answer_does_not_prove_shared_decision_or_support(self):
        before = dict(text="same", decision_id="a", support={"q": ["w"]}, disposition="complete",
                      trace=[{"claim_id": "q"}], obligations=[], work={"db_probes": 3})
        after = dict(before, decision_id="b", support={"q": ["v"]}, work={"db_probes": 0})
        summary = corpus_delta.trial_summary([before, before], [before, after])
        self.assertEqual(summary["matching_text"], 2)
        self.assertEqual(summary["matching_decision_ids"], 1)
        self.assertEqual(summary["matching_dispositions"], 2)
        self.assertEqual(summary["matching_support"], 1)
        self.assertEqual(summary["matching_traces"], 2)
        self.assertEqual(summary["matching_obligations"], 2)
        self.assertEqual(summary["db_probes"], [6, 3])
        with self.assertRaises(ValueError):
            corpus_delta.trial_summary([before], [])

    def test_lexical_projection_requires_the_same_concept_and_prompt_order(self):
        def row(*parts):
            return dict(ordered=True, parts=list(parts), positive=True, matches=1, testimony=[{}], witnesses=["w"])
        paths = {"a": dict(row("phrase", "relation", "left"), source_path=["a", "s", "b"]),
                 "b": row("word", "relation", "right"), "left": row("phrase", "lang1", "concept"),
                 "right": row("word", "lang2", "concept")}
        step = dict(lexical_source_sense="left", lexical_target_sense="right", lexical_source_claim="a",
                    lexical_concept="concept", claim_id="b", attribution_input="b", id="word")
        case = dict(occurrences=[{"id": v} for v in ["a", "s", "b"]], trace=[step])
        self.assertTrue(role_evidence.verify_steps(case, paths))
        for bad in (dict(paths, right=row("word", "lang2", "other")),
                    dict(paths, a=dict(paths["a"], source_path=["b", "s", "a"])),
                    dict(paths, b=dict(paths["b"], testimony=[]))):
            self.assertFalse(role_evidence.verify_steps(case, bad))

    def test_truncation_never_confirms_an_abstention(self):
        case = dict(binding=None, disposition="truncated: budget", trace=[], expected=None,
                    matched=True, work=dict(truncated=True))
        with patch.object(effect, "read_claims", return_value={}):
            report = effect.evaluate([case], None, ["inside"], {})
            self.assertEqual((report["passed"], report["abstained"], report["truncated"]), (0, 0, 1))
            case["work"]["truncated"] = False
            with self.assertRaisesRegex(ValueError, "work counters"):
                effect.evaluate([case], None, ["inside"], {})


if __name__ == "__main__":
    unittest.main()
