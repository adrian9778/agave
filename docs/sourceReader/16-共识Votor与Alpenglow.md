# 16 共识：Votor 与 Alpenglow

> 状态：已复核（HEAD 对齐）
> 基准提交：`a949e797668070e5493bca693c5f1e9fced8b161`（分支 `adrian`，工作区 clean）
> 上一版基准：`edced10bf1f55b169ba72484804a39e5c3a891a1`（旧篇名「16 共识：Tower 分叉选择与 Votor」，已改名）
> 源码范围：`votor/src/**`、`votor-messages/src/**`、`votor-transport/src/**`、`bls-sigverify/src/**`、`bls-cert-verify/src/**`、`core/src/tvu.rs`、`core/src/validator.rs`（Alpenglow 装配）、`core/src/replay_stage.rs`（与 Votor 衔接部分）、`core/src/consensus/progress_map.rs`、`core/src/consensus/heaviest_subtree_fork_choice.rs`（仅修复用途）、`feature-set/src/lib.rs`；测试覆盖 `votor/src/**` 的 `#[cfg(test)]` 与 `local-cluster/tests/local_cluster.rs` 的 alpenglow 用例
> 生成方式：源码、测试与配置静态分析；**未运行任何测试**
> 交叉引用：[01-架构总览.md](01-架构总览.md)、[02-运行入口与生命周期.md](02-运行入口与生命周期.md)、[14-TVU重放修复与窗口.md](14-TVU重放修复与窗口.md)、[15-PoH与出块.md](15-PoH与出块.md)

## 本次重核结论（先读这一段）

基线（`edced10b`）到当前 HEAD 之间 **1492 个提交**里，共识这一层发生的是**替换**而不是增量：

| 旧能力（已物理删除，全仓 grep 零命中） | 当前状态 |
|---|---|
| `core/src/consensus/tower_vote_state.rs`、`tower_storage.rs`、`tower1_7_14.rs`、`tower1_14_11.rs` | 不存在。`Tower` / `TowerVoteState` / `TowerStorage` 全仓 0 引用 |
| `core/src/consensus/fork_choice.rs`（`select_vote_and_reset_forks`） | 不存在。投票选 fork 的入口整体消失 |
| `VOTE_THRESHOLD_DEPTH` / `SWITCH_FORK_THRESHOLD` / `MIGRATION_MALICIOUS_THRESHOLD` / `vote_stake_tracker.rs` | 代码中不存在。仅 migration.rs 注释里保留算式推导（见 §4.1） |
| `core/src/consensus/latest_validator_votes_for_frozen_banks.rs`、`core/src/cluster_info_vote_listener.rs`、`core/src/cluster_slots_service.rs`、`core/src/optimistic_confirmation_verifier.rs` | 不存在 |
| `core/src/voting_service.rs`（旧 vote 交易 + `VoteOp`） | 文件不存在。投票只剩 BLS datagram 一条路径 |
| `core/src/repair/{ancestor_hashes_service,duplicate_shred_handler,epoch_slots_fundamental_verification,epoch_slots_full_replies,standard_reply}.rs` | 不存在（详见 [14-TVU重放修复与窗口.md](14-TVU重放修复与窗口.md)） |
| `ReplayStage::select_vote_and_reset_forks` / `compute_bank_stats` / `handle_votable_bank` / `collect_vote_lockouts` | `core/src/replay_stage.rs`（现 2211 行）中均不存在 |

同时新增：

- `votor/src/aggregate_accumulator.rs`（BLS 聚合器 + base2 证书构造）
- `votor/src/slot_clock.rs`（`SharedAlpenglowSlotClock`）
- `votor/src/consensus_pool/vote_pool.rs`（`VotePool` / `VotePools` / `AccumulatorsFreeList`）
- `votor/src/root_utils.rs`（`set_root` / `check_and_handle_new_root` / `set_bank_forks_root`）
- `votor-messages/src/{finalized_slot,reward_certificate,fraction,stake}.rs`
- `bls-cert-verify/`（base2 / base3 证书验证）、`bls-sigverify/`（vote 与证书验签、ban）
- `runtime/src/bank_forks_controller.rs`（`BankForksController` trait，Votor root 的执行侧入口）
- CLI：`--num-votor-endpoints`、`--votor-peer-overrides`（`validator/src/commands/run/args.rs` L563-569 / L572-580）

**结论**：当前工作区只有一套共识（Alpenglow / Votor）。旧篇 4~11 章描述的 Tower 投票锁、浅阈值、切换证明、`TowerStorage`、vote 交易，现在只剩 §12「已移除能力的历史与对照」一节；其余章节全部按当前代码重写。

---

## 快速摘要

### 架构总览（模块与依赖）

五个 crate 分工，依赖方向单向：

| Crate | 包名 | 职责 |
|---|---|---|
| `votor/` | `agave-votor` | 共识引擎：`Votor`（装配 + 线程）、`EventHandler`（事件环）、`ConsensusPool`（投票聚合 / 证书 / ParentReady）、`TimerManager`、`VoteHistory`、`voting_service`、`peer_list_updater`、`root_utils`、`commitment` |
| `votor-messages/` | `agave-votor-messages` | 纯数据类型：`Vote`、`Certificate`、`Block`/`BlockId`、`MigrationStatus`、`FinalizedSlot`、reward 证书、`fraction`（`Fraction`）、wire 编解码 |
| `votor-transport/` | `agave-votor-transport` | QUIC datagram 传输：`QuicDatagramEndpoint`（服务端多 socket + 客户端出站 socket）、握手限流、ban 通道 |
| `bls-sigverify/` | `agave-bls-sigverify` | 入站 BLS 验签线程池（rayon）、rank/stake 校验、违规 ban |
| `bls-cert-verify/` | `agave-bls-cert-verify` | 证书验证：聚合 BLS + rank bitmap + stake 阈值（base2 / base3） |

依赖方向必须保持：**`core`（TVU / Replay / 出块）→ `votor` → `votor-messages` + `votor-transport` + `bls-sigverify` + `bls-cert-verify` → `solana-runtime`（bank / epoch stakes / rank map）**。`votor-transport` 不得依赖 `solana-runtime`；`votor-messages` 只依赖 SDK 基础 crate（`solana-clock`、`solana-hash`、`solana-bls-signatures`）。`votor/src/lib.rs` L1 是 `#![cfg(feature = "agave-unstable-api")]` —— 不开该 feature 时整个 crate 编译为空。

进程内线程（名字为 `Builder::new("...")` 字面量）：

| 线程名 | 出处 |
|---|---|
| `solVotorEvLoop` | `votor/src/event_handler.rs` `EventHandler::new +2`（L117） |
| `solVotorPoolSvc` | `votor/src/consensus_pool_service.rs`（L168） |
| `solVotorVoteSvc` | `votor/src/voting_service.rs`（L96） |
| `solVotorPeerUpd` | `votor/src/peer_list_updater.rs`（L178） |
| `solVotorMetrics` | `votor/src/consensus_metrics.rs`（L115） |
| `solBlkCreatLoop` | `core/src/block_creation_loop.rs`（L110，出块侧，见 [15-PoH与出块.md](15-PoH与出块.md)） |
| `solSigVerBLS` / `solSigVerBLS{i:02}` | `bls-sigverify/src/bls_sigverifier.rs`（L134 / L172，rayon 工作线程） |

任一 votor 线程异常退出会通过 `ExitOnDrop`（`votor/src/votor.rs` 定义；使用点 `event_handler.rs` L142、`consensus_pool_service.rs` L171、`timer_manager.rs` L11）让整个 validator 进程退出。

### 核心调用序列（逐步逻辑）

代表性主流程选 **「一个区块被重放冻结之后，节点如何投出 Notarize、拿到证书、Finalize、然后 root」**：这是验证者作为共识参与者的全部工作，并把事件环、投票聚合、BLS 传输、证书验签、root 串成一条链。

1. Replay 冻住 bank 且已知 `block_id` → `VotorEvent::Block(CompletedBlock)`（发送方见 §10；`RetransmitStage` 收到窗口首 shred 发 `FirstShred`；本机 leader 出块后也发 `Block`）。
2. `EventHandler::handle_event`（`votor/src/event_handler.rs` `+184` → L298）分派 13 种事件；`Block` 走 `try_notar`（`+680` → L794）。
3. `try_notar` 条件通过 → `insert_vote_and_create_bls_message`（`votor/src/voting_utils.rs` L288）：先 `VoteHistory::add_vote`，再 `create_and_send_own_vote_message`（L313）经 `bls_sender` 投递 `VersionedWireConsensusMessage`。
4. `voting_service::VotingService`（`votor/src/voting_service.rs` struct L71，`new` L79）从 `own_votes_receiver` 取出消息，经 `QuicDatagramEndpoint::broadcast` 全对全发送；速率上限 `votor_rate_limit_pps`（L59）。
5. 对端 `bls-sigverify` 验签（§9）后进 `ConsensusPoolService`（`solVotorPoolSvc`）→ `ConsensusPool::add_pool_msg`（`votor/src/consensus_pool.rs` L263）→ `VotePools::add_pool_vote`（`vote_pool.rs` `+16` → L211）→ `VotePool::try_produce_cert`（`+8` → L41）→ `AggregateAccumulator::try_build_base2_cert`（`aggregate_accumulator.rs` L98）。
6. 达到 `CertificateType::threshold` → 产出 `NotarCert` → `EventHandler` 收到 `BlockNotarized` → `VoteHistory::add_block_notarized` + `try_final`（`+771` → L885）。
7. `FinalizeCert`（60%）或 `FastFinalizeCert`（80%）→ `VotorEvent::Finalized{block, finalization_type}` → `root_utils::check_and_handle_new_root`（`votor/src/root_utils.rs` L102）→ `set_root`（L37）→ `set_bank_forks_root`（L203）→ `BankForksController::enqueue_set_root(Block)`。

### 易错点与边界条件

- **不要用旧 mental model**：没有 lockout 栈、没有 `VOTE_THRESHOLD_DEPTH`、没有 switch proof、没有 tower.bin。`ProgressMap` 仍在（`core/src/consensus/progress_map.rs`）但只服务 replay 侧的 fork 状态与 bank-switch 计数，不再喂给投票决策。
- **`HeaviestSubtreeForkChoice` 还在，但只被修复用**：`core/src/repair/repair_weighted_traversal.rs`、`repair_weight.rs`、`repair_generic_traversal.rs`。它不再决定「投哪条 fork」。把它当投票依据会写出永不生效的逻辑。
- **两套阈值体系**：证书阈值（60% / 80% / 82%）在 `CertificateType::threshold`（`votor-messages/src/certificate.rs` L111）；SafeToNotar / SafeToSkip 阈值（40% / 20%+60% / 40%）在 `votor/src/common.rs` L12-L17，是「本机要不要改用 fallback 投票」的判据，不是证书阈值。
- **`VoteHistory` 与 `ConsensusPool` 是两份不同记忆**：前者只记「本机投过什么、哪些块 notarized / parent ready、root」并可落盘（vote_history.bin）；后者记全网票与证书，不落盘、随 root 剪枝（`maybe_prune` L536）。重启后靠 `VoteHistory::restore`（L323）回放到 pool（`send_vote_history_to_consensus_pool`，event_handler.rs `+634` → L748）。
- **投票有严格 slot 上界**：`bls-sigverify` 的 `max_admitted_vote_slot(root_slot, highest_parent_ready_slot)`（L74），`MAX_VOTE_SLOT_DISTANCE_FROM_PARENT_READY = 40`；证书丢弃判据 `cert_slot > root_slot + NUM_SLOTS_FOR_VERIFY`（L370）。超出即丢包 + 可能 ban 10s（`BAN_TIMEOUT` L83）。
- **standstill 会放大超时**：`calculate_timeout_multiplier` = `1.05^leader_windows`（`votor/src/timer_manager/timers.rs` L19 → L29），上限 `MAX_TIMEOUT = 3600s`（L14）。不 clamp 会在长时间无进展时溢出（单测 L488）。
- **本任务未运行测试**；§15「测试证据」全部来自静态阅读，不是 `nextest` 通过记录。

---

## 目录

- [1. Why：为什么只有一套共识了](#1-why为什么只有一套共识了)
- [2. 给新手的术语与不变量](#2-给新手的术语与不变量)
- [3. What：模块边界与类型地图](#3-what模块边界与类型地图)
- [4. How：`MigrationStatus` 与迁移相位](#4-howmigrationstatus-与迁移相位)
- [5. How：`Votor` 装配与线程](#5-howvotor-装配与线程)
- [6. How：`EventHandler` 事件环](#6-howeventhandler-事件环)
- [7. How：`ConsensusPool` 与证书生成](#7-howconsensuspool-与证书生成)
- [8. How：投票生成、BLS keypair 与发送](#8-how投票生成bls-keypair-与发送)
- [9. How：入站验签（`bls-sigverify` / `bls-cert-verify`）](#9-how入站验签bls-sigverify--bls-cert-verify)
- [10. How：传输层 `votor-transport`](#10-how传输层-votor-transport)
- [11. How：与 Replay / 出块 / root 的衔接](#11-how与-replay--出块--root-的衔接)
- [12. 已移除能力的历史与对照（旧 Tower 路径）](#12-已移除能力的历史与对照旧-tower-路径)
- [13. 关键调用表](#13-关键调用表)
- [14. Mermaid：状态机与时序](#14-mermaid状态机与时序)
- [15. 测试证据](#15-测试证据)
- [16. 从零重实现清单](#16-从零重实现清单)
- [17. 阅读顺序建议](#17-阅读顺序建议)
- [源码索引](#源码索引)

> 引用约定：`文件` 表示路径；`Cls.symbol +N` 表示「该方法在该 `impl` 块内的偏移」；`L###` 是**当前 HEAD 的绝对行号**，仅作参考、会随提交漂移，稳定定位请用 `sr_tools.py anchors <文件>` 重取。

---

## 1. Why：为什么只有一套共识了

旧版 Agave 在同一进程里并行跑两套共识：Tower BFT（旧）与 Alpenglow Votor（新），由 `MigrationStatus` 决定当前槽走哪条。这样做的动机是**不停机迁移**：主网已在 Tower 上出块，切换到 Alpenglow 必须允许「同一个 epoch 里前半段 Tower、后半段 Alpenglow」。

当前 HEAD 已完成这次迁移的**代码侧收尾**：Tower 的实现文件全部删除，`core/src/consensus.rs` 只剩三行

```rust
pub mod heaviest_subtree_fork_choice;
pub mod progress_map;
pub mod tree_diff;
```

也就是说 `core` 侧不再有「投票选 fork」这件事，投票的全部决策在 `votor/`。

保留的迁移机制不是 Tower 本身，而是**相位机**：`MigrationStatus`（`votor-messages/src/migration.rs`，681 行）仍然描述「feature 未激活 → 迁移中 → 就绪 → Alpenglow 生效 → 整 epoch Alpenglow」，并驱动若干「迁移期才需要」的行为（发布 epoch slots、响应 ancestor hashes 请求、允许 block marker、使用双 Merkle `block_id`）。详见 §4。

网络侧的开关是两个 feature（`feature-set/src/lib.rs`）：

| feature 字段 | 位置 | gate 声明 |
|---|---|---|
| `pub alpenglow: bool` | L46 | `pub mod alpenglow` L1365；`alpenglow: is_active(&alpenglow::ID)` L141；激活清单 L2586 |
| `pub alpenglow_fast_leader_handover: bool` | L47 | `pub mod alpenglow_fast_leader_handover` L1602；激活清单 L2790 |

---

## 2. 给新手的术语与不变量

| 术语 | 含义（代码里的真身） |
|---|---|
| **slot / leader window** | 4 个连续 slot 构成一个 leader 窗口（`AlpenglowSlotInfo`，`votor/src/slot_clock.rs` L13）。窗口首槽有专门规则（ParentReady 必须满足才 notarize） |
| **block / `Block`** | `{slot: Slot, block_id: BlockId}`（`votor-messages/src/consensus_message.rs` L105）。同一个 slot 可以有多个不同 `block_id` 的候选块 |
| **`BlockId`** | 32 字节哈希（同文件 L47，`as_bytes` L65、`to_hash` L70）。由区块内容派生，是「同一 slot 的哪一块」的唯一身份 |
| **notarize（公证）** | 「我看见了 slot s 的这一块」。`Vote::Notarize(NotarizationVote{block})` |
| **finalize（确认）** | 「这一 slot 我认它结束」。**只带 slot，不带 block_id**：`FinalizationVote{slot}`（vote.rs L146）。前提是这块已被 notarized |
| **fast finalize** | 80% 阈值的 Finalize，等价于「同一 slot 立刻定案」。`FastFinalizeCert`（certificate.rs L48） |
| **skip** | 「这一 slot 的 leader 没出块」。`SkipVote{slot}`（vote.rs L155，注释：表示一段两端含的 slot） |
| **fallback（后备投票）** | 多数票跑偏时的自救：`NotarizeFallback` / `SkipFallback`，阈值同 60%，产生 `BlockNotarFallback` 事件 |
| **ParentReady** | 「下一个 leader 窗口的第一个槽可以接着建了」：窗口首槽的块 notarized-fallback 或更强，且中间槽全部 skip-certified。由 `ParentReadyTracker`（`votor/src/consensus_pool/parent_ready_tracker.rs`）维护 |
| **Genesis 证书** | 迁移期把 ≥82% 票所在的祖先块 `G` 固定成 Alpenglow 的起点：`GenesisCert`（certificate.rs L21） |
| **rank / stake** | BLS 投票用 rank（该 epoch 内的位次）而不是 pubkey：`VoteMessage{vote, signature, rank: u16, stake: NonZeroStake}`（consensus_message.rs L125）。rank 来自 `bank.get_rank_map(slot)` |
| **standstill** | 网络停滞（无新 notarize/finalize）。触发 `VotorEvent::Standstill`，超时按窗口数放大、刷新自己的票 |
| **hot spare** | 本机 identity 不在投票者集合（投票账户属于别的 node）→ `GenerateVoteTxResult::is_hot_spare`（voting_utils.rs L73） |

不变量（写代码时须守住）：

1. **Finalize 不指定块**：只有先对该 `block_id` 投过 notarize，finalize 才有确定含义；`try_final` 显式检查「本机 notarize 的正是这个 `block_id`」。
2. **事件单调向 root 收敛**：`VotorEvent::should_ignore` 丢弃 root 以下的事件；`ConsensusPool::maybe_prune(root)` 剪掉 root 以下的票池与计数器。
3. **switch 只取最新**：`LatestSwitchRequest` 是单格 `Arc<Mutex<Option<SwitchBankEvent>>>`（event.rs L194），`try_advance` 只接受严格更新（先比 slot，同 slot **较小 `block_id` 优先**，`impl Ord` L173）。
4. **自己的证书不回灌**：本机刚生成的证书类型记在 `GeneratedCertTypes`，sigverifier 侧直接丢弃，避免回环。
5. **投票上界**：任何超过 `max_admitted_vote_slot` 的 vote 直接丢弃（可能 ban），不能靠「晚一点再投」追共识。

---

## 3. What：模块边界与类型地图

### 3.1 `votor/src` 全景（实测目录）

```
votor/src/
  aggregate_accumulator.rs   # BLS 聚合器，try_build_base2_cert
  commitment.rs              # CommitmentType / update_commitment_cache
  common.rs                  # 阈值常量 + DELTA_* + nonblocking_send / blocking_send
  consensus_metrics.rs       # solVotorMetrics 上报环
  consensus_pool.rs          # 主聚合器（票 → 证书 → 事件）
  consensus_pool/            # parent_ready_tracker.rs, slot_stake_counters.rs, stats.rs, vote_pool.rs
  consensus_pool_service.rs  # solVotorPoolSvc 线程 + 决策环
  consensus_pool_service/    # staked_status.rs, stats.rs
  event.rs                   # VotorEvent / SwitchBankEvent / LatestSwitchRequest / LeaderWindowInfo
  event_handler.rs           # solVotorEvLoop 线程 + 事件处理
  event_handler/             # stats.rs
  lib.rs                     # pub mod 清单 + 测试夹具
  peer_list_updater.rs       # solVotorPeerUpd：投票 peer 列表刷新
  root_utils.rs              # RootContext / set_root / check_and_handle_new_root / set_bank_forks_root
  slot_clock.rs              # SharedAlpenglowSlotClock
  timer_manager.rs           # TimerManager 线程 + 超时投递
  timer_manager/             # stats.rs, timers.rs
  vote_history.rs            # VoteHistory（本机投票记忆）
  vote_history_storage.rs    # FileVoteHistoryStorage / NullVoteHistoryStorage
  voting_service.rs          # solVotorVoteSvc：BLS 投票发送与速率限制
  voting_utils.rs            # generate_vote_tx / create_vote_message / insert_vote_and_create_bls_message
  votor.rs                   # Votor（装配）、VotorConfig、SharedContext、ExitOnDrop
```

公开 API（`votor/src/lib.rs`）：`aggregate_accumulator`、`commitment`、`common`、`consensus_metrics`、`consensus_pool`、`event`、`peer_list_updater`、`root_utils`、`slot_clock`、`vote_history`、`vote_history_storage`、`voting_service`、`voting_utils`、`votor` 是 `pub mod`；`consensus_pool_service`、`event_handler`、`timer_manager` 是**私有** mod（只有 `core` 通过 `votor::votor::Votor` 使用它们）。

### 3.2 `votor-messages/src`（纯数据类型，无 I/O）

| 文件 | 关键类型 |
|---|---|
| `vote.rs` | `enum Vote` L10（`Notarize` / `Finalize` / `Skip` / `NotarizeFallback` / `SkipFallback` / `Genesis`）；子结构 L139 / L146 / L155 / L162 / L169 / L176；构造函数 `new_notarization_vote` L25、`new_finalization_vote` L28、`new_skip_vote` L31 |
| `certificate.rs` | `GenesisCert` L21、`NotarCert` L30、`FinalizeCert` L39、`FastFinalizeCert` L48、`enum CertificateType` L70（`Notarize(Block)`、`NotarizeFallback`、`Skip`、`Finalize`、`FinalizeFast(Block)` L74、`Genesis(Block)` L82）、`fn threshold` L111 |
| `consensus_message.rs` | `BLS_KEYPAIR_DERIVE_SEED = b"alpenglow"` L21、`BlockId` L47、`Block{slot, block_id}` L105、`VoteMessage{vote, signature, rank, stake}` L125、`ConsensusMessage{Vote, Certificate}` L139 |
| `migration.rs` | `MigrationPhase` L99、`MigrationStatus` L273（§4） |
| `finalized_slot.rs` | `enum FinalizedSlot{Slow, Fast}` L9；`impl Ord` 同 slot 时 Fast 优先 |
| `reward_certificate.rs` | `NUM_SLOTS_FOR_REWARD: u64 = 8` L20；`SkipRewardCertificate` L34、`NotarRewardCertificate` L88、`enum RewardCertError` L24、`BuildRewardCertsRespError` L147 |
| `wire.rs` | `WireCertSignature` L113、`WireBlockCertMessage` L145、`ExpectedShredVersion(pub u16)` L261、`WireConsensusMessageV1` L266、`enum VersionedWireConsensusMessage` L338、`enum VotePayloadToSign` L426、`fn get_vote_payload_to_sign` L555 |
| `fraction.rs` / `stake.rs` / `unverified_vote_message.rs` / `finalized_slot.rs` | `Fraction`（百分比阈值）、stake 类型、入站未验签消息 |

`Vote`（程序语义）与 `VoteMessage`（带签名的线上传输形态）要分清：前者只有内容，后者多了 `signature / rank / stake`。

### 3.3 `core` 侧还剩什么

- `core/src/consensus.rs`：三行 `pub mod`（§1）。
- `core/src/consensus/progress_map.rs`：`struct ForkProgress` L26（`new +11`→L37、`new_from_bank +30`→L55、`mark_dead +48`→L73）、`struct ProgressMap` L79（`insert +22`→L101、`increment_num_bank_switches +31`→L110、`handle_new_root +40`→L119）。
- `core/src/consensus/heaviest_subtree_fork_choice.rs`：只被 `core/src/repair/{repair_weighted_traversal,repair_weight,repair_generic_traversal}.rs` 使用。
- `core/src/consensus/tree_diff.rs`：仍保留（replay 的祖先 diff）。
- `core/src/commitment_service.rs`：`AggregateCommitmentService`（`core/src/tvu.rs` L447 构造）。

---

## 4. How：`MigrationStatus` 与迁移相位

文件：`votor-messages/src/migration.rs`（681 行）。

### 4.1 五个相位

`enum MigrationPhase`（L99）：

| 相位 | 携带数据 | 含义 |
|---|---|---|
| `PreFeatureActivation` | — | feature 尚未在 bank 上激活 |
| `Migration { migration_slot, genesis_block: Option<Block>, genesis_cert: Option<Arc<GenesisCert>> }` | 见名 | 正在寻找 Alpenglow 起点块 `G`（`GENESIS_VOTE_THRESHOLD` = 82% 票） |
| `ReadyToEnable { genesis_cert }` | `genesis_cert` | 已找到 `G`，等本节点在启动时启用 |
| `AlpenglowEnabled { genesis_cert }` | `genesis_cert` | 正常运行 Alpenglow |
| `FullAlpenglowEpoch { full_alpenglow_epoch(#[allow(dead_code)]), genesis_cert }` | 见名 | 整个 epoch 都在 Alpenglow 下（迁移彻底完成） |

`const GENESIS_VOTE_THRESHOLD = Fraction::from_percentage(82)`（L84）。紧邻注释 L81-83 保留了旧 Tower 时代算式的推导：`SWITCH_FORK_THRESHOLD - (1 - GENESIS_VOTE_THRESHOLD) = MIGRATION_MALICIOUS_THRESHOLD`，取 38% ⇒ 82%。**注意**：`SWITCH_FORK_THRESHOLD` 作为常量在代码中已不存在，这只是注释里的推导说明。

文件头注释 L10-15：MigrationStatus 跟踪达到 `GENESIS_VOTE_THRESHOLD`% 的票、发现祖先块 `G`。

**危险边界**：两个不同 fork 同时达到 82% 时直接 panic，文案见 L522 与 L575，含「We cannot recover without operator intervention」。也就是说 genesis 阶段的双 82% 是不可自愈的，需要运维介入（重启 / 换起点）。

### 4.2 `MigrationStatus` 方法表（`impl` L302..681）

| 方法 | 偏移（绝对行） | 作用 |
|---|---|---|
| `new` | +2（304） | 初始化为 `PreFeatureActivation` |
| `post_migration_status` | +13（315） | 构造「已迁移完成」状态（测试 / 纯 Alpenglow 集群） |
| `enable_alpenglow_for_tests` | +31（333） | 测试用直接切到启用态 |
| `initialize` | +46（348） | 启动时按 bank 上的 feature 与已有 genesis cert 决定初始相位 |
| `set_pubkey` / `my_pubkey` | +90（392）/ +95（397） | 本机 identity |
| `log_phase` | +100（402） | 相位日志 |
| `record_feature_activation` | +130（432） | feature 激活 → 进入 `Migration` |
| `migration_slot` | +152（454） | 迁移起始 slot |
| `eligible_genesis_block` | +163（465） | 判定候选 genesis 块是否合格 |
| `set_genesis_block` | +175（477） | 记录 `G`；此处是双 82% panic 点之一（L522） |
| `set_genesis_certificate` | +236（538） | 收到 82% 证书 → 记录并可能进入 `ReadyToEnable`；另一 panic 点 L575 |
| `enable_alpenglow_during_startup` | +288（590） | 启动路径上 `ReadyToEnable → AlpenglowEnabled` |
| `alpenglow_rooted_new_epoch` | +314（616） | 进入下一 epoch 时判定 `FullAlpenglowEpoch` |
| `genesis_block` / `genesis_certificate` | +336（638）/ +341（643） | 读取 |
| `wait_for_migration_or_exit` | +360（662） | **EventHandler 启动后第一件事**：阻塞直到迁移完成或 exit |

### 4.3 十五个门闩（`impl MigrationPhase` L143..269）

这些布尔函数是「代码里唯一合法的相位判定方式」——不要自己比较枚举：

| 门闩 | 偏移（行） | 被谁用 |
|---|---|---|
| `is_pre_feature_activation` | +2（145） | 迁移前逻辑 |
| `is_in_migration` | +7（150） | 迁移窗口内 |
| `is_ready_to_enable` | +12（155） | 启动路径 |
| `is_alpenglow_enabled` | +18（161） | replay / 出块 / 投票 |
| `is_full_alpenglow_epoch` | +25（169） | 整 epoch 判定 |
| `is_alpenglow_block` | +32（175） | 某个块是否属于 Alpenglow 段 |
| `qualifies_for_genesis_discovery` | +45（188） | 是否参与找 `G` |
| `should_report_commitment_or_root` | +62（205） | commitment / root 上报门 |
| `should_root_during_startup` | +76（219） | 追赶启动期能否 root |
| `should_publish_epoch_slots` | +86（232） | 是否仍要发 gossip epoch slots |
| `should_send_votor_event` | +98（244） | **replay / retransmit / 出块发 VotorEvent 的统一门** |
| `should_respond_to_ancestor_hashes_requests` | +103（249） | 迁移期仍需应答（旧 `ancestor_hashes_service` 已删，应答逻辑并入 `serve_repair`，见 [14-TVU重放修复与窗口.md](14-TVU重放修复与窗口.md)） |
| `should_have_alpenglow_ticks` | +110（255） | PoH tick 形态（见 [15-PoH与出块.md](15-PoH与出块.md)） |
| `should_allow_block_markers` | +115（260） | 是否允许 `BlockMarker` 型 shred（`entry/src/recorder_message.rs`） |
| `should_use_double_merkle_block_id` | +121（266） | `block_id` 计算形态 |

装配点：`core/src/tvu.rs` 与 `core/src/validator.rs` 通过 `Arc<MigrationStatus>` 传给 `VotorConfig`、`ReplayStageConfig`、出块循环；`ReplayStage` 字段 `migration_status: Arc<MigrationStatus>`（`core/src/replay_stage.rs` L215，import L20）。

---

## 5. How：`Votor` 装配与线程

### 5.1 `VotorConfig`（`votor/src/votor.rs` L122..177，33 字段）

按用途分组（字段名逐字，来自实测）：

- 生命周期 / 身份：`exit`、`validator_exit`、`vote_account`、`wait_to_vote_slot`、`authorized_voter_keypairs`
- 记忆：`vote_history`、`vote_history_storage`、`generated_cert_types`
- 状态源：`blockstore`、`bank_forks`、`bank_forks_controller`、`cluster_info`、`leader_schedule_cache`、`alpenglow_slot_clock`
- 共识内部：`highest_finalized`、`highest_parent_ready`、`consensus_metrics_sender`
- 通道（入）：`event_receiver`、`first_shred_receiver`、`consensus_message_receiver`、`own_votes_receiver`、`footer_certs_receiver`、`consensus_metrics_receiver`
- 通道（出）：`bls_sender`、`commitment_sender`、`bank_notification_sender`、`leader_window_info_sender`、`repair_event_sender`、`own_reward_aggregates_sender`
- 跨模块单格：`latest_switch_request`

### 5.2 `Votor::new`（L186）做了什么

1. 建 `SharedContext`（L166）：`exit`、`highest_finalized`、`highest_parent_ready`、`latest_switch_request`、`migration_status`、`alpenglow_slot_clock` 等共享状态。
2. 由它派生 `VotingContext`（`voting_utils.rs` L115）、`RootContext`（`root_utils.rs` L30）、`EventHandlerContext`（`event_handler.rs` L62）、`ConsensusPoolContext`。
3. `ConsensusMetrics::start_metrics_loop`（`consensus_metrics.rs`，线程 `solVotorMetrics` L115）。
4. `EventHandler::new`（`event_handler.rs` `+1`→L115，起线程 `solVotorEvLoop`）。
5. `ConsensusPoolService::new`（起线程 `solVotorPoolSvc`）。
6. `TimerManager`（超时环）。

`Votor::join`（L322）依次 join：pool service → timer manager（`Arc::try_unwrap` 循环）→ event handler。

### 5.3 TVU 装配顺序（`core/src/tvu.rs`，绝对行号）

```
bls_sigverifier::spawn_service              L322
  → SigVerifierChannels::new                L333
  → ShredFetchStage::new                    L348
  → RetransmitStage::new                    L362
  → spawn_shred_sigverify                   L373
  → repair_event_sender/receiver bounded(100)  L393
  → BlockIdRepairChannels                   L400
  → LatestSwitchRequest::default()          L406
  → RepairServiceChannels::new(verified_voter_slots_receiver)  L422
  → WindowServiceChannels::new              L423
  → WindowService::new                      L430
  → (bls_sender, bls_receiver) = bounded(MAX_BLS_MESSAGES_TO_SEND)  L445
  → AggregateCommitmentService::new         L447
  → (footer_certs_sender, footer_certs_receiver) = bounded(MAX_ALPENGLOW_PACKET_NUM)  L454
  → VotorConfig{...}                        L456
  → Votor::new                              L490
  → ReplaySenders / ReplayReceivers / ReplayStageConfig   L492 / L507 / L515
  → core VotingService                      L532
  → CostUpdateService L541 / DropBankService L543
  → ReplayStage::new                        L545
  → BlockstoreCleanupService                L547
```

`Tvu` 结构体字段：`peer_list_service: PeerListService`（L106）、`votor: Votor`（L109）、`commitment_service`（L110）、`votor_transport_endpoint: QuicDatagramEndpoint`（L111）、`votor_transport_runtime: Option<TokioRuntime>`（L113）。`verified_voter_slots_sender: EvictingSender<VerifiedVotorSlotsMessage>`（L213）。

### 5.4 validator 侧的 Alpenglow 初始化（`core/src/validator.rs`）

- `SharedAlpenglowSlotClock::default()` L1518
- `AlpenglowInitializationState { ... }` L1631-1656：含 `bank_forks_controller`、`votor_event_sender/receiver`、`votor_server_sockets`（`Vec<QuicSocket>`，`core/src/tvu.rs` L179）、`votor_client_socket: QuicSocket`（L181）、`votor_peer_overrides: Arc<ArcSwap<HashMap<Pubkey, Option<SocketAddr>>>>`（L183）、`highest_finalized`、`cancel: cancel.child_token()`
- `Tpu::new_with_client(..., alpenglow_slot_clock, ...)` L1697+
- `bank.get_alpenglow_genesis_certificate()` L1968；`bank.set_alpenglow_genesis_certificate(&cert)` L3188
- Bank 侧标志：`bank.set_is_alpenglow()`（`runtime/src/bank.rs` L1363）、`is_alpenglow: AtomicBool`（L1023）、`block_id: RwLock<Option<BlockId>>`（L1003，注释：replay 未完成或 leader bank 时为 `None`）

CLI（`validator/src/commands/run/args.rs`）：`--num-votor-endpoints`（L563-569，上限 `votor_transport::MAX_ENDPOINTS = 8`）、`--votor-peer-overrides`（L572-580）。

---

## 6. How：`EventHandler` 事件环

文件：`votor/src/event_handler.rs`。类型定义：`struct EventHandlerContext` L62、`enum EventLoopError` L78、`struct EventHandler` L87、`fn first_shred_event` L96、`struct LocalContext` L100。`impl EventHandler` L114..1051。

启动序列（`event_loop`，`+14`→L128）：`ExitOnDrop`（L142）→ `migration_status.wait_for_migration_or_exit()` → `handle_set_identity`（`+584`→L698）→ `send_vote_history_to_consensus_pool`（`+634`→L748）→ 进入事件循环，逐条 `handle_event`（`+184`→L298）。

### 6.1 13 种事件与动作

`enum VotorEvent`（`votor/src/event.rs` L50）变体逐字：
`Block(CompletedBlock)`、`BlockNotarized(Block)`、`BlockNotarFallback(Block)`、`FirstShred(Slot)`、`ParentReady{slot, parent_block}`、`TimeoutCrashedLeader(Slot)`、`Timeout(Slot)`、`SafeToNotar(Block)`、`SafeToSkip(Slot)`、`ProduceWindow(LeaderWindowInfo)`、`Finalized{block, finalization_type}`、`Standstill(Slot)`、`SetIdentity`。
`impl VotorEvent · fn should_ignore`：root 以下的事件直接丢弃。

| 事件 | 动作（方法偏移） |
|---|---|
| `Block` | `try_notar`（+680→794）；不能投则进 `pending_blocks`，由 `check_pending_blocks`（+737→851）回头处理；`check_rootable_blocks_and_bank_hash_mismatches`（+869→983）尝试 root 并检查 bank hash 不一致 |
| `BlockNotarized` | `VoteHistory::add_block_notarized`；`try_final`（+771→885）；`request_repair`（自由函数 L1054）拉取该块 |
| `BlockNotarFallback` | 只 repair + 喂 pool（parent tracker） |
| `FirstShred` | `first_shred_event`（L96）记录「这个 slot 见过 shred」，避免 `TimeoutCrashedLeader` 误 skip |
| `ParentReady` | `handle_parent_ready_event`（+134→248）：`VoteHistory::add_parent_ready`、`LatestSwitchRequest::try_advance`、对 pending 块重试 `try_notar`、给 TimerManager 设超时、必要时 `add_missing_parent_ready`（+537→651）；若本机是下一窗 leader → `ProduceWindow` |
| `TimeoutCrashedLeader` | 未投票 **且** 没见过 shred → `try_skip_window`（+802→916） |
| `Timeout` | 未投票 → `try_skip_window`（覆盖整窗未投槽） |
| `SafeToNotar` | 先 skip 窗口，再对该 `block_id` 投 `NotarizeFallback`（若尚未 `its_over` 且未对该块 fallback 过） |
| `SafeToSkip` | 先 skip 窗口，再投 `SkipFallback` |
| `ProduceWindow` | 转给 `leader_window_info_sender` → 出块循环（见 [15-PoH与出块.md](15-PoH与出块.md)） |
| `Finalized` | 记入 finalized 集合、repair、尝试 root、结束 standstill 延时、必要时补 `ParentReady` |
| `Standstill` | 记 `standstill_slot`；`refresh_votes`（+833→947）；证书刷新由 pool service 负责 |
| `SetIdentity` | 重载 `VoteHistory`、重新回放给 pool |

### 6.2 `try_notar` 的判定（+680→L794）

- 本机尚未 `voted(slot)`（`VoteHistory::voted +10`→L101）。
- **窗口第一槽**（`leader_slot_index == 0`，或 slot == 1）：必须 `VoteHistory::is_parent_ready`（`+102`→L193）成立，否则不投。
- **窗口中间槽**：parent 必须是连续槽，且本机对该 parent 的 notarize `block_id` 一致；若本机对 parent 投过 skip 或投了另一版本，拒绝 notarize。
- 成功后：发 `Notarize`、更新 commitment 的 Notarize 计数、**立刻** `try_final`。

### 6.3 `try_final`（+771→L885）

条件：块已在 notarized 集合、本机尚未 `its_over`（`+70`→L161）、该 slot 不是 `bad_window`（`+91`→L182：本机投过 skip / notar-fallback / skip-fallback 的窗口），且本机 notarize 的正是这个 `block_id`。

### 6.4 `try_skip_window`（+802→L916）

从 `max(window_start, root)` 到窗口末，对每个未 `voted` 的槽发 `Skip`。`record_window_start`（+503→L617）记录窗口起点；单测 `test_try_skip_window_starts_after_unaligned_genesis` 覆盖 genesis 不齐窗口的边界。

### 6.5 超时与 standstill

`votor/src/common.rs`：`DELTA = 250ms` L20、`DELTA_TIMEOUT = 400ms` L25、`DELTA_STANDSTILL = 10_000ms` L28。
`votor/src/timer_manager/timers.rs`：`MAX_TIMEOUT = 3600s` L14；`calculate_timeout_multiplier`（L19）返回 `1.05_f64.powi(leader_windows)`（L29）；实际超时 = `delta_timeout * multiplier` clamp 到 `MAX_TIMEOUT`（L45）；字段 `delta_first_fec_set`（L37）；注释 L92-94：正常 leader 最多花 `delta_first_fec_set`，因此超时点在 `delta_first_fec_set + delta_timeout` 之后。
`votor/src/consensus_pool_service.rs`：standstill 判定 `standstill_timer.elapsed() > DELTA_STANDSTILL`（L311）。

### 6.6 与 repair / replay 的两个出口

- `fn request_repair`（L1054）：向 `repair_event_sender` 发 `FetchBlock` 类请求（详见 [14-TVU重放修复与窗口.md](14-TVU重放修复与窗口.md)）。
- `fn request_switch`（L1065）：写 `LatestSwitchRequest`。注释明确：「This is the **only** place where Votor sends a switch request to replay」——所有 fork 切换都必须经这一格。

---

## 7. How：`ConsensusPool` 与证书生成

文件：`votor/src/consensus_pool.rs` + 子模块 `consensus_pool/{vote_pool.rs, parent_ready_tracker.rs, slot_stake_counters.rs, stats.rs}`；线程侧 `consensus_pool_service.rs`（+ `staked_status.rs`、`stats.rs`）。

### 7.1 数据流

`ConsensusPoolService`（线程 `solVotorPoolSvc` L168）从 `consensus_message_receiver` / `footer_certs_receiver` 收到已验签消息 → `ConsensusPool::add_pool_msg`（L263）→ `VotePools::add_pool_vote`（`vote_pool.rs` `+16`→L211）→ `VotePool::add_pool_vote`（`+115`→L148，聚合 BLS）→ `VotePool::try_produce_cert`（`+8`→L41）→ `AggregateAccumulator::try_build_base2_cert`（`aggregate_accumulator.rs` L98）→ 达到阈值产出证书 → 回报给 `EventHandler`。

`AggregateAccumulator`（L39）：`new(max_validators)` L47、`add_aggregate` L66、`add_own_vote_message` L81、`try_build_base2_cert` L98、`into_sig_and_ranks` L182（返回 `BLSSignatureCompressed + Vec<u8>` ranks）、`stake` L192。
`AccumulatorsFreeList`（L280）：`allocate +1`→L298、`recycle +8`→L305 —— 复用聚合器避免每槽重新分配。
`VotePools::purge`（`+53`→L248）：按 root 环形清理（测试 `test_vote_pools_purge_across_ring_boundary`）。

### 7.2 阈值（`votor-messages/src/certificate.rs` `impl CertificateType::threshold` L111）

| 证书类型 | 阈值 | 代码位置 | 触发的后续事件 |
|---|---|---|---|
| `Notarize` | 60% | L113-116 | `BlockNotarized`；同时按 notar-fallback 更新 ParentReadyTracker；若已有 Finalize → `Finalized{..., false}` |
| `NotarizeFallback` | 60% | L113-116 | `BlockNotarFallback` + parent tracker |
| `Skip` | 60% | L113-116 | parent tracker `add_new_skip` |
| `Finalize` | 60% | L113-116 | 若该块已 notarized → `Finalized{..., false}`（slow） |
| `FinalizeFast` | 80% | L117 | `Finalized{..., true}`（fast） |
| `Genesis` | 82%（`GENESIS_VOTE_THRESHOLD`） | L118 | `MigrationStatus::set_genesis_certificate` |

`FinalizedSlot`（`votor-messages/src/finalized_slot.rs` L9）区分 `Slow` / `Fast`，`impl Ord` 在同 slot 时让 Fast 更大 —— 这样「取最高已 finalized」自然偏好快确认。
`ConsensusPool::get_highest_finalization_certs`（L582）返回 `Option<ValidatedBlockFinalizationCert>`；`highest_finalized_slot`（L411）。

### 7.3 SafeToNotar / SafeToSkip（`votor/src/consensus_pool/slot_stake_counters.rs`）

常量（`votor/src/common.rs`）：
`SAFE_TO_NOTAR_MIN_NOTARIZE_ONLY = Fraction::from_percentage(40)`（L12）；
`SAFE_TO_NOTAR_MIN_NOTARIZE_FOR_NOTARIZE_OR_SKIP = 20%`（L13-14）；
`SAFE_TO_NOTAR_MIN_NOTARIZE_AND_SKIP = 60%`（L15-16）；
`SAFE_TO_SKIP_THRESHOLD = 40%`（L17）。

判据（仅在本机**已经投过该槽**之后才评估）：

- **SafeToNotar**：本机没给这个 `block_id` 投 notarize，且 `notar(b) ≥ 40%`，**或** `notar(b) ≥ 20% 且 skip + notar(b) ≥ 60%`。窗口首槽立刻发事件；窗内槽先放进 `pending_safe_to_notar`（`add_to_pending_safe_to_notar` L491），等父块出现 NotarizeFallback 再由 `take_pending_safe_to_notar`（L486）发出，并可能顺带 `request_repair`。
- **SafeToSkip**：本机投的是 Notarize（不是 Skip），且 `skip + Σnotar − max(notar(b)) ≥ 40%`。

### 7.4 `ParentReadyTracker`

文件 `votor/src/consensus_pool/parent_ready_tracker.rs`。对窗口首槽 `s` 与块 `b`：`b` 达到 notar-fallback 或更强（`ConsensusPool::block_has_notar_fallback_or_stronger` L479），且中间槽全部 skip-certified ⇒ `s` parent ready。最多跟踪 `MAX_NOTAR_FALLBACK_BLOCKS = 4` 个 fallback 块（`votor/src/common.rs` L10；`vote_history_storage.rs` 测试 L244 断言该值）。
`ConsensusPoolService` 在本机是下一窗 leader 且 parent ready 时发 `ProduceWindow`。

### 7.5 剪枝与上报

`ConsensusPool::maybe_prune(root)`（L536）：root 前进时清票池 / 计数器 / parent tracker。
`maybe_report`（L551）→ `do_report`（L555）：向 `consensus_metrics_sender` 上报。
`get_certs_for_standstill`（L559）：standstill 时取自己需要刷新的证书集合。

---

## 8. How：投票生成、BLS keypair 与发送

### 8.1 `voting_utils.rs`

| 符号 | 行 | 要点 |
|---|---|---|
| `enum GenerateVoteTxResult` | L37 | 结果分类；谓词 `is_non_voting +2`(69)、`is_hot_spare +6`(73)、`is_invalid_config +10`(77)、`is_transient_error +22`(89) |
| `enum VoteError` | L103 | 可跳过 / 不可跳过错误 |
| `struct VotingContext` | L115 | 投票侧共享状态 |
| `fn get_or_insert_bls_keypair` | L134 | 从 voting keypair 确定性派生 BLS keypair，seed = `BLS_KEYPAIR_DERIVE_SEED = b"alpenglow"`（`votor-messages/src/consensus_message.rs` L21；`vote/src/vote_account.rs` L129 有本地等价副本） |
| `fn generate_vote_tx` | L152 | 找到该 slot 的 vote account 与 rank：不在 rank map → `NoRankFound`；node pubkey 不匹配 → `HotSpare`；rank map 来源 `bank.get_rank_map(vote.slot())`（`runtime/src/bank.rs` / `runtime/src/epoch_stakes.rs` / `bls-sigverify/src/rank_map_cache.rs`） |
| `fn create_vote_message` | L235 | `VoteMessage{vote, signature, rank, stake}` |
| `fn handle_skippable_vote_error` | L267 | 瞬态错误不致命 |
| `fn insert_vote_and_create_bls_message` | L288 | **先** `VoteHistory::add_vote`（保证崩溃后知道自己投过）**再** `create_and_send_own_vote_message`；注释「Build a normal push-vote BLS op」 |
| `fn create_and_send_own_vote_message` | L313 | 编码为 wire 消息并投递 |
| `fn generate_refresh_vote_message` | L357 | standstill 刷新自己的票 |

### 8.2 `voting_service.rs`（线程 `solVotorVoteSvc` L96）

`struct VotingService` L71、`impl VotingService` L78（`new` L79）、`struct VotingServiceContext` L355。

速率模型（注释 L43）：

```
pps = NEW_PACKETS_PER_SLOT * 1000 / slot_duration_ms + STANDSTILL_REFRESH_BATCH_SIZE
```

`const STANDSTILL_REFRESH_BATCH_SIZE = 20`（L36）；`fn votor_rate_limit_pps`（L59）= `new_packets_per_second + STANDSTILL_REFRESH_BATCH_SIZE`（L54）。含义：正常每 slot 需要发的包数按 slot 时长折算，再加 20 包/s 的 standstill 刷新余量。

reward 复制：`reward_slot = vote.slot() + NUM_SLOTS_FOR_REWARD`（L156），`NUM_SLOTS_FOR_REWARD = 8`（`votor-messages/src/reward_certificate.rs` L20）——投完票还要把可证明的证书在 8 个 slot 之后带出来（reward 证书）。

### 8.3 `peer_list_updater.rs`（线程 `solVotorPeerUpd` L178）

决定「把 BLS 投票发给哪些 peer」。epoch 选取注释 L67-71：取 `epoch(root - NUM_SLOTS_FOR_REWARD)` 与 `epoch(root)`；接近 epoch 末尾时额外加 `epoch(root) + 1`。`NUM_SLOTS_FOR_VERIFY` 的语义（同文件）：「票 / 证书被接受时相对 root 最远」。

---

## 9. How：入站验签（`bls-sigverify` / `bls-cert-verify`）

### 9.1 `bls-sigverify/src/bls_sigverifier.rs`

- `NUM_SLOTS_FOR_VERIFY = MAX_SHRED_SLOT_DISTANCE_FROM_ROOT`（L59）；注释 L67：接受到 `R + NUM_SLOTS_FOR_VERIFY`。
- `MAX_VOTE_SLOT_DISTANCE_FROM_PARENT_READY = 40`；`MAX_VOTE_SLOT_DISTANCE_FROM_ROOT = NUM_SLOTS_FOR_VERIFY + 1 + MAX_VOTE_SLOT_DISTANCE_FROM_PARENT_READY`（L71-72）。
- `fn max_admitted_vote_slot(root_slot, highest_parent_ready_slot)`（L74）——投票 slot 上界的唯一实现。
- 字段 `highest_parent_ready: Arc<RwLock<(Slot, Block)>>`（L89 声明 / L144 装配）。
- 证书丢弃判据：`cert_slot > root_slot + NUM_SLOTS_FOR_VERIFY`（L370）。
- `BAN_TIMEOUT = 10s`（L83）；违规调用 `self.ban_sender.ban(pk, BAN_TIMEOUT)`（L520）。
- 线程：主 `solSigVerBLS`（L134）、rayon 工作线程 `solSigVerBLS{i:02}`（L172）；局部 `const SOFT_RECEIVE_CAP = 5000`（L197）。
- 其余文件：`bls_vote_sigverify{.rs,/}`、`bls_cert_sigverify.rs`、`rank_map_cache.rs`、`unverified_votes_batch.rs`、`verified_batch.rs`、`vote_pool.rs`、`generated_cert_types.rs`、`sig_verified_messages.rs`、`metric_types.rs`（后两者自 `votor-messages/src/` 迁入，git rename）。

### 9.2 `bls-cert-verify/src/cert_verify.rs`

| 函数 | 行 | 作用 |
|---|---|---|
| `pub fn verify_certificate` | L74 | 证书总入口（聚合签名 + ranks + stake） |
| `fn verify_stake` | L121 | 签名者 stake ≥ 该类型阈值 |
| `pub fn verify_base2<S: AsSignatureAffine>` | L144 | base2（两两配对折叠）聚合验证 |
| `fn verify_base3` | L178 | base3（三元折叠）聚合验证 |
| `fn check_disjoint(ranks, &BitVec<u8>, fallback_ranks)` | L272 | fallback 证书不得与主证书签名者重叠 |

BLS 原语来自外部 crate：`Cargo.toml` L372 `solana-bls-signatures = { version = "4.1.0", features = ["portable", "serde"] }`（工作区已无本地 `bls-signature/` 目录）。
`votor/src/aggregate_accumulator.rs` 负责**造** base2 证书（`try_build_base2_cert`），`bls-cert-verify` 负责**验**——两侧必须用同一套 ranks 位图编码。

---

## 10. How：传输层 `votor-transport`

### 10.1 常量（`votor-transport/src/lib.rs`）

| 常量 | 值 | 行 | 说明 |
|---|---|---|---|
| `MAX_ALPENGLOW_VOTE_ACCOUNTS` | 2000 | L40 | 与 `runtime/src/bank.rs` L270 同名常量是**故意重复**（注释 L38 明确），避免 transport 依赖 runtime |
| `MAX_INBOUND_CONNECTIONS_PER_PEER` | 2 | L46 | 每 peer 最多 2 条入站连接 |
| `PEER_RATE_LIMIT_BURST_WINDOW` | 1s | L62 | 突发窗口 |
| `PEER_RATE_LIMIT_DOS_WINDOW` | 60s | L71 | DoS 统计窗口 |
| `HANDSHAKE_GLOBAL_RATE` | = `MAX_ALPENGLOW_VOTE_ACCOUNTS` | L81 | 全局握手速率 |
| `HANDSHAKE_BURST` | 400 | L86 | 握手突发 |
| `MAX_INFLIGHT_HANDSHAKES` | `HANDSHAKE_GLOBAL_RATE * HANDSHAKE_TIMEOUT_ms / 1000` | L102-103 | 在途握手上限 |
| `HANDSHAKE_DRAIN_RATE` | 由上式导出 | L108 | 每 endpoint 排空速率 |
| `MAX_INCOMING_DELAY` | `HANDSHAKE_BURST * 1000 / HANDSHAKE_GLOBAL_RATE = 200ms` | L123 | 握手排队造成的最坏入站延迟 |
| `ALPENGLOW_ALPN` | `b"alpenglow-v1"` | L129 | QUIC ALPN |
| `MAX_ENDPOINTS` | 8 | L132 | 服务端 socket 数上限，对应 `--num-votor-endpoints` |

`transport.rs`：`MAX_IDLE_TIMEOUT = 5s`（L18）、`KEEP_ALIVE_INTERVAL = 2s`（L21）、`fn compute_max_incoming`、`new_transport_config` / `new_server_config` / `new_client_config`、`cfg.retry_token_lifetime(MAX_IDLE_TIMEOUT)`（L78）、per-endpoint rate = `HANDSHAKE_DRAIN_RATE / num_endpoints`（L30）。

### 10.2 `QuicDatagramEndpoint`（`endpoint.rs`）

定义 L62、`impl` L77、`fn spawn +15`（L92）。`ENDPOINT_SHUTDOWN_TIMEOUT = 2s`、`BAN_CHANNEL_CAPACITY = 4000`。
入站：crossbeam `Sender<Datagram>`（ingress）。出站：tokio mpsc `Sender<EgressMessage>`，`EgressMessage::Broadcast(Bytes)` / `Unicast{peer, message}`。

`server.rs`：`impl AcceptLoop`（`new` / `run +20`）、`impl InboundLoop`（`new` / `run +46`）—— SO_REUSEPORT 多 socket 接受连接。
`client.rs`：`RECONCILE_INTERVAL = 1s`、`impl OutboundLoop`（`new` / `run +24`）——按 peer 列表对账连接。
`error.rs`、`stats.rs`：错误类型与指标。

---

## 11. How：与 Replay / 出块 / root 的衔接

### 11.1 谁产生 `VotorEvent`

| 产生者 | 事件 | 位置 |
|---|---|---|
| `ReplayStage`（冻住 bank 且已知 `block_id`） | `Block` | `core/src/replay_stage.rs` `alpenglow_handle_newly_frozen_banks`（`+328`→L733） |
| `RetransmitStage` / shred fetch（窗口首 shred） | `FirstShred` | `core/src/tvu.rs` L348 / L362 装配，事件经 `votor_event_sender` |
| 出块循环（本机 leader 出块完成） | `Block` | `core/src/block_creation_loop.rs`（见 [15-PoH与出块.md](15-PoH与出块.md)） |
| `EventHandler` / `ConsensusPoolService` | 其余 10 类 | §6、§7 |

统一门：所有生产者先问 `migration_status.should_send_votor_event(slot)`（`votor-messages/src/migration.rs` `+98`→L244）。

### 11.2 `ReplayStage` 当前形态（`core/src/replay_stage.rs`，2211 行）

类型层（实测行号）：`mod dead_slots` L78、`mod update_parent` L81、`enum ForkReplayMode` L95、`enum ReplayStageError` L101、`struct Finalizer` L115、`struct ReplaySlotFromBlockstore` L132（`freshest_leader_window` L151）、`struct BankReplayTracker` L162、`struct BankReplayResultTracker` L171、`enum SchedulerReplayOutcome` L179、`struct CompletedBankReplay` L184、`struct ActiveBanksOutcome` L195、`struct ProcessActiveBanksContext` L202、`struct ProcessBankForksContext` L218、`struct NewBankForksContext` L250、`struct ReplayStageConfig` L266、`struct ReplaySenders` L283、`struct ReplayReceivers` L298、`struct ReplayLoopTiming` L308（`impl` L323：`update +1`→324、`maybe_submit +14`→337）、`struct ReplayStage` L401。

`impl ReplayStage` L405..2211 方法序列（偏移）：`has_active_leader_bank +1`(406)、`new +14`(419)、`alpenglow_handle_newly_frozen_banks +328`(733)、`initialize_progress +354`(773)、`process_switch_bank_events +402`(807)、`leader_bank_shreds_pending +561`(966)、`clear_slots +567`(972)、`recycle_async_verification +684`(1089)、`replay_blockstore_into_bank +696`(1101)、`maybe_report_vat_health +728`(1133)、`prepare_active_bank_for_replay +765`(1170)、`prepare_active_banks_for_replay +817`(1222)、`replay_active_bank +853`(1258)、`leader_is_me +895`(1300)、`replay_active_banks +899`(1304)、`complete_scheduler_replay +965`(1370)、`complete_replay_verification +987`(1392)、`complete_bank_replay +1015`(1420)、`process_replay_results +1051`(1456)、`process_active_banks +1314`(1719)、`maybe_notify_of_optimistic_parent +1353`(1758)、`try_send_latest_optimistic_parent +1421`(1826)、`process_bank_forks_commands +1488`(1893)、`process_set_root_command +1510`(1915)、`process_bank_forks_command +1562`(1967)、`generate_new_bank_forks +1624`(2029)、`join +1803`(2208)。

关键变化：**投票相关方法全部消失**。取而代之的是与 Votor 的双向衔接：

- 出：`alpenglow_handle_newly_frozen_banks` → `VotorEvent::Block`。
- 入：`process_switch_bank_events`（+402→807）从 `LatestSwitchRequest::take()` 取 `SwitchBankEvent::Switch{block}` 并切换 bank（含祖先）。注释语义：本机有未冻的 leader bank 时不切换。
- `maybe_notify_of_optimistic_parent`（+1353→1758）/ `try_send_latest_optimistic_parent`（+1421→1826）：迁移期「乐观父块」通知，是旧 `OptimisticConfirmationVerifier` 的替代形态（旧文件已删）。
- `process_set_root_command`（+1510→1915）：处理来自 `bank_forks_controller` 的 set-root 命令。

### 11.3 root 的执行侧

`votor/src/root_utils.rs`：`struct RootContext` L30；`fn set_root` L37；`fn check_and_handle_new_root` L102；`fn set_bank_forks_root` L203。
`runtime/src/bank_forks_controller.rs`：`pub trait BankForksController` L70，方法 `insert_bank` L71、`enqueue_set_root(Block)` L73、`clear_bank` L75；impl 块 L152 / L165 / L191。Votor 通过该 trait 把 root 交给 replay / bank fork 管理，而不是自己直接改 `BankForks`。

### 11.4 commitment

`votor/src/commitment.rs`：`enum CommitmentType` L7、`struct CommitmentAggregationData` L15、`fn update_commitment_cache` L21。
`AggregateCommitmentService` 由 `core/src/tvu.rs` L447 构造，消费 `commitment_sender`。`migration_status.should_report_commitment_or_root`（`+62`→L205）是上报门。

---

## 12. 已移除能力的历史与对照（旧 Tower 路径）

> 本节是历史归档，描述的是 `edced10b` 之前的代码；当前工作区**不存在**这些能力。保留它是为了让读到旧文档 / 旧分支的人知道该对应到哪里。

| 旧能力（旧篇章节） | 现在的替代 | 证据 |
|---|---|---|
| `Tower` lockout 栈、`TowerVoteState`（旧 §4） | 无。Alpenglow 用「已投过的槽 + 证书」取代 lockout | `grep -rln 'struct Tower\b\|TowerVoteState'` 全仓 0 命中 |
| `VOTE_THRESHOLD_DEPTH`（默认 8）与浅阈值 4/5×38%（旧 §5） | 无对应常量。当前阈值只有证书阈值（60/80/82）与 SafeToNotar/SafeToSkip（40/20+60/40） | `core/src/consensus/vote_stake_tracker.rs` 不存在 |
| `SWITCH_FORK_THRESHOLD`（38%）与 `make_check_switch_threshold_decision`（旧 §6） | 只有 `migration.rs` L81-83 注释保留推导；运行时不存在 | 同上 |
| `HeaviestSubtreeForkChoice::compute_bank_stats` / `select_forks`（旧 §7） | 函数不存在；HSFC 仅剩 `tree_diff` / 权重工具供 repair 使用 | 使用方只有 `core/src/repair/{repair_weighted_traversal,repair_weight,repair_generic_traversal}.rs` |
| `select_vote_and_reset_forks` / `handle_votable_bank`（旧 §8） | 无。PoH / 出块由 `ProduceWindow` 事件 + `core/src/block_creation_loop.rs` 决定 | `replay_stage.rs` 2211 行内无这些符号 |
| `TowerStorage`（`FileTowerStorage` / `NullTowerStorage`）、tower.bin 签名信封（旧 §9） | `VoteHistoryStorage`（`FileVoteHistoryStorage` / `NullVoteHistoryStorage`），落盘 vote_history（§12.1） | `core/src/consensus/tower_storage.rs` 不存在 |
| `LatestValidatorVotesForFrozenBanks`、`cluster_info_vote_listener`、`cluster_slots_service`（旧 §10.2） | 无；投票不再走 Gossip / vote 交易 | 文件均不存在 |
| `OptimisticConfirmationVerifier`（旧 §10.4） | `ReplayStage::maybe_notify_of_optimistic_parent`（+1353→1758） | 文件不存在 |
| 旧 vote 交易路径（`core::voting_service::VotingService`、`VoteOp`、发往 leader TPU）（旧 §11） | `votor::voting_service::VotingService` 经 QUIC datagram 全对全广播（§8.2） | `core/src/voting_service.rs` 不存在 |

### 12.1 `VoteHistory` 与落盘（当前态）

`votor/src/vote_history.rs`：`enum VoteHistoryVersions` L25、`struct VoteHistory` L49、`impl VoteHistory` L91..329：
`new +1`(92)、`voted +10`(101)、`initialize_genesis +18`(109)、`voted_notar +44`(135)、`voted_notar_fallback +50`(141)、`voted_skip_fallback +58`(149)、`skipped +64`(155)、`its_over +70`(161)、`votes_cast_since +77`(168)、`bad_window +91`(182)、`is_block_notarized +98`(189)、`is_parent_ready +102`(193)、`root +109`(200)、`add_vote +114`(205)、`add_block_notarized +165`(256)、`add_parent_ready +175`(266)、`highest_parent_ready_slot +191`(282)、`highest_parent_ready +195`(286)、`set_root +207`(298)、`save +221`(312)、`restore +232`(323)；`enum VoteHistoryError` L332。

`votor/src/vote_history_storage.rs`：`type VoteHistoryWincodeConfig` L24、`fn vote_history_wincode_config` L27、`enum SavedVoteHistoryVersions` L42（`try_into_vote_history +5`→47、`serialize_into +28`→70、`pubkey +33`→75）、`struct SavedVoteHistory` L97（`fn new +9`→106）、`trait VoteHistoryStorage` L125（`load` L126 / `store` L127）、`struct NullVoteHistoryStorage` L131（`impl` L133：`load +1`→134、`store +7`→140）、`struct FileVoteHistoryStorage` L146（`impl` L150：`new +1`→151、`filename +5`→155）。

注意与旧 Tower 的差别：`NullVoteHistoryStorage` 的 `load` **成功返回空**（旧 `NullTowerStorage::load` 永远失败），因此热备 / 测试节点用 Null 时不会像旧代码那样报错。Genesis 票不走 `add_vote`：`initialize_genesis`（+18→109）只标记「已投 / 已 notarized」，不写入 `votes_cast`（迁移期由 Replay 定期刷新 `Vote::Genesis`）。

---

## 13. 关键调用表

| 场景 | 入口（文件 + 符号） | 关键下游 |
|---|---|---|
| 启动 consensus | `core/src/tvu.rs` L456 `VotorConfig{...}` → L490 `Votor::new` | `EventHandler::new`、`ConsensusPoolService::new`、`TimerManager` |
| 迁移完成才开工 | `votor/src/event_handler.rs` `event_loop +14`（128） | `MigrationStatus::wait_for_migration_or_exit +360`（662） |
| 冻结块 → 投票 | `core/src/replay_stage.rs` `alpenglow_handle_newly_frozen_banks +328`（733） | `VotorEvent::Block` → `EventHandler::handle_event +184`（298） → `try_notar +680`（794） |
| 投票落地 | `votor/src/voting_utils.rs` `insert_vote_and_create_bls_message`（288） | `VoteHistory::add_vote +114`（205） → `create_and_send_own_vote_message`（313） → `VotingService`（71/79） |
| 证书生成 | `votor/src/consensus_pool/vote_pool.rs` `VotePool::try_produce_cert +8`（41） | `AggregateAccumulator::try_build_base2_cert`（98） → `VotorEvent::BlockNotarized` / `Finalized` |
| 证书验证 | `bls-cert-verify/src/cert_verify.rs` `verify_certificate`（74） | `verify_stake`（121）、`verify_base2`（144）、`verify_base3`（178）、`check_disjoint`（272） |
| 入站 vote 验证 | `bls-sigverify/src/bls_sigverifier.rs` `spawn_service` | `max_admitted_vote_slot`（74） → `ban(pk, BAN_TIMEOUT)`（520） |
| ParentReady → 切 bank | `votor/src/event_handler.rs` `handle_parent_ready_event +134`（248） | `request_switch`（1065） → `LatestSwitchRequest::try_advance`（200） → `ReplayStage::process_switch_bank_events +402`（807） |
| Finalized → root | `votor/src/event_handler.rs` `check_rootable_blocks_and_bank_hash_mismatches +869`（983） | `root_utils::check_and_handle_new_root`（102） → `set_root`（37） → `set_bank_forks_root`（203） → `BankForksController::enqueue_set_root`（73） |
| ParentReady → 本机出块 | `votor/src/consensus_pool_service.rs`（`ProduceWindow` 发送点） | `VotorEvent::ProduceWindow` → `leader_window_info_sender` → `core/src/block_creation_loop.rs` |
| standstill | `votor/src/consensus_pool_service.rs` L311（`elapsed() > DELTA_STANDSTILL`） | `VotorEvent::Standstill` → `refresh_votes +833`（947）；超时乘子 `1.05^n`（`timers.rs` L29） |
| 修复请求 | `votor/src/event_handler.rs` `request_repair`（1054） | `repair_event_sender` → `core/src/repair/...`（见 [14-TVU重放修复与窗口.md](14-TVU重放修复与窗口.md)） |

---

## 14. Mermaid：状态机与时序

### 14.1 迁移相位

```mermaid
stateDiagram-v2
  [*] --> PreFeatureActivation
  PreFeatureActivation --> Migration : record_feature_activation (+130)
  Migration --> ReadyToEnable : set_genesis_certificate 82% (+236)
  ReadyToEnable --> AlpenglowEnabled : enable_alpenglow_during_startup (+288)
  AlpenglowEnabled --> FullAlpenglowEpoch : alpenglow_rooted_new_epoch (+314)
  Migration --> Migration : set_genesis_block 双82% => panic (L522/L575)
```

### 14.2 Votor 事件环（EventHandler）

```mermaid
flowchart TD
  A[event_loop +14] --> B[wait_for_migration_or_exit]
  B --> C[handle_set_identity +584]
  C --> D[send_vote_history_to_consensus_pool +634]
  D --> E[handle_event +184]
  E -->|Block| F[try_notar +680]
  F -->|成功| G[insert_vote_and_create_bls_message]
  F -->|失败| H[pending_blocks -> check_pending_blocks +737]
  E -->|BlockNotarized| I[add_block_notarized + try_final +771 + request_repair]
  E -->|ParentReady| J[handle_parent_ready_event +134]
  J --> K[LatestSwitchRequest.try_advance]
  J --> L[TimerManager set_timeouts]
  J -->|本机是下一窗 leader| M[ProduceWindow -> block_creation_loop]
  E -->|Timeout / TimeoutCrashedLeader| N[try_skip_window +802]
  E -->|SafeToNotar / SafeToSkip| O[skip + fallback vote]
  E -->|Finalized| P[check_and_handle_new_root]
  E -->|Standstill| Q[refresh_votes +833]
```

### 14.3 投票与证书时序（单块）

```mermaid
sequenceDiagram
  participant R as ReplayStage
  participant EH as EventHandler(solVotorEvLoop)
  participant VU as voting_utils
  participant VS as VotingService(solVotorVoteSvc)
  participant Q as QuicDatagramEndpoint
  participant SV as bls-sigverify(对端)
  participant CP as ConsensusPool(solVotorPoolSvc)
  R->>EH: VotorEvent::Block
  EH->>VU: insert_vote_and_create_bls_message
  VU->>VU: VoteHistory.add_vote (+114)
  VU->>VS: own_votes_receiver (VersionedWireConsensusMessage)
  VS->>Q: broadcast (rate = votor_rate_limit_pps)
  Q->>SV: QUIC datagram
  SV->>CP: add_pool_msg (L263)
  CP->>CP: VotePool.try_produce_cert (60%)
  CP->>EH: VotorEvent::BlockNotarized
  EH->>EH: try_final (+771)
  CP->>EH: Finalize(60%) 或 FinalizeFast(80%)
  EH->>EH: check_and_handle_new_root -> set_root
```

### 14.4 ParentReady 判定

```mermaid
flowchart LR
  s["窗口首槽 s"] --> T[ParentReadyTracker]
  b["块 b: NotarizeFallback 或更强<br/>block_has_notar_fallback_or_stronger (L479)"] --> T
  k["中间槽全部 Skip 证书 (60%)"] --> T
  T --> R["ParentReady{slot, parent_block}"]
  R --> SW["LatestSwitchRequest.try_advance"]
  R --> PW["本机是下一窗 leader => ProduceWindow"]
```

### 14.5 入站 slot 上界

```mermaid
flowchart TD
  V[incoming vote slot] --> C1{slot <= max_admitted_vote_slot?<br/>L74}
  C1 -->|否| D[丢弃 + 可能 ban(pk, 10s)]
  C1 -->|是| C2{证书: cert_slot <= root_slot + NUM_SLOTS_FOR_VERIFY? L370}
  C2 -->|否| D
  C2 -->|是| OK[进入 ConsensusPool]
```

---

## 15. 测试证据

> 全部为静态阅读（`#[cfg(test)]` 模块内的用例名与断言），**未执行** `cargo nextest`。

### 15.1 crate 内单测（文件 : 行 → 用例）

`votor/src/event_handler.rs`（25 个，L1696 起）：
`test_received_block_event_and_parent_ready_event` 1696 … L2742 收尾；覆盖 `try_notar` 首槽 / 窗内槽、`try_skip_window`（含 `test_try_skip_window_starts_after_unaligned_genesis`）、pending block、hash mismatch 检查。

`votor/src/consensus_pool.rs`（33 个）：
`test_make_decision_*` 系列 11 个（L868 起）、`test_add_vote_creates_notar_cert` 1102、`test_safe_to_notar` 1588、`test_safe_to_skip` 1706、`test_get_certs_for_standstill` 1806、`test_genesis_certificate_at_root_seeds_parent_ready` 2008、`test_vote_message_signature_verification` 2048。

`votor/src/consensus_pool/slot_stake_counters.rs`：L168 / L288 / L327 三个。
`votor/src/consensus_pool/vote_pool.rs`：`test_vote_pools_partial_and_full_purge` 355、`test_purge_recycles_multiple_accumulators_from_one_pool` 387、`test_accumulators_freelist_respects_capacity` 423、`test_vote_pools_purge_across_ring_boundary` 442、`test_vote_pools_purge_boundaries` 466、`test_vote_pools_purge_unchanged_or_older_root` 489、`test_vote_pools_capacity_boundary` 511、`test_vote_pools_old_vote_rejected` 539。

`votor/src/vote_history.rs`（7 个）：`test_add_votes` 381、`test_initialize_genesis` 513、两个 panic 路径 538 / 550、`test_add_parent_ready` 587、`test_save_and_restore` 630。
`votor/src/vote_history_storage.rs`（6 个）：preallocation 30k 用例 243（断言 `MAX_NOTAR_FALLBACK_BLOCKS == 4`，L244）、file 264 / 294、null 343、corrupt 359 / 371。
`votor/src/voting_service.rs`（18 个）：`rate_limit_pps_for_slot_duration` 617、reward vote copies 系列 646-806、standstill refresh queue 系列 825-876。
`votor/src/peer_list_updater.rs`（8 个）：`unstaked` 373、`refresh_honors_provided_identity` 410、overrides 系列 460-606。
`votor/src/timer_manager.rs`：L124 / L176；`votor/src/timer_manager/timers.rs`：`MAX_TIMEOUT` 溢出保护 L488。

### 15.2 集群级用例（`local-cluster/tests/local_cluster.rs`）

| 用例 | 行 |
|---|---|
| `test_kill_heaviest_partition_alpenglow` | 1319 |
| `test_cluster_partition_1_1_1_alpenglow` | 1392 |
| `test_alpenglow_nodes_basic` | 1887 |
| `test_alpenglow_1` | 1949 |
| `test_alpenglow_4` | 1958 |
| `test_alpenglow_4_1_offline` | 1967 |
| `test_restart_node_alpenglow` | 1977 |
| `test_alpenglow_imbalanced_stakes_catchup` | 2025 |
| `test_alpenglow_basic_equivocation` | 2119 |

旧篇列出的 Tower 时代集群用例（如 `test_validator_saves_tower`）以及 `test_alpenglow_migration_*` 在当前 HEAD **不存在**。

### 15.3 待确认项（写作时未能逐行验证）

- `VotorConfig` 各字段的默认值与构造位置（字段清单已核）。
- `runtime/src/bank_forks_controller.rs` impl 块内部细节（trait 签名已核）。
- `votor-messages/src/wire.rs` 各 `VotePayloadToSign` 变体的字节布局（类型清单已核，逐字段序列化未展开）。

---

## 16. 从零重实现清单

按依赖顺序，每步都能独立验证：

1. **数据类型层**（对应 `votor-messages/`）：`Block{slot, block_id}`、`BlockId`、`Vote` 六变体及子结构、`VoteMessage{signature, rank, stake}`、`Certificate` 四型 + `CertificateType::threshold`（60/80/82）、`FinalizedSlot{Slow,Fast}`（Ord 偏好 Fast）、`NUM_SLOTS_FOR_REWARD = 8`、`Fraction`、wire V1 编解码（带 `ExpectedShredVersion`）。
2. **迁移相位机**：五相位枚举 + 15 个 `should_*` / `is_*` 门闩 + `wait_for_migration_or_exit`；genesis 阈值 82%，双 82% 直接 fatal。
3. **BLS 层**：从投票 keypair 用固定 seed `b"alpenglow"` 派生 BLS keypair；`VotePayloadToSign` 决定被签的字节；rank 由 epoch stakes 的 rank map 给出（不是 pubkey）。
4. **聚合与证书**：`AggregateAccumulator`（上限 `max_validators`、`try_build_base2_cert`）+ `VotePool` / `VotePools`（环形 purge）+ `AccumulatorsFreeList`；验证侧实现 base2 / base3 折叠与 `check_disjoint`。
5. **共识池**：`add_pool_msg` → 阈值判定 → 事件；`SlotStakeCounters`（40 / 20+60 / 40）→ `SafeToNotar` / `SafeToSkip`；`ParentReadyTracker`（`MAX_NOTAR_FALLBACK_BLOCKS = 4`）；`maybe_prune(root)`。
6. **事件环**：13 类事件 + `try_notar` / `try_final` / `try_skip_window` 三动作 + `should_ignore(root)`；线程退出必须带动整机退出（`ExitOnDrop`）。
7. **超时**：`DELTA 250ms` / `DELTA_TIMEOUT 400ms` / `DELTA_STANDSTILL 10s`；standstill 下 `1.05^n` 放大并 clamp 到 3600s。
8. **传输**：QUIC datagram + ALPN `alpenglow-v1`；全局握手速率 2000/s、burst 400、每 peer ≤2 入站、最多 8 endpoint、`MAX_INCOMING_DELAY` 200ms、空闲 5s、keep-alive 2s。
9. **入站准入**：`max_admitted_vote_slot(root, highest_parent_ready)`（+40 裕度）与证书 `root + NUM_SLOTS_FOR_VERIFY` 上界；违规 ban 10s。
10. **持久化**：`VoteHistory`（投过什么 / notarized / parent ready / root）+ `FileVoteHistoryStorage`（wincode 版本化）；重启后 `restore` 回放到 pool。
11. **衔接**：`BankForksController::enqueue_set_root(Block)`、`LatestSwitchRequest` 单格、`ProduceWindow → 出块`、`request_repair → 修复`。
12. **开关**：两个 feature gate（`alpenglow`、`alpenglow_fast_leader_handover`）+ CLI `--num-votor-endpoints` / `--votor-peer-overrides`。

**不要照搬的旧设计**（当前代码已否决）：lockout 栈、深度阈值投票、switch proof、tower 落盘签名信封、经 Gossip/vote 交易传票、用 HSFC 选投票 fork。

---

## 17. 阅读顺序建议

1. §快速摘要 → §2 术语表（先把 notarize / finalize / skip / fallback / ParentReady 分清楚）。
2. `votor/src/event.rs`（13 个事件 + `LatestSwitchRequest`）——全模块的词汇表。
3. `votor/src/common.rs`（阈值与 DELTA）+ `votor-messages/src/certificate.rs::threshold`（阈值总表）。
4. `votor/src/votor.rs`（`VotorConfig` 33 字段 → 看清全部输入输出通道）。
5. `votor/src/event_handler.rs`：`event_loop +14` → `handle_event +184` → `try_notar +680` / `try_final +771` / `try_skip_window +802`。
6. `votor/src/consensus_pool.rs` + `consensus_pool/vote_pool.rs` + `aggregate_accumulator.rs`（证书怎么来）。
7. `votor/src/voting_utils.rs` + `voting_service.rs`（票怎么出去）。
8. `bls-sigverify/src/bls_sigverifier.rs` + `bls-cert-verify/src/cert_verify.rs`（对端怎么验）。
9. `votor/src/root_utils.rs` + `runtime/src/bank_forks_controller.rs`（root 怎么落地）。
10. `votor-messages/src/migration.rs`（相位与门闩）——放在最后读，因为前面每个模块都能看到它的影子。
11. 交叉：[14-TVU重放修复与窗口.md](14-TVU重放修复与窗口.md)（`request_repair` 的另一端）、[15-PoH与出块.md](15-PoH与出块.md)（`ProduceWindow` 的另一端）。

---

## 源码索引

| 主题 | 文件（当前 HEAD 存在） |
|---|---|
| 共识引擎入口 / 装配 | `votor/src/votor.rs`（`VotorConfig` L122..177、`SharedContext` L166、`Votor::new` L186、`join` L322） |
| 事件定义 | `votor/src/event.rs`（`VotorEvent` L50、`SwitchBankEvent` L156、`LatestSwitchRequest` L194） |
| 事件环 | `votor/src/event_handler.rs`（`EventHandler` L87、`impl` L114..1051、`request_repair` L1054、`request_switch` L1065）；`event_handler/stats.rs` |
| 共识池 | `votor/src/consensus_pool.rs`（`add_pool_msg` L263、`highest_finalized_slot` L411、`block_has_notar_fallback_or_stronger` L479、`take_pending_safe_to_notar` L486、`add_to_pending_safe_to_notar` L491、`maybe_prune` L536、`maybe_report` L551、`do_report` L555、`get_certs_for_standstill` L559、`get_highest_finalization_certs` L582） |
| 票池 / 聚合 | `votor/src/consensus_pool/vote_pool.rs`（`VotePool` L28、`VotePools` L188、`AccumulatorsFreeList` L280）；`votor/src/aggregate_accumulator.rs`（L39 / L98） |
| ParentReady / 计数 | `votor/src/consensus_pool/parent_ready_tracker.rs`、`votor/src/consensus_pool/slot_stake_counters.rs` |
| 池服务线程 | `votor/src/consensus_pool_service.rs`（L168 线程、L311 standstill）；`consensus_pool_service/{staked_status.rs,stats.rs}` |
| 超时 | `votor/src/timer_manager.rs`、`votor/src/timer_manager/timers.rs`（`MAX_TIMEOUT` L14、`calculate_timeout_multiplier` L19） |
| 本机投票记忆 | `votor/src/vote_history.rs`（L49 / `impl` L91..329）、`votor/src/vote_history_storage.rs`（`trait` L125、`FileVoteHistoryStorage` L146） |
| 投票生成 / 发送 | `votor/src/voting_utils.rs`（L37 / L134 / L152 / L235 / L288 / L313 / L357）、`votor/src/voting_service.rs`（L36 / L59 / L71 / L96 / L156） |
| peer 列表 | `votor/src/peer_list_updater.rs`（L67-71 epoch 规则、L178 线程） |
| root / commitment / 指标 | `votor/src/root_utils.rs`（L30 / L37 / L102 / L203）、`votor/src/commitment.rs`（L7 / L15 / L21）、`votor/src/consensus_metrics.rs`（L115） |
| slot 时钟 | `votor/src/slot_clock.rs`（`AlpenglowSlotInfo` L13、`SharedAlpenglowSlotClock` L24） |
| 阈值常量 | `votor/src/common.rs`（L10 / L12-L17 / L20 / L25 / L28） |
| 数据类型 | `votor-messages/src/{vote.rs,certificate.rs,consensus_message.rs,migration.rs,finalized_slot.rs,reward_certificate.rs,fraction.rs,stake.rs,unverified_vote_message.rs,wire.rs}` |
| 传输 | `votor-transport/src/{lib.rs,transport.rs,endpoint.rs,server.rs,client.rs,error.rs,stats.rs}` |
| 验签 | `bls-sigverify/src/`（17 项，主文件 `bls_sigverifier.rs`）、`bls-cert-verify/src/{cert_verify.rs,lib.rs}` |
| core 侧衔接 | `core/src/tvu.rs`（L322..L547 装配）、`core/src/validator.rs`（L1518 / L1631-1656 / L1697 / L1968 / L3188）、`core/src/replay_stage.rs`（L401..L2211）、`core/src/commitment_service.rs` |
| core 侧残余共识 | `core/src/consensus.rs`（3 行）、`core/src/consensus/progress_map.rs`、`core/src/consensus/heaviest_subtree_fork_choice.rs`（仅 repair 用）、`core/src/consensus/tree_diff.rs` |
| feature / CLI | `feature-set/src/lib.rs`（L46 / L47 / L141 / L1365 / L1602 / L2586 / L2790）、`validator/src/commands/run/args.rs`（L563-569 / L572-580） |
| 集群测试 | `local-cluster/tests/local_cluster.rs`（L1319 / L1392 / L1887 / L1949 / L1958 / L1967 / L1977 / L2025 / L2119） |
