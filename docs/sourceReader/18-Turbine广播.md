# 18 Turbine 广播

> 状态：已复核（HEAD 对齐）
> 生成日期：2026-08-15（首稿）
> 复核日期：2026-12-09（对照 `adrian @ a949e797668070e5493bca693c5f1e9fced8b161` 重写）
> 基准提交：`a949e797668070e5493bca693c5f1e9fced8b161`（当前 HEAD）
> 上一版基准：`edced10bf1f55b169ba72484804a39e5c3a891a1`（区间 1492 提交）
> 工作区：clean（仅 docs/sourceReader/ 与 scripts/sync.sh 未跟踪）
> 源码范围：`turbine/src/`（`lib.rs` 18 行、`broadcast_stage.rs` 673、`broadcast_stage/{broadcast_metrics,broadcast_utils,standard_broadcast_run}.rs`、`cluster_nodes.rs` 1097、`retransmit_stage.rs` 916、`sigverify_shreds.rs` 1321）、`ledger/src/shred.rs` 1431 与 `ledger/src/shred/**`、`shred/wire-format/src/{lib,kind,headers,error}.rs`、core 侧衔接 `core/src/tvu.rs` 780、`core/src/shred_fetch_stage.rs` 284、`core/src/window_service.rs` 536
> 生成方式：源码、测试、配置与部署资产静态核实（未运行测试）

> ⚠️ 重大变更（相对上一版基准）：①「duplicates broadcast run」已从 turbine 删除（`3fe0084b53` #17112），广播只剩 `StandardBroadcastRun` 一条路；②多宿主（multihoming，广播双地址）被移除（`e4be3fd481` #16883）；③turbine 不再读 `MigrationStatus`（`16aa83d905` #16931）——迁移相位判断已全部上收到 votor；④`FirstShred` 通知改由 blockstore 直发 votor，不再经 retransmit（`46f6f158fe` #16774）；⑤旧 `core/src/retransmit_stage.rs` 已搬家为 `turbine/src/retransmit_stage.rs`；⑥`cluster_nodes.rs` 全量承载树选择（`ClusterNodes` / `ClusterNodesCache`），旧散落在 cluster_info 里的邻居推算已收拢。

## 快速摘要

Turbine 是 Agave 的 shred 分发网络：出块侧把 entry 流切成 shred 沿「广播树」外推，接收侧把收到的 shred 验签、去重、插账本，再沿「重传树」转给下游。本篇讲这棵树的两侧：**发送（broadcast）**、**接收（sigverify → window → retransmit）**，以及两边共用的**树选主（cluster_nodes）**。

### 架构总览（生产视角）

```mermaid
flowchart TD
    subgraph Leader["出块侧（leader）"]
        BCL["BlockCreationLoop 切 entry"] --> BS["BroadcastStage（turbine/src/broadcast_stage.rs:164）"]
        BS --> SBR["StandardBroadcastRun（standard_broadcast_run.rs:33）"]
        SBR --> CN1["ClusterNodes::get_broadcast_peer（cluster_nodes.rs:214）"]
        CN1 --> TX["UDP / XDP 发送"]
    end
    subgraph Follower["接收侧（validator）"]
        UDP["UDP/XDP 收包"] --> SFS["ShredFetchStage（core/src/shred_fetch_stage.rs）"]
        SFS --> SV["spawn_shred_sigverify（sigverify_shreds.rs:320）"]
        SV -->|verified_sender| WS["WindowService（core/src/window_service.rs:163）"]
        SV -->|retransmit_sender| RS["RetransmitStage（retransmit_stage.rs:451）"]
        WS --> CDS["completed_data_sets → ReplayStage"]
        RS --> CN2["ClusterNodes::get_retransmit_addrs（cluster_nodes.rs:222）"]
        CN2 --> DOWN["下游邻居"]
    end
    TX -.同一棵树.-> UDP
```

### 核心调用序列（逐步逻辑）

1. 出块：`BroadcastStage::run`（broadcast_stage.rs:170）收 `RecordReceiver` 的 entry/tick 组件 → `StandardBroadcastRun::process_receive_results`（standard_broadcast_run.rs:329）→ `component_to_shreds`（:219）切 shred → `insert`（:511）进生成器 → `broadcast`（:550）→ `transmit`（:641）按 `get_broadcast_peer` 沿树发 children。
2. 接收：`ShredFetchStage` 把原始包递给 `spawn_shred_sigverify`（tvu.rs:373 装配）→ worker 池 `ShredSigverifyWorkers::process_batches`（sigverify_shreds.rs:274）验 merkle 根与签名 → 合格 shred 两路输出：`verified_sender`（→ WindowService 插账本）与 `retransmit_sender`（→ RetransmitStage 转发）。
3. 重传：`RetransmitStage::new`（retransmit_stage.rs:465，tvu.rs:362 装配）→ `retransmit_shred`（:369）→ `get_retransmit_addrs`（:432，内部走 `ClusterNodes`）→ 只发给自己的 children。
4. 修块缺口不走 turbine 树，走 repair（见 14 号篇）。

### 易错点与边界条件

- sigverify 对 repair 包做去重但**不丢弃**（`maybe_clear_retransmitter_signature` :461 清掉 retransmitter 签名再验原签名；测试 `test_sigverify_workers_repair_shreds_are_deduped_but_not_discarded` :1010）。
- worker panic 会被传播而不是静默吞掉（`test_sigverify_worker_panic_is_propagated` :709）。
- 广播黑名单：slot 中途 leader 变更时旧 leader 广播被拉黑（`is_broadcast_blacklisted` :110 / `blacklist_broadcast_slot` :114）。
- `StandardBroadcastRun::run`（:611）在错误路径上有 `Finalizer`（broadcast_stage.rs:148，Drop::drop :159）兜底恢复状态。
- 已删除的「duplicates run」与多宿主相关代码不要再找——HEAD 里只有 standard 一条路、单地址发送。

### 开发-生产对应（先生产后开发）

| 生产问题 | 源码位置 |
|---|---|
| 我的节点收不到某些 slot 的 shred | sigverify 丢弃计数（`count_discards` :499 / `ShredSigVerifyStats` :522）+ window 插入侧 |
| 出块节点广播卡顿 | `BroadcastStage::run` 的 channel 背压（`try_send_or_block` :77）+ `transmit` 耗时 metrics（broadcast_metrics.rs:17） |
| 树拓扑不均 | `ClusterNodesCache::get`（cluster_nodes.rs:529）缓存失效与 `get_nodes`（:333）的 stake 排序 |
| XDP 路径 | `turbine/src/lib.rs:12` `pub use solana_net_utils::PinnedXdpSender as XdpSender`；tvu.rs:134 `turbine_xdp_sender` |

## 目录

- [1. shred 与 wire-format：被广播的对象](#1-shred-与-wire-format被广播的对象)
- [2. 出块侧：BroadcastStage 与 StandardBroadcastRun](#2-出块侧broadcaststage-与-standardbroadcastrun)
- [3. 接收侧：sigverify → window → retransmit](#3-接收侧sigverify--window--retransmit)
- [4. 树选主：cluster_nodes](#4-树选主cluster_nodes)
- [5. 与上一版基准的差异（已删除组件）](#5-与上一版基准的差异已删除组件)
- [6. 衔接与阅读顺序](#6-衔接与阅读顺序)

---

## 1. shred 与 wire-format：被广播的对象

shred（削皮）是把 entry 流切成 ~1KB 包的最小分发单元。类型体系在 `ledger/src/shred.rs`：`pub enum ShredType`（:287，Data/Coding）、`pub enum Shred`（:449，按 Merkle/legacy 变体分发）、`ShredId(Slot, u32, ShredType)`（:471）做去重键。`Payload`（`shred/payload.rs`）是零拷贝包装（`dispatch!(pub fn payload(&self) -> &Payload)` :599 直接转调变体）。

`shred/wire-format/` 是本区间从 ledger 里拆出的**纯线格式 crate**（8 文件、525 行），只描述字节布局，不含业务：

| 符号 | 位置 | 说明 |
|---|---|---|
| `pub struct Data` / `pub struct Code` | `kind.rs:39` / `kind.rs:43` | 两种 shred 布局的零大小标记类型 |
| `pub struct CommonHeader` | `headers.rs:16` | 所有 shred 共有头部（slot/index/variant 等） |
| `pub struct DataHeader` / `CodeHeader` | `headers.rs:31` / `:42` | 各自扩展字段 |
| `pub struct ShredFlags(u8)` | `headers.rs:54` | 位标志（如 last in slot） |
| `pub fn peek_variant_byte` / `peek_header<K: ShredLayout>` | `headers.rs:58` / `:71` | 不反序列化整包直接偷看头部 |
| `pub enum ParseError` | `error.rs:5` | 解析错误全集 |
| `DATA_SHREDS_PER_FEC_BLOCK = 32` | `constants.rs:40` | FEC 组常量（FEC 配置从 wire-format 注入，`136f38a3a2`） |
| `SIZE_OF_COMMON_HEADER` 等常量族 | `constants.rs:61-76` | 编译期算出的各段尺寸；`SIZE_OF_TRAILER = Merkle 根 + 证明`（:70），resigned 变体多一个签名（:72） |

Merkle shred 的编解码在 `ledger/src/shred/merkle.rs`（2939 行）与 `merkle_tree.rs`（311 行）：每个 FEC 组内 32 data + 32 coding shred 共享一棵 Merkle 树，proof 让**任意单包**可独立验证归属。测试专用 resign 助手在 `merkle/resigned_for_tests.rs`（仅测试编译）。

**边界**：wire-format 不校验签名、不知道 leader；那些是 sigverify 的活。

## 2. 出块侧：BroadcastStage 与 StandardBroadcastRun

装配：`core/src/tpu.rs` 在 TPU 线程组里起 `BroadcastStage::new`（broadcast_stage.rs:234），循环体 `run`（:170）挂在 `RecordReceiver`（:69，来自 PohRecorder/BlockCreationLoop 的 entry 流）上；发往 socket 的出口是 `TransmitReceiver`（:70）。

`BroadcastStage`（broadcast_stage.rs:164）是薄壳：错误分类 `enum Error`（:111）、`should_exit_on_error`（:197）区分可恢复/致命、`Finalizer`（:148）在 run 返回前用 Drop 恢复 slot 状态、`join`（:326）收线程。真正的策略在 `StandardBroadcastRun`（standard_broadcast_run.rs:33，旧 duplicates run 已删）：

| 步骤 | 符号 | 说明 |
|---|---|---|
| 1 收组件 | `run`（:611）→ `record`（:652） | 从 bank/entry 通道收 `ReceiveResults`（broadcast_utils.rs:35） |
| 2 收尾上一 slot | `finish_prev_slot`（:189） | slot 结束时补 tick、发 last shred |
| 3 切 shred | `component_to_shreds`（:219） | entry/tick → data+coding shred（FEC 组按 wire-format 常量） |
| 4 父子链 | `maybe_update_parent_from_component`（:274）/ `parent_info_leaf`（:291）/ `get_chained_merkle_root_from_parent`（broadcast_utils.rs:231） | Merkle 根跨 slot 链接，防未知父块 |
| 5 入队 | `insert`（:511） | 进 batch（`keep_coalescing_entries` broadcast_utils.rs:59 控制 coalescing 到目标字节 `get_target_batch_bytes_default` :41） |
| 6 广播 | `broadcast`（:550）→ `transmit`（:641） | 逐 FEC 组算好 proof 后发给树上的 children |
| 7 度量 | `update_insertion_metrics`（:541）/ `update_transmit_metrics`（:588）/ `report_and_reset_stats`（:597） | metrics 走 `BroadcastStats` trait（broadcast_metrics.rs:3） |

黑名单机制：`is_broadcast_blacklisted`（:110）/`blacklist_broadcast_slot`（:114）——slot 开始时若发现本地不是合法 leader（比如乱序收到该 slot 的 shred），本 slot 停止广播。`reinitialize_state`（:127）处理 slot 边界重置。

`BroadcastSocket`（broadcast_stage.rs:344）区分 UDP 与 XDP 出口；`next_broadcast_leader_pubkey`（:350）+ `update_peer_stats`（:334）维护当前 leader 视图，供 metrics 与调试。

---

## 3. 接收侧：sigverify → window → retransmit

装配全在 `core/src/tvu.rs` 的 `Tvu::new`：

- `ShredFetchStage` 从 UDP/XDP 套接字收包，把 `PacketBatch` 打进 `fetch_receiver`（有 unisoned 去重与 repair nonce 附加，`a7e314452a`）。
- `spawn_shred_sigverify`（`turbine/src/sigverify_shreds.rs:320`；装配点 tvu.rs:373）传入 `fetch_receiver`、`verified_sender`、`retransmit_sender` 与 repair nonce 回查闭包（tvu.rs:379-387：用 `outstanding_repair_requests.fetch_metadata_for_nonce` 反查 repair 元数据）、`shred_sigverify_threads`（tvu.rs:132，默认 1）。
- `RetransmitStage::new`（`retransmit_stage.rs:465`；装配点 tvu.rs:362）持有全部 retransmit sockets（tvu.rs:119）与可选 `turbine_xdp_sender`（tvu.rs:134/370）。
- `WindowService::new`（`core/src/window_service.rs:163`；装配点 tvu.rs:418-441）收 `verified_receiver`，把 completed data sets 递给 ReplayStage，repair 侧细节在 14 号篇。

### 3.1 sigverify：worker 池验签

入口 `run_shred_sigverify`（sigverify_shreds.rs:385）循环：收 batch → `ShredSigverifyWorkers::process_batches`（:274）→ 结果分发。worker 池内部 `verify_batch`（:106）对每包：

1. `get_slot_leaders`（:474）从 leader schedule 查该 slot 的合法 leader；
2. 取 merkle 根（shred trailer 里带 root+proof；`test_sigverify_workers_merkle_root_matches_shred` :1088 锁死「sigverify 算出的根可被下游复用」，即 `985e19e2e9` 的优化）；
3. 验 leader 签名；merkle 变体先验 proof 再验签名，legacy 包直接验尾部签名；
4. `ShredDeduper`（retransmit_stage.rs:194，`dedup` :216）按 `ShredId` 去重——repair 包去重但不清签名前先走 `maybe_clear_retransmitter_signature`（:461）：retransmitter 会重签整包，须剥掉它的签名、对原始 leader 签名再验（`test_dedup_ignores_retransmitter_signature` :668）。

丢弃计数 `count_discards`（:499）；`WorkerStats`/`WorkerCounters`（:62/:90）经 `accumulate`/`add_batch` 汇总，`ShredSigVerifyStats::maybe_submit`（:541/:558）周期性上报。错误枚举 `ShredSigverifyError`（:53）。repair 包被 dedup 但不丢弃（`test_run_shred_sigverify_does_not_retransmit_repaired_shreds` :1224——repair 不重传，只进 window）。

零拷贝：`parse_verified_shred`（:185）在 `Packet` 的字节上直接切片（`test_parse_verified_shred_bytes_packet_is_zero_copy` :862 锁死不复制）。

### 3.2 WindowService：插账本与补洞

`core/src/window_service.rs`（536 行，旧目录已并成单文件）消费 `verified_receiver`：把 shred 按 FEC 组攒齐、插 blockstore（经 `RetransmitSender` 同时喂 retransmit），凑齐整 slot 触发 `completed_data_sets_sender` → `CompletedDataSetsService` → ReplayStage。插账本复用 sigverify 已算的 merkle 根（`985e19e2e9`）。窗口/补洞策略与 blockstore 的交互见 14、19 号篇。

### 3.3 RetransmitStage：沿树转发

数据结构：`RetransmitNotifiers`（:122）通知订阅者、`WorkerContext`（:127）worker 环境批处理收到的 shred。主流程 `retransmit_batch`（:290）→ `retransmit_shred`（:369）→ `get_retransmit_addrs`（:432，包装 `ClusterNodes::get_retransmit_addrs` cluster_nodes.rs:222 与 `get_retransmit_parent` :261）→ 只向自己的 children 发（上游不会再收到自己发出去的）。去重由 3.1 的 `ShredDeduper` 在 sigverify 侧完成，retransmit 不再查重。度量：`RetransmitStats`（:102，`maybe_submit` :140）、`RetransmitSlotStats`（:88，`record` :692/`submit` :709）、`process_stats_update`（:581）与独立 stats 线程（`StatsThreadContext` :539）。`RetransmitSocket`（:270）包装 UDP/XDP。`join`（:534）收线程。

**Alpenglow 相关**：turbine 只送 data shred（投票走 votor 自己的证书通道）；`FirstShred` 通知改由 blockstore 直发 votor（`46f6f158fe`），retransmit 不再承担该职责；MigrationStatus 判断已移除（`16aa83d905`）。


## 4. 树选主：cluster_nodes

`turbine/src/cluster_nodes.rs`（1097 行）把「谁是我的上游/下游」从 cluster_info 的散落逻辑收拢成一个类型族：

| 符号 | 位置 | 说明 |
|---|---|---|
| `pub struct ClusterNodes` | `cluster_nodes.rs:78` | 一棵树在某个 epoch 的快照：节点列表 + 预计算的父子关系 |
| `impl ClusterNodes · new` | `:206` | 由节点表构建（`new_cluster_nodes` :304） |
| `impl ClusterNodes · get_broadcast_peer` | `:214` | 出块侧：我的广播 children |
| `impl ClusterNodes · get_retransmit_addrs` | `:222` | 接收侧：我的重传 children 地址表 |
| `impl ClusterNodes · get_retransmit_parent` | `:261` | 接收侧：我的上游（用于识别重复来源） |
| `pub struct ClusterNodesCache` | `:95`（`get` :529，`new` :514） | 按 epoch 缓存的 `LruCacheOnce`（:93），epoch 边界才重建 |
| 自由函数 `get_nodes` / `sort_and_dedup_nodes` / `cmp_nodes_stake` | `:333` / `:380` / `:391` | 拉节点、按 stake 排序去重（stake 优先、pubkey 决胜） |
| `get_retransmit_peers` / `get_broadcast_protocol` / `get_root_distance` | `:461` / `:613` / `:618` | 树构建原语 |
| 辅助类型 `NodeId` / `ContactInfo` / `Node` | `:57` / `:67` / `:73` | 对 cluster_info 类型的本地视图（`From` 转换 :589-610） |
| `submit_metrics` / `turbine_rng` | `:159` / `:201` | 度量与树扰动随机源 |

树性质（测试锁死）：完整覆盖（`test_complete_cluster_coverage` :695）、往返一致（`test_get_retransmit_nodes_round_trip` :1015）、广播树与重传树一致性（`test_cluster_nodes_broadcast` :819 / `test_cluster_nodes_retransmit` :780）。`2d9e7875c5` 修了「无子节点不再自搅动」：叶子节点拿到空 children 后不再重复 shuffle。

## 5. 与上一版基准的差异（已删除组件）

| 组件 | 状态 | 依据 |
|---|---|---|
| 旧 `core/src/retransmit_stage.rs` | 已搬家 → `turbine/src/retransmit_stage.rs` | 文件地图实测（B 节） |
| duplicates broadcast run | 已删除（`3fe0084b53` #17112） | 只剩 `StandardBroadcastRun` |
| 广播多宿主（双地址发送） | 已删除（`e4be3fd481` #16883） | `ContactInfo` 单 tvu 地址 |
| turbine 读 `MigrationStatus` | 已删除（`16aa83d905` #16931） | 迁移相位上收 votor（16 号篇） |
| `FirstShred` 经 retransmit 通知 votor | 已删除（`46f6f158fe` #16774） | blockstore 直发 |
| 旧 `core/src/window_service/` 目录 | 已并成单文件 `core/src/window_service.rs` | B 节实测 |

## 6. 衔接与阅读顺序

- **上游**：13 号篇（TPU）讲到 BankingStage 产 entry；15 号篇讲 BlockCreationLoop 把 entry 流喂给 `RecordReceiver`；本篇从 `BroadcastStage` 接棒。
- **下游**：14 号篇（TVU）的 WindowService/repair 细节与本篇 §3.2 相接；16 号篇的 Votor 消费 blockstore ready 信号。
- **格式**：wire-format 常量同时被 sigverify 与 merkle.rs 使用；改 FEC 配置只动 `shred/wire-format/src/constants.rs`。

建议顺序：`turbine/src/lib.rs`（18 行）→ `cluster_nodes.rs` §4 → `sigverify_shreds.rs` §3.1 → `retransmit_stage.rs` §3.3 → `broadcast_stage.rs` + `standard_broadcast_run.rs` §2 → `shred/wire-format/` §1。

阅读时的验证点：`solana_turbine::XdpSender`（lib.rs:12）只是 `net_utils::PinnedXdpSender` 的别名；`turbine_mode`（tvu.rs:210/356）区分 XDP 与普通套接字路径。

## 7. 重新实现检查清单

- [ ] `ShredId(Slot, index, type)` 作去重键；repair 包去重但保留。
- [ ] merkle proof 每包独立验证；根跨 slot 链接（`get_chained_merkle_root_from_parent`）。
- [ ] sigverify 结果（根、leader）向下游复用，不二次计算。
- [ ] 广播黑名单按 slot 生效；slot 结束 `finish_prev_slot` 补尾。
- [ ] 重传只发 children；`ClusterNodesCache` 按 epoch 重建。
- [ ] FEC 组常量唯一来源是 wire-format crate。
