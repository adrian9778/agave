#!/usr/bin/env python3
"""Pair baseline→HEAD file removals/additions to explain doc citations that no longer resolve.

Outputs .progress/pathmap.json:
  { cited_token: {"status": exact|moved|renamed|split|deleted|symbol_gone,
                  "new": [repo paths], "note": str} }
"""
import json, os, re, subprocess, difflib

REPO = "/Users/vincent/workspace/13_RUST/solana/agave"
PROG = os.path.join(REPO, "docs/sourceReader/.progress")
BASE = "edced10bf1f55b169ba72484804a39e5c3a891a1"
HEAD = "HEAD"

out = subprocess.run(["git", "diff", "--name-status", "-M", BASE + ".." + HEAD],
                     cwd=REPO, capture_output=True, text=True).stdout
renames, removed, added = {}, set(), set()
for line in out.splitlines():
    p = line.split("\t")
    if p[0].startswith("R"):
        renames[p[1]] = (p[2], int(p[0][1:]))
    elif p[0] == "D":
        removed.add(p[1])
    elif p[0] == "A":
        added.add(p[1])

# live tree
live = {}
for root, dirs, names in os.walk(REPO):
    dirs[:] = [d for d in dirs if d not in (".git", "target", "node_modules")]
    for n in names:
        live.setdefault(n, []).append(os.path.relpath(os.path.join(root, n), REPO))

def sym_exists(sym):
    r = subprocess.run(["grep", "-rl", "--include=*.rs", r"\b" + sym + r"\b", "."],
                       cwd=REPO, capture_output=True, text=True)
    hits = [h for h in r.stdout.split() if not h.startswith("./target")]
    return hits[:4]

def resolve(token):
    """token is a repo-relative-ish path cited in docs"""
    if os.path.exists(os.path.join(REPO, token)):
        return {"status": "exact", "new": [token], "note": ""}
    if token in renames:
        new, score = renames[token]
        return {"status": "renamed", "new": [new], "note": f"git -M{score}"}
    base = token.split("/")[-1]
    # same basename elsewhere
    if base in live:
        return {"status": "moved", "new": live[base], "note": "same basename, new dir"}
    # renamed with different name: nearest added file by name similarity
    cands = [a for a in added if a.split("/")[-1].split(".")[0][:6] == base.split(".")[0][:6]]
    if not cands:
        cands = difflib.get_close_matches(base, [a.split("/")[-1] for a in added], n=3, cutoff=0.55)
        cands = [a for a in added if a.split("/")[-1] in cands]
    if cands:
        return {"status": "renamed", "new": sorted(cands), "note": "name-similarity guess: VERIFY"}
    # deleted?
    if token in removed:
        stem = base.rsplit(".", 1)[0]
        hits = sym_exists(stem)
        if hits:
            return {"status": "deleted_symbol_survives", "new": hits,
                    "note": f"file gone; symbol '{stem}' now in these files"}
        return {"status": "deleted", "new": [], "note": "file and symbol both gone"}
    return {"status": "unknown", "new": [], "note": ""}

def main():
    # collect every repo-file token cited across the docs
    import glob
    PATH_RE = re.compile(r"(?<![\w./-])((?:[\w.+-]+/)+[\w.+-]+\.(?:rs|toml|md|yml|yaml|json|sh|py|so))(?![\w-])")
    cited = {}
    for d in sorted(glob.glob(os.path.join(REPO, "docs/sourceReader/*.md"))):
        for ln, line in enumerate(open(d, encoding="utf-8").read().split("\n"), 1):
            for m in PATH_RE.finditer(line):
                t = m.group(1)
                if t.endswith(".md") and "sourceReader" not in t and not os.path.exists(os.path.join(REPO, t)):
                    continue
                cited.setdefault(t, []).append((os.path.basename(d), ln))
    map_ = {}
    for t, where in cited.items():
        r = resolve(t)
        r["cited_in"] = where
        map_[t] = r
    json.dump(map_, open(os.path.join(PROG, "pathmap.json"), "w"), indent=1, ensure_ascii=False)
    from collections import Counter
    c = Counter(v["status"] for v in map_.values())
    print("cited tokens:", len(map_))
    for k, n in c.most_common():
        print(f"  {k}: {n}")
    print("\n--- needs semantic rewrite (deleted / deleted_symbol_survives / renamed-guess / unknown)")
    for t, v in sorted(map_.items()):
        if v["status"] in ("deleted", "deleted_symbol_survives", "unknown") or "guess" in v["note"]:
            docs = ",".join(sorted({f"{d}:{l}" for d, l in v["cited_in"]})[:4])
            print(f"  [{v['status']}] {t}\n      -> {v['new']} | {v['note']}\n      cited: {docs}")

if __name__ == "__main__":
    main()
