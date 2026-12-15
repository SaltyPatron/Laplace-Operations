"""Exercise package inputs on a real checkout without changing a developer's index."""
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "installation"))
from source_revision import package_key, retain_packages, source_revision


class PackageSourceTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args])

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        self.git("config", "core.hooksPath", "disabled-hooks")
        self.tracked = self.root / "input.bin"
        self.tracked.write_bytes(b"\0initial")
        (self.root / ".gitignore").write_bytes(b"build/\n")
        self.git("add", "input.bin", ".gitignore")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "base", "--no-gpg-sign")
        self.head = self.git("rev-parse", "HEAD").decode().strip()

    def test_untracked_path_bytes_and_reuse(self):
        self.assertEqual(source_revision(self.root), self.head)
        (self.root / "build").mkdir()
        (self.root / "build" / "cache").write_bytes(b"generated")
        self.assertEqual(source_revision(self.root), self.head)
        source = self.root / "新 file.h"
        source.write_bytes(b"\0A")
        first = source_revision(self.root)
        self.assertNotEqual(first, self.head)
        source.write_bytes(b"\0B")
        self.assertNotEqual(first, source_revision(self.root))
        source.write_bytes(b"\0A")
        self.assertEqual(first, source_revision(self.root))
        renamed = source.rename(self.root / "new.h")
        self.assertNotEqual(first, source_revision(self.root))
        renamed.unlink()
        self.assertEqual(self.head, source_revision(self.root))

    def test_staged_binary_and_new_dependency(self):
        self.tracked.write_bytes(b"\0changed")
        dirty = source_revision(self.root)
        self.assertNotEqual(dirty, self.head)
        self.git("add", "input.bin")
        self.assertEqual(dirty, source_revision(self.root))
        source = self.root / "impl.c"
        source.write_bytes(b"one")
        first = source_revision(self.root)
        self.assertNotEqual(first, dirty)
        source.write_bytes(b"two")
        self.assertNotEqual(first, source_revision(self.root))
        source.unlink()
        self.tracked.unlink()
        self.assertNotIn(source_revision(self.root), (self.head, dirty, first))

    def test_toolchain_and_dependency_selection_invalidate_the_prefix(self):
        profile = self.root / "build/toolchain"
        shutil.copytree(Path(__file__).resolve().parents[1] / "toolchain", profile)
        key = package_key(self.root, ["LaplaceNative_DIR=first"], profile)
        self.assertTrue(key.startswith(self.head + "-"))
        self.assertNotEqual(key, package_key(self.root, ["LaplaceNative_DIR=other"], profile))
        contract = profile / "determinism.tsv"
        contract.write_bytes(contract.read_bytes().replace(b"precise", b"changed"))
        self.assertNotEqual(key, package_key(self.root, ["LaplaceNative_DIR=first"], profile))

    def test_reuse_of_oldest_prefix_preserves_the_selection_and_incomplete_work(self):
        root = self.root / "build/packages/laplace-engine"
        prefixes = [root / (self.head + "-" + str(i) * 12) for i in range(5)]
        for i, path in enumerate(prefixes):
            cmake = path / "lib/cmake/LaplaceEngine"
            cmake.mkdir(parents=True)
            (cmake / "LaplaceEngineConfig.cmake").write_text("set(LaplaceEngine_FOUND TRUE)")
            os.utime(path, (100 + i, 100 + i))
        pending = root / (self.head + ".partial")
        pending.mkdir()
        retain_packages(prefixes[0])
        self.assertEqual(set(root.iterdir()), {prefixes[0], *prefixes[-2:], pending})
        with self.assertRaises(ValueError):
            retain_packages(pending)


if __name__ == "__main__":
    unittest.main()
