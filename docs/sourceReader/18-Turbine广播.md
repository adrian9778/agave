# 18 Turbine 广播

> 状态：已复核（HEAD 对齐）
> 生成日期：2026-08-15（首稿）
> 复核日期：2026-12-17
> 基准提交：`cce236efca337cc2cc1590503a9ff66304c11878`
> 上一版基准：`a949e797668070e5493bca693c5f1e9fced8b161`
> 当前 HEAD：`cce236efca337cc2cc1590503a9ff66304c11878`
> 源码范围（实测行数）：
> - `turbine/src/lib.rs` → `pub use solana_net_utils::PinnedXdpSender as XdpSender` +16
> - `turbine/src/broadcast_stage.rs` → `BroadcastStage` +0 L164，`run` +0 L170，`Finalizer` +0 L148，`join` +0 L326，`BroadcastSocket` +0 L344
> - `turbine/src/broadcast_stage/standard_broadcast_run.rs` → `StandardBroadcastRun` +0 L33，`run` +0 L611，`component_to_shreds` +0 L219，`insert` +0 L511，`broadcast` +0 L550，`transmit` +0 L641，`finish_prev_slot` +0 L189
> - `turbine/src/broadcast_stage/broadcast_utils.rs` → `ReceiveResults` +0 L35，`keep_coalescing_entries` +0 L59，`get_chained_merkle_root_from_parent` +0 L231
> - `turbine/src/cluster_nodes.rs` → `ClusterNodes::new` +0 L206，`get_broadcast_peer` +0 L214，`get_retransmit_addrs` +0 L222，`get_retransmit_parent` +0 L261，`get_nodes` +0 L333，`ClusterNodesCache` +0 L95，`ClusterNodesCache::get` +0 L530
> - `turbine/src/retransmit_stage.rs` → `RetransmitStage` +0 L451，`RetransmitStage::new` +0 L465，`retransmit_batch` +0 L290，`retransmit_shred` +0 L369，`get_retransmit_addrs` +0 L432，`ShredDeduper` +0 L194，`dedup` +0 L216，`join` +0 L534
> - `turbine/src/sigverify_shreds.rs` → `spawn_shred_sigverify` +0 L320，`run_shred_sigverify` +0 L385，`verify_batch` +0 L106，`process_batches` +0 L274，`get_slot_leaders` +0 L474，`maybe_clear_retransmitter_signature` +0 L461，`count_discards` +0 L499，`ShredSigVerifyStats` +0 L522，`maybe_submit` +0 L558
> - `core/src/tvu.rs` → 778 行（原文档 780 行误差 -2 行）
> - `core/src/window_service.rs` → `WindowService` +0 L456，`run_insert` +0 L201，`run_recovery` +0 L323，`WindowServiceChannels` +0 L430（行数 1223，原文档 536 行误差 +687 行）
> - `core/src/shred_fetch_stage.rs` → `ShredFetchStage` +0 L27
> - `ledger/src/shred.rs` → `ShredId` +0 L471，`ShredType` +0 L287，`Shred` +0 L449，`Payload` +0 L631
> - `shred/wire-format/src/constants.rs` → `DATA_SHREDS_PER_FEC_BLOCK` +0 L40，`SIZE_OF_COMMON_HEADER` +0 L62，`SIZE_OF_TRAILER` +0 L70
> 生成方式：源码、测试、配置与部署资产静态核实（未运行测试）

> ⚠️ 重大变更（相对上一版基准）：①「duplicates broadcast run」已从 turbine 删除（`3fe0084b53` #17112），广播只剩 `StandardBroadcastRun` 一条路；②多宿主（multihoming，广播双地址）被移除（`e4be3fd481` #16883）；③turbine 不再读 `MigrationStatus`（`16aa83d905` #16931）——迁移相位判断已全部收到 votor；④`FirstShred` 通知改由 blockstore 直发 votor，不再经 retransmit（`46f6f158fe` #16774）；⑤旧 `core/src/retransmit_stage.rs` 已搬家为 `turbine/src/retransmit_stage.rs`；⑥`turbine/src/cluster_nodes.rs`（1097 行）现在全量承载树选择（旧文档若说"树选择在 cluster_info/gossip"是错的）。

## 快速摘要

Turbine 负责把 leader 出好的块（切成 shred）沿一棵按 stake 构造的树广播到全网，接收侧验签、去重、插账本后再沿树往下转发——它只管"送包"，不管"投票"。

**承担什么**：出块侧的 shred 生成与分发（`BroadcastStage` / `StandardBroadcastRun`）、接收侧的 shred 验签、去重、插账本，再转发（`RetransmitStage`）、以及"我的上下游是谁"的树选主算法（`turbine/src/cluster_nodes.rs`）。

**不负责什么**：不生成 entry（PohRecorder/BlockCreationLoop，见 17 号篇）；不插账本（WindowService 只是衔接，落库在 ledger，见 19 号篇）；不做共识投票（Alpenglow/votor，见 16 号篇）；不主动补洞（repair 是另一条路，见 14 号篇）。

**用完看到什么**：leader 出的每个 shred 在 ~log2(验证者数) 跳内到达全网；本节点看到 verified shreds 进 blockstore、`completed_data_sets` 喂给 ReplayStage；邻居收到本节点带本节点签名的转发包（resigned shred）。

## 架构总览

```mermaid
flowchart TD
    subgraph Leader["出块侧（leader）"]
        BCL["BlockCreationLoop 切 entry"] --> BS["BroadcastStage"]
        BS --> SBR["StandardBroadcastRun"]
        SBR --> CN1["ClusterNodes::get_broadcast_peer"]
        CN1 --> TX["UDP / XDP 发送"]
    end
    subgraph Follower["接收侧（validator）"]
        UDP["UDP/XDP 收包"] --> SFS["ShredFetchStage"]
        SFS --> SV["spawn_shred_sigverify"]
        SV -->|verified_sender| WS["WindowService"]
        SV -->|retransmit_sender| RS["RetransmitStage"]
        WS --> CDS["completed_data_sets → ReplayStage"]
        RS --> CN2["ClusterNodes::get_retransmit_addrs"]
        CN2 --> DOWN["下游邻居"]
    end
    TX -.同一棵树.-> UDP
```

### 核心调用序列（逐步逻辑）

1. 出块：`BroadcastStage::run` (L170) 收 `RecordReceiver` 的 entry/tick 组件 → `StandardBroadcastRun::process_receive_results` (L329) → `component_to_shreds` (L219) 切 shred → `insert` (L511) 进生成器 → `broadcast` (L550) → `transmit` (L641) 按 `ClusterNodes::get_broadcast_peer` 沿树发 children。
2. 接收：`ShredFetchStage` (L27) 把原始包递给 `spawn_shred_sigverify` (L320) → worker 池 `ShredSigverifyWorkers::process_batches` (L274) 验 merkle 根与签名 → 合格 shred 两路输出：`verified_receiver`（→ WindowService 插账本）与 `retransmit_sender`（→ RetransmitStage 转发）。
3. 重传：`RetransmitStage::new` (L465) → `retransmit_shred` (L369) → `get_retransmit_addrs` (L432，内部走 `ClusterNodes::get_retransmit_addrs`) → 只发给自己的 children。
4. 修块缺口不走 turbine 树，走 repair（见 14 号篇）。`a206d524b9` 后 `SlotMeta::parent_block_id` 改存 `BlockId`（非 `Hash`）：`core/src/repair/block_id_repair_service.rs` 直接以 `meta.parent_block_id` 发起 FetchBlock，`core/src/repair/repair_handler.rs` 响应用 `parent_block_id.to_hash()` 返回给请求方——repair 用 BlockId 而非 Slot Hash 记录待修复的父块。

### 易错点与边界条件

- sigverify 对 repair 包做去重但**不丢弃**（`maybe_clear_retransmitter_signature` (L461) 清掉 retransmitter 签名再验原签名；测试 `test_sigverify_workers_repair_shreds_are_deduped_but_not_discarded` L1010）。
- worker panic 会被传播而不是静默吞掉（`test_sigverify_worker_panic_is_propagated` L709）。
- 广播黑名单：slot 中途 leader 变更时旧 leader 广播被拉黑（`is_broadcast_blacklisted` L110 / `blacklist_broadcast_slot` L114）。
- `StandardBroadcastRun::run` (L611) 在错误路径上有 `Finalizer` (L148) 兜底恢复状态。
- 已删除的「duplicates run」与多宿主相关代码不要再找——HEAD 里只有 standard 一条路、单地址发送。

### 开发-生产对应（先生产后开发）

| 生产问题 | 源码位置 |
|---|---|
| 我的节点收不到某些 slot 的 shred | sigverify 丢弃计数（`count_discards` L499 / `ShredSigVerifyStats` L522）+ window 插入侧 |
| 出块节点广播卡顿 | `BroadcastStage::run` (L170) 的 channel 背压（`BroadcastStage::run` L170）+ `transmit` 耗时 metrics（`BroadcastStats` trait L3） |
| 树拓扑不均 | `ClusterNodesCache::get` L530 缓存失效与 `get_nodes` L333 的 stake 排序 |
| XDP 路径 | `turbine/src/lib.rs` L16 `pub use solana_net_utils::PinnedXdpSender as XdpSender`；`turbine_xdp_sender` L134 |

## 目录

- [1. shred 与 wire-format：被广播的对象](#1-shred-与-wire-format被广播的对象)
- [2. 出块侧：BroadcastStage 与 StandardBroadcastRun](#2-出块侧broadcaststage-与-standardbroadcastrun)
- [3. 接收侧：sigverify → window → retransmit](#3-接收侧sigverify--window--retransmit)
- [4. 树选主：cluster_nodes](#4-树选主cluster_nodes)
- [5. 与上一版基准的差异（已删除组件）](#5-与上一版基准的差异已删除组件)
- [6. 衔接与阅读顺序](#6-衔接与阅读顺序)

---

## 1. shred 与 wire-format：被广播的对象

shred（削皮）是把 entry 流切成 ~1KB 包的最小分发单元。类型体系在 `ledger/src/shred.rs`：
- `ShredType` (L287) — Data / Coding 两种变体
- `Shred` (L449) — 按 Merkle / legacy 变体分发的完整 shred
- `ShredId(Slot, u32, ShredType)` (L471) — 去重键
- `Payload` (L631) — 零拷贝包装（`dispatch!(pub fn payload(&self) -> &Payload)`）

`shred/wire-format/` 是本区间从 ledger 里拆出的**纯线格式 crate**（`Cargo.toml` name: `agave-shred-wire-format`），6 个 `.rs` 文件、525 行：

| 符号 | 位置 | 说明 |
|---|---|---|
| `DATA_SHREDS_PER_FEC_BLOCK` | `shred/wire-format/src/constants.rs` L40 | FEC 组常量 = 32 |
| `SIZE_OF_COMMON_HEADER` | `shred/wire-format/src/constants.rs` L62 | 19 字节（编译期算出） |
| `SIZE_OF_TRAILER` | `shred/wire-format/src/constants.rs` L70 | Merkle 根 + 证明 = 152 字节 |
| `pub struct CommonHeader` | `shred/wire-format/src/headers.rs` L16 | 所有 shred 共有头部 |
| `pub struct DataHeader` / `CodeHeader` | `shred/wire-format/src/headers.rs` L31 / L42 | 各自扩展字段 |
| `pub struct ShredFlags(u8)` | `shred/wire-format/src/headers.rs` L54 | 位标志（如 last in slot） |
| `pub fn peek_header<K: ShredLayout>` | `shred/wire-format/src/headers.rs` L71 | 不反序列化整包直接偷看头部 |
| `pub enum ParseError` | `shred/wire-format/src/error.rs` L5 | 解析错误全集 |

Merkle shred 的编解码在 `ledger/src/shred/merkle.rs`（2939 行）与 `ledger/src/shred/merkle_tree.rs`（311 行）：每个 FEC 组内 32 data + 32 coding shred 共享一棵 Merkle 树，proof 让**任意单包**可独立验证归属。

**边界**：wire-format 不校验签名、不知道 leader；那些是 sigverify 的活。

## 2. 出块侧：BroadcastStage 与 StandardBroadcastRun

装配：`core/src/tpu.rs` 在 TPU 线程组里起 `BroadcastStage` (L344 的 `BroadcastSocket` 区分 UDP 与 XDP 出口)，循环体 `run` (L170) 挂在 `RecordReceiver` (L69) 上；发往 socket 的出口是 `TransmitReceiver` (L70)。

`BroadcastStage` (L164) 是薄壳：错误分类 `Error` (L111)、`should_exit_on_error` (L197) 区分可恢复/致命、`Finalizer` (L148) 在 run 返回前用 Drop 恢复 slot 状态、`join` (L326) 收线程。真正的策略在 `StandardBroadcastRun` (L33，旧 duplicates run 已删）：

| 步骤 | 符号 | 说明 |
|---|---|---|
| 1 收组件 | `StandardBroadcastRun::run` L611 → `record` L652 | 从 bank/entry 通道收 `ReceiveResults` (L35) |
| 2 收尾上一 slot | `finish_prev_slot` L189 | slot 结束时补 tick、发 last shred |
| 3 切 shred | `component_to_shreds` L219 | entry/tick → data+coding shred（FEC 组按 wire-format 常量） |
| 4 父子链 | `get_chained_merkle_root_from_parent` L231 | Merkle 根跨 slot 链接，防未知父块 |
| 5 入队 | `insert` L511 | 进 batch（`keep_coalescing_entries` L59 控制 coalescing） |
| 6 广播 | `broadcast` L550 → `transmit` L641 | 逐 FEC 组算好 proof 后发给树上的 children |
| 7 度量 | `update_insertion_metrics` L541 / `update_transmit_metrics` L588 / `report_and_reset_stats` L597 | metrics 走 `BroadcastStats` trait |

黑名单机制：`is_broadcast_blacklisted` L110 / `blacklist_broadcast_slot` L114——slot 开始时若发现本地不是合法 leader（比如乱序收到该 slot 的 shred），本 slot 停止广播。`reinitialize_state` L127 处理 slot 边界重置。

## 3. 接收侧：sigverify → window → retransmit

装配全在 `core/src/tvu.rs`：

- `ShredFetchStage` (L27) 从 UDP/XDP 套接字收包，把 `PacketBatch` 打进 `fetch_receiver`（有 unisoned 去重与 repair nonce 附加，`a7e314452a`）。
- `spawn_shred_sigverify` (L320)（装配点 `core/src/tvu.rs` L373）传入 `fetch_receiver`、`verified_sender`、`retransmit_sender` 与 repair nonce 回查闭包（`core/src/tvu.rs` L379-387：用 `outstanding_repair_requests.fetch_metadata_for_nonce` 反查 repair 元数据）、`shred_sigverify_threads` (L132，默认 1）。
- `RetransmitStage::new` (L465）持有全部 retransmit sockets（`core/src/tvu.rs` L119）与可选 `turbine_xdp_sender`（L134）。
- `WindowService::new` (L456) 收 `verified_receiver`，把 completed data sets 递给 ReplayStage，repair 侧细节在 14 号篇。

### 3.1 sigverify：worker 池验签

入口 `run_shred_sigverify` (L385) 循环：收 batch → `ShredSigverifyWorkers::process_batches` (L274) → 结果分发。worker 池内部 `verify_batch` (L106) 对每包：

1. `get_slot_leaders` (L474) 从 leader schedule 查该 slot 的合法 leader；
2. 取 merkle 根（shred trailer 里带 root+proof；`test_sigverify_workers_merkle_root_matches_shred` L1088 锁死「sigverify 算出的根可被下游复用」，即 `985e19e2e9` 的优化）；
3. 验 leader 签名；merkle 变体先验 proof 再验签名，legacy 包直接验尾部签名；
4. `ShredDeduper` (L194，`dedup` L216）按 `ShredId` 去重——repair 包去重但不清签名前先走 `maybe_clear_retransmitter_signature` (L461)：retransmitter 会重签整包，须剥掉它的签名、对原始 leader 签名再验（`test_dedup_ignores_retransmitter_signature` L668）。

丢弃计数 `count_discards` (L499)；`ShredSigVerifyStats` (L522) 周期性上报。错误枚举 `ShredSigverifyError` (L53)。repair 包被 dedup 但不丢弃（`test_run_shred_sigverify_does_not_retransmit_repaired_shreds` L1224——repair 不重传，只进 window）。

零拷贝：`parse_verified_shred` (L185) 在 `Packet` 的字节上直接切片（`test_parse_verified_shred_bytes_packet_is_zero_copy` L862 锁死不复制）。

### 3.2 WindowService：插账本与补洞

`core/src/window_service.rs`（1223 行）消费 `verified_receiver`：把 shred 按 FEC 组攒齐、插 blockstore（经 `RetransmitSender` 同时喂 retransmit），凑齐整 slot 触发 `completed_data_sets_sender` → `CompletedDataSetsService` → ReplayStage。插账本复用 sigverify 已算的 merkle 根（`985e19e2e9`）。窗口/补洞策略与 blockstore 的交互见 14、19 号篇。`ledger/src/shred/filter.rs` 中 `ShredRecoveryContext`（L543）已不再持有 `retransmit_sender`（与转发路径解耦），新增 `stricter_shred_validation_from()`（L201）暴露 SIMDe-0504 首生效 slot，供 window 按 slot 判断是否走更严校验。

### 3.3 RetransmitStage：沿树转发

数据结构：`RetransmitNotifiers` (L122) 通知订阅者、`WorkerContext` (L127) worker 环境批处理收到的 shred。主流程 `retransmit_batch` (L290) → `retransmit_shred` (L369) → `get_retransmit_addrs` (L432，包装 `ClusterNodes::get_retransmit_addrs`) → 只向自己的 children 发（上游不会再收到自己发出去的）。去重由 3.1 的 `ShredDeduper` 在 sigverify 侧完成，retransmit 不再查重。度量：`RetransmitStats` (L102)，`maybe_submit` (L140)、`RetransmitSlotStats` (L88)，`process_stats_update` (L581）与独立 stats 线程。`RetransmitSocket` (L270) 包装 UDP/XDP。`join` (L534) 收线程。

**Alpenglow 相关**：turbine 只送 data shred（投票走 votor 自己的证书通道）；`FirstShred` 通知改由 blockstore 直发 votor（`46f6f158fe`），retransmit 不再承担该职责；MigrationStatus 判断已移除（`16aa83d905`）。

## 4. 树选主：cluster_nodes

`turbine/src/cluster_nodes.rs`（1097 行）把「谁是我的上游/下游」从 cluster_info 的散落逻辑收拢成一个类型族：

| 符号 | 位置 | 说明 |
|---|---|---|
| `ClusterNodes` | L78 | 一棵树在某个 epoch 的快照：节点列表 + 预计算的父子关系 |
| `ClusterNodes::new` | L206 | 由节点表构建（`new_cluster_nodes` L304） |
| `get_broadcast_peer` | L214 | 出块侧：我的广播 children |
| `get_retransmit_addrs` | L222 | 接收侧：我的重传 children 地址表 |
| `get_retransmit_parent` | L261 | 接收侧：我的上游（用于识别重复来源） |
| `get_nodes` | L333 | 拉节点、按 stake 排序 |
| `sort_and_dedup_nodes` | L380 | 排序去重 |
| `cmp_nodes_stake` | L391 | 按 stake 排序，stake 相同则 pubkey 决胜 |
| `ClusterNodesCache` | L95 | 按 epoch 缓存的 LRU，epoch 边界才重建 |
| `ClusterNodesCache::get` | L530 | 获取缓存的树 |
| `get_retransmit_peers` | L461 | 树构建原语 |
| `get_broadcast_protocol` | L613 | 获取广播协议 |
| `get_root_distance` | L618 | 获取到树根的距离 |
| `submit_metrics` | L159 | 度量 |
| `turbine_rng` | L201 | 树扰动随机源 |

树性质（测试锁死）：完整覆盖（`test_complete_cluster_coverage` L695）、往返一致（`test_get_retransmit_nodes_round_trip` L1015）、广播树与重传树一致性（`test_cluster_nodes_broadcast` L819 / `test_cluster_nodes_retransmit` L780）。`2d9e7875c5` 修了「无子节点不再自搅动」：叶子节点拿到空 children 后不再重复 shuffle。

## 5. 与上一版基准的差异（已删除组件）

| 组件 | 状态 | 依据 |
|---|---|---|
| 旧 `core/src/retransmit_stage.rs` | 已搬家 → `turbine/src/retransmit_stage.rs` | 提交 `175a6c1e5b` (rebased) 重构收拢 turbine 相关 |
| duplicates broadcast run | 已删除（`3fe0084b53` #17112） | 只剩 `StandardBroadcastRun` |
| 广播多宿主（双地址发送） | 已删除（`e4be3fd481` #16883） | `ContactInfo` 单 tvu 地址 |
| turbine 读 `MigrationStatus` | 已删除（`16aa83d905` #16931） | 迁移相位上收 votor（16 号篇） |
| `FirstShred` 经 retransmit 通知 votor | 已删除（`46f6f158fe` #16774） | blockstore 直发 |
| 旧 `core/src/window_service/` 目录 | 已并成单文件 `core/src/window_service.rs` | 行数从 536 → 1223 |

## 6. 衔接与阅读顺序

- **上游**：13 号篇（TPU）讲到 BankingStage 产 entry；15 号篇讲 BlockCreationLoop 把 entry 流喂给 `RecordReceiver`；本篇从 `BroadcastStage` 接棒。
- **下游**：14 号篇（TVU）的 WindowService/repair 细节与本篇 §3.2 相接；16 号篇的 Votor 消费 blockstore ready 信号。
- **格式**：wire-format 常量同时被 sigverify 与 `ledger/src/shred/merkle.rs` 使用；改 FEC 配置只动 `shred/wire-format/src/constants.rs` (L40-70)。

建议顺序：`turbine/src/lib.rs` → `turbine/src/cluster_nodes.rs` §4 → `turbine/src/sigverify_shreds.rs` §3.1 → `turbine/src/retransmit_stage.rs` §3.3 → `turbine/src/broadcast_stage.rs` + `turbine/src/broadcast_stage/standard_broadcast_run.rs` §2 → `shred/wire-format/` §1。

阅读时的验证点：`XdpSender` (L16) 只是 `net_utils::PinnedXdpSender` 的别名；`turbine_mode` 区分 XDP 与普通套接字路径。