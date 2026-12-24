"""#234: drop CSS left over from the pre-redesign Update Manager.

A rule is removed only when it is a single line and every selector in it names
a class or id from DEAD. Run with --check to verify, against the page's own
markup and scripts, that no DEAD name is used anywhere (a removed rule then
cannot match any element, so rendering is unchanged).
"""
import argparse
import re
import sys
from pathlib import Path

DEAD = ("asrplus-update-badge", "asrplus-update-heading", "asrplus-update-node",
        "asrplus-update-note", "asrplus-update-select", "asrplus-update-target",
        "asrplus-update-versions", "update-check-panel", "update-manager-batch-status",
        "update-manager-batch-steps", "update-manager-progress", "update-manager-review")
# The first, narrower dialog rule is fully overridden by the #263 redesign rule
# (same selector, same properties, later in the file).
SHADOWED = ".asrplus-update-dialog { width: min(560px, calc(100vw - 30px)); max-height: 85dvh; overflow: auto; }\n"
ORPHAN_COMMENTS = ("/* Durable installation progress. */\n",
                   "/* #232: one readable, theme-independent status badge per node. */\n")
NAME = re.compile(r"[.#]([A-Za-z_][\w-]*)")


def dead_rule(line):
    m = re.fullmatch(r"([^{}]+)\{[^{}]*\}\s*\n?", line)
    if not m:
        return False
    return all(set(NAME.findall(sel)) & set(DEAD) for sel in m.group(1).split(","))


def clean(css):
    if css.count(SHADOWED) == 1 and css.count(".asrplus-update-dialog {") == 2:
        css = css.replace(SHADOWED, "")
    for comment in ORPHAN_COMMENTS:
        css = css.replace(comment, "")
    lines = [line for line in css.splitlines(keepends=True) if not dead_rule(line)]
    css = "".join(lines)
    css = css.replace("/* #232: manual check status stays separate from the install review. */\n", "")
    return re.sub(r"\n{3,}", "\n\n", css)


def used(root):
    text = "".join(p.read_text(errors="ignore") for p in Path(root).iterdir()
                   if p.suffix in (".php", ".js", ".html"))
    return [n for n in DEAD if re.search(r"(?<![\w-])" + re.escape(n) + r"(?![\w-])", text)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root", help="web folder holding asrplus.css and the page's markup and scripts")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    found = used(args.root)
    if found:
        sys.exit("still used, not removing: " + " ".join(found))
    if args.check:
        return
    path = Path(args.root) / "asrplus.css"
    old = path.read_text()
    new = clean(old)
    path.write_text(new)
    print(f"{path}: {len(old.splitlines())} -> {len(new.splitlines())} lines")


if __name__ == "__main__":
    main()
