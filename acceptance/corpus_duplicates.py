"""Compare the actual inputs that can supply competing votes for one release."""
import gzip
import hashlib
import json
from pathlib import Path
import sys

OPS = Path(__file__).resolve().parents[1]


def fingerprint(path):
    opener = gzip.open if path.suffix==".gz" else open
    sha = hashlib.sha256()
    size = rows = 0
    with opener(path, "rb") as data:
        for block in iter(lambda:data.read(1024*1024), b""):
            size += len(block)
            sha.update(block)
            rows += block.count(b"\n")
    return dict(bytes=size, sha256=sha.hexdigest(), line_breaks=rows)


def audio(path):
    ids = {}
    with path.open("rb") as stream:
        for row in stream:
            sentence, recording, other = row.rstrip(b"\r\n").split(b"\t",2)
            key = (int(sentence), int(recording))
            if key in ids:
                raise ValueError("Duplicate sentence/recording within " + path.name)
            ids[key] = hashlib.sha256(other).digest()
    return ids


def compare(root):
    main = audio(root / "Tatoeba/sentences_with_audio.csv")
    older = audio(root / "Tatoeba/audio/sentences_with_audio.csv")
    shared = main.keys() & older.keys()
    print(json.dumps(dict(audio=dict(main=len(main), alternate=len(older), same_keys=len(shared),
                                     changed_attribution=sum(main[k]!=older[k] for k in shared)),
                          conceptnet={p.name:fingerprint(p) for p in sorted((root / "ConceptNet").glob("*csv*"))}),
                     indent=2))


if __name__=="__main__":
    if sys.argv[1:]==["--worker"]:
        compare(Path("/vault/Data"))
    else:
        sys.path.insert(0,str(OPS/"installation"))
        from linux_job import package, execute
        script="acceptance/corpus_duplicates.py"
        sys.exit(execute("hart-server",package("Laplace-Operations", OPS,[script]),
            ["ionice","-c","3","nice","-n","19","python3","-B",script,"--worker"],capture=False,timeout=None).returncode)
