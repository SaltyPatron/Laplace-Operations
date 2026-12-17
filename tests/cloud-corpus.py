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
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "acceptance"))
import cloud_corpus as corpus
import corpus_plan
import corpus_duplicates
import corpus_languages
import ud_audit
import unicode_evidence
sys.path.insert(0, str(corpus.OPS / "cloud"))
import publish
import publisher
import gutenberg


class CloudCorpus(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.source = self.root / "Example"
        self.source.mkdir()
        self.out = self.root / "extracted"
        self.out.mkdir()

    def test_book_ids(self):
        short = self.source / "plain.txt"
        short.write_bytes(b"\xef\xbb\xbf*** START OF THE PROJECT GUTENBERG EBOOK 11 ***\r\n")
        full = self.source / "sloane.txt"
        full.write_bytes(b"Release date: January 1 [eBook #26535]\n*** START OF THE PROJECT GUTENBERG EBOOK SLOANE ***\n")
        self.assertEqual(gutenberg.inventory(self.source), {11: short.name, 26535: full.name})
        self.assertEqual(gutenberg.read_catalog()[26535], "standard-electrical-dictionary-sloane.txt")
        with patch("subprocess.run") as rsync:
            gutenberg.acquire(gutenberg.MIRROR, self.source, {11: short.name})
            with self.assertRaises(ValueError):
                gutenberg.acquire(gutenberg.MIRROR, self.source, {36776: full.name})
            rsync.assert_not_called()
        full.write_bytes(short.read_bytes())
        with self.assertRaises(ValueError):
            gutenberg.inventory(self.source)

    def test_mirror_batch(self):
        def transfer(command, **kwargs):
            self.assertEqual(kwargs["input"], "11/pg11.txt\n84/pg84.txt\n")
            for n in [11, 84]:
                path = Path(command[-1]) / str(n)
                path.mkdir()
                (path / f"pg{n}.txt").write_bytes(
                    f"*** START OF THE PROJECT GUTENBERG EBOOK {n} ***\n".encode())
        books = {11: "alice.txt", 84: "frankenstein.txt"}
        with patch("subprocess.run", side_effect=transfer) as rsync:
            gutenberg.acquire(gutenberg.MIRROR, self.out, books)
            self.assertEqual(gutenberg.inventory(self.out), books)
            rsync.assert_called_once()

    def test_invalid_books(self):
        for bad in [[], [("0", "a.txt")], [("11", "../alice.txt")],
                    [("11", "a.txt"), ("84", "A.txt")]]:
            with self.assertRaises(ValueError):
                gutenberg.selection(bad)
        for content in [b"Release date: [eBook #11]\n",
                        b"[eBook #11]\n*** START OF THE PROJECT GUTENBERG EBOOK 84 ***\n"]:
            (self.out / "invalid.txt").write_bytes(content)
            with self.assertRaises(ValueError):
                gutenberg.inventory(self.out)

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

    def test_plan_distinguishes_omission_from_uncovered_and_repeated_recipes(self):
        lines = ["laplace ingest   plan   example\n", "omitted\t/vault/Data/set/excluded.txt\n",
                 "uncovered\t/vault/Data/set/readme\n", "uncovered\t/vault/Data/set/test.dat\n",
                 "member\t/vault/Data/set/one.zip!/record.txt\n",
                 "  records 2 files\n", "  records 1 file\n", "1  example    planned   1.5\n",
                 "   its root matches 2 directories: it takes the last by name, /vault/Data/set/2\n"]
        row = corpus_plan.summarize(lines, ["example"], root="/vault/Data", include_paths=True)["example"]
        self.assertEqual(row["selected_files"], 3)
        self.assertEqual(row["selected_members"], 1)
        self.assertEqual(row["member_paths"], ["set/one.zip!/record.txt"])
        self.assertEqual(row["omitted"], 1)
        self.assertEqual(row["uncovered"], 2)
        self.assertEqual(row["omitted_paths"], ["set/excluded.txt"])
        self.assertEqual(row["uncovered_extensions"], {"(none)": 1, ".dat": 1})
        self.assertEqual((row["root_matches"], row["selected_root"]), (2, "set/2"))
        self.assertNotIn("uncovered_paths", corpus_plan.summarize(lines, ["example"])["example"])

    def test_parallel_inventory_shares_pair_rules_without_reading_payloads(self):
        ud = self.root / "UD-Treebanks" / "ud-treebanks-release"
        ud.mkdir(parents=True)
        (ud / "fr_example.conllu").touch()
        (self.root / "Tatoeba").mkdir()
        (self.root / "Tatoeba/sentences_detailed.csv").write_bytes(b"1\teng\tExample\n")
        root = self.root / "OpenSubtitles" / "another-folder"
        root.mkdir(parents=True)
        with zipfile.ZipFile(root.parent / "en-zh_CN.txt.zip", "w") as archive:
            for side in ("en", "zh_CN"):
                archive.writestr("OpenSubtitles.en-zh_CN." + side, b"text")
        for side in ("fr", "de"):
            (root / ("OpenSubtitles.fr-de." + side)).write_bytes(b"text")
        with patch.object(zipfile.ZipFile, "open", side_effect=AssertionError("read archive payload")):
            counts = corpus_languages.collect(self.root, "parallel", 1)
        self.assertEqual(counts["OPUS-archives"], {"en": 1, "zh_CN": 1})
        self.assertEqual(counts["OPUS-files"], {"fr": 1, "de": 1})
        (root / "OpenSubtitles.en-ja.en").write_bytes(b"unpaired")
        with self.assertRaisesRegex(ValueError, "Incomplete extracted"):
            corpus_languages.collect(self.root, "parallel", 1)

    def test_opus_pairs_keep_script_variants_and_verify_alignment(self):
        root = self.root / "OpenSubtitles"
        root.mkdir()
        data = {"en": b"one\ntwo", "zh_TW": b"first\nsecond\n"}
        def write_zip():
            with zipfile.ZipFile(root / "en-zh_TW.txt.zip", "w") as output:
                for side, buf in data.items():
                    output.writestr("OpenSubtitles.en-zh_TW." + side, buf)
        write_zip()
        report = corpus_duplicates.subtitles(self.root, verify=True)["en-zh_TW"]
        self.assertEqual(report["status"], "archive_only")
        self.assertEqual(report["archive"]["en"]["lines"], 2)
        for side, buf in data.items():
            (root / ("OpenSubtitles.en-zh_TW." + side)).write_bytes(buf)
        self.assertEqual(corpus_duplicates.subtitles(self.root)["en-zh_TW"]["status"], "identical")
        data["en"] = b"one\nreplacement"
        write_zip()
        self.assertEqual(corpus_duplicates.subtitles(self.root)["en-zh_TW"]["status"], "different")
        data["en"] = b"one"
        write_zip()
        with self.assertRaisesRegex(ValueError, "Unequal alignment"):
            corpus_duplicates.subtitles(self.root)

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

    def test_math_and_riemann_cloud_declarations_and_package(self):
        recipes = corpus.OPS.parent / "Laplace-Engine/recipes"
        if not recipes.is_dir():
            self.skipTest("Laplace-Engine recipes checkout not beside Laplace-Operations")
        names = [
            "openmath", "unicode-math", "latex-math", "wikidata-catalog", "wikidata-math",
            "metamath", "oeis", "mathlib4", "the-algorithms", "alpoge-rh-2026", "openai-erh-2026",
        ]
        sets, rows = publisher.declarations(corpus.OPS, recipes, names)
        self.assertEqual(sets["alpoge-rh-2026"], "Alpoge")
        self.assertEqual(sets["openai-erh-2026"], "OpenAI-Math")
        self.assertEqual(sets["latex-math"], "LaTeX-Math")
        self.assertEqual(sets["wikidata-catalog"], "Wikidata-Catalog")
        self.assertEqual(sets["wikidata-math"], "Wikidata-Math")

        packed_names = publish.package_files(rows)
        for required in (
            "corpora/alpoge.py", "corpora/unpack_alpoge.py", "corpora/alpoge.sha256",
            "corpora/riemann.py", "corpora/openmath.py", "corpora/openmath.sha256",
            "corpora/unicode_math.py", "corpora/wikidata_cartridge.py",
            "corpora/wikidata_cartridges.json", "corpora/metamath.py",
            "corpora/oeis.py", "corpora/mathlib4.py", "corpora/the_algorithms.py",
            "corpora/notation.tsv",
        ):
            self.assertIn(required, packed_names)
            self.assertTrue((corpus.OPS / required).is_file(), f"Missing {required}")

        files = {name: (corpus.OPS / name).read_text(encoding="utf-8") for name in packed_names}
        files["data.tsv"] = "".join("\t".join(row) + "\n" for row in rows)
        files["selection.json"] = json.dumps([sets, rows])
        cfg = publish.build_config("test-proj", "test-bucket", files, rows)
        self.assertEqual(cfg["timeout"], "3600s")
        self.assertEqual(cfg["options"]["machineType"], "E2_STANDARD_2")

        candidates = [
            "OpenMath", "Unicode-Math", "LaTeX-Math",
            "Wikidata/cartridges/catalog", "Wikidata/cartridges/mathematics",
            "Metamath", "OEIS", "Mathlib4", "TheAlgorithms", "Alpoge", "OpenAI-Math",
        ]
        resolved = corpus.resolve_sources(names, recipes, corpus.OPS / "data.tsv", candidates)
        self.assertEqual(resolved["alpoge-rh-2026"], "Alpoge")
        self.assertEqual(resolved["openai-erh-2026"], "OpenAI-Math")
        self.assertEqual(resolved["wikidata-catalog"], "Wikidata/cartridges/catalog")
        self.assertEqual(resolved["wikidata-math"], "Wikidata/cartridges/mathematics")

    def test_packed_archive_release_roundtrip_and_validation(self):
        alpoge_dir = self.root / "Alpoge" / "rh-2026-11-20"
        alpoge_dir.mkdir(parents=True)
        f1 = alpoge_dir / "a.lean"
        f2 = alpoge_dir / "remark.pdf"
        f1.write_bytes(b"theorem rh : True := trivial\n")
        f2.write_bytes(b"%PDF-1.7\n")
        inv = publisher.inventory(self.root, ["Alpoge"])
        archive = self.root / "Alpoge.tar.gz"
        size, sha, count = publisher.pack_directory(self.root, "Alpoge", inv, archive)
        self.assertEqual(count, 2)
        self.assertEqual(size, archive.stat().st_size)

        metadata = dict(
            schema="laplace.corpus/v1",
            bucket="private-bucket",
            release="b" * 36,
            sources={"alpoge-rh-2026": "Alpoge"},
            files=inv,
            generations={},
            archives={
                "Alpoge": dict(
                    object="archives/Alpoge.tar.gz",
                    bytes=size,
                    sha256=sha,
                    generation="987",
                    files=count,
                )
            },
        )
        corpus.validate_release(metadata)
        unpacked_count, _ = corpus.unpack(archive, self.out, "Alpoge")
        self.assertEqual(unpacked_count, 2)
        self.assertEqual(publisher.inventory(self.out, ["Alpoge"]), inv)

        # Reject invalid archive metadata or duplicate direct generation
        bad_dup = {**metadata, "generations": {"Alpoge/rh-2026-11-20/a.lean": "123"}}
        with self.assertRaises(ValueError):
            corpus.validate_release(bad_dup)
        bad_obj = {**metadata, "archives": {"Alpoge": {**metadata["archives"]["Alpoge"], "object": "../escape.tar.gz"}}}
        with self.assertRaises(ValueError):
            corpus.validate_release(bad_obj)


if __name__ == "__main__":
    unittest.main()
