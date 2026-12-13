#!/usr/bin/env python3
"""Every regression test in scripts/ must actually run.

A test that nothing runs protects nothing: by December 2026, 30 of 193 test
files had silently fallen out of the release gate. Starting from
build-release.sh and the release-gate workflow, follow recognized executable
invocations and chained tests. This is a static wiring check, not runtime coverage. Each test file must be reached, or be reached from
a script listed in docs/qualification/manual-tests.txt with the reason it
cannot run in CI (for example, it needs real Docker).
"""
from __future__ import annotations

import ast
import re
import shlex
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
MANUAL = ROOT / "docs/qualification/manual-tests.txt"
TEST_NAME = re.compile(r"(self-test|selftest|acceptance)[^/]*\.(py|mjs|js|php|sh)$")
REFERENCE = re.compile(r"[A-Za-z0-9_.-]+\.(?:py|mjs|js|php|sh)\b")


def is_test(path: Path) -> bool:
    return bool(TEST_NAME.search(path.name))


def script_index() -> dict[str, list[Path]]:
    index: dict[str, list[Path]] = {}
    for path in sorted(SCRIPTS.rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts:
            index.setdefault(path.name, []).append(path)
    return index


def command_references(path: Path, text: str) -> set[str]:
    """Recognize test invocations, not comments, messages or source fixtures.

    The gate uses direct interpreter calls and literal shell for-lists. Follow
    those forms only; unsupported invocation forms fail closed as orphaned.
    """
    if path.suffix in {".mjs", ".js"}:
        # These runners chain other tests via executable dynamic imports.
        text = re.sub(r"/\*[\s\S]*?\*/", "", text)
        return set(re.findall(r"""(?m)^\s*(?:if\s*\([^\n]*\)\s*)?await import\(['"]\./([^'"]+)['"]\)""", text))
    if path.suffix == ".py":
        # Follow subprocess calls, not arbitrary strings in assertions or comments.
        tree = ast.parse(text)
        references = set()
        def subprocess_call(node):
            return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "subprocess"
                    and node.func.attr in {"run", "check_call", "check_output", "Popen"} and node.args)
        for node in ast.walk(tree):
            if subprocess_call(node):
                for part in ast.walk(node.args[0]):
                    if isinstance(part, ast.Constant) and isinstance(part.value, str):
                        references.update(REFERENCE.findall(part.value))
            if (isinstance(node, ast.For) and isinstance(node.target, ast.Name)
                    and isinstance(node.iter, (ast.List, ast.Tuple))):
                if any(subprocess_call(call) and any(isinstance(part, ast.Name) and part.id == node.target.id
                       for part in ast.walk(call.args[0])) for statement in node.body for call in ast.walk(statement)):
                    for part in node.iter.elts:
                        if isinstance(part, ast.Constant) and isinstance(part.value, str):
                            references.update(REFERENCE.findall(part.value))
        return references
    if path.suffix not in {".sh", ".yml", ".yaml"}:
        return set()
    references = set()
    for line in text.replace("\\\n", " ").splitlines():
        line = line.strip()
        if line.startswith("- run:"):
            line = line[len("- run:"):].strip()
        elif line.startswith("run:"):
            line = line[len("run:"):].strip()
        try:
            tokens = shlex.split(line, comments=True)
        except ValueError:
            continue
        if not tokens:
            continue
        # Literal loop lists are recognized only when the loop body invokes
        # the same variable as the interpreter's script argument.
        if tokens[:1] == ["for"] and len(tokens) >= 4 and tokens[2] == "in":
            variable = re.escape(tokens[1])
            body = re.search(
                r"(?m)^\s*for " + variable + r" in [\s\S]*?^\s*do\s*\n([\s\S]*?)^\s*done\b",
                text,
            )
            if body and re.search(
                r'(?m)^\s*(?:python3?|node|php|sh|bash)\s+["\']?[^\s"\']*\$' + variable + r'["\']?(?:\s|$)',
                body.group(1),
            ):
                references.update(name for token in tokens[3:] for name in REFERENCE.findall(token))
            continue
        if tokens[0] == "run" and path.name == "asr-css-qualification.sh":
            tokens = tokens[2:]
        if tokens and tokens[0] in {"python", "python3", "node", "php", "sh", "bash"}:
            args = iter(tokens[1:])
            for arg in args:
                if arg == "-d" and tokens[0] == "php":
                    next(args, None)
                    continue
                if arg.startswith("-"):
                    continue
                references.update(REFERENCE.findall(arg))
                break
        elif tokens and tokens[0].startswith("./"):
            references.update(REFERENCE.findall(tokens[0]))
    return references


def reached_from(index: dict[str, list[Path]], roots: list[Path]) -> set[Path]:
    seen: set[Path] = set(roots)
    queue = list(roots)
    while queue:
        current = queue.pop()
        try:
            text = current.read_text(errors="replace")
        except OSError:
            continue
        for name in command_references(current, text):
            for target in index.get(name, []):
                if target not in seen:
                    seen.add(target)
                    queue.append(target)
    return seen


def manual_list() -> dict[str, str]:
    entries: dict[str, str] = {}
    if not MANUAL.is_file():
        return entries
    for number, raw in enumerate(MANUAL.read_text().splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        name, _, reason = line.partition(" ")
        if not reason.strip():
            raise SystemExit(f"{MANUAL.relative_to(ROOT)}:{number}: give a reason after the file name")
        if name in entries:
            raise SystemExit(f"{MANUAL.relative_to(ROOT)}:{number}: duplicate entry {name}")
        entries[name] = reason
    return entries


def verify_recognizer() -> None:
    name = "example-self-test.py"
    script = Path("fixture.sh")
    assert command_references(script, f"python3 scripts/{name} # comment") == {name}
    for non_call in (
        f"# python3 scripts/{name}",
        f"echo 'python3 scripts/{name}'",
        f"install -m 755 scripts/{name} /tmp/{name}",
        f"python3 other.py # scripts/{name}",
        f"for test in {name}\ndo\n  # python3 scripts/$test\n  echo \"$test\"\ndone",
    ):
        assert name not in command_references(script, non_call), non_call
    assert command_references(script, f"for test in {name}\ndo\n  python3 scripts/$test\ndone") == {name}
    assert name not in command_references(Path("fixture.py"), f"# subprocess.run(['python3', '{name}'])")
    assert name not in command_references(Path("fixture.py"), f"message = '{name}'")
    js = Path("fixture.mjs")
    assert command_references(js, "await import('./example-self-test.mjs')") == {"example-self-test.mjs"}
    assert not command_references(js, "/*\nawait import('./example-self-test.mjs')\n*/")


def main() -> None:
    verify_recognizer()
    index = script_index()
    tests = {path for paths in index.values() for path in paths if is_test(path)}
    gate_roots = [ROOT / "build-release.sh", ROOT / ".github/workflows/release-gate.yml"]
    reached = reached_from(index, gate_roots)
    manual = manual_list()
    stale = sorted(name for name in manual if name not in index)
    if stale:
        raise SystemExit("manual-tests.txt lists files that no longer exist: " + ", ".join(stale))
    gated_manual = sorted(name for name in manual if any(path in reached for path in index[name]))
    if gated_manual:
        raise SystemExit("manual-tests.txt lists scripts the gate already runs; remove them: "
                         + ", ".join(gated_manual))
    manual_reached = reached_from(index, [path for name in manual for path in index[name]])
    orphans = sorted(str(path.relative_to(ROOT)) for path in tests - reached - manual_reached)
    if orphans:
        raise SystemExit("Regression tests that nothing runs (add them to the gate, or to "
                         "docs/qualification/manual-tests.txt with a reason):\n  " + "\n  ".join(orphans))
    print(f"Test inventory: {len(tests & reached)} run by the gate, "
          f"{len(tests & manual_reached - reached)} manual-only, 0 orphaned")


if __name__ == "__main__":
    main()
