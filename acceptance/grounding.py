"""Check ordinary traversal alongside role projection on a populated read-only installation."""
import argparse
import json
from pathlib import Path
import sys

from corpus_effect import database_signature, probe, registry, remote, scopes, target_options, verified_target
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
    ("What type of clouds produce thunderstorms?", "cumulonimbus"),
    ("What type of clouds prevent thunderstorms?", ()),
    ("What type of clouds do not produce thunderstorms?", ()),
    ("What type of thunderstorms produce clouds?", ()),
    ("Which clouds produce thunderstorms?", "cumulonimbus"),
    ("What type of clouds bring thunderstorms?", "cumulonimbus"),
    ("What kind of clouds produce thunderstorms?", "cumulonimbus"),
    ("What color of clouds produce thunderstorms?", ()),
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
    parser.add_argument("--reader", choices=["product", "release"], help="Exercise the product CLI or a retained desktop client")
    parser.add_argument("--release-root", type=Path, help="IIS web directory or retained client directory on desktop")
    parser.add_argument("--registered", action="store_true", help="Restrict reads to the installed corpus registry")
    parser.add_argument("--omit", action="append", help="With --registered, withhold a source from the read-only scope")
    parser.add_argument("--watch", action="append", help="Trace a specific entity ID in the existing pass, repeatable")
    parser.add_argument("--case", type=int, choices=range(1, len(CASES)+1), action="append")
    args = parser.parse_args()
    if args.watch:
        args.watch = [value.lower() for value in args.watch]
    if args.release_root and (not args.reader or args.host):
        parser.error("--release-root requires a desktop --reader")
    if args.host and not args.worker:
        return remote(args.host, "acceptance/grounding.py")
    if args.worker and not args.host:
        parser.error("The remote worker requires --host")
    if args.omit and not args.registered:
        parser.error("--omit requires --registered")
    config, engine, share, env, conn, query, server = verified_target(args)
    ids = None
    if args.registered:
        sources = registry(query, share / "recipes")
        _, ids = list(scopes(sources, None, [args.omit] if args.omit else []))[-1]
    print(json.dumps(dict(host=config["host"], engine=sha256(engine), server=server,
                          reader=args.reader or ("candidate" if args.candidate else "operator"),
                          witnesses=ids, withheld=args.omit,
                          abi=sha256(config["abi"]) if "abi" in config else None,
                          revisions=config.get("revisions"), firmware=sha256(Path(env["LAPLACE_FIRMWARE"])))), flush=True)
    status = 0
    for index, (prompt, groups) in enumerate(CASES, 1):
        if args.case and index not in args.case:
            continue
        case, = probe(engine, env, conn, [(prompt, None, None)], ids, args.watch)
        case.pop("matched")
        case.pop("expected")
        case.pop("abstention_reason", None)
        case["passed"] = check(case, groups)
        if groups:
            case["verified"] = verify_steps(case, read_claims(query, [case], ids))
            case["passed"] &= case["verified"]
        print(json.dumps(case), flush=True)
        status |= int(not case["passed"])
    if args.registered and registry(query, share / "recipes") != sources:
        raise ValueError("Witness registry changed during scoped read")
    if database_signature(query) != server:
        raise ValueError("Server or scoped reader changed during comparison")
    return status


if __name__ == "__main__":
    sys.exit(main())
