# 19 Ledger 与 Blockstore

> 状态：已复核（HEAD 对齐）
> 基准提交：`cce236efca337cc2cc1590503a9ff66304c11878`
> 复核日期：2026-12-17（对照 `adrian @ cce236efca337cc2cc1590503a9ff66304c11878` 重核）
> 上一版基准：`a949e797668070e5493bca693c5f1e9fced8b161`
> 工作区：clean
> 源码范围：`ledger/src/**`，重点 `ledger/src/blockstore.rs`、`ledger/src/blockstore_db.rs`、`ledger/src/blockstore_meta.rs`、`ledger/src/blockstore_options.rs`、`ledger/src/blockstore_processor.rs`、`ledger/src/blockstore/column.rs`、`ledger/src/blockstore/blockstore_purge.rs`、`ledger/src/blockstore/cleanup_service.rs`、`ledger/src/shred/**`、`ledger/src/shredder.rs`、`ledger/src/leader_schedule_cache.rs`、`ledger/src/bank_forks_utils.rs`、`ledger/src/entry_notifier_service.rs`
> 生成方式：静态分析，未运行测试
> 交叉引用：[06-数据模型持久化与状态机.md](06-数据模型持久化与状态机.md)、[14-TVU重放修复与窗口.md](14-TVU重放修复与窗口.md)、[18-Turbine广播.md](18-Turbine广播.md)、[21-Runtime与Bank.md](21-Runtime与Bank.md)、[24-快照与启动引导.md](24-快照与启动引导.md)

## 快速摘要

### 架构总览（模块与依赖）

`solana-ledger` 是验证节点的**账本碎片层**：它不保存账户状态（那是 AccountsDb / `Bank`，见 [21](21-Runtime与Bank.md)），只保存「某个 slot 的 shred 字节、slot 图元数据、以及 RPC 需要的交易/区块旁路索引」。磁盘后端是 RocksDB，目录固定为账本路径下的 `rocksdb/`（`BLOCKSTORE_DIRECTORY_ROCKS_LEVEL`）。

依赖方向必须保持：

```text
core::Validator / ReplayStage / WindowService / BroadcastStage
        ↓
ledger::{Blockstore, blockstore_processor, Shredder, LeaderScheduleCache}
        ↓
runtime::Bank / BankForks          （重放时写账户状态）
        ↓
accounts-db / snapshots            （启动时由 bank_forks_utils 加载）
```

crate 入口 `ledger/src/lib.rs` 用 `#![cfg(feature = "agave-unstable-api")]` 守门；`shredder` 是 `mod shredder`（私有），对外经 `ledger/src/shred.rs` 再导出 `Shredder` / `ReedSolomonCache`。

### 核心调用序列（逐步逻辑）

两条必须同时成立的路径：

**A. 运行期 ingest（TVU / 本机 leader）**

1. `core/src/window_service.rs` 把已验签 shred 交给 `Blockstore::insert_shreds_at_location_handle_duplicate`（外端）；本机出块走 `insert_shreds_for_bank`，**不做** erasure recovery（无 `ShredRecoveryContext`）。
2. `do_insert_shreds` 持 `insert_shreds_lock`，按 data/code 分别写入 CF，更新 `SlotMeta` / `Index` / `ErasureMeta` / `MerkleRootMeta`。
3. slot 变满时 `send_signals` 发出 completed slot；`consumed` 前进时发出 replay wake-up。
4. `ReplayStage` 被 `ledger_signal_receiver` 唤醒后，用 `confirm_slot` 从 Blockstore 取 `BlockComponent`，把 entry 调度进 `Bank`。

**B. 启动重放（snapshot/genesis 之后）**

1. `core/src/validator.rs` 打开 Blockstore，并行 `try_load_bank_forks_from_snapshot`（见 [24](24-快照与启动引导.md)）。
2. `process_blockstore_from_root` 从当前 root `Bank` 出发，沿 `SlotMeta.next_slots` 只重放 **full** slot。
3. 每个 slot：`confirm_slot` → `process_entries` → `Bank::schedule_transaction_executions` → `freeze_and_verify_bank_hash`。
4. 发现 cluster supermajority root（Votor 产生的 root，不再用 `supermajority_root_from_vote_accounts`）后 `BankForks::set_root`，并把新 root 写回 `cf::Root`。

### 易错点与边界条件

- **`AccessType::ReadOnly` 是打开瞬间的静态快照**，看不到 Primary 之后的写入；测试 `test_process_blockstore_with_custom_options` 因此在只读路径里重新 `open`（验证器启动会再次以 Primary 打开）。
- **`is_trusted=true` 会跳过重复/完整性检查**。本机 leader 插入用它；网络 shred 必须 `false`。
- **completed slot 信号只对 `BlockLocation::Original` 发出**；alternate 列（Alpenglow block-id repair）不唤醒 replay。
- **`completed_slots_senders` 有界 `100_000`，满了只打 `blockstore_error` datapoint，不阻塞插入**。`new_shreds_signals` 容量为 1（`MAX_REPLAY_WAKE_UP_SIGNALS`），满了 `try_send` 丢弃。
- **`purge_slots` 默认不修 `next_slots` 链**；修链要用 `purge_slots_cleanup_chaining`。`set_max_expired_slot` 只能按时间向前推进，不能和 hard-fork 删未来 slot 混用。
- **slot 0 没有 BlockMarker**；`confirm_slot` 对 genesis 跳过 `BlockComponentProcessor` 校验。
- **`process_entries` 要求 Bank 已安装 unified scheduler**；slot 0 是 tick-only，测试里必须先 `install_scheduler_pool`。
- **Shredder 的 parent 偏移是 `u16`**：`slot - parent_slot > u16::MAX` 直接 `InvalidParentSlot`。
- **SIMD-0504**：data shred 先入 `deferral` 模块延迟队列，待 FEC 组通过 `Enforce` 模式验证（chained merkle root + 奇偶校验）后再写入。`FecValidationMode::{Skip, Observe, Enforce}` 决定是否强制阻塞 replay。
- **Recovery worker** 独立线程 `solWinRecover`（`WindowService::start_window_recovery_thread`）处理 `ShredRecoveryTask`，产出 `RecoveredShredBatch` 经 `recovered_sender` 回主插入路径；重试结果若过期（`is_obsolete()`）则丢弃。
- **FEC 动作计算重构**：`blockstore.rs::fec_set_actions` 替代 `ErasureMeta::should_recover_shreds`；`can_rebuild`/`just_crossed_recovery_threshold`/`recover_missing_data_shreds`/`run_fec_checks` 四元组。
- **ParentInfo 替代 UpdateParent 解析**：`blockstore.rs::ParentInfo`、`maybe_parse_update_parent`、`parse_parent_info`、`check_parent_info`；`has_update_parent()` 与 `replay_fec_set_index` 搬进 `ParentInfo` 与 `SlotMetaV3`。
- **SlotMetaV3 字段扩展**：`blockstore_meta.rs::SlotMetaV3` 新增 `parent_block_id: BlockId`、`replay_fec_set_index: u32`（V2 兼容靠 `DefaultOnEmptyRead`）。
- **DoubleMerkleMeta 计算与 CF**：`blockstore.rs::compute_double_merkle_meta_for_newly_completed_slots`、`column.rs::DoubleMerkleMeta` 新 CF，键 `slot(8) || location`；叶子 = `hashv(parent_slot || parent_block_id || fec_set_count)`。
- **broadcast_stage 迁移**：`turbine/src/broadcast_stage.rs` 从 `core/` 移至 `turbine/` crate；`insert_shreds_for_bank` 调用点：votor/event_handler、rpc/pubsub、replay_stage/tests。
- **SIMD-0340 chained merkle 一致性** 融入 FEC 验证路径（`run_fec_checks` 分支）；旧独立函数 `check_chained_merkle_root_consistency` 已移除。
- **MigrationStatus / vote_only / check_chained_block_id / AlpenglowMigrationTransition 清除**：7f5f80786a 等提交；启动重放不再有 migration 分支；root 由 Votor 直接持久化。
- **新增测试族**：`blockstore/tests.rs`：`test_async_recovery`、`test_fec_set_check_*`、`test_fec_set_actions` 等，覆盖 async recovery、adversarial parity、threshold gating、validation modes.

---

## 目录

- [1. Why：账本层要解决什么](#1-why账本层要解决什么)
- [2. 给新手的对象模型](#2-给新手的对象模型)
- [3. crate 地图与打开选项](#3-crate-地图与打开选项)
  - [3.4 已移除能力与搬家对照](#34-已移除能力与搬家对照)
- [4. RocksDB column family](#4-rocksdb-column-family)
- [5. SlotMeta 状态机](#5-slotmeta-状态机)
- [6. Shred 与 Shredder 编码](#6-shred-与-shredder-编码)
- [7. insert shred 完整调用链](#7-insert-shred-完整调用链)
- [8. completed slot 与 replay 信号](#8-completed-slot-与-replay-信号)
- [9. purge、root 与 cleanup](#9-purgeroot-与-cleanup)
- [10. blockstore_processor：把 entry 重放到 Bank](#10-blockstore_processor把-entry-重放到-bank)
- [11. LeaderScheduleCache](#11-leaderschedulecache)
- [12. 启动：bank_forks_utils 与 Validator](#12-启动bank_forks_utils-与-validator)
- [13. EntryNotifier](#13-entrynotifier)
- [14. 测试证据](#14-测试证据)
- [15. 重新实现检查清单](#15-重新实现检查清单)
- [16. 源码阅读建议顺序](#16-源码阅读建议顺序)

---

## 1. Why：账本层要解决什么

Solana 的区块不是「一个文件里的完整 block」。Leader 把一个 slot 的 `Entry`（或 Alpenglow 的 `BlockComponent`）切成 MTU 大小的 **shred**，用 Reed-Solomon 做 32:32 FEC，经 Turbine 广播（见 [18](18-Turbine广播.md)）。接收端必须在以下约束下工作：

1. **乱序、重复、缺失、恶意**：同一 `(slot, index, shred_type)` 可能出现两个不同 payload（duplicate leader）。
2. **必须能局部修复**：拿到足够 coding shred 就能恢复缺失 data shred，不必等完整区块。
3. **必须能增量重放**：只要从 index 0 起有一段连续 data shred，就可以开始执行，不必等 slot 变满。
4. **必须能重启**：进程崩溃后，从 snapshot 的 root `Bank` + Blockstore 里尚未 root 的 full slot 继续重放（见 [24](24-快照与启动引导.md)）。
5. **磁盘必须有界**：root 推进后，旧 shred 按 FIFO 删；交易状态列没有 slot 主键，靠 compaction filter。

Blockstore 就是这五件事的持久化实现。`Bank` 是某个 slot 的可执行状态视图；Blockstore 是「如何把网络碎片还原成可重放 entry」的仓库。两者的关系见 [06](06-数据模型持久化与状态机.md) 与 [21](21-Runtime与Bank.md)。

---

## 2. 给新手的对象模型

先记住这张图，后面所有函数都落在其中某一层。

```mermaid
flowchart TB
    subgraph net [网络平面]
        Turbine["turbine BroadcastStage / RetransmitStage"]
        Window["core WindowService"]
        Replay["core ReplayStage"]
    end

    subgraph ledger [ledger crate]
        Shredder["Shredder / merkle::make_shreds_from_data"]
        BS["Blockstore"]
        Processor["blockstore_processor"]
        LSC["LeaderScheduleCache"]
    end

    subgraph persist [RocksDB rocksdb/]
        CFs["24 个 column family"]
    end

    subgraph runtime [runtime]
        Bank["Bank / BankForks"]
    end

    Turbine --> Shredder
    Shredder --> BS
    Window --> BS
    BS --> CFs
    BS -->|"ledger_signal / completed_slots"| Replay
    Replay --> Processor
    Processor --> Bank
    Processor --> LSC
    LSC --> Bank
```

术语（不要混用）：

| 词 | 代码实体 | 含义 |
|---|---|---|
| shred | `shred::Shred` | 一片 MTU 大小的账本碎片；`ShredData` 或 `ShredCode` |
| FEC set / erasure set | `ErasureSetId` | 一组 32 data + 32 coding shred，共享同一个 merkle root |
| data complete | `ShredFlags::DATA_COMPLETE_SHRED` | 这一片是某个 `Vec<Entry>` / `BlockComponent` 的最后一片 |
| last in slot | `ShredFlags::LAST_SHRED_IN_SLOT` | 同时意味着 DATA_COMPLETE；给出 `SlotMeta.last_index` |
| consumed | `SlotMeta.consumed` | 从 index 0 起连续已收到的 shred 个数；也是第一个空洞的下标 |
| received | `SlotMeta.received` | 已见到的最高 shred index + 1 |
| full | `SlotMeta::is_full` | `consumed == last_index + 1` |
| connected | `ConnectedFlags::CONNECTED` | 自己 full，且祖先链连到某个 root |
| root | `cf::Root` + `Blockstore.max_root` | 不可逆的主叉槽；其下可以 purge |
| dead | `cf::DeadSlots` | 节点认为永远无法合法重放的 slot |
| orphan | `cf::Orphans` | 还不知道 parent 的 slot |
| completed data set | `CompletedDataSetInfo` | 一段可反序列化成 `BlockComponent` 的连续 data shred |
| Original / Alternate | `BlockLocation` | 主列 vs Alpenglow 按 `block_id` 修来的另一版本 |

---

## 3. crate 地图与打开选项

### 3.1 文件职责

| 路径 | 职责 |
|---|---|
| `ledger/src/lib.rs` | 模块清单；`shredder` 私有，`shred` 公开 |
| `ledger/src/blockstore.rs` | `Blockstore` 主体：open、insert、读 entry、root、信号 |
| `ledger/src/blockstore_db.rs` | `Rocks` 封装：open CF、write batch、compaction filter |
| `blockstore/column.rs` | 每个 CF 的名字、键编码、TypedColumn/ProtobufColumn |
| `ledger/src/blockstore_meta.rs` | `SlotMeta`、`Index`、`ErasureMeta`、`MerkleRootMeta`、`BlockLocation` |
| `ledger/src/blockstore_options.rs` | `AccessType`、`BlockstoreOptions`、压缩、cleanup 策略 |
| `ledger/src/blockstore/blockstore_purge.rs` | `purge_slots` / Exact vs CompactionFilter |
| `blockstore/cleanup_service.rs` | 后台 FIFO 清理线程 `solBstoreClean` |
| `ledger/src/blockstore/error.rs` | `BlockstoreError` |
| `ledger/src/blockstore_processor.rs` | 启动/运行期把 slot 重放到 `Bank` |
| `ledger/src/shred.rs` + `shred/**` | 线格式、merkle、FEC、filter、wire |
| `ledger/src/shredder.rs` | `Shredder`：entry → shred；`deshred` |
| `ledger/src/leader_schedule_cache.rs` | epoch → leader 列表，最多缓存 10 个 epoch |
| `ledger/src/bank_forks_utils.rs` | genesis / snapshot 装 `BankForks` |
| `ledger/src/entry_notifier_interface.rs` / `ledger/src/entry_notifier_service.rs` | 重放时把 entry/footer 转给 Geyser |
| `ledger/src/ancestor_iterator.rs` / `ledger/src/rooted_slot_iterator.rs` / `ledger/src/next_slots_iterator.rs` | slot 图遍历 |
| `ledger/src/sigverify_shreds.rs` | shred 验签（CPU/GPU）；TVU 热路径调用 |
| `bigtable_*.rs` | 历史归档上传/删除；不在本篇热路径 |

### 3.2 `AccessType` 与 `BlockstoreOptions`

定义在 `ledger/src/blockstore_options.rs`：

```text
pub enum AccessType {
    Primary,                  // 读写；整个进程只能有一个 Primary
    PrimaryForMaintenance,    // 读写，但关闭 RocksDB 自动 compaction
    ReadOnly,                 // 只读；打开瞬间的静态视图；可多进程
}
```

打开时 `Rocks::open`（`ledger/src/blockstore_db.rs`）的真实分支：

| `AccessType` | RocksDB API | 自动 compaction | 是否必须打开全部 CF |
|---|---|---|---|
| `Primary` | `DB::open_cf_descriptors` | 开（`should_disable_auto_compactions` 为 false） | 是；未知 CF 也要打开 |
| `PrimaryForMaintenance` | 同上 | **关** | 是 |
| `ReadOnly` | `DB::open_cf_descriptors_read_only(..., error_if_log_file_exists=false)` | 关 | 否（`must_open_all_column_families` 对 ReadOnly 返回 false） |

`BlockstoreOptions::default()`：`access_type = Primary`，`recovery_mode = None`，压缩 `None`。WAL 恢复模式 `BlockstoreRecoveryMode` 直接映射到 RocksDB `DBRecoveryMode`（`tolerate_corrupted_tail_records` / `absolute_consistency` / `point_in_time` / `skip_any_corrupted_record`）。非法字符串会 `panic!`。

`Blockstore::open(path)` = `do_open(path, BlockstoreOptions::default())`。真实路径是 `ledger_path/rocksdb`。打开后从 `cf::Root` 倒序迭代得到 `max_root`（没有 root 则为 0）。

验证节点生产路径：`core/src/validator.rs` 用 `Blockstore::open_with_options(ledger_path, config.blockstore_options.clone())`。ledger-tool、只读 RPC 辅助进程用 `ReadOnly`。

打开后的废弃 CF 清理：若磁盘上仍有 `program_costs` 或 `transaction_status_index`，Primary 打开时 `drop_cf`。这两个名字在 `ledger/src/blockstore/column.rs` 里是 `DEPRECATED_*` 常量。

### 3.3 打开与信号注册

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `ledger/src/blockstore.rs` · `Blockstore.open` +52 (L781) | 调用 | `do_open(..., BlockstoreOptions::default())` | 账本目录 | `Blockstore` | 创建 `rocksdb/`；读 `cf::Root` 填 `max_root` |
| `Blockstore::open_with_signal` | 调用 | `open_with_options` + 三个 `add_*_signal` | 同上 | `BlockstoreSignals` | 注册容量 1 的 replay 信号、容量 `100_000` 的 completed slots、容量 `4096` 的 UpdateParent |
| `core/src/validator.rs` 加载账本 | 调用 | `open_with_options` 然后 `add_new_shred_signal` / `add_update_parent_signal` | `ValidatorConfig.blockstore_options` | 把 `ledger_signal_receiver` 交给 ReplayStage | completed slots 信号由 TVU 稍后 `add_completed_slots_signal` |
| `core/src/tvu.rs:Tvu::new` | 调用 | `blockstore.add_completed_slots_signal` | 新建 bounded channel | `completed_slots_receiver` 交给 `BlockIdRepairService` | 与 WindowService 共享同一 `Arc<Blockstore>` |
| `ledger/src/blockstore_db.rs` · `Rocks.open` +0 (L100) | 调用 | `DB::open_cf_descriptors` 或 `open_cf_descriptors_read_only` | `AccessType` | `Rocks` | Primary 会 drop 废弃 CF；然后 `configure_compaction` |

`Blockstore::is_primary_access()` 把 `Primary` 与 `PrimaryForMaintenance` 都当成可写。processor 在只读模式下**不会** `set_roots` / `insert_bank_hash` / `set_dead_slot`。

---

### 3.4 已移除能力与搬家对照

对旧版引用的 9 条路径与关键模块逐一做当前 HEAD 代码实核的真伪判定与替代关系说明：

1. `ledger/src/blockstore_db.rs`：**存在且未变（SAME）**。写批逻辑自始在 `ledger/src/blockstore_db.rs`（`struct WriteBatch` L543、`impl WriteBatch` L580-596、`LedgerColumn::batch`）。
2. `ledger/src/blockstore_meta.rs`：**存在且变更（CHANGED +15/−108）**。废弃了 `ErasureMeta::fec_set_index`、`ErasureMeta::data_shreds_indices` 与 `ErasureMeta::should_recover_shreds` 等方法；引入了 `DoubleMerkleMeta` 列与 `SlotMetaV3` 扩展。
3. `ledger/src/blockstore_options.rs`：**存在且未变（SAME）**。`AccessType`、`BlockstoreCleanupStrategy` 等清理与访问选项保持不变。
4. `ledger/src/blockstore_metrics.rs`：**存在且变更（CHANGED +42/−2）**。扩展了 Blockstore 告警指标与数据点采集上报。
5. `ledger/src/blockstore_write_batch_limits.rs`：**不存在，且本仓全史零记录**（陈旧误引用，无内容可迁移）；写批逻辑自始在 `ledger/src/blockstore_db.rs`（`struct WriteBatch` L543）。
6. `ledger/src/blockstore_cleanup_service.rs`：**已搬家**。由 68dd0ef62e (#14273) 移动至 `ledger/src/blockstore/cleanup_service.rs`。
7. `core/src/blockstore_processor.rs`：**不存在，全史零记录**。真实路径自始为 `ledger/src/blockstore_processor.rs`（6384 行，CHANGED +924/−919）。
8. `core/src/blockstore_utils.rs`：**不存在，全史零记录**；`ledger/src/blockstore_utils.rs` 在全仓亦零记录，该模块在全仓从未存在。
9. `core/src/repair/standard_reply.rs`：**不存在，全史零记录**。修复应答处理器真实路径为 `core/src/repair/standard_repair_handler.rs`。

线程池替代关系说明：
- `ledger/src/thread_pool.rs` 已物理删除（c39ec54ee0 #16416），已由通用工组线程池 `agave_worker_pool::WorkerPool` 全面替代（在 `ledger/src/shred/filter.rs:558 pub type RetransmitSender = Arc<agave_worker_pool::WorkerPool<ShredBatch>>`）。

---
### 3.5 新增核心能力（本区间）

本基准区间（a949e79766..cce236efca，103 提交）新增的关键能力清单，供后续文档同步对照：

| 能力 | 关键文件/符号 | 说明 |
|---|---|---|
| **Shred 延迟插入** | `ledger/src/blockstore.rs::mod deferral`、 `ShredInsertionState`、`DeferredDataShreds`、 `ShredRecoveryWork` | Data shred 先入延迟队列，等 FEC 组通过 SIMD-0504 验证后再落盘；`FecValidationMode` 三档（Skip/Observe/Enforce）控制阻塞力度 |
| **Recovery worker 线程化** | `core/src/window_service.rs::start_window_recovery_thread`、`ShredRecoveryTask`、`RecoveredShredBatch`、`RECOVERY_PUBLICATION_BATCH_SIZE` | 独立线程 `solWinRecover` 消费 `ShredRecoveryTask`，产出重建 shred 回主插入路径；结果过期即丢弃（`is_obsolete()`） |
| **FEC 动作计算重构** | `blockstore.rs::fec_set_actions` | 替代 `ErasureMeta::should_recover_shreds`；`can_rebuild`/`just_crossed_recovery_threshold`/`recover_missing_data_shreds`/`run_fec_checks` 四元组 |
| **ParentInfo 替代 UpdateParent 解析** | `blockstore.rs::ParentInfo`、`maybe_parse_update_parent`、`parse_parent_info`、`check_parent_info` | `has_update_parent()` 与 `replay_fec_set_index` 搬进 `ParentInfo` 与 `SlotMetaV3` |
| **SlotMetaV3 字段扩展** | `blockstore_meta.rs::SlotMetaV3` | 新增 `parent_block_id: BlockId`、`replay_fec_set_index: u32`（V2 兼容靠 `DefaultOnEmptyRead`） |
| **DoubleMerkleMeta 计算与 CF** | `blockstore.rs::compute_double_merkle_meta_for_newly_completed_slots`、`column.rs::DoubleMerkleMeta` | 新 CF，键 `slot(8) || location`；叶子 = `hashv(parent_slot || parent_block_id || fec_set_count)` |
| **broadcast_stage 迁移** | `turbine/src/broadcast_stage.rs` | 从 `core/` 移至 `turbine/` crate；`insert_shreds_for_bank` 调用点：votor/event_handler、rpc/pubsub、replay_stage/tests |
| **SIMD-0340 chained merkle 一致性** | 融入 FEC 验证路径（`run_fec_checks` 分支） | 旧独立函数 `check_chained_merkle_root_consistency` 已移除 |
| **MigrationStatus / vote_only / check_chained_block_id / AlpenglowMigrationTransition 清除** | 7f5f80786a 等提交 | 启动重放不再有 migration 分支；root 由 Votor 直接持久化 |
| **新增测试族** | `blockstore/tests.rs`：`test_async_recovery`、`test_fec_set_check_*`、`test_fec_set_actions` 等 | 覆盖 async recovery、adversarial parity、threshold gating、validation modes |

---

## 4. RocksDB column family


CF 名称全部来自 `ledger/src/blockstore/column.rs` 的 `ColumnName::NAME`，打开清单来自 `ledger/src/blockstore_db.rs:Rocks::cf_descriptors` / `columns()`（正好 24 个）。**不要凭文件名臆造。**

### 4.1 插入热路径（shred 与 slot 图）

| CF 名 | 类型 | 键 | 值 | 用途 |
|---|---|---|---|---|
| `data_shred` | `columns::ShredData` | `(Slot, shred_index: u64)` big-endian | `Vec<u8>` payload | 数据 shred 字节 |
| `code_shred` | `columns::ShredCode` | 同 data_shred | `Vec<u8>` | 编码 shred 字节 |
| `meta` | `columns::SlotMeta` | `Slot` | `SlotMeta`（当前 V3） | consumed/received/last_index/parent/next_slots/connected |
| `index` | `columns::Index` | `Slot` | `Index`（data/coding `ShredIndex`） | 哪些 shred 下标已存在 |
| `erasure_meta` | `columns::ErasureMeta` | `(Slot, fec_set_index: u64)` | `ErasureMeta` | FEC 配置，决定能否恢复 |
| `merkle_root_meta` | `columns::MerkleRootMeta` | `(Slot, fec_set_index: u32)` | `MerkleRootMeta` | 该 FEC 的 merkle root 与首片信息 |
| `double_merkle_meta` | `columns::DoubleMerkleMeta` | `(Slot, BlockLocation)` | `DoubleMerkleMeta` | slot 完成后，各 FEC merkle root + parent 组成的二次 merkle |
| `orphans` | `columns::Orphans` | `Slot` | `bool` | 尚无 parent 的 slot；有 parent 后删除 |
| `duplicate_slots` | `columns::DuplicateSlots` | `Slot` | `DuplicateSlotProof`（两片冲突 payload） | 同一 index 出现两个不同 shred |

### 4.2 Alpenglow 备用块（block-id repair）

| CF 名 | 类型 | 键 | 值 | 用途 |
|---|---|---|---|---|
| `alt_data_shred` | `AlternateShredData` | `(Slot, block_id: Hash, shred_index)` | payload | 备用版本的 data shred |
| `alt_meta` | `AlternateSlotMeta` | `(Slot, block_id)` | `SlotMeta` | 备用版本的 slot 元数据 |
| `alt_index` | `AlternateIndex` | `(Slot, block_id)` | `Index` | 备用版本 shred 位图 |
| `alt_merkle_root_meta` | `AlternateMerkleRootMeta` | `(Slot, block_id, fec_set_index)` | `MerkleRootMeta` | 备用版本 FEC merkle |

`BlockLocation::Original` 走主列；`BlockLocation::Alternate { block_id }` 走 alt 列。coding shred **只允许** Original（`attempt_shred_insertion` 里 `debug_assert`）。`handle_chaining` 也只对 Original 做 parent/child 链接。

### 4.3 区块状态（共识 / 重放结果）

| CF 名 | 类型 | 键 | 值 | 用途 |
|---|---|---|---|---|
| `root` | `columns::Root` | `Slot` | `bool` | 已 finalized 的主叉槽 |
| `dead_slots` | `columns::DeadSlots` | `Slot` | `bool` | 无法重放；ledger-tool `--remove-dead-slot` 可解开 |
| `bank_hashes` | `columns::BankHash` | `Slot` | `FrozenHashVersioned` | frozen bank hash；可带 `is_duplicate_confirmed` |
| `optimistic_slots` | `columns::OptimisticSlots` | `Slot` | `OptimisticSlotMetaVersioned` | 乐观确认的 (hash, timestamp) |

### 4.4 RPC / 交易旁路索引

| CF 名 | 类型 | 键 | 值 | 用途 |
|---|---|---|---|---|
| `transaction_status` | `TransactionStatus` | `(Signature, Slot)` | protobuf `TransactionStatusMeta` | `getTransaction` |
| `address_signatures` | `AddressSignatures` | `(Pubkey, Slot, tx_index, Signature)` | `AddressSignatureMeta` | `getSignaturesForAddress` |
| `transaction_memos` | `TransactionMemos` | `(Signature, Slot)` | `String` | 交易备忘 |
| `rewards` | `Rewards` | `Slot` | protobuf `Rewards` | 区块奖励 |
| `blocktime` | `Blocktime` | `Slot` | `UnixTimestamp` | 区块时间 |
| `block_height` | `BlockHeight` | `Slot` | `u64` | 区块高度 |
| `perf_samples` | `PerfSamples` | `Slot` | `PerfSample` | `getRecentPerformanceSamples` |

这三列 **键不以 Slot 为主索引**：`transaction_status`、`transaction_memos`、`address_signatures`。`should_enable_cf_compaction` 只对它们打开 periodic compaction（一天一次，`PERIODIC_COMPACTION_SECONDS = 86400`），用 `PurgedSlotFilter` 按 `oldest_slot` 丢弃过期键。压缩（若配置了）目前只给 `transaction_status` 开（`should_enable_compression`）。

### 4.5 键编码要点

- Slot 列：8 字节 big-endian，便于 `delete_range_cf`。
- shred：`slot(8) || index(8)`.
- alt shred：`slot(8) || block_id(32) || index(8)`.
- `double_merkle_meta`：`slot(8) || location.as_bytes()`；`location` 为 `BlockLocation`（Original/Alternate），Original 的 hash 为 `Hash::default()`.
- `SlotMeta` 的 `Option<u64>` 在磁盘上用 `u64::MAX` 表示 `None`（`wincode_compat::OptionCompat`），兼容旧布尔/`u64` 布局；V3 新字段缺省靠 `DefaultOnEmptyRead`.
- `SlotMeta` 当前类型别名是 `SlotMetaV3`；V3 增加 `parent_block_id` 与 `replay_fec_set_index`，旧 V2 字节用 `DefaultOnEmptyRead` 缺省。column 测试 `test_slot_meta_column_deserialize_from_v2_bytes` 锁住这条兼容性。

未知 CF：Primary 打开时 `DB::list_cf`，不在 24 个已知名里的仍会以「1MB write buffer + 禁用 compaction」打开，避免新版本加列后旧二进制打不开库。

---

## 5. SlotMeta 状态机

`SlotMeta`（`ledger/src/blockstore_meta.rs`）是 insert 与 replay 的共享语言。

```text
SlotMeta {
    slot, consumed, received, first_shred_timestamp,
    last_index: Option<u64>,          // 见到 LAST_SHRED_IN_SLOT 才有
    parent_slot: Option<Slot>,        // None ⇒ orphan（Original 仅 data shred 0 有）
    next_slots: SmallVec<[Slot; 2]>,  // 孩子
    connected_flags: ConnectedFlags,  // CONNECTED | PARENT_CONNECTED
    completed_data_indexes: BitVec,   // 哪些 index 带 DATA_COMPLETE
    parent_block_id: BlockId,         // V3：block header / UpdateParent 的 `BlockId`（slot+block_hash）
    replay_fec_set_index: u32,        // V3：非 0 表示从 UpdateParent 处起播
}
```

`is_full()`：`Some(consumed) == last_index.map(|ix| ix + 1)`。没有 `last_index` 就不可能 full。`consumed > last_index+1` 会打 `blockstore_error` datapoint，视为实现 bug。

连通性（注释写在 `ConnectedFlags` 上，必须保持）：

1. root 自己是 connected（genesis 的 parent 被视为 connected，以启动归纳；snapshot 槽在启动时 `set_and_chain_connected_on_root_and_next_slots`）。
2. 一个 slot 变成 connected，当且仅当 **parent 已 connected 且自己 full**（Alternate 不参与 chaining）。

```mermaid
stateDiagram-v2
    [*] --> Orphan: 先收到孩子 shred, parent_slot=None
    [*] --> KnownParent: 数据 shred 带 parent_offset
    Orphan --> KnownParent: 后续 shred 补上 parent
    KnownParent --> Partial: consumed 前进但未 full
    Partial --> Full: consumed == last_index+1
    Full --> Connected: parent 已 CONNECTED
    Connected --> Rooted: set_roots / cluster supermajority
    Partial --> Dead: 非法 shred / 重放失败 / last_index 冲突
    Full --> Dead: bank hash 不匹配等
```

`is_newly_completed_slot(meta, backup)`（`ledger/src/blockstore.rs`）：

- 现在 `is_full()`
- 且（以前没有 backup，或 `consumed` 与 backup 不同）

这是 completed-slot 信号与 `DoubleMerkleMeta` 计算的触发条件。

`slot_has_updates`：parent 已 connected，且 `consumed` 比上次大（或新 slot 且 `consumed != 0`）。这才发 replay wake-up。测试 `test_new_shreds_signal`：只插入 index=1、缺 index=0 时 **不会** 唤醒；补上 0 后 `consumed` 从 0 跳到连续前缀，才唤醒一次。

---

## 6. Shred 与 Shredder 编码

### 6.1 线格式常量（`ledger/src/shred.rs`）

| 常量 | 值 | 含义 |
|---|---|---|
| `SIZE_OF_COMMON_SHRED_HEADER` | 83 | 公共头（含 64 字节签名） |
| `SIZE_OF_DATA_SHRED_HEADERS` | 88 | 公共头 + data 头 |
| `SIZE_OF_CODING_SHRED_HEADERS` | 89 | 公共头 + coding 头 |
| `DATA_SHREDS_PER_FEC_BLOCK` | 32 | 每个 FEC 的目标 data 片数 |
| `CODING_SHREDS_PER_FEC_BLOCK` | 32 | 每个 FEC 的 coding 片数 |
| `SHREDS_PER_FEC_BLOCK` | 64 | 32+32 |
| `MAX_DATA_SHREDS_PER_SLOT` | `DEFAULT_MAX_DATA_SHREDS_PER_SLOT` | 单 slot 上限 |

`ShredType`：`Data = 0b1010_0101`，`Code = 0b0101_1010`。当前实现只剩 chained merkle 变体（`ShredVariant::MerkleData/MerkleCode { proof_size, resigned }`）。`Shred` 枚举：`ShredCode` | `ShredData`。

`ShredFlags`：

- 低 6 位：`SHRED_TICK_REFERENCE_MASK`（reference tick，饱和到 63）
- `DATA_COMPLETE_SHRED = 0b0100_0000`
- `LAST_SHRED_IN_SLOT = 0b1100_0000`（**包含** DATA_COMPLETE；不能只设 LAST 不设 COMPLETE）

### 6.2 `Shredder` 入口

`ledger/src/shredder.rs`：

```text
Shredder { slot, parent_slot, version: u16, reference_tick: u8 }

new() 拒绝 slot < parent_slot 或差值 > u16::MAX

make_merkle_shreds_from_entries(...)
    → wincode::serialize(entries)
    → make_shreds_from_data_slice
    → shred::merkle::make_shreds_from_data
    → Iterator<Item = Shred>

make_merkle_shreds_from_component(...)  // Alpenglow BlockComponent 同路径

deshred(shreds) → 按 index 连续拼接 get_data()，最后一片必须 DATA_COMPLETE
```

Leader 出块（[18](18-Turbine广播.md) 的 BroadcastStage）调用 `make_merkle_shreds_from_entries` / `from_component`。测试辅助 `entries_to_merkle_shreds_for_tests` 把结果 `partition(Shred::is_data)`。

### 6.3 `make_shreds_from_data` 算法（必须保持）

`shred/merkle.rs:make_shreds_from_data`：

1. 按 32:32、chained merkle、未 resign 计算每片 data payload 容量。
2. 若 `is_last_in_slot`：最后一批 FEC **预留 resign 空间**（retransmitter 签名），把输入切成 `unsigned_data` + `signed_data`；否则全部 unsigned。
3. 把数据切成满 32 片的 batch；不足一批就 `shred_leftover_data` 补零 padding。
4. 每个 batch 先生成 32 个 data shred 头 + 32 个空 coding 头。
5. 最后一片 data 设 `DATA_COMPLETE_SHRED`；若 `is_last_in_slot` 再或上 `LAST_SHRED_IN_SLOT`。
6. **按 FEC 串行** `finish_erasure_batch`：因为下一组的 `chained_merkle_root` 依赖上一组 merkle root。

`finish_erasure_batch`：

1. 把头写入 payload。
2. `ReedSolomonCache.get(num_data, num_coding).encode(...)` 填 coding shred（编码的是 **整片 data shred：头+payload**，所以 data payload 必须缩短到 coding 片也能装下）。
3. 每片写入上一 FEC 的 `chained_merkle_root`。
4. 用各 shred 的 merkle node 建 `MerkleTree`，**对 root 做一次 Ed25519 签名**，再把同一签名和各自 merkle proof 写进每一片。

`ReedSolomonCache`：`(data_shards, parity_shards) → Arc<ReedSolomon>` 的 LRU，容量 `4 * DATA_SHREDS_PER_FEC_BLOCK`，`OnceLock` 避免重复初始化。

```mermaid
sequenceDiagram
    participant Leader as BroadcastStage / Shredder
    participant Merkle as merkle::make_shreds_from_data
    participant RS as ReedSolomonCache
    participant Tree as MerkleTree

    Leader->>Merkle: serialize(entries), slot, parent, chained_root
    loop 每个 FEC batch
        Merkle->>Merkle: 切 32 片 data + 32 个 code 头
        Merkle->>RS: encode(32 data shards → 32 parity)
        Merkle->>Merkle: set_chained_merkle_root(prev_root)
        Merkle->>Tree: merkle_node of 64 shreds
        Tree-->>Merkle: root
        Merkle->>Merkle: sign(root), attach proof to each shred
        Merkle-->>Leader: 64 shreds, next chained_root = this root
    end
```

`deshred` 的契约（`test_data_shredder` 等）：index 必须连续；中途不能已见到 DATA_COMPLETE 又有后续片；最后必须 DATA_COMPLETE；空 payload 为了兼容会返回一整块零缓冲。

`ledger/tests/shred.rs` 覆盖多 FEC、不同尺寸 round-trip。pcap 线格式合规测试 `ledger/src/wire_format_tests.rs:test_turbine_wire_format` 已删除（294b3e93f2 #17008）；现行回归 = `ledger/src/shred/wire.rs:429 test_merkle_shred_wire_layout`、`ledger/src/shred/merkle.rs:1641 test_sections_match_legacy`、`ledger/tests/shred.rs`。

---

## 7. insert shred 完整调用链

### 7.1 对外入口

| 调用方 | 入口 | recovery | location | 典型用途 |
|---|---|---|---|---|
| `core/src/window_service.rs` | `insert_shreds_at_location_handle_duplicate` | 有，`ShredRecoveryContext` | Original 或 Alternate | TVU 收到的 shred（见 [14](14-TVU重放修复与窗口.md)） |
| BroadcastStage / 本机 | `insert_shreds_for_bank` / `insert_shreds` | **无**（`None`） | Original | 自己产的 shred，不恢复、不重传 |
| 单测 | `insert_shreds(shreds, is_trusted)` | 无 | Original | `ledger/src/blockstore/tests.rs` |

`is_trusted=true` 跳过 duplicate / `should_insert_*` / merkle 一致性。`test_trusted_insert_shreds` 覆盖这条捷径。

### 7.2 逐步逻辑（`do_insert_shreds_locked`）

1. **加锁** `insert_shreds_lock`。整个 read-modify-write 必须串行。
2. `attempt_shred_insertion`：按 `ShredType` 分发。
   - Data → `check_insert_data_shred` → 先入 `deferral::DeferredDataShreds`，等 `FecValidationMode::Enforce` 通过再落盘
   - Code → `check_insert_coding_shred`（仅 Original），直写
3. 失败且不是 `Exists`：`mark_slot_dead_if_not_full`（slot 已 full 则不标死）。
4. 若有 `ShredRecoveryContext`：`handle_shred_recovery` → `try_shred_recovery`。规则（源码注释）：
   - 只对刚有新 shred 的 erasure set 尝试；
   - 需要 `num_data + num_coding >= erasure.num_data` 且 data 仍缺（`ErasureMeta::should_recover_shreds`）；
   - **只在 Original 列恢复**；
   - 恢复出的 data shred 验签后再走同一套 insert，并经 context 重传。
5. `handle_chaining`：把新 slot 链到 parent，维护 `cf::Orphans`，若 newly completed 且 parent connected 则 `set_connected` 并向下传播 `PARENT_CONNECTED`。Alternate 不 chaining。
6. **SIMD-0340 chained merkle 一致性** 融入 `fec_set_actions.run_fec_checks` 分支：仅当 FEC 组首次达到 32 片阈值（`just_crossed_recovery_threshold`）时触发 `run_fec_checks`，内部校验 `chained_merkle_root` 连续性与奇偶正确性；失败记 `FixedFECChainedMerkleRootConflict` 并标死。
7. `compute_double_merkle_meta_for_newly_completed_slots`：叶子 = 各 FEC merkle root + `hashv(parent_slot || parent_block_id || fec_set_count)`，原子写入 `double_merkle_meta`。
8. `commit_updates_to_write_batch`：把 dirty 的 SlotMeta / ErasureMeta / MerkleRootMeta / Index 放进 `WriteBatch`，同时算出 `SignalUpdates`。
9. `write_batch` 一次提交。
10. 若已 `set_certificate_sender`：对每个新完成 slot 尝试转发 block footer 里的 finalization 证书。
11. `send_signals`（见第 8 节）。

```mermaid
sequenceDiagram
    participant WS as WindowService
    participant BS as Blockstore::do_insert_shreds_locked
    participant CF as RocksDB CFs
    participant Replay as ReplayStage / Repair

    WS->>BS: (shred, is_repaired, BlockLocation)
    BS->>BS: insert_shreds_lock
    alt Data shred
        BS->>BS: check_insert_data_shred
        BS->>CF: put data_shred + 更新 SlotMeta/Index/MerkleRootMeta
    else Coding shred
        BS->>BS: check_insert_coding_shred
        BS->>CF: put code_shred + ErasureMeta
    end
    opt recovery context
        BS->>BS: recover missing data shreds
        BS->>WS: retransmit recovered payloads
    end
    BS->>BS: handle_chaining / chained merkle / double merkle
    BS->>CF: atomic WriteBatch
    BS->>Replay: new_shreds_signal / completed_slots / UpdateParent
```

### 7.3 `check_insert_data_shred` 判定

未 trusted 时：

1. `is_data_shred_present`：`index < consumed` 或 `Index.data` 已有 → `Exists`，并推 `PossibleDuplicateShred::Exists`。
2. `should_insert_data_shred`：slot 必须 `> max_root`；不能越过已记录的 `last_index`（否则存 duplicate proof）；sanitize 必须通过。
3. 同 FEC 的 merkle root 必须与已有 `MerkleRootMeta` 一致，否则 duplicate + `InvalidShred`。
4. 若 index 是 FEC 边界或 data complete：`maybe_update_parent_info`（block header / UpdateParent）。冲突则标死且不落盘。

通过后 `insert_data_shred`：

- payload 进 write batch（Original → `data_shred`，Alternate → `alt_data_shred`）
- `Index.data.insert(index)`
- 若 `consumed == index`，沿位图向前滑到第一个空洞，得到 `new_consumed`
- `update_slot_meta` 更新 received/consumed/last_index/completed_data_indexes
- 返回新完成的 `CompletedDataSetInfo`（仅 Original 通知 RPC）

`consumed` 的语义：它是「从 0 起连续前缀的长度」。乱序插入 index=5 只会提高 `received`，`consumed` 仍停在空洞处。`test_insert_data_shreds_reverse` / `test_insert_data_shreds_consecutive` 锁住这一点。

### 7.4 调用表：insert

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `core/src/window_service.rs` insert 线程 | 调用 | `Blockstore::insert_shreds_at_location_handle_duplicate` | 已验签 `(Cow<Shred>, is_repaired, BlockLocation)` | `Vec<CompletedDataSetInfo>` | 重复 shred 交给 `handle_duplicate`；completed data set 发给 `CompletedDataSetsService` |
| `insert_shreds_at_location_handle_duplicate` | 调用 | `do_insert_shreds(..., Some(recovery_ctx))` | 同上 | `InsertResults` | 遍历 `duplicate_shreds` 回调 |
| `insert_shreds_for_bank` | 调用 | `do_insert_shreds(..., None)` | 本机 shred，`is_repaired=false`，Original | 只要 completed data sets | 跳过 recovery（leader 路径） |
| `do_insert_shreds` | 加锁调用 | `do_insert_shreds_locked` | 持 `insert_shreds_lock` | 同上 | 累加 `BlockstoreInsertionMetrics` |
| `attempt_shred_insertion` | 调用 | `check_insert_data_shred` / `check_insert_coding_shred` | 逐片 | `Result<(), Insert*Error>` | `Exists` 只计数；其它错误可能 `mark_slot_dead_if_not_full` |
| `check_insert_data_shred` | 调用 | `insert_data_shred`（经 `deferral` 入队/释放） | 通过校验的 data shred | completed ranges | 写 batch；更新 working set |
| `insert_data_shred` | 调用 | `update_slot_meta` → `update_completed_data_indexes` | flags + index + consumed | `CompletedDataSetInfo` 迭代器 | `Index` 置位；`slots_stats.record_shred` |
| `ErasureMeta::should_recover_shreds` | 被调用 | `try_shred_recovery` | 该 FEC 的 `Index` | `bool` | data 已齐则 false；否则 `num_data <= data+coding` 才恢复 |
| `handle_chaining_for_slot` | 调用 | `chain_new_slot_to_prev_slot` | 新 slot 或原 orphan 现有 parent | parent.`next_slots` 追加孩子 | 写/删 `cf::Orphans`；可能 `set_connected` |
| `commit_slot_meta_working_set` | 写入 | `put_meta_in_batch` | dirty SlotMeta | `SignalUpdates` | 仅 Original 收集 newly completed |

`PossibleDuplicateShred` 五种：`Exists`、`LastIndexConflict`、`ErasureConflict`、`MerkleRootConflict`、`FixedFECChainedMerkleRootConflict(Slot)`。WindowService 把它们送去 duplicate 处理 / 可能触发 repair（[14](14-TVU重放修复与窗口.md)）。

> **SIMD-0504 关键改动**：`check_insert_data_shred` 不再直接写 data shred CF；data shred 先进 `ShredInsertionState.deferred_shreds`（`BTreeMap<Slot, DeferredDataShreds>`），等对应 FEC 组的 `FecValidationMode` 升为 `Enforce` 且 `fec_set_actions.run_fec_checks` 通过后，再由 `commit_updates_to_write_batch` 统一落盘。`FecValidationMode` 单调增强（Skip→Observe→Enforce），同一 FEC 组内以最强为准。Recovery worker 产出的 `RecoveredShredBatch` 同样走此流程。

---

## 8. completed slot 与 replay 信号

三种 channel，语义不同：

| 信号 | 类型 | 容量 | 何时发 | 谁收 |
|---|---|---|---|---|
| `new_shreds_signals` | `Sender<bool>` | **1**（`MAX_REPLAY_WAKE_UP_SIGNALS`） | `slot_has_updates`（parent connected 且 consumed 前进） | `ReplayStage` 的 `ledger_signal_receiver` |
| `completed_slots_senders` | `Sender<Vec<Slot>>` | 100_000 | Original 且 `is_newly_completed_slot` | TVU → `BlockIdRepairService` |
| `update_parent_signals` | `Sender<UpdateParentSignal>` | 4_096 | Original 上 SlotMeta 从「只有 block header」变成「有 UpdateParent」 | ReplayStage：只当 wakeup，**必须再读 SlotMeta**（当前仍在用） |

`send_signals` 全部 `try_send`：

- replay 信号满 / 断开：`trace!`，丢弃（下一次插入或 100ms timeout 也会醒，见 `core/src/replay_stage.rs` 的 `select!`）。
- completed slots 满：`datapoint_error!("blockstore_error", "Unable to send newly completed slot because channel is full")`。
- UpdateParent 满：`error!` + datapoint，明确「dropping signal」；注释写明 Replay 会从 SlotMeta 恢复，所以丢信号只是延迟。

测试证据：

- `test_completed_shreds_signal`：缺第一片时不 complete；补上 index 0 后 `try_recv() == vec![0]`。
- `test_completed_shreds_signal_orphans`：orphan 链上的孩子可以先 complete（full ≠ connected）。
- `test_completed_shreds_signal_many`：一次 batch 多个 slot 变满，一个 `Vec<Slot>` 发出。
- `test_new_shreds_signal`：没有从 0 起的连续前缀不唤醒；补洞后只唤醒一次（channel 容量 1 会合并）。

`CompletedDataSetInfo` 不是 completed **slot**。它是「一段 DATA_COMPLETE 闭合的 shred 范围」，给 `CompletedDataSetsService` 做 RPC/Geyser 的 entry 流。slot 仍可能未 full。

```mermaid
flowchart LR
    Insert["insert_shreds commit"] --> SU["SignalUpdates"]
    SU -->|"should_signal"| Replay["ReplayStage select ledger_signal"]
    SU -->|"newly completed Original"| Repair["BlockIdRepairService"]
    SU -->|"UpdateParent"| Replay2["ReplayStage 重读 SlotMeta"]
    Replay --> Confirm["confirm_slot → Bank"]
```

---

## 9. purge、root 与 cleanup

### 9.1 `set_roots`

`Blockstore::set_roots(rooted_slots)`：对每个 slot `roots_cf.put(slot, true)`，一次 write batch，然后 `max_root.fetch_max`。不自动删孩子、不自动 connected。启动时 `mark_slots_as_if_rooted_normally_at_startup` 还会按需写 `bank_hashes` 的 `is_duplicate_confirmed=true`。

`is_skipped(slot)`：在最低 root 与 `max_root` 之间、自己却不在 `cf::Root` —— 可能是被跳过的 slot，或从更新 snapshot 启动造成的账本空洞。

测试：`test_set_roots`、`test_is_skipped`、`test_scan_and_fix_roots`、`test_set_and_chain_connected_on_root_and_next_slots`。

### 9.2 `purge_slots`

`ledger/src/blockstore/blockstore_purge.rs`：

```text
pub enum PurgeType {
    Exact,             // 同步清特殊列（交易状态等）
    CompactionFilter,  // 特殊列交给 oldest_slot filter，摊销 I/O
}
```

`purge_slots(from, to, type)` → `run_purge_with_stats(..., cleanup_chaining=false)`。

`purge_range` 对几乎所有 slot 主键 CF 做 `delete_range_in_batch`：`meta`、`bank_hashes`、`root`、`data_shred`、`code_shred`、`dead_slots`、`duplicate_slots`、`erasure_meta`、`orphans`、`index`、`rewards`、`blocktime`、`perf_samples`、`block_height`、`optimistic_slots`、`merkle_root_meta`，以及（默认）全部 alt 列和整个 `double_merkle_meta`。

特殊列：

- `Exact` → `purge_special_columns_exact`（扫 signature 键，按 slot 过滤删除）
- `CompactionFilter` → 什么都不做，等 `set_max_expired_slot` 把 `oldest_slot` 推到 `to_slot+1`

`from_slot == 0` 时额外 `purge_files_in_range`：直接删 key range 完全落在 `[0, to]` 的 SST，比逐 key compaction 快。

**不修链**：高于 `to_slot`、`next_slots` 仍指向已删 slot 的元数据会留下。要修链用 `purge_slots_cleanup_chaining`。单 slot 修复重放路径用 `purge_slot_cleanup_chaining`：删光该 slot 各列，但从 parent.`next_slots` 去掉自己，再 `clear_unconfirmed_slot` 写回一个保留 `next_slots` 的空 SlotMeta，以便 dump & repair 后还能重放分叉。`purge_slot_cleanup_chaining_keep_alt` 保留 alt 列（切到备用块时）。

### 9.3 `BlockstoreCleanupService`

线程名 `solBstoreClean`。每 10 秒看一次；root 至少前进 `DEFAULT_CLEANUP_SLOT_INTERVAL = 512` 才考虑自动 purge。

策略 `BlockstoreCleanupStrategy`：

- `None`：永不自动清理
- `CountDataShreds(n)` / `CountDataAndCodingShreds(n)`：live shred 数超阈值就 FIFO 删到某个 `lowest_cleanup_slot`

默认预算注释：按约 1250 字节/片、data:code ≈ 1:1，目标约 500GB → `DEFAULT_MAX_BLOCKSTORE_SHREDS = 400_000_000`。交易状态列不计入这个计数。

自动清理走 `PurgeType::CompactionFilter`，然后 `set_max_expired_slot`。手动 purge 可通过 `manual_purge_request_sender`（bounded 1）。

测试：`test_purge_slots`、`test_purge_slots_cleanup_chaining`、`test_purge_front_of_ledger`、`test_purge_transaction_status_exact`、`cleanup_service::test_cleanup`。

### 9.4 调用表：root / purge

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `ReplayStage` / Tower 定根 | 调用 | `Blockstore::set_roots` | 新 root 及祖先 | `max_root` 单调增 | 只写 `cf::Root`；不删数据 |
| `process_blockstore_from_root` | 调用 | `mark_slots_as_if_rooted_normally_at_startup` | 启动 root `(slot, hash)` | 写 root + duplicate_confirmed hash | **仅 Primary**；ReadOnly 打日志跳过 |
| `load_frozen_forks` | 调用 | 同上 + `BankForks::set_root` | cluster supermajority 或已是 blockstore root | 修剪 BankForks；`leader_schedule_cache.set_root` | `migration_status.should_root_during_startup` 为 false 则跳过 |
| `BlockstoreCleanupService::cleanup_ledger` | 调用 | `purge_slots(0, lowest, CompactionFilter)` | shred 计数超限或手动请求 | 立即对读者不可见 | 再 `set_max_expired_slot`；失败只 `error!` |
| `purge_slots` | 调用 | `purge_range` | `[from, to]` 闭区间 | write batch | 不修 `next_slots`；`PurgeFailed` 包装内层错误 |
| `purge_slot_cleanup_chaining` | 调用 | `do_purge_slot_cleanup_chaining(slot, purge_alt=true)` | dump & repair 单个 slot | 保留空洞 SlotMeta | 无 meta 则 `SlotUnavailable` |

与 [06](06-数据模型持久化与状态机.md) 的关系：root 是账本与 AccountsDb 共同的「可删线」；Blockstore 删 shred，AccountsDb 另有自己的 clean/shrink。

---

## 10. blockstore_processor：把 entry 重放到 Bank

这是「磁盘上的 shred → 与 leader 相同的 `Bank`」的编排器。运行期 ReplayStage 与启动路径共用 `confirm_slot` / `process_entries`。

### 10.1 启动入口

`process_blockstore_from_root(blockstore, bank_forks, shred_version, leader_schedule_cache, opts, ...)`：

前置条件：`bank_forks` 里只有一个 bank，且它是 root（`parent() == None`）。

1. Primary：把该 slot 标成 root + connected（含子孙 `PARENT_CONNECTED` 传播）。
2. 读 `meta(start_slot)`；没有 meta 说明 snapshot 槽不在当前账本范围，警告后返回 `(0,0)`。
3. `load_frozen_forks`：BFS/栈式处理 `pending_slots`。
4. 结束断言 `active_bank_slots()` 为空（所有处理过的 bank 都 frozen）。

`process_blockstore_for_bank_0`：无 snapshot 时从 genesis 造 `Bank(0)`，`process_bank_0` 重放 slot 0 的 ticks 后 `freeze`。slot 0 失败（除 `InvalidTransaction` 会 panic）映射为 `FailedToReplayBank0`（「是不是忘了提供 snapshot？」）。

`ProcessOptions` 关键开关：`run_verification`、`skip_inter_slot_verification`、`halt_at_slot`、`allow_dead_slots`、`abort_on_invalid_block`、`use_snapshot_archives_at_startup`、`no_block_cost_limits`。

### 10.2 `load_frozen_forks` 主循环

```text
process_next_slots(root_bank, start_slot_meta, opts, leader_schedule_cache, ...)
    对每个 next_slot:
        halt_at_slot 则跳过
        dead 且 !allow_dead_slots 则跳过
        必须 is_full()          ← 半截槽留给 ReplayStage
        若 Alpenglow：核对 `parent_block_id` 与 `replay_fec_set_index`（从 SlotMetaV3 读取）
        Bank::new_from_parent_with_options(leader, runtime_config)
        Bank::install_scheduler_pool（若未装）
        `Alpenglow` 特性下 tick_height = max_tick - 1（`set_alpenglow_ticks`）
pending 按 slot 降序，pop 最大的先处理

while pending:
    bank_forks.insert(bank)
    若 UpdateParent: progress.num_shreds = replay_fec_set_index
    process_single_slot(...)
    失败:
        从 BankForks 移除
        abort_on_invalid_block → 返回 Err
        否则 continue（标死已在 process_single_slot 里做）
    成功 freeze 后，若该 slot 是 blockstore root 或发现更高 supermajority root
        → set_root / 写回 blockstore
    process_next_slots(这个 bank)
```

> **已移除**：`check_chained_block_id`、`supermajority_root_from_vote_accounts`、`AlpenglowMigrationTransition`、`vote_only` bank 模式、`cleanup_and_populate_pending_from_alpenglow_genesis`（genesis restart 路径）。
> **替代**：`ParentInfo::check_parent_info`（读 `SlotMetaV3.parent_block_id` + `replay_fec_set_index`），root 由 Votor 直接持久化（`BankForks::set_root` 写回 `cf::Root`），启动重放不再有 migration 分支。

`supermajority_root_from_vote_accounts`：看 vote 账户里的 root 是否已达 `VOTE_THRESHOLD_SIZE`。测试 `test_supermajority_root_from_vote_accounts`、`test_process_blockstore_with_supermajority_root_*`（含 ReadOnly：只读时不写 blockstore root）。

### 10.3 `process_single_slot` → `confirm_slot` → `process_entries`

| 步骤 | 符号 | 做什么 |
|---|---|---|
| 链上校验 | `ParentInfo::check_parent_info` | Alpenglow 下孩子 shred 0 解析出的 `parent_block_id` 必须等于 parent slot 的 `BlockId`（`SlotMetaV3.parent_block_id`） |
| 装载 | `Blockstore::get_slot_components_with_shred_info(slot, progress.num_shreds, allow_dead)` | 从 `consumed` 已完成的 ranges 反序列化 `Vec<BlockComponent>` |
| 组件循环 | `confirm_slot` | `EntryBatch` → `confirm_slot_entries`；`BlockMarker` → `Bank::block_component_processor.on_marker` |
| tick 校验 | `verify_ticks` | 太多/太少 tick、未以 tick 结尾、`slot_full` 标志、Alpenglow 要求 `num_hashes == 1` |
| PoH 校验 | `AsyncVerificationProgress::spawn_poh_verification` | 后台线程 `solReplayHash*` 验证 entry hash 链 |
| 交易哈希 | `entry::validate_and_hash_transactions` | rayon 池 `solReplayHash{i}` |
| 签名校验 | `spawn_signature_verification` | 失败发 `ReplayVoteMessage::InvalidBank`；成功把 vote message hash 发给 vote sender |
| 调度执行 | `process_entries` | Tick 攒着 `register_tick`；Transactions `validate_entry_transactions` 后 `bank.schedule_transaction_executions` |
| 收尾 | `confirm_full_slot` | `bank.is_complete()` 否则 `BlockError::Incomplete`；`wait_for_completed_scheduler`；等所有异步校验 |
| freeze | `bank.freeze_and_verify_bank_hash` | 不匹配 → 标死 + `BankHashMismatch` |
| 持久化 | `insert_bank_hash(slot, hash, false)` | 仅 Primary |

`process_entries` 硬断言：`bank.has_installed_scheduler()`。测试 `test_process_entries_tick_only_requires_no_scheduler`（纯 tick 可以没有 scheduler）与 `test_process_entries_asserts_installed_scheduler` 对照。vote-only bank 若出现非 vote 交易 → `UserTransactionsInVoteOnlyBank`（`test_startup_replay_rejects_user_transactions_in_vote_only_bank`）。

`validate_entry_transactions`：只检查锁数量与重复账户，**不真正加锁**——冲突排序交给 unified scheduler。`test_validate_entry_transactions_too_many_locks` / `_account_loaded_twice`。

Entry 通知：每个 entry 在执行前 `EntryNotification::Entry`；footer 在 `on_marker` 成功后 `BlockFooter`。发送失败只 `warn!`，不中止重放。

```mermaid
flowchart TB
    A["process_blockstore_from_root"] --> B["load_frozen_forks"]
    B --> C["process_next_slots: 只 enqueue is_full 孩子"]
    C --> D["process_single_slot"]
    D --> E["check_chained_block_id"]
    E --> F["confirm_full_slot → confirm_slot"]
    F --> G["get_slot_components_with_shred_info"]
    G --> H{"BlockComponent"}
    H -->|EntryBatch| I["verify_ticks + PoH + sig + process_entries"]
    H -->|BlockMarker| J["block_component_processor.on_marker"]
    I --> K["Bank.schedule_transaction_executions"]
    K --> L["wait_for_completed_scheduler"]
    J --> L
    L --> M["freeze_and_verify_bank_hash"]
    M -->|ok| N["insert_bank_hash / 可能 set_root"]
    M -->|hash mismatch| O["set_dead_slot"]
```

### 10.4 从 Blockstore 还原 entry

`get_slot_components_with_shred_info`：

1. `get_completed_ranges(slot, start_index)`：用 `SlotMeta.completed_data_indexes` + `Index` 算出 `[start, end)` 闭包区间。
2. 然后再查 `is_dead`（避免与 replay 标死竞态；`test_get_slot_entries_dead_slot_race`）。
3. `get_slot_components_in_block`：按 range 把 data shred payload `deshred`，反序列化为 `BlockComponent::EntryBatch` 或 `BlockMarker`。

`progress.num_shreds` 是增量游标。UpdateParent 槽从 `replay_fec_set_index` 起播，避免执行被作废的乐观 parent 前缀（`test_startup_parent_id_check`、`load_frozen_forks` 里对 `leader_slot_index==0` 的处理）。

### 10.5 调用表：processor

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `core/src/validator.rs:ProcessBlockStore` | 调用 | `process_blockstore_from_root` | snapshot/genesis 后的 root Bank | 填满 `BankForks` | 进度 `ProcessingLedger {slot, max_slot}`；失败返回启动错误 |
| `ledger/src/bank_forks_utils.rs` · `load_bank_forks_from_genesis` (L81) | 调用 | `process_blockstore_for_bank_0` | `GenesisConfig` + 空 accounts 路径 | `BankForks` | 再 `register_hard_forks` |
| `process_blockstore_from_root` | 调用 | `load_frozen_forks` | start SlotMeta | `(slots_processed, new_roots)` | Primary 才写 root/connected |
| `load_frozen_forks` | 调用 | `process_single_slot` | pending 中最大 slot 的 Bank | frozen Bank | 失败移除 bank；migration 则重建队列 |
| `process_single_slot` | 调用 | `confirm_full_slot` | `ProcessOptions.run_verification` 控制 skip | 完整 slot | 失败 `mark_dead_if_primary_access` |
| `confirm_slot` | 调用 | `Blockstore::get_slot_components_with_shred_info` | `progress.num_shreds` | `(components, ranges, slot_full)` | `FailedToLoadEntries` |
| `confirm_slot` | 调用 | `confirm_slot_entries` | `Vec<Entry>` | 更新 ConfirmationProgress | `InvalidBlock` / `InvalidTransaction` |
| `confirm_slot_entries` | 调用 | `process_entries` | `Vec<ReplayEntry>` | `Ok(())` 表示已提交 scheduler | vote-only 拒绝用户交易 |
| `process_entries` | 调用 | `Bank::schedule_transaction_executions` | sanitized tx + OrderedTaskId | scheduler 异步执行 | 无 scheduler 则 assert；锁校验失败向上返回 |
| `process_entries` | 调用 | `Bank::register_tick` | 攒下的 tick hash | 推进 tick_height | 碰到 block boundary 提前停 |
| `confirm_full_slot` | 调用 | `Bank::wait_for_completed_scheduler` | slot 结束后 | 执行错误会失败 freeze | 同时发 `ReplayVoteMessage::BankComplete` |
| `process_single_slot` | 调用 | `Bank::freeze_and_verify_bank_hash` | 完整执行后 | 写入 AccountsDb 冻结哈希 | 不匹配则 dead + `BankHashMismatch` |
| `ReplayStage` 热路径 | 调用 | 同一套 `confirm_slot` | `ledger_signal` 唤醒 | 增量 `ConfirmationProgress` | 细节见 [14](14-TVU重放修复与窗口.md)、[21](21-Runtime与Bank.md) |

`BlockstoreProcessorError` / `BlockError` 是重放失败的对外契约。`is_alpenglow_migration_transition` 把「遇到 genesis 证书、该切换共识规则」从「坏块」里区分出来。

---

## 11. LeaderScheduleCache

`ledger/src/leader_schedule_cache.rs`：从 root `Bank` 的 epoch stakes 算出每个 epoch 的 `LeaderSchedule`，缓存在 `RwLock<(HashMap<Epoch, Arc<LeaderSchedule>>, VecDeque<Epoch>)>`，最多 `MAX_SCHEDULES = 10`。

- `new_from_bank`：对 `[min_epoch_in_stakes, get_leader_schedule_epoch(root)]` 预计算。
- `set_root`：root 推进使 `leader_schedule_epoch` 变大时，先 `compute_leader_schedule` 再 `max_epoch.swap`（先装再发布，避免读者看到空档）。
- `slot_leader_at(slot, Some(bank))`：缓存未命中则计算；**拒绝** `epoch > max_epoch` 的未确认 epoch。
- `slot_leader_at(slot, None)`：只查缓存 / `fixed_schedule`。
- `next_leader_slot`：从 `current_slot+1` 起找本节点连续 leader 窗口，可借 `blockstore.has_existing_shreds_for_slot` 跳过已经有 shred 的 slot（避免重复出块）。测试 `test_next_leader_slot_blockstore`。
- `set_fixed_leader_schedule`：测试 / 特殊集群固定 leader。

`compute_leader_schedule` 调 `solana_runtime::leader_schedule_utils::leader_schedule`。`test_thread_race_leader_schedule_cache` 覆盖并发 insert。`test_schedule_for_unconfirmed_epoch` 覆盖 max_epoch 墙。

processor 建子 Bank 时：`leader_schedule_cache.slot_leader_at(*next_slot, Some(bank)).unwrap()` 作为 `Bank::new_from_parent` 的 leader pubkey。

---

## 12. 启动：bank_forks_utils 与 Validator

`ledger/src/bank_forks_utils.rs` 不打开 Blockstore，只决定 **Bank 从哪来**：

| 函数 | 行为 |
|---|---|
| `load_bank_forks_from_genesis` | `process_blockstore_for_bank_0`，无 snapshot hashes |
| `try_load_bank_forks_from_snapshot` | 按 `UseSnapshotArchivesAtStartup` 选 fastboot 目录或解 archive；失败返回 `Err` 而不是静默继续 |
| `discard_previous_run_state` | 决定走 archive/genesis 时，删旧 bank snapshot 与 account run dir |

`UseSnapshotArchivesAtStartup`（`ledger/src/use_snapshot_archives_at_startup.rs`）：`Always` / `Never` / 默认 `WhenNewest`。细节与目录布局见 [24](24-快照与启动引导.md)。

Validator 加载顺序（`core/src/validator.rs`，与 [02](02-运行入口与生命周期.md) 一致）：

1. 并行：`try_load_bank_forks_from_snapshot` + `Blockstore::open_with_options`。
2. 记下 `original_blockstore_root = blockstore.max_root()`。
3. 无 snapshot 则 genesis 路径。
4. `LeaderScheduleCache::new_from_bank(root_bank)`。
5. `add_new_shred_signal` / `add_update_parent_signal`。
6. 稍后 `ProcessBlockStore` 调 `process_blockstore_from_root`，把 snapshot root 之后的 full slot 重放进 `BankForks`。
7. 与 Tower 对根：`reconcile_blockstore_roots_with_external_source`。

`halt_at_slot` 在打开后被设为 `blockstore.highest_slot()`，避免启动时重放「账本里最高槽之后还不存在的东西」——实际效果是启动重放上限为当前最高已有槽。

---
## 13. 新增能力补写清单（本区间新增，旧文档缺失）

### 13.1 Shred 延迟插入

| 项目 | 详情 |
|---|---|
| 模块 | `ledger/src/blockstore.rs::mod deferral`（L271 起） |
| 核心类型 | `ShredInsertionState` { `deferred_shreds: BTreeMap<Slot, DeferredDataShreds>`, `recovery_work: ShredRecoveryWork` (BTreeMap<ErasureSetId, Arc<FecValidationMode>>), `pending_dead_slots: BTreeSet<Slot>` } |
| 流程 | Data shred 进 `deferred_shreds`，等 `FecValidationMode::Enforce` + `fec_set_actions.run_fec_checks` 通过才落盘；Coding shred 直写 |
| 验证模式 | `FecValidationMode::{Skip, Observe, Enforce}`（单调增强，同一 FEC 组取最强） |
| 触发 | `fec_set_actions.run_fec_checks` 仅在 FEC 组首次跨过 32 片阈值（`just_crossed_recovery_threshold`）为真 |

### 13.2 Recovery Worker 线程化

| 项目 | 详情 |
|---|---|
| 线程名 | `solWinRecover` |
| 启动 | `WindowService::start_window_recovery_thread`（L611）接收 `recovery_receiver: Receiver<Vec<ShredRecoveryTask>>`、`recovered_sender: Sender<RecoveredShredBatch>` |
| 上下文 | `ShredRecoveryContext::new(root_bank, shred_version)` + 每轮 `maybe_update(root_bank)` |
| 产出 | `RecoveredShredBatch` { `data_shreds`, `retransmit_shreds`, `merkle_root_meta`, `fec_set_check`, `validation_mode`, `recovery_work` } |
| 过期判定 | `ShredRecoveryTask::is_obsolete()`：`Arc::strong_count(&recovery_work) == 1`（仅 worker 持有） |
| 重传 | `recovered_sender` 回主插入路径，走 `insert_shreds_with_recovered`（同 SIMD-0504 deferral） |

### 13.3 FEC 动作四元组

| 字段 | 含义 |
|---|---|
| `can_rebuild` | `num_data + num_coding >= DATA_SHREDS_PER_FEC_BLOCK` (32) |
| `just_crossed_recovery_threshold` | 首次达到阈值的批次，`can_rebuild && (num_shreds - num_inserted) < 32` |
| `recover_missing_data_shreds` | 能重建且仍缺 data：`can_rebuild && num_data < 32` |
| `run_fec_checks` | 仅 `just_crossed_recovery_threshold` 为真时触发 SIMD-0340 chained merkle + parity 校验 |

### 13.4 ParentInfo 与 UpdateParent 解析

| 符号 | 位置 | 说明 |
|---|---|---|
| `ParentInfo` | `blockstore.rs` L723 | `{ parent_block: Block{slot, block_id}, replay_fec_set_index: u32 }` |
| `maybe_parse_update_parent` | L1409 | 从 shred 0 尝试解析 UpdateParent marker |
| `parse_parent_info` | L1473 | 组装 `ParentInfo` |
| `check_parent_info` | L1489 | 核对 `parent_block_id` 与 `replay_fec_set_index`；替代旧 `maybe_update_parent_info` |
| `SlotMetaV3.has_update_parent` | `blockstore_meta.rs` | `replay_fec_set_index != 0` |

### 13.5 DoubleMerkleMeta 与新 CF

- CF：`double_merkle_meta`（键 `slot(8) || location`，值 `DoubleMerkleMeta`）
- 计算：`compute_double_merkle_meta_for_newly_completed_slots`（L2318），叶子 = `hashv(parent_slot || parent_block_id || fec_set_count)` + 各 FEC merkle root
- Original 的 hash 为 `Hash::default()`

### 13.6 BroadcastStage 迁移

- 新位置：`turbine/src/broadcast_stage.rs:164 pub struct BroadcastStage`
- crate：`turbine/src/lib.rs:4 pub mod broadcast_stage`
- `insert_shreds_for_bank` 调用点：`votor/src/event_handler.rs:1948`（leader）、`rpc/src/rpc_pubsub_service.rs:568`、`core/src/replay_stage/tests.rs:1247`

### 13.7 移除清单

| 符号/能力 | 移除提交 | 备注 |
|---|---|---|
| `MigrationStatus` | 7f5f80786a / d404ad7080 / d28a892605 / eeffcf4ab5 | 4 处副本同步清除 |
| `vote_only` bank | 随同上 | grep 0 hits in ledger/src |
| `check_chained_block_id` | 7f5f80786a | 替代为 `ParentInfo::check_parent_info` |
| `supermajority_root_from_vote_accounts` | 7f5f80786a | root 由 Votor 直接持久化 |
| `AlpenglowMigrationTransition` | 7f5f80786a | 启动重放不再有 migration 分支 |
| `cleanup_and_populate_pending_from_alpenglow_genesis` | 7f5f80786a | genesis restart 路径删除 |
| `check_chained_merkle_root_consistency` | 融入 FEC 验证 | 旧独立函数删除 |
| `thread_pool`（线程池模块） | c39ec54ee0 | 替代为 `agave_worker_pool::WorkerPool` |

### 13.8 新增测试族（`ledger/src/blockstore/tests.rs`）

- `test_async_recovery` (L4952)
- `test_stale_recovery_does_not_discard_current_batch` (L5039)
- `test_skip_alt_recovery` (L5166)
- `test_async_validation_gates_multi_fec_data_range_and_signals_replay` (L5616)
- `test_fec_set_check_on_rebuild_threshold` (L5751) + `_adversarial` (L5850)
- `test_fec_set_check_failure_metrics` (L5947)
- `test_fec_set_check_invalid_parity_does_not_block_recovery` (L6006)
- `test_fec_set_rebuild_failure_mixed_resigned` (L6067)
- `test_fec_set_check_failure_marks_slot_dead` (L6128)
- `test_fec_set_rebuild_failure_invalid_parity` (L6158)
- `test_fec_set_actions` (L6229)

---

## 14. EntryNotifier

### 13.1 概览

重放时需要把「这个 slot 的第 i 个 entry」推给 Geyser / RPC 插件，但不能阻塞 replay 线程。

- `ledger/src/entry_notifier_interface.rs` · `EntryNotifier` (L15) trait：`notify_entry`、`notify_entry_update_parent`、`notify_block_footer`。
- `EntryNotifierService`：线程 `solEntryNotif`，`unbounded` channel，1 秒 `recv_timeout`，`exit` 为真则停。
- `EntryNotification` 三变体与 trait 一一对应。

`confirm_slot_entries` 在校验前就 send Entry（带 `starting_transaction_index`）。footer 在 marker 处理成功后 send。测试 `test_forwards_entry_notifications_in_order` 断言顺序：Entry → UpdateParent → BlockFooter。

这是 [23-RPC与Geyser.md](23-RPC与Geyser.md) 的账本侧入口；本 crate 不实现具体插件。

---

## 14. 测试证据

按技能要求，实现阅读前先扫了 `ledger/src/blockstore/tests.rs` 与 `ledger/src/blockstore_processor.rs` 的 `#[cfg(test)]`。下列是行为契约，不是「测试都跑过」——本任务未执行 `cargo test`。

### 14.1 Blockstore ingest / 信号 / 图

| 测试 | 锁定的行为 |
|---|---|
| `test_insert_data_shreds_basic` / `_reverse` / `_consecutive` | 乱序插入只增加 received；连续前缀才推 consumed |
| `test_data_set_completed_on_insert` | DATA_COMPLETE 闭合才产生 `CompletedDataSetInfo` |
| `test_new_shreds_signal` | 无连续前缀不唤醒 Replay；补洞后合并为一次信号 |
| `test_completed_shreds_signal*` | full 才发 completed；orphan 也可 full；多 slot 一批发出 |
| `test_handle_chaining_basic` / `_missing_slots` / `test_forward_chaining_is_connected` | parent/child、orphan、connected 传播 |
| `test_should_insert_data_shred` / `_coding_shred` | root 以下拒绝；last_index 冲突 |
| `test_recovery` / `test_skip_alt_recovery` | FEC 恢复只在 Original |
| `test_duplicate_slot` / `test_duplicate_last_index*` | duplicate proof；冲突 last_index 可标死 |
| `test_chained_merkle_root_*` | SIMD-0340 前后向一致性；不一致报 duplicate |
| `test_set_roots` / `test_scan_and_fix_roots` | root 列与修补 |
| `test_trusted_insert_shreds` | trusted 跳过检查 |
| `test_invalid_parent_info_marks_dead` | header/parent 冲突标死 |

### 14.2 Processor / 重放到 Bank

| 测试 | 锁定的行为 |
|---|---|
| `test_process_blockstore` 辅助函数 | genesis → `process_blockstore_from_root`；先 `install_scheduler_pool` |
| `test_process_blockstore_with_custom_options` | ReadOnly 必须重新 open，否则看不到 Primary 写入 |
| `test_process_blockstore_with_two_forks` / `_and_squash` | 分叉都 full 则都进 BankForks；squash 后只留主叉 |
| `test_process_blockstore_with_dead_slot` / `_dead_child` | dead 不重放 |
| `test_process_blockstore_with_incomplete_slot` | 半截槽启动时不处理 |
| `test_process_ledger_simple` / `_with_one_tick_per_slot` | ticks 与 bankhash |
| `test_process_entries_*collision*` | 账户冲突由 scheduler 排序；失败不影响其它成功 tx 的 bankhash（`test_transaction_result_does_not_affect_bankhash`） |
| `test_process_blockstore_from_root` | 从非 0 的 snapshot-like root 继续 |
| `test_confirm_slot_entries_async_sigverify_fail` | 异步验签失败 |
| `test_confirm_slot_block_with_markers_*` | 无 Alpenglow 时 BlockMarker 失败；有则成功 |
| `test_confirm_slot_rejects_alpentick_before_footer` | Alpentick 必须在 footer 之后 |
| ~~`test_supermajority_root_from_vote_accounts`~~（已移除，`supermajority_root_from_vote_accounts` 删除） | 启动期发现 cluster root（已移除） |
| ~~`test_process_next_slots_sets_vote_only_bank_during_migration`~~ | 迁移期子 bank 为 vote-only（已移除） |
| ~~`test_startup_replay_enable_waits_for_poh_service_when_started`~~ | 启用 Alpenglow 与 PoH 的交互（已移除） |
| `test_process_blockstore_with_supermajority_root_readonly`（ReadOnly 分支仍存活，不写 root） | ReadOnly 路径不写 root |
| `test_forwards_entry_notifications_in_order` | Entry → UpdateParent → BlockFooter |

### 14.3 Shredder / 其它

`ledger/src/shredder.rs`：`test_data_shredder`、`test_data_and_code_shredder`、`test_shred_fec_set_index`、`test_components_single_entry_batch_matches_entries`。`ledger/src/leader_schedule_cache.rs`：`test_new_cache`、`test_retain_latest`、`test_next_leader_slot*`。`ledger/src/entry_notifier_service.rs`：顺序转发。

覆盖缺口（静态观察，非运行结论）：

- 生产路径 `Validator` 打开 Blockstore 的失败（磁盘满、RocksDB 损坏）主要靠集成/运维，而不是 ledger 单测。
- Alternate 列的 RPC 通知明确「当前不通知 completed data set」。
- `completed_slots` channel 满时的 datapoint 路径没有单测断言。
- GPU `sigverify_shreds` 依赖硬件；CPU 路径有单测。

---

## 15. 重新实现检查清单

要做出行为等价的教学版账本，至少需要：

1. **分片编码**
   - 32:32 Reed-Solomon，coding 编码整片 data shred。
   - chained merkle：FEC i 的 chained root = FEC i-1 的 merkle root。
   - 对 merkle root 签一次，64 片共享签名 + 各自 proof。
   - `LAST_SHRED_IN_SLOT` 蕴含 `DATA_COMPLETE_SHRED`。
   - parent_offset 为 u16。

2. **存储**
   - 按第 4 节的 24 个 CF 名与键布局（或提供迁移）。
   - `AccessType` 三态与「ReadOnly = 打开瞬间快照」。
   - 一次 insert 用一个 write batch：shred + meta + index + erasure + merkle。

3. **SlotMeta 不变量**
   - `consumed` = 从 0 起连续前缀。
   - `full ⇔ consumed == last_index+1`。
   - `connected ⇔ (是 root) ∨ (parent connected ∧ full)`。
   - 只对 Original 做 chaining 与 completed 信号。

4. **信号**
   - consumed 前进且 parent connected → replay wakeup（可丢失）。
   - newly full Original → completed slots 向量。
   - UpdateParent 只是 wakeup。

5. **重放**
   - 只把 full slot 在启动时打进 BankForks；半截留给运行期 ReplayStage。
   - entry：验 tick → 验 PoH 哈希链 → 验签 → scheduler 执行 → freeze 对 bankhash。
   - 失败标 dead（Primary）；ReadOnly 不写。
   - 执行前 Bank 必须有 unified scheduler（slot 0 纯 tick 除外）。

6. **垃圾回收**
   - root 只追加 `cf::Root`。
   - FIFO purge 从 0 删到 `lowest_cleanup_slot`；特殊列靠 compaction filter。
   - 不能在 hard-fork 删未来槽的同时 `set_max_expired_slot`。

7. **验收（客观）**
   - 乱序插入 data shred，`get_slot_entries` 在 consumed 追上后得到与 leader 相同的 `Vec<Entry>`。
   - 丢掉部分 data、保留足够 coding，recovery 后 slot 能 full。
   - `test_completed_shreds_signal` 的语义：缺首片不 complete。
   - 两条分叉都 full 时 `process_blockstore_from_root` 产生两个 frozen bank。
   - 故意改 bankhash → dead，且 ReadOnly 打开不会写入该标记。

可替换实现：RocksDB 可换成其它 KV（但 range-delete 与 compaction filter 语义要自己做）；Reed-Solomon 库可换；线程名、metrics 名、channel 容量是实现选择。不可替换：shred 线格式、FEC 比例、SlotMeta 连通性归纳、completed 的定义、重放与 leader 执行结果一致。

---

## 16. 源码阅读建议顺序

1. `ledger/src/blockstore/tests.rs`：`test_insert_data_shreds_basic`、`test_new_shreds_signal`、`test_completed_shreds_signal`、`test_handle_chaining_basic`（先建立预期）。
2. `ledger/src/blockstore_options.rs` + `ledger/src/blockstore_db.rs` · `Rocks.open` +0 (L100) + `ledger/src/blockstore/column.rs` 的 `NAME` 常量。
3. `ledger/src/blockstore_meta.rs`：`SlotMeta`、`ConnectedFlags`、`ErasureMeta::should_recover_shreds`。
4. `ledger/src/blockstore.rs`：`do_open` → `do_insert_shreds_locked` → `check_insert_data_shred` → `insert_data_shred` → `handle_chaining` → `commit_slot_meta_working_set` → `send_signals`。
5. `ledger/src/shredder.rs` + `shred/merkle.rs:make_shreds_from_data` + `finish_erasure_batch`。
6. `ledger/src/blockstore_processor.rs` 测试 `test_process_ledger_simple`，再读 `process_blockstore_from_root` → `load_frozen_forks` → `confirm_slot` → `process_entries`。
7. `ledger/src/blockstore/blockstore_purge.rs` + `ledger/src/blockstore/cleanup_service.rs`。
8. 回到 `core/src/validator.rs` 加载账本、`core/src/window_service.rs` 插入、`core/src/replay_stage.rs` 等待 `ledger_signal_receiver`（[02](02-运行入口与生命周期.md)、[14](14-TVU重放修复与窗口.md)）。
9. 对照 [06](06-数据模型持久化与状态机.md) 把 CF 与 Bank/AccountsDb/snapshot 放进同一张状态图；对照 [18](18-Turbine广播.md) 看 leader 如何调用 Shredder；对照 [21](21-Runtime与Bank.md) 看 `schedule_transaction_executions` / `freeze`；对照 [24](24-快照与启动引导.md) 看 `try_load_bank_forks_from_snapshot`。

相邻但本篇只点到为止的模块：`ledger/src/sigverify_shreds.rs`（验签 stage）、`shred/filter.rs`（入站丢弃规则）、`bigtable_*`（历史归档）、`ledger/src/ancestor_iterator.rs` / `ledger/src/rooted_slot_iterator.rs`（RPC 与 repair 遍历）。
