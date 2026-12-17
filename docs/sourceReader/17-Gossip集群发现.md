# 17 Gossip 集群发现

> 状态：已复核（HEAD 对齐）
> 生成日期：2026-08-15（本稿重校 2026-12-17）
> 基准提交：`cce236efca337cc2cc1590503a9ff66304c11878`（旧版基线 `edced10bf1f55b169ba72484804a39e5c3a891a1`）
> 复核日期：2026-12-17（对照 `adrian @ cce236efca337cc2cc1590503a9ff66304c11878` 重核）
> 源码范围：顶层 crate `gossip/src/**`（`cluster_info.rs`、`gossip_service.rs`、`crds*.rs`、`contact_info.rs`、`node.rs`、`crds_gossip_push.rs`、`crds_gossip_pull.rs`、`ping_pong.rs`、`protocol.rs`、`crds_data.rs`、`crds_value.rs`、`push_active_set.rs`、`received_cache.rs`、`sigverify_cache.rs`、`weighted_shuffle.rs`），以及 Validator / bootstrap / TVU / Turbine / Repair / Votor 的调用方
> 生成方式：源码、测试静态分析；**未运行任何测试**
> 上一版基准：`a949e797668070e5493bca693c5f1e9fced8b161`（gossip/ 顶层 crate 语义，含 Vote/EpochSlots/DuplicateShred CRDS 变体）

---

## 0. 相对旧基线 edced10b 的漂移结论

本节是整篇文档的「差异导航」。**凡与旧基线文档不一致处，以本节为准；已被删除的能力不得写成当前态。**

### 0.1 新增（HEAD 才有，必须写成当前态）

| 能力 | 位置 | 解决什么问题 |
|---|---|---|
| `CrdsValue::verify_with_cache` + `SigVerifyCache`（双 LRU：`VerifiedCrdsCache` + `VerifyingKeyCache`） | `gossip/src/sigverify_cache.rs` L10/L31/L59；`crds_value.rs` `verify_with_cache` L101 | 高速重复包验签：已验证哈希短路 + 缓存解压 Ed25519 公钥，避免每包重复 dalek 验签 |
| `gossip_responder` 支持 **XDP** 直发 | `gossip_service.rs` `GossipResponderSocket` L350 / `GossipXdpSender` L398 | 低延迟高吞吐发包路径，替代 UDP 栈；生产由 `--xdp-transmit` 注入 `gossip_xdp_sender` |
| `pull_request_budget` per-IP token bucket | `cluster_info.rs` `KeyedRateLimiter` L209 区 / `try_consume_pull_request_scan_budget` L1384 / 测试 L2334..2404 | 对等节点 pull 应答扫描的**分 IP 反熵预算**，防单个恶意对端耗尽 CPU |
| `EpochSpecs` trait（`gossip/src/epoch_specs.rs` L6）注入质押表 | `gossip_service.rs` `listen`/`gossip` 传 `epoch_specs.clone_box()`；`core/src/validator.rs:1390` `crate::epoch_specs::EpochSpecs::from(bank_forks)` | 从 bank_forks 实时拉当前 epoch 质押，支撑 push active-set 的 stake 分桶与 trim 保质押 |
| `Votor` datagram 端点（`votor/src/peer_list_updater.rs` L130） | `query_contact_infos(..., \|node\| node.alpenglow())` | **投票路径与 Gossip 解耦**：voter 地址不再走 CRDS `Vote` 值，而是 Votor 每 500ms 直接从 `ContactInfo.alpenglow`（`SOCKET_TAG_ALPENGLOW=13`）构建 datagram peer_list |

### 0.2 已删除（基线有、HEAD 无；只能写进「已移除能力的历史与对照」章节，同行含否定词）

- 已删除的 Gossip 模块：`gossip/src/epoch_slots.rs`（700 行）、`gossip/src/duplicate_shred.rs`（1223 行）、`gossip/src/duplicate_shred_handler.rs`（516 行）、`gossip/src/duplicate_shred_listener.rs`（132 行）、`gossip/src/restart_crds_values.rs`（585 行）、`gossip/src/harness.rs`、`gossip/src/wire_format_tests.rs`、`gossip/tests/conformance/` 全目录，以上均不再存在于仓库。
- 已删除的 core 侧文件：`core/src/cluster_info_vote_listener.rs`、`core/src/cluster_slots_service.rs`、`core/src/cluster_slots.rs`、`core/src/slot_supporters.rs`、`core/src/next_leader.rs`、`core/src/unfrozen_gossip_verified_vote_hashes.rs`，以上均不再存在于仓库。
- `CrdsData` 除 `ContactInfo`、`SnapshotHashes` 外全部降为 `Deprecated` 哨兵变体（`crds_data.rs` L35..34），反序列化被 `reject_deserialize!` 拒绝（`test_deprecated_values_fail_deserialization` L271）。
- `CrdsValueLabel` 只剩 `SnapshotHashes(Pubkey)` / `ContactInfo(Pubkey)` 两变体（`crds_value.rs` L82）。
- `crds_filter.rs:should_retain_crds_value`（L6..23）：仅 ContactInfo 与 SnapshotHashes 返回 true，其余全 false —— 即 **Gossip 不再传播 Vote / EpochSlots / LowestSlot / DuplicateShred 等任何投票或 slot 相关 CRDS 值**。
- `ClusterInfo` 已删方法：`push_lowest_slot`、`push_epoch_slots`、`push_vote_at_index`、`push_vote`、`get_votes`、`get_votes_with_labels`、`push_duplicate_shred`（基线行号见证据文件 §B）。

### 0.3 语义变更（注意）

- **`repair_peers()` 不再按 `LowestSlot.lowest <= slot` 过滤**（旧稿 §8.3/§19 说法过时）。HEAD 定义只要求「TVU UDP + serve_repair UDP 合法」（`cluster_info.rs` `repair_peers` L850）。
- **`wait_for_supermajority` 阈值**：当前代码在 `core/src/validator.rs`，`WAIT_FOR_SUPERMAJORITY_THRESHOLD_PERCENT = 80` 逻辑仍在，但不再依赖 CRDS Vote 值。
- 旧稿 §12.4 的「Vote/EpochSlots/DuplicateShred 需质押、Alpenglow 全 epoch 丢弃」表格已不成立 —— 这些变体已被 `should_retain_crds_value` 无条件拒绝，无 Alpenglow 条件分支。
- `ClusterInfo::push_message`（L737）目前只被 `push_snapshot_hashes`（L744）调用 —— 本地待推送值只剩 SnapshotHashes 一类。

### 0.4 未变的核心

- CRDS 表形状、ContactInfo overrides（outset/wallclock）、push/pull 双 overlay、Ping/Pong 地址验证、duplicate instance 自杀、restore/save contact-info.bin、shred version 过滤、每轮 `generate_new_gossip_requests` 编排 —— 语义基本不变，仍为当前态（见下文）。

---

## 快速摘要

### 架构总览（模块与依赖）

Gossip 是验证节点的**控制面**：在 UDP（或可选 XDP）上用 CRDS（Cluster Replicated Data Store）复制「小块链下元数据」。crate 是 `solana-gossip`（顶层 `gossip/`），运行对象是 `ClusterInfo` + `GossipService`。

**经过本轮重构，Gossip 只负责两件事：**

1. 让节点发现彼此的**协议端口**（`ContactInfo`）。
2. 让节点发现彼此**拥有的增量快照哈希**（`SnapshotHashes`）。

所有**投票、slot 状态、重复 shred 证明**相关的 CRDS 值（Vote / EpochSlots / LowestSlot / DuplicateShred）都已降为 `Deprecated` 哨兵并被 `should_retain_crds_value` 拒绝。投票路径改由 **Votor datagram 端点**承载：Votor 从 `ContactInfo.alpenglow`（`SOCKET_TAG_ALPENGLOW=13`）构建 datagram peer_list，与 Gossip CRDS 表无关。

依赖方向：

- **调用方**：`core/src/validator.rs` 在加载账本后创建 `ClusterInfo` 并启动 `GossipService`（`validator.rs:1390` 造 `EpochSpecs`、`:1474` 起服务）；`validator/src/commands/run/execute.rs` 的 bootstrap 会临时起一份 Gossip 只为找 RPC peer 下载 snapshot。TVU、TPU、Turbine、Repair、Votor 都**读** `ClusterInfo` 里的端口，但**不**把区块 payload 塞进 Gossip。
- **被调用方**：`streamer` 收发包，`solana-bloom` 做 pull 过滤器（经 `crds_gossip_pull`），`solana-sigverify`（rayon 池）验签。

### 核心调用序列（逐步逻辑）

以下用「一个节点加入集群 → CRDS push/pull → 其他节点如何得知其 TPU/votor/repair 地址」贯穿：

1. `execute.rs:execute` 用 `Node::new_with_external_ip`（`gossip/src/node.rs` L136）绑定全部协议套接字，把 CLI `--entrypoint` 变成 `ContactInfo::new_gossip_entry_point`（`contact_info.rs` L465）。
2. 若需加入已有集群，`bootstrap.rs` 临时 `ClusterInfo::new` + `GossipService::new`（`epoch_specs = None`），`restore_contact_info` 后 pull 出 RPC peer 下载 snapshot；bootstrap 返回后 `execute` 必须 `node.info.hot_swap_pubkey`（`contact_info.rs` L285）刷新 `outset`，防止自己被旧实例当 duplicate。
3. `Validator::new_with_exit` 写 shred version，调 `ClusterInfo::new`（`cluster_info.rs` L209，`assert_eq!(contact_info.pubkey(), &keypair.pubkey())`）→ `set_entrypoints`（L292）→ `restore_contact_info(ledger_path, contact_save_interval)`（L397）。
4. `GossipService::new`（`gossip_service.rs` L49）拉起六条线程：`solRcvrGossip` 收包、`solGossipConsum` 反序列化验签、`solGossipListen` 处理协议、`solGossip` 主动 push/pull、responder 发包（UDP 或 XDP）、`solGossipMetr` 打点。质押表经 `EpochSpecs`（`epoch_specs.rs` L6）注入。
5. 每个 gossip round（`GOSSIP_SLEEP_MILLIS=100`，`cluster_info.rs` L93）：`flush_push_queue` 把本地 `push_snapshot_hashes` 入队值插入 CRDS（L1020）→ `new_push_requests`（L1031，`crds_gossip_push` fanout 9）→ 每 `PULL_REQUEST_PERIOD=5` 轮 `new_pull_requests`（L971，Bloom 反熵）→ `generate_new_gossip_requests`（L1077）编排 → `process_entrypoints`（L1130）→ `handle_purge` / `trim_crds_table`（L1153/L1168）。
6. 收到 Push/PullResponse 时，若 `should_check_duplicate_instance` 且对端 `ContactInfo.outset` 更新，`ClusterInfo::process_packets`（L1752）返回 `GossipError::DuplicateNodeInstance`，`ClusterInfo::listen`（L2018）`process::exit(1)`。
7. 其他节点如何得知本节点地址：本节点 `ContactInfo` 通过 push（`Protocol::PushMessage`）与 pull 应答扩散到全网；对端在 **push 前先 Ping/Pong 验证 gossip 地址**（`verify_gossip_addr` L2193），通过后 `Crds::insert` 入库。对端随后可经 `ClusterInfo` 查询 API 拿到本节点各端口：
   - **TPU（交易入口）** → `tpu_peers()`（`cluster_info.rs` L882，过滤 TPU QUIC），转发交易另走 `lookup_contact_info(..., tpu_forwards(QUIC))`（`forwarding_stage.rs:122`）。
   - **TVU（shred 接收）** → `tvu_peers()`（L838），Turbine 用其建广播树。
   - **Repair 服务端** → `repair_peers()`（L850，TVU UDP + serve_repair UDP）。
   - **Votor 端点** → `query_contact_infos(..., alpenglow())`（`votor/src/peer_list_updater.rs:130`）。
   - **RPC** → `rpc_peers()`（L797，bootstrap 用）。

### 易错点与边界条件

- Gossip **不是**区块传输，也不再是投票传输。完整 shred 走 Turbine / Repair；投票走 Votor datagram。Gossip 只带 ContactInfo 与 SnapshotHashes。
- 同一 identity 跑两个进程：较新 `outset` 的实例会把旧实例挤出集群，旧实例 `process::exit(1)`。bootstrap 若忘了 `hot_swap_pubkey`，会把自己当成重复节点。
- `restore_contact_info` 跳过本机、entrypoint、shred version 不匹配条目；文件损坏只 warn，不中止启动。
- CRDS 按 `(Pubkey, CrdsValueLabel)` 存，不是「一个节点一条记录」。但当前 Label 只有 ContactInfo/SnapshotHashes，即每个节点至多两条。
- **ContactInfo 的 gossip 地址必须先过 Ping/Pong 才能入库**：未 pong 过的值先不进表，同时回 ping。这就是「先看见包、后承认节点」的延迟来源。
- pull 请求会消耗 per-IP scan budget；耗尽则丢请求。通道满了用 `EvictingSender` 丢旧 batch，不是阻塞。
- 反序列化时**默认拒绝 Deprecated 变体**（`reject_deserialize!`），所以即使旧节点发了 Vote/EpochSlots 包，也会在 consume 阶段被丢弃。

---

## 目录

- [1. Why：为什么需要独立的控制面](#1-why为什么需要独立的控制面)
- [2. 术语与边界](#2-术语与边界)
- [3. crate 地图](#3-crate-地图)
- [4. 先读测试：行为契约](#4-先读测试行为契约)
- [5. 运行入口：Validator 如何调用 Gossip](#5-运行入口validator-如何调用-gossip)
- [6. ClusterInfo::new 与对象所有权](#6-clusterinfonew-与对象所有权)
- [7. GossipService::new 线程模型](#7-gossipservicenew-线程模型)
- [8. ContactInfo 与协议端口](#8-contactinfo-与协议端口)
- [9. Node：套接字如何绑定并写进 ContactInfo](#9-node套接字如何绑定并写进-contactinfo)
- [10. CRDS 数据模型](#10-crds-数据模型)
- [11. 线协议 Protocol](#11-线协议-protocol)
- [12. Push vs Pull](#12-push-vs-pull)
- [13. Ping / Pong 地址验证](#13-ping--pong-地址验证)
- [14. Entrypoint 发现](#14-entrypoint-发现)
- [15. Duplicate instance 检查](#15-duplicate-instance-检查)
- [16. restore_contact_info 与落盘](#16-restore_contact_info-与落盘)
- [17. 已移除能力的历史与对照](#17-已移除能力的历史与对照)
- [18. 谁消费 Gossip](#18-谁消费-gossip)
- [19. 关键调用关系表](#19-关键调用关系表)
- [20. 失败路径、并发与可观测性](#20-失败路径并发与可观测性)
- [21. 测试如何覆盖](#21-测试如何覆盖)
- [22. 源码阅读建议顺序](#22-源码阅读建议顺序)
- [23. 从零重实现清单](#23-从零重实现清单)
- [24. 源码索引](#24-源码索引)

---

## 1. Why：为什么需要独立的控制面

验证节点必须同时知道三件事，但它们的体积和时效完全不同：

1. **对端把哪个 UDP/QUIC 端口开给 Gossip / TPU / TVU / Repair / RPC / Alpenglow。** 这是发现，不是共识。
2. **谁有哪份 snapshot。** 这是启动与恢复时要尽快扩散的元数据，单条只有几百字节。
3. **完整区块 shred / 投票 datagram。** 这是数据面，每 slot 数 MB，必须走 Turbine 树和 Repair / Votor datagram。

如果把 3 塞进 Gossip，控制面会立刻被 payload 淹没，且无法做 fanout=9 的 stake 加权推送。`cluster_info.rs` 模块头注释写得很直白：CRDS 只支持「Pubkey → 带版本的结构体」，合并策略永远取较新版本。

因此设计拆成：

| 平面 | 载体 | 典型大小 | 本篇是否覆盖 |
|---|---|---|---|
| 控制面 | Gossip UDP + CRDS | 单包 ≤ `PACKET_DATA_SIZE`（约 1232 字节量级） | 是 |
| 数据面 | Turbine shred / Repair | shred ~1228 字节 × 很多 | 否，见 18 |
| 交易面 | TPU QUIC | 交易 | 否 |
| 投票面 | Votor datagram（BLS） | 见 votor 篇 | 否 |

**本轮重构后**，Gossip 连「看起来像共识的旁路」（Vote / EpochSlots / DuplicateShred 传播）也彻底移除了：投票意图由 Votor datagram 端点承载（从 `ContactInfo.alpenglow` 解析 voter 地址），Gossip 回归纯发现。

---

## 2. 术语与边界

| 术语 | 代码实体 | 含义 |
|---|---|---|
| CRDS | `gossip/src/crds.rs:Crds`（L68） | 本机的复制表：`CrdsValueLabel → VersionedCrdsValue` |
| CRDS 值 | `crds_value.rs:CrdsValue`（L35） | 签名 + `CrdsData` + 哈希（哈希不在线上，反序列化时手算 L251） |
| Label | `crds_value.rs:CrdsValueLabel`（L82） | 表键，当前仅 `SnapshotHashes(pubkey)` / `ContactInfo(pubkey)` 两变体 |
| ContactInfo | `contact_info.rs:ContactInfo`（L99） | 节点身份、`outset`、shred version、各协议端口（TLV 扩展） |
| outset | `ContactInfo.outset` | 进程创建时的微秒时间戳，用来识别重复实例 |
| Push | `crds_gossip_push.rs:CrdsGossipPush`（L56） | Plumtree 风格主动推送，fanout 9 |
| Pull | `crds_gossip_pull.rs:CrdsGossipPull`（L273） | Bloom 过滤器反熵，补 push 漏掉的值 |
| Prune | `Protocol::PruneMessage` | 告诉对端「别再把某 origin 推给我」 |
| Entrypoint | `ClusterInfo.entrypoints` | 启动时已知的 gossip 地址；pubkey 初始为 `Pubkey::default()` |
| Spy 节点 | `ClusterInfo::is_spy_node`（L868） | 缺 TPU QUIC / gossip / TVU UDP 任一有效地址 |
| Ping/Pong | `ping_pong.rs` | 验证「这个 socket 背后真的握有对应 pubkey」 |
| SnapshotHashes | `SnapshotHashes` 变体 | 节点拥有的 full/incremental 快照哈希，增量最多 25 条 |
| Deprecated 变体 | `crds_data.rs` L35..34 | Vote / EpochSlots / LowestSlot / DuplicateShred 等 12 个哨兵，拒绝反序列化 |

**必须保持的行为契约：** 验签（含 sigverify 缓存）、shred version 过滤、duplicate instance 自杀、ContactInfo 按 `outset` 覆盖、push 的 wallclock 窗口、pull 的 Bloom 反熵、Deprecated 变体拒绝入库。

**可以替换的实现：** Bloom 参数、fanout 数字、通道容量、落盘格式、metrics 线程、XDP 发送路径、scan budget 参数。

---

## 3. crate 地图

`gossip/src/lib.rs`（38 行）导出的全部模块：

| 模块 | 可见性 | 职责 |
|---|---|---|
| `cluster_info` | pub | 运行时门面：表、入口、push/pull 编排、对下游的查询 API |
| `gossip_service` | pub | 线程宿主：收包 / 消费 / listen / gossip / responder / metrics；含 XDP responder |
| `contact_info` | pub | ContactInfo 线格式、端口 tag、duplicate/overrides、TLV 扩展 |
| `node` | pub | 绑定真实 UDP/QUIC 套接字，填 `ContactInfo` 与 `Sockets` |
| `crds` | pub | CRDS 表、insert/overrides、trim/purge、按类型索引 |
| `crds_data` | pub | `CrdsData` 枚举（仅 ContactInfo/SnapshotHashes 活跃） |
| `crds_value` | pub | 签名包装与 `CrdsValueLabel` |
| `crds_gossip` | pub | 把 push + pull 绑在一起的 `CrdsGossip`（L36） |
| `crds_gossip_push` | pub | push overlay、active set、received cache |
| `crds_gossip_pull` | pub | pull overlay、Bloom filter、超时 |
| `crds_shards` | pub | 按哈希分片，加速 pull 扫描 |
| `crds_filter` | crate | 方向过滤器（ContactInfo/SnapshotHashes 放行） |
| `crds_entry` | pub | `Crds::get` 的类型投影 |
| `protocol` | crate | `Protocol` 六种消息、包大小上限 |
| `ping_pong` | pub | Ping/Pong 与 `PingCache` |
| `push_active_set` | crate | stake 分桶的 push 目标集 |
| `received_cache` | crate | 记录「谁把某 origin 推给我」以便 prune |
| `epoch_specs` | pub | `EpochSpecs` trait：质押表 |
| `cluster_info_metrics` | pub | datapoint |
| `contact_info_notifier` | pub | 可选 Geyser 通知（含 alpenglow） |
| `gossip_error` / `crds_gossip_error` | pub | 错误枚举 |
| `weighted_shuffle` | pub | 加权洗牌 |
| `sigverify_cache` | crate | 验签缓存（双 LRU） |
| `tlv` | crate | ContactInfo 扩展 TLV |

**已删模块**：`epoch_slots`、`duplicate_shred`、`duplicate_shred_handler`、`duplicate_shred_listener`、`restart_crds_values`、`harness`、`wire_format_tests`、`gossip/tests/conformance/` —— 见 [17 已移除能力](#17-已移除能力的历史与对照)。

集成测试在 `gossip/tests/{gossip,crds_gossip}.rs`。

---

## 4. 先读测试：行为契约

按技能要求，实现细节之前先看测试告诉了什么。本任务**未运行**这些测试，只做静态对照，仅列出 `#[cfg(test)]` 用例名与行号。

### 4.1 `gossip/tests/gossip.rs`：真实 UDP 上的收敛

辅助函数 `test_node`（L118 区）的构造顺序就是生产路径的缩小版：

1. `Node::new_localhost_with_pubkey`
2. `ClusterInfo::new(contact_info, keypair, SocketAddrSpace::Unspecified)`
3. `GossipService::new(..., should_check_duplicate_instance = true, epoch_specs = None)`

`run_gossip_topo`（同文件）的成功条件：所有节点 `gossip_peers().len()` 之和接近 `n(n-1)`。三种初始拓扑：

| 测试 | 行号 | 拓扑 | 断言 |
|---|---|---|---|
| `gossip_ring` | 118 | 40 节点环：只把邻居 ContactInfo `insert_info` 给下一跳 | 最终全网互相看见 |
| `gossip_star` | 152 | 10 节点星：所有叶子插入中心 | 收敛 |
| `gossip_rstar` | 171 | 10 节点反星：所有叶子拿到中心 ContactInfo | 收敛 |
| `cluster_info_retransmit` | 190 | 三节点收敛后，用 **TVU UDP** 套接字 `retransmit_to` | 发送者收不到自己的包，另外两人收到。证明 Gossip 发现的是 TVU 端口，**重传本身不是 Gossip 消息** |
| `gossip_ring_large` | 136 | `#[ignore]` 大规模 | — |

`cluster_info_retransmit` 是这篇最重要的边界测试：它从 `ClusterInfo` 取 `tvu_peers`，把自定义 `Packet` 发到 **TVU 端口**。Gossip 只负责「告诉你对端 TVU 在哪」，不负责搬这条 packet。

### 4.2 `gossip/tests/crds_gossip.rs`：无 UDP 的 push/pull 模拟器

用内存里的 `CrdsGossip` 模拟 star / rstar / ring：

| 测试 | 行号 | 覆盖 |
|---|---|---|
| `test_star_network_pull_50` / `test_star_network_pull_100` | 663 / 670 | 仅 pull 也能从星形收敛 |
| `test_star_network_push_star_200` | 677 | push+pull，200 节点星，收敛阈值 0.9 |
| `test_star_network_push_rstar_200` | 684 | `#[ignore]` |
| `test_star_network_push_ring_200` | 691 | 环形 |
| `test_connected_staked_network` | 702 | `#[ignore]` |
| `test_prune_errors` | 762 | prune 的 destination / timeout |

模拟器证明：**push 负责新鲜值的快速扩散，pull 负责补洞**；拓扑不连通时，只要有一条发现边，反熵最终能填满表。`dedup_gossip_addresses`（`crds_gossip.rs`）会按 gossip 地址去重，所以测试必须给每个节点不同端口。

### 4.3 模块内单测（实现前应对照的契约）

| 文件 | 代表性测试（行号） | 契约 |
|---|---|---|
| `contact_info.rs` | `test_check_duplicate` L1051、`test_new_gossip_entry_point` L759、`test_set_and_remove_alpenglow` L1036 | 同 pubkey + 更大 `outset` ⇒ duplicate；`hot_swap_pubkey` 刷新 outset；alpenglow 可设可删 |
| `cluster_info.rs` | `test_cluster_info_new` L2604、`test_save_restore_contact_info_round_trip` L2624、`test_append_entrypoint_to_pulls` L2822、`test_pull_from_entrypoint_if_not_present` L2979、`test_process_entrypoint_without_adopt_shred_version` L3149、`test_repair_peers` L3133、`test_tvu_peers_and_stakes` L2941、pull scan budget 三则 L2334/2342/2348 | `new` 后本机已在表；restore 能找回；未见过 entrypoint 时强制 pull 且不采用其 shred version；repair peer 需 TVU+serve_repair；per-IP budget 隔离 |
| `crds.rs` | `test_insert` L841、`test_update_old`/`test_update_new` L938/953、`test_label_order` L1719[panic]、`test_filter_bitmask_excludes_deprecated` L1744 | wallclock 较新或哈希更大才覆盖；ContactInfo 走 outset；Deprecated 变体被索引过滤 |
| `crds_gossip_push.rs` | `test_process_push_old_version` L360、`test_process_push_timeout` L382、`test_process_prune` L539 | 超时窗口外 push 忽略；prune 门槛 |
| `crds_gossip_pull.rs` | `test_new_pull_request` L1023、`test_generate_pull_responses` L1182、`test_process_pull_request_response` L1221、filter 一组 | 过期值进 failed_inserts；Bloom 掩码 |
| `protocol.rs` | `test_push_message_max_payload_size` L449、`test_pull_response_max_payload_size` L458、`test_protocol_sanitize` L646、prune sign/verify 一组 L673..739 | 包大小上限；PruneData 前缀隔离 |
| `crds_data.rs` | `test_deprecated_values_fail_deserialization` L271 | Deprecated 变体反序列化失败 |
| `crds_value.rs` | `test_verify_with_cache` L280、`test_serialize_round_trip` L391 | 验签缓存命中；wincode 往返 |
| `gossip_service.rs` | `test_exit` L467、`test_gossip_services_spy` L489 | exit 停止；spy 节点工厂 |
| `node.rs` | `test_tpu_forwards_quic_uses_correct_port` L328 | 转发 QUIC 端口 |
| `ping_pong.rs` | `test_ping_pong` L358、`test_ping_cache` L375、`test_expired_pong_returns_check_false` L671 | pong 过期则 check false |

完整 42 行清单见 `docs/sourceReader/.progress/evidence/17-gossip.md` §L。

---

## 5. 运行入口：Validator 如何调用 Gossip

完整进程生命周期见 [02-运行入口与生命周期.md](02-运行入口与生命周期.md)。这里只追踪 Gossip 相关的真实调用。

### 5.1 CLI 层绑定端口、组装 entrypoint

```text
execute
  → Node::new_with_external_ip(identity, NodeConfig)      // node.rs L136
  → ContactInfo::new_gossip_entry_point(entrypoint_addr)  // pubkey = default
  → 可选 bootstrap（临时 Gossip）
  → node.info.hot_swap_pubkey(identity)                   // 刷新 outset
  → Validator::new_with_exit(..., cluster_entrypoints, node, ...)
```

`NodeConfig` 来自 `--gossip-port`、`--dynamic-port-range`、`--advertised-ip`、`--public-tpu-address` 等。

### 5.2 Bootstrap 里的临时 Gossip

`validator/src/bootstrap.rs` 在正式 `Validator` 起来之前，用 **只有 gossip 地址** 的 `ClusterInfo::gossip_contact_info`（`cluster_info.rs` L2065）起一份服务：

| 参数 | bootstrap 取值 | 正式 Validator 取值 |
|---|---|---|
| ContactInfo | 仅 gossip 端口 + shred version | `node.info` 全端口 |
| `epoch_specs` | `None` | `Some(Box<dyn EpochSpecs>)`（`validator.rs:1390`） |
| `restore_contact_info` 的 save interval | `0`（不周期保存） | `config.contact_save_interval`（默认 60s） |
| `xdp_sender` | `None` | 可能有（`--xdp-transmit` 的 gossip 组件） |
| `stats_reporter_sender` | `None` | `Some` |
| 目的 | `cluster_info.rpc_peers()` 找 snapshot RPC | 长期控制面 |

bootstrap 结束后会 `shutdown_gossip_service`。若身份有质押，bootstrap 推上去的 ContactInfo 会在集群里多活一段时间；所以 `execute` 在调用 `Validator::new_with_exit` 前执行 `hot_swap_pubkey`，让正式实例的 `outset` 更新，覆盖 bootstrap 那条。

### 5.3 `Validator::new_with_exit` 正式路径

顺序（`core/src/validator.rs`）：

1. 计算 `shred_version`，`node.info.set_shred_version` + `set_wallclock`。
2. `ClusterInfo::new(node.info.clone(), identity_keypair, socket_addr_space)`（`cluster_info.rs` L209）。
3. 可选 `set_trim_keep_pubkeys(known_validators)`（L298）、`set_contact_debug_interval`（L248）。
4. `set_entrypoints(cluster_entrypoints)`（L292）。
5. `restore_contact_info(ledger_path, config.contact_save_interval)`（L397）。
6. 可选 Geyser `set_contact_info_sender`（L312）。
7. 造 `EpochSpecs`（`validator.rs:1390` `crate::epoch_specs::EpochSpecs::from(bank_forks)`），之后才启动 RPC 等服务；**GossipService 在 RPC 之后、wait_for_supermajority 之前**：

```text
GossipService::new(                              // validator.rs:1474
    &cluster_info,
    Some(epoch_specs),                           // Box<dyn EpochSpecs>
    node.sockets.gossip,
    gossip_xdp_sender,                           // --xdp-transmit
    config.gossip_validators.clone(),
    config.should_check_duplicate_instance,      // 默认 true
    Some(stats_reporter_sender),
    exit.clone(),
)
```

8. `wait_for_supermajority` 用 `tvu_peers` 里 wallclock 足够新的节点，对照 `bank.vote_accounts()` 算在线质押百分比，阈值 `WAIT_FOR_SUPERMAJORITY_THRESHOLD_PERCENT = 80`。这是 **Gossip 发现 → 启动门闩**，不是出块。

关闭时 `Validator::join` 会 `gossip_service.join()`；02 指出 join 前会 `drop(cluster_info)` 以打破 `Arc` 循环。

```mermaid
sequenceDiagram
    participant Execute as execute.rs
    participant Boot as bootstrap.rs
    participant Val as Validator::new_with_exit
    participant CI as ClusterInfo
    participant GS as GossipService

    Execute->>Execute: Node::new_with_external_ip
    Execute->>Boot: 若有 entrypoint
    Boot->>CI: ClusterInfo::new + restore + set_entrypoints
    Boot->>GS: GossipService::new(epoch_specs=None)
    Boot-->>Execute: rpc_peers 下载 snapshot
    Execute->>Execute: hot_swap_pubkey
    Execute->>Val: new_with_exit
    Val->>CI: ClusterInfo::new
    Val->>CI: set_entrypoints + restore_contact_info
    Val->>GS: GossipService::new(epoch_specs=Some)
    Val->>Val: wait_for_supermajority 读 tvu_peers
```

---

## 6. ClusterInfo::new 与对象所有权

```text
ClusterInfo::new(contact_info, keypair, socket_addr_space)   // cluster_info.rs L209
```

不变量：`assert_eq!(contact_info.pubkey(), &keypair.pubkey())`（L210）。

构造后立即 `refresh_my_gossip_contact_info()`（L896）：把本机 `ContactInfo` 签成 `CrdsValue`，以 `GossipRoute::LocalMessage` 插入 CRDS。因此节点启动瞬间表里至少有自己。

| 字段 | 类型 | 谁写谁读 |
|---|---|---|
| `gossip` | `CrdsGossip` | listen/gossip 线程写表；TVU/TPU/RPC 读 |
| `keypair` | `ArcSwap<Keypair>` | Admin RPC 换身份时 `set_keypair`（L450） |
| `entrypoints` | `RwLock<Vec<ContactInfo>>` | `set_entrypoints`；pull 循环读 |
| `known_validators` | `OnceLock<HashSet<Pubkey>>` | trim 时永不删除；只能 set 一次 |
| `my_contact_info` | `RwLock<ContactInfo>` | refresh / hot_swap / 改端口 |
| `ping_cache` | `Mutex<PingCache<32>>` | TTL 1280s，容量 126976（L132） |
| `pull_request_budget` | `KeyedRateLimiter<IpAddr>` | 应答 pull 扫描的 per-IP 预算 |
| `local_message_pending_push_queue` | `Mutex<Vec<CrdsValue>>` | `push_snapshot_hashes` 先入队，gossip 轮次 `flush_push_queue`（L1020） |
| `contact_info_path` / `contact_save_interval` | 路径 + ms | `restore_contact_info` 写入；0 = 不保存 |
| `socket_addr_space` | `SocketAddrSpace` | 过滤 loopback / 私网等 |
| `sigverify_cache` | `SigVerifyCache` | consume 线程验签 |
| `outbound_budget` | `DataBudget` | pull 应答字节预算 |

`ClusterInfo` 本身被 `Arc` 持有，`Validator`、`Tpu`、`Tvu`、`GossipService` 线程、Admin RPC、Votor 共享同一份。

---

## 7. GossipService::new 线程模型

`gossip_service.rs` 文件头称自己是 “network control plane”。`GossipService` 只持有 `Vec<JoinHandle<()>>`。`new`（L49）的六条线程：

```mermaid
flowchart LR
    UDP["UDP gossip sockets / 可选 XDP"] --> Recv["solRcvrGossip<br/>streamer::receiver"]
    Recv -->|"EvictingSender 256 (GOSSIP_INGRESS)"| Cons["solGossipConsum<br/>start_socket_consume_thread"]
    Cons -->|"EvictingSender 4 (CHANNEL_CONSUME)"| Listen["solGossipListen<br/>run_listen / process_packets"]
    Listen --> RespQ["response channel 4096 (GOSSIP_CHANNEL)"]
    Gossip["solGossip<br/>ClusterInfo::gossip 循环"] --> RespQ
    RespQ --> Resp["Gossip responder<br/>UDP 或 XDP"]
    Metrics["solGossipMetr 每 2s"] --> Stats["submit_gossip_stats"]
```

| 线程名 | 创建位置 | 循环体 | 失败时 |
|---|---|---|---|
| `solRcvrGossip` | `gossip_service.rs:69` `streamer::receiver` | 从 `gossip_socket` 收包，1ms coalesce | 随 `exit` 退出 |
| `solGossipConsum` | `cluster_info.rs:1864` `start_socket_consume_thread` / `run_socket_consume` | `deserialize_protocol` → `sanitize` → `should_retain_crds_value(Ingress)` → `protocol.verify(sigverify_cache)` | Recv/Send 断开则 break |
| `solGossipListen` | `cluster_info.rs:2018` `listen` | `process_packets`（L1752） | `DuplicateNodeInstance` → `process::exit(1)` |
| `solGossip` | `cluster_info.rs:1190` `gossip` | 每 `GOSSIP_SLEEP_MILLIS=100` 一轮 | 只看 `exit` |
| responder | `run_responder`（`gossip_service.rs`） | 把 `PacketBatch` 发出（`GossipResponderSocket` L350 UDP/XDP） | 通道断开退出 |
| `solGossipMetr` | `gossip_service.rs:113` | 每 2s `submit_gossip_stats` | `exit` |

通道一律 `EvictingSender`：ingress `GOSSIP_INGRESS_CHANNEL_CAPACITY=256`、consume `CHANNEL_CONSUME_CAPACITY=4`、响应 `GOSSIP_CHANNEL_CAPACITY=4096`。满了丢最旧 batch 并累加 `gossip_packets_dropped_count`。这是背压策略：**控制面丢包优于阻塞数据面**。

`epoch_specs`（`Box<dyn EpochSpecs>`）经 `clone_box()` 同时传给 `listen`（L87）与 `gossip`（L94）线程 —— 它们通过 `current_epoch_staked_nodes()` 拿当前质押表，供 push active-set 分桶与 trim。

`discover_peers`（L171）/ `spy`（L243）/ `make_node`（L314）是给 `gossip-cli` 和测试用的 spy/gossip 节点工厂，生产 `agave-validator` 不走它们。

---

## 8. ContactInfo 与协议端口

`ContactInfo` 是 CRDS 里**仅剩的两个活跃值之一**（另一个是 SnapshotHashes），也是 Turbine / TPU / Repair / Votor 找对端的唯一目录。

### 8.1 字段

`contact_info.rs` L99：

| 字段 | 线格式 | 作用 |
|---|---|---|
| `pubkey` | 32B | 节点 identity |
| `wallclock` | varint u64 | 刷新时间；push 超时窗口用它 |
| `outset` | u64 微秒 | 实例创建时间；duplicate 检测 |
| `shred_version` | u16 | 硬分叉/集群标识；不匹配的值会被丢 |
| `version` | `solana_version::Version` | 软件版本 |
| `addrs` | short_vec `IpAddr` | 去重后的 IP 表 |
| `sockets` | short_vec `SocketEntry{key,index,offset}` | 端口用相对 offset 编码（`SocketEntry` L128） |
| `extensions` | TLV（`define_tlv_enum!(Extension{})` L146，当前零变体） | 向前兼容；未知 type 跳过 |
| `cache` | 不序列化 | 反序列化后填好的 `SocketAddr[14]`（`SOCKET_CACHE_SIZE` L53） |

`SocketEntry.offset` 是相对**上一条** entry 的端口差，不是绝对端口。反序列化时累加 offset，再用 `addrs[index]` 拼出 `SocketAddr`，通过 `sanitize_socket` 才写入 cache。线格式→`ContactInfoLite::TryFrom`（L563）。

### 8.2 端口 tag（`contact_info.rs` L38..51）

| tag 常量 | 访问器 | 谁用 |
|---|---|---|
| `SOCKET_TAG_GOSSIP = 0` | `gossip()` | Gossip 收发 |
| `SOCKET_TAG_SERVE_REPAIR_QUIC = 1` | `serve_repair(QUIC)` | 当前实现写占位端口 1（not in use） |
| `SOCKET_TAG_RPC = 2` | `rpc()` | bootstrap / RPC 发现 |
| `SOCKET_TAG_RPC_PUBSUB = 3` | `rpc_pubsub()` | |
| `SOCKET_TAG_SERVE_REPAIR = 4` | `serve_repair(UDP)` | Repair 服务端（`repair/serve_repair.rs`） |
| `SOCKET_TAG_TPU = 5` | `tpu(UDP)` | **占位**（端口 1，not in use） |
| `SOCKET_TAG_TPU_FORWARDS = 6` | `tpu_forwards(UDP)` | 占位（not in use） |
| `SOCKET_TAG_TPU_FORWARDS_QUIC = 7` | `tpu_forwards(QUIC)` | 转发交易（`forwarding_stage.rs:122`） |
| `SOCKET_TAG_TPU_QUIC = 8` | `tpu(QUIC)` | 交易入口（`tpu_peers`） |
| `SOCKET_TAG_TPU_VOTE = 9` | `tpu_vote(UDP)` | 占位（not in use） |
| `SOCKET_TAG_TVU = 10` | `tvu(UDP)` | shred 接收；Turbine 用这个 |
| `SOCKET_TAG_TVU_QUIC = 11` | `tvu(QUIC)` | not in use |
| `SOCKET_TAG_TPU_VOTE_QUIC = 12` | `tpu_vote(QUIC)` | not in use |
| `SOCKET_TAG_ALPENGLOW = 13` | `alpenglow()` | Votor datagram 端点（`votor/src/peer_list_updater.rs:130`） |

生产绑定见下一节。测试用 `ContactInfo::new_localhost`（L478）把这些端口固定在 8000 附近。

### 8.3 查询 API（ClusterInfo 对下游）

| 方法 | 过滤条件 | 调用方 |
|---|---|---|
| `gossip_peers`（L826） | 有效 gossip 地址 | 测试收敛、部分工具 |
| `tvu_peers`（L838） | 有效 TVU UDP | Turbine、wait_for_supermajority、retransmit 测试 |
| `tpu_peers`（L882） | 有效 TPU QUIC | 交易入口 |
| `repair_peers`（L850） | TVU UDP + serve_repair UDP（**无 LowestSlot 过滤**） | Repair（`repair/serve_repair.rs:1893`） |
| `rpc_peers`（L797） | 有效 RPC | bootstrap |
| `all_peers`（L811） | 全部 ContactInfo + local_timestamp | spy / discover |
| `query_contact_infos`（L499） | 按 pubkey 批查自定义字段 | Votor（`alpenglow`）、转发（`tpu_forwards`) |
| `lookup_contact_info_by_gossip_addr`（L516） | 按 gossip 地址查 | entrypoint 回填 |

`is_spy_node`（L868）：TPU QUIC、gossip、TVU UDP 任一无效即 spy。

---

## 9. Node：套接字如何绑定并写进 ContactInfo

`gossip/src/node.rs:Node::new_with_external_ip`（L136）才是「端口从哪里来」的实现。`Node` 同时持有：

- `info: ContactInfo` — 对外广告
- `sockets: Sockets` — 本机真正 bind 的 fd（见 `cluster_info.rs:Sockets` L2103）
- `bind_ip_addrs` / `addresses` — 多网卡

绑定顺序（均在 `port_range` 内，Linux 上按读写偏向调 SO_RCVBUF/SO_SNDBUF）：Gossip + IP echo → TVU receive（可多 socket SO_REUSEPORT）→ TPU QUIC / TPU forwards QUIC → TVU retransmit / repair / serve_repair / broadcast×4 / ancestor hashes / **votor server** / block id repair → 一组 client 套接字。

写入 `ContactInfo` 的广告地址（`node.rs` L258..295）：

```text
set_gossip(advertised_ip, gossip_ports[0])          // L258
set_tvu(UDP, public_tvu_addr 或 advertised_ip:tvu_port)   // L259
set_tpu(UDP, 占位端口 1)                              // L266 兼容
set_tpu(QUIC, public_tpu_addr 或 advertised_ip:tpu_quic) // L271
set_tpu_forwards(UDP, 占位 1)                         // L278
set_tpu_forwards(QUIC, ...)                           // L283
set_serve_repair(UDP, serve_repair_port)              // L289
set_serve_repair(QUIC, 占位 1)                        // L294 兼容旧 agave
set_alpenglow(advertised_ip, votor_server_port)       // L295
```

`new_localhost_with_pubkey` 额外绑定 RPC / RPC pubsub。生产路径里 RPC 地址由 `execute` 在 Node 创建后再 `set_rpc`。

**关键分离：** `Sockets.broadcast` / `retransmit_sockets` / `tvu` 属于 Turbine 数据面；Gossip 线程只用 `sockets.gossip`。把两者绑在同一个 UDP 端口会让控制面与 shred 互相踩。

---

## 10. CRDS 数据模型

### 10.1 存储形状

`crds.rs:Crds`（L68）注释：

- 1 个 `Pubkey` 对应多条 `CrdsValueLabel`
- 1 个 Label 对应 1 个 `CrdsValue`
- **没有**原子的「整节点记录」更新

表：`IndexMap<CrdsValueLabel, VersionedCrdsValue>`。附加索引：`nodes`（ContactInfo 下标）、`records`（某节点全部值）、`shards: CrdsShards`（12 bit，`CRDS_SHARDS_BITS=12`，`crds.rs` L57）、`purged`（最近删哈希，供 Bloom「已拒绝」）。可选 `contact_info_sender`（Geyser，`try_send` 失败只计数）。

`VersionedCrdsValue`（L124）额外存 `ordinal`、`local_timestamp`、`num_push_recv`。

### 10.2 `CrdsData` 变体（当前有效 vs 废弃）

`crds_data.rs` L35..34，仅 2 个活跃 + 12 个 `Deprecated`：

| 变体 | 状态 | 合并 | 谁写入 | 谁读取 |
|---|---|---|---|---|
| `ContactInfo` | 活跃 | `outset` 优先，否则 wallclock/hash | `refresh_my_gossip_contact_info`（L896） | 所有 peer 查询 |
| `SnapshotHashes` | 活跃 | wallclock；增量最多 25 | `push_snapshot_hashes`（L744，经 `push_message` L737） | bootstrap 选 snapshot |
| `Vote` / `EpochSlots` / `LowestSlot` / `DuplicateShred` / `LegacyVersion` / `Version` / `NodeInstance` / `LegacyContactInfo` / `LegacySnapshotHashes` / `AccountsHashes` / `RestartLastVotedForkSlots` / `RestartHeaviestFork` | **Deprecated** | `reject_deserialize!` 拒绝 | 不写入 | 反序列化即失败 |

`should_retain_crds_value`（`crds_filter.rs` L6..23）对任何 `Deprecated` 变体（含 Vote / EpochSlots / LowestSlot / DuplicateShred）返回 `false`。

### 10.3 插入与覆盖

`Crds::insert`（L331）：

1. 空槽：写入，更新各索引，ContactInfo 发 `Updated` 事件。
2. 已有且 `overrides(new, old)`：替换，旧哈希进 `purged`。
3. 否则：哈希不同 → `InsertFailed`；哈希相同且来自 Push → `DuplicatePush(n)`（累加 `num_push_recv`）。

`overrides`：

- ContactInfo：`ContactInfo::overrides`（`contact_info.rs` L534）给出 Some 时**完全按 (outset, wallclock) 元组**，更新的 outset 总会赢。这是 duplicate instance 能在全网覆盖旧进程的原因。
- 其它类型：wallclock 更大赢；相等则哈希更大赢（全网确定性）。当前实际只有 SnapshotHashes。

### 10.4 容量与淘汰

- 唯一 pubkey 上限 `CRDS_UNIQUE_PUBKEY_CAPACITY = 8192`（`cluster_info.rs` L156）。超了 `trim_crds_table`（L1168）：按质押从低到高丢，但 **自己、entrypoint、known_validators** 保留。
- `handle_purge`（L1153）按 `CrdsTimeouts`（`crds_gossip_pull.rs`）清理过期值。
- 所以 `wait_for_supermajority` 不能只看表里有没有 ContactInfo，必须再滤 wallclock 新鲜度。

### 10.5 签名

`CrdsValue::new` 对 `CrdsData` 做 wincode 序列化，用 identity `Keypair` 签名，哈希 = sha256(signature ‖ data)。consume 路径用 `verify_with_cache`（`crds_value.rs` L101）：先查 `VerifiedCrdsCache`（`sigverify_cache.rs` L31，LRU<Hash,()>），命中即跳过验签；再复用 `VerifyingKeyCache`（L59）缓存的解压 Ed25519 公钥。未通过验签的包在进入 CRDS 之前就被丢掉。

---

## 11. 线协议 Protocol

`gossip/src/protocol.rs`：

```text
enum Protocol {                            // L74
    PullRequest(CrdsFilter, CrdsValue),    // caller 必须是自己的 ContactInfo
    PullResponse(Pubkey, Vec<CrdsValue>),
    PushMessage(Pubkey, Vec<CrdsValue>),
    PruneMessage(Pubkey, PruneData),
    PingMessage(Ping),
    PongMessage(Pong),
}
```

大小约束（必须保持，否则旧节点解不开）：

| 常量 | 值 | 含义 |
|---|---|---|
| `PUSH_MESSAGE_MAX_PAYLOAD_SIZE` | `PACKET_DATA_SIZE - 44`（L30） | 一个 UDP 包里 push 值的序列化总和 |
| `MAX_INCREMENTAL_SNAPSHOT_HASHES` | 25（L38） | SnapshotHashes 增量上限 |
| `MAX_PRUNE_DATA_NODES` | 32（L41） | 一个 prune 包里的 origin 数 |
| `GOSSIP_PING_TOKEN_SIZE` | 32（L45） | |
| `PULL_RESPONSE_MIN_SERIALIZED_SIZE` | 161（L47） | |

`PruneData` 的 signable 带前缀（与普通 CrdsValue 签名域隔离，见 `protocol.rs` 测试 L673..739）。

`process_packets`（`cluster_info.rs` L1752）分拣顺序：先按 shred version 丢掉不匹配值（`retain_matching_shred_versions` L1685）→ duplicate instance 检查（仅 Push/PullResponse 里的 ContactInfo）→ `verify_gossip_addr`（L2193，ping 未通过的 ContactInfo 暂缓入库）→ 分别 handle ping/pong/prune/push/pull。

协议字段的权威说明同时属于 [04-API命令事件与接口契约.md](04-API命令事件与接口契约.md)；本篇写运行时如何消费它们。

---

## 12. Push vs Pull

两者都在 `CrdsGossip`（`crds_gossip.rs` L36）里，由 `solGossip` 线程每轮调用 `generate_new_gossip_requests`（`cluster_info.rs` L1077）。

### 12.1 为什么两个 overlay

Push（Plumtree 变体）把**刚插入**的值主动推给 fanout 个 peer，延迟低，但会漏、会形成冗余树。Pull 用 Bloom 问「你有什么我没有的」，补洞并发现新节点。测试 `test_star_network_pull_*`（`gossip/tests/crds_gossip.rs` L663/670）证明没有 push 也能收敛，只是更慢；`gossip_ring`（`gossip/tests/gossip.rs` L118）证明真实 UDP 上两者一起在 ~40 节点内收敛。

与论文的差异（`crds_gossip_push.rs` 注释）：没有 max-hop；用 **wallclock ± 15s**（`CRDS_GOSSIP_PUSH_MSG_TIMEOUT_MS`，`crds_gossip_push.rs` L50）丢过期消息；prune 集合存在 Bloom 里，不是显式邻居表。

### 12.2 Push 路径

`crds_gossip_push.rs:CrdsGossipPush`（L56）：

**发送（每轮，且每约 `NUM_PUSH_ACTIVE_SET_ENTRIES=25` 次刷新 active set，`push_active_set.rs` L11）：**

1. `flush_push_queue`（L1020）把本地 `push_snapshot_hashes` 入队值插入 CRDS。
2. `new_push_messages`（L169）从 `crds_cursor` 读尚未推过的值。
3. 对每个值，按 origin 与本机质押的 **min stake 分桶**（`PushActiveSet` 25 档，`push_active_set.rs` L18），取最多 `CRDS_GOSSIP_PUSH_FANOUT=9`（`crds_gossip_push.rs` L46）个未 prune 的节点。
4. 按 `PUSH_MESSAGE_MAX_PAYLOAD_SIZE` 切包，目的地址用对端 `ContactInfo::gossip`。

**接收：**

1. wallclock 不在 `[now-15s, now+15s]` → 忽略。
2. `crds.insert(..., GossipRoute::PushMessage(&from))`。
3. 成功 → `ReceivedCache.record`（`received_cache.rs` L26），origin 进入 prune 候选。
4. `DuplicatePush` / `InsertFailed` 也 record，用于打分。
5. `prune_received_cache`（`crds_gossip_push.rs` L94）：若某 origin 已经从足够多、足够高质押的节点收到，对其余低质押推送者发 `PruneMessage`。门槛：`CRDS_GOSSIP_PRUNE_STAKE_THRESHOLD_PCT=0.15`（L52）+ `CRDS_GOSSIP_PRUNE_MIN_INGRESS_NODES=2`（L53）。
6. `process_prune_msg`（L228）：destination 必须是自己，且未超时（`CRDS_GOSSIP_PRUNE_MSG_TIMEOUT_MS=500`，L51）。

Active set 刷新时（`refresh_push_active_set`，`cluster_info.rs` L256）会对尚未 pong 的候选发 Ping。

### 12.3 Pull 路径

`crds_gossip_pull.rs:CrdsGossipPull`（L273）：

**发送（每 `PULL_REQUEST_PERIOD=5` 轮，即约 500ms，`cluster_info.rs` L95）：**

1. `get_gossip_nodes`：同 shred version（spy 除外）、通过 ping。
2. `dedup_gossip_addresses` 后按 `min(peer_stake, self_stake)` 加权抽样。
3. `build_crds_filters`（L560）：把本地 CRDS 哈希（含 `purged` 与 `failed_inserts`）填进一组 Bloom；`SAMPLE_RATE=8`（`crds_gossip_pull.rs` L207）表示每次只覆盖约 1/8 哈希空间，避免单包过大。
4. 每个 filter 配一个随机 peer，包成 `PullRequest(filter, my_contact_info)`。
5. 若 entrypoint 还没出现在表里，`append_entrypoint_to_pulls`（`cluster_info.rs` L915）把同样的 filter **额外**发到 entrypoint gossip 地址（节流 `THROTTLE_DELAY`）。

**应答：**

1. 校验 caller shred version、地址合法、`PingCache::check` 通过（否则先回 ping）。
2. per-IP `pull_request_budget`（`cluster_info.rs` L1384 `try_consume_pull_request_scan_budget`）：耗尽则跳过该请求。
3. 扫描 shards 中不在对方 Bloom 里的值，受 `outbound_budget`（`DataBudget`，`update_data_budget` L1330）限制。
4. `should_retain_crds_value(..., EgressPullResponse)`。

**入库：** `filter_pull_responses`（L439）丢掉超时值；插入失败的哈希进入 `failed_inserts`（保留约 20s），下次自己 pull 时把它们加入 Bloom，避免对端反复送来。

### 12.4 方向过滤器 `should_retain_crds_value`

`crds_filter.rs` L6..23：**无方向参数，无条件只放行 ContactInfo 与 SnapshotHashes**，其余（含 Vote / EpochSlots / LowestSlot / DuplicateShred 及全部 Deprecated 变体）一律丢弃。不存在旧稿的「Vote 需质押、Alpenglow 全 epoch 丢弃」分级——那些路径已被整体移除。

```mermaid
flowchart TB
    subgraph push [Push overlay]
        Local["本地 insert / flush_push_queue"] --> Cursor["crds_cursor 新值"]
        Cursor --> Fanout["active_set fanout=9 (PushActiveSet)"]
        Fanout --> PushMsg["Protocol::PushMessage"]
        PushMsg --> Peer
        Peer --> RecvCache["ReceivedCache"]
        RecvCache --> Prune["Protocol::PruneMessage"]
    end
    subgraph pull [Pull overlay]
        Bloom["本地哈希 → CrdsFilter"] --> PullReq["Protocol::PullRequest"]
        PullReq --> Entrypoint["可能追加 entrypoint"]
        Peer2["对端扫描 shards"] --> PullResp["Protocol::PullResponse"]
        PullResp --> Filter["timeout + failed_inserts"]
        Filter --> Crds["Crds::insert PullResponse"]
    end
```

---

## 13. Ping / Pong 地址验证

Gossip 地址是自报的。攻击者可以在 ContactInfo 里填别人的 IP。`ping_pong.rs` 要求：在把某 `(pubkey, socket)` 当真之前，必须收到对应 pong。

- `Ping { from, token[32], signature }`：签名域是 token。
- `Pong { from, hash(SHA256("SOLANA_PING_PONG"‖token)), signature }`：签名域是 hash。
- `PingCache::check`：无有效 pong → 返回 `(false, Some(ping))`；有 pong 且未过 TTL → `(true, 可能的刷新 ping)`。
- `add`：**不验签**（验签已在 consume 完成），只匹配 hash；匹配则记录 pong 时间。
- 未完成 ping 的超时在 `[1000, 2000)` ms 均匀随机（`GOSSIP_PING_CACHE_OUTSTANDING_PING_TIMEOUT_MS`，`cluster_info.rs` L135），避免同步过期。
- pull 请求的 ping 发到 **`packet.meta().socket_addr()`**（真实来源），不是 caller.gossip。注释明确：应答也是回这个地址。

`verify_gossip_addr`（`cluster_info.rs` L2193）在 Push/PullResponse 入库前调用：ContactInfo 的 gossip 地址没 pong 过，该值先不进表，同时发出 ping。

---

## 14. Entrypoint 发现

Entrypoint **不是**特殊协议，只是启动时已知的 gossip `SocketAddr`。

`ContactInfo::new_gossip_entry_point`（`contact_info.rs` L465）：

- `pubkey = Pubkey::default()`
- `shred_version = 0`
- 只 `set_gossip(addr)`；非法地址只打 error，仍返回对象

`ClusterInfo::set_entrypoints`（L292）原样存。之后两条独立机制：

1. **Pull 引导**（`append_entrypoint_to_pulls` L915）：表里还没有「gossip 地址等于 entrypoint」的节点时，把 pull 也发到该地址。一旦 `get_nodes_contact_info` 里出现相同 gossip 地址，停止向它额外 pull。
2. **回填 pubkey**（`process_entrypoints` L1130）：若 entrypoint 的 pubkey 仍是 default，用 `lookup_contact_info_by_gossip_addr`（L516）把完整 ContactInfo 写回去。`test_process_entrypoint_without_adopt_shred_version`（L3149）锁定：**不**把对方 shred version 当成自己的。

`save_contact_info` 明确不保存 entrypoint 条目，避免重启时用过期 shred version 污染本地表。

多 entrypoint 时随机挑一个做额外 pull。trim 时所有 entrypoint pubkey（回填后）都在 keep 集合。

CLI 侧约束见 02：entrypoint 必须通过 `socket_addr_space.check`；`get_cluster_shred_version` 向 entrypoint 的 **IP echo TCP** 问 shred version，与 Gossip pull 是两条路。

---

## 15. Duplicate instance 检查

同一 identity 密钥跑两个进程，集群里会出现两条 ContactInfo：pubkey 相同、`outset` 不同。

### 15.1 检测

`ContactInfo::check_duplicate`（`contact_info.rs` L524）：

```text
self.pubkey == other.pubkey && self.outset < other.outset
```

即：**对方是我的更新实例**。测试覆盖：不同 pubkey 永不 duplicate；`hot_swap_pubkey` 后旧对象认为新对象是 duplicate（`test_check_duplicate` L1051）。

`process_packets`（`cluster_info.rs` L1752）在 PushMessage / PullResponse 上：

```text
values.iter().filter_map(CrdsValue::contact_info)
     .any(|other| my_contact_info.check_duplicate(other))
→ Err(GossipError::DuplicateNodeInstance)
```

PullRequest / Ping / Prune **不**触发。开关是 `should_check_duplicate_instance`（Validator 默认 true；测试也可开）。

### 15.2 后果

`ClusterInfo::listen`（L2018）收到该错误：

1. `error!("duplicate running instances of the same validator node: {id}")`
2. `exit.store(true)`
3. `std::process::exit(1)` — 注释承认没有走干净的 `Exit` 回调

同时，CRDS 的 ContactInfo overrides 会让**全网**改存更新 `outset` 的那条，于是旧进程即使暂时没退出，对端也会把它当成过期值。

### 15.3 与 `hot_swap_pubkey` 的关系

`hot_swap_pubkey`（`contact_info.rs` L285）改 pubkey **并且**重设 `outset = now_micros()`。bootstrap 推过旧 ContactInfo 后若不调用它，正式进程的 outset 更老，会被自己的 bootstrap 残留或集群里的旧值判定为 duplicate，直接 `exit(1)`。

Admin RPC 换身份走 `ClusterInfo::set_keypair`（`cluster_info.rs` L450）→ 内部同样 `hot_swap_pubkey` + `refresh_my_gossip_contact_info`。

---

## 16. restore_contact_info 与落盘

路径：`{ledger_path}/contact-info.bin`（先写 `.tmp` 再 rename）。

### 16.1 restore（启动，同步）

`ClusterInfo::restore_contact_info(path, contact_save_interval)`（`cluster_info.rs` L397）：

1. 记下 path 与 interval（interval=0 表示运行期不保存）。
2. 文件不存在 → 返回。
3. wincode 反序列化为 `Vec<CrdsValue>`；失败 → warn + 空 vec，**不**中止启动。
4. 逐条：没有 ContactInfo、或 `shred_version != self` → skip。
5. `insert(..., now, LocalMessage)`；失败只 warn。

测试 `test_save_restore_contact_info_round_trip`（L2624）：A 插入两个 peer、save；B 在同一目录 restore，断言两个 pubkey 都在表里。

### 16.2 save（gossip 循环，异步）

当 `contact_save_interval != 0` 且距上次超过该间隔（默认 `DEFAULT_CONTACT_SAVE_INTERVAL_MILLIS=60_000`，`cluster_info.rs` L165）：

**不保存：**

- 自己的 ContactInfo
- gossip 地址落在当前 entrypoint 集合里的节点

其余 ContactInfo 原样序列化。这让冷启动不必从单一 entrypoint 重新 pull 全网，又避免把 entrypoint 的旧 shred version 固化下来。

bootstrap 调用 `restore_contact_info(ledger_path, 0)`：能读上次保存的 peer 加快找 RPC，但临时 Gossip 不会覆盖文件。

---

## 17. 已移除能力的历史与对照

> 本节是「历史对照」：这些能力在旧基线 edced10b 存在、在 HEAD **已删除**。它们**不再**是当前态。凡读者在旧文档里看到这些名词，都应到本节对齐。

### 17.1 Gossip 曾传播的投票 / slot 状态（现全部 Deprecated）

旧基线 `CrdsData` 有多个**非** Deprecated 变体，通过 Gossip 扩散：

- **Vote（`push_vote` / `push_vote_at_index` / `get_votes` / `ClusterInfoVoteListener`）**：旧版把 Tower 投票交易复制到 `CrdsData::Vote`，让还没收到 vote 交易的节点更快看到投票意图；`core/src/cluster_info_vote_listener.rs` 轮询 `get_votes`。HEAD 已删除 `ClusterInfoVoteListener`、`push_vote`、`get_votes` 等方法，`CrdsData::Vote` 降为 Deprecated 哨兵。
- **EpochSlots（`push_epoch_slots` / `ClusterSlotsService`）**：旧版在 bank 冻结后把 slot 列表编成压缩位图写入 CRDS，供 Repair 选 peer。HEAD 已删除 `core/src/cluster_slots_service.rs`、`push_epoch_slots`、`gossip/src/epoch_slots.rs`。
- **LowestSlot（`push_lowest_slot`）**：旧版让 `repair_peers` 结合 `LowestSlot.lowest <= slot` 避免问已 truncate 的节点。HEAD 已删 `push_lowest_slot`，`repair_peers` **不再**按 slot 过滤。
- **DuplicateShred（`push_duplicate_shred` / DuplicateShredListener/Handler）**：旧版把同一 slot 两片冲突 shred 的证明分块写入 CRDS，`WindowService`→`push_duplicate_shred`，Listener/Handler 重组后通知共识。HEAD 已删 `duplicate_shred*.rs` 与 `push_duplicate_shred`。
- **restart_crds_values**：旧版曾处理 `RestartLastVotedForkSlots` / `RestartHeaviestFork` 重启协调值；HEAD 这些也降为 Deprecated。

**替代机制**：投票路径由 **Votor datagram 端点**承载（`votor/src/peer_list_updater.rs`），从 `ContactInfo.alpenglow`（`SOCKET_TAG_ALPENGLOW=13`）构建 datagram peer_list；不再依赖 Gossip CRDS。slot 相关状态由 Repair / Turbine 各自的数据面处理，Gossip 不参与。

**兼容性护栏**：`CrdsData` 保留这些变体为 `Deprecated` 哨兵，是为了**兼容旧节点的线格式**——反序列化时 `reject_deserialize!` 立即拒绝，`should_retain_crds_value` 对它们返回 false，故旧包进不了新 CRDS 表。

### 17.2 已删除的 Gossip 模块

`gossip/src/epoch_slots.rs`、`duplicate_shred.rs`、`duplicate_shred_handler.rs`、`duplicate_shred_listener.rs`、`restart_crds_values.rs`、`harness.rs`、`wire_format_tests.rs`、`gossip/tests/conformance/`（整目录）在 HEAD 已从仓库删除。

### 17.3 旧稿 §12.4 的对照

旧稿「Vote / EpochSlots / DuplicateShred 需质押、Alpenglow 全 epoch 丢弃」的过滤器表格**已不成立**——这些变体被无条件拒绝，Alpenglow 分支不再存在。旧稿 §4.3 里 `test_push_vote` / `test_push_votes_with_tower` / `test_push_epoch_slots_large` 等测试已随对应模块删除。

---

## 18. 谁消费 Gossip

```mermaid
flowchart TB
    CI["Arc ClusterInfo"]
    GS["GossipService 线程"]
    CI --- GS
    CI --> Snap["push_snapshot_hashes（本机快照哈希入队）"]
    CI --> Turbine["turbine::cluster_nodes 用 tvu_peers"]
    CI --> Repair["repair_peers / serve_repair"]
    CI --> Tpu["tpu_peers 交易入口"]
    CI --> Forward["forwarding_stage lookup_contact_info(TPU_FORWARDS_QUIC)"]
    CI --> Votor["votor PeerListUpdater query_contact_infos(alpenglow)"]
    CI --> WFS["wait_for_supermajority"]
    CI --> Boot["bootstrap.rpc_peers"]
    Turbine --> TVU["TVU Retransmit / Broadcast"]
    Votor --> Datagram["Votor datagram 端点 peer_list"]
```

| 消费者 | 文件 | 关系 |
|---|---|---|
| Turbine | `turbine/src/cluster_nodes.rs` | `tvu_peers` 建树；shred 走 TVU 套接字，见 [18](18-Turbine广播.md) |
| Repair / ServeRepair | `core/src/repair/serve_repair.rs` `ServeRepair::repair_peers`（L1876；L1886 按 repair-validators 条目逐个 `lookup_contact_info`，L1893 兜底走 `ClusterInfo::repair_peers` L850） | `repair_peers()` / serve_repair UDP |
| 转发 | `core/src/forwarding_stage.rs:122` | `lookup_contact_info(..., tpu_forwards(QUIC))` |
| Votor | `votor/src/peer_list_updater.rs:130` | `query_contact_infos(..., alpenglow())` 建 datagram peer_list |
| 交易入口 | `tpu_peers` | TPU QUIC |
| Snapshot | `core/src/snapshot_packager_service/...` | `push_snapshot_hashes` |
| bootstrap | `validator/src/bootstrap.rs` | `rpc_peers` |
| wait_for_supermajority | `core/src/validator.rs` | 在线质押百分比 |
| Geyser | `contact_info_notifier.rs` | 可选 ContactInfo 快照（含 alpenglow L87） |

Gossip **不**调用 BankingStage、ReplayStage 等数据面 / 共识流水线。反向也成立：这些模块只读 `ClusterInfo` 的端口或写 SnapshotHashes。（旧 `PohService`（`core/src/poh.rs`）与 `VotingService` 已从仓库移除——Tower/PoH service 删除见 [16](16-共识Votor与Alpenglow.md)；投票路径现由 `votor` crate 承担，见 §0.1/§18 Votor 行。）

---

## 19. 关键调用关系表

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `core/src/validator.rs:new_with_exit` | 构造 | `cluster_info.rs:ClusterInfo::new`（L209） | `node.info`、identity、`socket_addr_space` | 插入本机 ContactInfo | pubkey 与 keypair 不一致则 assert |
| `core/src/validator.rs:1390` | 构造 | `core/src/epoch_specs.rs:EpochSpecs::from(bank_forks)` | bank_forks | `Box<dyn EpochSpecs>` | 按 root bank epoch 缓存质押表 |
| `core/src/validator.rs:1474` | 构造 | `gossip_service.rs:GossipService::new`（L49） | sockets.gossip、xdp、epoch_specs、duplicate 开关 | 六线程 | 线程 spawn unwrap |
| `gossip_service.rs:new` | 启动 | `streamer::receiver` | gossip UDP | PacketBatch | `exit` 停止 |
| `gossip_service.rs:new` | 启动 | `cluster_info.rs:start_socket_consume_thread`（L1986） | PacketBatch | 验签后 Protocol | 验签失败丢包 |
| `gossip_service.rs:new` | 启动 | `cluster_info.rs:listen`（L2018） | Protocol 队列 | 改 CRDS、回包 | DuplicateNodeInstance → exit(1) |
| `gossip_service.rs:new` | 启动 | `cluster_info.rs:gossip`（L1190） | 100ms 循环 | push/pull/ping 包 | 通道满丢包 |
| `gossip_service.rs:new` | 启动 | `run_responder` | 响应队列 | UDP/XDP 发包 | 通道断开退出 |
| `cluster_info.rs:process_packets`（L1752） | 调用 | `contact_info.rs:ContactInfo::check_duplicate`（L524） | Push/PullResponse 中 ContactInfo | `GossipError` | 仅开关打开时 |
| `cluster_info.rs:gossip`（L1190） | 调用 | `new_push_requests`（L1031）/`new_pull_requests`（L971） | stakes、cursor | `Protocol` 迭代器 | NoPeers 时只有 entrypoint pull |
| `crds_gossip_push.rs:process_push_message`（L127） | 调用 | `crds.rs:Crds::insert`（L331） | wallclock 窗口内值 | origins 集合 | DuplicatePush 记 received_cache |
| `cluster_info.rs:handle_batch_pull_responses`（L1494） | 调用 | `crds_gossip_pull.rs:process_pull_responses`（L508） | 过滤后值 | 更新表与 failed_inserts | 超时计入 stats |
| `cluster_info.rs:push_snapshot_hashes`（L744） | 调用 | `push_message`（L737） | full + incremental hashes | 入 pending 队列 | incremental>25 → `ClusterInfoError` |
| `core/src/forwarding_stage.rs:122` | 读取 | `cluster_info.rs:lookup_contact_info`（L484） | leader pubkey | TPU_FORWARDS_QUIC socket | — |
| `turbine/src/cluster_nodes.rs` | 读取 | `cluster_info.rs:tvu_peers`（L838） | ContactInfo clone | 广播树节点 | 无 TVU 端口则不入树 |
| `core/src/repair/serve_repair.rs` | 读取 | `cluster_info.rs:repair_peers`（L850）/`lookup_contact_info`（L484） | repair 目标 | serve_repair UDP | 无 serve_repair 则不入 |
| `votor/src/peer_list_updater.rs` | 读取 | `cluster_info.rs:query_contact_infos`（L499） | staked pubkeys | alpenglow socket | 每 500ms 刷新 |
| `core/src/validator.rs:wait_for_supermajority` | 读取 | `tvu_peers` + vote accounts | wallclock 新鲜 ContactInfo | stake percent | <80% 则循环等待 |
| `crds.rs:Crds::insert`（L331） | 可选发送 | `contact_info_notifier.rs:ContactInfoSender` | ContactInfo 更新/删除 | Geyser | 满则丢事件 + 计数 |

---

## 20. 失败路径、并发与可观测性

### 20.1 失败与边界

| 场景 | 行为 |
|---|---|
| 反序列化/sanitize/验签失败 | consume 丢包，stats 计数 |
| Deprecated CRDS 变体 | 反序列化 `reject_deserialize!` 拒绝 |
| shred version 不同 | `retain_matching_shred_versions`（L1685）清空该消息里的值 |
| duplicate instance | `process::exit(1)` |
| CRDS 插入失败 | push 记 old；pull 记 failed_inserts |
| prune destination 不是自己 / 超时 | `BadPruneDestination` / `PruneMessageTimeout` 计数 |
| pull 无 peer | `CrdsGossipError::NoPeers`；仍可能向 entrypoint pull |
| pull scan budget 耗尽 | 跳过该请求，isolated per IP |
| 通道满 | `EvictingSender` 丢旧 batch |
| contact-info.bin 损坏 | warn，空表启动 |
| 未知 TLV extension | 跳过 |
| IPv6 / multicast / unspecified 地址 | ContactInfo sanitize / set_socket 失败 |

### 20.2 并发

- CRDS：`RwLock<Crds>`。push 处理持写锁；peer 查询持读锁。`time_gossip_read_lock`（L729）给读锁计时。
- `solGossip` / `solGossipListen` / `solGossipConsum` 各有最多 8 线程的 rayon 池。
- `known_validators` 是 `OnceLock`，第二次 `set_trim_keep_pubkeys` 返回 Err。
- `ArcSwap<Keypair>` 允许运行中换身份而不阻塞读。

### 20.3 可观测性

- `solGossipMetr` 每 2s `submit_gossip_stats` + `StreamerReceiveStats::report`。
- ContactInfo 调试：`contact_debug_interval` 默认 10s，打印 `contact_info_trace`（L627，含 alpenglow L682）/ `rpc_info_trace`（L563）；0 关闭。
- ping RTT datapoint。
- `gossip_contact_info_dropped`：Geyser 通道满。

---

## 21. 测试如何覆盖

| 层级 | 位置 | 覆盖 | 缺口 |
|---|---|---|---|
| UDP 集成 | `gossip/tests/gossip.rs` | 环/星收敛、TVU 重传 | `#[ignore]` 大规模；无 duplicate instance 多进程测试 |
| 内存模拟 | `gossip/tests/crds_gossip.rs` | push/pull/prune、加权 prune | 大网已 ignore |
| 单元 | 各 `#[cfg(test)]` | insert/overrides、restore、entrypoint、repair_peers、ping/pong、budget、shred version 丢弃、Deprecated 拒绝 | `GossipService` 与 `Validator::new_with_exit` 完整接线在 crate 外 |
| 线格式 | `protocol.rs`、`tlv.rs`、frozen-abi | 包大小、wincode、TLV 前后兼容 | — |
| 调用方 | `core/src/validator.rs` 的 wait_for_supermajority 测试、`local-cluster`、`votor/src/peer_list_updater.rs` | 多节点 Validator、votor peer_list | 本任务未跑 |

具体用例名与行号见证据文件 §L 与上文 §4。**本任务未运行任何测试，仅静态对照。**

**测试替身：** `Node::new_localhost*`、`ContactInfo::new_localhost`、`TestEpochSpecs`、`SocketAddrSpace::Unspecified`、`insert_info`（测试/dev-context 才 pub）。

---

## 22. 源码阅读建议顺序

1. `gossip/tests/gossip.rs` 的 `test_node` + `gossip_ring`（L118，先看收敛长什么样）。
2. `gossip/src/gossip_service.rs:GossipService::new`（L49，线程清单）。
3. `core/src/validator.rs` 里 `ClusterInfo::new` 到 `GossipService::new`（L1390/L1474）那一段，对照 [02](02-运行入口与生命周期.md)。
4. `cluster_info.rs:new`（L209）→ `restore_contact_info`（L397）→ `gossip` 循环（L1190）→ `process_packets`（L1752）。
5. `contact_info.rs`：端口 tag（L38..51）、`check_duplicate`（L524）、`hot_swap_pubkey`（L285）、`overrides`（L534）。
6. `node.rs:new_with_external_ip`（L136）：哪些 fd 进 `Sockets`、哪些进广告。
7. `crds.rs` insert/overrides（L331）+ `crds_data.rs` 枚举（L35..34）+ `crds_value.rs` `CrdsValueLabel`（L82）。
8. `crds_gossip_push.rs` 与 `crds_gossip_pull.rs` 对照 §12。
9. `ping_pong.rs`；`sigverify_cache.rs`（验签缓存）；`push_active_set.rs` + `received_cache.rs`（prune 机制）。
10. `crds_filter.rs`（Deprecated 拒绝）。
11. 再读 [18-Turbine广播.md](18-Turbine广播.md) 里 `tvu_peers` 如何变成广播树；`votor/src/peer_list_updater.rs` 里 `alpenglow` 如何变成 datagram peer_list。

---

## 23. 从零重实现清单

实现一个教学版 Gossip 控制面时，下列行为必须能单独验收（可用 `gossip_ring` 同类测试）：

1. **身份与 ContactInfo：** 启动时用 identity 签名本机 ContactInfo；广告 gossip/tvu/tpu-quic/serve_repair/alpenglow 等端口；UDP 占位端口与真实 QUIC 端口分开。
2. **CRDS 表：** 按 label 存；ContactInfo 用 `(outset, wallclock)` 覆盖；表大小有上限并按质押 trim。
3. **Push：** 新鲜值在 wallclock 窗口内推给约 9 个 stake 加权邻居；重复路径发 prune（received cache 打分）。
4. **Pull：** 周期性带 Bloom 的反熵；entrypoint 在未发现前强制作为 pull 目标；失败插入进入负缓存。
5. **验签与 shred version：** 未签名或版本不符的值不得入库；验签走缓存（verified-hash 短路 + 复用解压公钥）。
6. **Ping/Pong：** 未证明的 gossip 地址不能作为 push 目标或 ContactInfo 来源。
7. **Duplicate instance：** 看见同 pubkey、更大 outset 的 ContactInfo 时，旧进程退出；换 identity / bootstrap 后必须刷新 outset。
8. **restore：** 从 ledger 目录恢复 ContactInfo，跳过自己、entrypoint、错误 shred version；损坏文件不能阻止启动。
9. **Deprecated 拒绝：** 反序列化阶段拒绝 Vote / EpochSlots / LowestSlot / DuplicateShred 等哨兵变体，保证新表只存 ContactInfo + SnapshotHashes。
10. **不是数据面：** 没有任何 API 把完整 block/shred/vote 流推进 CRDS；TVU 重传使用 `tvu()` 端口（见 `cluster_info_retransmit` 测试）；投票走 Votor datagram 的 `alpenglow()`。
11. **下游只读端口：** Turbine 只通过 `tvu_peers` 拿地址；Votor 只通过 `query_contact_infos(alpenglow)` 拿 datagram 端点；Repair 只通过 `repair_peers`（TVU UDP + serve_repair UDP，**无 LowestSlot 过滤**）。
12. **快照哈希：** `push_snapshot_hashes` 只传播 SnapshotHashes，增量最多 25。

客观验收示例：

- N=10 星形或环形，数秒内每个节点 `gossip_peers().len() == N-1`。
- 只插入 ContactInfo、不启 push，仅 pull 也能收敛（对照 `test_star_network_pull_50`）。
- 两个进程同一 keypair、先后启动：先启动者退出码 1。
- `contact-info.bin` 存在时，断网启动仍能列出上次的非 entrypoint peer。
- 向 TVU 端口发自定义包，Gossip 套接字收不到该 payload。
- 构造一条 Vote/EpochSlots 类型的 CrdsValue 塞进 consume 通道：被拒绝，不进 CRDS 表。

---

## 24. 源码索引

| 主题 | 文件与符号 |
|---|---|
| 常量区 | `gossip/src/cluster_info.rs` L93..169；`crds_gossip_push.rs` L46..54；`protocol.rs` L30..50 |
| 运行门面 | `gossip/src/cluster_info.rs:ClusterInfo` L186 / `impl` L208；`new` L209；`gossip` L1190 |
| 线程宿主 | `gossip/src/gossip_service.rs:GossipService::new` L49；`GossipResponderSocket` L350；`GossipXdpSender` L398 |
| CRDS 表 | `gossip/src/crds.rs:Crds` L68 / `insert` L331 / `get` L412 / `get_nodes_contact_info` L430 |
| CRDS 数据 | `gossip/src/crds_data.rs:CrdsData` L35..34；`crds_value.rs:CrdsValue` L35 / `CrdsValueLabel` L82 / `verify_with_cache` L101 |
| Push | `gossip/src/crds_gossip_push.rs:CrdsGossipPush` L56；`push_active_set.rs:PushActiveSet` L18；`received_cache.rs:ReceivedCache` L10 |
| Pull | `gossip/src/crds_gossip_pull.rs:CrdsGossipPull` L273；`build_crds_filters` L560 |
| 门面 | `gossip/src/crds_gossip.rs:CrdsGossip` L36 |
| 过滤器 | `gossip/src/crds_filter.rs:should_retain_crds_value` L6..23 |
| ContactInfo | `gossip/src/contact_info.rs:ContactInfo` L99 / `SocketEntry` L128 / `overrides` L534 / `check_duplicate` L524 / `hot_swap_pubkey` L285 / `new_gossip_entry_point` L465 |
| Node | `gossip/src/node.rs:Node::new_with_external_ip` L136 |
| 验签缓存 | `gossip/src/sigverify_cache.rs:VerifiedCrdsCache` L31 / `VerifyingKeyCache` L59 |
| 质押表 | `gossip/src/epoch_specs.rs:EpochSpecs` L6；`core/src/epoch_specs.rs` L23 |
| Ping/Pong | `gossip/src/ping_pong.rs` |
| 查询 API | `gossip/src/cluster_info.rs:rpc_peers` L797 / `all_peers` L811 / `contact_infos` L819 / `gossip_peers` L826 / `tvu_peers` L838 / `repair_peers` L850 / `tpu_peers` L882 / `query_contact_infos` L499 / `lookup_contact_info` L484 |
| Votor 消费 | `votor/src/peer_list_updater.rs:PeerListUpdater`（`query_contact_infos(alpenglow)` L130） |
| 转发消费 | `core/src/forwarding_stage.rs:122` |
| Repair 消费 | `core/src/repair/serve_repair.rs:1886` / `1893` |
| TVU 接线 | `core/src/tvu.rs:213`（`EvictingSender<VerifiedVotorSlotsMessage>`） |
| 历史对照 | `gossip/src/crds_data.rs` L35..34（Deprecated 变体）；§17 本文 |

**证据文件：** `docs/sourceReader/.progress/evidence/17-gossip.md`
