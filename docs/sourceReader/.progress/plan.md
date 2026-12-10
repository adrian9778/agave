# 执行计划（source-doc-refresh · 定点修复模式）

代码基准：`adrian @ a949e797668070e5493bca693c5f1e9fced8b161`；文档旧基准 `edced10bf1f55b169ba72484804a39e5c3a891a1`；区间 1492 提交。
工作区：仅 `docs/sourceReader/` 与 `scripts/sync.sh` 未跟踪，无已跟踪文件改动 → 基准 = HEAD。
模式：**逐篇定点修复**（verify 失效清单驱动，主代理直改，不派子代理，除非某篇需大范围重核）。

## 全库漂移量化（`.progress/drift-audit-full.txt`、`.progress/pathmap.json`）

| 桶 | 数量 | 含义 |
|---|---|---|
| X 现无同名文件、baseline 也无 | 5 | 需逐条判读（多为省略号路径/示例名） |
| D baseline 有、现已删除或搬家 | 136 | **必须整段改写语义**（集中在 16/17/13/14/08/22/09/15/10/07） |
| C 非仓库文件名 | 3 | validator.toml / version.yml / -provider.sh → 说明性表述，保留 |
| N 裸名缩写 | 610 | 文档内裸 `xxx.rs`（仓库存在同名文件）→ 按「符号+偏移」规范补全为路径 |
| M 模块式后缀 | 75 | 合法（如 `consensus.rs`、`program_cache/entry.rs`）→ 逐篇核实后可保留 |
| DOC 文档库内部链接 | 448 | 交 README 同步时校验 |
| @行号锚点 | 0 | 旧库未用 @行号；新锚点一律符号+偏移 |

## 关键「已删除能力」（须改写语义，不是改名）

`core/src/consensus/{tower_vote_state,tower_storage,tower1_7_14,fork_choice,vote_stake_tracker,latest_validator_votes_for_frozen_banks}.rs`、
`core/src/{cluster_info_vote_listener,optimistic_confirmation_verifier,cluster_slots_service,banking_trace,poh_service,next_leader}.rs`、
`core/src/repair/ancestor_hashes_service.rs`、`core/src/repair/duplicate_shred_handler.rs`、
`core/src/repair/epoch_slots_fundamental_verification.rs`、`core/src/repair/epoch_slots_full_replies.rs`、`core/src/repair/standard_reply.rs`、
`core/src/serve_repair/addr_cache.rs`、`core/src/window_service/`（变单文件 `window_service.rs`）、
`gossip/src/weighted_shuffle`（仍在）、`turbine/src/broadcast_stage/fanout`? 待逐条核。
新替代者：`votor/{votor,consensus_pool,consensus_pool_service,consensus_message,event_handler,timer_manager,certificate,switch_slot_protection}.rs`、
`votor-messages/`、`votor-transport/`、`bls-signature/`、`bls-sigverify/`、`core/src/consensus/{progress_map,heaviest_subtree_fork_choice}.rs`（后者仅存于 repair 与 consensus.rs 使用）、
`runtime/src/bank_forks_controller.rs`、`core/src/block_creation_loop.rs`、`poh/src/record_channels.rs`、`poh/src/poh_recorder.rs`、
`ledger/src/window.rs`、`ledger/src/blockstore/{duplicate_shred_processing,shred_repair_receiver}.rs`、
`core/src/banking_stage/transaction_scheduler/*`、`unified-scheduler-pool/`、`scheduler-ctrl/`、`tpu-scheduler/`（外部 crate 名）、`conformance/`、
`net-utils/src/quic_socket.rs`、`program-runtime/src/program_cache/{entry,global,loading_task,metrics,fork_graph,ebpp}.rs`。

## 单元顺序（主代理串行；专题在前、导航与索引在最后）

1. `16-共识Tower分叉选择与Votor`（D 桶 20 处，语义改写量最大）
2. `13-TPU交易处理流水线`（9）
3. `14-TVU重放修复与窗口`（7）
4. `15-PoH与出块`（4）
5. `17-Gossip集群发现`（9）
6. `18-Turbine广播`（1）
7. `19-Ledger与Blockstore`（1）
8. `20-AccountsDB账户存储`（2）
9. `21-Runtime与Bank`（1）
10. `22-SVM程序执行`（5）
11. `23-RPC与Geyser`（1）
12. `24-快照与启动引导`（0，仅需重核当前态）
13. 新增 `25-投票传输与BLS签名验证`（votor-messages / votor-transport / bls-signature / bls-sigverify）— 新能力，无现有归属
14. 新增 `26-交易调度器与Unified Scheduler`（unified-scheduler-pool / scheduler-ctrl / tpu-scheduler / core banking_stage/transaction_scheduler）
15. 新增 `27-低层系统crate：内存、线程池、io-uring与shred线格式`（memory / jemalloc / fs / wake-channel / worker-pool / io-uring / shred/wire-format）
16. 轻单元批 A：`01-架构总览`、`02-运行入口与生命周期`
17. 轻单元批 B：`03-核心模块与类型关系`、`04-API命令事件与接口契约`
18. 轻单元批 C：`05-核心业务流程与调用链`、`06-数据模型持久化与状态机`
19. 轻单元批 D：`07-配置体系与环境依赖`、`08-并发可靠性安全与可观测性`
20. 轻单元批 E：`09-构建部署发布与运维`、`10-测试体系与质量保障`
21. 轻单元批 F：`11-从零重新实现指南`
22. `12-源码索引与覆盖矩阵` + `README.md`（导航、覆盖矩阵、双层结构总览同步，含新增 3 篇入链）
23. 终验全量 sweep（`verify *.md` + 双层结构门禁 + 链接图 + 覆盖清单核销）

每篇闭环 = 一次 bash 调用完成「修头部 + 修失效锚点 + 本篇 verify + 回写 state.json」。
落盘顺序 = 本顺序；落盘前本篇 verify 必须 = 0（X/D 桶为空）。

## 覆盖清单处置策略（`coverage-inventory.md`）

- 124 个 workspace path crate（`Cargo.toml` members，HEAD 实测）逐个给处置：归入既有篇 / 归入新增篇 / 不单独成节并说明理由。
- 13 篇专题与 3 篇新增的章节 × 能力映射写入 `coverage-inventory.md`，终验时逐项核销。
- 已删除能力：在对应篇写「当前态说明」而非保留旧描述；历史沿革只在证据索引里一行带过。

## 事实红线

未运行任何 cargo build/test（沙箱 + 用户未授权构建/测试）。所有「实测」仅为静态源码阅读 + git 事实 + 文件系统事实。
运行时行为推断一律标 `[推断]`；无法从静态代码确定的业务意图标 `[业务意图待确认]`；测试意图未运行标 `[待运行验证]`。
