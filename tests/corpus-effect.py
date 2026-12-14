"""Contract checks for read-only comparisons. Live checks use acceptance/corpus_effect.py."""
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "acceptance"))
import corpus_effect as effect
import highway_slots


class CorpusEffect(unittest.TestCase):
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
