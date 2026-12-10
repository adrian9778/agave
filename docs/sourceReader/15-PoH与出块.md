# 15 PoH 与出块

> 状态：已复核（HEAD 对齐）
> 生成日期：2026-08-15（首稿）
> 复核日期：2026-12-09（对照 `adrian @ a949e797668070e5493bca693c5f1e9fced8b161` 重核）
> 基准提交：`a949e797668070e5493bca693c5f1e9fced8b161`（当前 HEAD）
> 上一版基准：`edced10bf1f55b169ba72484804a39e5c3a891a1`（区间 1492 提交）
> 工作区：clean（仅 docs/sourceReader/ 与 scripts/sync.sh 未跟踪）
> 源码范围：`poh/src/lib.rs`、`poh/src/poh_recorder.rs`、`poh/src/record_channels.rs`、`poh/src/transaction_recorder.rs`、`core/src/block_creation_loop.rs`、`core/src/block_creation_loop/rewards/*`、`core/src/block_creation_loop/stats.rs`、`entry/src/recorder_message.rs`、`entry/src/poh.rs`、`core/src/validator.rs` 中 `PohRecorder::new_with_clear_signal` 与 `BlockCreationLoop::new` 的装配、`core/src/replay_stage.rs`（`VotorEvent::Block` 衔接）、`votor/src/event.rs`、`votor/src/consensus_pool_service.rs`、`votor/src/slot_clock.rs`、`votor-messages/src/migration.rs`、`votor-messages/src/consensus_message.rs`、`runtime/src/bank.rs`、`runtime/src/leader_schedule_utils.rs`、`ledger/src/leader_schedule_cache.rs`
> 生成方式：源码、测试、配置与部署资产静态核实（未运行测试）

> ⚠️ 重大变更（相对上一版基准）：Tower 出块路径已整体删除——`poh/src/poh_service.rs`、`poh/src/poh_controller.rs`、`core/src/poh_service.rs` 均不存在（提交 `ccd378c073 "poh: remove PohService (#16781)"`）。**Alpenglow 的 BlockCreationLoop 是当前唯一出块器**。`PohRecorder::enable_alpenglow`、`MigrationStatus::{set_poh_service_started,shutdown_poh,poh_service_is_shutting_down}` 等"与 PohService 交接"的 API 已全部删除。本文按当前代码重写。

---

## 快速摘要

### 架构总览（模块与依赖）

PoH（Proof of History）是 Solana 出块的时间根基：一条由 leader 连续哈希产生的链，把"墙钟时间"压缩进哈希序列，让整个网络**无需交互**即可为事件排序、校验历史。出块 = leader 把交易打包进 PoH 哈希链，在广播窗口内完成块体（shredding）并把块标记广播出去。

**关键架构事实（本版）**：

1. **出块器只有一个：`BlockCreationLoop`（BCL）**，线程名 `solBlkCreatLoop`，位于 `core/src/block_creation_loop.rs:102`。它不属于 tpu，而是 validator 直接装配、由 `tvu` 侧（votor）派发 leader window 驱动。
2. `poh` crate 只剩 **3 个模块**：`poh/src/poh_recorder.rs`（核心记录器）、`poh/src/record_channels.rs`（不丢包的有界预约通道）、`poh/src/transaction_recorder.rs`（银行提交前把交易混入 PoH）。`poh/src/lib.rs` 只导出这 3 个模块。
3. **BCL 与 votor 的闭环**：votor（`votor/src/consensus_pool_service.rs`）在 ParentReady 事件后，若本机是该窗口 leader，发 `VotorEvent::ProduceWindow(LeaderWindowInfo)` → BCL 收到 → `produce_window` 产出一串块 → 块完成 → shred 广播 + replay → `core/src/replay_stage.rs:1647` 发 `VotorEvent::Block(CompletedBlock)` 回 votor 投票。
4. **leader 判定**由 `LeaderScheduleCache::slot_leader_at` 决定（`core/src/block_creation_loop.rs:1391`），不再依赖旧 `PohRecorder::reached_leader_slot` 的 tick-height 驱动。
5. **PohRecorder 仍承担哈希不变量**：`record` 直接把交易 mixin 进 `last_entry_hash`（`hashv([last_entry_hash, mixin])`，`poh/src/poh_recorder.rs:364`），`tick_alpenglow` 在块末产一个 alpentick（`poh/src/poh_recorder.rs:1005`）。

### 核心调用序列（本机是 leader 的某个窗口如何产出一个块并广播）

以下为**一个完整窗口**的逐步装配（对应"选一个 leader 窗口产出并广播一个块"）：

```
votor::consensus_pool_service::add_produce_block_event       （ParentReady 已到、slot_leader==本机）
  └─ parent_ready_tracker.block_production_parent(start_slot) → Parent(parent_block)
      └─ VotorEvent::ProduceWindow(LeaderWindowInfo{start_slot,end_slot,parent_block,block_timer})
          （经 leader_window_info_receiver 送达 BCL）
BlockCreationLoop::start_loop (L259)
  └─ select_freshest_window → (info, fast_leader_handover)
      └─ produce_window (L725)
          ├─ update_leader_window_clock(ctx, start_slot, block_timer)     (L733 → alpenglow_slot_clock.update_leader)
          ├─ produce_first_slot (L602)                                    (第一个块，父=parent_block)
          │    ├─ request_reward_certs (L669)                              （并行：等父前先请求奖励证书）
          │    └─ start_leader_wait_for_parent_replay(slot, parent_block.slot, Some(parent_block.block_id), ...)
          │         └─ maybe_start_leader → create_and_insert_leader_bank (L1378)
          │              ├─ leader_schedule_cache.slot_leader_at (L1391)   （≠本机→LeaderIdentityMismatch）
          │              ├─ ReplayStage::new_bank_from_parent_with_notify().mark_leader_bank (L1434)
          │              ├─ bank_forks_controller.insert_bank (L1458)
          │              └─ set_bank_and_send_slot_start + record_receiver.restart(bank_id) (L1467/L1474)
          │         └─ produce_slot (L679) → record_and_complete_block (L768)
          │              ├─ select_biased! { leader_window_info_receiver→process_parent_ready   (FLH/换父)
          │              │                | record_receiver.inner()→poh_recorder.record(...)   (交易混入哈希)
          │              │                | select_timeout(block_time_left) }
          │              ├─ shutdown_and_drain_record_receiver (L1190)     （时间到，收尾）
          │              ├─ recv_reward_certs (L869)
          │              ├─ bank.wait_for_inflight_commits(); produce_block_footer; update_bank_with_footer_fields
          │              └─ tick_alpenglow(max_tick_height, footer)        (poh/src/poh_recorder.rs:1005，末 tick + footer 一起 flush)
          │                   └─ flush_cache(true, Some(footer)) → wait_for_freeze_and_send_footer (poh_recorder.rs:572)
          │                        └─ RecorderMessage::Marker(BlockFooterV1) → broadcast shred
          ├─ for slot in (start+1)..=end_slot:
          │    └─ produce_intra_window_slot (L635) → start_leader_wait_for_parent_replay(slot, slot-1, None, ...) → produce_slot
          └─ 块完成 → shred 广播 + replay
               └─ core/src/replay_stage.rs:1647: VotorEvent::Block(CompletedBlock{slot, bank})   （回 votor 投票）
```

**易错点与边界条件**：

- **`record` 先于 `commit`**：BankingStage `core/src/banking_stage/consumer.rs:430` 先把交易 `record` 进 PoH，成功才 `commit`；record 失败把整批标 `immediately_retryable` 返回，不 commit。保证重放端看到的账户状态与哈希链严格对齐。
- **`set_bank_and_send_slot_start` 三连**：BCL `create_and_insert_leader_bank` 一次调用同时完成 `set_bank` + 发 `RecorderMessage::SlotStart`（唤醒 broadcast 产 header） + `record_receiver.restart(bank_id)`（唤醒 BankingStage）。顺序错会断链。
- **块完成时间预算**：`block_timeout = ns_per_slot*(leader_slot_index+1) - 6ms - 50ms`（`core/src/block_creation_loop.rs:468-473`），`TIME_TO_COMPLETE_BLOCK_BROADCAST=6ms` 留给收尾，`BLOCK_PRODUCTION_BUFFER=50ms` 留给广播在窗口间留出空隙。
- **FLH / sad 换父**：窗口内收到新的 `LeaderWindowInfo`（同 slot 换父）→ `handle_parent_ready` 走 sad 路径：**先 `shutdown_and_drain_record_receiver` 再 `send_update_parent`**，防止 UpdateParent 标记后旧 bank 又 record 造成分叉（`core/src/block_creation_loop.rs:1045-1168`）。
- **同 slot 换父要比对 `bank_id`**：`create_and_insert_leader_bank` L1410 `start_bank_id() != parent_bank.bank_id()` 才 `reset_poh_recorder`——只比 slot 不够（FLH 能在同 slot 换父）。
- **`record` 不 panic、错误上抛**：BCL 循环里 `poh_recorder.record(...)?`（`block_creation_loop.rs:~828`）；`MaxHeightReached`/`ChannelDisconnected` 等错误走 `abort_failed_working_bank`，不崩 validator。
- **`RecordReceiver` 必须先 shutdown 才能 restart**：`reset_poh_recorder` L418 `assert(record_receiver.is_shutdown() && is_safe_to_restart())`。BCL 每次窗口开始/换父都要先清再开。
- **奖励证书并行**：`request_reward_certs` 在 `start_leader_wait_for_parent_replay` **之前**发起，让奖励请求与等父重放并行（注释 L669-677）。

---

## 目录

1. [Why：PoH 为什么必须存在](#1-whypoh-%E4%B8%BA%E4%BB%80%E4%B9%88%E5%BF%85%E9%A1%BB%E5%AD%98%E5%9C%A8)
2. [What：tick、entry、模块边界](#2-whattickentry%E6%A8%A1%E5%9D%97%E8%BE%B9%E7%95%8C)
3. [装配：Validator 如何把出块器焊在一起](#3-装配validator-如何把出块器焊在一起)
4. [record_channels：不丢包的有界预约](#4-record_channels不丢包的有界预约)
5. [BankingStage 如何 record 交易](#5-bankingstage-如何-record-交易)
6. [PohRecorder：working bank、tick cache、flush](#6-pohrecorderworking-banktick-cacheflush)
7. [BlockCreationLoop：唯一出块器（逐函数）](#7-blockcreationloop唯一出块器逐函数)
8. [votor 如何派发 leader 窗口](#8-votor-如何派发-leader-窗口)
9. [Alpenglow tick/marker 形态与迁移门闩](#9-alpenglow-tickmarker-形态与迁移门闩)
10. [关键调用表](#10-关键调用表)
11. [图](#11-图)
12. [测试如何覆盖这些契约](#12-测试如何覆盖这些契约)
13. [已移除能力的历史与对照](#13-已移除能力的历史与对照)
14. [从零重新实现检查清单](#14-从零重新实现检查清单)
15. [源码阅读建议顺序](#15-源码阅读建议顺序)

---

## 1. Why：PoH 为什么必须存在

在分布式系统里，共识最贵的就是"给事件排序"。经典 BFT 用大量消息往返确认先后（通讯开销 O(n²)）。Solana 换了个思路：**让 leader 把时间本身写进数据**。

PoH 是一串**顺序哈希**：`h_0 = H(seed)`、`h_1 = H(h_0)`、`h_2 = H(h_1)` … 每计算一次哈希都消耗真实时间（SHA-256 无法并行跳过），因此：

- **证明经过**：拿到 `h_k`，任何人都能算出要继续产生第 k+1 个哈希得花多少真实时间。
- **证明先后**：一条链上的两件事天然有序，无需额外协议。
- **证明包含**：某条交易 `tx` 只要混进链中（`hash = H(h_{i-1} || tx)`），就"钉"在了那个时间点，事后不可抵赖、不可重排。

leader 把交易混进这条链（`record`），把空跑时间填成 tick（`tick` / alpentick），最后把整块 hash 出来的 `block_id` 作为该块的锚。接收方验块 = 重算这条哈希链是否连续（`entry/src/poh.rs` 的 verify 逻辑 + `poh_recorder.rs` 的 `test_poh_recorder_block_entries_verify`）。

PoH 本身不提供共识，它提供**一个被普遍接受的时间轴**，共识在其上运行。

---

## 2. What：tick、entry、模块边界

### 2.1 术语

| 术语 | 含义 |
|---|---|
| `tick` | 一个"空" Entry（无交易），哈希推进一次，标记时间间隔。**Alpenglow 块内几乎不再有空 tick**，只在块末产一个 alpentick |
| `alpentick` | 块体末尾的最后一个 tick，与块 footer 一起 flush（`poh_recorder.rs:1005 tick_alpenglow`） |
| `Entry` | PoH 链上的最小记录：`{num_hashes, hash, transactions}` |
| `RecorderMessage` | 走同一记录通道的消息：`SlotStart`/`Entry`/`Marker(VersionedBlockMarker)`（`entry/src/recorder_message.rs:13`） |
| `Marker` | 块头（header）或块尾（footer）元数据，`VersionedBlockMarker` |
| `WorkingBank` | 正在出块的银行（含 BankWithScheduler），记录器当前工作目标 |
| `LeaderWindowInfo` | votor 派给 BCL 的窗口：`{start_slot,end_slot,parent_block,block_timer}`（`votor/src/event.rs:22`） |
| `ProduceWindow` | `VotorEvent` 变体，通知 BCL 启动一个 leader 窗口（`votor/src/event.rs:81`） |
| `Block` | 投票层用的块锚：`{slot, block_id}`（`votor-messages/src/consensus_message.rs:105`） |

### 2.2 tick vs entry：哈希规则

- `record(txs)`：`new_hash = H(last_entry_hash || mixin)`，产一个 `Entry{num_hashes:1, hash, transactions}`。**mix 多个交易的**一次性哈希，不再逐交易哈希。
- `tick`：`hash = H(last_entry_hash)`，`Entry{num_hashes:1, hash, transactions:[]}`。
- 现在 `poh_recorder.rs` 直接用 `solana_sha256_hasher` 做 `hashv`，**不再经 `entry::poh::Poh`**（`Poh` struct 生产代码零引用，仅自身测试使用）。PoH 时间测量逻辑残留在 `entry/src/poh.rs`（`target_poh_time` 等），但生产链已把哈希内联进 recorder。

### 2.3 crate 与文件

| 文件 | 角色 |
|---|---|
| `poh/src/lib.rs` | 仅导出 3 模块（`poh_recorder`/`record_channels`/`transaction_recorder`） |
| `poh/src/poh_recorder.rs` | **核心记录器**：`PohRecorder`、`RecorderMessage` 收发、`tick_alpenglow`、`flush_cache`、`SharedLeaderState` |
| `poh/src/record_channels.rs` | `RecordSender`/`RecordReceiver` 预约通道（bank_id 门禁 + in-flight 计数） |
| `poh/src/transaction_recorder.rs` | `TransactionRecorder`：BankingStage 把交易交给 `RecordSender` 的封装 |
| `entry/src/recorder_message.rs` | `RecorderMessage` 枚举（SlotStart/Entry/Marker）与 `From` 转换 |
| `entry/src/poh.rs` | `Poh` 哈希时间测量（本版生产路径已不引用，仅测试） |
| `core/src/block_creation_loop.rs` | **BCL**：唯一出块循环 |
| `core/src/block_creation_loop/rewards/*` | 奖励证书请求/构造（`reward_certs_service`/`certs_requestor`/`certs_builder`） |
| `core/src/block_creation_loop/stats.rs` | `LoopMetrics`/`SlotMetrics` 上报 |
| `votor/src/consensus_pool_service.rs` | 发 `ProduceWindow` 的 pool 主循环 |
| `votor/src/event.rs` | `LeaderWindowInfo`/`VotorEvent` |
| `votor/src/slot_clock.rs` | `AlpenglowSlotInfo`/`SharedAlpenglowSlotClock` |
| `votor-messages/src/migration.rs` | 迁移门闩（alpenglow tick/marker 判定） |
| `runtime/src/bank.rs` | `block_id`/`is_alpenglow` 银行状态 |

---

## 3. 装配：Validator 如何把出块器焊在一起

`core/src/validator.rs` 是唯一装配点（无 PohService/Controller）：

```
core/src/validator.rs:1068  (poh_recorder, entry_receiver) = PohRecorder::new_with_clear_signal(   ← 直接建 recorder
                      bank.tick_height(), bank.last_blockhash(), bank.clone(), None,
                      bank.ticks_per_slot(), config.delay_leader_block_for_pending_fork,
                      blockstore.clone(), Some(replay_wakeup_sender), &leader_schedule_cache, exit)
core/src/validator.rs:1083  (record_sender, record_receiver) = record_channels(...)               ← 预约通道
core/src/validator.rs:1084  transaction_recorder = TransactionRecorder::new(record_sender)         ← 银行侧封装
validator.rs:1085  poh_recorder = Arc::new(RwLock::new(poh_recorder))
validator.rs:1530  block_creation_loop_config = BlockCreationLoopConfig {                 ← BCL config 直接收 record_receiver
                     ... record_receiver, leader_window_info_receiver, optimistic_parent_receiver,
                     alpenglow_slot_clock, poh_recorder, highest_parent_ready, replay_highest_frozen, ...
                     banking_stage_sender, sharable_banks, ... }
validator.rs:1553  (block_creation_loop, reward_aggregates_sender) = BlockCreationLoop::new(config)
validator.rs:1584  tvu = Tvu::new(..., poh_recorder.read().unwrap().shared_leader_state(), ...)   ← 共享 leader 状态给 tvu
validator.rs:1871  join:  drop(cluster_info) → block_creation_loop.join() → drop(poh_recorder)    ← 关停顺序
```

**要点**：

- **没有"交接"**。旧稿里 PohService 持有 `record_receiver`、等 Alpenglow 启用才 move 给 BCL；现在 `record_receiver` 在 validator 建好就直接进 BCL config。BCL `start_loop` 第一步就是 `reset_poh_recorder`（把自己初始化为非出块状态）。
- `poh_recorder` 被 `Arc<RwLock<_>>` 共享：validator 持有、BCL 持有、`shared_leader_state`（`Arc<ArcSwap<LeaderState>>`）被 tvu/fetch_stage/consumer 读。
- `Tvu::new` 拿的是 `shared_leader_state()` 引用，不是 recorder 本体——replay/vote 侧只读 leader 状态，不碰记录器。
- **关停顺序**：先 join BCL（等出块循环退出），再 drop `poh_recorder`。若 BCL 死，validator 死（BCL 内部 `Finalizer::new(exit)` 与 votor 同生死）。

---

## 4. record_channels：不丢包的有界预约

`poh/src/record_channels.rs`。核心不变量：**已经混入 PoH 的 Record 绝不丢**。

- 容量 = `BankIdAllowedInsertions::MAX_ALLOWED_INSERTIONS = 1023`（一次发送被保证可记录）。
- 通道初始 `shutdown` 态；`RecordReceiver::restart(bank_id)` 按银行开启。
- `RecordSender::try_send`：若 receiver 已 shutdown / bank_id 不符 / 满 → 立即返回错误，**不阻塞**。发送方不等接收。
- `RecordReceiver`：
  - `inner()` 返回底层 `&Receiver<Record>`，接收后须手动 `on_received_record`（更新 in-flight 计数）。
  - `is_safe_to_restart`（L234）：先看 `active_senders == 0` 再 `is_empty`（顺序重要，防漏算）。
  - `try_recv`（L250）：Empty 且仍有 in-flight 时 spin（保证 drain 干净）。
  - `shutdown`（L184）后已发送的 record 仍可被 drain 处理。

**与旧稿的差异**：旧稿把 record_channels 容量描述成"非阻塞 try_send、永不阻塞"；现在 BCL 侧出块 `record` 走 `poh_recorder` 的 `send_working_bank_message`（`poh_recorder.rs:63`），该函数**满时阻塞 send**（不是非阻塞）。record_channels 本身仍是非阻塞预约通道，但 PoH→broadcast 的 working-bank 通道满时选择阻塞保消息。

---

## 5. BankingStage 如何 record 交易

`core/src/banking_stage/consumer.rs`：

- `process_and_record_transactions`（L129）→ `process_and_record_transactions_with_pre_results`（L185，旧名 `execute_and_commit_transactions_locked` 已删）。
- 关键顺序（L426-439）：
  1. `freeze_lock`（防银行冻结）
  2. `bank.entry_bytes_budget().reserve(...)`（超限→`MaxHeightReached`）
  3. `transaction_recorder.record_transactions(bank.bank_id(), processed_transactions)` — **先混进 PoH**
  4. record 失败 → 整批 `immediately_retryable` 返回，不 commit
  5. 成功且 processed_count != 0 → `committer.commit_transactions(...)` — 后落账户
- `TransactionRecorder`（`poh/src/transaction_recorder.rs`）：`record_transactions` 空向量直接 Ok；否则 hash → `record_sender.try_send(Record::new(...))`；错误映射 `InactiveBankId|Shutdown→MaxHeightReached`、`Full→ChannelFull`、`Disconnected→ChannelDisconnected`。
- **转发决策**：`core/src/fetch_stage.rs:124-140` 用 `shared_leader_state.load()`：`working_bank().is_some() || near_leader_window()`（用 `next_leader_slot_range`）→ `would_be_leader`，决定是否把交易前转而非本地处理。

---

## 6. PohRecorder：working bank、tick cache、flush

`poh/src/poh_recorder.rs`。`PohRecorder` 是出块的哈希引擎。

### 6.1 关键字段

| 字段 | 行 | 含义 |
|---|---|---|
| `last_entry_hash` | 199 | 当前链尾哈希 |
| `working_bank` | — | `Option<WorkingBank>`，当前出块银行 |
| `tick_cache` | 208 | 待 flush 的 tick 缓冲 |
| `working_bank_sender` | 214 | 到 broadcast 的通道（`WORKING_BANK_CHANNEL_CAPACITY=2048`） |
| `clear_bank_signal` | 200 | 通知 Replay freeze 的信号 |
| `start_bank_id` | 204 | 起始银行 bank_id（FLH 同 slot 换父比对的依据） |
| `shared_leader_state` | — | `Arc<ArcSwap<LeaderState>>`，给 tvu/fetch/consumer 读 |

### 6.2 切换 working bank 的入口

- `set_bank_and_send_slot_start`（L451）：`set_bank` + 发 `RecorderMessage::SlotStart`（BCL 建 leader bank 用）。
- `set_bank`（L456）：断言无 working bank，装新 `WorkingBank`，更新 shared_leader_state。
- `reset`（L303）→ `reset_poh`（L541）：清 tick_cache、把 `last_entry_hash` 重置为 reset_bank 的 `last_blockhash`，`set_start_bank`。
- `clear_bank`（L503）：take working_bank，更新 shared state 为 None，`notify_replay_wakeup`。

### 6.3 `record` 与 `tick` / `tick_alpenglow`

- `record`（L364）：`flush_cache(false,None)?` → 校验 bank_id → `hashv([last_entry_hash, mixin])` → 发 `RecorderMessage::Entry`。
- `tick`（L429，dev 特性）：产 tick 入 `tick_cache` + `flush_cache(true,None)`。
- `tick_alpenglow`（L1005）：设置 `tick_height = slot_max_tick_height`，清 tick_cache，push 末 tick，`flush_cache(true, Some(footer))` — **末 tick 和 footer 一起 flush**。

### 6.4 何时算"轮到我当 leader"

**本版不再用 `reached_leader_slot` 驱动出块**（该函数 L792 仍在，但生产无调用方）。leader 判定完全由 BCL `create_and_insert_leader_bank` 内 `leader_schedule_cache.slot_leader_at(slot, Some(&parent_bank))` 决定，并做 `my_pubkey != leader.id → LeaderIdentityMismatch` 检查。旧 tick-height 驱动的 `reached_leader_tick`/`grace_ticks`/`would_be_leader` 仅残留于 recorder 供 fetch_stage 转发判断。

### 6.5 记录通道语义

`send_working_bank_message`（L63-78）：try_send 快路径 → Full 则**阻塞 send** → Disconnected 返回 Err。注释明确：record 已混入 PoH 的消息不得丢，满时用背压而非丢弃。

---

## 7. BlockCreationLoop：唯一出块器（逐函数）

`core/src/block_creation_loop.rs`，线程名 `solBlkCreatLoop`。

### 7.1 入口与生命周期

- `new`（L102）：建 `RewardCertsService`，`Builder::new().name("solBlkCreatLoop")` spawn `start_loop`，返回 `(BlockCreationLoop, Sender<RewardInput>)`。
- `join`（L127）：等 `t_block_creation_loop` 线程退出。

### 7.2 `start_loop`（L259-413）— 窗口主循环

```
解构 config → Finalizer::new(exit)（此循环死则 validator 死）
my_pubkey = cluster_info.id()
构造 LeaderContext
reset_poh_recorder(working_bank, ctx)          ← 初始为非出块态
loop:
  若 my_pubkey != cluster_info.id() → refresh_next_leader_slot()
  窗口选择：
    pending_parent_ready 有 → 用之
    否则 select_biased! {
        leader_window_info_receiver → ParentReady(info)
        optimistic_parent_receiver → OptimisticParent(info)
        default 1s → continue
    }
  freshest_window_from_iter 双通道 drain 取最新
  select_freshest_window → (info, fast_leader_handover)
  解构 {start_slot, end_slot, parent_block, block_timer}
  若窗口内任一 slot 已有 shred → skip（防重复生产）
  produce_window(...)
  错误 → 跳过该窗口 error!
```

### 7.3 `reset_poh_recorder`（L416-431）

断言 `record_receiver.is_shutdown() && is_safe_to_restart()`；`next_leader_slot(...GRACE_TICKS_FACTOR*MAX_GRACE_SLOTS)`；`poh_recorder.write().reset(bank, next_leader_slot)`。

### 7.4 `refresh_next_leader_slot`（L433-465）

用 `alpenglow_slot_clock` 计算 `search_after_slot`（`window_end = last_of_consecutive_leader_slots(clock.slot)`；未超窗口时长则 `clock.slot.saturating_sub(1)` 保最新窗口资格）→ `next_leader_slot` → `poh_recorder.update_next_leader_slot`。

### 7.5 `produce_window`（L725-759）

`update_leader_window_clock(ctx, start_slot, block_timer)` → `produce_first_slot` → 逐 `produce_intra_window_slot`。exit 则 break。

### 7.6 `produce_first_slot`（L602-633）/ `produce_intra_window_slot`（L635-664）

两者都先 `request_reward_certs`（并行于等父），再 `start_leader_wait_for_parent_replay`：
- 首块：`start_leader_wait_for_parent_replay(slot, parent_block.slot, Some(parent_block.block_id), *block_timer, entry_bytes_consumed=0)`。
- 窗内块：`start_leader_wait_for_parent_replay(slot, slot-1, None, *block_timer, 0).and_then(produce_slot)`。

### 7.7 `produce_slot`（L679-721）

`block_timeout = ns_per_slot*(leader_slot_index+1) - 6ms - 50ms` → `record_and_complete_block`；错误（非 exit/非 WindowMovedOn）→ `abort_failed_working_bank`；成功后 `assert !has_bank()`。

### 7.8 `record_and_complete_block`（L768-948）— 一块的完整生产

`window_has_moved_on` 循环：
- exit → `ChannelDisconnected`。
- `highest_parent_ready > bank_slot` → break true（放弃）。
- `block_time_left = time_left(block_timer, block_timeout)`；为 0：
  - optimistic none → break false（正常收尾）
  - optimistic some → `shutdown_and_drain` + 改 100ms 轮询（防 FLH 撑爆块）
- `select_biased!`：
  - `leader_window_info_receiver → process_parent_ready` 返回 true → break true
  - `record_receiver.inner() → on_received_record`；optimistic some 则 `accumulated_txs.extend`
  - `poh_recorder.record(...)?`（错误上抛，不 panic）
  - `default select_timeout`

循环后收尾：
1. `shutdown_and_drain_record_receiver`（L1190）：shutdown，drain 每条 extend `accumulated_txs` 并 `poh_recorder.record`。
2. `recv_reward_certs`（L869，阻塞，block_timeout 前调用）。
3. 再查 `window_moved_on` → `abort_working_bank` + `WindowMovedOn`。
4. `bank.set_tick_height(max-1)`（好让 flush 加到 max）。
5. `try_enter_transaction_execution` 守卫（L901，失败 → clear_bank(true) + WindowMovedOn）。
6. footer 组装：`ValidatedRewardCert::try_new_for_leader`（L919）/ `produce_block_footer`（L926）/ `final_cert_input` / `bank.wait_for_inflight_commits`（L931）/ `BlockComponentProcessor::update_bank_with_footer_fields`（L933）。
7. `tick_alpenglow(max_tick_height, footer)` → 清 working bank。

### 7.9 `maybe_start_leader`（L1339-1374）/ `create_and_insert_leader_bank`（L1378-1481）

`maybe_start_leader` 判错：已有 bank→AlreadyHaveBank；父缺失或未 frozen→ReplayIsBehind；`parent_block_id` 提供且不符→ParentBlockIdMismatch；否则 `create_and_insert_leader_bank(slot, parent_bank, entry_bytes_consumed, ctx)`。

`create_and_insert_leader_bank`：
- `slot_leader_at` else panic（L1391）；`my_pubkey != leader.id → LeaderIdentityMismatch`（L1402）。
- `start_bank_id() != parent_bank.bank_id()` → `reset_poh_recorder`（FLH 同 slot 换父须比 bank_id，L1410）。
- 仍有 working bank → panic。
- `parent.try_enter_transaction_execution()` 守卫 → ReplayIsBehind。
- `ReplayStage::new_bank_from_parent_with_notify(...).mark_leader_bank()`（L1434）。
- `tpu_bank.entry_bytes_budget().reserve(entry_bytes_consumed)`（sad handover 保留 shred 预算，L1447）。
- `bank_forks_controller.insert_bank(tpu_bank)`（L1458）。
- `set_bank_and_send_slot_start(tpu_bank)`（L1467）；失败 → abort。
- `record_receiver.restart(bank_id)`（L1474）唤醒 BankingStage。

### 7.10 FLH / sad handover：`process_parent_ready` / `handle_parent_ready`

- `process_parent_ready`（L955-982）：`info.start_slot > bank_slot` → stash + 放弃当前块；`== bank_slot` 且 optimistic some → `handle_parent_ready`；`<` 忽略 stale。
- `handle_parent_ready`（L1045-1168）sad 路径：`slot_metrics.leader_handover_sad = true`；**先 `shutdown_and_drain_record_receiver` 再 `send_update_parent`**（防 UpdateParent 后旧 bank record 造成分叉）；`bank.quiesce_transaction_execution`；`entry_bytes_consumed`；`bank_forks_controller.clear_bank(slot)`；`poh_recorder.clear_bank(true)`；purge 交易历史；发 `EntryNotification::UpdateParent`；`start_leader_wait_for_parent_replay(slot, new_parent_slot, Some(new_parent_block_id), ...)`；`accumulated_txs` 经 `banking_stage_sender` 重注入（可 evict 丢至多一批）。

### 7.11 块完成 → 广播 → `VotorEvent::Block`

BCL 自己**不发** `VotorEvent::Block`（无 votor_event_sender 字段）。块完成经：
1. BCL 产块 → `RecorderMessage::{SlotStart, Entry, Marker(header), Marker(footer)}` 走 `working_bank_sender` → broadcast shred。
2. 块完成 replay（`bank.block_id().is_some()`）→ `core/src/replay_stage.rs:1647` `votor_event_sender.send(VotorEvent::Block(CompletedBlock{slot, bank: bank.clone_without_scheduler()}))`。
3. leader bank 无 block_id 时（bankless leader）由 broadcast_stage 通知 votor（replay_stage.rs:1635-1638 注释）。

---

## 8. votor 如何派发 leader 窗口

### 8.1 `LeaderWindowInfo` / `ProduceWindow`（`votor/src/event.rs`）

- `LeaderWindowInfo`（L22-27）：`{start_slot, end_slot, parent_block: Block, block_timer: Instant}`。
- `VotorEvent::ProduceWindow(LeaderWindowInfo)`（L81）：注释"我们对此窗口是 leader 且已到 parent ready 状态"。

### 8.2 `consensus_pool_service` 发 `ProduceWindow`（L388-462 `add_produce_block_event`）

`main_loop`（L290）里，ParentReady 事件到达后：
1. 取 events 里 ParentReady 最大 slot = `new_highest_parent_ready`。
2. `<= 当前` return。
3. `leader_schedule_cache.slot_leader_at(highest_parent_ready, Some(root_bank))` 无 → error + exit。
4. `slot_leader.id != cluster_info.id()` → return（非本 leader 不产）。
5. `start_slot = highest_parent_ready`；`end_slot = last_of_consecutive_leader_slots`。
6. `parent_ready_tracker.block_production_parent(start_slot)` 三分支：MissedWindow→warn+stats / ParentNotReady→unreachable! / Parent(parent_block)→ push `ProduceWindow(LeaderWindowInfo{start_slot, end_slot, parent_block, block_timer: Instant::now()})`。

**注意**：这个闭环是**集群级**的。不是本机 leader 的窗口，pool 根本不发 ProduceWindow。

### 8.3 `slot_clock`（`votor/src/slot_clock.rs`）

- `AlpenglowSlotInfo`（L13-19）：`{slot, started_at, slot_duration}`。
- `SharedAlpenglowSlotClock`（L24）：`Arc<ArcSwapOption<AlpenglowSlotInfo>>`。
- `update`（L28）：同窗口内 recovery 不重启进度。
- `update_leader`（L45）：生产重启换新 parent 时替换同窗口观察（BCL `update_leader_window_clock` 调用）。

---

## 9. Alpenglow tick/marker 形态与迁移门闩

### 9.1 三种门闩（`votor-messages/src/migration.rs`）

| 门闩 | 行 | 语义 |
|---|---|---|
| `should_have_alpenglow_ticks` | 255 | 块是否只该有 alpentick（块末 1 tick）→ `is_alpenglow_block(slot)` |
| `should_allow_block_markers` | 260 | 块是否允许 marker → `is_alpenglow_block(slot)`（TowerBFT 块不允许 marker） |
| `should_use_double_merkle_block_id` | 266 | 用 double merkle root 作 block_id → `is_alpenglow_block(slot)` |

`is_alpenglow_block`（L175-183）：`PreFeatureActivation|Migration|ReadyToEnable → false`；`AlpenglowEnabled{genesis_cert} → slot > genesis_cert.block.slot`；`FullAlpenglowEpoch → true`。

### 9.2 形态差异（Alpenglow vs 旧 Tower）

| 维度 | 旧 Tower 块 | Alpenglow 块 |
|---|---|---|
| tick | 整 slot 铺空 tick（tick 密度控制哈希时间） | 块末 1 个 alpentick（`tick_alpenglow`） |
| marker | 无块头/块尾 marker | 有 header（SlotStart）与 footer（`RecorderMessage::Marker`） |
| block_id | 链式 merkle root | double merkle root |
| leader 判定 | `reached_leader_slot`（tick-height 驱动） | `LeaderScheduleCache::slot_leader_at` |
| 产出线程 | PohService + ReplayStage maybe_start_leader | 唯一 BCL |

### 9.3 银行侧状态（`runtime/src/bank.rs`）

- `block_id: RwLock<Option<BlockId>>`（L1003）：None 对未完成 replay 或 leader bank（bankless leader 前无法填 block_id）。
- `is_alpenglow: AtomicBool`（L1023）；`is_alpenglow()`（L3617）；`set_is_alpenglow()`（L3621 store true）。在 genesis 证书存在时置位（调用点 L1363）。

---

## 10. 关键调用表

### 10.1 装配与生命周期

| 调用 | 位置 | 作用 |
|---|---|---|
| `PohRecorder::new_with_clear_signal(...)` | `validator.rs:1070` | 建 recorder + working-bank 通道 |
| `record_channels(...)` | `validator.rs:1083` | 建 RecordSender/RecordReceiver |
| `TransactionRecorder::new(record_sender)` | `validator.rs:1084` | 银行侧封装 |
| `BlockCreationLoopConfig{...}` | `validator.rs:1530` | 把 record_receiver 等喂给 BCL |
| `BlockCreationLoop::new(config)` | `validator.rs:1553` | spawn `solBlkCreatLoop` |
| `Tvu::new(..., shared_leader_state(), ...)` | `validator.rs:1584` | 给 tvu 读 leader 状态 |
| `block_creation_loop.join()` | `validator.rs:1874` | 关停出块器 |

### 10.2 出块（BCL）

| 调用 | 位置 | 作用 |
|---|---|---|
| `consensus_pool_service::add_produce_block_event` | `votor/src/consensus_pool_service.rs:388` | 本机 leader 窗口 → ProduceWindow |
| `start_loop` → `select_freshest_window` | `block_creation_loop.rs:259/517` | 窗口选择 |
| `produce_window` | `block_creation_loop.rs:725` | 产窗口内一串块 |
| `start_leader_wait_for_parent_replay` | `block_creation_loop.rs:1218` | 等父重放 |
| `maybe_start_leader` | `block_creation_loop.rs:1339` | 判错 |
| `create_and_insert_leader_bank` | `block_creation_loop.rs:1378` | 建 leader bank + set_bank_and_send_slot_start + restart |
| `record_and_complete_block` | `block_creation_loop.rs:768` | 产一块 |
| `poh_recorder.record` | `poh_recorder.rs:364` | 交易混入哈希 |
| `poh_recorder.tick_alpenglow` | `poh_recorder.rs:1005` | 末 tick + footer |
| `poh_recorder.flush_cache` → `wait_for_freeze_and_send_footer` | `poh_recorder.rs:630/572` | 产 footer marker → broadcast |
| `replay_stage.rs:1647` `VotorEvent::Block` | `replay_stage.rs:1647` | 块完成回 votor |

### 10.3 交易混入（BankingStage → PoH）

| 调用 | 位置 | 作用 |
|---|---|---|
| `consumer::process_and_record_transactions_with_pre_results` | `core/src/banking_stage/consumer.rs:185` | 处理+记录 |
| `bank.entry_bytes_budget().reserve` | `core/src/banking_stage/consumer.rs:430` | 超限 → MaxHeightReached |
| `transaction_recorder.record_transactions(bank_id, txs)` | `consumer.rs:436` | 混入 PoH |
| `poh_recorder.record` | `poh_recorder.rs:364` | hashv 混入链 |
| `committer.commit_transactions` | `consumer.rs:~440` | record 成功后 commit |

---

## 11. 图

### 11.1 组件所有权（BCL 唯一出块器）

```mermaid
flowchart TB
    V[validator.rs] -->|new_with_clear_signal| PR[poh_recorder.rs<br/>PohRecorder]
    V -->|record_channels| RC[poh/src/record_channels.rs<br/>RecordReceiver]
    V -->|TransactionRecorder| TR[poh/src/transaction_recorder.rs]
    V -->|BlockCreationLoopConfig| BCL[block_creation_loop.rs<br/>solBlkCreatLoop]
    V -->|shared_leader_state| TVU[core/src/tvu.rs / fetch_stage]
    CPS[votor/src/consensus_pool_service.rs] -->|ProduceWindow| LWI[leader_window_info_receiver]
    LWI --> BCL
    BCL -->|set_bank_and_send_slot_start<br/>record/tick_alpenglow| PR
    BCL -->|restart/on_received_record| RC
    RC -->|Record| TR
    TR -->|mixin| PR
    PR -->|RecorderMessage| BR[BroadcastStage]
    BR -->|shred| NET((网络))
    REP[replay_stage.rs] -->|VotorEvent::Block| VOT[votor]
```

### 11.2 一个块的时序（produce → broadcast → votor）

```mermaid
sequenceDiagram
    participant CPS as consensus_pool_service
    participant BCL as BlockCreationLoop
    participant PR as PohRecorder
    participant BR as BroadcastStage
    participant REP as replay_stage
    participant VOT as votor
    CPS->>CPS: slot_leader==本机 && ParentReady
    CPS-->>BCL: VotorEvent::ProduceWindow(LeaderWindowInfo)
    BCL->>BCL: create_and_insert_leader_bank
    BCL->>BCL: slot_leader_at 自我检查
    BCL->>PR: set_bank_and_send_slot_start
    BCL->>BR: RecorderMessage::SlotStart (header)
    loop block_time_left
        BCL->>PR: record(txs) / on_received_record
        PR->>BR: RecorderMessage::Entry
    end
    BCL->>PR: tick_alpenglow(max_tick_height, footer)
    PR->>PR: flush_cache → wait_for_freeze_and_send_footer
    PR->>BR: RecorderMessage::Marker(BlockFooterV1)
    BR->>NET: shred broadcast
    NET-->>REP: 块完成 replay
    REP->>VOT: VotorEvent::Block(CompletedBlock)
```

---

## 12. 测试如何覆盖这些契约

以下只列 `#[cfg(test)]` 用例名与行号，**未声称运行过**：

- **BCL 出块**（`core/src/block_creation_loop.rs`）：`test_default_block_user_agent_fits_footer`(1697)、`test_freshest_window_highest`(1705)、`test_freshest_window_tie`(1721)、`test_leader_bank_skips_stale_identity_and_recovers`(1765)、`test_reward_certs_requested_before_parent_replay`(1862)、`test_abort_failed_working_bank`(1904)、`test_marker_send_clears_bank`(1953)、`test_moved_on_aborts`(1987)、`test_sad_leader_handover_same_parent_slot`(2029)、`test_sad_leader_handover_different_parent_slot`(2034)。
- **PohRecorder 哈希不变量**（`poh/src/poh_recorder.rs`）：`test_poh_recorder_block_entries_verify`(1297)、`test_poh_recorder_record_bad_slot`(1367)、`test_poh_recorder_record_after_block_complete_fails`(1403)、`test_poh_recorder_clear`(1137)、`test_send_marker_error`(1162)、`test_alpenglow_tick_send_error`(1244)、`test_alpenglow_tick_timeout`(1274)、`test_poh_recorder_does_not_keep_start_bank_alive`(1470)、`test_current_poh_slot`(1562)、`test_reached_leader_tick`(1605)、`test_reached_leader_slot`(1777)、`test_would_be_leader_soon`(2025)、`test_compute_leader_slot_tick_heights`(2076)。
- **record_channels 预约通道**（shuttle 测试，`poh/src/record_channels.rs`）：`test_record_channels`(377)、`test_record_channels_track_indexes`(423)、`test_sender_shutdown_safety_race`(465)、`test_try_recv_waits_active`(515)、`test_drain_shutdown_waits_active`(543)。
- **entry/poh 哈希时间**（`entry/src/poh.rs`）：`test_target_poh_time`(175)、`test_target_poh_time_after_record`(202)、`test_target_poh_time_hashes_per_tick`(220)、`test_poh_verify`(228)、`test_poh_verify_assert`(310)、`test_poh_tick`(324)、`test_poh_tick_large_batch`(334)、`test_poh_tick_too_soon`(348)、`test_poh_record_not_permitted_at_final_hash`(356)。
- **slot_clock**（`votor/src/slot_clock.rs`）：`test_shared_alpenglow_slot_clock`、`test_shared_alpenglow_slot_clock_mid_window_recovery`（行号待确认项）。

**覆盖缺口（推断）**：BCL `handle_parent_ready` sad 路径的并发细节、`request_reward_certs` 失败降级、`alpenglow_slot_clock` 与 `block_timeout` 在窗口超时边界的交互，未见专门测试锁定。

---

## 13. 已移除能力的历史与对照

> 本节记录旧基线 `edced10bf` 里**已删除**的出块能力，仅作对照；当前代码中这些能力**均不存在**。

### 13.1 `poh_service.rs`（已删除，不再存在）

旧稿 `poh/src/poh_service.rs`（与 `core/src/poh_service.rs`）被提交 `ccd378c073 "poh: remove PohService (#16781)"` 删除。它曾是唯一把哈希推进放线程的组件：`tick_producer` 内环按 `target_tick_ns_adjusted` 墙钟哈希、`record_or_hash` 优先连续 record、`check_for_service_message` 处理 Reset/SetBank。现在**没有独立哈希线程**——`record`/`tick_alpenglow` 直接在 BCL 出块线程内同步执行，工作由 `PohRecorder` 承担。

### 13.2 `poh_controller.rs`（已删除，不再存在）

旧稿 `poh/src/poh_controller.rs` 曾是 Tower 路径异步切换 bank 的控制器（`PohServiceMessage::{Reset,SetBank}` + `PohServiceMessageGuard` panic 守卫）；该文件现**已删除、不再存在**。现在 BCL 在 `create_and_insert_leader_bank` 里**同步** `poh_recorder.write().set_bank_and_send_slot_start`，无异步消息、无 Controller。

### 13.3 Tower 出块路径（ReplayStage 不再出块）

旧稿 §9 描述 ReplayStage::maybe_start_leader 走 `reached_leader_slot → parent frozen → ... → poh_controller.set_bank` 的 Tower 出块路径。现在 ReplayStage **不再有 maybe_start_leader**，只发 `optimistic_parent_sender`；出块完全归 BCL。

### 13.4 `PohRecorder::enable_alpenglow` / 迁移交接（已删除，不再存在）

旧稿 §6.5 的 `enable_alpenglow` 与 §11 的 `MigrationStatus::{set_poh_service_started, shutdown_poh, poh_service_is_shutting_down}` 交接握手全部删除。BCL 启动即 `reset_poh_recorder`，不依赖 Alpenglow 启用做 RecordReceiver 所有权转移。

### 13.5 `Poh` 结构体驱动（生产路径不再引用）

旧稿把 `entry/src/poh.rs` 的 `Poh` 当哈希引擎。现在 `PohRecorder::record`/`tick_alpenglow` 直接用 `hashv` 混入，`Poh` 仅存于自身测试（`test_poh_verify` 等）。

### 13.6 `execute_and_commit_transactions_locked`（已改名）

旧稿 §5.2 的方法改名 `process_and_record_transactions_with_pre_results`（`consumer.rs:185`），语义不变（先 record 后 commit）。

---

## 14. 从零重新实现检查清单

实现一个能出块的 BCL + PohRecorder，**必须**满足以下行为契约（按生产路径核对）：

### 14.1 必须行为契约

1. **哈希不变量**：`record(txs)` = `hashv([last_entry_hash, mixin])`，链必须连续；`tick_alpenglow` 产末 tick 并把 `tick_height` 推到 `slot_max_tick_height`。
2. **先 record 后 commit**：`record` 失败整批 `immediately_retryable` 返回，绝不 commit。
3. **`set_bank_and_send_slot_start` + `restart(bank_id)` 三连**：建 leader bank 时同步做，顺序不能错。
4. **leader 自我判定**：`slot_leader_at` ≠ 本机 → `LeaderIdentityMismatch`，不 panic。
5. **同 slot 换父比对 `bank_id`**：`start_bank_id() != parent_bank.bank_id()` 才 reset。
6. **FLH/sad 顺序**：先 `shutdown_and_drain_record_receiver` 再 `send_update_parent`，防分叉。
7. **`record` 不 panic、错误上抛** → `abort_failed_working_bank`，不崩 validator。
8. **时间预算**：`block_timeout = ns_per_slot*(idx+1) - 6ms - 50ms`。
9. **`RecordReceiver` shutdown→restart 配对**；`reset_poh_recorder` 断言 shutdown && safe_to_restart。
10. **BCL 唯一出块器**：Tower 路径已删，不要重复加。
11. **关停顺序**：join BCL → drop poh_recorder。
12. **出块完成 → 广播 → replay → `VotorEvent::Block`** 闭环，BCL 自己不发事件。

### 14.2 可替换实现（语义允许变化）

- 6ms 完成块预留、50ms 广播缓冲（经验值，可调）。
- `WORKING_BANK_CHANNEL_CAPACITY=2048`、`record_channels` 容量 1023（容量参数）。
- 奖励证书服务（`rewards/*`）可用简单实现替代，但 `request_reward_certs` 必须在等父前并行发起。
- `alpenglow_slot_clock` 可用固定 slot 时长替代。

### 14.3 分阶段可运行闭环

1. PohRecorder：record/tick_alpenglow/flush_cache 通过 `test_poh_recorder_block_entries_verify`。
2. record_channels：Sender/Receiver 预约 + shutdown/restart 通过 shuttle 测试。
3. BCL `create_and_insert_leader_bank` + `set_bank_and_send_slot_start`。
4. BCL `start_loop` + `produce_window` + `record_and_complete_block`（含 tick_alpenglow footer）。
5. votor `ProduceWindow` → BCL → `VotorEvent::Block` 闭环。

### 14.4 客观验收

- `verify 15-PoH与出块.md`：X=0 且 D=0。
- 所有源码引用用 `Cls.symbol +N`（附 `L###` 与 HEAD 一致）。
- 出块能力不再引用任何已删除文件（poh_service/poh_controller）。

---

## 15. 源码阅读建议顺序

1. `entry/src/poh.rs`（哈希时间语义，最先建立"PoH 是时间链"直觉）
2. `entry/src/recorder_message.rs`（消息形态：SlotStart/Entry/Marker）
3. `poh/src/record_channels.rs`（不丢包预约通道）
4. `poh/src/poh_recorder.rs`（哈希引擎 + flush_cache + tick_alpenglow）
5. `poh/src/transaction_recorder.rs`（银行侧封装）
6. `core/src/block_creation_loop.rs`（BCL，核心，逐函数：start_loop → create_and_insert_leader_bank → record_and_complete_block → handle_parent_ready）
7. `core/src/validator.rs`（装配：L1068/L1530/L1871）
8. `core/src/banking_stage/consumer.rs`（交易混入：L185/L430/L436）
9. `votor/src/consensus_pool_service.rs`（发 ProduceWindow：L388）
10. `votor/src/event.rs` + `votor/src/slot_clock.rs`（LeaderWindowInfo/时钟）
11. `votor-messages/src/migration.rs` + `votor-messages/src/consensus_message.rs`（门闩 + Block 形态）
12. `runtime/src/bank.rs`（block_id/is_alpenglow：L1003/L1023/L3617）
13. `core/src/replay_stage.rs`（块完成 → VotorEvent::Block：L1647）

---

## 源码索引（引用清单）

> 记法：`文件全路径` + `Cls.symbol +N`（`L###` 与 HEAD `a949e79766` 一致）。本索引为正文引用的快速总表。

- `core/src/block_creation_loop.rs`：`BlockCreationLoop::new`(102)、`BlockCreationLoop::join`(127)、`BlockCreationLoopConfig`(133)、`start_loop`(259)、`reset_poh_recorder`(416)、`refresh_next_leader_slot`(433)、`block_timeout`(468)、`freshest_leader_window`(479)、`freshest_window_from_iter`(492)、`select_freshest_window`(517)、`produce_first_slot`(602)、`produce_intra_window_slot`(635)、`request_reward_certs`(669)、`produce_slot`(679)、`produce_window`(725)、`record_and_complete_block`(768)、`process_parent_ready`(955)、`abort_failed_working_bank`(993)、`abort_working_bank`(1003)、`send_update_parent`(1021)、`handle_parent_ready`(1045)、`update_leader_window_clock`(1179)、`shutdown_and_drain_record_receiver`(1190)、`start_leader_wait_for_parent_replay`(1218)、`maybe_start_leader`(1339)、`create_and_insert_leader_bank`(1378)、常量 `TIME_TO_COMPLETE_BLOCK_BROADCAST`(80)、`BLOCK_PRODUCTION_BUFFER`(86)、`ParentSource`(89)
- `poh/src/poh_recorder.rs`：`WORKING_BANK_CHANNEL_CAPACITY`(59)、`send_working_bank_message`(63)、`PohRecorderError`(81)、`PohLeaderStatus`(150)、`PohRecorder::new`(230)、`new_with_clear_signal`(256)、`reset`(303)、`send_marker`(344)、`record`(364)、`next_tick_entry`(420)、`tick`(430)、`set_bank_and_send_slot_start`(451)、`set_bank`(456)、`notify_replay_wakeup`(485)、`clear_bank`(503)、`reset_poh`(541)、`set_start_bank`(563)、`wait_for_freeze_and_send_footer`(572)、`flush_cache`(630)、`reached_leader_slot`(792)、`reached_leader_tick`(834)、`tick_alpenglow`(1005)、`SharedLeaderState`(1039)、`LeaderState`(1073)
- `poh/src/record_channels.rs`：`RecordSender`(60)、`RecordReceiver`(104)、`inner`(120)、`shutdown`(184)、`is_safe_to_restart`(234)、`try_recv`(250)、`on_received_record`(285)、容量 `MAX_ALLOWED_INSERTIONS=1023`(31)
- `poh/src/transaction_recorder.rs`：`TransactionRecorder`、`record_transactions`（错误映射 InactiveBankId/Shutdown→MaxHeightReached、Full→ChannelFull、Disconnected→ChannelDisconnected）
- `entry/src/recorder_message.rs`：`RecorderMessage::{SlotStart,Entry,Marker}`(13-19)
- `entry/src/poh.rs`：`Poh`(11)、`target_poh_time`(69)、`record`(82)、`tick`(98)（本版生产路径不引用）
- `core/src/validator.rs`：`PohRecorder::new_with_clear_signal`(1070)、`record_channels`(1083)、`BlockCreationLoopConfig`(1530)、`BlockCreationLoop::new`(1553)、`Tvu::new`(1584)、`join`(1871)
- `core/src/banking_stage/consumer.rs`：`process_and_record_transactions`(129)、`process_and_record_transactions_with_pre_results`(185)、`freeze_lock`(426)、`entry_bytes_budget().reserve`(430)、`record_transactions`(436)
- `core/src/fetch_stage.rs`：`would_be_leader`(139)
- `core/src/replay_stage.rs`：`votor_event_sender.send(VotorEvent::Block(CompletedBlock{...}))`(1647)
- `votor/src/event.rs`：`CompletedBlock`(14)、`LeaderWindowInfo`(22-27)、`VotorEvent::ProduceWindow`(81)
- `votor/src/consensus_pool_service.rs`：`main_loop`(290)、`add_produce_block_event`(388)
- `votor/src/slot_clock.rs`：`AlpenglowSlotInfo`(13-19)、`SharedAlpenglowSlotClock`(24)、`update`(28)、`update_leader`(45)
- `votor-messages/src/consensus_message.rs`：`BlockId`(47)、`Block`(105)
- `votor-messages/src/migration.rs`：`should_have_alpenglow_ticks`(255)、`should_allow_block_markers`(260)、`should_use_double_merkle_block_id`(266)、`is_alpenglow_block`(175)
- `runtime/src/bank.rs`：`block_id`(1003)、`is_alpenglow`(1023)、`is_alpenglow()`(3617)、`set_is_alpenglow()`(3621)
- `runtime/src/leader_schedule_utils.rs`：`last_of_consecutive_leader_slots`(80)、`leader_slot_index`(86)
- `ledger/src/leader_schedule_cache.rs`：`LeaderScheduleCache`(30)
