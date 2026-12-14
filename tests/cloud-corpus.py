"""Focused checks for corpus snapshots. No network, cloud writes or database needed."""
from pathlib import Path
import json
import io
import gzip
from collections import Counter
import hashlib
from unittest.mock import patch
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "acceptance"))
import cloud_corpus as corpus
import corpus_plan
import corpus_duplicates
import corpus_languages
import ud_audit
import unicode_evidence
sys.path.insert(0, str(corpus.OPS / "cloud"))
import publisher


class CloudCorpus(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.source = self.root / "Example"
        self.source.mkdir()
        self.out = self.root / "extracted"
        self.out.mkdir()

    def test_edition(self):
        (self.root / "example-source").mkdir()
        (self.root / "example-source" / "source").write_text("root $LAPLACE_DATA/Example-*/data\n")
        catalog = self.root / "data.tsv"
        catalog.write_text("Example-{edition}\trelease\thttps://example.org/\tdata\n")
        def resolve(names):
            return corpus.resolve_sources(["example-source"], self.root, catalog, names)
        self.assertEqual(resolve(["private", "Example-1"]), {"example-source": "Example-1"})
        for names in ([], ["Example-1", "Example-2"], ["../Example-1"]):
            with self.assertRaises(ValueError):
                resolve(names)
        catalog.write_text("Example-1\theld\thttps://example.org/\tdata\n")
        with self.assertRaises(ValueError):
            resolve(["Example-1"])

    def test_archive(self):
        payload = self.source / "入力.txt"
        payload.write_bytes(b"actual\x00\r\n")
        first = self.root / "one"
        with tarfile.open(first, "w:gz") as tar:
            tar.add(payload, arcname="Example/" + payload.name)
        self.assertEqual(corpus.archive_sha256(first), hashlib.sha256(first.read_bytes()).hexdigest())
        self.assertEqual(corpus.unpack(first, self.out, "Example"), (1, payload.stat().st_size))
        self.assertEqual((self.out / "Example" / payload.name).read_bytes(), payload.read_bytes())
        with self.assertRaises(FileExistsError):
            corpus.unpack(first, self.out, "Example")

    def test_pin(self):
        obj = "Example/a.txt"
        metadata = dict(schema="laplace.corpus/v1", bucket="private-bucket", release="a"*36,
                        files={obj: [1, "3"*64]}, sources={"example":"Example"},
                        generations={obj: "345"})
        content = json.dumps(metadata).encode()
        pointer = self.root / "release.json"
        pointer.write_text(json.dumps(dict(bucket=metadata["bucket"],release=metadata["release"],
                           manifest_generation="123",manifest_sha256=hashlib.sha256(content).hexdigest())))
        with patch("subprocess.check_output", return_value=content) as get:
            self.assertEqual(corpus.load_snapshot(pointer), metadata)
            self.assertTrue(get.call_args.args[0][-1].endswith("manifest.json#123"))
            get.return_value = content + b" "
            with self.assertRaises(ValueError):
                corpus.load_snapshot(pointer)
        for changed in (dict(generations={}), dict(sources={"example":"Other"}),
                        dict(generations={obj:"0"}), dict(files={obj:[1,"unverified"]}),
                        dict(files={"Example/../a":[1,"3"*64]},generations={"Example/../a":"11"})):
            with self.assertRaises(ValueError):
                corpus.validate_release({**metadata,**changed})

    def test_catalog(self):
        rows = corpus_plan.read_list()
        required = json.loads((corpus.OPS / "installation/hart-cloud.json").read_text())["required_sources"]
        self.assertEqual([row["source"] for row in rows if row["purpose"]=="foundation"], required)
        self.assertFalse({"agent-transcripts","workspace-code"}.difference(
            row["source"] for row in rows if row["purpose"]=="local"))
        catalog = {row["source"]:dict(after=[]) for row in rows}
        catalog["open-english-wordnet"]["after"]=["cili"]
        corpus_plan.check_order(rows, catalog)
        for broken in (rows[::-1],rows[:-1]):
            with self.assertRaises(ValueError):
                corpus_plan.check_order(broken,catalog)

    def test_published_selection(self):
        rows = corpus_plan.read_list()
        pins = corpus_plan.published(rows)
        seen = set()
        for key, names in pins.items():
            pin = json.loads((corpus.OPS / "cloud" / (key + ".json")).read_text())
            self.assertNotIn(pin["release"], seen)
            self.assertRegex(pin["manifest_sha256"], r"^[0-9a-f]{64}$")
            seen.add(pin["release"])
        with self.assertRaises(ValueError):
            corpus_plan.published([dict(source="workspace-code", purpose="local", release="public")])
        plan = corpus_plan.summarize(["1   abc      not begun             it comes after def\n"], ["abc"])
        self.assertEqual(plan["abc"]["detail"], "it comes after def")

    def test_publisher_xz(self):
        folder = self.source / ".archive"
        folder.mkdir()
        data = b"lexicon"
        name = "Example/omw-2.0/word.xml"
        with tarfile.open(folder / "word.tar.xz", "w:xz") as tar:
            member = tarfile.TarInfo("omw-2.0/word.xml")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
        manifest = {"declarations": [["Example","archive","https://example.org/word.tar.xz","."]],
                    "files": {name:[len(data),hashlib.sha256(data).hexdigest()]}}
        self.assertEqual(publisher.archive_members(self.root, manifest), {name:"Example/.archive/word.tar.xz"})
        manifest["files"][name][0] += 1
        with self.assertRaises(ValueError):
            publisher.archive_members(self.root, manifest)

    def test_description_operands(self):
        def parse(text):
            return unicode_evidence.description(text, {"⿰":2,"⿱":2,"⿿":1,"⿲":3}, set(map(ord,"花山化艹一")))
        self.assertEqual(parse("⿰山花"), ["⿰","山","花"])
        self.assertEqual(parse("⿲山⿱艹化⿿花"), ["⿲","山",["⿱","艹","化"],["⿿","花"]])
        for text in ("⿰花","⿱艹化一","⿰山?"):
            self.assertIsNone(parse(text))

    def test_annotation_counts(self):
        raw = ("# text = Cats run and jump\n"
               "1\tCats\tcat\tNOUN\t_\t_\t2\tnsubj\t2:nsubj|4:nsubj\t_\n"
               "2\trun\trun\tVERB\t_\t_\t0\troot\t0:root\t_\n"
               "3\tand\tand\tCCONJ\t_\t_\t4\tcc\t4:cc\t_\n"
               "4\tjump\tjump\tVERB\t_\t_\t2\tconj\t2:conj\t_\n\n")
        report = dict(counts=Counter(),relations=Counter(),misc=Counter(),head_edges=Counter(),deepest={})
        ud_audit.inspect_file(io.BytesIO(raw.encode()),report,"example")
        self.assertEqual(report["counts"]["words"],4)
        self.assertEqual(report["counts"]["enhanced_edges"],5)
        self.assertEqual(report["counts"]["enhanced_different"],1)
        self.assertEqual(report["deepest"]["edges"],2)
        ud_audit.inspect_file(io.BytesIO(raw.replace("2\tconj","3\tconj").encode()),report,"cycle")
        self.assertEqual(report["counts"]["cyclic_trees"],1)

    def test_compressed_duplicates(self):
        lines = "a\tb\nc\td\n".encode()
        original, packed = self.root / "sample.csv", self.root / "sample.csv.gz"
        original.write_bytes(lines)
        packed.write_bytes(gzip.compress(lines))
        self.assertEqual(corpus_duplicates.fingerprint(original),corpus_duplicates.fingerprint(packed))

    def test_language_scope(self):
        records = [{"word":"猫","lang_code":"ja","translations":[{"word":"γάτα","lang_code":"el"}]},
                   {"word":"猫","lang_code":"cmn-Hans"}, {"redirect":"other"}]
        entries, translations = corpus_languages.wiktionary(map(json.dumps,records))
        self.assertEqual(entries, {"ja":1,"cmn-Hans":1})
        self.assertEqual(translations, {"el":1})
        codes={"ja":"jpn","cmn":"cmn","mul":"mul"}
        labels={"jpn":["I","L","Japanese"],"cmn":["I","L","Mandarin"],"mul":["S","S","Multiple"]}
        entries.update(["mul","qaf","cmn"])
        report=corpus_languages.classify({"entries": entries},codes,{},labels)["entries"]
        self.assertEqual(report["codes"],{"jpn":1,"cmn":2})
        self.assertEqual(report["unknown"],{"qaf":1,"mul":1})

    def test_archive_boundary(self):
        for name, kind in [("Example/../other", tarfile.REGTYPE), ("/foo", tarfile.REGTYPE),
                           ("Other/a", tarfile.REGTYPE), ("Example/link", tarfile.SYMTYPE),
                           ("Example/.git/secret", tarfile.REGTYPE), ("Example/link", tarfile.LNKTYPE)]:
            bad = self.root / "bad"
            with tarfile.open(bad, "w:gz") as tar:
                member = tarfile.TarInfo(name)
                member.type = kind
                tar.addfile(member)
            with self.assertRaises(ValueError):
                corpus.unpack(bad, self.out, "Example")
        self.assertEqual(list(self.out.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
