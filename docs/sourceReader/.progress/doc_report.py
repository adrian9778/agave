#!/usr/bin/env python3
"""Per-doc drift report: citations w/ status + proposed new path, plus @line anchors.
Usage: doc_report.py NAME.md ...   -> .progress/report-NAME.txt
"""
import json, os, re, subprocess, sys

DOC = "/Users/vincent/workspace/13_RUST/solana/agave/docs/sourceReader"
PROG = os.path.join(DOC, ".progress")
MAP = json.load(open(os.path.join(PROG, "pathmap.json")))
IDX = json.load(open(os.path.join(PROG, "index.json")))
REPO = "/Users/vincent/workspace/13_RUST/solana/agave"

PATH_RE = re.compile(r"(?<![\w./-])((?:[\w.+-]+/)+[\w.+-]+\.(?:rs|toml|yml|yaml|json|sh|py|so))(?![\w-])"
                     r"|(?<![\w./-])([\w.+-]+\.(?:rs|toml|sh|py|so))(?![\w-])")
ATLINE = re.compile(r"([A-Za-z0-9_/.\-]+\.(?:rs|toml|md))@(\d+)")
SELFMD = re.compile(r"(?<![\w./-])(\d\d-[^\s`()]+\.md|README\.md)")

def sym_lines(rel, sym):
    p = os.path.join(REPO, rel)
    if not os.path.exists(p):
        return []
    return [i + 1 for i, l in enumerate(open(p, encoding="utf-8", errors="replace"))
            if re.search(r"\b" + re.escape(sym) + r"\b", l)][:3]

def report(doc):
    path = os.path.join(DOC, doc)
    lines = open(path, encoding="utf-8").read().split("\n")
    out = [f"# DRIFT REPORT {doc}  ({len(lines)} lines)", ""]
    out.append("## headings")
    for n, l in enumerate(lines, 1):
        if re.match(r"^#{1,4}\s", l):
            out.append(f"  L{n} {l}")
    out.append("\n## citations needing action")
    seen = set()
    for n, l in enumerate(lines, 1):
        for m in ATLINE.finditer(l):
            out.append(f"  L{n} @LINE {m.group(1)}@{m.group(2)}  <- must convert to symbol+offset")
        for m in PATH_RE.finditer(l):
            t = m.group(1) or m.group(2)
            if t.endswith(".md") and (t in MAP is False and (os.path.exists(os.path.join(DOC, t)) or SELFMD.match(t))):
                continue
            v = MAP.get(t)
            if v is None:
                if os.path.exists(os.path.join(REPO, t)):
                    continue
                v = {"status": "unknown", "new": [], "note": "not in pathmap"}
            if v["status"] == "exact":
                continue
            if t in seen:
                continue
            seen.add(t)
            new = v["new"]
            hint = ""
            if new:
                b = os.path.basename(new[0])
                hint = f"  (basename present: {', '.join(new[:3])})"
            out.append(f"  L{n} [{v['status']}] {t} -> {new[:4]}{hint}  {v['note']}")
            ctx = l.strip()
            out.append(f"        ctx: {ctx[:170]}")
    out.append("\n## bare-name cites (should be full paths per house style)")
    seen2 = set()
    for n, l in enumerate(lines, 1):
        for m in PATH_RE.finditer(l):
            t = m.group(1) or m.group(2)
            if "/" in t or t in seen2 or t.endswith(".md"):
                continue
            if t in IDX:
                seen2.add(t)
                out.append(f"  L{n} {t} -> {', '.join(IDX[t][:2])}")
    return "\n".join(out)

for d in sys.argv[1:]:
    name = os.path.basename(d)
    txt = report(name)
    fn = os.path.join(PROG, "report-" + name + ".txt")
    open(fn, "w", encoding="utf-8").write(txt)
    print(f"{name}: {len(txt)} chars -> {fn}")
