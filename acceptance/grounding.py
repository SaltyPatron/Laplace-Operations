"""Check ordinary traversal alongside role projection on a populated read-only installation."""
import argparse
import json
from pathlib import Path
import sys

from corpus_effect import database_signature, probe, remote, target_options, verified_target
from installed_parity import sha256
from role_evidence import read_claims, verify_steps


# The same functional expectations as the live native turn tests. Check
# what the client would stream, including on resource-limited responses.
CASES = (
    ("What is the capital of France?", "Paris"),
    ("Compare a hound and a wolf", (("hound", "dog", "hunting"), ("wolf", "canine", "packs"))),
    ("What is a dog?", (("Canis", "domesticated"),)),
    ("How does lightning work?", (("discharge", "lightning"),)),
    ("What is the capital of Zorgblax?", ()),
    ("What is Zorgblax?", ()),
    ("What is the capital of Mars?", ()),
    ("What is the capital of banana?", ()),
    ("Did Napoleon invent TCP/IP?", ()),
)


def check(case, groups):
    if case["work"]["truncated"]:
        return False
    if not groups:
        return (case["disposition"].startswith("abstained:") and not case["text"]
                and not case["trace"] and not case["work"]["tokens_out"])
    if not case["disposition"].startswith("complete:") or not case["trace"]:
        return False
    if isinstance(groups, str):
        return case["text"] == groups
    return all(any(word.casefold() in case["text"].casefold() for word in group) for group in groups)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    target_options(parser)
    args = parser.parse_args()
    if args.host and not args.worker:
        return remote(args.host, "acceptance/grounding.py")
    if args.worker and not args.host:
        parser.error("The remote worker requires --host")
    config, engine, _, env, conn, query, server = verified_target(args)
    print(json.dumps(dict(host=config["host"], engine=sha256(engine), server=server,
                          revisions=config.get("revisions"), firmware=sha256(Path(env["LAPLACE_FIRMWARE"])))), flush=True)
    status = 0
    for prompt, groups in CASES:
        case, = probe(engine, env, conn, [(prompt, None, None)], None)
        case.pop("matched")
        case.pop("expected")
        case.pop("abstention_reason", None)
        case["passed"] = check(case, groups)
        if groups:
            case["verified"] = verify_steps(case, read_claims(query, [case]))
            case["passed"] &= case["verified"]
        print(json.dumps(case), flush=True)
        status |= int(not case["passed"])
    if database_signature(query) != server:
        raise ValueError("Server or scoped reader changed during comparison")
    return status


if __name__ == "__main__":
    sys.exit(main())
