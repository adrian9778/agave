# 21 Runtime 与 Bank

> 状态：已复核（HEAD 对齐）
> 生成日期：2026-08-15（重核日期：2026-12-17）
> 基准提交：`cce236efca337cc2cc1590503a9ff66304c11878`
> 复核日期：2026-12-17（对照 `adrian @ cce236efca337cc2cc1590503a9ff66304c11878` 重核）
> 上一版基准：`a949e797668070e5493bca693c5f1e9fced8b161`（其间 103 提交）
> 工作区：clean
> 源码范围：`runtime/src/**`（尤其 `bank.rs`、`bank_forks.rs`、`bank_forks_controller.rs`、`validated_block_finalization.rs`、`validated_reward_certificate.rs`、`commitment.rs`、`accounts_background_service.rs`、`installed_scheduler_pool.rs`、`snapshot_controller.rs`、`transaction_execution.rs`、`stakes.rs`、`epoch_stakes.rs`、`status_cache.rs`、`runtime_config.rs`）、`runtime-transaction/`
> 生成方式：源码、测试、配置与部署资产静态分析；**未运行测试**（静态对照）

## 快速摘要

### 架构总览（模块与依赖）

`solana-runtime` 是验证节点的**可执行状态平面**：它不存账本碎片（那是 [19-Ledger与Blockstore.md](19-Ledger与Blockstore.md)），也不实现账户磁盘引擎（那是 [20-AccountsDB账户存储.md](20-AccountsDB账户存储.md)），更不实现 SBF VM（那是 [22-SVM程序执行.md](22-SVM程序执行.md)）。它提供：

- **`Bank`**：某一个 slot 的可执行视图。底下共享一份 `AccountsDb`，上面挂着 status cache、stakes、epoch stakes、`TransactionBatchProcessor`。
- **`BankForks`**：多条 fork 上所有 live `Bank` 的 DAG，维护 `root` / `working`，并通过 `SharableBanks` 给 RPC 做无锁读取。
- **执行胶水**：`transaction_execution::execute_batch`、`InstalledScheduler` trait、`BankWithScheduler`。真正的并行调度实现在 `unified-scheduler-pool/`。
- **后台**：`AccountsBackgroundService` 清死 slot、shrink/clean，并消费 `SnapshotController` 发出的快照请求。

依赖方向必须保持：`core`（TPU/TVU）→ `runtime` → `svm` / `accounts-db`。`InstalledScheduler` 之所以是 object-safe trait，就是为了让 `runtime` 不反向依赖 `unified-scheduler-pool`（后者依赖 `ledger`，而 `ledger` 又依赖 `runtime`）。

### 核心调用序列（逐步逻辑）

代表性主流程选的是 **「从 parent 派生一个 Bank，把一批交易执行进这个 slot，再 freeze / root」**。这是 leader 出块和 validator 重放共用的状态机。

1. 创建：`Bank::new_from_genesis`（slot 0）或 `Bank::new_from_parent`（子 slot）。后者**先 `parent.freeze()`**，再共享 `AccountsDb`、克隆 `status_cache` / stakes，调用 `prepare_for_block_execution`。
2. 插入 fork 图：`BankForks::insert`（或经 `BankForksControllerHandle::insert_bank` 串行到 ReplayStage）。若已 `install_scheduler_pool`，会取出一个 `InstalledScheduler` 包成 `BankWithScheduler`。
3. 交易进入：
   - **重放路径**：`ledger/src/blockstore_processor.rs:process_entries` → `BankWithScheduler::schedule_transaction_executions` → `unified-scheduler-pool::DefaultTaskHandler::handle` → `runtime::transaction_execution::execute_transaction`。
   - **领导者路径**：`core/src/banking_stage/consumer.rs:Consumer::execute_and_commit_transactions` → `Bank::load_and_execute_transactions` → PoH `record_transactions` → `Bank::commit_transactions`。这条路径**不**走 `execute_transaction`（它逐笔构建 `prepare_unlocked_batch_from_single_tx`）。
4. 执行核心：`Bank::load_and_execute_transactions` 先 `check_transactions_before_execution`，再调用 SVM 的 `TransactionBatchProcessor::load_and_execute_sanitized_transactions`；commit 时 `Accounts::store_accounts_seq` 写账户、更新 stakes / status cache。
5. 结束 slot：ReplayStage 先 `wait_for_completed_scheduler`，再 `Bank::freeze`（或 `freeze_and_verify_bank_hash`）。`hash_internal_state` 把 parent hash、signature_count、last_blockhash、accounts lattice hash 压成 bank hash。
6. Root：共识选出 root 后 `BankForks::set_root` → `Bank::squash` → `SnapshotController::handle_new_roots` 可能发快照请求 → `prune_non_rooted` 把剪掉的 `BankWithScheduler` 交给 `DropBankService`。`Bank::drop` 通过 `SendDroppedBankCallback` 通知 ABS 去 `purge_slot`。

### 易错点与边界条件

- `Bank` 不是数据库。同一个 `AccountsDb` 上可以同时存在多条 fork 的 `Bank`；账户版本靠 `(slot, bank_id)` 区分。
- `new_from_parent` 会 freeze parent。未 freeze 的 leader bank 不能当 parent。
- `freeze()` 抢 `hash` 的写锁，与 BankingStage 的 `freeze_lock()`（读锁）互斥：成功记入 PoH 的交易必须在 freeze 前 commit。测试 `test_race_register_tick_freeze` 就是在卡这条竞态。
- `wait_for_completed_scheduler()` 必须在 `freeze()` 之前显式调用。`Bank::freeze` 本身是 infallible 的，不会帮你等调度器。
- `process_entries` 在 `ledger/` 而不在 `runtime/`。重放时若 Bank 没有 installed scheduler 会 `assert!`（slot 0 是纯 tick，不会走到交易分支）。
- `execute_transaction` 在重放里对「处理失败」是硬错误：内联的 `pre_commit_callback` 发现单笔 `Err` 就取消 commit。Leader 路径相反，失败交易可以不进 PoH。
- `BankForks::set_root` 会保留「本地 root 之下、但 ≥ 集群 super-majority root」的祖先，给 RPC Finalized/Confirmed 查询用。测试 `test_bank_forks_with_highest_super_majority_root`。
- Drop 路径：生产环境必须装 `SendDroppedBankCallback`，否则 `Drop for Bank` 会在调用线程上直接 `purge_slot`（测试默认路径）。`DropBankService` 必须在 **没有** `BankForks` 写锁时 drop `BankWithScheduler`，否则调度器 `wait_for_termination` 会死锁。
- Status cache 按 20 字节 key slice 存；同一 slot 重复签名是死块特征，`clear_slot_entries` 会 warn。`RuntimeConfig::skip_transaction_signatures_in_status_cache` 仍会存 message hash，只是 RPC 按签名查不到。
- Alpenglow 的 genesis certificate 有时序坑：`Bank::get_alpenglow_genesis_certificate()` 读的是本 bank 的 `GENESIS_CERTIFICATE_ACCOUNT`，但第一个 Alpenglow block 的 marker 要等 replay 真正处理到才写入——在这之前查询恒为 `None`，别把 `None` 当成「还没迁移」的持久事实（见 4.7）。
- Alpenglow 的 footer 证书应用被刻意拆成两半：`BlockComponentProcessor::process_footer` 只做校验和暂存（`PendingFooter`），真正改账户状态的 `apply_pending_footer()` 要等本 slot 全部交易执行完才调用；而最终化证书本身与块内容无关，校验通过后立即发给共识池。

---

## 目录

- [1. Why：为什么需要 Bank 这一层](#1-why为什么需要-bank-这一层)
- [2. 给新手的心智模型](#2-给新手的心智模型)
- [3. What：模块、类型与所有权](#3-what模块类型与所有权)
- [4. Bank 生命周期：派生、freeze、hash、drop](#4-bank-生命周期派生freezehashdrop)
- [5. BankForks、root/working set、SharableBanks](#5-bankforksrootworking-setsharablebanks)
- [6. 交易如何进入 Bank 执行](#6-交易如何进入-bank-执行)
- [7. InstalledScheduler 与 unified-scheduler-pool](#7-installedscheduler-与-unified-scheduler-pool)
- [8. Commitment 与 BlockCommitmentCache](#8-commitment-与-blockcommitmentcache)
- [9. AccountsBackgroundService 与 snapshot 请求](#9-accountsbackgroundservice-与-snapshot-请求)
- [10. 与 accounts-db、svm 的边界](#10-与-accounts-dbsvm-的边界)
- [11. Stakes、epoch stakes、status cache、RuntimeConfig](#11-stakesepoch-stakesstatus-cacheruntimeconfig)
- [12. runtime-transaction](#12-runtime-transaction)
- [13. 关键调用关系表](#13-关键调用关系表)
- [14. 类型关系与状态机](#14-类型关系与状态机)
- [15. 测试如何覆盖这些路径](#15-测试如何覆盖这些路径)
- [16. 源码阅读建议顺序](#16-源码阅读建议顺序)
- [17. 重新实现检查清单](#17-重新实现检查清单)

交叉引用：[06-数据模型持久化与状态机.md](06-数据模型持久化与状态机.md)、[13-TPU交易处理流水线.md](13-TPU交易处理流水线.md)、[14-TVU重放修复与窗口.md](14-TVU重放修复与窗口.md)、[20-AccountsDB账户存储.md](20-AccountsDB账户存储.md)、[22-SVM程序执行.md](22-SVM程序执行.md)。本篇只写 runtime 契约；快照打包细节见 [24-快照与启动引导.md](24-快照与启动引导.md)。

---

## 1. Why：为什么需要 Bank 这一层

Solana 的协议不变量是：**同一个 slot、同一组按序交易，全网必须算出同一个账户状态和同一个 bank hash。** 同时节点又必须：

1. 在多条 fork 上同时持有未确认状态（分叉选择还没结束）；
2. 在 leader 窗口内边执行边记 PoH，窗口结束立刻冻结；
3. 在 validator 侧乱序收到 shred 后，把 entry 重放成与 leader 相同的状态；
4. 把已经不可逆的 root 压进 AccountsDb，并安全丢掉被淘汰的 fork。

如果让 TPU/TVU 直接操作 AccountsDb，会把「slot 视图、重复交易检测、epoch 奖励、sysvar、program cache、fork 图」全部泄漏到网络层。`Bank` 就是把这些**按 slot 切出来的检查点**。`BankForks` 是这些检查点的工作集。

设计动机从代码结构可以直接读出来：

- **Copy-on-write 分叉**：子 Bank 不复制账户数据，只共享 `Arc<AccountsDb>`，靠 `Ancestors` 在索引里选版本。
- **Freeze 是单向的**：冻结后 hash 不再是 `Hash::default()`，不能再 commit。这保证 bank hash 是 slot 的承诺。
- **调度器外置**：并行执行需要线程池，但不能把 `unified-scheduler-pool` 嵌进 `runtime`（循环依赖）。所以 runtime 只定义 `InstalledScheduler`。
- **Root 才允许删历史**：`squash` + ABS `purge_slot` 把「共识已确认」变成「存储可回收」。

必须保持的行为契约（协议）：

- 同一 parent、同一组已提交交易 → 同一 `hash()`。
- Status cache 在祖先 fork 上已处理的 message hash / 签名，不能再处理（`AlreadyProcessed`）。
- Epoch 边界的奖励计算必须确定性（测试 `test_bank_update_rewards_determinism`）。

可以替换的实现：

- 调度器是 rayon 批处理还是 unified scheduler（当前重放路径强制后者）。
- AccountsDb 的 AppendVec / 索引布局（只要 `Accounts` API 不变）。
- Snapshot 间隔、clean/shrink 频率。

---

## 2. 给新手的心智模型

先记住四层，再看文件。

```text
Slot N 的 Bank          ← 可执行视图：锁账户、跑 SVM、commit、freeze
    │  rc.accounts      → Accounts（锁 + 按 ancestors 加载）
    │                     └── AccountsDb（真正的版本存储，见 20）
    │  transaction_processor → SVM TransactionBatchProcessor（见 22）
    │  status_cache / stakes_cache / epoch_stakes
    │
BankForks               ← 多条 fork 的 HashMap<Slot, BankWithScheduler>
    │  root / working / SharableBanks
    │
InstalledScheduler      ← 可选：把交易排进线程池再调 execute_batch
    │
AccountsBackgroundService ← 不在热路径：purge 死 slot、snapshot、clean/shrink
```

一笔交易在节点里的两种身份：

| 角色 | 谁创建 Bank | 谁执行 | 何时 freeze |
|---|---|---|---|
| Leader | `BlockCreationLoop` → `BankForksController::insert_bank` | BankingStage `Consumer`（先执行，成功才记 PoH，再 commit） | ReplayStage 看到本 slot 完整后 |
| Validator | ReplayStage `new_bank_from_parent_with_notify` 后 `BankForks::insert` | `process_entries` 把交易交给 scheduler，handler 调 `execute_batch`（执行和 commit 连在一起） | 同样在 ReplayStage，并可校验 footer 里的 expected bank hash |

`working bank` 是 `BankForks` 里 **slot 号最高** 的那一个，不一定是你正在投票的那条 fork。RPC `CommitmentLevel::Processed` 读的是 commitment cache 的 `slot`，通常跟踪这条 working bank。详见第 8 节。

---

## 3. What：模块、类型与所有权

### 3.1 crate 与文件

`runtime/src/lib.rs` 全部守在 `#![cfg(feature = "agave-unstable-api")]` 后面。公开模块与本篇映射：

| 路径 | 职责 |
|---|---|
| `bank.rs` + `bank/` | `Bank` 本体：派生、执行、freeze、hash、epoch、builtins |
| `bank_forks.rs` | fork DAG、`SharableBanks`、`set_root`、`ForkGraph` |
| `bank_forks_controller.rs` | 非 Replay 线程把 insert/clear/set_root 串行到 ReplayStage |
| `installed_scheduler_pool.rs` | `InstalledScheduler` / `BankWithScheduler` / `SchedulerStatus` |
| `transaction_execution.rs` | `execute_transaction`、`TransactionStatusSender` |
| `transaction_batch.rs` | 一批交易与校验结果（不再自行加锁/解锁；锁由调度器管理） |
| `commitment.rs` | `BlockCommitment` / `BlockCommitmentCache` |
| `accounts_background_service.rs` | ABS 主循环、snapshot 请求优先级、死 slot purge |
| `snapshot_controller.rs` | 在 `set_root` 时决定是否 squash + 发 `SnapshotRequest` |
| `status_cache.rs` | 按 blockhash + key slice 查「是否已处理」 |
| `stakes.rs` / `epoch_stakes.rs` | 当前 fork 的 stake/vote 缓存；epoch 边界快照 |
| `runtime_config.rs` | compute budget、日志字节上限、锁账户上限、是否跳过签名入 cache |
| `bank/check_transactions.rs` | age / nonce / status cache / v1 tx 过滤 |
| `bank/partitioned_epoch_rewards/` | 跨多个 slot 发放 epoch 奖励 |
| `block_component_processor.rs` | Alpenglow header/footer/marker 顺序与时钟边界 |
| `block_component_processor/vote_reward.rs` | Alpenglow 投票奖励计算与 vote state 更新（`calc_vote_rewards_update_vote_states`、`EpochInflationAccountState`、`VOTE_REWARD_ACCOUNT_ADDR` PDA） |
| `validated_block_finalization.rs` | Alpenglow 最终化证书在 Bank 侧的已校验形态（stake 加权校验 + 签名人提取） |
| `validated_reward_certificate.rs` | Alpenglow 投票奖励证书在 Bank 侧的 slot/签名人校验 |
| ~~`vote_sender_types.rs`~~ | **已删除**：重放把 vote 交易转给共识的类型（Alpenglow BLS 投票管线取代，见「已移除能力与搬家对照」） |

`runtime-transaction/` 是 **runtime 朝向的交易表示**：在 sigverify 之后抽出静态元数据，ALT 解析后再抽出动态元数据。SVM 通过 `TransactionWithMeta` / `SVMMessage` 消费它。

### 3.2 `Bank` 持有什么

`runtime/src/bank.rs` 里 `pub struct Bank` 字段很多，按职责分组：

| 分组 | 关键字段 | 说明 |
|---|---|---|
| 存储与谱系 | `rc: BankRc`（`accounts`、`parent`、`bank_id_generator`）、`ancestors`、`slot`、`bank_id`、`parent_slot`、`parent_hash` | 子 Bank 新建 `Accounts` 包装，但 `accounts_db` 与 parent 共享 |
| 重复交易 | `status_cache: Arc<RwLock<BankStatusCache>>`、`store_transaction_signatures_in_status_cache` | 整条 fork **共享同一个** status cache Arc |
| 执行 | `transaction_processor: TransactionBatchProcessor`、`feature_set`、`compute_budget`、`fee_structure`、`cost_tracker` | SVM 批处理器；fork 关系由 `program_cache.prune(slot, purge_stale_envs, bank_forks)` 以 `BankForks` 作 `ForkGraph` 传入 |
| 共识输入 | `stakes_cache`、`epoch_stakes`、`leader`、`is_alpenglow` | 当前 fork 的 vote/stake；epoch 边界冻结的 VersionedEpochStakes |
| 冻结承诺 | `hash`、`freeze_started`、`accounts_lt_hash`、`expected_bank_hash`、`block_id`、`bank_hash_stats` | `hash != default` 即 frozen |
| 记账 | `transaction_count`、`signature_count`、`capitalization`、`tick_height`、`is_delta`、`collector_fee_details` | freeze 前可变；tick 到达 `max_tick_height` 即 block 边界 |
| 生命周期 | `drop_callback` | 生产环境接到 ABS；测试默认直接 purge |

`BankRc` 把「会在 Bank 之间共享的存储句柄」从 `Bank` 里拆出来，方便 snapshot serde。

`NewBankOptions { vote_only_bank }` 用于分区修复等只收投票的银行。

### 3.3 谁持有 `BankForks`

`core/src/validator.rs` 的 `Validator` 持有 `Arc<RwLock<BankForks>>`。读多写少的客户端走 `SharableBanks`（`ArcSwap`），写路径几乎都要 ReplayStage 持写锁：

- ReplayStage：insert 重放 bank、set_root、clear dead slot。
- `BankForksControllerHandle`：BlockCreationLoop 插入 leader bank、Votor 请求 set_root。
- RPC：只读 `SharableBanks` / `get(slot)`。

---

## 4. Bank 生命周期：派生、freeze、hash、drop

`bank.rs` 模块文档把生命周期写成四段：**open → freeze → rooted → drop**。对应函数如下。

### 4.1 从 genesis 出生

`Bank::new_from_genesis`：

1. `AccountsDb::new_with_config` + `Accounts::new`。
2. `process_genesis_config` 把 genesis 账户 `store_account_without_stakes_cache` 进去，累加 `capitalization`。
3. `compute_and_apply_genesis_features`。
4. 为 `0..=get_leader_schedule_epoch(0)` 插入 `VersionedEpochStakes`。
5. 写 clock / rent / epoch_schedule / recent_blockhashes / last_restart_slot，并 `fill_missing_sysvar_cache_entries`。

这是节点冷启动且没有 snapshot 时的 slot 0。生产路径通常从 snapshot 反序列化（`Bank::new_from_snapshot`），再 replay 后续 slot；细节见文档 24。

### 4.2 从 parent 派生

入口：

- `Bank::new_from_parent(parent, leader, slot)`
- `new_from_parent_with_options`（可设 `vote_only_bank`）
- `new_from_parent_with_tracer`（epoch 奖励计算可观测）
- 测试辅助 `new_from_parent_with_bank_forks`：派生后立刻 `BankForks::insert`

`_new_from_parent` 的硬步骤：

1. **`parent.freeze()`**。parent 必须成为不可变检查点。
2. `assert_ne!(slot, parent.slot())`。
3. 共享：`Arc::clone(&parent.rc.accounts.accounts_db)`、`Arc::clone(&parent.status_cache)`、`bank_id_generator`、`hard_forks`、`feature_set`、`epoch_rewards_calculation_cache`。
4. 克隆：`blockhash_queue`、`StakesCache::new(parent.stakes().clone())`、`epoch_stakes`、`FeeRateGovernor::new_derived`（用 parent 的 `signature_count`）。
5. 新建：`Accounts::new(accounts_db)`、`TransactionBatchProcessor::new_from(&parent.transaction_processor, slot, epoch)`、`bank_id = generator.fetch_add(1) + 1`。
6. 计数：继承 `transaction_count` / `capitalization`；**本 slot 的** `signature_count`、`transaction_error_count`、`collector_fee_details` 从 0 开始。
7. `parent_hash = parent.hash()`，`block_height = parent.block_height + 1`，`max_tick_height = (slot + 1) * ticks_per_slot`。
8. 重建 `ancestors = [new.slot] ++ parents_iter`。
9. `prepare_for_block_execution`：
   - 若跨 epoch：`process_new_epoch`（feature 激活、计算奖励、`stakes_cache.activate_epoch`、写入新的 `epoch_stakes`）。
   - 否则只 `update_epoch_stakes(leader_schedule_epoch)`。
   - `distribute_partitioned_epoch_rewards`（把上一 epoch 算好的奖励按分区写入本 slot）。
   - `prepare_program_cache_for_upcoming_feature_set`（epoch 后半段预编译即将生效的 runtime environment）。
   - 更新 slot_hashes / stake_history / clock / last_restart_slot；Alpenglow bank 的 unix timestamp 留给 footer。

生产调用方都先走 `ReplayStage::new_bank_from_parent_with_notify`（顺带 RPC `notify_slot` 和 geyser `notify_created_bank`），再插入 `BankForks`，但插入方式分两条：

- **ReplayStage 自己当 leader**（`update_bank_forks_and_poh_recorder_for_new_tpu_bank`）：`insert_with_scheduling_mode(SchedulingMode::BlockProduction)`，然后 `PohController::set_bank`。
- **Alpenglow `BlockCreationLoop`**：`bank_forks_controller.insert_bank`，Replay 线程上走默认 `insert()`（`BlockVerification` 模式）。

测试证据：`test_bank_parents`、`test_bank_inherit_tx_count`、`test_bank_inherit_fee_rate_governor`、`test_bank_parent_account_spend`（子 bank 能看见 parent 账户，但花掉后 parent 视图不变——因为 load 用的是各自 ancestors）。

### 4.3 开着的 Bank：tick 与交易

未 freeze 时：

- `register_tick(hash, scheduler)`：若下一 tick 是 block 边界，先 `register_recent_blockhash`（会 `wait_for_paused_scheduler`，保证 age 检查与最近 blockhash 一致），再 `tick_height += 1`。注释明确：**不能多线程同时加 tick**，否则可能错过 block 边界。`freeze_started` 后调用会 assert。
- `is_complete()`：`tick_height == max_tick_height`。
- 交易路径见第 6 节。`commit_transactions` 在 `freeze_started` 时也会 assert。

`hash` 字段的读写锁还承担「commit 与 freeze 的互斥」：

- BankingStage 在 PoH record 成功到 commit 结束之间持 `freeze_lock()` = `hash.read()`。
- `freeze()` 持 `hash.write()`，因此会等到所有 in-flight commit 结束。
- 放弃未 freeze 的 leader bank 时，调用 `wait_for_inflight_commits()`（拿一下 write lock 再 drop），避免一边 purge 一边 commit。

### 4.4 freeze 与 hash

`Bank::freeze`：

```text
hash.write()
if *hash == Hash::default():
    distribute_transaction_fee_details()   // 把本 slot 手续费打给 leader
    update_slot_history()
    run_incinerator()
    freeze_started = true
    finish_accounts_lt_hash_updates()      // 必须在 hash_internal_state 之外，好让 rehash() 不改 lt hash
    *hash = hash_internal_state()
    accounts_db.mark_slot_frozen(slot)
```

幂等：已经 freeze 的银行再调 freeze 只是再拿一次写锁。`rehash()` 给 ledger-tool 用，允许在账户状态不变的前提下重算 hash。

`hash_internal_state` 的输入（顺序固定，测试 `test_hash_internal_state_order`）：

1. `parent_hash`
2. `signature_count` 的 little-endian
3. `last_blockhash()`
4. `accounts_lt_hash` 的原始字节（lattice hash，不是 checksum；checksum 只打日志）
5. 若本 slot 是 hard fork，再混入 `HardForks::get_hash_data`

`is_frozen()` 的判定就是 `*hash != Hash::default()`。未 freeze 时 `verify_hash` 会失败（`test_verify_hash_unfrozen`）。

Alpenglow 重放还会走 `freeze_and_verify_bank_hash`：freeze 之后若 footer 提供了 `expected_bank_hash` 且不一致，返回 `Err((expected, computed))`，ReplayStage 把该 slot 标死。测试 `test_bank_hash_internal_state`、`test_bank_hash_internal_state_verify`、`test_bank_hash_same_transactions_different_fork`（相同交易在不同 fork 上 hash 不同，因为 parent_hash 不同）、`test_bank_hash_consistency`（开发者注释要求改 feature 时用 test matrix 钉住 hash）。

`block_id` 与 bank hash 不是一回事：block_id 可以从 shred merkle root 算出，不必执行交易。Leader 可能在 shredding 完成前 `block_id == None`。

### 4.5 squash：变成 root

`Bank::squash`（`set_root` 时调用）：

1. 再 `freeze()`。
2. 对本 bank 及其所有 parent slot 调用 `Accounts::add_root`，告诉 AccountsDb「这些 slot 不可 purge」。
3. `*parent = None`，打断 parent Arc，允许祖先在无其它引用时 drop。
4. `status_cache.add_roots(...)`。

注释写明 **不是线程安全的**；当前只有 `set_root` 单线程调用。测试 `test_bank_squash`、`test_bank_get_account_in_parent_after_squash`：squash 后仍能通过 root 的 fixed-root 加载读到账户。

### 4.6 drop

```text
Drop for Bank:
    clear_accounts_lt_hash_async_progress_is_at_end()
    if drop_callback:
        drop_callback.callback(self)   // 生产：SendDroppedBankCallback 只发 (slot, bank_id)
    else:
        accounts_db.purge_slot(slot, bank_id, false)  // 测试默认
```

生产启动时 `AccountsBackgroundService::setup_bank_drop_callback` 要求当时 `BankForks` 里只有 root 这一个 bank，给它装 callback；之后所有 `new_from_parent` 会 `clone_box` 这份 callback。ABS 线程再并行 `purge_slot(slot, bank_id, true)`。

同一 slot 可能有多个 `bank_id`（sad leader handover、duplicate 修复）。`PrunedBanksRequestHandler` 按 slot 稳定排序后，**同 slot 串行 purge、不同 slot 并行**。测试 `test_pruned_banks_request_handler_handle_request`、`test_accounts_background_service_remove_dead_slots`。

`test_banks_leak` 检查派生链在 drop 后不会把 AccountsDb 的 slot 集合撑爆。

### 4.7 Alpenglow：block_id、is_alpenglow 与两份证书（本基准新增）

Alpenglow 迁移给 `Bank` 加了「块身份 + 证书裁决」两组状态。块身份让 Bank 可以不执行交易就知道自己对应哪个块；证书裁决则把「这个块/奖励位图可不可信」的最终判定放在 runtime（stake 数据在这里）。

**`Bank` 上的 Alpenglow 字段**（`runtime/src/bank.rs`）：

| 字段 | 锚点 | 说明 |
|---|---|---|
| `block_id: RwLock<Option<BlockId>>` | `runtime/src/bank.rs` · `Bank.block_id` `+0`（L1003） | 本 slot 对应块的 `BlockId`（slot + block_id）。重放未完成、或 bankless leader 场景下是 `None`；可以直接从 shred merkle root 算出，不必执行交易 |
| `expected_bank_hash: RwLock<Option<Hash>>` | `runtime/src/bank.rs` · `Bank.expected_bank_hash` `+0`（L1007） | footer 提供的期望 bank hash，freeze 时用来校验执行结果 |
| `pub block_component_processor: RwLock<BlockComponentProcessor>` | `runtime/src/bank.rs` · `Bank.block_component_processor` `+0`（L1020） | 重放期间逐组件写入 header/footer/genesis cert 的校验结果，重放完成后统一读取 |
| `is_alpenglow: AtomicBool` | `runtime/src/bank.rs` · `Bank.is_alpenglow` `+0`（L1023） | 缓存的「是否已进入 Alpenglow」状态，由 genesis certificate account 派生 |

**读写函数**（均在 `impl Bank`，`runtime/src/bank.rs`）：

- `Bank::is_alpenglow()` `+0`（L3617）/ `Bank::set_is_alpenglow()` `+0`（L3621，私有）：`AtomicBool` 的 load / store。
- `Bank::get_alpenglow_genesis_certificate()` `+0`（L3598）：读 `GENESIS_CERTIFICATE_ACCOUNT`，空数据返回 `None`，否则把 `WireBlockCertMessage` 反序列化成 `GenesisCert`。时序坑：第一个 Alpenglow bank 的 marker 被 replay 处理之前，这里恒为 `None`。
- `Bank::set_alpenglow_genesis_certificate(&GenesisCert)` `+0`（L3626）：第一个 Alpenglow block 使用；wincode 序列化后写成 system program 拥有的账户（`store_account_and_update_capitalization`），随后 `set_is_alpenglow()`。
- `Bank::get_alpenglow_migration_slot()` `+0`（L6746，`pub(crate)`）：返回 genesis cert 的 `block.slot`，无 cert 时 `None`。
- 派生时机：子 bank 直接继承 parent（`runtime/src/bank.rs` · `Bank::new_from_parent_with_anchor` `+0`（L1528）附近 `AtomicBool::new(parent.is_alpenglow())`）；genesis/new bank 构造后检查 `get_alpenglow_genesis_certificate().is_some()` 则 `set_is_alpenglow()`——`runtime/src/bank.rs` 内 L1362、L2290、L6969 三处。
- `Bank::parent_block_id()` `+0`（L6596）/ `Bank::block_id()` `+0`（L6600）/ `Bank::set_block_id(Option<BlockId>)` `+0`（L6604，`debug_assert` 无值或相等）/ `Bank::calculate_and_set_block_id_for_dcou` `+0`（L6716，由 parent_block_id + bank.hash 算出后写入）。
- `Bank::get_rank_map(slot)` `+0`（L2516）：`epoch_stakes_from_slot` → `bls_pubkey_to_rank_map`；证书位图解码与奖励位图分配共用它。
- `Bank::verify_certificate(&Certificate)` `+0`（L5905）：Alpenglow 证书的 stake 加权 BLS 校验入口。

**`runtime/src/validated_block_finalization.rs`：最终化证书的「已校验」形态**（778 行）

- `ValidatedBlockFinalizationCert` `+0`（L72）= `{ kind: ValidatedBlockFinalizationCertKind, signers: HashSet<Pubkey> }`。模块注释明确：只能通过校验构造。
- 唯一构造路径 `ValidatedBlockFinalizationCert::try_from_footer(BlockFinalizationCert, &Bank, shred_version)` `+0`（L88）：footer wire 类型来自 `solana_entry::block_component` 的 `BlockFinalizationCert`；慢速路径（带 `notar_aggregate`）把证书拆成 `CertificateType::Notarize(block)` 与 `CertificateType::Finalize(slot)` 两个 `UnverifiedCertificate`，各自 `verify_certificate` 后经 `Bank::verify_certificate(cert, None)` 校验，再 `extract_signers`（`+0`（L383）：`epoch_stakes_from_slot` → rank map → 位图 decode，Base2 通过、Base3 直接报 `BlockFinalizationCertError::Base3Finalization`）；快速路径走 `CertificateType::FinalizeFast`。内部持有的是 `agave_votor_messages::certificate` 的 `FinalizeCert`（L39）/`NotarCert`（L30）/`FastFinalizeCert`（L48）。
- 错误枚举 `BlockFinalizationCertError` `+0`（L28）：`BlsError` / `CertificateVerificationFailed` / `MissingEpochStakes` / `Base3Finalization` / `DecodeError`。
- 共识池复用：`ValidatedBlockFinalizationCert::from_validated_slow` `+0`（L181）/ `from_validated_fast` `+0`（L218）——证书已过 bls-sigverify，只重提签名人集合。
- 只读访问：`slot()` `+0`（L229，返回 `FinalizedSlot::Slow/Fast`）、`block()` `+0`（L245）、`is_fast()` `+0`（L255）、`clone_certificates()` `+0`（L266，产出 `Vec<agave_votor_messages::certificate::Certificate>`）、`vote_rewards_input()` `+0`（L296）、`into_parts()` `+0`（L304，`pub(crate)`）。
- 反向转换 `to_block_final_cert()` `+0`（L336）：leader 出块时把校验过的证书塞回 footer。
- 测试：`test_verify_final_cert_valid`（L492）、`test_slow_finalization_signers_include_notarize_and_finalize_signers`（L588）、`test_verify_final_cert_insufficient_stake`（L646）。

**`runtime/src/validated_reward_certificate.rs`：投票奖励证书校验**（约 330 行）

- `ValidatedRewardCert` `+0`（L76）= `{ validators: HashSet<Pubkey>, reward_slot: Slot }`。
- `ValidatedRewardCert::try_new(bank, shred_version, &Option<SkipRewardCertificate>, &Option<NotarRewardCertificate>)` `+0`（L85）：先 `extract_slot`（`+0`（L41）——skip / notar 的 slot 必须一致，且 `reward_slot + NUM_SLOTS_FOR_REWARD == current_slot`；不再检查 Alpenglow 迁移槽，该检查随 `get_alpenglow_migration_slot` 移除）；再从 `epoch_stakes_from_slot(reward_slot)` 取 rank map，分别对 skip vote（`Vote::new_skip_vote`）与 notar vote（`Vote::new_notarization_vote(Block { slot, block_id })`）用 `agave_bls_cert_verify::cert_verify::verify_base2` 验聚合签名；validators 为空时返回 `Ok(None)`。
- `ValidatedRewardCert::try_new_for_leader` `+0`（L150）：本节点出块侧，选票已由 reward cert builder 验过，只做 extract_slot + 收集 validators。
- `slot()` `+0`（L169）/ `validators()` `+0`（L173）`pub(crate)` 访问器。
- 与 votor-messages 的关系：`SkipRewardCertificate` / `NotarRewardCertificate` / `NUM_SLOTS_FOR_REWARD = 8` 定义在 `votor-messages/src/reward_certificate.rs`（L34 / L88 / L20）；runtime 侧只做「stake 加权 + BLS 聚合签名」的最终校验，产出奖励发放用的 validator 集合。
- 测试：`validate_try_new`（L290）。旧测试 `test_extract_slot_rejects_tower_slots` 已随迁移槽检查删除。

**消费链**：footer → `runtime/src/block_component_processor.rs` · `BlockComponentProcessor::on_footer` `+0`（L338）——L361 调 `ValidatedRewardCert::try_new`、L371 调 `ValidatedBlockFinalizationCert::try_from_footer`，结果存入 `PendingFooter`（L392），**推迟到 `apply_pending_footer()`（L525）在本 slot 全部交易执行完后才落账户**；最终化证书本身与块内容无关，立即发给共识池。奖励发放由 `runtime/src/block_component_processor/vote_reward.rs` · `calc_vote_rewards_update_vote_states` `+0`（L405）消费 `ValidatedRewardCert` 与 final cert 的签名人。

```mermaid
flowchart TD
    F["BlockFooterV1 (solana_entry::block_component)"] --> BCP["BlockComponentProcessor::process_footer"]
    BCP -->|"reward slot = cur - 8 且 &gt; 迁移槽"| RC["ValidatedRewardCert::try_new<br/>epoch stakes + verify_base2"]
    BCP --> FC["ValidatedBlockFinalizationCert::try_from_footer<br/>Bank::verify_certificate (L5905)"]
    FC --> POOL["共识池: from_validated_slow / from_validated_fast"]
    BCP --> PF["PendingFooter 暂存 (L651)"]
    PF --> APF["apply_pending_footer (L786)<br/>本 slot 交易全部执行后"]
    APF --> REW["vote_reward::calc_vote_rewards_update_vote_states (L406)<br/>final cert + reward cert 签名人发奖"]
    GEN["genesis certificate account"] --> BANK["Bank.is_alpenglow / get_alpenglow_genesis_certificate (L3598)"]
    BANK --> RC
    BANK --> FC
```

---

## 5. BankForks、root/working set、SharableBanks

### 5.1 结构

```text
BankForks
  banks: HashMap<Slot, BankWithScheduler>
  descendants: HashMap<Slot, HashSet<Slot>>
  root: Slot
  working_slot: Slot                    // = banks 里最大 slot
  sharable_banks: SharableBanks         // ArcSwap<root>, ArcSwap<working>
  scheduler_pool: Option<InstalledSchedulerPoolArc>
  migration_status: Arc<MigrationStatus> // Alpenglow 迁移相位
```

`new_rw_arc(root_bank)`：插入 root 及其 ancestors（snapshot 加载时 root 可能不是 0），初始化 `descendants`，`SharableBanks` 的 root 与 working 都指向该 bank，并 `root_bank.set_fork_graph_in_program_cache(Weak<BankForks>)`。program cache 剪枝要用 `ForkGraph::relationship`。

### 5.2 SharableBanks

RPC、TPU 的一部分读者不能每次都拿 `BankForks` 的 `RwLock`。`SharableBanks` 用 `arc_swap::ArcSwap<Bank>`：

- `root()` / `working()` / `load() -> BankPair`
- `insert` / `remove` / `set_root` 时更新对应的 ArcSwap

`working_bank()` 的定义是 **最高 slot 号**，不是「最重的 fork」。分叉选择在 `core` 的 Tower / Votor，不在 `BankForks`。

### 5.3 insert / remove / clear

`insert(bank)` 默认 `SchedulingMode::BlockVerification`：

1. `Arc::new(bank)`。
2. 若有 `scheduler_pool`，`take_scheduler(SchedulingContext { bank })`；验证模式还会 `register_timeout_listener`。生产调度器拿不到就退回 `new_without_scheduler`。
3. `assert!(prev.is_none())`：同一 slot 不能插两次。
4. 更新 `descendants`：每个 proper ancestor 都记录这个 child。
5. `working_slot = find_highest_slot()`，刷新 SharableBanks.working。

`insert_with_scheduling_mode(BlockProduction, ...)` **不**注册 timeout listener。注释写明 PohRecorder / Replay 都不支持并发出块，fork 切换时宁愿浪费一个已取出的 production scheduler。当前调用方是 `core/src/banking_stage.rs:update_bank_forks_and_poh_recorder_for_new_tpu_bank`（ReplayStage 创建本节点 leader bank）。`BankForksControllerHandle::insert_bank` 走的是默认 `insert()`，因此 Alpenglow 出块插入的 bank 带 verification 模式的 timeout listener。

`clear_bank(slot)`：先 `dump_slots` 移出 HashMap，再 `root_bank.remove_unrooted_slots`、`clear_slot_signatures`、`prune_program_cache_by_deployment_slot`。调用方必须先 quiesce 该 bank 的 scheduler（ReplayStage 在写锁外 `wait_for_completed_scheduler`）。测试 `test_clear_bank_after_scheduler_wait`、`test_bank_forks_slots_to_clear`。

### 5.4 set_root 与 prune

`set_root(root, snapshot_controller, highest_super_majority_root)`：

1. 更新 `self.root` 和 SharableBanks.root。
2. 若进入新 epoch：打日志、`clear_epoch_rewards_cache`、可能推进 `MigrationStatus`。
3. `SnapshotController::handle_new_roots`：可能 squash 某个祖先并发送 snapshot 请求；若 squash 的不是当前 root，后面还要对 root 再 `squash()`。
4. `prune_non_rooted`：丢掉既不是 root、也不是 root 子孙、也不是「root 的祖先且 slot ≥ super-majority root」的 bank。
5. 返回被删的 `Vec<BankWithScheduler>`，由 ReplayStage 送给 `DropBankService`。

文件里有一张 ASCII 分叉图，对应测试 `test_bank_forks_with_set_root`、`test_bank_forks_with_highest_super_majority_root`、`test_bank_forks_different_set_root`。保留 super-majority root 到本地 root 之间的祖先，是为了 RPC 的 Finalized 比本地 root 更「老」时仍能提供账户视图（见 [06-数据模型持久化与状态机.md](06-数据模型持久化与状态机.md)）。

`set_root` 之后 `prune_program_cache(root)` 按新 root 剪 program cache。

### 5.5 BankForksController：把写操作绑到 Replay 线程

`BankForks` 的写锁是热点。Leader 线程和 Votor 不能自己 `insert`/`set_root`。`BankForksControllerHandle`：

| 命令 | 语义 | 响应 |
|---|---|---|
| `InsertBank` | 有界 channel（16）发到 Replay；Replay 仅当 `get(slot).is_none() && get(parent).is_some()` 才 `insert` | `Option<BankWithScheduler>`；`None` → `UnableToInsertStaleBank` |
| `ClearBank` | 同步等待 Replay `clear_slots` | `()` |
| `enqueue_set_root` | **不排队多条**：只保留更高 slot 的 `SetRootCommand`，`try_send` 一个信号 | 无响应；Replay 空闲时 `take_set_root_command` |

测试：`test_bank_forks_controller_keeps_highest_pending_set_root`、`test_bank_forks_controller_signals_pending_set_root`。等待响应超时 100ms 会反复 warn `"Replay is stuck"`。

ReplayStage 在 Alpenglow 启用后处理这些命令（`is_alpenglow_enabled` 的 debug_assert）。Tower 时代 set_root 仍主要由 Replay 自己的共识路径调用 `BankForks::set_root`。

---

## 6. 交易如何进入 Bank 执行

这是本篇最容易混淆的一点：**`process_entries` 不在 runtime；`execute_batch` 不是 BankingStage 的热路径。**

### 6.1 三层 API

| 层级 | 符号 | 谁调用 | 做什么 |
|---|---|---|---|
| 测试/RPC 简便 | `Bank::process_transaction` / `process_transactions` / `process_entry_transactions` | 单元测试、`BankClient`、部分 RPC 模拟 | sanitize → lock → `load_execute_and_commit_transactions` |
| 原子执行+提交 | `Bank::load_execute_and_commit_transactions[_with_pre_commit_callback]` | `execute_transaction`、测试 | check + SVM + 可选 pre_commit + `commit_transactions` |
| 拆开的 leader 路径 | `load_and_execute_transactions` 然后稍后 `commit_transactions` | `Consumer::execute_and_commit_transactions` | 中间夹着 PoH record 和 `freeze_lock` |

### 6.2 重放路径（validator）

```text
ReplayStage::replay_active_bank
  → ledger::blockstore_processor::process_entries(bank, replay_entries)
       Tick → 攒着，最后 bank.register_tick
       Transactions → assert!(bank.has_installed_scheduler())
                      validate_account_locks（只校验，不加锁）
                      bank.schedule_transaction_executions(tx, OrderedTaskId)
  → 槽结束 ReplayStage::complete_scheduler_replay
       bank.wait_for_completed_scheduler()
  → freeze / freeze_and_verify_bank_hash
```

`process_entries` 把 entry 里的交易索引 widen 成 `OrderedTaskId`（u128），交给 unified scheduler 按账户冲突排序。真正执行在 handler 线程：

`unified-scheduler-pool::DefaultTaskHandler::handle`：

1. `bank.prepare_unlocked_batch_from_single_tx`（调度器已保证无写冲突，故**不再 lock_accounts**）。
2. `runtime::transaction_execution::execute_transaction`（单笔执行+提交，内联 `pre_commit_callback`：单笔 `Err` 即取消 commit）。

`runtime::transaction_execution::execute_transaction`：

1. 构建 batch via `bank.prepare_unlocked_batch_from_single_tx(transaction)`。
2. 内联 `pre_commit_callback`：单笔 `TransactionProcessingResult` 若 `Err` 即 `warn!` + `datapoint_error(validator_process_entry_error)` + 返回 `Err`（重放必须与 leader 一致；一条坏交易意味着块无效）。
3. `load_execute_and_commit_transactions_with_pre_commit_callback`。
4. `CostModel::calculate_cost_for_executed_transaction`（用 **实际 executed_units** 更新 `CostTracker`）。
5. `bank_utils::find_and_send_votes` 把 vote 交易发给 ReplayVoteSender。
6. 可选更新 `PrioritizationFeeCache`、经 `TransactionStatusSender` 把状态发给 RPC 流水线。

测试：`ledger` 里大量 `test_process_entries_*`；runtime 侧 `test_execute_transaction_cancels_commit_on_processing_error`、`test_check_block_cost_limit`、`test_check_noop_cost_units_and_replay`。`test_process_entries_asserts_installed_scheduler` 钉死「有交易就必须有 scheduler」。

### 6.3 领导者路径（TPU）

详见 [13-TPU交易处理流水线.md](13-TPU交易处理流水线.md)。与 Bank 的接缝：

```text
ConsumeWorker::execute_batch（注意：这是 banking_stage 自己的方法，不是 runtime::execute_transaction）
  → Consumer::process_and_record_aged_transactions
      → execute_and_commit_transactions
          bank.load_and_execute_transactions(...)   // 含 check_transactions_before_execution
          过滤出 was_processed 的交易
          bank.freeze_lock()                        // hash.read()，挡住 freeze
          entry_bytes_budget.reserve
          transaction_recorder.record_transactions  // 写入 PoH
          Committer::commit_transactions            // 内部 Bank::commit_transactions
          drop(freeze_lock)
```

与重放的关键差异：

- Leader **先执行再决定是否记录**。PoH 失败（slot 结束）则交易变成 retryable，不 commit。
- `TransactionProcessingConfig`：`limit_to_load_programs: true`、`strict_nonce_size_check: true`、`drop_noop_transactions: true`。重放 `execute_transaction` 里这些是 false / false / 默认。
- **不再由 Bank 拿账户锁**；冲突检测在 unified scheduler（`ThreadAwareAccountLocks` / `GreedyScheduler`）完成，`prepare_unlocked_batch_from_single_tx` 仅返回校验结果。
- 不走 unified scheduler 的 `schedule_execution`（当前 production 出块是 BankingStage 的外部 pack + consume worker）。

### 6.4 `load_and_execute_transactions` 内部

1. `check_transactions_before_execution`（`bank/check_transactions.rs`）：lock 结果、blockhash age、durable nonce、status cache（message hash / 签名）、可选过滤 v1 交易。
2. 组装 `TransactionProcessingEnvironment`：blockhash、lamports_per_signature、`alpenglow_migration_succeeded`、epoch total stake、feature_set、program runtime environments、rent。
3. `transaction_processor.load_and_execute_sanitized_transactions(self, ...)` —— 进入 SVM。`self` 作为 `TransactionProcessingCallback + InvokeContextCallback`。
4. 累加 error metrics / timings，`collect_logs`。
5. 统计 `ProcessedTransactionCounts`（processed / non-vote / successful / signature_count）。**只有 was_processed 才加 signature_count**，否则 banking 与 replay 会对不上。

### 6.5 `commit_transactions` 内部

`freeze_started` 则 panic。然后：

1. 增加 `transaction_count`、`non_vote_transaction_count_since_restart`、`signature_count`、error count；若有 processed 则 `is_delta = true`。
2. `collect_accounts_to_store`（`account_saver.rs`）选出要写回的账户。
3. `update_bank_hash_stats`、`enqueue_on_chain_accounts_lt_hash_updates`。
4. `Accounts::store_accounts_seq(slot, accounts, bank_id, geyser txs, ancestors)`。
5. `update_stakes_cache`（vote/stake 账户与 AccountsDb 同步）。
6. 成功执行且修改了 program 的，merge 进 `global_program_cache`。
7. 更新 `accounts_data_size_delta_on_chain`。
8. `update_transaction_statuses`：status cache 插入 message hash；若配置允许再插入 signature。
9. `filter_program_errors_and_collect_fee_details`（执行失败但仍 processed 的交易也交了费，freeze 时发给 leader）。

测试：`test_load_and_execute_commit_transactions_success` / `_failure` / `_fees_only`、`test_detect_failed_duplicate_transactions`、`test_tx_already_processed`、`test_bank_parent_already_processed`、`test_one_tx_two_out_atomic_fail`（指令原子性）、`test_interleaving_locks`、`test_commit_noop_transaction_no_fees`。

---

## 7. InstalledScheduler 与 unified-scheduler-pool

### 7.1 为什么是 trait

`installed_scheduler_pool.rs` 文件头写得很清楚：ReplayStage 和 BankingStage 都想把「调度器生命周期」挂在 `BankForks` 的 prune/drop 上；但具体实现 crate 依赖 `ledger` → `runtime`，不能再被 `runtime` 依赖。于是 runtime 只保留 object-safe 的：

- `InstalledSchedulerPool`：`take_scheduler` / `take_resumed_scheduler` / `register_timeout_listener` / `uninstalled_from_bank_forks`
- `InstalledScheduler`：`schedule_execution`、`recover_error_after_abort`、`wait_for_termination`、`pause_for_recent_blockhash`、`unpause_after_taken`
- `UninstalledScheduler`：`return_to_pool`

实现：`unified-scheduler-pool` 的 `SchedulerPool` / `PooledScheduler`。Validator 启动时构造 pool，`BankForks::install_scheduler_pool`（只能装一次，再装会 assert）。

### 7.2 BankWithScheduler

语义上「调度器属于某一个 Bank」，但不能把 scheduler 放进 `Bank` 字段（scheduler 需要 `Arc<Bank>`，会循环引用）。于是：

```text
BankWithScheduler { inner: Arc<BankWithSchedulerInner { bank, scheduler: RwLock<SchedulerStatus> }> }
```

- 实现 `Deref<Target = Bank>`，代码里变量仍叫 `bank`。
- **不实现 Clone**。要 `Arc<Bank>` 用 `clone_without_scheduler`；要带调度器副本用 `clone_with_scheduler`。
- `new(bank, scheduler)` 会 `assert!(Arc::ptr_eq(bank, scheduler.context().bank()))`。

`SchedulerStatus`：

```text
Unavailable  ← 无调度器，或已经 wait_for_termination
     ↑
   Active    ← 正在跑或等新交易
     ↕ timeout（DEFAULT_TIMEOUT_DURATION，在 unified-scheduler-pool）
   Stale     ← 调度器已还池，但 ResultWithTimings 还留着；新交易到来再 take_resumed_scheduler
```

`wait_for_completed_scheduler` 使用 `WaitReason::TerminatedToFreeze`：阻塞直到该 slot 所有已调度交易 commit，然后把 scheduler uninstall。返回 `None` 表示本来就没有调度器（测试路径、slot 0）。

`Drop` 使用 `WaitReason::DroppedFromBankForks`。这就是为什么 `DropBankService` 必须在 BankForks 写锁之外 drop：termination 可能要等 handler 线程。

测试（mockall）：`test_scheduler_normal_termination`、`test_no_scheduler_termination`、`test_scheduler_termination_from_drop`、`test_scheduler_pause`、`test_schedule_execution_success` / `_failure`。

### 7.3 与 execute_batch 的关系

```text
InstalledScheduler::schedule_execution
        │
        ▼
unified-scheduler-logic::SchedulingStateMachine   （按账户 UsageQueue 排序）
        │
        ▼
DefaultTaskHandler::handle
        │
        ▼
runtime::transaction_execution::execute_batch
        │
        ▼
Bank::load_execute_and_commit_transactions_with_pre_commit_callback
```

`unified-scheduler-pool` crate 文档把 `execute_batch` 写成「solana-ledger 的 helper」，当前提交里函数定义在 `runtime/src/transaction_execution.rs`，`unified-scheduler-pool` 直接依赖 runtime 调用它。文档 22 会展开 SVM 内部；本篇只要求记住：**scheduler 的 commit 副作用全部经过 Bank。**

Abort 语义：某笔交易在 handler 里失败后，后续 `schedule_execution` 立即 `Err(SchedulerAborted)`。调用方应停止喂同一 `SchedulingContext` 的交易，最后 `wait_for_termination` 取真正的 `TransactionError`。被 abort 的 scheduler **不还池**。

---

## 8. Commitment 与 BlockCommitmentCache

`runtime/src/commitment.rs` 只存**聚合后的视图**，不算票。算票在 `core/src/commitment_service.rs` 的 `AggregateCommitmentService`。

### 8.1 数据结构

- `BlockCommitmentArray = [u64; MAX_LOCKOUT_HISTORY + 1]`：下标 `i` 表示 confirmation_count = i+1 的 stake；最后一个下标是 **rooted stake**。
- `BlockCommitment { commitment }`：`increase_confirmation_stake` / `increase_rooted_stake`。
- `BlockCommitmentCache`：
  - `block_commitment: HashMap<Slot, BlockCommitment>`
  - `commitment_slots: CommitmentSlots { slot, root, highest_confirmed_slot, highest_super_majority_root }`
  - `total_stake`
- `VOTE_THRESHOLD_SIZE = 2/3`。

`slot_with_commitment`：

| `CommitmentLevel` | 返回 |
|---|---|
| Processed | `commitment_slots.slot`（本节点当前 bank） |
| Confirmed | `highest_gossip_confirmed_slot()`（代码里等于 `highest_confirmed_slot`；注释 TODO 想和 OptimisticallyConfirmedBank 合并） |
| Finalized | `highest_super_majority_root` |

`get_confirmation_count(slot)`：从高到低累加 lockout stake，第一次超过 2/3 total_stake 的层级。测试 `test_block_commitment`、`test_get_confirmations`。

### 8.2 谁更新它

`Validator::new_with_exit` 创建 `Arc<RwLock<BlockCommitmentCache>>`，`initialize_slots(working, root)`，交给：

- RPC / PubSub（只读）
- `AggregateCommitmentService` 后台线程

Tower 路径：Replay 把 `TowerCommitmentAggregationData { bank, root, total_stake, node_vote_state }` 发进 channel；服务扫 vote 账户，重建整个 `BlockCommitmentCache`。

Alpenglow 路径：`alpenglow_update_commitment_cache` 按证书类型直接 `set_slot` / `set_highest_confirmed_slot` / `set_root` / `set_highest_super_majority_root`。

这与 `BankForks::root` 不是同一个值：本地 root 可以超前或滞后于 `highest_super_majority_root`。`set_root` 的 `highest_super_majority_root` 参数就是为了不把 RPC 还需要的祖先 prune 掉。

---

## 9. AccountsBackgroundService 与 snapshot 请求

### 9.1 线程与节奏

`AccountsBackgroundService::new` 起名为 `solAcctsBgSvc` 的线程。主循环：

1. 读 `bank_forks.root_bank()`。
2. `PrunedBanksRequestHandler::remove_dead_slots`：消费 drop callback 发来的 `(slot, bank_id)`。
3. `SnapshotRequestHandler::handle_snapshot_requests`：若有请求，处理**最高优先级**的一个（Full > Incremental > Fastboot，同级比 slot）。更低 slot 的请求丢掉；更高 slot 的重新入队。测试 `test_get_next_snapshot_request`、`test_cmp_snapshot_request_kinds_by_priority`。
4. 若没有 snapshot 请求：flush cache（clean 时强制）、按 `CLEAN_INTERVAL`（50s）`clean_accounts`、按 `SHRINK_INTERVAL`（1s）或 clean 时 `shrink_ancient_slots` + `shrink_candidate_slots`。clean 不能越过「下一个 snapshot 请求的 slot」，以免弄丢 zero-lamport 账户（代码里有一段 claim/proof 注释）。
5. 循环最短间隔 `MIN_LOOP_INTERVAL` = 100ms。

snapshot 处理失败是致命的：打 error、置 `exit`、线程退出。

### 9.2 SnapshotController 何时发请求

`BankForks::set_root` → `SnapshotController::handle_new_roots(root, &[root_bank, ...parents])`：

- 从 root 向祖先扫描，找第一个 `slot > latest_abs_request_slot` 且满足：
  - `block_height % full_interval == 0` → `FullSnapshot`
  - 否则 `block_height % incremental_interval == 0` → `IncrementalSnapshot`
  - 否则若 `request_fastboot_snapshot` 被置位 → `FastbootSnapshot`
- 对该 bank `squash()`，把 `status_cache.root_slot_deltas()` 一并放进 `SnapshotRequest` 发送。status cache 必须此时拷走，因为后续 `set_root` 可能把它 prune 掉。
- `should_generate_snapshots() == false` 时两个 interval 都当成 Disabled。

ABS 收到请求后：`set_latest_full_snapshot_slot`（仅 full）、`force_flush_accounts_cache`、`clean_accounts`、shrink、构造 `SnapshotPackage` 推进 `PendingSnapshotPackages`。打包上传见文档 24。

测试：`snapshot_controller.rs` 的 `test_handle_new_roots`、`test_is_generating_snapshots`、`test_fastboot_snapshot`。

### 9.3 与 DropBankService 的分工

| 服务 | 线程名 | 输入 | 做什么 |
|---|---|---|---|
| `DropBankService` | `solDropBankSrvc` | `Vec<BankWithScheduler>`（set_root prune 的结果） | 只 `drop(banks)`，让 scheduler terminate + Bank::drop 发 callback |
| ABS pruned handler | 在 `solAcctsBgSvc` 内 | `(Slot, BankId)` | `AccountsDb::purge_slot` |

不要在持有 `BankForks` 写锁时 drop 带 scheduler 的 bank。`core/tests/unified_scheduler.rs` 覆盖 prune + drop 这条链。

---

## 10. 与 accounts-db、svm 的边界

Bank **调用**下层，不反向被依赖。重实现时把这些 API 当成稳定契约。

### 10.1 Bank → `Accounts` / `AccountsDb`（文档 20）

`Bank` 几乎不直接碰 AppendVec。它通过 `rc.accounts: Arc<Accounts>`：

| Bank 侧调用 | Accounts / AccountsDb API | 何时 |
|---|---|---|
| `TransactionProcessingCallback::get_account_shared_data` | `Accounts::load_with_fixed_root(&ancestors, pubkey)` | SVM 加载账户 |
| `commit_transactions` | `store_accounts_seq(slot, accounts, bank_id, geyser_txs, ancestors)` | 提交 |
| `squash` | `Accounts::add_root(slot)` | 设 root |
| `freeze` | `AccountsDb::mark_slot_frozen(slot)` | 冻结后禁止再写该 slot |
| `Drop` / ABS | `AccountsDb::purge_slot(slot, bank_id, is_dead)` | 回收 |
| `clear_bank` | `AccountsDb::remove_unrooted_slots` | 丢掉未 root 的重复 slot |
| ABS 空闲 | `flush_accounts_cache` / `clean_accounts` / shrink | 后台 |
| snapshot 加载 stakes | `load_with_fixed_root_do_not_populate_read_cache` | 避免污染 read cache |

**账户锁由 unified scheduler（`ThreadAwareAccountLocks` / `GreedyScheduler`）管理，Bank 层已移除 `try_lock_accounts` / `unlock_accounts` / `TransactionBatch` Drop 解锁。**

Bank 还维护 `accounts_lt_hash`：每笔 on-chain store 入队更新，freeze 时 `finish_accounts_lt_hash_updates`。这是 bank hash 的一部分，不是 AccountsDb 文件格式的一部分。测试在 `bank/accounts_lt_hash.rs`：`test_update_accounts_lt_hash`、`test_verify_accounts_lt_hash_at_startup`、`test_snapshots`。

Geyser：若 `accounts_db.has_accounts_update_notifier()`，commit 时收集 `SanitizedTransaction` 引用传给 store（插件接口见文档 23）。

### 10.2 Bank → SVM `TransactionBatchProcessor`（文档 22）

`Bank.transaction_processor: TransactionBatchProcessor`（**无泛型**；`fork_graph` 在 `global_program_cache.prune(slot, purge_stale_envs, bank_forks)` 时显式传入，不再由 Bank 持有 `Weak<BankForks>`）。

Bank 实现两个 callback trait（`solana_svm_callback`）：

```text
InvokeContextCallback for Bank
  get_epoch_stake()
  get_epoch_stake_for_vote_account()
  is_precompile() / process_precompile()     // 用 feature_set 选 precompile

TransactionProcessingCallback for Bank
  get_account_shared_data()                  // load_with_fixed_root
  inspect_account()                          // 空实现
```

调用的 SVM API：

| 时机 | API |
|---|---|
| genesis / new_from_parent | `TransactionBatchProcessor::new_uninitialized` / `new_from` |
| 每 slot 开始 | `fill_missing_sysvar_cache_entries(&bank)` |
| 执行 | `load_and_execute_sanitized_transactions(callbacks=bank, txs, check_results, env, config)` |
| epoch 准备 | `prepare_one_program_for_upcoming_feature_set`、`global_program_cache.prune` |
| 部署成功 | `global_program_cache.merge(...)` |
| 设 fork 图 | `global_program_cache.set_fork_graph(Weak<BankForks>)` |

`TransactionProcessingEnvironment` 由 Bank 填：blockhash、费用、Alpenglow 迁移是否成功、epoch stake、feature_set、两个 `ProgramRuntimeEnvironment`（当前 + 部署延迟可见的未来 epoch）、rent。

SVM **不**写 AccountsDb。它返回 `TransactionProcessingResult`；只有 Bank::commit 才 store。这是重放/leader 能在 commit 前插入 PoH 或 pre_commit 检查的原因。

### 10.3 边界上禁止做的事

- 不要让 `accounts-db` 知道 `BankForks` 或 Gossip。
- 不要让 `svm` 依赖 `Bank` 具体类型；它只认 callback trait。
- 不要在 SVM 线程里 `Bank::freeze` 或 `set_root`。
- Program cache 的 fork 关系必须问 `BankForks: ForkGraph`，否则跨 fork 会用错已部署程序。

---

## 11. Stakes、epoch stakes、status cache、RuntimeConfig

### 11.1 `StakesCache` / `Stakes`

`stakes.rs`：当前 fork 上 vote 账户与 stake delegation 的内存缓存，用来算 leader schedule 输入、epoch 奖励、网络 QoS。

- `check_and_store`：账户 owner 是 vote/stake program 时 upsert；0 lamport 则删除。commit 之后 Bank 对每笔 processed 交易调用。
- `calculate_activated_stake`：epoch 边界用 rayon 线程池算有效 stake。
- 已知缺口（代码 TODO）：owner 从 stake/vote 改成别的 program 时可能未驱逐。

测试：`test_stakes_*`、`runtime/tests/vote_account.rs`（VAT 过滤 top 2000、`clone_and_filter_for_vat_*`）。

### 11.2 `VersionedEpochStakes`

epoch 边界把当时的 `Stakes` 冻成 `VersionedEpochStakes::Current { stakes, total_stake, node_id_to_vote_accounts, epoch_authorized_voters, bls_pubkey_to_rank_map }`。`MAX_LEADER_SCHEDULE_STAKES = 5`，Bank 只保留最近几个 epoch。

`BLSPubkeyToRankMap`：按 stake 降序排，供 Alpenglow 证书聚合。重复 BLS 或重复 node pubkey 的候选会被丢掉。测试 `epoch_stakes.rs` 用 `test_case(true/false; "alpenglow"/"towerbft")` 覆盖两种共识。

`Bank::epoch_stakes(epoch)` / `get_rank_map(slot)` 给投票、Turbine、Votor 用。

### 11.3 `StatusCache`

`BankStatusCache = StatusCache<Result<()>>`。结构：

- `cache[blockhash][20-byte key slice] -> [(slot, status), ...]`
- `slot_deltas[slot]` 用于 snapshot 序列化
- `roots`：最多 `MAX_RECENT_BLOCKHASHES` 个，超出 `purge_roots`

插入键：message hash 必插；signature 受 `RuntimeConfig::skip_transaction_signatures_in_status_cache` 控制。查询用当前 Bank 的 `ancestors` ∪ roots。

测试覆盖：祖先 fork 命中（`test_find_sig_with_ancestor_fork`）、非祖先不命中、root 过期、`clear_slot_entries` 在死块重复签名时 warn、shuttle 并发插入。Bank 级：`test_status_cache_ancestors`、`test_status_cache_signature_storage_config`、`test_tx_already_processed`。

### 11.4 `RuntimeConfig`

```rust
pub struct RuntimeConfig {
    pub compute_budget: Option<ComputeBudget>,
    pub log_messages_bytes_limit: Option<usize>,
    pub transaction_account_lock_limit: Option<usize>,
    pub skip_transaction_signatures_in_status_cache: bool,
}
```

从 genesis/`ProcessOptions` 注入 `new_from_genesis`。`transaction_account_lock_limit` 缺省时看 feature `increase_tx_account_lock_limit`（64 或 `MAX_TX_ACCOUNT_LOCKS`）。测试 `test_process_transaction_with_too_many_account_locks`。

### 11.5 其它 runtime 模块（本篇不展开算法）

- **Partitioned epoch rewards**：奖励计算在 epoch 第一个 slot，发放拆到后续多个 slot，避免一个 block 写爆 AccountsDb。`REWARD_CALCULATION_NUM_BLOCKS: u64 = 1`（`partitioned_epoch_rewards/mod.rs:32`）。`PartitionedStakeRewards` / `InflationReward { stake, stake_reward, commission_bps: Option<u16> }`；用 `solana_epoch_rewards_hasher::EpochRewardsHasher` 算 root hash。关键函数：`begin_partitioned_rewards`(257)、`calculate_rewards`(318)、`distribute_reward_commissions`(372)、`recalculate_partitioned_rewards_if_active`(878)。Bank 调用：`process_new_epoch` 里 `distribute_partitioned_epoch_rewards()`、snapshot restore 里 `recalculate_partitioned_rewards_if_active`、feature 变更时 `apply_partitioned_epoch_rewards_config_for_active_features` 重算 `stake_account_stores_per_block`。测试 `test_rewards_computation_and_partitioned_distribution_*`。
- **`block_component_processor`**：Alpenglow 块必须 header →（可选 genesis cert）→ entries → footer；校验 parent_slot 与时钟漂移。Handler：`on_header`(148)、`on_entry_batch`(168)、`on_update_parent`(181)、`on_footer`(338)、`on_alpentick`(230)、`on_final`(245)、`on_marker`(301)；`apply_pending_footer`(525) 推迟落账户、`update_bank_with_footer_fields`(548)。测试 `test_complete_workflow_success`、`test_clock_bounds_*`。
- **`vote_reward` / `epoch_inflation_account_state`**：`calc_vote_rewards_update_vote_states`(405) 消费 `ValidatedRewardCert` + final cert 签名人发放奖励。`EpochInflationAccountState` 存 prev+current epoch 的 `EpochInflationState { max_possible_validator_reward, slots_per_epoch, epoch }`，frozen_abi digest CrSvqX8ZAYxjZ6XoTp9Z1ED6McdnqhXq8zYFWBDkCwJs；PDA `VOTE_REWARD_ACCOUNT_ADDR = [b"vote_reward_account"]` under `alpenglow::id()`。
- **`prioritization_fee_cache`**：RPC 估算优先费；`execute_transaction` 在 commit 后更新。
- **`rent_collector`**：epoch 级 rent 参数；sysvar 更新走 `adjust_sysvar_balance_for_rent`。
- **`reward_epoch_delegated_stakes`**：取代旧 `alpenglow_epoch_type`，供 `inflation_rewards` 计算用。`CalculatedStakePoints` 只保留 `ag_points`（Tower `tower_points` 已移除）。
- **`inflation_rewards`**：`CalculationEnvironment.point_value` → `total_rewards_for_epoch`；`redeem_rewards`/`redeem_stake_rewards`/`calculate_stake_rewards` 签名改为 `reward_epoch_delegated_stakes: &RewardEpochDelegatedStakes`。
- **`validated_reward_certificate`**：`extract_slot` 只检 `reward_slot + NUM_SLOTS_FOR_REWARD == current_slot`（不再检迁移槽）。

---

## 12. runtime-transaction

crate `solana-runtime-transaction`，feature 同样是 `agave-unstable-api`。

`RuntimeTransaction<T>` = 内层交易 + `CachedTransactionMeta`（message hash、是否 simple vote、签名计数、compute budget 细节、instruction data 总长）。

两态（模块文档）：

1. **Statically loaded**：packet → `VersionedTransaction` → sanitize → 包上静态 meta。
2. **Dynamically loaded**：解析 ALT 之后，动态账户列表进入 meta。

`TransactionWithMeta` 给 Bank/SVM：`as_sanitized_transaction()` 只为 Geyser 准备，会分配，热路径不要用。

**新增模块 `transaction_limits`（`1a96ede32f` 从 accounts-db 迁出并公开）**：
- `DEFAULT_TX_ACCOUNT_LOCKS: usize = 64`。
- `TransactionAccountLockLimits { legacy, v0, v1 }` + `fn new(override_limit: Option<usize>, feature_set: &FeatureSet)`：v1 随 feature `increase_tx_v1_account_lock_limit_96`/`_128` 分级 64/96/128；legacy/v0 取 override 或 64。`fn for_version(self, version: TransactionVersion) -> TransactionResult<usize>`。
- `validate_account_locks(account_keys: AccountKeys, tx_account_lock_limit: usize) -> TransactionResult<()>`：账户数超限 → `TooManyAccountLocks`；去重发现重复 → `AccountLoadedTwice`（static + dynamic keys 全部参与）。
- 调用点：`Bank::get_transaction_account_lock_limits()` → `Bank::validate_account_locks_with_results`（private，去重 message hash → `AlreadyProcessed`，再逐笔 `validate_account_locks`）；`prepare_unlocked_batch_with_results` / `prepare_unlocked_batch_from_single_tx` 只保存校验结果，**不加锁**；`prioritization_fee_cache.rs` RPC 估算路径也调 `validate_account_locks`；replay `blockstore_processor.rs` `validate_entry_transactions` 逐笔校验后交给 `schedule_transaction_executions`。

测试：`test_runtime_transaction_static_meta`、`test_runtime_transaction_is_vote_meta`、`test_simd_406_instruction_accounts_limit`、`test_try_into_config_v1_*`（compute unit / heap / loaded accounts 钳制）、`test_get_signature_details_*`；`transaction_limits` 单测覆盖 static/dynamic 组合与重复键。

Bank 侧消费点：`prepare_entry_batch` 用 `RuntimeTransaction::try_create(..., bank, reserved_keys)`；`commit` 用 `message_hash()` / `signature()` / `is_simple_vote_transaction()`。

---

## 13. 关键调用关系表

### 13.1 派生与冻结

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `core/src/replay_stage.rs:ReplayStage::new_bank_from_parent_with_notify` | 调用 | `runtime/src/bank.rs:Bank::new_from_parent_with_options` | 发现新 slot、已知 parent/leader | 得到未插入的 `Bank` | 通知 RPC/geyser；parent 被 freeze |
| `core/src/block_creation_loop.rs` 出块 | 调用 | `BankForksControllerHandle::insert_bank` | Alpenglow 本节点是 leader | `BankWithScheduler` 或 `UnableToInsertStaleBank` | 经 Replay 线程 `BankForks::insert`（verification 模式） |
| `core/src/replay_stage.rs` leader 交接 | 调用 | `update_bank_forks_and_poh_recorder_for_new_tpu_bank` | ReplayStage 判定下一 leader 是自己 | 插入后 `PohController::set_bank` | `insert_with_scheduling_mode(BlockProduction)`，无 timeout listener |
| `runtime/src/bank.rs:Bank::_new_from_parent` | 调用 | `Bank::freeze`、`prepare_for_block_execution` | parent `Arc<Bank>`、新 slot | 新 `Bank` | 共享 AccountsDb；可能跨 epoch 发奖励 |
| `core/src/replay_stage.rs:complete_bank_replay` | 调用 | `BankWithScheduler::wait_for_completed_scheduler` 然后 `Bank::freeze` 或 `freeze_and_verify_bank_hash` | 槽的 shred/entry 处理完 | 冻结后的 hash | hash 不匹配则标死 slot |
| `runtime/src/bank.rs:Bank::freeze` | 调用 | `hash_internal_state`、`AccountsDb::mark_slot_frozen` | 持 `hash` 写锁 | `hash` 不再 default | 发手续费、烧 incinerator、完成 lt hash |

### 13.2 执行

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `ledger/src/blockstore_processor.rs:process_entries` | 调用 | `BankWithScheduler::schedule_transaction_executions` | replay 到 Transactions entry | `Result<()>`；abort 则块失败 | 不加账户锁；tick 延后 register |
| `unified-scheduler-pool/...:DefaultTaskHandler::handle` | 调用 | `runtime/src/transaction_execution.rs:execute_transaction` | scheduler 选出可并行的单笔 tx | 写入 `ResultWithTimings` | 失败 → scheduler abort |
| `transaction_execution.rs:execute_transaction` | 调用 | `Bank::load_execute_and_commit_transactions_with_pre_commit_callback` | single-tx batch | commit 结果；发 vote/status | 单笔 `Err` 即取消 commit |
| `core/src/banking_stage/consumer.rs:execute_and_commit_transactions` | 调用 | `Bank::load_and_execute_transactions`、PoH `record_transactions`、`Committer::commit_transactions` | leader 批次 | 成功则账户已 store | record 失败不 commit；持 `freeze_lock` |
| `Bank::load_and_execute_transactions` | 调用 | `Bank::check_transactions_before_execution`、`TransactionBatchProcessor::load_and_execute_sanitized_transactions` | 已校验 batch | `LoadAndExecuteTransactionsOutput` | Bank 作为 SVM callback 读账户 |
| `Bank::commit_transactions` | 调用 | `Accounts::store_accounts_seq`、`update_stakes_cache`、`StatusCache::insert` | processing_results | `Vec<TransactionCommitResult>` | `is_delta`、计数器、program cache merge |

### 13.3 Fork 管理与后台

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `ReplayStage` 处理 `InsertBank` | 调用 | `BankForks::insert` | parent 仍在、slot 空 | `BankWithScheduler` | 可能安装 scheduler；更新 working |
| 共识 / Votor `enqueue_set_root` | 最终调用 | `BankForks::set_root` | 新 root 的 `Block` | 被 prune 的 banks | squash、snapshot 请求、DropBankService |
| `BankForks::set_root` | 调用 | `SnapshotController::handle_new_roots`、`Bank::squash`、`prune_non_rooted` | root slot、可选 super-majority root | `Vec<BankWithScheduler>` | 更新 SharableBanks.root |
| `SnapshotController::handle_new_roots` | 发送 | `SnapshotRequestSender` | interval 命中或 fastboot | ABS 稍后打包 | 提前拷贝 status cache deltas |
| `Bank::drop` | 回调 | `SendDroppedBankCallback` | 最后一个 Arc 释放 | `(slot, bank_id)` 入队 | ABS `purge_slot` |
| `AggregateCommitmentService` | 写入 | `BlockCommitmentCache` | 新的 vote 快照或 Alpenglow 证书 | RPC 读 Processed/Confirmed/Finalized | 与 BankForks.root 独立 |
| `BlockComponentProcessor::on_footer`（`runtime/src/block_component_processor.rs`） | 校验+暂存 | `validated_reward_certificate.rs:ValidatedRewardCert::try_new`、`validated_block_finalization.rs:ValidatedBlockFinalizationCert::try_from_footer` | footer 携带 skip/notar 奖励证书与 final cert | reward cert 与 final cert input 进 `PendingFooter`，final cert 立即发共识池 | slot 不合法/验签失败 → 整块拒绝 |
| `BlockComponentProcessor::apply_pending_footer` | 落账户 | `vote_reward.rs:calc_vote_rewards_update_vote_states` | slot 结束，交易执行完 | 奖励入账 | final cert 已发共识池 |
| 共识池复用（`core`，Votor） | 已验证证书复用 | `validated_block_finalization.rs:from_validated_slow/_fast` | bls-sigverify 已验证的 Finalize/Notar/FastFinalize 证书 | `ValidatedBlockFinalizationCert` 供 root 判定与奖励 | — |

动态分派：`InstalledSchedulerPool` 运行期唯一生产实现是 `solana_unified_scheduler_pool::SchedulerPool`（Validator 启动时注入）。测试里是 mockall 生成的 `MockInstalledScheduler`。

---

## 14. 类型关系与状态机

### 14.1 类型关系

```mermaid
classDiagram
    class Bank {
        +rc: BankRc
        +status_cache: Arc~RwLock~StatusCache~~
        +transaction_processor: TransactionBatchProcessor
        +stakes_cache: StakesCache
        +epoch_stakes: HashMap~Epoch, VersionedEpochStakes~
        +hash: RwLock~Hash~
        +drop_callback: RwLock~OptionalDropCallback~
        +new_from_parent()
        +freeze()
        +squash()
        +load_and_execute_transactions()
        +commit_transactions()
    }
    class BankRc {
        +accounts: Arc~Accounts~
        +parent: RwLock~Option~Arc~Bank~~~
        +bank_id_generator: Arc~AtomicU64~
    }
    class Accounts {
        +accounts_db: Arc~AccountsDb~
        +store_accounts_seq()
        +load_with_fixed_root()
        +add_root()
    }
    class TransactionBatchProcessor {
        +load_and_execute_sanitized_transactions()
        +global_program_cache
    }
    class BankForks {
        +banks: HashMap~Slot, BankWithScheduler~
        +sharable_banks: SharableBanks
        +scheduler_pool: Option~InstalledSchedulerPoolArc~
        +insert()
        +set_root()
    }
    class SharableBanks {
        +root_bank: Arc~ArcSwap~Bank~~
        +working_bank: Arc~ArcSwap~Bank~~
        +root()
        +working()
    }
    class BankWithScheduler {
        +bank: Arc~Bank~
        +scheduler: RwLock~SchedulerStatus~
        +schedule_transaction_executions()
        +wait_for_completed_scheduler()
    }
    class InstalledScheduler {
        <<trait>>
        +schedule_execution()
        +wait_for_termination()
    }
    class SnapshotController {
        +handle_new_roots()
    }
    class AccountsBackgroundService {
        +handle snapshot and purge
    }
    class BlockCommitmentCache {
        +block_commitment: HashMap
        +commitment_slots: CommitmentSlots
    }

    Bank --> BankRc
    BankRc --> Accounts
    Bank --> TransactionBatchProcessor
    BankForks --> BankWithScheduler
    BankForks --> SharableBanks
    BankWithScheduler --> Bank
    BankWithScheduler --> InstalledScheduler
    BankForks --> SnapshotController
    SnapshotController --> AccountsBackgroundService
    BankForks ..> TransactionBatchProcessor : ForkGraph
    Bank ..> TransactionBatchProcessor : Callback
```

### 14.2 Bank 状态机

```mermaid
stateDiagram-v2
    [*] --> Open: new_from_genesis / new_from_parent / new_from_snapshot
    Open --> Open: register_tick / load_execute / commit
    Open --> FreezeStarted: freeze() 取得 hash 写锁且 hash 仍为 default
    FreezeStarted --> Frozen: hash_internal_state 写入非 default hash
    Frozen --> Frozen: freeze() 幂等
    Frozen --> Rooted: BankForks.set_root → squash
    Open --> Abandoned: 分叉被 prune / clear_bank / sad handover
    Frozen --> Abandoned: prune_non_rooted
    Abandoned --> [*]: Drop → callback → ABS purge_slot
    Rooted --> [*]: 更老的 root 在 AccountsDb 里以 rooted 版本长期存在直到 snapshot/clean
```

补充约束（图里画不下）：

- `Open --new_from_parent--> 子 Bank` 会把 **当前** Bank 推进到 Frozen。
- `Open` 在 `freeze_started` 之后禁止 `commit_transactions` / `register_tick`。
- 有 scheduler 时，`Open → Frozen` 之前必须 `TerminatedToFreeze`。

### 14.3 重放一条 entry 的时序

```mermaid
sequenceDiagram
    participant RS as ReplayStage
    participant PE as process_entries
    participant BWS as BankWithScheduler
    participant USP as PooledScheduler
    participant ET as execute_transaction
    participant SVM as TransactionBatchProcessor
    participant Acc as Accounts

    RS->>PE: entries of slot N
    PE->>BWS: schedule_transaction_executions(tx, task_id)
    BWS->>USP: schedule_execution
    USP->>ET: DefaultTaskHandler.handle
    ET->>SVM: load_and_execute_sanitized_transactions via Bank callback
    SVM->>Acc: get_account_shared_data
    ET->>Acc: store_accounts_seq in commit_transactions
    RS->>BWS: wait_for_completed_scheduler
    RS->>BWS: freeze / freeze_and_verify_bank_hash
```

---

## 15. 测试如何覆盖这些路径

本任务**未运行**测试；以下是静态对照。`runtime/src/bank/tests.rs` 超过 1.3 万行，是行为的主证据源。

### 15.1 派生、freeze、hash、drop

| 测试 | 断言的行为 |
|---|---|
| `test_bank_new` / `test_bank_block_height` / `test_bank_parents` | genesis 与 parent 链 |
| `test_race_register_tick_freeze` | tick 与 freeze 的锁竞态 |
| `test_bank_hash_internal_state*` / `test_hash_internal_state_order` / `test_bank_hash_consistency` | hash 输入与确定性 |
| `test_bank_hash_same_transactions_different_fork` | fork 间 hash 隔离 |
| `test_verify_hash_unfrozen` | 未 freeze 不能 verify |
| `test_bank_squash` / `test_bank_get_account_in_parent_after_squash*` | root 后仍可读 |
| `test_banks_leak` / `test_clean_dropped_unrooted_*` | drop / 未 root 清理 |
| `test_rehash_accounts_unmodified` | rehash 不改账户 |

### 15.2 执行与锁

| 测试 | 断言的行为 |
|---|---|
| `test_two_payments_to_one_party` / `test_one_source_two_tx_one_batch` | 同批冲突与串行结果 |
| `test_one_tx_two_out_atomic_fail` / `_pass` | 指令原子性 |
| `test_detect_failed_duplicate_transactions` / `test_tx_already_processed` / `test_bank_parent_already_processed` | status cache |
| `test_load_and_execute_commit_transactions_*` | 成功/失败/仅收费 |
| `test_commit_noop_transaction_no_fees` | noop 与 fee payer feature |
| `test_nonce_*` | durable nonce |
| `test_execute_transaction_cancels_commit_on_processing_error` | 重放路径遇错不提交 |

### 15.3 BankForks / scheduler / ABS / snapshot / commitment

| 测试 | 文件 | 断言的行为 |
|---|---|---|
| `test_bank_forks_with_set_root` / `_highest_super_majority_root` / `_descendants` / `_ancestors` | `bank_forks.rs` | prune 规则 |
| `test_clear_bank_after_scheduler_wait` | `bank_forks.rs` | 先等调度器再 clear |
| `test_fork_graph` | `bank_forks.rs` | `ForkGraph::relationship` |
| `test_bank_forks_controller_*` | `bank_forks_controller.rs` | 只保留最高 pending root |
| `test_scheduler_*` / `test_schedule_execution_*` | `installed_scheduler_pool.rs` | 终止、pause、abort |
| `test_get_next_snapshot_request` / `test_cmp_snapshot_request_kinds_by_priority` | `accounts_background_service.rs` | 请求优先级 |
| `test_handle_new_roots` / `test_fastboot_snapshot` | `snapshot_controller.rs` | 何时 squash+发送 |
| `test_block_commitment` / `test_get_confirmations` | `commitment.rs` | 2/3 累加 |
| `test_process_entries_*` | `ledger/src/blockstore_processor.rs` | 真正的 `process_entries` |
| `core/tests/unified_scheduler.rs` | core | prune + DropBankService |

### 15.4 Alpenglow 状态与证书（本基准新增）

| 测试 | 文件 | 断言的行为 |
|---|---|---|
| `test_verify_final_cert_valid`（L492） / `test_verify_final_cert_insufficient_stake`（L646） | `validated_block_finalization.rs` | final cert 通过/失败（stake 不足）校验 |
| `test_slow_finalization_signers_include_notarize_and_finalize_signers`（L588） | `validated_block_finalization.rs` | 慢速路径签名人 = notarize ∪ finalize |
| `validate_try_new`（L290） | `validated_reward_certificate.rs` | skip/notar 聚合签名校验与 validators 集合 |
| `calculate_and_pay_sets_root_slot_for_signer_in_final_cert`（L738） / `calculate_and_pay_uses_reward_slot_vote_when_signer_absent_from_final_cert`（L808） | `block_component_processor/vote_reward.rs` | final cert 签名人与 reward cert 投票者的奖励归属 |
| `test_bank_forks_controller_keeps_highest_pending_set_root`（L233） / `test_set_root_command_matches_frozen_bank`（L277） | `bank_forks_controller.rs` | Alpenglow root 入口的 enqueue/消费语义 |

### 15.5 覆盖缺口（推断）

- `process_entries` 的生产调用链在 `ledger` + `ReplayStage`，runtime crate 内没有端到端「shred → Bank hash」测试。
- BankingStage 与 `execute_batch` 两条 commit 路径的配置差异（`strict_nonce_size_check`、`drop_noop_transactions`）主要靠各自 crate 的测试，缺少一份对照矩阵。
- `Drop for Bank` 无 callback 时同步 `purge_slot` 只在测试中出现；生产误装 callback 的后果靠代码阅读保证。
- Owner 从 stake/vote 改走时 stakes cache 驱逐仍是 TODO。

---

## 16. 源码阅读建议顺序

1. `runtime/src/bank.rs` 模块文档（生命周期）→ `struct Bank` 字段 → `new_from_parent` → `freeze` → `hash_internal_state` → `Drop`。
2. `bank/tests.rs`：`test_bank_parents`、`test_tx_already_processed`、`test_bank_hash_internal_state`、`test_bank_squash`。
3. `transaction_execution.rs:execute_transaction` 与 `Bank::load_and_execute_transactions` / `commit_transactions`。
4. `ledger/src/blockstore_processor.rs:process_entries`（看清它不在 runtime）。
5. `installed_scheduler_pool.rs`（trait + `BankWithScheduler`）→ `unified-scheduler-pool/src/lib.rs` 的 `DefaultTaskHandler`（点到为止，细节归文档 22）。
6. `validated_block_finalization.rs`（最终化证书校验与共识池复用）与 `validated_reward_certificate.rs`（投票奖励证书提取与 BLS 校验）。
7. `bank_forks.rs`：`insert`、`set_root`、`prune_non_rooted` 的 ASCII 图 → 对应三个测试。
8. `bank_forks_controller.rs` + ReplayStage 里对 `InsertBank` 的 match。
9. `core/src/banking_stage/consumer.rs:execute_and_commit_transactions`（leader 与 replay 的差异）。
10. `commitment.rs` + `core/src/commitment_service.rs` 的更新函数。
11. `snapshot_controller.rs` + `accounts_background_service.rs` 主循环。
12. `stakes.rs` / `epoch_stakes.rs` / `status_cache.rs` / `runtime_config.rs` / `runtime-transaction/src/runtime_transaction.rs` / `transaction_limits.rs`。
13. 对照 [20-AccountsDB账户存储.md](20-AccountsDB账户存储.md) 的 `Accounts` API 与 [22-SVM程序执行.md](22-SVM程序执行.md) 的 `TransactionBatchProcessor`。

---

## 17. 重新实现检查清单

协议必须保持：

- [ ] `Bank` 是 slot 视图：共享底层存储，用 `ancestors` + `(slot, bank_id)` 选版本。
- [ ] `new_from_parent` 先 freeze parent；子 bank 继承 capitalization / tx count，本 slot signature_count 从 0 计。
- [ ] freeze 幂等；hash = `hashv(parent_hash, signature_count, last_blockhash, accounts_lt_hash [, hard_fork])`。
- [ ] 已 freeze 禁止 commit 与 register_tick。
- [ ] 同一祖先链上已处理的 message hash 不得再处理。
- [ ] Epoch 边界奖励计算确定性；发放可以跨 slot 分区。
- [ ] Root 之后 `add_root`；非 root 且非「保留的 super-majority 祖先」必须可 purge。
- [ ] 重放路径：交易失败则块失败（不 commit 后续状态）。
- [ ] Leader 路径：只有 PoH 记录成功的交易才 commit；用 `hash` 读写锁与 freeze 互斥。

组件与调用顺序：

- [ ] 实现 `Accounts` 外观：`load_with_fixed_root` / `store_accounts_seq` / `add_root` / `purge_slot`（**账户锁由 unified scheduler 管理，不在 Accounts 接口**）。
- [ ] 实现 SVM callback：Bank 提供读账户、epoch stake、precompile。
- [ ] 重放：`process_entries` → scheduler → `execute_transaction` → freeze。
- [ ] 出块：scheduler 已保证无写冲突 → load_and_execute → freeze_lock → record → commit（无 Bank 层加/解锁）。
- [ ] `BankForks` 维护 descendants、SharableBanks、insert 唯一 slot。
- [ ] 写 BankForks 的非 Replay 线程必须走 controller。
- [ ] `set_root` 触发 squash + 可选 snapshot 请求 + prune；在写锁外 drop 带 scheduler 的 bank。
- [ ] ABS：消费 drop 队列、按优先级做 snapshot、clean 不超过下一 snapshot slot。
- [ ] `BlockCommitmentCache` 由独立聚合线程更新；RPC commitment 三个档位映射正确。

验收（客观）：

- [ ] `test_bank_hash_consistency` 及 hash 相关单测在固定 genesis 下输出不变。
- [ ] `test_tx_already_processed` 与 `test_bank_parent_already_processed` 通过。
- [ ] `test_bank_forks_with_highest_super_majority_root` 的保留/删除集合与文档 ASCII 表一致。
- [ ] `test_execute_transaction_cancels_commit_on_processing_error`：处理错误后账户不变。
- [ ] `test_race_register_tick_freeze`：无丢失 tick、无 freeze 后 commit。
- [ ] ledger `test_process_entries_asserts_installed_scheduler`：无 scheduler 时有交易会崩。
- [ ] 教学实现若跳过 unified scheduler，必须在文档中声明：重放将退回单线程 `execute_transaction`，且不能与生产节点互操作并发行为（但 hash 仍应一致）。

可以替换：

- 调度器实现（只要 `InstalledScheduler` 契约不变）。
- AccountsDb 引擎。
- Snapshot 文件格式（只要 `SnapshotRequest` / `BankFieldsToSerialize` 能往返）。
- Commitment 聚合算法的内部循环，只要 2/3 阈值与三个 commitment 档位对外不变。
