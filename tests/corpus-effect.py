"""Contract checks for read-only comparisons. Live checks use acceptance/corpus_effect.py."""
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
    def test_active_modular_client(self):
        with TemporaryDirectory() as root:
            release = Path(root).resolve() / "current"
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
            selected = dict(release=str(release), executable=str(release / "bin/laplace"),
                            installation=db["installed_config"], database_host="/tmp", database="laplace",
                            database_role="laplace", data="/vault/Data", inputs={"models": "/vault/models"},
                            revisions=revisions)
            with patch.object(installed_parity, "run", return_value=json.dumps(selected)) as run:
                client = installed_parity.modular_client(db)
                run.assert_called_once_with(["laplace", "--where"])
                self.assertEqual(client["engine"], release / "bin/laplace")
                self.assertEqual(client["revisions"], revisions)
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
            return ["first.conllu", "last.conllu"] if a in sql else ["index.md"]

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
        with self.assertRaisesRegex(ValueError, "same installed"):
            corpus_delta.analyze(records, dict(plan, release="v2"))
        with self.assertRaisesRegex(ValueError, "witness set"):
            corpus_delta.analyze([inputs, baseline, dict(trial, scope=["b"])])
        with self.assertRaisesRegex(ValueError, "failed to reproduce"):
            corpus_delta.analyze([inputs, baseline, trial, dict(repeat, cases=[dict(case, text="different")])])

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
