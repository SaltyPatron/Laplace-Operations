"""Identify a CMake checkout, including local inputs that Git hasn't indexed."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys


def source_revision(source):
    root = Path(source).resolve(strict=True)

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "safe.directory=" + root.as_posix(), "-C", str(root), *args]
        )

    head = git("rev-parse", "--verify", "HEAD").strip().decode("ascii")
    diff = git("diff", "--no-ext-diff", "--no-textconv", "--no-color", "--binary", head, "--")
    others = git("ls-files", "--others", "--exclude-standard", "-z")
    if not diff and not others:
        return head

    # Frame the patch and each path separately. New files can contain arbitrary
    # binary data and a rename alone can change CMake's input selection.
    digest = hashlib.sha256(hashlib.sha256(diff).digest())
    for name in sorted(filter(None, others.split(b"\0"))):
        path = root / os.fsdecode(name)
        digest.update(name + b"\0")
        content = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                content.update(block)
        digest.update(content.digest())
    return head + "-dirty-" + digest.hexdigest()[:12]


def package_key(source, settings, toolchain=Path(__file__).resolve().parents[1] / "toolchain"):
    """The suffix selects the CMake profile, including the floating-point contract."""
    inputs = {key: os.environ.get(key, "") for key in (
        "LAPLACE_EIGEN_DIR", "LAPLACE_SPECTRA_DIR", "LAPLACE_MATH", "LAPLACE_COREMATH",
        "LAPLACE_BLAKE3_DIR", "LAPLACE_TREESITTER", "LAPLACE_ICU_DIR", "ICU_ROOT",
        "LAPLACE_PG_DIR", "LAPLACE_GRAMMARS", "LAPLACE_DEPSRC")}
    inputs["settings"] = list(settings)
    for name in ("determinism.tsv", "flags.cmake", "laplace.cmake", "source-selection.cmake"):
        inputs[name] = (toolchain / name).read_text(encoding="utf-8")
    math = Path(inputs["LAPLACE_MATH"])
    if math.is_file():
        inputs["math_digest"] = hashlib.sha256(math.read_bytes()).hexdigest()
    profile = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:12]
    return source_revision(source) + "-" + profile


def retain_packages(prefix):
    """Keep the selected prefix and two other completed installations."""
    prefix = Path(prefix)
    root = prefix.parent.resolve(strict=True)
    def owned(path):
        return (re.fullmatch(r"[0-9a-f]{40}(?:-dirty-[0-9a-f]{12})?(?:-[0-9a-f]{12})?", path.name)
                and path.is_dir() and not path.is_symlink() and path.resolve() == root / path.name
                and any(path.glob("lib/cmake/*/*Config.cmake")))

    if root.parent.name != "packages" or not owned(prefix):
        raise ValueError("Unexpected CMake package prefix: " + str(prefix))
    others = (p for p in root.iterdir() if p.name != prefix.name and owned(p))
    for old in sorted(others, key=lambda p: p.stat().st_mtime_ns, reverse=True)[2:]:
        if owned(old):
            shutil.rmtree(old)


if __name__ == "__main__":
    if sys.argv[1] == "retain":
        retain_packages(sys.argv[2])
    elif sys.argv[1] == "package":
        print(package_key(sys.argv[2], sys.argv[3:]))
    else:
        print(source_revision(sys.argv[1]))
