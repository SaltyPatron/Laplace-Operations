"""Locate loops that may cross a database or service boundary.

Run from the component checkout with Python 3. The report is a review queue.
A per-partition scan, a batch advance and a per-row SQL call can all appear.
C/C++ and C# use balanced tokens and a direct call graph within each component.
Indirect calls, macros, reflection, overloaded methods and generated code need
manual review. Python uses its AST. No connection or source mutation is needed.
"""
import argparse
import ast
from bisect import bisect_right
from collections import defaultdict, deque
from pathlib import Path
import re

COMPONENTS = {
    'Laplace-postgres': ['src'], 'Laplace-Engine': ['src'], 'Laplace-Native': ['src'],
    'Laplace-MCP': ['native'], 'Laplace-UCI': ['src'], 'Laplace': ['app'],
    'Laplace-Operations': ['installation', 'development', 'corpora', 'storage', '.']
}
TOKEN = re.compile(r'''//[^\n]*|/\*.*?\*/|"""[\s\S]*?"""|@"(?:""|[^"])*"|
    "(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[A-Za-z_]\w*|\S''', re.X | re.S)
BOUNDARY = re.compile(
    r'PQ(?:exec\w*|sendQuery\w*|prepare|putCopyData)|db_call(?:_try)?|call_st|SPI_execute\w*|'
    r'index_(?:beginscan\w*|rescan|getbitmap)|table_beginscan\w*|systable_beginscan\w*|'
    r'lp_pg_(?:lookup_\w+|indexed_keys|read_attestation_pk\w*|gin_scan_container_rows|'
    r'holders_direct|claims_each\w*direct|solve_scoped_standings)|'
    r'Execute(?:NonQuery|Reader|Scalar|Sql\w*)?(?:Async)?|SaveChanges(?:Async)?|'
    r'Query(?:Single|First|Multiple)?(?:Async)?|SendAsync|GetFromJsonAsync|PostAsJsonAsync|'
    r'(?:ToList|ToArray|FirstOrDefault|SingleOrDefault|Any|Count)Async|'
    r'execute(?:many)?|psql|sql|query|urlopen|fetchall|fetchone')
LOOPS = {'for', 'while', 'foreach', 'do'}
KEYWORDS = LOOPS | {'if', 'else', 'return', 'switch', 'sizeof', 'catch', 'using', 'lock', 'nameof'}


def source_calls(code):
    """Yield caller, callee, line, enclosing loop line or zero."""
    starts = [m.start() for m in re.finditer('\n', code)]
    tokens = [(m[0], bisect_right(starts, m.start())+1) for m in TOKEN.finditer(code)
              if not m[0].startswith(('//', '/*', '"', "'", '@"'))]
    word = [x for x, _ in tokens]
    stack, pair = [], {}
    for i, w in enumerate(word):
        if w in ('(', '{', '['):
            stack.append(i)
        if w in (')', '}', ']') and stack:
            j = stack.pop()
            pair[i], pair[j] = j, i

    def end(j):
        if j >= len(word):
            return j
        if word[j] == '{':
            return pair.get(j, j)
        if word[j] in ('if', 'for', 'while', 'foreach') and j+1 in pair:
            return end(pair[j+1]+1)
        while j < len(word) and word[j] not in (';', '}'):
            j = pair[j]+1 if word[j] in ('(', '{', '[') and j in pair else j+1
        return j

    active, func, until = [], '<global>', -1
    for i, (w, line) in enumerate(tokens):
        if i > until:
            func = '<global>'
        while active and active[-1][0] < i:
            active.pop()
        if w in LOOPS:
            body = i+1 if w == 'do' else pair.get(i+1, i)+1
            active.append((end(body), line))
        if not w.isidentifier() or w in KEYWORDS or i+1 >= len(word) or word[i+1] != '(':
            continue
        after = pair.get(i+1, i)+1
        if after < len(word) and word[after] == '{' and after in pair and i > until:
            func, until = w, pair[after]
        else:
            yield func, w, line, active[-1][1] if active else 0


def python_calls(code):
    tree = ast.parse(code)
    def walk(node, func, loop):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            func, loop = node.name, 0
        if isinstance(node, (ast.For, ast.AsyncFor, ast.While, ast.ListComp, ast.SetComp,
                             ast.DictComp, ast.GeneratorExp)):
            loop = node.lineno
        if isinstance(node, ast.Call):
            yield func, getattr(node.func, 'attr', getattr(node.func, 'id', '')), node.lineno, loop
        for child in ast.iter_child_nodes(node):
            yield from walk(child, func, loop)
    yield from walk(tree, '<global>', 0)


def paths(calls):
    """Shortest possible named chain to a boundary, including wrapped reads."""
    callers, route = defaultdict(set), {}
    for func, name, *_ in calls:
        if BOUNDARY.fullmatch(name):
            route[name] = (name,)
        if func != '<global>':
            callers[name].add(func)
    pending = deque(sorted(route))
    while pending:
        name = pending.popleft()
        for caller in sorted(callers[name]):
            if caller not in route:
                route[caller] = (caller,) + route[name]
                pending.append(caller)
    return route


def audit(root, component):
    calls = []
    files = set()
    for name in COMPONENTS[component]:
        base = root / component / name
        for path in sorted(base.glob('*') if name == '.' else base.rglob('*')):
            if not path.is_file() or path.suffix not in {'.c', '.h', '.cpp', '.cs', '.py'}:
                continue
            if path in files or set(path.parts) & {'obj', 'bin', 'vendor', 'third_party', 'node_modules'}:
                continue
            files.add(path)
            code = path.read_text(encoding='utf-8-sig')
            scan = python_calls if path.suffix == '.py' else source_calls
            for item in scan(code):
                calls.append((*item, path.relative_to(root).as_posix()))
    route = paths(calls)
    rows = [(file, line, loop, func, ' -> '.join(route[name])) for func, name, line, loop, file
            in calls if loop and name in route]
    return len(files), rows


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--root', type=Path, default=Path(__file__).resolve().parents[2])
    p.add_argument('--component', action='append', choices=COMPONENTS)
    p.add_argument('--summary', action='store_true')
    args = p.parse_args()
    if not args.summary:
        print('file', 'line', 'loop_line', 'caller', 'possible_call_path', sep='\t')
    for component in args.component or COMPONENTS:
        count, rows = audit(args.root, component)
        if args.summary:
            print(component, count, 'files,', len(rows), 'potential calls in loops')
        else:
            for row in rows:
                print(*row, sep='\t')


if __name__ == '__main__':
    main()
