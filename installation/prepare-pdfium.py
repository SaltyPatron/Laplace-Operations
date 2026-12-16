"""Stage a local PDFium library and its notices for Windows client packaging."""
import argparse
import hashlib
from pathlib import Path
import shutil
import tempfile


def stage(library, licenses, expected, destination):
    digest = hashlib.sha256(library.read_bytes()).hexdigest()
    if digest != expected.lower():
        raise ValueError(f"PDFium SHA256 differs from the supplied pin: {digest}")
    files = {"pdfium.dll": library}
    for path in licenses.rglob("*"):
        if path.is_file():
            files["licenses/" + path.relative_to(licenses).as_posix()] = path
    if len(files) == 1:
        raise ValueError("Supply the PDFium distribution's license notices")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as folder:
        stage_dir = Path(folder) / "pdfium"
        for name, source in files.items():
            target = stage_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            if target.read_bytes() != source.read_bytes():
                raise ValueError(f"Copy failed for {source}")
        if not destination.exists():
            stage_dir.rename(destination)
        elif (set(files) != {p.relative_to(destination).as_posix() for p in destination.rglob("*") if p.is_file()}
              or any((destination / key).read_bytes() != src.read_bytes() for key, src in files.items())):
            raise ValueError("Use a new version directory for different PDFium inputs")
    print(digest, len(files)-1, "license files", destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--library", type=Path, required=True)
    parser.add_argument("--licenses", type=Path, required=True)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    stage(args.library, args.licenses, args.sha256, args.destination)
