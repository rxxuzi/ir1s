"""コードの形の上限を守らせる (simple-fmt)。

- 関数の本体は 40 行まで (空行と docstring は数えない)
- 引数は 5 個まで (self / cls、*args、**kwargs は数えない)
- 入れ子は 3 段まで
- ファイルは 500 行まで (テストは除く)
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).parent.parent
SOURCES = sorted((ROOT / "src").rglob("*.py"))
FILES = SOURCES + sorted((ROOT / "tests").rglob("*.py"))

MAX_BODY = 40
MAX_PARAMS = 5
MAX_DEPTH = 3
MAX_FILE = 500

Func = ast.FunctionDef | ast.AsyncFunctionDef
BLOCKS = (ast.If, ast.For, ast.AsyncFor, ast.While, ast.With, ast.AsyncWith, ast.Try, ast.Match)


def functions(tree: ast.AST) -> Iterator[Func]:
    return (node for node in ast.walk(tree) if isinstance(node, Func))


def body_lines(fn: Func, lines: list[str]) -> int:
    body = fn.body
    first = body[0]
    if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
        body = body[1:]
    if not body:
        return 0
    span = lines[body[0].lineno - 1 : fn.end_lineno]
    return sum(1 for line in span if line.strip())


def params(fn: Func) -> int:
    args = [*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs]
    return sum(1 for a in args if a.arg not in ("self", "cls"))


def children(node: ast.stmt) -> Iterator[list[ast.stmt]]:
    for name in ("body", "orelse", "finalbody"):
        yield getattr(node, name, [])
    for handler in getattr(node, "handlers", []):
        yield handler.body
    for case in getattr(node, "cases", []):
        yield case.body


def depth(stmts: list[ast.stmt], level: int = 0) -> int:
    deepest = level
    for stmt in stmts:
        if isinstance(stmt, Func | ast.ClassDef) or not isinstance(stmt, BLOCKS):
            continue
        for block in children(stmt):
            # elif は同じ段として数える
            chained = isinstance(stmt, ast.If) and block is stmt.orelse and len(block) == 1
            same = chained and isinstance(block[0], ast.If)
            deepest = max(deepest, depth(block, level if same else level + 1))
    return deepest


@pytest.mark.parametrize("path", FILES, ids=lambda p: str(p.relative_to(ROOT)))
def test_function_limits(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    problems = []
    for fn in functions(ast.parse(source)):
        checks = {
            f"本体が {MAX_BODY} 行を超える": body_lines(fn, lines) > MAX_BODY,
            f"引数が {MAX_PARAMS} 個を超える": params(fn) > MAX_PARAMS,
            f"入れ子が {MAX_DEPTH} 段を超える": depth(fn.body) > MAX_DEPTH,
        }
        problems += [f"{fn.name} (行 {fn.lineno}): {msg}" for msg, bad in checks.items() if bad]
    assert not problems


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: str(p.relative_to(ROOT)))
def test_file_length(path: Path) -> None:
    assert len(path.read_text(encoding="utf-8").splitlines()) <= MAX_FILE
