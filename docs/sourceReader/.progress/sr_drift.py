#!/usr/bin/env python3
"""File-level drift classifier for the sourceReader refresh (HEAD vs doc baseline).

Usage:
  sr_drift.py FILE [FILE...]        classify the given paths
  sr_drift.py --new [DIR]           files present at HEAD, absent at baseline
  sr_drift.py --gone [DIR]          files present at baseline, absent at HEAD
  sr_drift.py --changed [DIR]       present in both, content differs
  sr_drift.py --pairs [DIR]         renamed-looking pairs (gone basename == new basename)

STATUS: SAME | CHANGED | BASELINE-ONLY(removed) | NEW-UNDOCUMENTED
Baseline default edced10bf1f55b169ba72484804a39e5c3a891a1 (override SR_BASELINE).
"""
import json
import os
import subprocess
import sys

REPO = os.environ.get("SR_REPO", "/Users/vincent/workspace/13_RUST/solana/agave")
PROG = os.path.join(REPO, "docs/sourceReader/.progress")
BASE_CACHE = os.path.join(PROG, "baseline_files.json")
BASELINE = os.environ.get("SR_BASELINE", "edced10bf1f55b169ba72484804a39e5c3a891a1")
EXTS = (".rs", ".toml", ".md", ".sh", ".py", ".json", ".yml", ".yaml", ".c", ".h", ".proto")
SKIP = {".git", "target", "node_modules", ".codegraph", "result", "docs"}


def baseline():
    if os.path.exists(BASE_CACHE):
        return set(json.load(open(BASE_CACHE)))
    out = subprocess.run(["git", "ls-tree", "-r", "--name-only", BASELINE],
                         cwd=REPO, capture_output=True, text=True).stdout
    s = {x for x in out.splitlines() if x}
    json.dump(sorted(s), open(BASE_CACHE, "w"))
    return s


def head_files():
    out = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True).stdout
    s = {x for x in out.splitlines() if x}
    for root, dirs, names in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP]
        for n in names:
            rel = os.path.relpath(os.path.join(root, n), REPO)
            s.add(rel)
    return {r for r in s if r.endswith(EXTS)}


def git_status_of(rel):
    """SAME / CHANGED / BASELINE-ONLY / NEW-UNDOCUMENTED"""
    b = baseline()
    h = head_files()
    inb, inh = rel in b, rel in h
    if inb and inh:
        p = os.path.join(REPO, rel)
        if not os.path.exists(p):
            return "CHANGED", "tracked-at-HEAD-via-index-only"
        d = subprocess.run(["git", "diff", "--shortstat", BASELINE, "HEAD", "--", rel],
                           cwd=REPO, capture_output=True, text=True).stdout.strip()
        return ("SAME", "") if not d else ("CHANGED", d)
    if inb and not inh:
        return "BASELINE-ONLY", "removed or moved"
    return "NEW-UNDOCUMENTED", "absent at doc baseline"


def main():
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 2
    if args[0].startswith("--"):
        mode = args[0]
        scope = args[1] if len(args) > 1 else ""
        b, h = baseline(), head_files()
        if mode == "--new":
            items = sorted(r for r in h - b if r.startswith(scope))
            print(f"NEW-UNDOCUMENTED ({len(items)}):")
            for r in items:
                print(f"  {r}")
        elif mode == "--gone":
            items = sorted(r for r in b - h if r.startswith(scope))
            print(f"BASELINE-ONLY removed ({len(items)}):")
            for r in items:
                print(f"  {r}")
        elif mode == "--changed":
            items = sorted(r for r in b & h if r.startswith(scope))
            print(f"candidate changed set: {len(items)}")
            for r in items:
                d = subprocess.run(["git", "diff", "--shortstat", BASELINE, "HEAD", "--", r],
                                   cwd=REPO, capture_output=True, text=True).stdout.strip()
                if d:
                    print(f"  CHANGED {r}  {d}")
        elif mode == "--pairs":
            b2, h2 = baseline(), head_files()
            bn = {}
            for r in b2:
                bn.setdefault(os.path.basename(r), []).append(r)
            print("removed-path vs live-path sharing the same basename:")
            for r in sorted(b2 - h2):
                if not r.startswith(scope):
                    continue
                hits = h2 & set(bn.get(os.path.basename(r), []))
                if hits:
                    print(f"  {r}  ->  {', '.join(sorted(hits))}")
        else:
            print(__doc__)
            return 2
        return 0
    for rel in args:
        st, note = git_status_of(rel)
        print(f"{st:<18} {rel}{'  ' + note if note else ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
