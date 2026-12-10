# 2026-12-10 sourceReader 文档库刷新收口台账

## 日期 + 环境 + 库

- 日期：2026-12-10
- 环境：macOS 本机工作区 `/Users/vincent/workspace/13_RUST/solana/agave`，分支 `adrian`
- 库：`docs/sourceReader/`（27 篇 Agave 源码精读/重实现指南，README + 01~26）
- 代码基准：`a949e797668070e5493bca693c5f1e9fced8b161`（对照基线 `edced10bf1f55b169ba72484804a39e5c3a891a1`，区间 1492 提交）
- 文档提交：`7bed0b62e6`（2026-12-10 上午，61 文件全量入库，origin/adrian 已推送）

## 一句话结论

文档库刷新**实际已于 2026-12-09 完成**（27 篇全部定稿、X/D 引用失效归零）；今日做的是**终验收口**：fresh 全库 verify X=0/D=0、450 条内链 0 失效、@line 残留锚点 0、结构门禁通过，并把脱节的 `.progress/state.json` 从「22 项 pending」纠正为「completed」，无遗留工作项。

## 操作前状态

```mermaid
flowchart LR
    A["磁盘实况<br/>27 篇定稿 + 12 份逐篇修复报告<br/>README 定稿 2026-12-09"] -->|"实际已完成"| C["终验通过"]
    B["state.json<br/>units_pending 22 项<br/>units_done 仅 16"] -->|"账面显示未做"| D["误判: 26 篇待写"]
    C -.->|"矛盾"| D
    style A fill:#9f9
    style B fill:#f96
```

- 磁盘实况：27 篇头部均为 `复核日期：2026-12-09`；`.progress/report-13..24.md.txt` 12 份逐篇修复报告在；`25-AccountsDB SplitFile账户文件架构.md`、`26-高性能基础设施memory与worker-pool.md` 已存在。
- `.progress/state.json` 实况：`units_done` 只有 16 号篇一条记录，`units_pending` 仍列 13/14/15/17~24 + NEW 25/26/27 + 轻单元 + 终验 sweep。
- 两处信号矛盾，且所有文件 mtime 相同（整目录一次性导入工作区），无法用时间戳排序定新旧。

## 前置条件与确认结果

- 前置：仓库 clean（今日 `7bed0b62e6` 提交后），代码 HEAD 与刷新基准一致（当日仅文档/脚本提交，源码零改动）——已确认，fresh verify 才有判据资格。
- 工具可用：`.progress/sr_tools.py` 子命令为本项目定制版（verify/offset/locate/outline/reindex，无 selftest 子命令，调 selftest 会 exit 2 打印帮助）——已实测确认。

## 开工前手工步骤

无（纯只读扫描 + 两个 JSON/MD 记录文件写入，不动源码）。

## 脚本清单（行数 + 配对 + 结果）

| 脚本/过程 | 位置 | 结果 |
|---|---|---|
| fresh verify 全库 | `python3 .progress/sr_tools.py verify *.md`（cwd=docs/sourceReader） | `X0 D0 S135 C7 F0 N951 M66 DOC450`，exit 0 |
| 结构门禁扫描 | 内联 python（逐篇统计 mermaid/表格/链接/`@line` 残留/头部双层） | 27 篇全部有头部状态块+快速摘要+架构总览+表格；25 篇含 mermaid |
| 链接解析复核 | `urllib.parse.unquote` 对 `25-AccountsDB%20SplitFile…` | 命中真实文件，链接合法（首扫误报系未做 URL 解码） |
| state.json 收口 | 重写 `.progress/state.json` | status=completed，units_pending 清空，final_sweep 落档 |
| 台账 | 本文件 | 交付 |

## 执行命令原文

```bash
cd docs/sourceReader
python3 .progress/sr_tools.py verify *.md            # 判据: X=0 且 D=0
python3 - <<'EOF'   # 结构门禁 + 链接检查（内联，见上表）
EOF
python3 -c "from urllib.parse import unquote; import os; print(os.path.exists(unquote('25-AccountsDB%20SplitFile账户文件架构.md')))"
```

## 终态数据表与关键数据

| 指标 | 值 | 判读 |
|---|---|---|
| X 疑似失效 | 0 | ✅ 判据达标 |
| D 基准有现已删/搬家 | 0 | ✅ 判据达标 |
| S 说明性引用（否定词同行） | 135 | 合法：历史对照章节引用已删路径 |
| C 非仓库文件名 | 7 | 合法：配置/示例/占位名 |
| F 符号访问误读 | 0 | ✅ |
| N 裸名缩写 | 951 | 合法（仓库存在同名文件，非失效） |
| M 模块式后缀 | 66 | 合法 |
| DOC 库内链接 | 450 条，0 失效 | ✅ |
| @line 残留锚点 | 0 | ✅ 全部已转符号+偏移 |
| 结构 | 27/27 篇双层结构在位 | ✅（11/23 用 text 树替代 mermaid，风格差异非缺陷） |

## 本次独有发现

1. **`.progress/state.json` 是唯一脱节物**：逐篇闭环时未回写 units_done/units_pending（只有 16 号篇写了），导致账面显示 26 篇待做、实盘 0 篇待做。教训：定点修复模式的「每篇闭环五件事」里 state 回写不能省，否则断点文件会撒谎。
2. **两份历史 drift 审计是修复前快照**：`drift-audit-full.txt`（X=5/D=136）是修复前状态，`drift-audit.md`（MISSING 桶 75）口径不同且同样是中间产物；均不可当终态证据，唯一判据是重跑 `sr_tools.py verify`。
3. **mtime 不可用**：整个 `docs/sourceReader/` 一次性导入工作区导致 mtime 全等，新旧判定只能靠内容（头部复核日期 + fresh verify）。
4. `%20` 空格编码链接是合法写法（CommonMark 要求目标含空格必须编码），链接检查器必须先 unquote 再 exists，否则假阳性。

## 幂等性验证

- fresh verify 可无限次重跑，结果稳定（纯只读扫描，exit 0 恒定）。
- state.json 收口为一次性写入；重复执行（内容已为 completed）无副作用。

## 可复用复核语句

```bash
cd /Users/vincent/workspace/13_RUST/solana/agave/docs/sourceReader
python3 .progress/sr_tools.py verify *.md | head -8
# 期望: [X] ...: 0 / [D] ...: 0，exit code 0
grep -c "复核日期：2026-12-09" *.md | grep -v ":0" | wc -l   # 期望 27
grep -rEn '@[0-9]{2,}' *.md | wc -l                          # 期望 0
python3 .progress/sr_tools.py verify *.md; echo $?           # 期望 exit 0
```

## 遗留与后续

- 无未完成工作项。`units_pending` 清空。
- `.progress/` 工具链（sr_tools.py / sr_drift.py / baseline_files.json / pathmap.json / index.json / 逐篇报告）**保留不删**：是下次代码刷新时的对照基线与取证工具（skill 收尾清理条款不适用于本库——工具链本身就是刷新基础设施）。
- 今日收口改动（state.json 重写 + 本台账）未提交，待用户指示 commit & push。
