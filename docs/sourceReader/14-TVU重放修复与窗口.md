# 14. TVU 重放、修复与窗口

> 状态：已复核（HEAD 对齐）
> 生成日期：2026-08-15
> 基准提交：`cce236efca337cc2cc1590503a9ff66304c11878`（当前 HEAD）
> 复核日期：2026-12-17（对照 `adrian @ cce236efca337cc2cc1590503a9ff66304c11878` 重核）
> 上一版基准：`a949e797668070e5493bca693c5f1e9fced8b161`（区间 103 提交）
> 工作区：clean
> 源码范围：`core/src/tvu.rs`、`core/src/shred_fetch_stage.rs`、`core/src/window_service.rs`、`core/src/replay_stage.rs`、`core/src/replay_stage/`、`core/src/repair/**`、`core/src/completed_data_sets_service.rs`（旧 `core/src/cluster_slots_service.rs` 已移除）、`core/src/cost_update_service.rs`、`core/src/drop_bank_service.rs`；再传衔接 `turbine/src/retransmit_stage.rs`、`turbine/src/sigverify_shreds.rs`。装配入口还读了 `core/src/validator.rs` 中 `ServeRepairService` / `CompletedDataSetsService` / `Tvu::new` 的调用点。
> 生成方式：源码、测试、配置与部署资产静态分析
> 前置阅读：[01-架构总览.md](01-架构总览.md)、[05-核心业务流程与调用链.md](05-核心业务流程与调用链.md)
> 后续阅读：[16-共识Votor与Alpenglow.md](16-共识Votor与Alpenglow.md)、[18-Turbine广播.md](18-Turbine广播.md)、[19-Ledger与Blockstore.md](19-Ledger与Blockstore.md)

## 目录

- [快速摘要](#快速摘要)
- [1. 为什么这样设计（Why）](#1-为什么这样设计why)
- [2. 它是什么（What）](#2-它是什么what)
- [3. 代码如何实现（How）](#3-代码如何实现how)
  - [3.1 进程入口与装配顺序](#31-进程入口与装配顺序)
  - [3.2 `Tvu` 每个字段对应哪个 stage](#32-tvu-每个字段对应哪个-stage)
  - [3.3 Channel 常量与容量契约](#33-channel-常量与容量契约)
  - [3.4 Shred 主路径：Fetch → 验签 → Retransmit → Window → Blockstore → Replay](#34-shred-主路径fetch--验签--retransmit--window--blockstore--replay)
  - [3.5 Repair：谁请求、谁响应](#35-repair谁请求谁响应)
  - [3.6 ReplayStage：freeze Bank、通知 Votor / Tower](#36-replaystagefreeze-bank通知-votor--tower)
  - [3.7 辅助服务：CompletedDataSets / ClusterSlots / CostUpdate / DropBank](#37-辅助服务completeddatasets--clusterslots--costupdate--dropbank)
- [4. 关键调用关系表](#4-关键调用关系表)
- [5. 失败路径](#5-失败路径)
- [6. 测试证据](#6-测试证据)
- [7. 重新实现检查清单](#7-重新实现检查清单)
- [8. 源码阅读建议顺序](#8-源码阅读建议顺序)

---

## 快速摘要

### 架构总览（模块与依赖）

TVU（Transaction Validation Unit）是验证节点在**非领导者角色**下的数据面：把对端广播的 shred 变成可投票的冻结 `Bank`。它不是一个线程，而是 `Tvu` 持有的一组 stage 与服务。

依赖方向必须保持：

```text
Validator::new_with_exit
  → ServeRepairService（响应别人的 repair 请求；不属于 Tvu 字段）
  → CompletedDataSetsService（可选；不属于 Tvu 字段）
  → Tvu::new
       → ShredFetchStage          收 UDP shred / repair 响应
       → turbine::spawn_shred_sigverify  验签并拆成「再传」与「入库」两路
       → RetransmitStage          Turbine 树再传（见 18）
       → WindowService            入库 + 本地纠删恢复 + 发起 repair
            → RepairService       缺口 shred 请求 + AncestorHashes
            → BlockIdRepairService  Alpenglow 按 block_id 拉块
       → ReplayStage              从 Blockstore 重放、freeze、投票
            → VotingService / BLSVotingService / Votor
       → ClusterSlots / CostUpdate / DropBank / DuplicateShredListener
```

共享三件套仍是 `Arc<RwLock<BankForks>>`、`Arc<Blockstore>`、`Arc<ClusterInfo>`（见 [01](01-架构总览.md)）。Replay 冻结的 bank 会成为下一轮 TPU 的 parent；TPU 写入的 shred 也会被本机 Replay 看见。共识细节交给 [16](16-共识Votor与Alpenglow.md)；shred 编码与 Turbine 树交给 [18](18-Turbine广播.md)；RocksDB 列族与 `SlotMeta` 交给 [19](19-Ledger与Blockstore.md)。

**必须分清的两个 repair 角色：**

| 角色 | 代码实体 | 套接字 | 方向 |
|---|---|---|---|
| 请求方（本节点缺数据） | `RepairService` / `AncestorHashesService` / `BlockIdRepairService` | `TvuSockets.repair`、`ancestor_hashes_requests`、`block_id_repair` | 出向请求、入向响应 |
| 响应方（本节点有数据） | `ServeRepair` + `ServeRepairService` | `Node.sockets.serve_repair` | 入向请求、出向响应 |

`ServeRepairService` 由 `Validator` 持有，**不**在 `Tvu` 结构体里。`RepairService` 嵌在 `WindowService` 里。

### 核心调用序列（逐步逻辑）

代表性功能选的是：**一片对端 shred 如何变成冻结 Bank，并通知 Tower 或 Votor**。理由：这是 TVU 存在的全部意义，且把 Fetch、验签、再传、窗口、repair、replay 全部串起来。`local-cluster` 的 duplicate/repair 测试也是围绕这条路径写的。

1. `validator/src/commands/run/execute.rs:execute` → `core/src/validator.rs:Validator::new_with_exit` 打开 `Blockstore`，得到 `ledger_signal_receiver` / `update_parent_receiver`。
2. `Validator::new_with_exit` 先建 `ServeRepairService` 与可选的 `CompletedDataSetsService`，再调用 `Tvu::new`。
3. `ShredFetchStage::new` 在 TVU 套接字与 repair 套接字上 `streamer::receiver`，经 `modify_packets` 过滤后 `try_send` 到容量 `SHRED_FETCH_CHANNEL_SIZE` 的 `EvictingSender`。
4. `solana_turbine::sigverify_shreds::spawn_shred_sigverify` 验签、去重、作为再传者重签 Merkle root；Turbine shred 走 `retransmit_sender`（容量 `CHANNEL_SIZE_RETRANSMIT_INGRESS`），全部已验签 shred（含 repair）走无界 `verified_sender`。
5. `RetransmitStage::new` 按 Turbine 树把 shred 转给下游邻居；首次 shred 可向 Votor 发 `VotorEvent`（见 [18](18-Turbine广播.md)）。
6. `WindowService::start_window_insert_thread` 调 `Blockstore::insert_shreds_at_location_handle_duplicate`；完整 data set 经 `CompletedDataSetsSender` 通知 RPC/Geyser；纠删恢复出的 shred 再送回 `retransmit_sender`。
7. Blockstore 写完新 shred 后唤醒 `ledger_signal_receiver`。`ReplayStage` 主循环 `generate_new_bank_forks` → `process_active_banks` → `blockstore_processor::confirm_slot` → `Bank::freeze` / `freeze_and_verify_bank_hash`。
8. TowerBFT：`select_vote_and_reset_forks` → `handle_votable_bank` → `Tower::record_bank_vote` → `VotingService`。Alpenglow：`votor_event_sender.send(VotorEvent::Block)`，root 由 `BankForksController` 的 `SetRoot` 命令回灌 Replay。
9. 缺口由 `RepairService::generate_repairs_for_slot` 发现，经 `ServeRepair` 协议向对端请求；对端 `ServeRepair::handle_repair` 从 Blockstore 填包返回。重复块走 `check_duplicate_shred` → Replay 的 dump-then-repair；Alpenglow 走 `BlockIdRepairService`。

### 易错点与边界条件

- **Repair 套接字双向复用**：`TvuSockets.repair` 既发请求也收 shred 响应。`ShredFetchStage` 用 `PacketFlags::REPAIR` + nonce 校验；未登记的 nonce 直接 `discard`。
- **Repair shred 不再传**：`spawn_shred_sigverify` 把带 `BlockLocation` 的 repair 包从 retransmit 路径拆出去。把它们再广播会放大攻击面。
- **有界 channel 会丢**：`SHRED_FETCH_CHANNEL_SIZE`、`CHANNEL_SIZE_RETRANSMIT_INGRESS`、`MAX_ALPENGLOW_PACKET_NUM` 都是 `EvictingSender` / `bounded`。满了记 overflow 指标，不阻塞 Fetch。
- **`duplicate_slots` 通道容量 2048**：Gossip 侧承诺不超过 50%；Window 侧 `send` 会阻塞。Alpenglow 开启后 Replay 会排空该通道且不再驱动 Tower 重复状态机。
- **缺 shred 不是立即 repair**：`RepairEligibility` 要求对应 FEC 被观察到至少 `FEC_REPAIR_DELAY`（250ms）。空 slot 的 `HighestShred` 立即允许，以便修孤儿父槽。
- **Duplicate 与 dead 不是同一件事**：duplicate 是同一 slot 出现两份冲突 shred；dead 是重放失败（tick/entry/hash 对不上）。Duplicate 可能 dump 后修正确版本；hard-dead 写入 Blockstore，soft-dead 只记在 `ProgressMap`，等 `UpdateParent` 决定能否复活。
- **本节点当过 leader 的 slot 禁止 dump**：`dump_then_repair_correct_slots` 发现自己是该 slot leader 会 `panic`，因为那意味着自己在出重复块或 runtime hash 与集群不一致。
- **`ServeRepair` 有 ping/pong 与 12MB/s token bucket**：未通过 ping 挑战或超带宽会丢请求。白名单节点优先。
- **Alpenglow 关掉 AncestorHashes**：`AncestorHashesService::new` 在 `is_alpenglow_enabled()` 时返回 `None`；`ClusterSlotsService` 在完整 Alpenglow epoch 自行退出。
- 本任务**未运行**测试；行为以源码与测试断言交叉验证，运行结果待确认。

---

## 1. 为什么这样设计（Why）

验证节点必须在别人当 leader 时，把网络上的纠删分片还原成与集群一致的账本状态，然后投票。三个约束决定了 TVU 的拆分：

1. **输入不可信。** Turbine shred 和 repair 响应都可能伪造、重放、来自错误 slot。所以验签是独立 stage（`spawn_shred_sigverify`），窗口入库前必须丢掉坏包。见 [01](01-架构总览.md) 对「输入不可信」的说明。
2. **数据面与共识面时钟不同。** 收包必须尽量不阻塞；投票、freeze、root 可以等一个 slot。因此 Fetch / Retransmit / Window 用短超时循环和有界队列，Replay 用 `ledger_signal` + 100ms `select!` 唤醒。
3. **缺口不可避免。** UDP 丢包、加入集群过晚、对端恶意只发部分 shred，都会让 `SlotMeta.consumed < received`。系统不能停等，必须并行：一边重放已完整的前缀，一边按权重向持有该 slot 的节点要缺失 shred。

把「收包」「再传」「入库」「修缺口」「重放」「投票」做成独立线程，是为了：

- 让 Turbine 再传不排队等 RocksDB 写入（验签后立即 `try_send` 到 Retransmit）。
- 让 repair 客户端（缺数据）和 repair 服务端（给别人数据）用不同套接字、不同背压，避免自己的请求把服务端口打满。
- 让 Bank 的 `drop` 离开 Replay 锁（`DropBankService`），避免 unified scheduler 在 `BankForks` 写锁里阻塞。

TowerBFT 与 PoH service 已由 `ccd378c073 "poh: remove PoH service/controller (Alpenglow block production)"` 从出块路径删除（`poh/src/poh_service.rs`、`core/src/poh_service.rs`、`core/src/consensus/{fork_choice.rs,tower.rs}` 均已不存在；`core/src/consensus/` 现只剩 `heaviest_subtree_fork_choice.rs`、`progress_map.rs`、`tree_diff.rs`；`grep -nE "Tower|tower" core/src/validator.rs` 零命中）。出块现由 `core/src/block_creation_loop.rs` + `validator/src/commands/run/execute.rs` 承担。当前 TVU 的投票路径只剩 Votor 一条：`replay_stage` 只把 freeze 结果与 switch 决策喂给 `agave_votor`（`VotingService` / `voting_service` 是 Votor 的投票出口），不再有 Tower 分支。历史上的 `VotingService + Tower` / `MigrationStatus` 分叉总闸描述已废弃，细节见 [16](16-共识Votor与Alpenglow.md)。

---

## 2. 它是什么（What）

### 2.1 名词

| 名词 | 本仓库含义 |
|---|---|
| shred | entry 纠删编码后的网络/存储单元。一片通常不够还原整个 block。 |
| FEC set | 一组 data shred + coding shred，可用 Reed-Solomon 互恢复。`DATA_SHREDS_PER_FEC_BLOCK` 是 data 片数。 |
| window | 历史上对「正在收集的 shred 窗口」的称呼。今天的 `WindowService` 负责把已验签 shred 写入 Blockstore，并驱动 repair。 |
| repair | 发现 `SlotMeta` 缺口后，向对端请求特定 shred / 祖先哈希 / block_id 元数据。 |
| replay | 从 Blockstore 读 entry，在 parent `Bank` 上执行，得到本 slot 的 `Bank`。 |
| freeze | `Bank` 执行完本 slot 后变为只读并计算 hash。之后才能被投票引用。 |
| duplicate slot | 同一 slot 出现两份冲突 shred（index 冲突、erasure 冲突、merkle root 冲突、或 `Exists`）。 |
| dead slot | 重放失败，该版本不能成为合法 fork。hard-dead 写入 Blockstore；soft-dead 仅内存标记。 |
| orphan | 收到了某 slot 的 shred，但父槽在本地不完整/不存在。 |
| block_id | Alpenglow 下最后一片 data shred 的 Merkle root（double merkle）。用来指名「我要的是哪一版块」。 |
| `BlockLocation::Original` / `Alternate` | Blockstore 里同一 slot 的主版本 vs 按 `block_id` 存放的交替版本。 |

### 2.2 模块边界

| 文件 | 公开类型 | 职责 |
|---|---|---|
| `core/src/tvu.rs` | `Tvu`、`TvuSockets`、`TvuConfig`、`AlpenglowInitializationState` | 装配与 join |
| `core/src/shred_fetch_stage.rs` | `ShredFetchStage`、`SHRED_FETCH_CHANNEL_SIZE` | UDP 收包、repair nonce、slot 窗口过滤 |
| `turbine/src/sigverify_shreds.rs` | `spawn_shred_sigverify` | shred 验签、去重、再传者重签 |
| `turbine/src/retransmit_stage.rs` | `RetransmitStage` | 按 Turbine 树再传 |
| `core/src/window_service.rs` | `WindowService`、`WindowServiceChannels`、`check_duplicate_shred` | 入库、duplicate 检测、挂 repair |
| `core/src/repair/repair_service.rs` | `RepairService`、`RepairInfo`、`RepairEligibility` | 生成并发送缺口 shred 请求 |
| `core/src/repair/serve_repair.rs` | `ServeRepair`、`RepairProtocol`、`ShredRepairType` | 协议编解码；既给请求方组包，也给响应方处理请求 |
| `core/src/repair/serve_repair_service.rs` | `ServeRepairService` | 监听 `serve_repair` 套接字并回复 |
| 旧 `core/src/repair/ancestor_hashes_service.rs`（已移除） | ~~`AncestorHashesService`、`AncestorHashesReplayUpdate`~~ | Tower 祖先哈希采样路径已删除；现状见 §6.1 |
| `core/src/repair/block_id_repair_service.rs` | `BlockIdRepairService` | Alpenglow：按 `RepairEvent::FetchBlock` 拉交替块 |
| 旧 `core/src/repair/cluster_slot_state_verifier.rs`（已移除） | ~~`check_slot_agrees_with_cluster`、`DuplicateSlotsToRepair`~~ | duplicate/dead/confirmed 状态机已随 Alpenglow votor 改版删除 |
| `core/src/replay_stage.rs` | `ReplayStage`、`ReplayStageConfig`、`ReplaySenders`/`Receivers` | 重放主循环 |
| `core/src/replay_stage/dead_slots.rs` | `mark_replay_dead_slot` | hard/soft dead 分类 |
| `core/src/replay_stage/update_parent.rs` | `child_bank_replay_start`、`handle_update_parent_interrupts` | 快速 leader 交接的 parent 切换 |
| `core/src/completed_data_sets_service.rs` | `CompletedDataSetsService` | 完整 data set → RPC signatureSubscribe / Geyser deshred |
| 旧 `core/src/cluster_slots_service.rs`（已移除） | ~~`ClusterSlotsService`~~ | 推 `EpochSlots` 到 Gossip 的服务已删除（Gossip 侧 `push_epoch_slots` 已移除） |
| `core/src/cost_update_service.rs` | `CostUpdateService` | freeze 后异步报 `CostTracker` |
| `core/src/drop_bank_service.rs` | `DropBankService` | 在 Replay 锁外 drop 被 root 淘汰的 bank |

### 2.3 套接字

`TvuSockets`（`tvu.rs`）只包含 **TVU 数据面** 套接字：

| 字段 | 用途 |
|---|---|
| `fetch: Vec<UdpSocket>` | 收 Turbine shred（`node.sockets.tvu`） |
| `repair: UdpSocket` | 发 shred repair 请求 + 收 shred 响应 |
| `retransmit: Vec<UdpSocket>` | 再传 shred |
| `ancestor_hashes_requests` | 收祖先哈希响应 |
| `block_id_repair` | 收 block_id 元数据响应；shred 请求仍走 `repair` |

`Node.sockets.serve_repair` 给 `ServeRepairService`，在 `Validator` 里创建，不进 `TvuSockets`。

### 2.4 协议类型（请求/响应契约）

`RepairProtocol`（`serve_repair.rs`）是线上消息。现行变体：

| 变体 | 谁发出 | 期望响应 |
|---|---|---|
| `WindowIndex { slot, shred_index }` | `RepairService` | 该 index 的 data shred 载荷 + nonce |
| `HighestWindowIndex { slot, shred_index }` | `RepairService` | `meta.received - 1` 且 index ≥ 请求值 |
| `Orphan { slot }` | `RepairService` | 最多 `MAX_ORPHAN_REPAIR_RESPONSES`（11）片父链 shred |
| `AncestorHashes { slot }` | `AncestorHashesService` | `AncestorHashesResponse::Hashes` 或 `Ping` |
| `ParentAndFecSetCount { slot, block_id }` | `BlockIdRepairService` | `BlockIdRepairResponse::ParentFecSetCount` |
| `FecSetRoot { slot, block_id, fec_set_index }` | `BlockIdRepairService` | `BlockIdRepairResponse::FecSetRoot` |
| `WindowIndexForBlockId { slot, shred_index, block_id }` | `BlockIdRepairService` | 指定 block_id 的 shred |
| `Pong` | 任一客户端 | 无；回应服务端 ping 挑战 |

`ShredRepairType` 是**本地**请求意图，由 `ServeRepair` 编成 `RepairProtocol`：

- `Shred(slot, index)` → `WindowIndex`
- `HighestShred(slot, index)` → `HighestWindowIndex`
- `Orphan(slot)` → `Orphan`
- `ShredForBlockId { slot, index, fec_set_merkle_root, block_id }` → `WindowIndexForBlockId`

Legacy 变体仍在枚举里，但 `verify_signed_packet` 会当成 `Unsigned` 拒绝。推断：保留是为了 frozen-abi / 旧包解码，发送路径已不再使用。

每条请求带 `RepairRequestHeader { signature, sender, recipient, timestamp, nonce }`。时间窗 `SIGNED_REPAIR_TIME_WINDOW = 10min`。nonce 记入 `OutstandingRequests`，响应必须带回同一 nonce，否则 `ShredFetchStage::verify_repair_nonce` 丢包。

---

## 3. 代码如何实现（How）

### 3.1 进程入口与装配顺序

真实入口不是 `Tvu::new`，而是验证节点启动：

1. `validator/src/main.rs:main` → `commands/run/execute.rs:execute`
2. `core/src/validator.rs:Validator::new_with_exit` 加载账本，得到 `bank_forks`、`blockstore`、`ledger_signal_receiver`、`update_parent_receiver`
3. 断言 `blockstore.get_new_shred_signals_len() == 1`：TVU 的新 shred 信号与 clear-bank 信号必须是同一路（见 [02-运行入口与生命周期.md](02-运行入口与生命周期.md)）
4. 若 `rpc_config.full_api` 或存在 deshred notifier，创建 `CompletedDataSetsService`（channel 容量 `MAX_COMPLETED_DATA_SETS_IN_CHANNEL = 100_000`）
5. `config.repair_handler_type.create_serve_repair(...)` 得到 `ServeRepair`；默认 `RepairHandlerType::Standard` → `StandardRepairHandler`。测试可用 `Malicious` 注入坏响应。
6. `ServeRepairService::new(serve_repair, node.sockets.serve_repair, ...)`
7. `Tvu::new(...)`（TVU 在 TPU 之前，原因见 [02](02-运行入口与生命周期.md) §8.4）

`Tvu::new` 内部再按「共识传输 → Fetch → 验签 → Retransmit → Window/Repair → Replay/投票」顺序拉起线程。失败返回 `Result<Self, String>`；当前唯一显式 `Err` 是 Alpenglow QUIC endpoint 启动失败。其余多为 `unwrap`/`expect`（推断：套接字与线程创建失败视为进程不可恢复）。

关闭：`Tvu::join` 先 `votor_transport_endpoint.stop()`，再按 Retransmit → Window → Fetch → shred_sigverify → BlockstoreCleanup → Replay → CostUpdate → Voting → DropBank → Votor transport → PeerList → bls_sigverifier → Votor → Commitment 的顺序 join。注释强调 `votor_transport_endpoint` 必须在 `bls_sigverifier`（历史名 `bls_voting_service`）之前 stop，`peer_list_service` 必须在 endpoint join 之后。`tvu.rs` 还另有一个 tokio runtime（`votor_transport_runtime`），join 到 endpoint 后 `shutdown_background`。这里已没有 ClusterSlots、BLSVoting、WarmQuic、DuplicateShredListener 服务。

### 3.2 `Tvu` 每个字段对应哪个 stage

`Tvu` 结构体字段与 `Tvu::new` 创建点一一对应：

| `Tvu` 字段 | 创建符号 | 线程名（代表性） | 输入 | 输出 / 副作用 |
|---|---|---|---|---|
| `fetch_stage: ShredFetchStage` | `ShredFetchStage::new` | `solRcvrShred*`、`solTvuPktMod`、`solRcvrShredRep`、`solTvuRepPktMod` | TVU UDP + repair UDP | `fetch_sender`（`SHRED_FETCH_CHANNEL_SIZE`） |
| `shred_sigverify: JoinHandle<()>` | `spawn_shred_sigverify` | `solShredVerifr` + rayon `solSvrfyShred*` | `fetch_receiver` | `retransmit_sender` + 无界 `verified_sender` |
| `retransmit_stage: RetransmitStage` | `RetransmitStage::new` | `solRetransmittr` + `solRetransmit*` | `retransmit_receiver` | UDP/XDP 再传；可选 `VotorEvent` |
| `window_service: WindowService` | `WindowService::new` | `solWinInsert`、`solWinRecover`，内嵌 repair | `verified_receiver` | Blockstore；duplicate 检测；completed data sets |
| `replay_stage` | `ReplayStage::new` | `solReplayStage` + `solReplayFork*` | `ledger_signal` 等 | freeze、投票、root、Votor 事件 |
| `blockstore_cleanup_service` | `BlockstoreCleanupService::new` | ledger crate | `TvuConfig.blockstore_cleanup_strategy` | 按策略清旧 slot |
| `cost_update_service` | `CostUpdateService::new` | `solCostUpdtSvc` | `CostUpdate::FrozenBank` | `CostTracker::report_stats` |
| `voting_service` | `VotingService::new` | （见 16） | `VoteOp` | Votor 的 Gossip/TPU 投票出口 |
| `peer_list_service` | `PeerListService::new` | （votor） | Gossip + stake | `watch::channel<PeerList>` |
| `drop_bank_service` | `DropBankService::new` | `solDropBankSrvc` | `Vec<BankWithScheduler>` | 无锁 drop |
| `bls_sigverifier` | `bls_sigverifier::spawn_service` | （bls crate） | Votor QUIC ingress + blockstore cert | `consensus_message_sender` |
| `votor` | `Votor::new` | （见 16） | `VotorConfig` | 证书、`RepairEvent`、`SetRoot` |
| `commitment_service` | `AggregateCommitmentService::new` | （commitment） | lockouts / votor commitment | `BlockCommitmentCache` |
| `votor_transport_endpoint` | `QuicDatagramEndpoint::spawn` | tokio `solVotorQuicRt` | votor UDP | QUIC datagram |
| `votor_transport_runtime` | 无当前 runtime 时自建 | 同上 | — | `join` 时 `shutdown_background` |

`WindowService` 内部还拥有（不直接暴露为 `Tvu` 字段）：

| 内部字段 | 创建 | 说明 |
|---|---|---|
| `t_insert` | `start_window_insert_thread` | 入库主循环（线程 `solWinInsert`） |
| `t_recovery` | `start_window_recovery_thread` | `run_recovery`：窗口恢复 / 完整性 / duplicate 检测（线程 `solWinRecover`） |
| `repair_service: RepairService` | `RepairService::new` | 线程 `solRepairSvc`；通用缺口 repair |
| `block_id_repair_service` | `BlockIdRepairService::new` | Alpenglow 按 `block_id` 拉交替块 |

> 旧的 `t_check_duplicate` / `start_check_duplicate_thread` / `run_check_duplicate` 字段已不存在；duplicate 检测改由 `run_recovery` 承担，不再单开 `solWinCheckDup` 线程。`AncestorHashesService` 也不再是 WindowService 内部字段。

`ReplaySenders` / `ReplayReceivers` 不是独立线程，而是 Replay 与邻居的管道清单，见 §3.6。

### 3.3 Channel 常量与容量契约

这些数字是背压契约，重实现时不要随便改数量级。

| 常量 | 值 | 定义位置 | 用途 | 满了怎么办 |
|---|---|---|---|---|
| `SHRED_FETCH_CHANNEL_SIZE` | `1024 * 64` = 65536 **batch** | `shred_fetch_stage.rs` | Fetch → 验签；modifier 内部再各用一份同容量 channel | `EvictingSender::try_send` 失败记 `overflow_shreds` |
| `CHANNEL_SIZE_RETRANSMIT_INGRESS` | `16 * 1024` **batch** | `tvu.rs` | 验签 / 窗口恢复 → Retransmit | `try_send` Full 记 `num_retransmit_stage_overflow_shreds` |
| `PACKETS_PER_BATCH` | 64 | `perf/src/packet.rs` | 注释按「16k batch × 64 pkt ≈ 1GB 最坏内存」估算 | — |
| `MAX_ALPENGLOW_PACKET_NUM` | `10_000` | `tvu.rs` | Votor QUIC ingress、consensus message、own votes、footer certs | `bounded` / `EvictingSender` |
| `MAX_BLS_MESSAGES_TO_SEND` | 1000 | `tvu.rs` | Replay → `BLSVotingService` | `bounded`，站立刷新时故意放大 |
| `MAX_CERTIFICATES_FROM_BLOCKSTORE` | 1024 | `tvu.rs` | Blockstore 恢复的证书等 BLS 验签 | `bounded` |
| `MAX_IN_FLIGHT_CONSENSUS_EVENTS` | votor-messages crate | 共识 metrics | `bounded` |
| duplicate slots | 2048 | `tvu.rs` `bounded(2048)` | Window/Gossip → Replay | Window `send` 阻塞；Gossip 自称不超过 50% |
| `repair_event` | 100 | `tvu.rs` `bounded(100)` | Votor → `BlockIdRepairService` | 注释：堆积表示 Votor 有严重问题 |
| `MAX_COMPLETED_SLOTS_IN_CHANNEL` | 100_000 | `ledger/src/blockstore.rs` | Blockstore → BlockIdRepair 完成 slot | `bounded` |
| `MAX_COMPLETED_DATA_SETS_IN_CHANNEL` | 100_000 | `validator.rs` | Window → CompletedDataSets | `bounded`；`run_insert` 用 `try_send`，失败变 `Error::TrySend` |
| `REQUEST_CHANNEL_SIZE` / `RESPONSE_CHANNEL_SIZE` | 4096 | `serve_repair_service.rs` | ServeRepair 请求/响应 | 注释称相对实际需求过配 |
| BlockIdRepair 响应 channel | `SHRED_FETCH_CHANNEL_SIZE / DATA_SHREDS_PER_FEC_BLOCK` | `block_id_repair_service.rs` | 约每 FEC 一条元数据 | 有界 |
| `REPAIR_MS` | 1ms | `repair_service.rs` | repair 主循环 sleep | — |
| `REPAIR_REQUEST_TIMEOUT_MS` | 150 | `repair_service.rs` | 本地 outstanding map 超时后可重发 | 与 nonce 60s 过期是两套时钟 |
| `DEFAULT_REQUEST_EXPIRATION_MS` | 60_000 | `outstanding_requests.rs` | nonce 在 `OutstandingRequests` 中的寿命 | 过期响应当无效 |
| `FEC_REPAIR_DELAY` | 250ms | `repair_service.rs` | 观察到 FEC 后才允许 missing-shred / highest-shred repair | 空 slot 立即允许 highest |
| `MAX_REPAIR_LENGTH` | 512 | `repair_service.rs` | 每轮最多生成多少条 shred repair | — |
| `MAX_ORPHANS` | 5 | 同上 | 每轮孤儿槽上限 | — |
| `MAX_UNKNOWN_LAST_INDEX_REPAIRS` | 10 | 同上 | 未知 last_index 的探测 | 故意绕过 `RepairEligibility` |
| `MAX_CLOSEST_COMPLETION_REPAIRS` | 100 | 同上 | 最接近完成的 slot | — |
| `MAX_ORPHAN_REPAIR_RESPONSES` | 11 | `serve_repair.rs` | 一次 Orphan 回复几片 | — |
| `MAX_ANCESTOR_RESPONSES` | 30 | `serve_repair.rs` | 祖先哈希列表长度（由包大小算出） | 测试 `const_assert_eq` |
| `MAX_ANCESTOR_HASHES_SLOT_REQUESTS_PER_SECOND` | 2 | 旧 `ancestor_hashes_service.rs`（已移除） | 祖先采样速率上限（历史采样服务已重构） | — |
| `ServeRepair` token bucket | 12_000_000 B/s | `ServeRepair::listen` | 出站 repair 响应带宽 | 超限丢请求 |
| `SIGVERIFY_SHRED_BATCH_SIZE` | 1024 | `sigverify_shreds.rs` | 验签一次最多攒多少 packet batch | — |
| `SIGVERIFY_LRU_CACHE_CAPACITY` | `1 << 18` | 同上 | 已验签 shred 缓存 | — |
| `RETRANSMIT_BATCH_SIZE` | 4096 | `retransmit_stage.rs` | 再传一次从 channel 抽多少 batch | — |
| `MAX_PENDING_REPAIR_EVENTS` | 10_000 | `block_id_repair_service.rs` | 未完成的 `FetchBlock` 队列；超额只留最低 slot | — |
| `MAX_ALTERNATE_BLOCKS_PER_SLOT` | 6 | 同上 | 同一 slot 最多修几个交替 block_id | 超出丢事件 |
| `MAX_REPAIR_REQUESTS_PER_ITERATION` | 200 | 同上 | BlockIdRepair 每轮发送上限 | — |
| `IDLE_TICK` | 10ms | 同上 | `select!` 空闲唤醒，用于 `2 * DELTA` TTL 重排队 | — |
| Replay `select!` 默认超时 | 100ms | `replay_stage.rs` | 无新 shred 时轮询 | 刚完成 bank 则不等待 |
| `MAX_REPAIR_RETRY_LOOP_ATTEMPTS` | 10 | `replay_stage.rs` | dump-then-repair 同一 slot 次数 | 超过 `panic` |
| `DUPLICATE_THRESHOLD` | `1 - 0.38 - 0.1 = 0.52` | `replay_stage.rs` | duplicate confirmed 的权益门槛 | 与 [16](16-共识Votor与Alpenglow.md) 的 switch threshold 配套 |

`votor-transport` 的 ingress 容量注释写明镜像 `MAX_ALPENGLOW_PACKET_NUM`。改 TVU 常量时要一起看。

### 3.4 Shred 主路径：Fetch → 验签 → Retransmit → Window → Blockstore → Replay

```mermaid
sequenceDiagram
    participant Peer as 对端 Turbine / Repair
    participant Fetch as "ShredFetchStage::modify_packets"
    participant Sig as "spawn_shred_sigverify"
    participant Retx as "RetransmitStage::retransmit"
    participant Win as "WindowService::run_insert"
    participant BS as "Blockstore::insert_shreds_at_location_handle_duplicate"
    participant Replay as "ReplayStage 主循环"
    participant Forks as BankForks
    participant Cons as "Tower / Votor"

    Peer->>Fetch: UDP shred 或 repair 响应
    Fetch->>Fetch: ShredFilterContext 丢过远 slot
    alt repair 包
        Fetch->>Fetch: ServeRepair::handle_repair_response_pings
        Fetch->>Fetch: verify_repair_nonce
    end
    Fetch->>Sig: EvictingSender SHRED_FETCH_CHANNEL_SIZE
    Sig->>Sig: Deduper + verify_packets + 再传者重签
    Sig->>Retx: 非 repair payload
    Sig->>Win: 全部已验签 (is_repaired, BlockLocation)
    Retx->>Peer: Turbine 树下游
    Win->>BS: insert；可能 Reed-Solomon 恢复
    BS-->>Win: PossibleDuplicateShred / CompletedDataSetInfo
    Win->>Retx: 恢复出的 shred try_send
    BS->>Replay: ledger_signal_receiver
    Replay->>Replay: generate_new_bank_forks
    Replay->>Replay: confirm_slot
    Replay->>Forks: Bank::freeze
    Replay->>Cons: Tower 投票或 VotorEvent::Block
```

逐步对应真实符号：

**步骤 A — 收包。** `ShredFetchStage::new` 调两次 `packet_modifier`：

1. Turbine：`sockets`（TVU）、`PacketFlags::empty()`、无 `RepairContext`。
2. Repair：`vec![repair_socket]`、`PacketFlags::REPAIR`、带 `RepairContext { repair_socket, cluster_info, outstanding_repair_requests }`。

两次 modifier 的 `streamer::receiver` 都把包打进各自的 `SHRED_FETCH_CHANNEL_SIZE` 内部 channel，再由 `solTvuPktMod` / `solTvuRepPktMod` 调用 `modify_packets`，最终汇入 **同一个** `fetch_sender`。

`modify_packets` 对每个未 discard 的包：

1. 若有 `RepairContext`：`ServeRepair::handle_repair_response_pings` 处理 ping；然后 `verify_repair_nonce` 用 `shred::layout::get_shred_and_repair_nonce` 取出 nonce，`OutstandingShredRepairs::register_response` 对不上就 discard。
2. `ShredFilterContext::should_discard_packet`：过远未来、错误 `shred_version`、Turbine 模式不匹配等（过滤细节见 [18](18-Turbine广播.md) / ledger shred filter）。
3. `sendr.try_send(packet_batch)`；Full 时累加 `overflow_shreds`。

`shred_fetch_stage.rs` **没有** `#[cfg(test)]` 模块。nonce 路径由 `repair_response.rs:test_sigverify_shred_cpu_repair` 和 Window/Repair 测试间接覆盖。覆盖缺口：Fetch 过滤与 overflow 没有单独单测。

**步骤 B — 验签。** `Tvu::new` 把 `outstanding_repair_requests.fetch_metadata_for_nonce` 闭包交给 `spawn_shred_sigverify`，用来给 repair shred 恢复 `BlockLocation`。

`run_shred_sigverify`：

1. `recv_timeout(1s)` 再 `try_iter` 攒到 `SIGVERIFY_SHRED_BATCH_SIZE`。
2. Deduper 对 **非 repair** 包按 shred 字节去重；repair 包仍喂给 deduper 以挡住随后从 Turbine 来的同一片，但自身不因 false positive 被丢。
3. `verify_packets`：用 `LeaderScheduleCache` 找该 slot 的 leader 公钥验签，命中 LRU。
4. `maybe_verify_and_resign_packet`：校验上游再传者签名，并用本节点 keypair 重签 Merkle root，供下游 Retransmit 树使用。
5. `partition_map`：有 `BlockLocation` 的是 repair → `is_repaired=true`，**不**进 retransmit；其余 clone payload 到 `retransmit_sender`，再以 `is_repaired=false, BlockLocation::Original` 与 repair 一起 `verified_sender.send`。

`verified_sender` 是 **unbounded**。Window 若跟不上，内存会涨。推断：设计假设入库比 UDP 收包慢的时间有限，用无界避免在验签线程阻塞再传。

**步骤 C — 再传。** `RetransmitStage::new` 收 `retransmit_receiver`。`retransmit` 先 `try_recv`，空则投机预计算 Turbine 地址缓存，再 `recv` 阻塞。一次最多 `RETRANSMIT_BATCH_SIZE` 个 batch。按 `ClusterNodesCache<RetransmitStage>` 选邻居，UDP 或 `turbine_xdp_sender` 发出。窗口纠删恢复的 shred 也走同一 `retransmit_sender`（`ShredRecoveryContext::try_retransmit_shreds`），不再验签——它们由已验签 shred 恢复。详见 [18](18-Turbine广播.md)。

**步骤 D — 窗口入库。** `run_insert`：

1. `recv_timeout(200ms)` + `try_iter` 拉已验签 `(Payload, is_repaired, BlockLocation)`。
2. rayon 池（`get_thread_count().min(8)`，`use_current_thread`）把 payload 反序列化为 `Shred`。
3. `blockstore.insert_shreds_at_location_handle_duplicate(..., is_trusted=false, handle_duplicate, ...)`。`is_trusted=false` 表示仍要校验 shred 结构。`BlockLocation::Alternate` 写入交替列族（见 [19](19-Ledger与Blockstore.md)）。
4. 完整 data set `try_send` 给 `CompletedDataSetsService`。
5. `handle_duplicate` 把 `PossibleDuplicateShred` 发到 `solWinCheckDup`。

`check_duplicate_shred` 分类：

| `PossibleDuplicateShred` | 行为 |
|---|---|
| `LastIndexConflict` / `ErasureConflict` / `MerkleRootConflict` | 直接得到两份冲突 payload |
| `Exists` | 等本批写完后 `is_shred_duplicate`；是则 `store_duplicate_slot` |
| `FixedFECChainedMerkleRootConflict` | 完整 Alpenglow epoch（`no_verify_chained_merkle_root`）忽略；否则 `set_dead_slot` |

`run_check_duplicate` 在 `should_respond_to_ancestor_hashes_requests` 时 `cluster_info.push_duplicate_shred`（混合迁移期仍要帮卡住的 Tower 节点）；`!is_alpenglow_enabled()` 时 `duplicate_slots_sender.send(slot)` 给 Replay。Alpenglow 下证明仍入库用于 slashing，但不再驱动 Tower 状态机。

**步骤 E — 唤醒 Replay。** Blockstore 插入新 shred 后向 `ledger_signal_receiver` 发信号（创建于 `Blockstore::open_with_signal`）。Replay 若本轮没有刚完成的 bank，则 `select!` 等待该信号、`BankForksCommand`、set-root 信号或 100ms 超时。

**步骤 F — 生成 fork 并重放。** 见 §3.6。

### 3.5 Repair：谁请求、谁响应

```mermaid
flowchart TB
    subgraph 本节点请求面
        RS["RepairService::run<br/>solRepairSvc"]
        AH["AncestorHashesService"]
        BI["BlockIdRepairService"]
        Fetch["ShredFetchStage repair 接收"]
    end
    subgraph 本节点响应面
        SRS["ServeRepairService"]
        Listen["ServeRepair::listen<br/>solRepairListen"]
        Handler["RepairHandler::run_window_request 等"]
    end
    subgraph 对端
        PeerReq["对端 RepairService / Ancestor / BlockId"]
        PeerSrv["对端 ServeRepair"]
    end
    BS[(Blockstore)]
    Replay["ReplayStage"]
    Votor["Votor RepairEvent"]

    Replay -->|"AncestorHashesReplayUpdate"| AH
    Replay -->|"dumped_slots"| RS
    Votor -->|"FetchBlock"| BI
    RS -->|"RepairProtocol Window/Highest/Orphan"| PeerSrv
    AH -->|"RepairProtocol::AncestorHashes"| PeerSrv
    BI -->|"ParentAndFecSetCount / FecSetRoot / WindowIndexForBlockId"| PeerSrv
    PeerSrv -->|"shred + nonce"| Fetch
    PeerSrv -->|"AncestorHashesResponse"| AH
    PeerSrv -->|"BlockIdRepairResponse"| BI
    PeerReq -->|"RepairProtocol"| SRS
    SRS --> Listen --> Handler --> BS
    Handler -->|"shred 响应"| PeerReq
    RS --> BS
    BI --> BS
```

#### 3.5.1 `RepairService`（请求 shred）

谁创建：`WindowService::new` → `RepairService::new`。

主循环 `RepairService::run` 每 `REPAIR_MS`：

1. `update_weighting_heuristic`：`RepairWeight::set_root`；消费 `dumped_slots_receiver`（Replay dump 后把该子树从权重图拆出以便按正确祖先重修）；消费 `verified_voter_slots_receiver` 把投票人加进权重。
2. `identify_repairs` → `RepairWeight::get_best_weighted_repairs`：孤儿、加权遍历缺口、未知 last_index、接近完成的 slot。单槽逻辑在 `generate_repairs_for_slot`：
   - `slot_meta.is_full()` → 空
   - `consumed == received` 且 last_index 未知 → 若 `is_highest_shred_eligible` 则 `HighestShred(slot, received)`
   - 否则 `blockstore.find_missing_data_indexes`，经 `is_missing_shred_eligible` 过滤后 `Shred(slot, i)`
3. `handle_popular_pruned_forks`：权重显示某已剪枝叉聚集了足够权益 → `popular_pruned_forks_sender` → Replay → 可能触发祖先哈希。
4. `build_and_send_repair_batch`：`ServeRepair` 选 peer（`ClusterSlots` + 可选 `repair_validators` 白名单），写入 `OutstandingShredRepairs` nonce，UDP 或 `repair_xdp_sender` 发出。

Peer 选择缓存 `REPAIR_PEERS_CACHE_CAPACITY = 128`、TTL 10s。Admin RPC 也可针对单片 shred 采样最多 `NUM_PEERS_TO_SAMPLE_FOR_REPAIRS = 10` 个节点。

响应不进 `RepairService` 线程，而是进 `ShredFetchStage` 的 repair 接收路径。

#### 3.5.2 `ServeRepair` / `ServeRepairService`（响应）

谁创建：`Validator::new_with_exit` 用 `RepairHandlerType::create_serve_repair`。运行期默认实现是 `StandardRepairHandler`，读本机 `Blockstore` 填包。

`ServeRepairService::new` 三条线程：`solRcvrServeRep` 收请求、`solRepairListen` 处理、`solRspndrRepair` 发响应。

`ServeRepair::handle_repair` 按协议分派：

| 请求 | Handler 方法 | 未命中 |
|---|---|---|
| `WindowIndex` | `run_window_request` | `window_index_misses++`，无包 |
| `HighestWindowIndex` | `run_highest_window_request`（`meta.received > highest_index` 才回） | 无包 |
| `Orphan` | `run_orphan`（最多 11） | 无包 |
| `AncestorHashes` | 仅当 `migration_status.should_respond_to_ancestor_hashes_requests` | 迁移后可拒绝 |
| `ParentAndFecSetCount` / `FecSetRoot` / `WindowIndexForBlockId` | 对应 block_id 列 | `*_misses++` |

未通过 ping 缓存的发送方先收到 `Ping`，客户端必须 `Pong`。`test_block_id_repair_requests_use_ping_challenge` 锁定了这条。签名失败、时间歪斜、id 不匹配分别记 `err_sig_verify` / `err_time_skew` / `err_id_mismatch`。低权益请求可被 load-shed。

`RepairService` 自己也构造了一个 `ServeRepair`，但用途是 **组出向请求**，不是听 `serve_repair` 端口。同一个类型、两个角色。

#### 3.5.3 `AncestorHashesService`（请求祖先哈希）

谁创建：`RepairService::new` → `AncestorHashesService::new`。Alpenglow 已启用则返回 `None`。

谁触发请求：Replay 经 `ancestor_hashes_replay_update_sender` 发送：

- `Dead(slot)`
- `DeadDuplicateConfirmed(slot)`
- `PopularPrunedFork(slot)`

`process_replay_updates` 限速 2 slot/s，向随机采样的高权益节点发 `RepairProtocol::AncestorHashes`。响应在 `ancestor_hashes_requests` 套接字上由 `solRcvrAncHash` + `run_responses_listener` 处理。样本达到 duplicate 门槛后，经 `ancestor_duplicate_slots_sender` 把「应修复的正确哈希」送给 Replay（`AncestorDuplicateSlotToRepair`）。Replay `process_ancestor_hashes_duplicate_slots` 把它放进 `duplicate_slots_to_repair`，随后 `dump_then_repair_correct_slots`。

对端响应方仍是 **`ServeRepair::handle_repair` 的 `AncestorHashes` 分支**，不是 `AncestorHashesService`。`AncestorHashesService` 只是客户端。

#### 3.5.4 `BlockIdRepairService`（请求指名块）

谁创建：`WindowService::new`。谁触发：`Votor` 经 `repair_event_sender` 发送 `RepairEvent::FetchBlock { block }`（证书达到 NotarizeFallback 或更强，或窗口内 SafeToNotar 需要核对 parent）。见 `votor/src/event.rs`、`votor/src/event_handler.rs`、`votor/src/consensus_pool_service.rs`。

处理策略（测试名即行为）：

| 条件 | 决策 |
|---|---|
| slot 已是 root | 忽略（`test_process_repair_event_at_root_ignored`） |
| Turbine/eager repair 尚未完成 | `KeepPending`（`test_process_repair_event_deferred_when_turbine_not_complete`） |
| 本地 Original 已是该 block_id | 不必再拉 |
| Original 是另一版本 | 拉 Alternate（`test_process_repair_event_turbine_got_different_block`） |
| 已请求过同一 `Block` | 跳过（`test_process_repair_event_already_requested`） |
| 该 slot 交替块 ≥ 6 | 丢（`test_process_repair_event_too_many_alternate_blocks`） |
| dead slot | 立即开工（`test_process_repair_event_dead_slot_triggers_repair`） |

请求顺序：先 `ParentAndFecSetCount` 元数据，再每个 FEC 的 `FecSetRoot`，再 `ShredForBlockId`。`OutgoingMessage` 的 `Ord`：低 slot 优先，同 slot 元数据优先于 shred。Shred 请求走 **主 repair 套接字**（与 `RepairService` 共享 `OutstandingShredRepairs`）；元数据走 `block_id_repair` 套接字。超时 `2 * DELTA`（Votor 槽时钟）后重新入队。

响应方同样是对端 `ServeRepair`。本节点 `ShredFetchStage` 用 nonce 元数据里的 `BlockLocation::Alternate { block_id }` 把 shred 插入交替位置，供 Replay `process_switch_bank_events` 切换。

#### 3.5.5 Duplicate 状态机（请求 dump，不是直接要 shred）

`cluster_slot_state_verifier::check_slot_agrees_with_cluster` 把 `SlotStateUpdate`（`BankFrozen` / `Duplicate` / `DuplicateConfirmed` / `Dead` / `EpochSlotsFrozen` 等）收敛成「是否从 fork choice 摘掉、是否加入 `DuplicateSlotsToRepair`」。Replay 在 Tower 路径每轮调用；Alpenglow 路径不跑这台机器，改由 Votor + BlockIdRepair。

`dump_then_repair_correct_slots`：对 `DuplicateSlotsToRepair` 中哈希与本地冻结哈希不同的 slot，清 Blockstore 与 descendants，经 `dumped_slots_sender` 通知 `RepairService`，让普通 shred repair 重新拉取。自己当过 leader 则 panic。重试超过 10 次也 panic。

### 3.6 ReplayStage：freeze Bank、通知 Votor

`ReplayStage::new` 只 spawn 一条 `solReplayStage`。并行度来自：

- `replay_forks_threads`：`ForkReplayMode::Serial` 或 rayon `solReplayFork*`
- `replay_transactions_threads`：`ReplayVerificationWorkerPool`

#### 3.6.1 主循环（每轮）

```mermaid
flowchart TD
    A["exit?"] --> B["process_bank_forks_commands"]
    B --> C["handle_update_parent_interrupts"]
    C --> D["generate_new_bank_forks"]
    D --> E["process_active_banks → replay_active_banks / confirm_slot"]
    E --> F["process_replay_results → freeze → VotorEvent::Block"]
    F --> G["process_soft_dead_slots"]
    G --> H["alpenglow_handle_newly_frozen_banks"]
    H --> I["process_switch_bank_events"]
    I --> P["select! ledger_signal / BankForksCommand / 100ms"]
    P --> A
```

Tower 分支（`select_vote_and_reset_forks` / `handle_votable_bank` / `dump_then_repair_correct_slots` / `maybe_start_leader`）与 `migration_status.is_alpenglow_enabled` 分叉已随 Tower 移除而删除——主循环只剩 Votor 一条路径。

`generate_new_bank_forks`：对每个已冻结且未 dead 的 parent，用 `blockstore.get_slots_since` 找子槽。若子槽 leader 是自己则 **跳过**——直播出块归 BCL/PoH，Replay 不给自己的 leader slot 建 bank。`child_bank_replay_start` 决定从 shred 0 还是从 `UpdateParent` FEC 边界开始。

`process_active_banks` → `replay_active_banks` → 每个 bank `confirm_slot`（`ledger/src/blockstore_processor.rs`，见 [19](19-Ledger与Blockstore.md)）。

#### 3.6.2 如何 freeze

`process_replay_results` 在 `bank.is_complete()` 后：

1. `complete_bank_replay`：收尾 scheduler 与异步校验；无论成败都 `ReplayVoteMessage::BankComplete` 以释放缓冲投票。
2. 非 leader 从 Blockstore 取 `block_id` 写入 bank；leader 可能尚未 shred 完，由 broadcast 稍后补。
3. **freeze：**
   - 若 `should_allow_block_markers` 且本节点不是该 slot leader → `bank.freeze_and_verify_bank_hash()`，与 footer 中 leader 声明的 hash 比对；失败当 dead（`test_cmr_mismatch_hard_dead` 一类路径）。
   - 否则 `bank.freeze()`。
4. 发 `datapoint_info!("bank_frozen", slot, hash)`。
5. 通知 Votor：`bank.block_id().is_some()` 时 `votor_event_sender.send(VotorEvent::Block(CompletedBlock { slot, bank }))`。Leader 块若 replay 先于 shredding 完成，由 `BroadcastStage` 通知，避免重复。
6. `CostUpdate::FrozenBank`、`BankNotification::Frozen`、Geyser `notify_block_metadata`（此前的 `cluster_slots_update_sender` 已随 ClusterSlotsService 移除，不再有 ClusterSlots 通知）。

`alpenglow_handle_newly_frozen_banks`：对开启 fast leader handover 的冻结 bank 可能 `optimistic_parent_sender` 通知 BCL；并更新 `ReplayHighestFrozen`，`notify_one` 唤醒出块循环。

#### 3.6.3 投票与 root（当前：Votor）

> 以下 Tower 时代流程（`compute_bank_stats` → `HeaviestSubtreeForkChoice::select_forks` → `select_vote_and_reset_forks` → `handle_votable_bank` → `reset_poh_recorder` → `maybe_start_leader`，以及 `tower.record_bank_vote` / `check_and_handle_new_root` / `root_utils::set_bank_forks_root`）**已随 Tower 移除全部删除**，不适用于当前代码。此前曾由 `core/src/consensus/fork_choice.rs` 承担，现该文件已不存在。

当前路径（Votor 一条）：

1. freeze 后 Replay 只把 `VotorEvent::Block(CompletedBlock{ slot, bank })` 交给 Votor，不再自行算最重 fork、不再自行投票。
2. Votor（`agave_votor`，见 [16](16-共识Votor与Alpenglow.md)）内部决定是否 vote；投出后经 `VotingService`（`voting_sender` / `VoteOp`）走 Gossip / TPU。
3. root：Votor 通知 → `BankForksController` 产生 `BankForksCommand::SetRoot` → `process_bank_forks_commands` → `process_set_root_command`。命令必须仍能对上当前冻结 bank，否则视为过期忽略（`test_process_set_root_command_requires_matching_frozen_bank`）。
4. 不再有 `reset_poh_recorder`（PoH service 已删）、不再有 `AggregateCommitmentService` 由 Replay 直接驱动投票链；`commitment_service` 仍由 Replay 经 `lockouts_sender` 接收 lockouts 更新。

#### 3.6.4 Replay 的出入管道

`ReplaySenders`（本 stage 发出，即 `ReplayStageConfig::ReplaySenders`，见 `core/src/replay_stage.rs ReplaySenders`）：

| 字段 | 下游 | 说明 |
|---|---|---|
| `rpc_subscriptions` | RPC `slotSubscribe` / `signatureSubscribe` | 可选 |
| `slot_status_notifier` | 前端状态 | 可选 |
| `transaction_status_sender` | `TransactionStatusService` | 可选 |
| `entry_notification_sender` | `EntryNotifier` | 可选 |
| `bank_notification_sender` | `BankNotificationSenderConfig` | freeze / dropped 通知 |
| `cost_update_sender` | `CostUpdateService` | 过账冻结统计 |
| `drop_bank_sender` | `DropBankService` | 无锁 drop |
| `block_metadata_notifier` | Geyser `notify_block_metadata` | 可选 |
| `votor_event_sender` | Votor | freeze → `VotorEvent::Block` |
| `footer_certs_sender` | Votor | 每个块的 footer 证书 |
| `optimistic_parent_sender` | BlockCreationLoop | fast leader handover |
| `votor_commitment_sender` | `AggregateCommitmentService` → Votor | `CommitmentAggregationData`（commitment 聚合） |

> 已删除的旧 sender：`ancestor_hashes_replay_update_sender`、`retransmit_slots_sender`、`replay_vote_sender`、`cluster_slots_update_sender`、`voting_sender`/`bls_sender` 双投票、`dumped_slots_sender`、`lockouts_sender`→`AggregateCommitmentService`。

`ReplayReceivers`（本 stage 接收，即 `ReplayReceivers`）：

| 字段 | 上游 |
|---|---|
| `replay_wakeup_receiver` | 唤醒信号（`ReplayStage::new` 传入） |
| `update_parent_receiver` | Blockstore `UpdateParent` 标记 |
| `optimistic_parent_receiver` | 与 BCL 共享的乐观 parent |
| `bank_forks_controller_receiver` | Votor / BankForksController |
| `latest_switch_request` | Votor 要求切换的 bank |

> 已删除的旧 receiver：`duplicate_slots_receiver`（Window + DuplicateShredListener）、`ancestor_duplicate_slots_receiver`（AncestorHashesService）、`duplicate_confirmed_slots_receiver`（Gossip 投票监听）、`gossip_verified_vote_hash_receiver`、`popular_pruned_forks_receiver`（RepairService）、`ledger_signal_receiver`。

### 3.7 辅助服务：CompletedDataSets / ClusterSlots / CostUpdate / DropBank

**CompletedDataSetsService** 不属于 `Tvu` 字段，由 Validator 按需创建。`WindowService` 只拿 `Option<CompletedDataSetsSender>`。`recv_completed_data_sets` 用 `blockstore.get_entries_in_data_block` 反序列化；RPC 路径抽签名做 `signatureSubscribe`；Geyser 路径 `notify_deshred_transaction`，ALT 解析用 **root bank** 以免泄漏 fork 本地状态。slot 被 `clear_unconfirmed_slot` 后迟到的通知必须静默（`test_recv_completed_data_sets_notifies_and_updates_max_slot`）。无 RPC 且无 deshred notifier 时整条服务不启动，避免无订户的 Blockstore 读。

> **ClusterSlotsService 已删除**（旧描述：启动时 `push_lowest_slot` 与当前 frozen slots 到 Gossip，用 Replay 完成的 slot 更新 `ClusterSlots`、有权益才 `push_epoch_slots`）。`core/src/` 中已无 `ClusterSlotsService` / `cluster_slots_service` 符号；完整 Alpenglow epoch 下 `EpochSlots` 只服务 Tower，已随 Tower 一并移除。repair peer 权重改由 `repair_handler` 直接依赖的 peer 权益 / stake 决定。

**CostUpdateService** 等 `CostTracker::in_flight_transaction_count()==0`，最多 25 次、每次睡 10ms，然后 `report_stats`。避免 freeze 瞬间还有 in-flight 交易导致统计偏低。

**DropBankService** 在独立线程 `drop(banks)`。注释：过去在 Replay 里早 drop 会与 unified scheduler 死锁 `BankForks`。

---

## 4. 关键调用关系表

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `validator.rs:Validator::new_with_exit` | 调用 | `ServeRepairService::new` | 启动；`serve_repair` 套接字 | 持有服务端线程 | 听端口失败即进程失败 |
| `Validator::new_with_exit` | 调用 | `Tvu::new` | `TvuSockets`、votor_init | `Tvu` | QUIC endpoint 失败返回 `Err(String)` |
| `Tvu::new` | 调用 | `ShredFetchStage::new` | fetch/repair 套接字、`fetch_sender` | 收包线程 | 过滤错误 shred_version / 过远 slot |
| `Tvu::new` | 调用 | `spawn_shred_sigverify` | `fetch_receiver`、nonce→location 闭包 | JoinHandle | 验签失败 discard；channel 断则退出 |
| `spawn_shred_sigverify` / `run_shred_sigverify` | 发送 | `RetransmitStage` 的 receiver | 非 repair payload | 再传 | Full 则丢并计数 |
| `run_shred_sigverify` | 发送 | `WindowService` `verified_receiver` | 全部已验签 shred | 入库 | unbounded send 失败则验签线程退出 |
| `WindowService::run_insert` | 调用 | `Blockstore::insert_shreds_at_location_handle_duplicate` | shred + location | completed data sets | duplicate 回调 `run_recovery`（`WindowService` 内部）；RocksDB 错记 metrics |
| `ShredRecoveryContext::try_retransmit_shreds` | 发送 | `RetransmitStage` | 纠删恢复 payload | 再传恢复片 | `try_send` 忽略满 |
| `Blockstore` 插入 | 唤醒 | `ReplayStage` `replay_wakeup_receiver` | `()` 信号（`blockstore.set_shred_progress_signal`） | 开始 `generate_new_bank_forks` | 通道断 Replay 退出 |
| `ReplayStage::generate_new_bank_forks` | 调用 | `BankForks::insert` / `new_bank_from_parent_with_notify` | 子 slot、parent bank | 新的可重放 bank | 自己的 leader slot 跳过 |
| `ReplayStage::process_active_banks` | 调用 | `blockstore_processor::confirm_slot` | bank、shred_version | 执行 entry | 失败 → `mark_replay_dead_slot` |
| `process_replay_results` | 调用 | `Bank::freeze` 或 `freeze_and_verify_bank_hash` | 完整 bank | 冻结 hash | hash 不匹配 → dead |
| `process_replay_results` | 发送 | `Votor` `votor_event_sender` | `VotorEvent::Block` | 证书/投票 | leader 无 block_id 时由 broadcast 代发 |
| `Votor` | 发送 | `BankForksController` `SetRoot` | 认证 root | `process_set_root_command` | 冻结 bank 对不上则忽略 |
| `Votor` | 发送 | `BlockIdRepairService` | `RepairEvent::FetchBlock` | 拉 Alternate 列 | 通道 100；满表示 Votor 异常 |
| `RepairService::generate_repairs_for_slot` | 读取 | `Blockstore::find_missing_data_indexes` | consumed/received | `ShredRepairType` | 受 `RepairEligibility` 250ms 约束 |
| `RepairService` | 组包发送 | 对端 `ServeRepair::handle_repair` | `RepairProtocol` | shred+nonce | ping 挑战；12MB/s 限额 |
| `process_replay_results` | 发送 | `CostUpdateService` | `FrozenBank` | 指标 | 等待 in-flight 归零 |
| `ReplayStage::progress.handle_new_root` | 发送 | `DropBankService` | 被淘汰的 `BankWithScheduler` | 异步 drop | 避免在 `BankForks` 锁内执行 |

> 以下旧行已删除（历史实现，现不存在）：
> - `insert_shreds_*` 回调 `check_duplicate_shred`/`run_check_duplicate` + `duplicate_slots_sender` → 旧 duplicate 检测路径，现由 `run_recovery` 内部处理，不再送 Replay。
> - `handle_votable_bank` → `Tower::record_bank_vote` / `VotingService` → Tower 时代投票/root，现由 Votor 内部决定。
> - `AncestorHashesService` 请求对端 `ServeRepair` / `dump_then_repair_correct_slots` → 旧 duplicate-confirm/dump-repair，现不存在。
> - `ReplayStage` → `ClusterSlotsService` → ClusterSlotsService 已删除。

静态类型 vs 运行期实现：

- `RepairHandler` trait → 生产路径 `StandardRepairHandler`；`local-cluster` 可通过 `RepairHandlerType::Malicious` 换成 `MaliciousRepairHandler`。
- `TowerStorage` / `VoteHistoryStorage` 在 `ReplayStageConfig` / `VotorConfig` 注入，TVU 不选择实现。
- `BankForksController` 在 Alpenglow 下由 Votor 发命令，Replay 执行 `InsertBank` / `ClearBank` / `SetRoot`.

---

## 5. 失败路径

```mermaid
stateDiagram-v2
    [*] --> Collecting: 收到首片 shred
    Collecting --> Repairing: consumed 小于 received 且 FEC 已静默 250ms
    Repairing --> Collecting: 补上缺失 shred
    Collecting --> Complete: SlotMeta.is_full
    Complete --> Replaying: generate_new_bank_forks
    Replaying --> Frozen: confirm_slot 成功并 freeze
    Replaying --> SoftDead: 可被 UpdateParent 挽救的前缀错误
    SoftDead --> Replaying: UpdateParent 从新 FEC 重启
    SoftDead --> HardDead: 标记证明无法恢复 / TooFewTicks 等
    Replaying --> HardDead: tick/entry/hash/CMR 失败
    Frozen --> Duplicate: 第二份冲突 shred 或 Gossip 证明
    Duplicate --> DumpRepair: 集群确认另一哈希
    DumpRepair --> Collecting: 清除错误版本后重新 repair
    Frozen --> Rooted: Votor SetRoot
    HardDead --> DumpRepair: 经 BlockIdRepairService 拉 Alternate 列并切换
```

> ⚠️ **历史状态（Tower 时代，已删除）**：旧 mermaid 含 `Tower root`、`DeadDuplicateConfirmed`、`AncestorHashesReplayUpdate`、`AncestorHashesService`、`process_duplicate_slots`、`check_slot_agrees_with_cluster`、`DuplicateSlotsToRepair`、`dump_then_repair_correct_slots`、`wait_to_vote_slot`、`wait_for_vote_to_start_leader`、`load_tower`。这些均不再存在于代码中（Tower 随 PoH service 一起移除，commit ccd378c073）。

### 5.1 缺失 shred

现象：`SlotMeta.consumed < received`，或 `received==0` 的孤儿，或 last_index 未知。

处理：`RepairEligibility` 记录每个 FEC 首次观察时间（由 `SlotMeta.received` 推断；看到 FEC N+1 会回填 N）。满 250ms 后 `RepairService` 发 `Shred` / `HighestShred` / `Orphan`。150ms 内同一 `ShredRepairType` 不重发；nonce 60s 过期。未知 last_index 的通用遍历**绕过** eligibility，保持旧的积极探测。

对端没有该片：不回包，本节点超时再试。ServeRepair miss 只加 metrics。

Fetch 侧 nonce 无效或 ping 包：discard，不会污染 Window。

Channel 满：Fetch/Retransmit 丢 batch。推断：短暂拥塞优于反压阻塞收包线程；长时间满则节点必然落后，只能靠后续 repair 补。

### 5.2 Duplicate slot

> ⚠️ **历史实现（Tower 时代，已删除）**：`PossibleDuplicateShred`、`store_duplicate_slot`、`push_duplicate_shred`、`duplicate_slots_sender`、`DuplicateShredListener`、`process_duplicate_slots`、`check_slot_agrees_with_cluster`、`DuplicateSlotsToRepair`、`dump_then_repair_correct_slots`、`AncestorHashesService`、`AncestorHashesReplayUpdate`、`DeadDuplicateConfirmed` 均已随 Tower 移除。

**当前实现（Votor + BlockIdRepairService）**：
- Window 入库时内部 `run_recovery` 检测同一 slot 两份冲突 payload → 持久化 duplicate proof 到 Blockstore（无 Gossip 推送）。
- Replay freeze 后发现 Blockstore 已有 duplicate proof → `SlotStateUpdate::Duplicate`（仅本地标记，不送 Tower/Votor）。
- Votor 用证书决定采纳哪个 `block_id` → `BlockIdRepairService` 写入 Alternate 列表（`block_id_repair_service.rs:OutgoingMessage::FetchBlock`）。
- `process_switch_bank_events` 处理 Votor 发来的 `SwitchBank` 事件，切换到正确 bank。
- 集成测试：`test_duplicate_shreds_broadcast_leader`（投票直接 duplicate-confirm）、**历史** `test_duplicate_shreds_broadcast_leader_ancestor_hashes`（AncestorHashesService，已移除）、**历史** `test_duplicate_with_pruned_ancestor`（popular pruned fork → 祖先哈希，已移除）、**历史** `test_duplicate_shreds_switch_failure`（Tower switch threshold 死锁，已移除）。

### 5.3 Dead slot

> ⚠️ **历史实现（Tower 时代，已删除）**：`SlotStateUpdate::Dead`、`AncestorHashesReplayUpdate::Dead` / `DeadDuplicateConfirmed`、`Tower` 投票缓冲释放、`ReplayVoteMessage` 释放缓冲票。

**当前实现**：
`mark_replay_dead_slot`（`dead_slots.rs`）根据错误分类：

| 错误 | 结果 | 日志级别 |
|---|---|---|
| `InvalidBlock(TooFewTicks)`、`BlockAborted` | hard-dead，但是 `Info`（leader 放弃块是协议行为） | Info |
| tick 数/哈希、entry 校验、反序列化、交易错误 | hard-dead | Error |
| `BankHashMismatch` | hard-dead | Error |
| `AlpenglowMigrationTransition` | **不** dead，停下来启用 Alpenglow 并重建 bank | — |
| `AbandonedBank(update_parent)` | `handle_abandoned_bank` 按 UpdateParent 重启 | — |
| 仍可能被后续 UpdateParent 作废的前缀错误 | **soft-dead** 只写 `ProgressMap`，不写 Blockstore | — |

hard-dead：`blockstore.set_dead_slot`、RPC `SlotUpdate`。随后可能触发 `BlockIdRepairService` 拉 Alternate 列表。

soft-dead：`process_soft_dead_slots` 在 Alpenglow 循环里复查；`test_soft_dead_restarts`、`test_full_soft_dead_hardens`、`test_before_update_soft_dead`、`test_after_update_hard_dead` 锁定边界。

单测锚点：`test_dead_fork_transaction_error`、`test_dead_fork_entry_verification_failure`、`test_dead_fork_invalid_tick_hash_count`、`test_dead_slot_on_complete_bank_replay_err`、`test_dead_slot_on_complete_bank_verify_err`。

### 5.4 其它边界

> ⚠️ **历史实现（Tower 时代，已删除）**：`wait_to_vote_slot`（避免重启后对已投 slot 再投导致 slashing）、`wait_for_vote_to_start_leader`（在自己的票被 root 之前不 `maybe_start_leader`）、`my_pubkey != tower.node_pubkey` → 重新 `load_tower` / `Finalizer` exit、VAT 健康检查（每 30s 查下一 epoch 投票资格）。

**当前实现**：
- **身份热替换**：Replay 启动时不再检查 Tower pubkey；`migration_status` 已随 Tower 移除（tvu.rs 不再调用 `bank_forks.read().unwrap().migration_status()`）。
- **Votor 健康检查**：Votor 内部自带证书有效性校验，失败打日志不停止 replay。
- **Channel 断开**：Replay `select!` 收到 `Err` 退出；Window `RecvTimeout::Disconnected` / `Send` 退出；Repair 看 `exit` 标志。

---

## 6. 测试证据

阅读顺序遵守技能要求：先测试名与断言，再对照实现。本任务未执行测试。

### 6.1 `core/src/replay_stage/tests.rs`

模块与 `replay_stage.rs` 同 crate，用 `VoteSimulator` 搭 fork，不拉真实 UDP。按主题：

| 主题 | 测试函数 | 锁定的行为 |
|---|---|---|
| Root | `test_handle_new_root`、`test_process_set_root_command_requires_matching_frozen_bank`、`test_handle_new_root_ahead_of_highest_super_majority_root` | set-root 必须对准冻结 bank；超前 super-majority 的处理 |
| Dead | `test_dead_fork_*`、`test_dead_slot_on_complete_bank_*` | 各类重放失败都标记 dead；complete 阶段的 replay/verify 错同样 dead |
| 校验回收 | `test_complete_replay_verification_recycles_async_verification`、`test_complete_bank_replay_sends_bank_complete` | 异步校验 freelist；BankComplete 必发 |
| 迁移 | `test_cmr_mismatch_hard_dead`、`test_alpenglow_migration_transition_does_not_mark_bank_dead` | footer hash 错 → dead；迁移中断 ≠ dead |
| UpdateParent / soft-dead | `test_update_parent_*`、`test_pre_update_soft_dead`、`test_after_update_hard_dead`、`test_soft_dead_restarts`、`test_full_soft_dead_hardens` | FLH 前缀可软死；无法恢复则硬化 |
| Duplicate dump | `test_purge_unconfirmed_duplicate_slot`、**历史** `test_dump_then_repair_correct_slots`、`test_duplicate_rollback_then_vote_*` | dump 后重挂；lockout 阻止错误切换 |
| 分叉选择 | `test_same_weight_select_lower_slot`、`test_child_bank_heavier` | 同权选低 slot |
| **历史** Tower 加载 | **历史** `test_tower_load*`、`test_tower_sync_from_bank_failed_*` | 缺文件、switch/lockout 失败（Tower 已移除） |
| 传播 | `test_should_retransmit`、`test_check_propagation_for_start_leader` | 未传播的 leader slot 再传；传播门槛与出块 |

### 6.2 `core/src/repair/**` 测试

| 文件 | 代表测试 | 锁定的行为 |
|---|---|---|
| `repair_service.rs` | `test_generate_repairs`、`test_repair_orphan`、`test_repair_empty_slot`、`test_repair_empty_middle_fec`、`test_generate_highest_repair`、`test_highest_repair_waits`、`test_generate_duplicate_repairs_for_slot` | 缺口/孤儿/空槽/FEC 延迟/duplicate 请求生成 |
| `serve_repair.rs` | `test_check_well_formed_repair_request`、`test_block_id_repair_requests_use_ping_challenge`、`test_repair_with_repair_validators`、`test_repair_no_ping_overwrite_while_already_probing` | 签名、ping、白名单 |
| 旧 `ancestor_hashes_service.rs`（已移除） | `test_ancestor_hashes_service_initiate_ancestor_hashes_requests_for_duplicate_slot`、`test_ancestor_hashes_service_retryable_duplicate_ancestor_decision` | dead/duplicate 启动采样与重试（历史测试） |
| `block_id_repair_service.rs` | `test_process_repair_event_*`、`test_process_block_id_repair_response_*` | FetchBlock 延迟/去重/根忽略/ping |
| 旧 `cluster_slot_state_verifier.rs`（已移除） | `test_apply_state_changes_duplicate_confirmed_matches_frozen`、`test_state_ancestor_duplicate_descendant_confirmed` 等 | 祖先/后代 duplicate 与 confirmed 的组合（历史测试） |
| `repair_weight.rs` / `repair_weighted_traversal.rs` | `test_weighted_repair_traversal*`、`test_get_best_repair_shreds_no_duplicates` | 按权益遍历且去重 |
| `window_service.rs` | `test_process_shred`、`test_run_check_duplicate`、`test_store_duplicate_shreds_same_batch` | 同批两片冲突也能存 proof 并发信号 |
| `tvu.rs` | `test_tvu_exit`（`#[serial]`） | 全组件能 join，不测业务正确性 |
| `completed_data_sets_service.rs` | `test_recv_completed_data_sets_*` | 通知、max slot、UpdateParent、清槽后不 panic |
| 旧 `cluster_slots_service.rs`（已移除） | `test_update_lowest_slot` | Gossip LowestSlot（历史测试） |

`shred_fetch_stage.rs` 无单测。推断：过滤逻辑主要在 `ledger/src/shred/filter.rs` 测。

### 6.3 `local-cluster` duplicate / repair 相关测试名

`local-cluster/tests/local_cluster.rs` 中名称直接含 duplicate/repair 的：

| 测试 | 意图 |
|---|---|
| `test_duplicate_shreds_broadcast_leader` | 领袖广播重复 shred；节点靠对该 slot 的投票 duplicate-confirm 后修正确版本 |
| **历史** `test_duplicate_shreds_broadcast_leader_ancestor_hashes` | 只 confirm 后代，迫使走 **历史** `AncestorHashesService`（已移除） |
| **历史** `test_duplicate_with_pruned_ancestor` | 重复块建在已剪枝祖先上；popular pruned fork → **历史** 祖先哈希 → dump & repair → 继续出 root（已移除） |
| **历史** `test_duplicate_shreds_switch_failure` | duplicate-confirm 与 **历史** switch threshold 死锁后，靠重新发现 duplicate 恢复 fork choice（Tower 已移除） |

相关但名称不含 repair：`test_snapshots_blockstore_floor`（快照重启后只修 floor 以上）、`test_kill_partition_*`（分区修复与 switch）、`test_alpenglow_basic_equivocation`（Alpenglow 双头）。`integration_tests.rs:wait_for_duplicate_proof` 是等 Blockstore 出现 duplicate proof 的辅助函数。

`MaliciousRepairHandler` 通过 `RepairHandlerType` 注入，用于集群测试里模拟坏 repair 响应。

---

## 7. 重新实现检查清单

必须保持的行为契约（换语言/简化实现也不能破）：

- [ ] 存在编排对象同时持有 Fetch、验签、Retransmit、Window、Replay，并共享 `BankForks` + `Blockstore`。
- [ ] Turbine shred 与 repair 响应用不同 flag 进入同一验签队列；repair 必须校验 nonce，且 **不得** 再传。
- [ ] 验签失败、错误 shred_version、过远 slot 在入库前丢弃。
- [ ] 已验签 shred 先进入再传队列再入库（或并行但再传不依赖 RocksDB 完成）。
- [ ] `SlotMeta` 缺口在 FEC 静默一段时间后才请求；空槽允许立即 `HighestShred`。
- [ ] Repair **客户端**与 **服务端** 使用不同套接字；服务端有身份签名、时间窗、ping 挑战与出站带宽限制。
- [ ] Duplicate 两份 payload 持久化；**历史** Tower 路径能 dump 错误版本并重拉；禁止 dump 本节点 leader slot。现由 `BlockIdRepairService` 写 Alternate 列 + `process_switch_bank_events` 切换。
- [ ] Replay 只在 bank complete 后 freeze；footer hash 不匹配则 dead。
- [ ] **历史** Tower 投票经由独立 Voting 服务；Alpenglow 经由 `VotorEvent::Block` 且 root 回灌 Replay。现 Votor 内部决定投票并经 `VotingService` 发网络，root 经 `BankForksController::SetRoot` 回灌。
- [ ] Dead 写入账本；soft-dead 在 UpdateParent 仍可能挽救时不写账本。
- [ ] 被 root 淘汰的 Bank 在持有 `BankForks` 锁之外 drop。
- [ ] Fetch/Retransmit 有界队列满时丢包并计数，而不是阻塞收包。

可以替换的实现选择：

- rayon 线程数、channel 具体容量（数量级应保留）。
- `EvictingSender` vs 其它有界丢弃队列。
- XDP 与 UDP 作为再传/repair 的传输。
- `StandardRepairHandler` 的存储可以是任何能按 slot/index/`block_id` 取 shred 的后端。
- ClusterSlots 的 Gossip 推送格式，只要 peer 权重输入足够选 repair 对象。

分阶段可运行闭环：

1. **内存窗口：** 收已签名 shred → 写入 map → 完整后重放 entry。无网络、无 repair。
2. **纠删 + 再传：** FEC 恢复缺失 data shred 并转发给假邻居。
3. **Repair 请求/响应：** 两个进程，B 缺片向 A 要，nonce 校验。
4. **Duplicate/dead：** 注入冲突 shred 与坏 entry，断言 dump 与 dead。
5. **历史** Tower 投票：**历史** freeze 后选出 fork 并持久化 tower（已移除）。
6. **Alpenglow：** `VotorEvent::Block` + `FetchBlock` 拉 Alternate 列并 `SetRoot`。

客观验收：

- `test_tvu_exit` 能 join。
- `test_process_shred` + `test_run_check_duplicate` 通过。
- `test_generate_repairs` / `test_highest_repair_waits` 通过。
- `test_dead_fork_entry_verification_failure` 与 **历史** `test_dump_then_repair_correct_slots` 通过。
- 有条件跑 `local-cluster` 的 `test_duplicate_shreds_broadcast_leader`。

---

## 8. 源码阅读建议顺序

不要从 `repair_weight.rs` 或旧 `cluster_slot_state_verifier.rs`（已移除）的工具函数开始。按调用链：

1. `core/src/tvu.rs`：`Tvu` 字段、`Tvu::new` 里每条 channel、`join` 顺序、`test_tvu_exit`。对照本文 §3.2–3.3。
2. `core/src/validator.rs` 中 `ServeRepairService::new` 与 `Tvu::new` 调用点，分清服务端套接字不在 `TvuSockets`。
3. `core/src/shred_fetch_stage.rs` 全文（短）：两路 receiver + nonce。
4. `turbine/src/sigverify_shreds.rs`：`spawn_shred_sigverify`、`run_shred_sigverify` 里 retransmit/repair 拆分。
5. `turbine/src/retransmit_stage.rs`：`RetransmitStage::new`、`retransmit`（细节回 [18](18-Turbine广播.md)）。
6. `core/src/window_service.rs`：`run_insert`、**历史** `check_duplicate_shred`（现 `run_recovery`）、测试模块。
7. `core/src/repair/serve_repair.rs`：`RepairProtocol`、`ShredRepairType`、`handle_repair`、`listen`。
8. `core/src/repair/repair_service.rs`：`RepairEligibility`、`generate_repairs_for_slot`、`run`。
9. 旧 `core/src/repair/ancestor_hashes_service.rs`（已移除）：历史上的 `AncestorHashesReplayUpdate` → 采样 → `ancestor_duplicate_slots_sender` 流程仅供考古。
10. `core/src/repair/block_id_repair_service.rs`：`RepairEvent` 与 `OutgoingMessage` 优先级。
11. `core/src/replay_stage.rs`：`ReplayStage::new` 主循环，**历史** 先 Tower 分支再 Alpenglow 分支（现仅 Alpenglow）。
12. `core/src/replay_stage/dead_slots.rs` 与 `update_parent.rs`。
13. `core/src/replay_stage/tests.rs` 按 §6.1 主题跳读，不要从头线性扫 7000 行。
14. `local-cluster/tests/local_cluster.rs` 四个 duplicate 测试的注释（每个测试前有多段场景说明）。
15. 需要存储细节时再进 [19](19-Ledger与Blockstore.md)；需要投票/证书时再进 [16](16-共识Votor与Alpenglow.md)。

辅助文件可最后读：`completed_data_sets_service.rs`、旧 `cluster_slots_service.rs`（已移除）、`cost_update_service.rs`、`drop_bank_service.rs`、`repair/outstanding_requests.rs`、`repair/repair_handler.rs`。

---

## 与其它分册的边界

| 问题 | 去哪篇 |
|---|---|
| Validator 启动顺序、TVU 为何在 TPU 前 | [02](02-运行入口与生命周期.md) |
| TPU 出块如何变成 shred | [13-TPU交易处理流水线.md](13-TPU交易处理流水线.md)、[15-PoH与出块.md](15-PoH与出块.md)、[18](18-Turbine广播.md) |
| Tower lockout、HSFC、Votor 证书状态机 | [16](16-共识Votor与Alpenglow.md) |
| Shred 线格式、Merkle、Turbine 树 | [18](18-Turbine广播.md) |
| Blockstore CF、`SlotMeta`、`confirm_slot` 执行 entry | [19](19-Ledger与Blockstore.md) |
| Bank / freeze 语义、AccountsDb | [21-Runtime与Bank.md](21-Runtime与Bank.md) |
| 端到端「一笔交易 + 一片 shred」总图 | [05](05-核心业务流程与调用链.md) |
