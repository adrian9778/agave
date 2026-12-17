# 13 TPU 交易处理流水线

> 状态：已复核（HEAD 对齐）
> 生成日期：2026-12-09
> 基准提交：`cce236efca337cc2cc1590503a9ff66304c11878`
> 复核日期：2026-12-17（对照 `adrian @ cce236efca337cc2cc1590503a9ff66304c11878` 重核）
> 上一版基准：`a949e797668070e5493bca693c5f1e9fced8b161`
> 工作区：源码 clean（仅 `docs/sourceReader/.progress/` 有本地改动）
> 源码范围（实际核对）：`core/src/tpu.rs`、`core/src/fetch_stage.rs`、`core/src/sigverify.rs`、`core/src/sigverify_stage.rs`、`core/src/banking_stage.rs`、`core/src/banking_channels.rs`、`core/src/banking_stage/`（全部现存文件：`alpenglow_timing.rs`、`committer.rs`、`consume_worker.rs`、`consumer.rs`、`decision_maker.rs`、`leader_slot_timing_metrics.rs`、`progress_tracker.rs`、`qos_service.rs`、`scheduler_messages.rs`、`tpu_to_pack.rs`、`transaction_scheduler/`）、`core/src/forwarding_stage.rs`、`core/src/forwarding_stage/packet_container.rs`、`core/src/tpu_entry_notifier.rs`、`core/src/scheduler_bindings_server.rs`、`core/src/validator.rs`（TPU 装配点 + unified scheduler pool）、`core/src/block_creation_loop.rs`（TPU↔PoH 交接）、`core/src/staked_nodes_updater_service.rs`、`streamer/src/quic.rs`、`net-utils/src/quic_socket.rs`、`banking-stage-ingress-types/src/lib.rs`、`unified-scheduler-pool/`、`unified-scheduler-logic/`、`scheduling-utils/`、`tls-utils/`、`xdp/`、`io-uring/`
> 生成方式：静态分析（`sr_drift.py` / `sr_tools.py` anchors 取证），**未运行测试**
> 交叉链接：[01-架构总览.md](01-架构总览.md)、[02-运行入口与生命周期.md](02-运行入口与生命周期.md)、[15-PoH与出块.md](15-PoH与出块.md)、[16-共识Votor与Alpenglow.md](16-共识Votor与Alpenglow.md)

---

## 快速摘要

### 架构总览（模块与依赖）

TPU（Transaction Processing Unit）是验证节点的**领导者数据平面**：把客户端交易从网络搬进当前 slot 的 `Bank`，再经 PoH 记成 entry，最后由 `BroadcastStage` 切 shred 广播。它不是一条线程，而是 `core/src/tpu.rs:Tpu` 持有的一组 stage 与两条 QUIC 服务器。

依赖方向固定：

```text
Validator::new_with_exit
  → Tpu::new_with_client
      → net-utils into_quic_sockets（可选 XDP 包装）
      → streamer quic spawn_stake_weighted_qos_server ×2
            solQuicTpu    —— 普通交易 QUIC 入口（SwQoS）
            solQuicTpuFwd —— 入站转发 QUIC 入口（SwQoS）
      → FetchStage        —— 只处理「别人转来的」forwarded 包
      → SigVerifyStage / SigVerifyWorkerPool
      → BankingStage（BankingMgr → scheduler / check_worker / consume_worker）
      → PohRecorder / TransactionRecorder   （详见 15-PoH与出块.md）
      → TpuEntryNotifier（可选）→ BroadcastStage
      以及并行的 ForwardingStage（向下一 leader 转发）
```

**当前架构没有 UDP 交易口，没有投票专用 stage。** 所有入站交易走 QUIC；UDP 交易口与投票 stage（`vote_storage` / `vote_worker` / `vote_packet_receiver` / `latest_validator_vote_packet` / `cluster_info_vote_listener`）均已从 `core/src` 删除。投票的接收/验签/入块现在走 [16-共识Votor与Alpenglow.md](16-共识Votor与Alpenglow.md)（`agave_votor`），TPU 侧只剩一条 legacy `vote_forwarding_client`（转发投票用的 UDP socket）与两条**死通道**（`banking_channels` 里的 `tpu_vote_*` / `gossip_vote_*`，全仓只被自身引用）。

### 模块边界与依赖方向

| 边界 | 上游写入 | 下游消费 | 数据类型 |
|---|---|---|---|
| QUIC 网络边缘 | `streamer quic` | SigVerify / FetchStage | `PacketBatch`（`try_send`，满则丢新） |
| 验签 | `SigVerifyStage` | BankingStage / ForwardingStage | `BankingPacketBatch = Arc<PacketBatch>`（EvictingSender 挤旧 / try_send 丢新） |
| 入站转发 | `FetchStage` | SigVerify（非投票口） | 打 `FORWARDED` 标记，`would_be_leader` 才送验签 |
| 预检 | `check_worker ×8` | `receive_and_buffer` | `Bytes` → `PrecheckResult`（结果队列满**阻塞**，不丢） |
| 调度 | `SchedulerController` + `GreedyScheduler` | `ConsumeWorker ×N` | `ConsumeWork`（含优先级、账户锁、CU 预算） |
| 出块 | `ConsumeWorker` | `Consumer` → `PohRecorder` | 先 `record_transactions` 再 `bank.commit_transactions` |
| 广播 | `TpuEntryNotifier`（可选） | `BroadcastStage` | `WorkingBankEntryOrMarker`（Turbine shred） |

### 核心调用序列（一笔交易从 QUIC 进入到被调度执行）

```text
1. 客户端 QUIC uni-stream 连到 solQuicTpu（stake-weighted QoS 校验质押）
2. spawn_stake_weighted_qos_server → 重组 PacketBatch → packet_sender.try_send（bounded 50_000，满丢新）
3. SigVerifyStage servicer → Deduper 去重 → 分发 SigVerifyWorkerPool
4. worker 读 SchedulerPriorityFloor：饱和时 priority <= floor 的包在验签前 set_discard
5. ed25519_verify_serial 验签 → valid 批 → EvictingSender 进 BankingStage non_vote（16_384，挤旧）
   → 同时 try_send 旁路给 ForwardingStage（enable_block_production_forwarding）
6. BankingStage（BankingMgr 线程）spawn_internal_central：
   8× check_worker 预检（sanitize/filter_keys/priority/cost/nonce）→ PrecheckResult
   → receive_and_buffer 插入优先级容器
7. SchedulerController::run 每轮：DecisionMaker 决策
   → Consume 时 GreedyScheduler::schedule → ConsumeWork 发给 ConsumeWorker
   → 饱和时发布 SchedulerPriorityFloor（队列最小优先级）
8. ConsumeWorker::consume → Consumer::process_and_record_aged_transactions
   → execute_and_commit_transactions_locked
   → QosService 预留成本 → SVM 执行 → TransactionRecorder::record_transactions
   → Committer::commit_transactions（PoH 记录成功后）→ bank.commit_transactions
9. PoH 产 entry → TpuEntryNotifier（可选，BlockCreationLoop 交付）→ BroadcastStage 广播 shred
```

### 易错点与边界条件

- 当前 `TpuSockets` **没有普通交易 UDP 口**，也没有 `vote` / `vote_quic` 口。非投票与转发都走 QUIC（`transactions_quic` / `transactions_forwards_quic`）。把 TPU 理解成「UDP 收交易 + 独立投票 worker」会实现错。
- QUIC 入站一律 `try_send`：channel 满就丢包并打 `StreamerStats`，**不阻塞**网络线程。Banking 入口用 `EvictingSender`（挤最旧 batch）。
- `SchedulerPriorityFloor` **只作用于非投票**：投票已不在此流水线，无投票 floor 逻辑。
- `BankingStage` 的 `BufferedPacketsDecision::Forward` **不再转发**——本机不出块就清空缓冲。真正的跨节点转发是 `ForwardingStage` 的职责。混用旧文档会设计出双转发或丢包黑洞。
- `FetchStage` **不再收普通 UDP 交易**：它只接收 `transactions_forwards_quic` 的入站转发包，且仅当 `PohRecorder::would_be_leader` 为真才送验签。
- `ForwardingStage` 只转发「质押来源、未 discard、未 `FORWARDED`」的包，防止转发环；令牌桶 12 MB/s。
- 上游断开（`non_vote` receiver）会让 scheduler `cancel()` 整个 BankingStage，触发 `cycle_threads_fallback` 重生默认 worker。
- `BlockProductionMethod::CentralScheduler | CentralSchedulerGreedy` **都**进入 `spawn_internal_central` + `GreedyScheduler`；两者走同一条路径。
- `tpu.rs` **没有** `VotingService` / `latest_switch_request`（那些在 `tvu.rs` / `replay_stage`，属回放与共识，不在本篇）。
- 本任务**未运行测试**。测试用例名与行号来自 `#[cfg(test)]` 静态扫描，行为以源码交叉验证。

---

## 目录

- [1. 已移除能力的历史与对照](#1-已移除能力的历史与对照)
- [2. Why：为什么 TPU 必须是多 stage 流水线](#2-why为什么-tpu-必须是多-stage-流水线)
- [3. What：组件、通道与路径分流](#3-what组件通道与路径分流)
- [4. How：从 Tpu::new_with_client 串到 BroadcastStage](#4-how从-tpunew_with_client-串到-broadcaststage)
- [5. How：SigVerify 与 SchedulerPriorityFloor](#5-howsigverify-与-schedulerpriorityfloor)
- [6. How：BankingStage::new_num_threads 内部 worker 编排](#6-howbankingstagenew_num_threads-内部-worker-编排)
- [7. How：Backpressure 与优先级/调度策略](#7-howbackpressure-与优先级调度策略)
- [8. How：非 leader 时 ForwardingStage 如何转发](#8-how非-leader-时-forwardingstage-如何转发)
- [9. 关键代码关系表](#9-关键代码关系表)
- [10. 调用时序与决策流程](#10-调用时序与决策流程)
- [11. 并发、背压、关闭语义](#11-并发背压关闭语义)
- [12. 可观测性](#12-可观测性)
- [13. 测试覆盖与缺口](#13-测试覆盖与缺口)
- [14. 重新实现检查清单](#14-重新实现检查清单)
- [15. 源码阅读建议顺序](#15-源码阅读建议顺序)
- [16. 源码索引表](#16-源码索引表)

---

## 1. 已移除能力的历史与对照

> 本节记录旧基线（`edced10b`）中存在、当前 HEAD 已删除的能力。**它们不是当前态**，仅作为历史对照；若要按当前代码实现，请勿恢复这些组件。

### 1.1 已删除的源文件（`sr_drift.py --gone` 实跑）

旧篇引用的以下文件在当前 HEAD **已删除**（磁盘与 `git ls-files` 双重确认）：

| 已删除文件 | 旧职责 | 当前替代 |
|---|---|---|
| `core/src/cluster_info_vote_listener.rs` | Gossip Tower 投票验签、入 banking、乐观确认 | 已迁往 `agave_votor`（[16-共识Votor与Alpenglow.md](16-共识Votor与Alpenglow.md)） |
| `core/src/banking_trace.rs`（已删除） | banking tracer channels（non-vote/tpu-vote/gossip-vote 三条 `EvictingSender`） | 已拆分为 `banking_channels.rs`（仍有三通道，但 tpu/gossip 两对为死通道） |
| `core/src/repair/standard_reply.rs`（已删除） | repair 标准应答 | 已迁出 core 层（repair 拆分，见 25 篇） |
| `core/src/banking_stage/latest_validator_vote_packet.rs`（已删除） | 投票包反序列化与 feature gate | 已迁入 `agave_votor` |
| `core/src/banking_stage/leader_slot_metrics.rs`（已删除） | leader slot 执行与提交耗时 | 现存同族 `core/src/banking_stage/leader_slot_timing_metrics.rs`，旧文件不存在 |
| `core/src/banking_stage/vote_packet_receiver.rs`（已删除） | 投票包接收过滤 | 已迁入 `agave_votor` |
| `core/src/banking_stage/vote_storage.rs`（已删除） | 每 vote pubkey 只留最新票 | 已迁入 `agave_votor` |
| `core/src/banking_stage/vote_worker.rs`（已删除） | 独立投票 worker | 已迁入 `agave_votor` |
| `core/src/banking_trace.rs`（已删除） | 同上 | 已拆 `banking_channels.rs` |
| `core/src/cluster_slots_service.rs`（已删除，含 `cluster_slots.rs`、`slot_supporters.rs`） | 投票 slot 支持者跟踪 | 已迁入 `agave_votor` |
| `core/src/next_leader.rs`（已删除） | 下一 leader 计算 | 已拆 `forwarding_stage.rs:ForwardAddressGetter` |
| `core/src/voting_service.rs`（已删除） | 节点自投票服务 | 已迁入 `agave_votor`（`VotingService` 现在 `tvu.rs`） |
| `core/src/warm_quic_cache_service.rs` | 预热 QUIC 连接缓存 | 已删除，无替代 |
| `core/src/banking_simulation.rs` | banking 模拟 | 已删除，无替代 |

### 1.2 旧描述的删除要点（旧稿 1036 行 vs 新稿）

- **§3.1/§3.3 投票路径**：旧稿有「UDP 投票 + QUIC 投票 + Gossip 投票」三条路径与 `VoteWorker`。现投票不走本流水线，相关描述全部移出当前态。
- **§3.2 Channel 容量**：`TPU_VOTE_CHANNEL_SIZE=4_000`、`MAX_VOTES_PER_SECOND=20`（投票 QUIC 速率）等投票相关常量已不存在（`grep` 实测）。
- **§4.2 装配序列**：旧稿含 `spawn_simple_qos_server("solQuicTVo")`、`ClusterInfoVoteListener::new`、投票 receiver 传入。现装配只含两条 QUIC 服务器（`solQuicTpu` / `solQuicTpuFwd`）。
- **§5 SigVerify 结构**：旧稿有两个 `Deduper`（non-vote / tpu-vote）、投票 worker state `priority_floor=None`。现只有**一个非投票路径**。
- **§6.8 VoteWorker**：整节删除（`vote_worker.rs` 已删）。
- **§7 两条路径**：删 vote 路径对照。
- **§8 转发**：旧稿 `ForwardAddressGetter::get_vote_forwarding_addresses` 的投票转发分支已随投票删除；现只有非投票 `tpu_forwards(Protocol::QUIC)`。
- **§9 Gossip 投票监听与确认**：整节删除（迁 Votor）。
- **§11.2 投票时序图**、**§11.4 DecisionMaker 与两套处理**：删投票分支。
- **§12 线程清单**：删 `solQuicTVo`、`solRcvrTpuVotXX`、`solCiVoteLstnr`、`solCiProcVotes`、`solBanknStgVote` 等投票相关线程。
- **§13 可观测性**：删 `cluster_info_vote_listener`、`banking_stage-vote_loop_stats` 等投票指标。
- **§15 检查清单**：删「每个 vote pubkey 只入块最新一票」「Gossip 投票验签后核对 authorized voter」「Alpenglow 保活线程」等投票条目。
- **§16 阅读顺序**：已删除 `vote_worker.rs` / `vote_storage.rs` / `vote_packet_receiver.rs` / `cluster_info_vote_listener.rs` / `leader_slot_metrics.rs` 的阅读步骤（这些文件已从仓库移除）。

---

## 2. Why：为什么 TPU 必须是多 stage 流水线

Solana 的出块窗口按 slot 计时（默认约 400ms，详见 [15-PoH与出块.md](15-PoH与出块.md)）。领导者必须在窗口内：

1. 从不可信网络吸入尽可能多的交易；
2. 丢掉伪造签名、重复包、过低优先级垃圾；
3. 按账户冲突与 CU 预算打包；
4. 执行、记入 PoH、提交 `Bank`；
5. 把 entry 交给广播，让复制者能逐条重放。

这五步的失败模式完全不同：

- 网络线程绝不能因为验签或执行变慢而阻塞 `recv`，否则 QUIC 窗口会堆积、客户端超时。所以 **streamer 只 `try_send`，满则丢**。
- 验签是 CPU 密集且与银行状态几乎无关（除优先级地板），所以独立成 `SigVerifyWorkerPool`。
- 执行必须看到当前 leader `Bank` 与账户锁，所以 `BankingStage` 只在 `DecisionMaker` 给出 `Consume` 时干活。
- 本节点不是 leader 时，客户端仍可能连过来。协议期望节点把包转给即将出块的人，而不是默默丢掉。这是 `ForwardingStage` 存在的原因。
- 调度器在饱和时通过 `SchedulerPriorityFloor` 把「队列最低优先级」前移到验签前，让 SigVerify 少做无用功。

把这些塞进一个「收包就执行」的循环，会在高负载下让验签饿死执行、或让执行反压堵死网络。TPU 用有界 channel 把阶段切开，用丢包代替无限排队。

---

## 3. What：组件、通道与路径分流

### 3.1 `Tpu` 持有什么

`core/src/tpu.rs:Tpu` 字段（anchors `tpu.rs` L74）：

| 字段 | 类型 | 职责 |
|---|---|---|
| `fetch_stage` | `FetchStage` | 只接收 `transactions_forwards_quic` 的入站转发包，`would_be_leader` 才送验签。 |
| `sigverify_stage` | `SigVerifyStage` | 验签 worker 池 + 去重器复位/指标线程。 |
| `banking_stage` | `BankingStageHandle` | 出块调度与执行。 |
| `forwarding_stage` | `JoinHandle<()>` | 向下一 leader 转发（`solFwdStage`）。 |
| `broadcast_stage` | `BroadcastStage` | 消费 PoH entry，广播 shred。 |
| `tpu_quic_t` / `tpu_forwards_quic_t` | `thread::JoinHandle<()>` | 两条 QUIC 服务器线程（各自 tokio runtime）。 |
| `tpu_entry_notifier` | `Option<TpuEntryNotifier>` | 可选：广播前复制 entry 给插件/RPC/BlockCreationLoop。 |
| `staked_nodes_updater_service` | `StakedNodesUpdaterService` | 把 `BankForks` 质押表同步给 QUIC QoS。 |

`TpuSockets`（anchors `tpu.rs` L57）：

| 字段 | 类型 | 用途 |
|---|---|---|
| `broadcast` | `Vec<UdpSocket>` | Turbine 出站 UDP。 |
| `transactions_quic` | `Vec<UdpSocket>` | QUIC 非投票交易入口（`solQuicTpu`，SwQoS）。 |
| `transactions_forwards_quic` | `Vec<UdpSocket>` | QUIC 入站转发入口（`solQuicTpuFwd`，SwQoS）。 |
| `vote_forwarding_client` | `UdpSocket` | **legacy**：本节点作为客户端向下一 leader 投票口发包。注释：*"Retained until callers no longer provide the legacy vote-forwarding socket."* |

**没有 UDP 交易口、没有投票接收口。** 当前 `TpuSockets` 注释明确投票转发 client 是 legacy 保留物。

### 3.2 Channel 容量（必须按这些数字实现）

| 常量 | 值 | 位置 | 用途与满载行为 |
|---|---|---|---|
| `TPU_CHANNEL_SIZE` | **50_000** | `core/src/tpu.rs` | streamer（solQuicTpu）→ SigVerify 非投票 `packet_receiver`。`try_send`，满丢新。注释：按主网高负载观测取保守上限。 |
| `TPU_FORWARD_CHANNEL_SIZE` | **50_000** | `core/src/tpu.rs` | solQuicTpuFwd → `FetchStage` 的 `forwarded_packet_receiver`。镜像 `TPU_CHANNEL_SIZE`；`try_send` 满丢。 |
| 转发旁路 | **50_000** | `core/src/tpu.rs`（`bounded(50_000)`） | SigVerify → `ForwardingStage` 入站。`try_send` 满则 `warn` 并丢。 |
| `NON_VOTE_CHANNEL_CAPACITY` | **16_384**（`1024*16`） | `core/src/banking_channels.rs` | SigVerify → BankingStage 非投票。`BankingPacketSender`（EvictingSender）满挤最旧。 |
| `VOTE_CHANNEL_CAPACITY` | **8_192**（`1024*8`） | `core/src/banking_channels.rs` | `tpu_vote_*` / `gossip_vote_*`（**死通道**，仅自引用）。 |
| check 工作/结果队列 | **10_000** | `banking_stage.rs:spawn_internal_central` | check 工作与结果；结果满**阻塞**不丢。 |
| 每 consume worker `ConsumeWork` | **10_000** | `spawn_internal_central` | 队列满则该 worker 本轮不被 schedule。 |
| `TOTAL_BUFFERED_PACKETS` | **100_000** | `banking_stage.rs` | scheduler 容器容量；优先级地板按此算水位。 |
| `FORWARD_BATCH_SIZE` | **128** | `forwarding_stage.rs` | 出站批大小；也用作 client channel 容量。 |
| `MAX_BYTES_PER_SECOND` | **12_000_000** | `forwarding_stage.rs` | 转发令牌桶。超预算的包被丢。 |
| wake_channel | **1_024** | `sigverify_stage.rs:SigVerifyStage::new` | worker 输入任务队列。 |

`BankingPacketBatch = Arc<PacketBatch>`（`banking-stage-ingress-types/src/lib.rs`），所以 SigVerify 可同时 `send` 给 BankingStage 和 `try_send` 给 ForwardingStage 而不拷贝包体。

### 3.3 `banking_channels.rs`（锚定 `Channels`）

`core/src/banking_channels.rs:Channels`（L17-25）持有三对：`non_vote_*`、`tpu_vote_*`、`gossip_vote_*`。生产装配点：
- `validator.rs:1090` `let banking_channels = Channels::new();`，随后只解构使用 `non_vote` 两端。
- `tpu.rs:150` `Channels { non_vote_sender, non_vote_receiver, .. }` 只取非投票。
- **`tpu_vote_*` 与 `gossip_vote_*` 在全仓仅 `banking_channels.rs` 自身出现（grep 实测）= 死通道。** 实现时可不建这两对。

`BankingPacketSender`（L60）包 `EvictingSender<PacketBatch>`：`send`（L68）满时驱逐最旧 batch（`test_send_evicts_oldest_batch_when_full` L93 锁定）。

---

## 4. How：从 `Tpu::new_with_client` 串到 BroadcastStage

### 4.1 谁创建 `Tpu`

`core/src/validator.rs:Validator::new_with_exit` 在 PoH、TVU 之后调用 `Tpu::new_with_client`（anchors `validator.rs` L1667-1710）。关键前置对象：

1. `PohRecorder` 返回 `(poh_recorder, entry_receiver)`。
2. `Channels::new()`（`banking_channels.rs`）：BankingStage 输入通道。
3. 套接字来自 `Node`：`tpu_quic`、`tpu_forwards_quic`、`broadcast`、`tpu_vote_forwarding_client`。
4. `enable_block_production_forwarding` 默认 `true`（`ValidatorConfig`）。
5. `DefaultSchedulerPool::new(unified_scheduler_handler_threads, …)` → `bank_forks.install_scheduler_pool(...)`（unified-scheduler-pool 挂 BankForks，跨篇见 26 篇）。
6. `BlockCreationLoop` 拿到 `banking_stage_sender_for_bcl = banking_channels.non_vote_sender.clone()`（validator.rs:1525），经 non_vote 口把 BlockCreationLoop 产生的交易送进同一出块管道。

进程入口与启动顺序见 [02-运行入口与生命周期.md](02-运行入口与生命周期.md)。系统分层见 [01-架构总览.md](01-架构总览.md)。

### 4.2 `Tpu::new_with_client` 逐步装配（anchors `tpu.rs` L88，顺序与源码一致）

1. **拆 `TpuSockets`。**
2. **建两条入站 channel：**
   - `(packet_sender, packet_receiver) = agave_wake_channel::bounded(TPU_CHANNEL_SIZE)`
   - `(forwarded_packet_sender, forwarded_packet_receiver) = bounded(TPU_FORWARD_CHANNEL_SIZE)`
3. **`FetchStage::new(&packet_sender, forwarded_packet_receiver, shared_leader_state, alpenglow_slot_clock)`**：只接转发包，`would_be_leader` 才送验签。
4. **`StakedNodesUpdaterService::new`**：给 QoS 提供实时质押。
5. **拆 `Channels`** 得 `non_vote` 两端。
6. **TPU QUIC：** `into_quic_sockets(transactions_quic_sockets, quic_xdp_sender)` 后 `spawn_stake_weighted_qos_server("solQuicTpu", "quic_streamer_tpu", …, packet_sender, …, tpu_quic_server_config, cancel)`。失败 `unwrap`（启动即崩）。
7. **TPU-fwd QUIC：** 同样 `spawn_stake_weighted_qos_server("solQuicTpuFwd", "quic_streamer_tpu_forwards", …, forwarded_packet_sender, …, tpu_fwd_quic_server_config, cancel)`。
8. **`(forward_stage_sender, forward_stage_receiver) = bounded(50_000)`。**
9. **`scheduler_priority_floor = Arc::new(SchedulerPriorityFloor::new())`。** 注释：scheduler 写、sigverify 读。
10. **`SigVerifyStage::new(packet_receiver, transaction_sender, forward_stage_sender.clone(), tpu_sigverify_threads, enable_block_production_forwarding, bank_forks.sharable_banks(), Some(priority_floor))`。**
11. **`BankingStage::new_num_threads(block_production_method, poh_recorder, transaction_recorder, transaction_receiver, banking_control_receiver, block_production_num_workers, block_production_scheduler_config, …, priority_floor)`。**
12. **Unix 上可选 `scheduler_bindings_server`**（`scheduler_bindings.ipc` IPC，见 4.3）。
13. **`spawn_forwarding_stage(forward_stage_receiver, tpu_forwarding_client_config, sharable_banks, ForwardAddressGetter::new(...))`**。
14. 若有 `entry_notification_sender`，插 `TpuEntryNotifier`：把 `entry_receiver` 扇出一份给广播（bounded `WORKING_BANK_CHANNEL_CAPACITY`），并把 `broadcast_message_receiver` 传给广播。
15. **`BroadcastStage::new(broadcast_sockets, cluster_info, entry_receiver, exit, blockstore, bank_forks, leader_schedule_cache, shred_version, turbine_xdp_sender, votor_event_sender)`**。
16. 把 TPU / TPU-fwd / Forward 的 TLS 密钥更新器注册进 `KeyUpdaters`（`KeyUpdaterType::Tpu/TpuForwards/Forward`）。

### 4.3 外部调度器绑定（unified scheduler 接入点）

`core/src/scheduler_bindings_server.rs:spawn`（L6-30）：Unix 上 `Validator` 把 `ledger_path.join("scheduler_bindings.ipc")` 与 `banking_control_sender` 交给本 server。它：
- 起 tokio runtime，spawn 线程名 `solBindingSrv`；
- 用 `agave_scheduler_handshake::Server` 监听 IPC；
- 每个连接 `spawn` 一个 `BankingControlMsg::External { session }` 送到 `BankingMgr`。

`BankingControlMsg::External` 走 `spawn_external`（外部打包器路径），`Internal { CentralScheduler | CentralSchedulerGreedy }` 走 `spawn_internal_central`。详见 [16-共识Votor与Alpenglow.md](16-共识Votor与Alpenglow.md) 与 unified-scheduler-pool（26 篇）。

### 4.4 QUIC streamer 如何把字节变成 `PacketBatch`

`streamer/src/quic.rs`：

- `spawn_stake_weighted_qos_server`（anchors L645）：`SwQos::new(qos_config, stats, staked_nodes, cancel)` → `spawn_runtime_and_server`（L595，QoS 泛型 + `ChannelSend` sink）。
- `SwQosQuicStreamerConfig`（L562）= `quic_streamer_config: QuicStreamerConfig + qos_config: SwQosConfig`。
- `QuicStreamerConfig` Default：`max_connections_per_ipaddr_per_min=DEFAULT_MAX_CONNECTIONS_PER_IPADDR_PER_MINUTE`、`wait_for_chunk_timeout=DEFAULT_WAIT_FOR_CHUNK_TIMEOUT`、`num_threads=NonZero(num_cpus::get().min(1))`、`stream_receive_window_size=PACKET_DATA_SIZE`、`max_stream_data_bytes=PACKET_DATA_SIZE`、`stake_revalidation_interval=DEFAULT_STAKE_REVALIDATION_INTERVAL`。
- 重组完成后 `packet_sender.try_send(PacketBatch::Single(packet))`。`Full` 记 `StreamerStats` 并丢包。

XDP：`net-utils/src/quic_socket.rs:into_quic_sockets`（L102）在提供 `quic_xdp_sender` 时把每个 UDP socket 包成 `QuicSocket`（AF_XDP-backed）。Validator 禁止 XDP 与多宿主混用。

TLS：`tls-utils/`（`agave_tls_utils`）提供 QUIC 证书与密钥更新（`KeyUpdaterType`）。io-uring（27 篇低层 crate）仅被 net-utils 等底层使用，本篇带过。

### 4.5 与 PoH / Broadcast 的接口（边界，细节见 15）

```text
Consumer::execute_and_commit_transactions
  → TransactionRecorder::record_transactions(bank_id, txs)
      → record_transactions() 内部把交易编进 entry
          → entry_receiver: Receiver<WorkingBankMessage>
              → 可选 TpuEntryNotifier →（BlockCreationLoop 取 entry）
              → BroadcastStage（Turbine shred）
```

`TpuEntryNotifier`（`core/src/tpu_entry_notifier.rs:new +46`）：从 `entry_receiver` 消费，把 entry 扇出到 `entry_notification_sender`（BlockCreationLoop / 插件）与 `broadcast_message_sender`（bounded `WORKING_BANK_CHANNEL_CAPACITY`）。注释：*"If BroadcastStage falls behind, the notifier blocks here and propagates backpressure to PohRecorder."*

> **Alpenglow 出块侧变更**：PoH service/controller 已在 `ccd378c073 "poh: remove PoH service/controller (Alpenglow block production)"` 中删除；`poh/src/poh_service.rs`、`core/src/poh_service.rs` 已不存在。出块现由 `core/src/block_creation_loop.rs`（本篇 M）+ `validator/src/commands/run/execute.rs` 承担。`core/src/validator.rs` 中 `Tower|tower` 零命中。

---

## 5. How：SigVerify 与 `SchedulerPriorityFloor`

### 5.1 结构

`SigVerifyStage`（`sigverify_stage.rs` L32）持 `servicer_thread_hdl` + `_worker_pool(SigVerifyWorkerPool)`。`SigVerifyStage::new`：
- `wake_channel bounded(1_024)` 造 worker 输入；
- `EvictingSender` 包装 banking sender；
- `priority_floor: Option<Arc<SchedulerPriorityFloor>>`（非投票传入 `Some`，本流水线只有这一种）；
- `forward_stage_sender` + `should_forward: bool`（来自 `enable_block_production_forwarding`）；
- `sharable_banks`。

`SigVerifyWorkerPool` 生成 `solSigVerify{idx:02}` 线程（`tpu_sigverify_threads`）。`solSigVerSvc` 线程每 10ms 复位去重器，每 2 秒打 `tpu-verifier` 指标。

### 5.2 `run_transaction_task` 逐步逻辑（`sigverify.rs`）

1. 统计 batch/packet 数。
2. `deduper` 去重（`DEDUPER_NUM_BITS=63_999_979`、`MAX_DEDUPER_AGE=2s`、`DEDUPER_FALSE_POSITIVE_RATE=0.001`）。整批 discard/dup 则返回。
3. `sharable_banks.working()`。
4. 若 `priority_floor.get() > 0`：`apply_priority_floor_to_batch`（anchors L261-288）。对每个未 discard 包 `calculate_priority_from_bytes(bank, data)`；`priority <= floor` 则 `set_discard(true)`。不可解析的包**保留**给下游拒绝。整批低于地板直接返回。
5. `sigverify::ed25519_verify_serial` 验签。
6. 有效包数为 0 则返回。
7. 包成 `BankingPacketBatch`。
8. `banking_stage_sender.send(...)`：底层 `EvictingSender`，返回驱逐数量计入 `eviction_drops`；断开则 worker 退出。
9. 若 `should_forward`：`try_forward`（anchors L245-252）`forward_stage_sender.try_send`，`Full` 时 `warn "forwarding stage channel is full, dropping packets."`。

> 本流水线只有非投票路径。旧稿的 tpu-vote / gossip 两条 worker 状态已删除。

### 5.3 优先级地板与 scheduler 的闭合回路

```text
SchedulerController::run
  → update_scheduler_priority_floor(num_dropped_on_capacity)
      → SaturationState::update(buffer_size, dropped)
      → 饱和：floor = container 最小优先级；否则 0
      → SchedulerPriorityFloor::set

SigVerify worker（非投票）
  → floor.get()
  → apply_priority_floor_to_batch   （验签之前）
```

`SchedulerPriorityFloor(AtomicU64)`（`banking-stage-ingress-types/src/lib.rs` L77）：`new/Default→0`、`set`（Relaxed store）、`get`（Relaxed load）、`clear`（set(0)）。floor=0 表示关闭过滤。

水位在 `scheduler_controller.rs:SaturationState`（anchors L95）：

- 饱和：`buffer_size >= 99% * TOTAL_BUFFERED_PACKETS`（`SATURATION_BUFFER_PCT=99`，L45）**或** 本轮容量丢包 `num_dropped_on_capacity > 0`。
- 解除：`buffer_size < 95%`（`DESATURATION_BUFFER_PCT=95`，L47）**且** 本轮无容量丢包。
- `Drop` 时 `clear()`，避免旧 controller 的地板继续让 SigVerify 丢包。

---

## 6. How：`BankingStage::new_num_threads` 内部 worker 编排

### 6.1 管理线程

`BankingStage::new_num_threads`（`banking_stage.rs` L111）**不**在调用者线程里跑调度循环。它：
1. 构造 `Committer`（`transaction_status_sender`、`prioritization_fee_cache`）。
2. 构造 `BankingStage` 管理对象（持有 `transaction_receiver`、`banking_control_receiver`、`priority_floor`、`CancellationToken`、`threads: FuturesUnordered`）。
3. spawn `BankingMgr`（L151）：单线程 tokio runtime，`block_on(manager.run(BankingControlMsg::Internal { block_production_method, num_workers, config }))`。
4. 返回 `BankingStageHandle`。

`run` 循环（L171，biased select）：

- `shutdown_signal.cancelled()` → 置 `worker_exit_signal`，等所有 worker join。
- `banking_control_receiver.recv()` → `cycle_threads`（先停旧 worker 再 `spawn_scheduler`）；失败则 `cycle_threads_fallback` 回默认 `BlockProductionMethod` + 默认 worker 数。
- 任一 worker 意外退出 → 打 error，同样 fallback 重生。

`spawn_scheduler`（L231）：`Internal { CentralScheduler | CentralSchedulerGreedy } → spawn_internal_central`；`External { session }`（Unix）→ `spawn_external`。`BankingControlMsg` 枚举定义在 L585。

### 6.2 `spawn_internal_central` 创建的线程

`assert!(num_workers <= 64)`（受 `ThreadAwareAccountLocks` 位图限制，见 `scheduling-utils`）。

```text
8 × solBnkChk{ii}     check_worker
N × solCoWorker{ii}   ConsumeWorker   （N = block_production_num_workers）
1 × solBnkTxSched     SchedulerController + GreedyScheduler 线程
```

> **已没有独立的 `VoteWorker` 线程**（旧稿 `solBanknStgVote` 已随 vote_worker 删除）。

通道：
- `(check_work_sender, check_work_receiver) = bounded(10_000)` 共享给 8 个 check worker。
- `(check_result_sender, check_result_receiver) = bounded(10_000)`。
- 每个 consume worker 一对 `bounded(10_000)` 的 `ConsumeWork`。
- `finished_work`：`bounded(N * 10_000)`。

`TransactionViewReceiveAndBuffer::new(non_vote_receiver, check_work_sender, check_result_receiver)` 把非投票包交给 check workers。

### 6.3 check_worker（`check_worker.rs`）

`spawn_check_workers`（L16-45）→ `run_check_worker`（L47-65）：

```text
recv(Bytes) → preferred_working_bank()
  → precheck_transaction(bytes, ..., filter_keys)
  → send(PrecheckResult)   // 满则阻塞，不丢
```

`preferred_working_bank`（L67-79）：leader `working_bank` 未 complete 时优先，否则最高 working fork。

`precheck_transaction`（`receive_and_buffer.rs` L92）失败顺序：翻译 `RuntimeTransaction<ResolvedTransactionView>`（sanitize、锁数量、ALT）→ `filter_keys` 命中 → compute budget/config → `calculate_priority_and_cost` → `working_bank.check_transaction_without_status_cache`（含 nonce）→ `Consumer::check_fee_payer_unlocked`。

测试：`bounded_result_queue_does_not_drop_results`（L117，结果队列容量 1 时 8 个结果仍全送达）、`prefers_active_leader_bank_over_highest_working_fork`（L148）。

### 6.4 SchedulerController 主循环（`scheduler_controller.rs`）

`SchedulerController::new`（L185-218）：`priority_floor.clear()`；`container = StateContainer::with_capacity(TOTAL_BUFFERED_PACKETS)`。

`SchedulerController::run`（L220-352）每轮：

1. `DecisionMaker::make_consume_or_forward_decision()`。
2. `receive_completed()`：收回 worker 的 `FinishedConsumeWork`，retryable 回容器。
3. bank 转换：等 in-flight 清空；`Transitioned` 时 `flush_held_transactions` + 重建 `CostPacer`（block limit + shared block cost + pacing fill time）；若配置 fill time > `bank.ns_per_slot`，钳到 slot 时间。
4. `drain_check_results(&decision)`：把预检成功的交易插入容器。
5. `process_transactions`：
   - `Consume`：`GreedyScheduler::schedule(container, scheduling_budget)`
   - `Forward`：`clear_container()`（只清 pending，不清 in-flight）
   - `ForwardAndHold` / `Hold`：不调度、不清空
6. 非 Consume 时 `incremental_recheck()`：用 working/root bank 再验证缓冲交易，过期的剔除。
7. `receive_and_buffer_packets(&decision)`：
   - `Forward`：仍收包但 `should_check=false` 直接丢（反正缓冲会被清）。
   - `ForwardAndHold`：仅当 check 队列有容量才阻塞收包。
   - `Consume`/`Hold`：非阻塞尽量收，最多 512 包/轮，check 队列满则停。
8. `update_scheduler_priority_floor`（L407-424）。
9. 打 scheduler / worker 指标。

上游 `DisconnectedRecvChannel` → `shutdown_signal.cancel()` 再 drop controller。`DisconnectedSendChannel` 只 warn。

### 6.5 DecisionMaker（`decision_maker.rs`）

`BufferedPacketsDecision{Consume(Arc<Bank>) / Forward / ForwardAndHold / Hold}`（L11）。`make_consume_or_forward_decision_at`（L55）：有 `working_bank` → `Consume`，否则 alpenglow。`make_decision_alpenglow`（L65，anchors）：
- `next_leader_slot_range` None → `Forward`
- `slot_clock` None → `Forward`
- `current_slot > last` → `Forward`
- `slots_until_leader < FORWARD_TRANSACTIONS_TO_LEADER_AT_SLOT_OFFSET(2)` → `Hold`
- `< HOLD_TRANSACTIONS_SLOT_OFFSET(20)` → `ForwardAndHold`
- else → `Forward`

（常量来自 `solana_clock`，通过 `banking_stage/alpenglow_timing.rs:alpenglow_slot_progress` 取进度。测试 `test_alpenglow_decision_with_stopped_ticks` L110。）

### 6.6 GreedyScheduler（`greedy_scheduler.rs`）

「能立刻调度的、按优先级从高到低，直到预算用尽」。`GreedySchedulerConfig` 默认 `target_scheduled_cus = MAX_BLOCK_UNITS / 4`。步骤要点：
1. 预算减去 in-flight CU（`CostPacer::scheduling_budget`，`scheduler_controller.rs` L588-604：按 fill_time 摊销 block_limit）。
2. 排除「工作队列满」或「线程 in-flight CU 达 per-thread 目标」的线程。
3. 从优先级队列弹出；`ThreadAwareAccountLocks`（`scheduling-utils`）尝试给可运行线程加锁。
4. 冲突 → 记 unschedulable，稍后再试。
5. 凑满 batch / entry bytes / CU 目标后 `send(ConsumeWork { batch_id, ids, transactions, max_ages })`。

### 6.7 ConsumeWorker（`consume_worker.rs`）

`solCoWorker{id:02}`：`run`（L69-104）`try_recv` 工作；空则按空闲时间 backoff。`consume`（L106-144）：
- 校验 `active_leader_state` → `bank.slot() == target_slot`。
- `Consumer::process_and_record_aged_transactions`（flags `simulate=false, drop_on_failure=false, all_or_nothing=false`，普通用户交易允许部分成功）。
- 把 `retryable_indexes` 装进 `FinishedConsumeWork` 送回。

无 active leader bank：`retry_drain`（L150）把当前 batch + 队列剩余以「未处理」立刻回给 scheduler（`immediately_retryable` 由 Consumer 决定）。`test_worker_consume_no_bank_drains_queue`（L2472）锁死这条。

### 6.8 Consumer：执行 → 记 PoH → 提交 Bank（`consumer.rs`）

`process_and_record_transactions_with_pre_results`（L185）：
1. `QosService::select_and_accumulate_transaction_costs`（`qos_service.rs` L38）：算成本，按 block/account/vote/data 限制挑选，**先**把成本累进 `cost_tracker`。
2. `bank.prepare_unlocked_batch_with_results`（无账户锁，`bfa15c0fcb` 起）。`AccountInUse` 等变 retryable。
3. `execute_and_commit_transactions`（L266）：
   - SVM 加载执行。
   - 统计将写入 entry 的序列化字节，`bank.entry_bytes_budget().reserve`；超限当 `RecordRejected`。
   - **先** `transaction_recorder.record_transactions(bank_id, processed_txs)`。
   - 记录失败：所有已 processed 标 `immediately_retryable`，**不** commit，返回 `Err(PohRecorderError)`。
   - 记录成功且 `processed_count != 0`：`Committer::commit_transactions`（`committer.rs` L55）→ `bank.commit_transactions` + `prioritization_fee_cache.update` + `collect_balances_and_send_status_batch`（可选 RPC status）。
4. `QosService::remove_or_update_costs`：未入块的退还预留成本，成功的改成实际 CU。

`lock_results` 归类（L270-300）：`AccountInUse` → `immediately_retryable=true`；`WouldExceedMaxBlockCostLimit` / `WouldExceedMaxVoteCostLimit` → `immediately_retryable=false`。

> **新增拒绝分支（`1dd951ffab`）**：`consume_worker.rs` 与 `check_worker.rs` 各新增 7 行——当 `consume`/`check` 返回的响应体超过分配大小（`allocation_size`）时，整批拒收，不再逐笔处理。具体：`consume_worker.rs` 在 `consume` 返回后检查 `response.len() > allocation_size` 则 `return Err`；`check_worker.rs` 在 `run_check_worker` 内对 `CheckBatchResponse` 做同判。

---

## 7. How：Backpressure 与优先级/调度策略

### 7.1 背压策略汇总

不要实现成统一的「队列满就阻塞」：

| 边界 | 机制 | 满载行为 |
|---|---|---|
| QUIC 网络边缘 | `try_send` | 丢新，`StreamerStats` 计数 |
| SigVerify → Banking | `EvictingSender`（`BankingPacketSender`） | 丢最旧 batch |
| SigVerify → Forwarding | `try_send` | 丢新，`warn` |
| check 结果队列 | 阻塞 `send` | 保证预检结果不丢（用停收新包反压） |
| `ConsumeWork` 队列 | 队列满则该 worker 本轮不被 schedule | 调度器跳过该线程 |
| scheduler 容器 100_000 | 按优先级驱逐 + `SchedulerPriorityFloor` | 抬高 floor 让 SigVerify 少做无用功 |
| 转发容器 | 优先级驱逐 + 12 MB/s 令牌桶 | 超预算丢 |

### 7.2 优先级 / 调度策略

- 验签前：`SchedulerPriorityFloor`（饱和时队列最小优先级）丢低优先级包。
- 调度：`GreedyScheduler` 按优先级从高到低，受 `scheduling_budget`（block CU / pacing fill time）、`max_scanned_transactions_per_scheduling_pass`、batch 大小、entry bytes target、`ThreadAwareAccountLocks` 账户锁约束。
- 本地费市场（`test_schedule_local_fee_markets` L722）与优先级并存。

---

## 8. How：非 leader 时 `ForwardingStage` 如何转发

### 8.1 启动

`spawn_forwarding_stage`（`forwarding_stage.rs` L136）：`TpuClientNextClient::new(runtime_handle, forward_address_getter, Some(stake_identity), tpu_client_socket, cancel)` → `ForwardingStage::new` → `Builder::new().name("solFwdStage")`。

`ForwardingClientConfig`（L54）：`stake_identity / tpu_client_socket(UdpSocket) / runtime_handle / cancel`。

`ForwardAddressGetter`（L80）：`leader_pubkeys`（L102）用 `alpenglow_slot_clock` 当前 slot + `FORWARD_TRANSACTIONS_TO_LEADER_AT_SLOT_OFFSET` + `i × NUM_CONSECUTIVE_LEADER_SLOTS` 查 `leader_schedule_cache.slot_leader_at`；`transaction_forwarding_addresses`（L119）`lookup_contact_info(tpu_forwards(Protocol::QUIC))` 取下一 leader 的 QUIC 转发地址。

### 8.2 主循环

```text
loop {
  receive_and_buffer()
  forward_buffered_packets()
  metrics.maybe_report()   // 3s
}
```

`buffer_packet_batches`（L237）：
1. `initial_packet_meta_filter`（L590）：`!discard && !forwarded && from_staked_node`。
2. sanitize → `RuntimeTransaction` → `calculate_priority`（L463）。失败计入 dropped_on_receive。
3. 容器满：新包优先级不高于当前最小则丢新；否则弹最小再插。

`forward_buffered_packets`（L290-326）：从最高优先级弹；`data_budget.consume_tokens(packet.meta().size)` 超预算丢（packets_dropped_on_data_budget）；凑满 `FORWARD_BATCH_SIZE(128)` 调 `send_batch_if_full`，循环结束冲刷余量；发送失败计入 dropped_on_send。无可用 leader → `ForwardingClientError`。

### 8.3 与 BankingStage「Forward」决策的关系（易错）

两套「forward」不是一回事：

| 名字 | 模块 | 实际动作 |
|---|---|---|
| `BufferedPacketsDecision::Forward` | DecisionMaker / BankingStage | **本机不出块，清空缓冲（不转发）**。 |
| `ForwardingStage` | 并行 stage | **把 SigVerify 输出发给下一 leader**。与 BankingStage 是否 Consume 无关。 |
| `FetchStage` 转发接收 | 入站 | 接收别人的转发，仅当自己快当 leader 时送验签。 |

非 leader 节点上，一笔质押来源的非投票交易会：SigVerify →（复制）ForwardingStage 出站 **同时** → BankingStage 缓冲随后被 `clear_container`。不要实现成「BankingStage Forward 分支里再 send 一次」。

`enable_block_production_forwarding=false` 时 SigVerify **不**把非投票送给 ForwardingStage。

---

## 9. 关键代码关系表

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `validator.rs:Validator::new_with_exit` | 调用 | `tpu.rs:Tpu::new_with_client` | 节点已加载 BankForks/PohRecorder/entry_receiver；传入 `TpuSockets`、QUIC 配置、`Channels` | 得到 `Tpu` 存入 Validator | QUIC spawn `unwrap` 失败则进程启动中止 |
| `validator.rs` L1090 | 创建 | `banking_channels.rs:Channels::new` | — | 三对 channel（non_vote 用；tpu/gossip 为死通道） | 见 3.3 |
| `tpu.rs:Tpu::new_with_client` | 调用 | `net-utils/src/quic_socket.rs:into_quic_sockets` | `transactions_quic` / `transactions_forwards_quic`、`quic_xdp_sender` | `impl Iterator<Item=QuicSocket>` | XDP 包装 |
| `tpu.rs:Tpu::new_with_client` | 调用 | `streamer/src/quic.rs:spawn_stake_weighted_qos_server` | 两个 socket 组、`keypair`、`packet_sender` / `forwarded_packet_sender`、`SwQosQuicStreamerConfig` | `SpawnServerResult { thread, key_updater }` | `try_send` 满丢包；TLS 由 tls-utils 派生 |
| `tpu.rs:Tpu::new_with_client` | 调用 | `fetch_stage.rs:FetchStage::new` | `packet_sender`、`forwarded_packet_receiver`、`shared_leader_state`、alpenglow clock | 转发接收线程 | `would_be_leader` 才 `try_send` 到验签 |
| `fetch_stage.rs:handle_forwarded_packets` | 调用 | `PohRecorder` leader 判定 | `HOLD_TRANSACTIONS_SLOT_OFFSET` 提前量 | true 才送验签 | 标记 `FORWARDED` |
| `tpu.rs:Tpu::new_with_client` | 调用 | `sigverify_stage.rs:SigVerifyStage::new` | `packet_receiver`、`transaction_sender`、`forward_stage_sender`、`priority_floor` | `SigVerifyStage` | worker 发送 banking 失败则 worker 退出 |
| `sigverify.rs:run_transaction_task` | 调用 | `apply_priority_floor_to_batch` + `ed25519_verify_serial` | 未去重完的 `PacketBatch`、working bank、floor | 有效包 `BankingPacketBatch` | 地板丢包不验签；全无效则不转发 |
| `sigverify.rs:run_transaction_task` | 发送 | `banking_channels.rs:BankingPacketSender::send` | `BankingPacketBatch` | `Ok(evicted_count)` | 满则驱逐最旧 batch；断开返回 Err，worker 停 |
| `sigverify.rs:try_forward` | `try_send` | `forwarding_stage` 入站 | `BankingPacketBatch` | 忽略成功 | `Full` warn 丢包 |
| `tpu.rs:Tpu::new_with_client` | 调用 | `banking_stage.rs:BankingStage::new_num_threads` | `transaction_receiver`、`banking_control_receiver`、`SchedulerConfig`、`num_workers` | `BankingStageHandle` | 管理线程随后 spawn worker |
| `banking_stage.rs:spawn_internal_central` | 调用 | `check_worker.rs:spawn_check_workers` | 8 线程、10_000 工作/结果队列、`filter_keys` | `JoinHandle` 列表 | 结果队列满阻塞；工作队列断开则退出 |
| `check_worker.rs:run_check_worker` | 调用 | `receive_and_buffer.rs:precheck_transaction` | 原始 `Bytes`、root/working bank | `PrecheckResult` | sanitize/ALT/fee payer/nonce/filter 失败变 Err |
| `banking_stage.rs:spawn_internal_central` | 构造并 spawn | `scheduler_controller.rs:SchedulerController::run` + `greedy_scheduler.rs:GreedyScheduler` | DecisionMaker、ReceiveAndBuffer、worker channels、floor | `Ok(())` 或 `SchedulerError` | Recv 断开 → cancel BankingStage；Send 断开只 warn |
| `SchedulerController::process_transactions` | 调用 | `GreedyScheduler::schedule` | 仅 `Consume` 决策 | `SchedulingSummary` | 冲突/线程满计入 unschedulable |
| `GreedyScheduler::schedule` | 发送 | `ConsumeWorker` 的 `Sender<ConsumeWork>` | 无锁冲突一批 tx + MaxAge | worker `try_recv` | 目标线程 channel 满则该线程本轮不可调度 |
| `consume_worker.rs:ConsumeWorker::consume` | 调用 | `consumer.rs:Consumer::process_and_record_aged_transactions` | leader `Bank`、txs、max_ages | `ProcessTransactionBatchOutput` | 无 bank 则整批回退 scheduler |
| `consumer.rs:execute_and_commit_transactions_locked` | 调用 | `poh/.../TransactionRecorder::record_transactions` | `bank_id` + 已执行成功 txs | `RecordTransactionsSummary` | `MaxHeightReached` 等：不 commit，全部 immediately retryable |
| `consumer.rs:execute_and_commit_transactions_locked` | 调用 | `committer.rs:Committer::commit_transactions` | 仅 PoH 成功且 processed_count≠0 | `CommitTransactionDetails` | `bank.commit_transactions`；更新优先费缓存；可选 RPC status |
| `tpu.rs:Tpu::new_with_client` | 调用 | `forwarding_stage.rs:spawn_forwarding_stage` | `forward_stage_receiver`、`ForwardingClientConfig`、`ForwardAddressGetter` | `solFwdStage` + 密钥更新器 | 无 leader 联系方式 → 发送失败 |
| `ForwardingStage::forward_buffered_packets` | 调用 | `TpuClientNextClient::send_transactions_in_batch` | 优先级最高且过令牌桶的 wire bytes | — | 超 12MB/s 丢；未质押/已转发/discard 早在 buffer 时过滤 |
| `tpu.rs:Tpu::new_with_client` | 调用 | `tpu_entry_notifier.rs:TpuEntryNotifier::new` | `entry_receiver`、`entry_notification_sender` | `(broadcast_receiver, Some(notifier))` | Broadcast 落后则阻塞并反压 PohRecorder |
| `tpu.rs:Tpu::new_with_client` | 调用 | `scheduler_bindings_server.rs:spawn` | Unix、`scheduler_bindings.ipc`、`banking_control_sender` | `solBindingSrv` 线程 | 每连接 spawn `BankingControlMsg::External` |
| `validator.rs` | 创建 | `unified_scheduler_pool::DefaultSchedulerPool::new` → `bank_forks.install_scheduler_pool` | `unified_scheduler_handler_threads` | 挂 BankForks | 跨篇见 26 篇 / 16 篇 |
| `Tpu::join` | 依次 join | Fetch → SigVerify → Banking → Forwarding → StakedNodes → 两条 QUIC →（Notifier）→ Broadcast | `Validator::close` | 返回 | 见 11.3 |

---

## 10. 调用时序与决策流程

### 10.1 领导者出块时序（非投票）

```mermaid
sequenceDiagram
    participant Client
    participant "quic.rs spawn_stake_weighted_qos_server" as QuicTpu
    participant "sigverify.rs SigVerifyWorkerPool" as SigVerify
    participant "SchedulerPriorityFloor" as Floor
    participant "receive_and_buffer.rs" as Ingress
    participant "check_worker.rs" as Check
    participant "scheduler_controller.rs" as Sched
    participant "greedy_scheduler.rs" as Greedy
    participant "consume_worker.rs" as Consume
    participant "consumer.rs Consumer" as Consumer
    participant "TransactionRecorder" as PohRec
    participant "committer.rs Committer" as Commit
    participant "TpuEntryNotifier" as Notifier
    participant "BroadcastStage" as Broadcast

    Client->>QuicTpu: QUIC uni-stream 交易字节（SwQoS 校验质押）
    QuicTpu->>SigVerify: try_send PacketBatch
    Note over QuicTpu: bounded 50_000，满丢新，不阻塞
    SigVerify->>Floor: get()
    alt floor > 0 且优先级过低
        SigVerify-->>SigVerify: set_discard，跳过验签
    else 保留
        SigVerify->>SigVerify: deduper + ed25519_verify_serial
        SigVerify->>Ingress: BankingPacketSender.send (EvictingSender)
        SigVerify->>Sched: 旁路 try_send 到 ForwardingStage
        Ingress->>Check: Bytes 预检
        Check-->>Ingress: PrecheckResult
        Ingress->>Sched: 插入优先级容器 (100_000)
        Sched->>Floor: 饱和则 set(min_priority)
        Sched->>Greedy: schedule Consume
        Greedy->>Consume: ConsumeWork
        Consume->>Consumer: process_and_record_aged_transactions
        Consumer->>PohRec: record_transactions
        PohRec-->>Consumer: Ok 或 MaxHeightReached
        alt 记录成功
            Consumer->>Commit: commit_transactions
            PohRec->>Notifier: WorkingBankMessage
            Notifier->>Broadcast: 广播（落后则阻塞反压 PoH）
        else 记录失败
            Consume-->>Sched: retryable 整批返回（immediately_retryable）
        end
    end
```

### 10.2 非 leader 转发时序

```mermaid
sequenceDiagram
    participant Client
    participant "sigverify.rs" as SigVerify
    participant "forwarding_stage.rs" as Fwd
    participant "FetchStage 下一节点" as NextFetch
    participant "下一节点 SigVerify" as NextSig

    Client->>SigVerify: 连到非 leader
    SigVerify->>Fwd: try_send (batch)
    Note over SigVerify: BankingStage 并行收到同一 Arc batch 后 clear/hold
    Fwd->>Fwd: initial_packet_meta_filter：质押且未 FORWARDED 且未 discard
    Fwd->>Fwd: 优先级容器 + 12MB/s 令牌桶 + 128 一批
    Fwd->>NextFetch: QUIC tpu_forwards
    NextFetch->>NextFetch: flags |= FORWARDED
    alt would_be_leader
        NextFetch->>NextSig: 进入出块流水线
    else 仍不是即将 leader
        NextFetch-->>NextFetch: discard（num_packets_discarded）
    end
```

### 10.3 DecisionMaker 决策流程

```mermaid
flowchart TD
    A["DecisionMaker::make_consume_or_forward_decision"] --> B{"working_bank?"}
    B -->|是| C["BufferedPacketsDecision::Consume"]
    B -->|否| D{"next_leader_slot_range?"}
    D -->|None| E["Forward"]
    D -->|有| F{"slots_until_leader"}
    F -->|"< 2 (FORWARD_TRANSACTIONS_TO_LEADER_AT_SLOT_OFFSET)"| G["Hold"]
    F -->|"< 20 (HOLD_TRANSACTIONS_SLOT_OFFSET)"| H["ForwardAndHold"]
    F -->|else| E

    C --> I["Scheduler: GreedyScheduler.schedule"]
    E --> K["Scheduler: clear_container"]
    H --> M["Scheduler: 不调度，继续收包"]
    G --> O["持有缓冲，不执行"]
```

### 10.4 优先级地板状态机

```mermaid
stateDiagram-v2
    [*] --> Unsaturated: "new / clear / floor=0"
    Unsaturated --> Saturated: "buffer_size >= 99% 容量 或 本轮容量丢包"
    Saturated --> Unsaturated: "buffer_size < 95% 且 本轮无容量丢包"
    Saturated --> Saturated: "publish_floor = 队列最小优先级"
    Unsaturated --> Unsaturated: "publish_floor = 0"
    Saturated --> [*]: "Drop 时 clear"
    Unsaturated --> [*]: "Drop 时 clear"
```

### 10.5 Consumer 提交闸门

```mermaid
flowchart TD
    P["QosService 预留成本并挑选"] --> L["bank.prepare_sanitized_batch_with_results 加锁"]
    L --> X["SVM load_and_execute"]
    X --> R["entry_bytes_budget.reserve"]
    R -->|超限| F["当作 MaxHeightReached，不 commit"]
    R -->|成功| REC["TransactionRecorder.record_transactions"]
    REC -->|MaxHeightReached 等| F
    REC -->|Ok| C{"processed_count != 0?"}
    C -->|是| COM["Committer.commit_transactions"]
    C -->|否| N["NotCommitted 列表"]
    COM --> Q["QosService.remove_or_update_costs"]
    F --> Q2["退还预留成本"]
    F --> RET["retryable immediately"]
```

---

## 11. 并发、背压、关闭语义

### 11.1 线程清单（一个 Validator 的 TPU 侧）

| 名字模式 | 数量 | 阻塞点 |
|---|---|---|
| `solQuicTpu` / `solQuicTpuFwd` | 2 个 runtime | QUIC accept/read；出站仅 try_send |
| `solFetchStgFwRx` | 1 | `forwarded_packet_receiver.recv` |
| `solSigVerifyXX` | `tpu_sigverify_threads` | worker 任务通道 |
| `solSigVerSvc` | 1 | sleep 10ms |
| `BankingMgr` | 1 | tokio select |
| `solBnkChkXX` | 8 | `recv` Bytes；`send` 结果可阻塞 |
| `solCoWorkerXX` | N（默认 4，最大 64） | `try_recv` + backoff |
| `solBnkTxSched` | 1 | 忙循环 + 10ms 收包超时 |
| `solFwdStage` | 1 | 10ms recv_timeout |
| `solBindingSrv` | 1（Unix 可选） | IPC accept |
| Broadcast / staked updater / 可选 entry notifier | 额外 | 见各自模块 |

> 已无 `solQuicTVo` / `solRcvrTpuVotXX` / `solCiVoteLstnr` / `solCiProcVotes` / `solBanknStgVote` 等投票线程（随投票组件删除）。

### 11.2 关闭

`Tpu::join`（anchors L304-323）：依次 join Fetch → SigVerify → Banking → Forwarding → StakedNodes → `tpu_quic_t` → `tpu_forwards_quic_t` →（可选 `TpuEntryNotifier`）→ `broadcast_stage`。

`BankingStageHandle::join` 先 `banking_shutdown_signal.cancel()`。管理循环看到 cancel 后置 `worker_exit_signal`，等 `FuturesUnordered` 收完。scheduler 若因 channel 断开退出，也主动 cancel。

`SigVerifyStage::Drop` 会 join servicer；`SigVerifyWorkerPool::Drop` 置 exit 并 join workers。

---

## 12. 可观测性

指标名是重新实现时应对齐的契约（至少不要静默吞掉这些失败）：

| datapoint / 字段 | 来源 | 含义 |
|---|---|---|
| `tpu-verifier` | `SigVerifierStats` | batches、packets、dedup、valid、verify_us、priority_floor 丢包、`eviction_drops` |
| `fetch_stage-forwards` | `ForwardingStats`（`fetch_stage.rs` L17） | sent / discarded（非即将 leader）/ dropped（channel 满）；REPORT_INTERVAL=2s |
| `StreamerStats` 原子计数 | QUIC | 连接、stream、`try_send` Full/Disconnected、质押/非质押 chunk |
| ForwardingStage 3s 指标 | `ForwardingStageMetrics` | received、forwarded、dropped_on_capacity/data_budget/send |
| scheduler interval/slot metrics | `SchedulerCountMetrics` / `SchedulerTimingMetrics` | scheduled、unschedulable、priority min/max |
| `ConsumeWorkerMetrics` | 每 worker | 消息数、执行结果 |
| `LeaderExecuteAndCommitTimings` | `leader_slot_timing_metrics.rs` | 出块执行与提交耗时 |

日志线程名（`solQuicTpu`、`solBnkTxSched` 等）是运维 grep 的稳定锚点，重实现时建议保留。

---

## 13. 测试覆盖与缺口

以下 `#[cfg(test)]` 用例名与行号来自静态扫描（`sr_tools.py` / `grep`），**未运行测试**。

### 13.1 覆盖（静态）

| 文件 | 用例（行号） | 契约 |
|---|---|---|
| `banking_stage.rs` | `test_banking_stage_shutdown1`（L720）、`test_banking_stage_entries_only_central_scheduler`（L772）、`test_banking_stage_entryfication`（L884）、`test_bank_record_transactions`（L992） | 启停、合法入 entry、冲突 entry 边界、PoH bank_id 闸门 |
| `banking_channels.rs` | `test_send_evicts_oldest_batch_when_full`（L93） | EvictingSender 挤最旧 |
| `decision_maker.rs` | `test_alpenglow_decision_with_stopped_ticks`（L110） | alpenglow 决策 |
| `check_worker.rs` | `bounded_result_queue_does_not_drop_results`（L117）、`prefers_active_leader_bank_over_highest_working_fork`（L148） | 结果不丢；leader bank 优先 |
| `receive_and_buffer.rs` | 预检/容量/驱逐/nonce 相关用例 | 见 6.3 失败顺序 |
| `scheduler_controller.rs` | `test_receive_then_schedule`（L958）、`test_unexpected_batch_id`（L993）、`test_schedule_consume_single_threaded_no_conflicts`（L1018）/_conflict（L1078）、`test_clear_container_clears_nonce_entry`（L836）、`test_incremental_recheck_clears_nonce_entry`（L871）、`test_scheduling_bank_waits_for_in_flight_and_adopts_latest_bank`（L653）、`test_create_transaction_view_receive_and_buffer`（L704） | 调度/清空/nonce/in-flight |
| `greedy_scheduler.rs` | `test_schedule_single_threaded_scheduling_cu_limit`（L525）、scan_limit（L551）、batch_size（L577）、entry_bytes_target（L603）、conflict（L640）、thread_selection（L662）、scan_past_highest_priority（L682）、local_fee_markets（L722） | 预算/扫描/batch/entry/冲突/线程/费市场 |
| `consume_worker.rs` | `test_worker_consume_no_bank`（L2424）/_drains_queue（L2472）/wrong_slot（L2525）/simple（L2583）/self_conflicting（L2637）/multiple_messages（L2695）/ttl（L2776）/backoff（L2937）；`test_run_execute_happy_path`（L1427）/failed_transaction（L1461）/stale_blockhash（L1752）等 | 消费/背压/退避 |
| `consumer.rs` | `test_bank_process_and_record_transactions`（L768）/_all_unexecuted（L920）/cost_tracker（L967）/cost_tracker_noop（L1093）/account_in_use（L1143） | 执行/记账/回滚 |
| `qos_service.rs` | `test_compute_transaction_costs`（L244）/select_transactions_per_cost（L279）/update_and_remove_committed（L328）/not_committed（L408）/mixed_execution（L453）/min_one_page_cost_reserved（L550）/refund（L582、L635） | 成本挑选/提交回滚 |
| `sigverify_stage.rs` | `test_sigverify_stage_with_same_tx`（L287）/without_same_tx（L292）/stage（L296）/tx_v1（L357） | 去重、tx v1 gate |
| `forwarding_stage.rs` | `test_initial_packet_meta_filter`、`test_forwarding`（L654 附近） | 元数据过滤、分通道转发 |
| `tpu_entry_notifier.rs` | `test_block_footer_notification_and_forwarding`（L181） | entry 扇出与转发 |

### 13.2 缺口 / 风险（推断，未运行测试）

- `sigverify.rs` 与 `fetch_stage.rs` **没有** `#[cfg(test)]` 用例（grep 实测）。
- `tpu.rs` **没有** 单元测试；装配错误只能靠 Validator / local-cluster。
- `SchedulerPriorityFloor` 与 SigVerify 的闭合回路缺少端到端测试（scheduler 测 saturation，sigverify 测 stage 时单独传入 floor）。
- `enable_block_production_forwarding=false` 时非投票不转发，无对应单元测试。
- QUIC `try_send` 满载丢包与 EvictingSender 竞态没有 BankingStage 级断言。
- 投票路径（现属 Votor）已不在本篇测试范围，相关旧测试随 vote_worker 等删除。

---

## 14. 重新实现检查清单

实现等价 TPU 时，下列项必须可逐条打勾。

### 14.1 必须保持的行为契约

- [ ] 非投票只从 QUIC `transactions_quic` 进入；**没有 UDP 交易口**。
- [ ] 转发只从 QUIC `transactions_forwards_quic` 进入。
- [ ] 两条容量：`TPU_CHANNEL_SIZE=50_000`、`TPU_FORWARD_CHANNEL_SIZE=50_000`；转发旁路 `50_000`。
- [ ] 网络线程永不因验签/执行阻塞；满则 `try_send` 失败。
- [ ] 非投票在饱和时于**验签前**丢 `priority <= floor`；`floor=0` 关闭。
- [ ] `Forward` 决策下 BankingStage **不**向下一 leader 发包；转发只发生在 `ForwardingStage`。
- [ ] 转发出站要求：质押来源、未 discard、未 `FORWARDED`。
- [ ] 入站 TPU-fwd 必须打 `FORWARDED`，且仅当 `would_be_leader(HOLD_TRANSACTIONS_SLOT_OFFSET)` 才进入本机验签。
- [ ] 执行成功后先 `record_transactions` 再 `bank.commit_transactions`；记录失败不提交状态。
- [ ] 错误 `bank_id` 记录返回 `MaxHeightReached` 且不产生 entry。
- [ ] 冲突账户不能在同一可重放 entry 视图里被当成互不相关的并行成功（`test_banking_stage_entryfication`）。
- [ ] consume worker 上限 64；check worker（8）与 consume worker 数量解耦。
- [ ] 上游 banking channel 断开必须关掉整个 BankingStage 并 fallback 重生，而不是空转。
- [ ] `SchedulerPriorityFloor` 水位：饱和 99%、解除 95%、Drop 时 clear。
- [ ] `Tpu::join` 顺序覆盖 Fetch、SigVerify、Banking、Forwarding、StakedNodes、两条 QUIC、Notifier、Broadcast。

### 14.2 可以替换的技术实现

- [ ] Deduper 可用其它近似成员结构，但假阳性需可配置且会复位。
- [ ] `GreedyScheduler` 可换成别的 `Scheduler` 实现，只要仍用 `ConsumeWork`/`FinishedConsumeWork` 与 `ThreadAwareAccountLocks` 账户锁位图。
- [ ] QUIC 库可换，但 ALPN、单交易 stream 窗口、stake-weighted QoS 语义要在。
- [ ] Forwarding 的 QUIC 客户端可用其它连接池，但 `tpu_forwards(Protocol::QUIC)` 地址获取语义要在。
- [ ] 指标后端可换，但不能把 Full/eviction 变成静默失败。

### 14.3 建议实现顺序与每阶段闭环

1. **通道与假 streamer：** 固定容量 bounded channel + `try_send`。验收：满载计数器增加且线程不堵。
2. **SigVerify：** 去重 + 验签 + 优先级地板 + 转发旁路。验收：对标 `test_sigverify_stage_with_same_tx`。
3. **DecisionMaker + 空 Consumer：** 只区分 Consume/Hold/Forward。验收：对标 `test_alpenglow_decision_with_stopped_ticks`。
4. **Consumer + TransactionRecorder 假 PoH：** 先 record 后 commit。验收：对标 `test_bank_record_transactions` 与 `test_bank_process_and_record_transactions`。
5. **check_worker + ReceiveAndBuffer + GreedyScheduler + ConsumeWorker：** 验收：`test_banking_stage_entries_only_central_scheduler`、冲突 entry 测试。
6. **ForwardingStage + FetchStage FORWARDED：** 验收：单元过滤测试 + 概念上对齐 `local-cluster` `test_forwarding`。
7. **PriorityFloor 闭合：** 容器 99%/95% 水位与 SigVerify 丢包计数。
8. **QUIC + 真实 Validator 装配：** 对标 `test_spend_and_verify_all_nodes`（**未运行测试**，需在集成环境执行）。

### 14.4 客观验收条件

- 单节点：合法 transfer 出现在 PoH entry，重放后余额正确；discard 与 AccountNotFound 不影响正确收款账户。
- 冲突两笔 transfer 重放后余额不是两者之和。
- 复制者只连非 leader 时交易仍能确认（转发路径）。
- 人为填满 `TPU_CHANNEL_SIZE` 时 QUIC 线程 CPU 有上限且进程不 OOM（丢包而非无限缓冲）。
- 关闭 `exit` 后 `Tpu::join` 返回，无残留线程（对标 `test_banking_stage_shutdown1` 的局部版本）。

---

## 15. 源码阅读建议顺序

不要从 `qos_service.rs` 或 `leader_slot_timing_metrics.rs` 开始。按调用链读：

1. [01-架构总览.md](01-架构总览.md) 与 [02-运行入口与生命周期.md](02-运行入口与生命周期.md)，建立 Validator 启动顺序。
2. `core/src/validator.rs` 中 `Channels::new`（约 1090 行）与 `Tpu::new_with_client` 调用点（约 1667-1710 行）。
3. `core/src/tpu.rs` 全文：channel 常量、`TpuSockets`、装配顺序。
4. `core/src/banking_channels.rs`：`Channels` 与 `BankingPacketSender`（注意 tpu/gossip 死通道）。
5. 测试：`banking_stage.rs` 的 `test_banking_stage_shutdown1` / `entries_only_central_scheduler` / `entryfication` / `bank_record_transactions`、`sigverify_stage.rs`、`forwarding_stage.rs` 的 `test_forwarding`。
6. `streamer/src/quic.rs` 的 `spawn_stake_weighted_qos_server` + `spawn_runtime_and_server`，`net-utils/src/quic_socket.rs` 的 `into_quic_sockets`。
7. `fetch_stage.rs` 全文（很短，但 FORWARDED 语义关键）。
8. `sigverify_stage.rs:new` → `sigverify.rs:run_transaction_task` → `apply_priority_floor_to_batch`。
9. `banking_stage.rs:new_num_threads` → `spawn_internal_central`。
10. `transaction_scheduler/check_worker.rs` → `receive_and_buffer.rs:precheck_transaction` → `scheduler_controller.rs:run` → `greedy_scheduler.rs:schedule` → `decision_maker.rs`。
11. `consume_worker.rs:run/consume` → `consumer.rs:process_and_record_aged_transactions` → `execute_and_commit_transactions_locked` → `committer.rs` → `qos_service.rs`。
12. `forwarding_stage.rs`（filter、令牌桶、`ForwardAddressGetter`）。
13. `tpu_entry_notifier.rs` + `scheduler_bindings_server.rs`。
14. `banking-stage-ingress-types/src/lib.rs` 的 `SchedulerPriorityFloor`。
15. 再读 [15-PoH与出块.md](15-PoH与出块.md) 与 [16-共识Votor与Alpenglow.md](16-共识Votor与Alpenglow.md)（投票与出块跨界）。

---

## 16. 源码索引表

| 文件 | 关键符号 | 偏移（impl 内） |
|---|---|---|
| `core/src/tpu.rs` | `TpuSockets` +0；`Tpu` +0；`new_with_client` +2；`join` +218 | |
| `core/src/fetch_stage.rs` | `ForwardingStats` +0；`FetchStage::new` / `handle_forwarded_packets` / `join` | |
| `core/src/sigverify_stage.rs` | `SigVerifyStage`；`SigVerifyStage::new`；常量 `DEDUPER_NUM_BITS` 等 | |
| `core/src/sigverify.rs` | `SigVerifyWorkerStats`；`run_transaction_task`；`try_forward` +245；`apply_priority_floor_to_batch` +261 | |
| `core/src/banking_channels.rs` | `VOTE_CHANNEL_CAPACITY` +0；`NON_VOTE_CHANNEL_CAPACITY` +5；`Channels` +9；`BankingPacketSender` +52 | |
| `core/src/banking_stage.rs` | `TOTAL_BUFFERED_PACKETS` +0；`BankingStage::new_num_threads` +38；`run`；`spawn_internal_central`；`BankingControlMsg` | |
| `core/src/banking_stage/decision_maker.rs` | `BufferedPacketsDecision` +0；`make_consume_or_forward_decision_at` +46；`make_decision_alpenglow` +56 | |
| `core/src/banking_stage/transaction_scheduler/check_worker.rs` | `spawn_check_workers` +0；`run_check_worker` +31；`preferred_working_bank` +51 | |
| `core/src/banking_stage/transaction_scheduler/receive_and_buffer.rs` | `PrecheckedTransaction`；`precheck_transaction`；`ReceiveAndBuffer`；`TransactionViewReceiveAndBuffer` | |
| `core/src/banking_stage/transaction_scheduler/scheduler_controller.rs` | `CHECK_CHUNK` +0；`SATURATION_BUFFER_PCT` +5；`DESATURATION_BUFFER_PCT` +7；`SchedulerConfig` +38；`SaturationState` +57；`SchedulerController::new` +147；`run` +182；`update_scheduler_priority_floor` +369；`CostPacer` | |
| `core/src/banking_stage/transaction_scheduler/greedy_scheduler.rs` | `GreedySchedulerConfig`；`GreedyScheduler::schedule` | |
| `core/src/banking_stage/consume_worker.rs` | `ConsumeWorker::run` / `consume` / `retry_drain` / `retry` | |
| `core/src/banking_stage/consumer.rs` | `process_and_record_transactions` +10；`process_and_record_aged_transactions` +46；`process_and_record_transactions_with_pre_results` +66；`execute_and_commit_transactions_locked` +147 | |
| `core/src/banking_stage/committer.rs` | `CommitTransactionDetails`；`Committer::commit_transactions` | |
| `core/src/banking_stage/qos_service.rs` | `select_and_accumulate_transaction_costs`；`compute_transaction_costs`；`select_transactions_per_cost`；`remove_or_update_costs` | |
| `core/src/banking_stage/leader_slot_timing_metrics.rs` | `LeaderExecuteAndCommitTimings` | |
| `core/src/forwarding_stage.rs` | `ForwardingClientConfig`；`ForwardAddressGetter`；`spawn_forwarding_stage`；`ForwardingStage`；`forward_buffered_packets`；`TpuClientNextClient` | |
| `core/src/tpu_entry_notifier.rs` | `TpuEntryNotifier::new` / `send_entry_notification` / `join` | |
| `core/src/scheduler_bindings_server.rs` | `spawn` | |
| `core/src/validator.rs` | `Channels::new`（~L1090）；`DefaultSchedulerPool::new`（L1112）；`Tpu::new_with_client`（L1667-1710） | |
| `banking-stage-ingress-types/src/lib.rs` | `BankingPacketBatch`；`SchedulerPriorityFloor` | |
| `streamer/src/quic.rs` | `SwQosQuicStreamerConfig` +562；`spawn_runtime_and_server` +595；`spawn_stake_weighted_qos_server` +645 | |
| `net-utils/src/quic_socket.rs` | `into_quic_sockets` +102 | |
| `unified-scheduler-pool/src/lib.rs` | `DefaultSchedulerPool` | |
| `scheduling-utils/src/thread_aware_account_locks.rs` | `ThreadAwareAccountLocks` | |

---

> 本稿由 `sr_drift.py` / `sr_tools.py` 静态取证生成，未运行测试。所有源码引用使用「文件全路径 + `Cls.symbol +N`（impl 块内偏移）」，行号与 HEAD `a949e797…` 一致。证据与待确认项见 `docs/sourceReader/.progress/evidence/13-tpu.md`。
