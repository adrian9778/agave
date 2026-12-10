#!/usr/bin/env python3
"""Agave sourceReader refresh tooling (skill §1).

Subcommands
  verify DOC...      check every cited repo path; report buckets:
                       X   疑似失效（需人工判读）
                       S   说明性引用（同行含否定词）
                       C   非仓库文件名（配置/示例/占位名）
                       N   裸名缩写（无 /，仓库存在同名文件）
                       M   模块式后缀（后缀可解析，合法）
                       F   符号访问误读（Bank.hash -> Bank.h）
                     exit 1 if any X
  offset FILE SYM...  print definition line numbers of symbols (for +N math)
  locate SYM...      repo-wide symbol definition search, two passes
                     (pass 1: production+root sources; pass 2: tests/scripts/benches)
  outline FILE       symbol skeleton of a Rust/toml file (name -> first def line)
  reindex            rebuild .progress/index.json

Index scope: `git ls-files` + walked working tree (skips .git/target/docs/.progress),
extensions rs/toml/json/sh/yml/yaml/md/proto/c/h/py/txt.
"""
import json
import os
import re
import subprocess
import sys

REPO = os.environ.get("SR_REPO", "/Users/vincent/workspace/13_RUST/solana/agave")
DOC_DIR = os.environ.get("SR_DOC", os.path.join(REPO, "docs/sourceReader"))
PROG = os.path.join(DOC_DIR, ".progress")
CACHE = os.path.join(PROG, "index.json")

EXTS = ["rs", "toml", "json", "sh", "yml", "yaml", "md", "proto", "c", "h", "py", "txt"]
SKIP_DIRS = {".git", "target", "node_modules", ".codegraph", "result"}

# Unicode-aware segments so `21-Runtime与Bank.md` is not chopped to `Bank.md`.
# Trailing boundary excludes '-' so `foo-rs` is not read as `foo.rs`
_EXT = "|".join(EXTS)
PATH_RE = re.compile(
    r"(?<![\w./-])((?:[\w.+-]+/)+[\w.+-]+\.(?:" + _EXT + r"))(?![\w-])"
    r"|(?<![\w./-])([\w.+-]+\.(?:" + _EXT + r"))(?![\w-])",
    re.UNICODE,
)

NEG_WORDS = ["不存在", "已删除", "删除", "移除", "退役", "不再有", "已迁", "搬家", "旧路径", "已重命名",
             "removed", "deleted", "no longer", "obsolete", "retired", "已废弃"]

DEF_RX = re.compile(
    r"^[ \t]*(?:(?:pub(?:\([^)]*\))?)\s+)?(?:default\s+)?(?:const\s+)?(?:async\s+)?"
    r"(?:unsafe\s+)?(?:extern\s+)?(crate\s+)?(fn|struct|enum|trait|mod|type|impl|union|macro_rules!)\s+"
    r"([A-Za-z_][A-Za-z0-9_!?]*)"
    r"|^[ \t]*(?:pub(?:\([^)]*\))?\s+)?(const|static|type)\s+([A-Za-z_][A-Za-z0-9_]*)",
    re.M,
)
ASSIGN_RX = re.compile(r"^[ \t]*(?:pub(?:\([^)]*\))?\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*[:=]", re.M)

TESTISH = re.compile(r"(^|/)(tests?|benches|scripts|example-programs|test-plugins?)(/|$)|_tests\.rs$|/tests\.rs$")


def build_index():
    files = set()
    out = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True).stdout
    files.update(x for x in out.splitlines() if x)
    for root, dirs, names in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        for n in names:
            files.add(os.path.relpath(os.path.join(root, n), REPO))
    idx = {}
    for rel in files:
        if os.path.splitext(rel)[1].lstrip(".") in EXTS:
            idx.setdefault(os.path.basename(rel), []).append(rel)
    os.makedirs(PROG, exist_ok=True)
    json.dump(idx, open(CACHE, "w"))
    return idx


def load_index():
    if os.path.exists(CACHE):
        return json.load(open(CACHE))
    return build_index()


def self_docs():
    return sorted(n for n in os.listdir(DOC_DIR) if n.endswith(".md"))


BASELINE = os.environ.get("SR_BASELINE", "edced10bf1f55b169ba72484804a39e5c3a891a1")
BASE_CACHE = os.path.join(PROG, "baseline_files.json")


def baseline_files():
    if os.path.exists(BASE_CACHE):
        return set(json.load(open(BASE_CACHE)))
    out = subprocess.run(["git", "ls-tree", "-r", "--name-only", BASELINE],
                         cwd=REPO, capture_output=True, text=True).stdout
    s = set(x for x in out.splitlines() if x)
    os.makedirs(PROG, exist_ok=True)
    json.dump(sorted(s), open(BASE_CACHE, "w"))
    return s


def classify(token, idx, dnames):
    """(bucket, resolved_repo_relpath_or_None)"""
    if os.path.exists(os.path.join(REPO, token)):
        return "EXACT", token
    if os.path.exists(os.path.join(DOC_DIR, token)):
        return "DOC", token
    base = token.split("/")[-1]
    if "/" not in token:
        head = token.split(".")[0]
        if head[:1].isupper() and base not in idx and base in ("h", "c", "rs", "md", "json", "toml", "py"):
            return "SYM-FP", None            # `Bank.hash` read as Bank.h
        if base in idx:
            return "BARE", idx[base][0]
        if token in dnames:
            return "DOC", token
        bf = baseline_files()
        if any(os.path.basename(x) == base for x in bf):
            return "DEL", None              # existed at doc baseline, gone now
        return "CFG?", None
    if token in idx.get(base, []):
        return "EXACT", token
    suf = [r for r in idx.get(base, []) if r.endswith(token)]
    if suf:
        return "MODULE", suf[0]
    dhit = [n for n in dnames if n.endswith(token)]
    if dhit:
        return "DOC", dhit[0]
    if any(x.endswith(token) for x in baseline_files()):
        return "DEL", None
    return "MISS", None



def cmd_verify(docs):
    idx = load_index()
    dnames = set(self_docs())
    buckets = {}
    detail = {}
    for d in docs:
        name = os.path.relpath(d, DOC_DIR)
        for ln, line in enumerate(open(d, encoding="utf-8").read().split("\n"), 1):
            for m in PATH_RE.finditer(line):
                token = m.group(1) or m.group(2)
                if token in dnames or (token.endswith(".md") and os.path.exists(os.path.join(DOC_DIR, token))):
                    buckets.setdefault("DOC", []).append((name, ln, token))
                    continue
                b, rel = classify(token, idx, dnames)
                if b == "EXACT":
                    continue
                if b == "MODULE":
                    key = "M"
                elif b == "BARE":
                    key = "N"
                elif b == "SYM-FP":
                    key = "F"
                elif b == "CFG?":
                    key = "C"
                elif b == "DEL":
                    key = "D"
                else:
                    key = "X"
                if key in ("X", "D") and any(w in line for w in NEG_WORDS):
                    key = "S"
                buckets.setdefault(key, []).append((name, ln, token))
                detail.setdefault(key, True)
    order = [("X", "疑似失效（现无同名文件、baseline 也无）"),
             ("D", "baseline 有、现已删除或搬家（须整段改写语义）"),
             ("S", "说明性引用（同行含否定词）"),
             ("C", "非仓库文件名（配置/示例/占位名）"),
             ("F", "符号访问误读（Bank.hash -> Bank.h）"),
             ("N", "裸名缩写（仓库存在同名文件，建议补全路径）"),
             ("M", "模块式后缀（可解析，合法）"),
             ("DOC", "文档库内部链接")]
    real = ("X", "D")
    for k, label in order:
        items = buckets.get(k, [])
        print(f"[{k}] {label}: {len(items)}")
    print()
    for k, label in order:
        items = buckets.get(k, [])
        if not items or k in ("DOC", "M"):
            continue
        print(f"--- [{k}] {label}")
        seen = set()
        for name, ln, tok in items:
            if (tok, name) in seen:
                continue
            seen.add((tok, name))
            print(f"  {name}:{ln}  {tok}")
    return 1 if any(buckets.get(k) for k in real) else 0


def _syms_of(rel):
    full = rel if rel.startswith("/") else os.path.join(REPO, rel)
    src = open(full, encoding="utf-8", errors="replace").read()
    out = {}
    for m in DEF_RX.finditer(src):
        sym = m.group(3) or m.group(5)
        if sym:
            out.setdefault(sym, []).append(src[: m.start()].count("\n") + 1)
    for m in ASSIGN_RX.finditer(src):
        out.setdefault(m.group(1), []).append(src[: m.start()].count("\n") + 1)
    return out


def cmd_offset(args):
    syms = _syms_of(args[0])
    for s in args[1:]:
        key = s.split(".")[-1]
        print(f"{args[0]} :: {key} -> {syms.get(key, 'NOT FOUND')}")
    return 0


def cmd_outline(args):
    syms = _syms_of(args[0])
    for s, lines in sorted(syms.items(), key=lambda kv: kv[1][0]):
        print(f"{lines[0]:>6}  {s}")
    return 0


ITEM_RE = re.compile(
    r"^[ \t]*(?:(?:pub(?:\([^)]*\))?)\s+)?"
    r"(?:default\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?(?:extern\s+)?"
    r"(?:crate\s+|super\s+)?(fn|struct|enum|trait|impl|mod|type|union|macro_rules!)\b"
)
IMPL_RE = re.compile(r"^[ \t]*(?:pub(?:\([^)]*\))?\s+)?impl(\s+.*)?$")


def parse_rust(rel):
    """Structured outline: [{kind,name,line,body_end,enclosing,decl}].
    Brace-depth tracked so `+N` math is exact (skill §5c): a method's body length
    is body_end - line, and enclosing impl header is reported."""
    src = open(rel if rel.startswith("/") else os.path.join(REPO, rel),
               encoding="utf-8", errors="replace").read()
    lines = src.split("\n")
    items, stack = [], []
    depth = 0
    for i, ln in enumerate(lines):
        m = ITEM_RE.match(ln)
        if m:
            kind = m.group(1)
            decl = ln
            j = i
            while decl.count("{") <= decl.count("}") and j + 1 < len(lines) and len(decl) < 500:
                j += 1
                decl += "\n" + lines[j]
            if kind == "impl":
                im = IMPL_RE.match(ln)
                tail = re.sub(r"<[^<>]*>", "", (im.group(1) or "")).strip() if im and im.group(1) else ""
                header = ("impl " + tail).strip() if tail else "impl"
                name = header
            else:
                nm = re.search(r"\b" + kind + r"\s+([A-Za-z_][A-Za-z0-9_!?]*)", decl)
                name = nm.group(1) if nm else "?"
            enc = next((x["name"] for x in reversed(stack) if x["kind"] == "impl"), None)
            item = {"kind": kind, "name": name, "line": i + 1, "start_depth": depth,
                    "body_end": len(lines), "enclosing": enc if kind != "impl" else None,
                    "decl": ln.strip()}
            items.append(item)
            if kind in ("impl", "fn", "struct", "enum", "trait", "mod", "union", "macro_rules!"):
                stack.append(item)
        depth += ln.count("{") - ln.count("}")
        depth = max(depth, 0)
        while stack and depth <= stack[-1]["start_depth"]:
            stack[-1]["body_end"] = i + 1
            stack.pop()
    return items


def cmd_anchormap(args):
    rel = args[0]
    only = args[1:]
    items = parse_rust(rel)
    for it in items:
        if it["kind"] == "impl":
            print(f"L{it['line']}..{it['body_end']}  {it['name']}")
        elif not only or it["name"] in only:
            enc = f" (in {it['enclosing']})" if it["enclosing"] else ""
            print(f"L{it['line']}  {it['kind']} {it['name']}{enc}  body<={it['body_end'] - it['line']}")
    return 0


def cmd_sections(args):
    rel = args[0]
    src = open(rel if rel.startswith("/") else os.path.join(DOC_DIR, rel),
               encoding="utf-8").read().split("\n")
    stack = []
    for n, ln in enumerate(src, 1):
        m = re.match(r"^(#{1,6})\s+(.*)", ln)
        if m:
            lvl = len(m.group(1))
            while stack and stack[-1][0] >= lvl:
                prev_lvl, prev_txt, prev_ln = stack.pop()
                print(f"{'  '*(prev_lvl-1)}{prev_txt}  [{prev_ln}-{n-1}]")
            stack.append((lvl, m.group(2), n))
    for lvl, txt, ln in stack:
        print(f"{'  '*(lvl-1)}{txt}  [{ln}-{len(src)}]")
    return 0



def cmd_locate(syms):
    idx = load_index()
    want = list(syms)
    for label, pred in (("PASS1-production", lambda r: not TESTISH.search(r)),
                        ("PASS2-tests", lambda r: True)):
        missing = []
        for s in want:
            hits = []
            for base, rels in idx.items():
                if base.split(".")[0] == s:
                    hits.extend(r for r in rels if pred(r))
            if hits:
                print(f"{s}:")
                for h in sorted(hits)[:8]:
                    print(f"   {h}")
            else:
                missing.append(s)
        if not missing:
            return 0
        # second pass only searches remaining symbols
        idx = {b: r for b, r in idx.items()}
        want = missing
        if label == "PASS1-production":
            print(f"# {len(missing)} not in production tree, retrying with tests/scripts")
    for s in want:
        print(f"{s}: NOT FOUND")
    return 0


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    sub, args = sys.argv[1], sys.argv[2:]
    if sub == "reindex":
        idx = build_index()
        print(f"index: {sum(len(v) for v in idx.values())} files, {len(idx)} basenames")
        return 0
    if sub == "verify":
        return cmd_verify([a if os.path.isabs(a) else os.path.join(DOC_DIR, a) for a in args])
    if sub == "locate":
        return cmd_locate(args)
    if sub == "offset":
        return cmd_offset(args)
    if sub == "outline":
        return cmd_outline(args)
    if sub == "anchors":
        return cmd_anchormap(args)
    if sub == "sections":
        return cmd_sections(args)
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main())
