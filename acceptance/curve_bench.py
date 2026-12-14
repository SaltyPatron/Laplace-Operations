"""Time the installed comparison over a local PG socket and replay its exact curves in Native."""
import argparse
import ctypes as c
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import socket
import statistics
import struct
import subprocess
import sys
from time import perf_counter_ns as now

# Tier-one words including a repeated vertex, then two long stored paths.
PAIRS = (
    ("apple-grenade", "fb4a699eb6f2f0321b07939be4ad1e10", "4d5d85c3e0e96d5e0469a85b8220203d", 5, 7),
    ("long", "edc057683bd87de5b0c56bb76774a710", "08c6c820a79b0f36ef30dac02ca660b6", 1012, 994),
)
COMPARE = b"""SELECT side,ordinal,x,y,z,m,frechet,dtw,hausdorff
    FROM laplace_compare_curves4d(decode($1,'hex'),decode($2,'hex'))
    ORDER BY side,ordinal"""
def installation():
    if os.name == "nt":
        root = Path(os.environ.get("LAPLACE_IIS_ROOT", "E:/Data/Laplace/services/laplace-mono-api/web"))
        release = json.loads((root / "active.json").read_text(encoding="utf-8-sig"))["revision"]
        return root / "releases" / release / "laplace.dll", release
    prefix = Path("/opt/laplace/lib")
    return prefix / "liblaplace.so", (prefix / ".laplace-source-revision").read_text().strip()


PTR, INT, STR = c.c_void_p, c.c_int, c.c_char_p


def bind(lib, name, result, *params):
    func = getattr(lib, name)
    func.argtypes = list(params)
    func.restype = result
    return func


def describe(samples):
    ordered = sorted(samples)
    return dict(samples=len(ordered), median_us=statistics.median(ordered) / 1000,
                p95_us=ordered[math.ceil(len(ordered) * .95) - 1] / 1000)


class Pg:
    def __init__(self):
        if os.name == "nt":
            folder = Path(shutil.which("psql")).resolve().parent
            self.dll_path = os.add_dll_directory(str(folder))
            pq = c.CDLL(str(folder / "libpq.dll"))
            connection = b"host=HART-DESKTOP dbname=laplace"
        else:
            pq = c.CDLL("/usr/local/pgsql/lib/libpq.so")
            connection = b"host=/tmp dbname=laplace user=laplace"
        self.exec = bind(pq, "PQexec", PTR, PTR, STR)
        self.prepare = bind(pq, "PQprepare", PTR, PTR, STR, STR, INT, PTR)
        self.prepared = bind(pq, "PQexecPrepared", PTR, PTR, STR, INT, PTR, PTR, PTR, INT)
        self.status = bind(pq, "PQresultStatus", INT, PTR)
        self.rows = bind(pq, "PQntuples", INT, PTR)
        self.value = bind(pq, "PQgetvalue", PTR, PTR, INT, INT)
        self.length = bind(pq, "PQgetlength", INT, PTR, INT, INT)
        self.clear = bind(pq, "PQclear", None, PTR)
        self.finish = bind(pq, "PQfinish", None, PTR)
        self.error = bind(pq, "PQerrorMessage", STR, PTR)
        self.conn = bind(pq, "PQconnectdb", PTR, STR)(
            connection + b" port=5432 application_name=laplace-curve-bench connect_timeout=5")
        if not self.conn or bind(pq, "PQstatus", INT, PTR)(self.conn) != 0:
            raise RuntimeError("Local PG connection failed")
        self.clear(self.checked(self.exec(self.conn, b"BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"), 1))
        result = self.checked(self.exec(self.conn, b"""SELECT current_database(),laplace_isa(),laplace_fingerprint(),
            laplace_highway_fingerprint(),(SELECT extversion FROM pg_extension WHERE extname='laplace'),
            (SELECT probin FROM pg_proc WHERE proname='laplace_compare_curves4d')"""))
        self.identity = dict(zip(("db", "isa", "tier0", "highway", "extension", "module"),
                                 [c.string_at(self.value(result, 0, i)).decode() for i in range(6)]))
        self.clear(result)
        self.clear(self.checked(self.prepare(self.conn, b"measure", COMPARE, 2, None), 1))

    def checked(self, result, expected=2):
        if not result or self.status(result) != expected:
            raise RuntimeError(self.error(self.conn).decode())
        return result

    def read(self, result, na, nb):
        curves = [[], []]
        metrics = None
        for i in range(na + nb):
            values = []
            for col in range(9):
                n = self.length(result, i, col)
                if n != (4 if col < 2 else 8):
                    raise ValueError("Missing value or changed SQL type")
                raw = c.string_at(self.value(result, i, col), n)
                values.append(struct.unpack("!i" if col < 2 else "!d", raw)[0])
            if values[:2] != ([1, i+1] if i < na else [2, i-na+1]):
                raise ValueError("Unexpected occurrence order")
            if not all(map(math.isfinite, values[2:])):
                raise ValueError("Nonfinite result")
            curves[values[0]-1].extend(values[2:6])
            if metrics is None:
                metrics = values[6:]
            if metrics != values[6:]:
                raise ValueError("Inconsistent metrics")
        return dict(curves=curves, expected=metrics)

    def buffers(self, x, y):
        # These literals are fixed hexadecimal IDs from PAIRS. Use the same
        # prepared statement for the untimed buffer checks and timed calls.
        command = f"EXPLAIN (ANALYZE, BUFFERS, TIMING OFF, FORMAT JSON) EXECUTE measure('{x}','{y}')"
        plan = self.checked(self.exec(self.conn, command.encode("ascii")))
        try:
            data = json.loads(c.string_at(self.value(plan, 0, 0)))[0]
            root = data["Plan"]
            return {key: root[key] for key in root if key.endswith("Blocks") or key.endswith("Read Time")
                    or key in ("Actual Rows", "Actual Loops")}
        finally:
            self.clear(plan)

    def time_pair(self, pair, n):
        label, x, y, na, nb = pair
        args = (STR * 2)(x.encode(), y.encode())
        first = self.buffers(x, y)
        samples = []
        reference = None
        for i in range(-8, n):
            start = now()
            result = self.prepared(self.conn, b"measure", 2, args, None, None, 1)
            elapsed = now() - start
            try:
                self.checked(result)
                if self.rows(result) != na + nb:
                    raise ValueError("Curve length mismatch")
                if i in (-8, n - 1):
                    data = self.read(result, na, nb)
                    if reference and reference != data:
                        raise ValueError("Results changed during the measurement")
                    reference = data
                if i >= 0:
                    samples.append(elapsed)
            finally:
                self.clear(result)
        raw = [v for curve in reference["curves"] for v in curve] + reference["expected"]
        digest = hashlib.sha256(struct.pack(f"!{len(raw)}d", *raw)).hexdigest()
        return reference, dict(ids=[x, y], lengths=[na, nb], result_sha256=digest,
                               distances=reference["expected"], sql=describe(samples),
                               first_buffers=first, warm_buffers=self.buffers(x, y))


def kernels():
    # Dispatch is cached. Each ISA needs a new process. Keep Python timing
    # overhead small by batching short curve calls, outside the SQL timing.
    if hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    native, _ = installation()
    if os.name == "nt":
        dll_dir = os.add_dll_directory(str(native.parent))
    lib = c.CDLL(str(native))
    active = bind(lib, "lp_cpu_active", c.c_uint32)()
    flags = bind(lib, "lp_cpu_describe", STR, c.c_uint32)(active).decode()
    requested = os.environ["LAPLACE_ISA"]
    if requested != "scalar" and requested not in flags.split():
        raise RuntimeError("Unsupported dispatch level")
    if requested == "scalar" and active:
        raise RuntimeError("Scalar dispatch not selected")
    result = {"dispatch": flags, "times": {}}
    for label, data in json.load(sys.stdin).items():
        a, b = [(c.c_double * len(row))(*row) for row in data["curves"]]
        times = result["times"][label] = {}
        for i, name in enumerate(("lp_frechet4", "lp_dtw4", "lp_hausdorff4")):
            extra = name == "lp_dtw4"
            op = bind(lib, name, c.c_double, PTR, c.c_size_t, PTR, c.c_size_t, *([PTR] if extra else []))
            args = (a, len(a)//4, b, len(b)//4) + ((None,) if extra else ())
            count = 512 if len(a) < 64 else 1
            probe = op(*args)
            expected = struct.pack("!d", data["expected"][i])
            if struct.pack("!d", probe) != expected:
                raise ValueError(f"{name} differs from SQL for {label}: {probe}")
            values = []
            for trial in range(-3, 27):
                start = now()
                for _ in range(count):
                    value = op(*args)
                elapsed = now() - start
                if struct.pack("!d", value) != expected:
                    raise ValueError("Distance bits changed")
                if trial >= 0:
                    values.append(elapsed / count)
            times[name] = values
    print(json.dumps(result))


def run(host, n):
    if socket.gethostname().split(".")[0].lower() != host:
        raise ValueError("Unexpected benchmark host")
    native, release = installation()
    db = Pg()
    measurements = dict(host=host, postgres=db.identity, pairs={}, kernels={},
                        release=release,
                        native_sha256=hashlib.sha256(native.read_bytes()).hexdigest())
    inputs = {}
    try:
        for pair in PAIRS:
            inputs[pair[0]], measurements["pairs"][pair[0]] = db.time_pair(pair, n)
    finally:
        db.finish(db.conn)
    modes = ["scalar", "avx2"]
    if "avx512" in db.identity["isa"].split("dispatch:")[-1].split():
        modes.append("avx512")
    results = measurements["kernels"]
    for offset in range(3):
        for mode in modes[offset:] + modes[:offset]:
            output = subprocess.check_output([sys.executable, "-B", __file__, host, "--kernels"],
                input=json.dumps(inputs), text=True, env=dict(os.environ, LAPLACE_ISA=mode))
            block = json.loads(output)
            item = results.setdefault(mode, dict(dispatch=block["dispatch"], times={}))
            for label, timings in block["times"].items():
                groups = item["times"].setdefault(label, {})
                for name, samples in timings.items():
                    groups.setdefault(name, []).extend(samples)
    for item in results.values():
        for timings in item["times"].values():
            for name, samples in timings.items():
                timings[name] = describe(samples)
    print(json.dumps(measurements, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=["hart-server", "hart-cloud", "hart-desktop"])
    parser.add_argument("--samples", type=int, default=101)
    parser.add_argument("--isa", action="store_true", help="Run the packaged Linux kernel microbenchmarks instead")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--kernels", action="store_true")
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("Expected positive sample count")
    if args.isa and (args.host == "hart-desktop" or args.worker or args.kernels or args.samples != 101):
        parser.error("ISA mode runs the fixed Linux package benchmark")
    if args.kernels:
        kernels()
    elif args.worker or args.host == "hart-desktop":
        run(args.host, args.samples)
    else:
        ops = Path(__file__).resolve().parents[1]
        sys.path.insert(0, str(ops / "installation"))
        from linux_job import execute, package
        if args.isa:
            files = ["acceptance/isa_bench.sh", "acceptance/isa_bench.c"]
            sys.exit(execute(args.host, package("Laplace-Operations", ops, files),
                             ["bash", files[0]], capture=False, timeout=120).returncode)
        script = "acceptance/curve_bench.py"
        command = ["python3", "-B", script, args.host, "--worker", "--samples", str(args.samples)]
        sys.exit(execute(args.host, package("Laplace-Operations", ops, [script]),
                         command, capture=False, timeout=None).returncode)
