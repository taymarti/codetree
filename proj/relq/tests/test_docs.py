"""The code in docs/ runs, and prints what the page says.

All ```python blocks of a page run in order, in one namespace, in a process and an empty folder of their own.
So nothing can be used on a page that the page hasn't defined. A ```text block right after one is its
output. Blocks marked ```python proposed show something that doesn't exist yet or needs a server. They have to parse,
and every name in them has to be defined or explained.

    python tests/test_docs.py            # check every page
    python tests/test_docs.py --write    # put what the code prints into the pages
"""
import ast
import builtins
import io
import logging
import os
import re
import subprocess
import sys
import tempfile
import traceback
from contextlib import redirect_stdout
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PAGES = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
BLOCK = re.compile(r"^```python\n(.*?)^```\n(?:\n```text\n(.*?)^```\n)?", re.M | re.S)
PROPOSED = re.compile(r"^```python proposed\n(.*?)^```\n", re.M | re.S)
NOISE = re.compile(r"# Starting io\.deephaven|# io\.deephaven\.|deephaven\.\w+Dir=")  # what an embedded server says at its start
SLOW = {"deephaven.md": "deephaven_server"}  # pages that need more than relq itself


def unknown(code: str, space: dict) -> list[str]:
    """What is wrong with a proposed block: it has to parse, and each name in it has to be one that the page
    defines, that the block defines, or that a comment in the block explains, as in `# db: the database`."""
    try:
        nodes = list(ast.walk(ast.parse(code)))
    except SyntaxError as e:
        return [f"a proposed block doesn't parse: {e}"]
    known = {*space, *dir(builtins), *re.findall(r"# (\w+): ", code)}
    known |= {n.id for n in nodes if isinstance(n, ast.Name) and not isinstance(n.ctx, ast.Load)} | {n.arg for n in nodes if isinstance(n, ast.arg)}
    known |= {n.name for n in nodes if isinstance(n, (ast.FunctionDef, ast.ClassDef))} | {(a.asname or a.name).split(".")[0] for n in nodes if isinstance(n, (ast.Import, ast.ImportFrom)) for a in n.names}
    return [f"a proposed block uses {x!r}, and nothing says what it is" for x in sorted({n.id for n in nodes if isinstance(n, ast.Name)} - known)]


def play(page: Path, write: bool) -> list[str]:
    """Run a page. Returns what is wrong with it."""
    text, space, wrong = page.read_text(), {"__name__": "__main__"}, []
    out, last, said = [], 0, io.StringIO()
    logging.getLogger("relq").addHandler(logging.StreamHandler(said))
    for m in BLOCK.finditer(text):
        line = text[:m.start()].count("\n") + 1
        printed = io.StringIO()
        try:
            with redirect_stdout(printed):
                exec(compile("\n" * line + m[1], str(page), "exec"), space)
        except Exception:
            wrong.append(f"line {line}: {traceback.format_exc(limit=-3)}")
            break
        got = "".join(x.rstrip() + "\n" for x in printed.getvalue().splitlines() if not NOISE.match(x))
        if "a listener of" in said.getvalue():
            wrong.append(f"line {line}: {said.getvalue()}")
            break
        if got != (m[2] or ""):
            wrong.append(f"line {line}: the page says\n{m[2] or ''}\nbut the code prints\n{got}")
        out.append(text[last:m.start()] + f"```python\n{m[1]}```\n" + (f"\n```text\n{got}```\n" if got else ""))
        last = m.end()
    else:
        for m in PROPOSED.finditer(text):
            wrong += [f"line {text[:m.start()].count(chr(10)) + 1}: {x}" for x in unknown(m[1], space)]
        if write:
            page.write_text("".join(out) + text[last:])
            wrong = [x for x in wrong if "proposed" in x]
    return wrong


def alone(page: Path, *more) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as d:
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "python"), os.environ.get("PYTHONPATH", "")])}
        return subprocess.run([sys.executable, __file__, "--page", str(page), *more], cwd=d, env=env, capture_output=True, text=True, timeout=300)


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_page(page):
    if page.name in SLOW:
        pytest.importorskip(SLOW[page.name])
    r = alone(page)
    assert r.returncode == 0, r.stdout[-4000:] + r.stderr[-2000:]


def test_links():
    """Links between pages, and to files of the project, lead somewhere."""
    for p in PAGES:
        text = p.read_text()
        for to in re.findall(r"\]\((?!https?://)([^)#\s]*)(?:#[^)]*)?\)", text):
            assert not to or (p.parent / to).exists(), f"{p.name}: {to}"
        for to, part in re.findall(r"\]\((?!https?://)([^)#\s]*)#([^)]*)\)", text):
            other = (p.parent / to if to else p).read_text()
            heads = {re.sub(r"[^\w\- ]", "", h.lower()).strip().replace(" ", "-") for h in re.findall(r"^#+ (.*)$", other, re.M)}
            assert part in heads, f"{p.name}: no heading {part!r} in {to or p.name}"


if __name__ == "__main__":
    if "--page" in sys.argv:
        bad = play(Path(sys.argv[sys.argv.index("--page") + 1]), "--write" in sys.argv)
        print("\n".join(bad))
        sys.stdout.flush()
        os._exit(bool(bad))  # a Java machine or a thread of a page may still be there
    failed = 0
    for p in [p for p in PAGES if not (names := [a for a in sys.argv[1:] if not a.startswith("--")]) or p.name in names]:
        r = alone(p, *(["--write"] if "--write" in sys.argv else []))
        failed += bool(r.returncode)
        print(p.name, "ok" if not r.returncode else "\n" + r.stdout[-3000:] + r.stderr[-1500:])
    sys.exit(bool(failed))
