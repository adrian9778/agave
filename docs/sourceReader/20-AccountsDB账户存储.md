# 20 AccountsDB 账户存储

> 状态：已复核（HEAD 对齐）
> 生成日期：2026-08-15
> 基准提交：`cce236efca337cc2cc1590503a9ff66304c11878`（当前 HEAD）
> 复核日期：2026-12-17（对照 `adrian @ cce236efca337cc2cc1590503a9ff66304c11878` 重核）
> 上一版基准：`a949e797668070e5493bca693c5f1e9fced8b161`（区间 103 提交）
> 工作区：clean
> 源码范围：`accounts-db/src/**`（尤其 `accounts_db.rs`、`accounts.rs`、`accounts_index.rs`、`append_vec.rs`、`accounts_cache.rs`、`accounts_file.rs`、`ancestors.rs`、`accounts_hash.rs`、`partitioned_rewards.rs`）、`bucket_map/`、以及 Bank/snapshot 的直接调用边界（`runtime/src/bank.rs`、`runtime/src/serde_snapshot.rs`、`runtime/src/accounts_background_service.rs`）
> 生成方式：源码、测试、配置与部署资产静态分析

## 快速摘要

### 架构总览（模块与依赖）

`solana-accounts-db` 是验证节点的**账户版本仓库**，不是 `Bank`。`Bank`（见 [21-Runtime与Bank.md](21-Runtime与Bank.md)）只是某个 slot 上的可执行视图；真正按 pubkey × slot 保存账户字节的是 `AccountsDb`。

依赖方向必须保持：`runtime::Bank` → `accounts::Accounts` → `AccountsDb` → `AppendVec` / `AccountsIndex` → `solana-bucket-map`。`accounts-db` 不依赖 `core`、Gossip 或 SVM。快照打包、归档、下载属于 [24-快照与启动引导.md](24-快照与启动引导.md)；本 crate 只提供「flush 到 disk 的 storage」和「从 storage 重建 index」。更高层的 slot/fork/root 状态机见 [06-数据模型持久化与状态机.md](06-数据模型持久化与状态机.md)。

运行期有四层数据：

1. **写缓存** `AccountsCache`：未 root / 未 flush 的最新版本，按 slot 分桶。
2. **主索引** `AccountsIndex`：pubkey → `SlotList<(Slot, AccountInfo)>`，`AccountInfo` 只存 `store_id + offset + is_zero_lamport`。
3. **持久化文件** `AccountStorage`：每个 slot 至多一个 `AppendVec`（shrink 进行中会短暂出现第二个）。
4. **只读缓存** `ReadOnlyAccountsCache`：从 storage 读出后的热账户，不参与正确性。

### 核心调用序列（逐步逻辑）

代表性功能：**Bank 提交一笔交易的账户写，随后在同一 fork 上再 load 出来。**

1. `Bank::commit_transactions`（`runtime/src/bank.rs`）收集要写的账户，调用 `enqueue_on_chain_accounts_lt_hash_updates`，再 `Accounts::store_accounts_seq`。
2. `Accounts::_store_accounts` 可选通知 Geyser，然后 `AccountsDb::store_accounts_unfrozen`。
3. `write_accounts_to_cache` 把每个 pubkey 的**本批最后一次**写入 `AccountsCache`；零 lamport 且祖先上也没有该账户时直接跳过。
4. `Bank::get_account` / SVM 的 `TransactionProcessingCallback::get_account_shared_data` 走 `Accounts::load_with_fixed_root` → `AccountsDb::do_load`。
5. `do_load` 先查写缓存 `AccountsCache::load_latest(pubkey, ancestors)`；未命中再查主索引 `latest_slot`，最后用 `AccountInfo` 的 `(store_id, offset)` 从 `AppendVec` 读字节。
6. slot 成为 root 后 `Accounts::add_root` → `AccountsCache::add_root`。后台 `AccountsBackgroundService` 调用 `flush_accounts_cache`，把 rooted 缓存写成 `{slot}.{id}` 的 AppendVec，并 `upsert` 进主索引。
7. 之后 `clean_accounts` 丢掉被更新覆盖的旧 root 版本；`shrink_candidate_slots` 把稀疏 AppendVec 重写成只含活账户（外加必要的 tombstone）。

### 易错点与边界条件

- `AccountsDb::load` **对零 lamport 账户返回 `None`**（`do_load` 之后再 filter）。零 lamport 仍可能以 tombstone 留在 AppendVec 里，直到「不新于最新 full snapshot slot」才能真正删掉，否则增量快照会丢删除。
- 写路径**不更新主索引**。主索引只在 flush / shrink / squash / `generate_index` 时更新。load 必须先看写缓存。
- `LoadHint::FixedMaxRoot` 假定 load 期间 `max_root` 不变（Banking / Replay 热路径）。RPC 必须用 `Unspecified`，否则 concurrent clean 会让 fast-path 误判。
- 同一 slot 内一个 pubkey 只应有一个最新版本。`generate_index_for_slot` 遇到同 slot 重复会 panic（测试 `test_generate_index_duplicates_within_slot`）。
- 扫描会 `ScanGuard` pin 住 `max_root`；clean / flush-with-clean 不能越过正在扫描的最小 root。
- 本篇**未运行**测试；行为以源码与测试名为证据。快照包内的 tar/zstd 布局属于 24，本文不复述。

---

## 目录

- [1. Why：为什么账户必须按 slot 版本存](#1-why为什么账户必须按-slot-版本存)
- [2. 给新手的心智模型](#2-给新手的心智模型)
- [3. Crate 边界与模块地图](#3-crate-边界与模块地图)
- [4. 核心类型](#4-核心类型)
- [5. 账户如何按 slot 版本存储](#5-账户如何按-slot-版本存储)
- [6. Ancestors：fork 可见性](#6-ancestorsfork-可见性)
- [7. Index 查找](#7-index-查找)
- [8. 从 Bank 进来的 load / store](#8-从-bank-进来的-load--store)
- [9. 写缓存、root 与 flush](#9-写缓存root-与-flush)
- [10. AppendVec 与 AccountsFile](#10-appendvec-与-accountsfile)
- [11. Clean、Shrink、Ancient](#11-cleanshrinkancient)
- [12. Scan](#12-scan)
- [13. Hash 计算](#13-hash-计算)
- [14. Partitioned rewards 配置边界](#14-partitioned-rewards-配置边界)
- [15. 与 snapshot 的关系边界](#15-与-snapshot-的关系边界)
- [16. bucket_map：磁盘索引底层](#16-bucket_map磁盘索引底层)
- [17. 并发、失败与副作用](#17-并发失败与副作用)
- [18. 测试如何覆盖这些路径](#18-测试如何覆盖这些路径)
- [19. 关键代码关系表](#19-关键代码关系表)
- [20. 必须保持的契约 vs 可替换实现](#20-必须保持的契约-vs-可替换实现)
- [21. 源码阅读建议顺序](#21-源码阅读建议顺序)
- [22. 重新实现检查清单](#22-重新实现检查清单)

---

## 1. Why：为什么账户必须按 slot 版本存

Solana 的账本是**分叉的**：同一时刻可以有多条未确认的 slot 链。每条链上同一个 pubkey 的账户内容可以不同。验证节点必须同时：

1. **执行当前 tip**：BankingStage / ReplayStage 按本 fork 的祖先看到「最新」账户。
2. **保留未 root 的旧版本**：分叉被选中前，不能丢掉另一条 fork 还需要的账户。
3. **在 root 之后回收**：一旦 slot 成为 root，比它更旧且已被覆盖的版本可以删；但删除不能破坏增量快照对「账户被删」的观察。
4. **崩溃恢复**：进程重启后不能从 genesis 重放全部历史，必须从 snapshot 里的 AppendVec 重建索引。

因此存储模型不是「一张 pubkey → Account 的哈希表」，而是：

> 每个 pubkey 有一条按 slot 排列的版本链；读的时候用 `Ancestors`（本 Bank 可见的 slot 集合）选出最新可见版本；写的时候只追加到当前 slot，绝不原地改旧 slot 的文件。

`accounts-db/src/accounts_db.rs` 文件头把设计动机写得很直白：AppendVec 只存单个 slot 的账户；并发单线程追加 + 多读者；索引里保存「文件 + offset」；唯一需要写锁的内存结构是索引。

## 2. 给新手的心智模型

把 AccountsDb 想成「带分叉的 git」，不要想成 SQL 表。

| git 概念 | AccountsDb |
|---|---|
| commit | 一个 slot 里被 store 的那批账户 |
| branch | `Ancestors`：从 genesis/root 走到当前 Bank 的 slot 集合 |
| working tree | `AccountsCache` 里尚未 flush 的 rooted/unrooted 写入 |
| blob 对象库 | `AppendVec` 文件 |
| 对象地址 | `AccountInfo { store_id, offset }` |
| `git gc` | `clean_accounts` + `shrink_*` |
| packfile | snapshot 归档（24 的职责；本 crate 只交出 storage 列表） |

`Bank` 持有 `Arc<Accounts>`，所有 fork 上的 Bank **共享同一个** `AccountsDb`。fork 隔离完全靠「索引里每个 pubkey 的 slot 列表」+「读时传入的 `Ancestors`」。

```mermaid
flowchart TB
  subgraph runtime["runtime crate"]
    Bank["Bank.rc.accounts"]
    ABS["AccountsBackgroundService"]
    Snap["serde_snapshot / SnapshotPackage"]
  end
  subgraph adb["accounts-db crate"]
    Accounts["Accounts: 锁 + 门面"]
    ADB["AccountsDb"]
    Cache["AccountsCache 写缓存"]
    ROC["ReadOnlyAccountsCache"]
    Idx["AccountsIndex"]
    Stor["AccountStorage slot→AppendVec"]
  end
  subgraph disk["磁盘"]
    AV["accounts/.../{slot}.{id}"]
    BM["bucket_map mmap 索引可选"]
  end
  Bank --> Accounts
  ABS --> ADB
  Snap --> ADB
  Accounts --> ADB
  ADB --> Cache
  ADB --> ROC
  ADB --> Idx
  ADB --> Stor
  Stor --> AV
  Idx --> BM
```

## 3. Crate 边界与模块地图

crate `solana-accounts-db`，`accounts-db/src/lib.rs`。整个 crate 被 `#![cfg(feature = "agave-unstable-api")]` 守门。`append_vec` 与 `read_only_accounts_cache` 默认是 `mod`（crate 私有），仅 `dev-context-only-utils` 时 `pub`。

| 路径 | 职责 |
|---|---|
| `accounts.rs` | Bank 看到的门面：`Accounts { accounts_db, account_locks }`；load/store/scan/lock |
| `accounts_db.rs` | 编排：cache、index、storage、flush、clean、shrink、hash、generate_index |
| `accounts_db/accounts_db_config.rs` | `AccountsDbConfig` 与测试/bench 默认值 |
| `accounts_cache.rs` | 写缓存：`DashMap<Slot, SlotCache>` + pubkey 辅助索引 |
| `read_only_accounts_cache.rs` | 读缓存：分片 DashMap，高低水位淘汰 |
| `accounts_index.rs` | 主索引 + 二级索引（program id / SPL owner / mint） |
| `accounts_index/in_mem_accounts_index.rs` | 单个 bin：内存 HashMap + 可选 disk bucket |
| `accounts_index/bucket_map_holder.rs` | 把 `solana-bucket-map` 接到索引；age / flush / evict |
| `accounts_index/account_map_entry.rs` | 一个 pubkey 的 `slot_list` + `ref_count` |
| `account_info.rs` | 8 字节 `AccountInfo`：store_id + 压缩 offset + zero-lamport 位 |
| `account_storage.rs` | `slot → AccountStorageEntry`；shrink 期间的双 storage |
| `account_storage_entry.rs` | 一个 storage：AppendVec + alive 计数 + tombstone + obsolete |
| `accounts_file.rs` | `AccountsFile::AppendVec` 枚举；文件名 `{slot}.{id}` |
| `append_vec.rs` / `append_vec/meta.rs` | mmap 追加文件与 on-disk meta |
| `ancestors.rs` | `Ancestors` = `RollingBitField` |
| `accounts_hash.rs` | `AccountLtHash` / `AccountsLtHash` 新类型 |
| `accounts_scan.rs` | `ScanGuard`、`ScanTracker`、`ScanError` |
| `storable_accounts.rs` | 把「要写入的账户列表」抽象成 trait，避免拷贝 |
| `partitioned_rewards.rs` | 每 block 最多写多少 stake 奖励账户的配置 |
| `scheduling-utils/thread_aware_account_locks.rs` (原 `account_locks.rs`，已迁移) | 交易级读写锁，防止并行 Banking 改同一账户 |
| `obsolete_accounts.rs` | 文件内已对索引不可见、但快照仍可能需要的账户 |
| `ancient_append_vecs.rs` | 把超过约一个 epoch 的旧 storage 打包合并 |
| `accounts_update_notifier_interface.rs` | Geyser 通知 trait |
| `bucket_map/` | 独立 crate：mmap 并发 map，索引磁盘后端 |

`runtime` 里与本 crate 紧耦合、但不属于本篇实现范围的文件：

- `runtime/src/bank.rs`：`BankRc.accounts`、`store_accounts`、`get_account*`、`freeze`、`get_snapshot_storages`
- `runtime/src/bank/accounts_lt_hash.rs`：增量 lt-hash 更新（运行期不重扫全库）
- `runtime/src/accounts_background_service.rs`：flush / clean / shrink / 触发 snapshot
- `runtime/src/serde_snapshot.rs`：`reconstruct_accountsdb_from_fields` / `reconstruct_single_storage`

## 4. 核心类型

### 4.1 `Accounts`：Bank 的同步门面

```text
accounts.rs
pub struct Accounts {
    pub accounts_db: Arc<AccountsDb>,
    pub(crate) account_locks: Mutex<AccountLocks>,
}
```

- 所有 fork 的 Bank 共享同一个 `Arc<Accounts>`（进而共享同一个 `AccountsDb`）。
- `account_locks` 只保护「正在被 Banking/Replay 处理的交易账户」，与持久化无关。写锁互斥、读锁可共享；重复 pubkey 或超过 `tx_account_lock_limit` 会在加锁前被 `validate_account_locks` 拒绝。

### 4.2 `AccountsDb`

关键字段（`accounts_db.rs:AccountsDb`）：

| 字段 | 作用 |
|---|---|
| `accounts_index` | pubkey 主索引 |
| `storage` | slot → 当前 AppendVec |
| `accounts_cache` | 写缓存 |
| `read_only_accounts_cache` | 读缓存 |
| `shrink_candidate_slots` | 待 shrink 的 slot |
| `uncleaned_pubkeys` | flush 时记下的「可能需要 clean」的 pubkey |
| `dirty_stores` | 刚 root 或刚删账户、可能含零 lamport 的 storage |
| `write_version` | 全局原子计数；**Geyser 通知用**，不再作为 AppendVec 内排序依据 |
| `max_root` | `add_root` 见到的最大 root |
| `latest_full_snapshot_slot` | 零 lamport 能否彻底删除的闸门 |
| `partitioned_epoch_rewards_config` | 奖励分区写入速率（配置，不是奖励算法本身） |
| `thread_pool_foreground` / `_background` | 交易路径 vs ABS 后台 |
| `accounts_update_notifier` | 可选 Geyser |
| `scan_tracker` | 进行中的 scan，限制 clean 推进 |

### 4.3 `AccountInfo`（索引值，8 字节）

`account_info.rs` 明确：`AccountInfo` **不在程序重启之间作为权威持久化**；磁盘 bucket 会存它，但启动时 bucket 会重建。它只是运行期指针：

- `store_id: u32`（`AccountsFileId`）
- 31 bit 压缩 offset：真实 offset = `offset_reduced * 8`（因为 AppendVec 8 字节对齐）
- 1 bit `is_zero_lamport`

最大可表达 offset 对应 16 GiB，与 `MAXIMUM_APPEND_VEC_FILE_SIZE` 一致。未对齐 offset 会在构造时 assert（`test_alignment`）。

`StorageLocation` 当前**只有** `AccountsFile(id, offset)`。写缓存位置**不**进主索引。

### 4.4 `AccountMapEntry`

一个 pubkey 一条：

- `slot_list: SmallVec<[(Slot, AccountInfo); 1]>`：该 pubkey 仍然「活着」的 slot 版本
- `ref_count: u32`：活 storage 中出现该 pubkey 的次数；注释写明正常账户多为 1，不应接近 storage 总数上限

clean 会从 `slot_list` 去掉被更新覆盖的旧 root；`ref_count` 同步 unref。

## 5. 账户如何按 slot 版本存储

### 5.1 不变式

1. **一个 slot 对应至多一个权威 AppendVec**（`AccountStorage.map`）。shrink 时 `shrink_in_progress_map` 会短暂再放一个新文件；drop `ShrinkInProgress` 后用新文件替换 map 里的旧文件。
2. **AppendVec 只追加、不改旧记录。** 同一 pubkey 在同一 slot 被写多次时，写缓存里只保留最后一次（`SlotCache::insert` 覆盖 DashMap 条目）。flush 时每个 pubkey 只写一次。
3. **主索引的 slot_list 对每个 pubkey 每个 slot 至多一条。** `InMemAccountsIndex::upsert` 在同 slot 重复写入时替换该 slot 的 `AccountInfo`。
4. **读可见性 = ancestors ∪（≤ max_root 的 root）。** 更高 slot 的 root 如果不是本 Bank 的祖先，属于另一条 fork，不可见。`AccountsIndex::latest_slot` 与 `AccountsCache::load_latest` 都先穷尽 ancestors，命中就立刻返回。
5. **零 lamport 在 `load()` 对外不可见**，但可能作为 tombstone 留在文件里，好让增量快照看见删除。

### 5.2 一个 pubkey 的生命周期（正常路径）

```mermaid
stateDiagram-v2
  [*] --> Cached: store_accounts_unfrozen
  Cached --> IndexedStored: flush_slot_cache / upsert
  IndexedStored --> NewerVersion: 后续 slot 再 store+flush
  NewerVersion --> ObsoleteInFile: clean 从 slot_list 移除旧条目
  ObsoleteInFile --> DeadFile: 文件内无活账户且可 purge
  IndexedStored --> Shrunk: shrink 重写到新 AppendVec
  Shrunk --> IndexedStored
  Cached --> Purged: Bank drop / remove_unrooted_slots
```

测试锚点：

- `test_account_one` / `test_account_many` / `test_account_update`：同 pubkey 多 slot 更新后，ancestors 看到最新值。
- `test_accounts_unsquashed`：未 squash 时旧 slot 的版本仍在。
- `test_accountsdb_latest_ancestor` / `test_accountsdb_latest_ancestor_with_root`：ancestors 选择规则。
- `test_accountsdb_add_root`：root 之后，不包含该 slot 的 ancestors 仍能通过 root 路径读到。

### 5.3 文件布局（只写代码里出现的）

磁盘路径由调用方传入的 `paths` 决定；空 paths 时测试用临时目录。每个 storage 文件名：

```text
AccountsFile::file_name(slot, id) => "{slot}.{id}"
```

例如 slot 100、id 7 → `100.7`。

AppendVec 里**一条账户记录**的内存布局（`append_vec/meta.rs` + `append_vec.rs::append_accounts`）：

| 字段 | 类型 / 大小 | 代码来源 |
|---|---|---|
| `StoredMeta.write_version_obsolete` | `u64` | 当前写入固定为 `0`；注释说明多 AppendVec/slot 已废弃，顺序以追加次序为准 |
| `StoredMeta.data_len` | `u64` | 账户 data 字节数 |
| `StoredMeta.pubkey` | `Pubkey`（32） | |
| `AccountMeta.lamports` | `u64` | |
| `AccountMeta.rent_epoch` | `Epoch` | |
| `AccountMeta.owner` | `Pubkey` | |
| `AccountMeta.executable` | `bool` | |
| `ObsoleteAccountHash` | `[u8; 32]` | 写入时用 `ZEROED`；历史兼容占位，不再存账户哈希 |
| 账户 data | `data_len` 字节 | |
| padding | 使整条记录 `u64` 对齐 | `u64_align!(STORE_META_OVERHEAD + data_len)` |

`STORE_META_OVERHEAD = 136`，并由 `size_of::<StoredMeta>() + size_of::<AccountMeta>() + size_of::<ObsoleteAccountHash>()` 的编译期 assert 锁死。单文件上限 `MAXIMUM_APPEND_VEC_FILE_SIZE = 16 GiB`。

`AccountMeta` / `StoredMeta` 都标了 `#[repr(C)]`，注释写明会进 mmap 与 snapshot 文件，布局必须在集群内稳定。除此之外的打包格式（tar、manifest、bank fields）不在本 crate。

不要把 `write_version` 当成「同 slot 多版本的排序键」：运行期 `AppendVec` 写入的 `write_version_obsolete` 恒为 0；Geyser 用的是 `AccountsDb::write_version` 原子计数，与文件内容无关。

### 5.4 Tombstone 与 Obsolete

`AccountStorageEntry` 区分两类「文件里有、索引里没有」的记录：

| 机制 | 含义 | 何时出现 |
|---|---|---|
| `tombstone_offsets` | 零 lamport、已从索引删掉，但必须留在文件里直到增量快照传播删除 | shrink 把 zero-lamport-single-ref 账户写成 tombstone 而不是活账户 |
| `obsolete_accounts` | 账户仍在文件中，rebuild 时必须跳过 | (1) 账户被写到更新的 slot；(2) 零 lamport 且不新于最新 full snapshot |

`obsolete_accounts.rs` 的 `filter_obsolete_accounts` 按「标记过时的 slot ≤ 给定 slot」过滤。`account_storage_entry.rs` 的 `scan_accounts` 测试 `test_scan_accounts_excludes_obsolete_and_tombstones` 断言扫描会跳过这两类。

`can_purge_zero_lamport_accounts(slot)`：若从未拍 full snapshot（`latest_full_snapshot_slot == None`）则允许 purge；否则只有 `slot <= latest_full_snapshot_slot` 才允许。这是增量快照正确性的硬闸门。

## 6. Ancestors：fork 可见性

`ancestors.rs`：

```text
pub struct Ancestors {
    ancestors: Vec<(Slot, BankId)>,  // 现为按 (Slot, BankId) 排序的向量
}
```

旧实现中的 `RollingBitField`（`rolling_bit_field.rs`，已移除）已被简化为由 `accounts-db/src/ancestors.rs` 直接维护排序向量 `Ancestors`。

常用 API：

| 方法 | 行为 |
|---|---|
| `From<Vec<(Slot, BankId)>>` | **先 sort + dedup** 构建 Ancestors |
| `contains_key` / `contains_slot` | 该 slot 是否在 Ancestors 中 |
| `max_slot` | 获取最大 slot |
| `keys` / `iter_slots` | 迭代全部 slot |

Bank 如何构造（`runtime/src/bank.rs`）：

- genesis Bank：`Ancestors::from(vec![bank.slot()])`，通常是 `[0]`。
- `new_from_parent`：`[new.slot] ++ parents_iter().map(slot)`，即本 slot + 整条父链。

`Bank` 把这份 `ancestors` 原样传给每一次 load/store/scan。AccountsDb **不**自己维护「当前 fork」；它是无状态的，每次查询都要带 ancestors。

`test_ancestors_permutations` / `test_ancestors_smaller` 用 HashSet 对照 bitfield 的 contains 正确性。

## 7. Index 查找

### 7.1 分桶

`AccountsIndex` 把 pubkey 空间切成 `bins` 个 `InMemAccountsIndex`（默认 `BINS_DEFAULT = 8192`，测试用 2）。`PubkeyBinCalculator` 从 pubkey 的若干字节取 bit 作为 bin。`get_bin(pubkey)` O(1) 定位。

每个 bin：

- 内存：`RwLock<HashMap<Pubkey, Box<AccountMapEntry>>>`
- 可选磁盘：`Option<Arc<BucketApi<(Slot, AccountInfo)>>>`，来自 `BucketMapHolder.disk`

`IndexLimit::InMemOnly`（测试默认）不建磁盘索引；生产可配 `Threshold { num_bytes, ... }`，超限就把「正常」条目（`slot_list.len()==1 && ref_count==1`）flush 到 bucket_map 并从内存驱逐。

### 7.2 `latest_slot`：从 slot_list 选版本

`accounts_index.rs:latest_slot(ancestors, slot_list, max_root_inclusive)`：

1. 若 `ancestors` 非空：从 slot_list **反向**扫，取 ancestors 里 **slot 最大**的那条。命中则**立刻返回**，不再看 root。
2. 否则：在 `slot <= max_root_inclusive`（缺省 `Slot::MAX`）里取 slot 最大的。

注释写明：若存在「比最新 ancestor 更新、但不是 ancestor 的 root」，那是另一条 fork，不能返回。这与 `AccountsCache::load_latest` 一致：ancestors 穷尽之后，root 搜索的上界是 `ancestors.min_slot()`，不是 `max_slot()`。

`get_with_and_then` 把 `max_root` 设成 `ancestors.min_slot()` 再调用上面的逻辑——因为 root 回退路径的上界就是祖先链的最小 slot。

### 7.3 upsert / replace / delete

| 符号 | 用途 |
|---|---|
| `AccountsIndex::upsert(new_slot, old_slot, pubkey, info, reclaims, reclaim)` | flush 路径。`UpsertReclaim::ReclaimOldSlots` 把更旧版本放进 `reclaims`；`IgnoreReclaims` 只覆盖同 slot |
| `replace(new_slot, old_slot, ...)` | shrink：slot_list 里把 `old_slot` 换成新 storage 的 AccountInfo；找不到 `old_slot` 则 panic |
| `delete` | flush 时零 lamport + `ReclaimOldSlots`：整条 pubkey 从索引删掉，自己的新条目作为 tombstone reclaim |

`ref_count` 随 slot_list 增删变化。clean 的 `clean_rooted_entries` 还会：若只剩一条零 lamport 且 `ref_count` 对得上，把这最后一条也 reclaim 成 tombstone。

### 7.4 二级索引

可选，由 `AccountSecondaryIndexes` 打开：

- `AccountIndex::ProgramId`
- `AccountIndex::SplTokenOwner`
- `AccountIndex::SplTokenMint`

`IndexKey` 对应三种查询键。二级索引**不是** get/store 的真相源；注释写明它与主索引更新非原子，只服务 frozen Bank 上的 `scan`（RPC `getProgramAccounts` 一类）。主索引条目被删时，调用方必须把 `handle_dead_keys` 返回的 pubkey 交给 `purge_secondary_indexes_for_dead_keys`，否则泄漏。

### 7.5 写缓存侧的辅助索引

`AccountsCacheIndex`：`pubkey → (max_slot, ref_count)`。`load_latest` 若 pubkey 不在此 index 则直接 `None`。`max_slot` 在 remove 后可能过期，调用方必须能容忍 miss。它**不是**主索引，只加速「这个 pubkey 最近有没有进过写缓存」。

## 8. 从 Bank 进来的 load / store

### 8.1 谁持有 AccountsDb

```text
Bank.rc: BankRc { accounts: Arc<Accounts>, parent, bank_id_generator }
Accounts { accounts_db: Arc<AccountsDb>, account_locks }
```

所有子 Bank `new_from_parent` 克隆同一 `Arc<Accounts>`。`bank_id` 区分「同一个 slot 的不同 Bank 实例」（重复 slot / 被废弃的 fork）。

### 8.2 Store：交易提交

热路径在 `Bank::commit_transactions`：

```mermaid
sequenceDiagram
  participant BS as BankingStage/Replay
  participant Bank as Bank
  participant Acc as Accounts
  participant ADB as AccountsDb
  participant Cache as AccountsCache
  participant Hash as accounts_lt_hash 线程
  BS->>Bank: commit_transactions
  Bank->>Bank: collect_accounts_to_store
  Bank->>Bank: update_bank_hash_stats
  Bank->>Hash: enqueue_on_chain_accounts_lt_hash_updates
  Note over Hash: 先 load 旧版本再 mix
  Bank->>Acc: store_accounts_seq(slot, accounts, bank_id, txs, ancestors)
  Acc->>ADB: notify_account_at_accounts_update? (Geyser)
  Acc->>ADB: store_accounts_unfrozen
  ADB->>Cache: write_accounts_to_cache
  ADB->>ADB: update_secondary_index_cached_accounts
```

注意交易路径用 **`store_accounts_seq`（Inline 更新二级索引）**，不是 `store_accounts_par`。代码引用 PR 31455：不要在 threadpool 里更新索引。Bank 的 `store_accounts`（非交易、例如 sysvar / 测试 / 奖励）走 `store_accounts_par`。

`write_accounts_to_cache` 从后往前扫，用 HashSet 去重，只写每个 pubkey 的最后一次。零 lamport 额外调用 `is_ancestor_zero_lamport`：

- 祖先上根本没有该账户 → skip（`num_ephemeral_accounts_skipped`，创建又立刻删的账户不必进缓存）
- 祖先上已经是零 lamport → skip
- 祖先上是非零 → 必须写入，以便后续 flush 变成 tombstone / 让哈希 mix-out

`Bank::store_accounts` 在 freeze 开始后会 `assert!(!self.freeze_started())`。`freeze()` 会先 `finish_accounts_lt_hash_updates`，再 `hash_internal_state`，再 `mark_slot_frozen`。

非交易写入（`store_account` / 奖励）还会先 `stakes_cache.check_and_store`，再 `enqueue_off_chain_accounts_lt_hash_updates`（调用方保证无重复 pubkey，可用线程池并行 load 旧版本）。

### 8.3 Load：SVM 与 RPC

SVM 加载账户：

```text
svm/src/account_loader.rs:AccountLoader::do_load
  → TransactionProcessingCallback::get_account_shared_data
runtime/src/bank.rs: impl TransactionProcessingCallback for Bank
  → Accounts::load_with_fixed_root(&self.ancestors, pubkey)
  → AccountsDb::load(..., LoadHint::FixedMaxRoot, PopulateReadCache::True)
```

`AccountLoader` 自己还有一层 `loaded_accounts`：同一笔交易里再次读同一 pubkey 不再打 AccountsDb；若缓存里 lamports==0 视为账户已释放，返回 None，且**绝不**从 map 删掉，以免又从 AccountsDb 读到旧值。

Bank 对外的几种 load：

| Bank API | Accounts API | LoadHint | 读缓存 |
|---|---|---|---|
| `get_account_with_fixed_root` | `load_with_fixed_root` | `FixedMaxRoot` | 填充 |
| `get_account_with_fixed_root_no_cache` | `load_with_fixed_root_do_not_populate_read_cache` | `FixedMaxRoot` | 不填充 |
| `get_account` / `get_account_modified_slot` | `load_without_fixed_root` | `Unspecified` | 填充 |

`get_account` 的注释承认 on-chain 代码有时会误走这条路径，所以用更安全的 `Unspecified`。

### 8.4 `do_load` 逐步

```text
1. 记下 starting_max_root
2. AccountsCache::load_latest(pubkey, ancestors) → 命中则 clone 返回
3. accounts_index.get_with_and_then → 得到 (slot, AccountInfo)
   没有条目 → None
4. read_only_accounts_cache.load(pubkey, slot) → 命中则返回
5. retry_to_get_account_accessor：用 (slot, store_id, offset) 去 storage 取 Arc<AccountStorageEntry>
   取到 → 读 AppendVec
   取不到 → 可能正在 flush/shrink/clean/purge，按 LoadHint 重试或走慢路径重新读索引
6. 可选写入 read-only cache
7. FixedMaxRoot 时若 max_root 变了只 warn，仍返回已读到的账户
8. AccountsDb::load 再 filter 掉零 lamport
```

`retry_to_get_account_accessor` 里有一张「读者 vs flusher/shrinker/cleaner/purger」的时序图（源码注释）。原则：先改索引再删旧 storage，所以重读索引一定能看到新位置或看到条目已消失。`FixedMaxRoot` 下失败不计入「可接受失败次数」，因为 ABS 落后是有界的；`Unspecified` 会计数，超过 `ABSURD_CONSECUTIVE_FAILED_ITERATIONS`（100）走慢路径。

原集成测试 `accounts-db/tests/accounts_db.rs::test_load_after_remove_unrooted_and_restore_to_same_slot`（覆盖「load 读到索引后、storage/cache 被 purge、同一 slot 又被 store 回来」的竞态）所在的 `accounts-db/tests/` 目录已不存在，该用例已删除。

### 8.5 加锁

`Bank::try_lock_accounts` → `Accounts::lock_accounts`：

1. 先不持锁：`validate_account_locks`（数量、重复）
2. 再拿 `account_locks` mutex，`try_lock_transaction_batch`
3. 与已有写锁冲突、或写锁与他人读锁冲突 → 该笔交易失败，不阻塞整批

只有 `Ok` 的交易在 `unlock_accounts` 时释放。QoS 已经失败的交易不会占锁（`accounts.rs` 测试里 `WouldExceedMaxBlockCostLimit` 的那笔）。

## 9. 写缓存、root 与 flush

### 9.1 写缓存结构

```text
AccountsCache
  cache: DashMap<Slot, Arc<SlotCache>>
  index: pubkey → (max_slot, refcount)
  unflushed_roots: BTreeSet<Slot>
  max_flushed_root
SlotCache
  DashMap<Pubkey, Arc<CachedAccount>>   // 每 slot 每 pubkey 一个最新版本
  is_frozen
  size / accounts_count（本 slot + 全局原子）
```

`store` 时若该 slot 还没有 `SlotCache` 就插入一个。同 slot 再次 store 同一 pubkey 只覆盖，不增加 `index` 的 refcount。

`add_root(slot)` **只**把 slot 放进 `unflushed_roots`，并 `max_root.fetch_max`。它不写盘。

未 root 的 slot **不会被 flush**。注释写明：没有 unflushed roots 时即使写缓存超过限额也不能减负，因为未 root 的数据还可能被别的 fork 读。死 fork 靠 `Bank::drop` → `purge_slot` 清缓存。

### 9.2 flush 触发

`flush_accounts_cache(force_flush, requested_flush_root)`：

- 生产路径 `requested_flush_root` 必须 `Some`（非 test 下 assert）。
- `force_flush == false` 且缓存没超限（默认 15e9 字节，`WRITE_CACHE_LIMIT_BYTES_DEFAULT`）则直接返回。
- 先 `flush_rooted_accounts_cache_with_clean`：对 `<= requested_flush_root` 的 root，跨 slot 只保留每个 pubkey 的最新版本再写盘（受进行中 scan 的 `max_clean_root` 限制）。
- 若仍超限，再 `flush_rooted_accounts_cache_without_clean`：每个 root 的每个账户都写盘，因为更新的 root 还可能被以后的 snapshot 需要。

`Bank::force_flush_accounts_cache` 用于 snapshot 前：必须把 `<= self.slot()` 的 root 全部落盘。ABS 在拍快照前 assert `slot <= fetch_max_flush_root()`。

### 9.3 `flush_slot_cache`

对单个 root：

1. 断言它仍在 `unflushed_roots`
2. 按 `PubkeysToStore::All` 或 clean 选出的子集，把账户 `write_accounts_to_storage` 进新建的 AppendVec
3. `update_index_for_flush`（`upsert` 或零 lamport 的 `delete`）
4. `handle_reclaims`：旧 storage 标记 obsolete / 可能整 slot 变死
5. 若 slot 没死：`reopen_storage_as_readonly`
6. `accounts_cache.remove_slot`：去掉 SlotCache，并对离开缓存的 pubkey `write_through_pubkeys`（磁盘索引）

flush 时该 slot 必须还不在写缓存之外存在第二份权威 storage——每个 slot 一个 flush 产物。

测试：`test_flush_slots_with_reclaim_old_slots`、`test_flush_defers_write_through_until_all_cached_slots_drop`、`test_flush_does_not_write_through_when_write_through_disabled`、`test_visibility_after_flush`。

## 10. AppendVec 与 AccountsFile

### 10.1 并发模型

`AppendVec`：

- 写：`ReadWriteState::Writable` 里一把 `append_lock`，**同一时刻只有一个追加者**
- 读：无锁。读者可以与追加并发；`current_len` 用 `Acquire/Release` 发布新长度
- 只读 reopen：flush 完成后 `reopen_as_readonly`，之后再 append 会 panic

实现是文件 mmap（具体 I/O 走 `agave_fs`）。`new_for_startup` 把「文件当前 size」当作 `current_len`，信任 snapshot 侧已经截到正确长度；内容正确性靠随后的 `generate_index` / 账户校验。

### 10.2 `AccountsFile` 枚举

```text
pub enum AccountsFile { AppendVec(AppendVec) }
pub enum AccountsFileProvider { AppendVec }  // 目前唯一实现
```

所有读写都 `match` 到 `AppendVec`。这是有意留的格式扩展点，但当前仓库只有这一种。

### 10.3 从 storage 读账户

`AccountsFile::get_stored_account_callback(offset, |StoredAccountInfo| ...)` 按 offset 解析 meta+data。`LoadedAccount` 枚举：

- `Stored(StoredAccountInfo)`：零拷贝借 mmap
- `Cached(Cow<Arc<CachedAccount>>)`：写缓存命中

`take_account()` 才会 `AccountSharedData` clone。

## 11. Clean、Shrink、Ancient

这三步由 `AccountsBackgroundService` 周期性驱动，也在 snapshot 请求里强制跑一遍。

### 11.1 Clean：删掉索引里已死的旧版本

`clean_accounts(max_clean_root_inclusive, is_startup)`：

1. 可选 `exhaustively_verify_refcounts`（调试）
2. `max_clean_root` 再与 `ScanTracker` 的最小进行中 scan root 取 min，避免扫到一半账户被回收
3. `construct_candidate_clean_keys`：来自 `uncleaned_pubkeys`（flush 写入）和 `dirty_stores`
4. 并行 `accounts_index.scan`：看每个候选的 slot_list
   - 最新 rooted 版本是零 lamport → 可能整条 purge
   - slot_list 长度 > 1 且最新 slot ≤ clean root → 回收更旧的
   - 索引里有、但不在任何 root 上 → 当成未 root 残留，purge
5. `clean_accounts_older_than_root` → `handle_reclaims`：unref、标 obsolete、空文件进 dead_slots、稀疏文件进 `shrink_candidate_slots`

零 lamport 且 `slot <= latest_full_snapshot_slot` 时，整个只剩 tombstone 的 storage 可以直接删。否则必须留着等增量快照。

测试覆盖很密：`test_clean_zero_lamport_and_dead_slot`、`test_clean_dead_slot_unrefs_reclaimed_pubkeys`、`test_clean_marks_reclaims_obsolete_at_new_slot`、`test_clean_reclaim_tombstones_zero_lamport_single_ref`、`test_clean_old_with_both_normal_and_zero_lamport_accounts`、`test_clean_retains_secondary_index_for_still_cached_key` 等。

### 11.2 Shrink：把一个 slot 的活账户重写进更小的文件

`shrink_candidate_slots`：

1. 取出候选；按 `AccountShrinkThreshold` 筛选
   - `TotalSpace { shrink_ratio }`（默认 0.80）：从全局活字节比例出发挑最稀疏的
   - `IndividualStore { shrink_ratio }`：每个文件单独看活字节比
2. 候选太少时从 `best_ancient_slots_to_shrink` 塞一个 ancient slot
3. 并行 `shrink_storage`

`shrink_storage`：

1. 若该 slot **还在写缓存里，直接 return**（flush 自己就会只写活账户）
2. `shrink_collect`：对照索引，把账户分成 one-ref / many-ref-newest / many-ref-old，并列出要 carry 的 tombstone 和 zero-lamport-single-ref
3. 若重写后字节数没有变小则 skip
4. `get_store_for_shrink` 插入新 AppendVec 到 `shrink_in_progress_map`
5. `store_accounts_for_shrink` 写活账户并 `replace` 索引
6. `store_tombstones` 把 tombstone 写入新文件（**不进索引**）
7. drop shrink guard：map 切到新文件，旧文件可删

读者在 shrink 窗口必须能通过 `get_account_storage_entry` 的「map → shrink_in_progress_map → 再 map」三次查找找到 index 里那个 `store_id`。找不到就重读索引。

相关测试：`test_shrink_does_not_resurrect_dead_account`、`test_shrink_carries_or_purges_flush_tombstone`、`test_shrink_converts_zero_lamport_single_ref_account_to_tombstone`、`test_alive_bytes_after_shrink`、`test_remove_zero_lamport_single_ref_accounts_after_shrink`。

启动时 `shrink_all_slots` **禁止 shrink 正在用来校验 bank hash 的那个 slot**（`newest_slot_skip_shrink_inclusive`）。若同时有 full + incremental snapshot，clean 也不能越过 `latest_full_snapshot_slot`，否则启动时全账户 lt-hash 会对不上。

### 11.3 Ancient：把很旧的 slot 合并

`ancient_append_vecs.rs` 注释定义 ancient append vec：

1. slot 比大约一个 epoch 更旧
2. 多个旧 slot 被 squash 进一个更旧的 slot，方便管理

`AccountsDb::shrink_ancient_slots` 在 `ancient_append_vec_offset.is_none()` 时直接返回。否则按 epoch schedule 算出 `oldest_non_ancient_slot`，把更旧的 storage `combine_ancient_slots_packed`。打包有目标个数 `max_ancient_storages`（默认 100_000）和理想大小 `ancient_storage_ideal_size`。

squash 走 `store_accounts_for_squash` → 内部仍是 `store_accounts_for_shrink`。这是空间整理，不是协议状态机的一部分。

## 12. Scan

扫描有两条入口：

### 12.1 按 fork 扫全部可见账户

`AccountsDb::scan_accounts(ancestors, bank_id, func, config)`：

1. `ScanGuard::try_new`：若 `bank_id` 已在 `removed_bank_ids` 则 `ScanError::SlotRemoved`
2. pin `max_root` 到 `ongoing_scan_roots`（引用计数）
3. 若 ancestors 的 max 已经是这个 pinned root，可以丢掉 ancestors 只扫 roots（`should_use_ancestors`）
4. 先扫写缓存，记下每个 pubkey 的最新 `Arc<CachedAccount>`（clone Arc，即使随后 flush 数据仍活着）
5. 再 `accounts_index.scan_accounts`；若缓存版本更新则用缓存，否则从 storage load
6. 写缓存里还有 index 没扫到的 pubkey，补上
7. Drop guard 时 unpin；若中途该 bank_id 被 `remove_unrooted_slots` 登记，结果视为损坏并 abort

RPC 的 `getProgramAccounts`、`load_largest_accounts`、`load_by_program` 都走这条路径。`load_by_index_key_with_filter` 先用二级索引缩小 pubkey 集合再 load。

测试：`test_accountsdb_scan_accounts`、`accounts_scan.rs` 里 `test_scan_guard_*`。

### 12.2 按单个 slot 扫

`Accounts::scan_slot` → `scan_account_storage`：

- slot 还在写缓存：缓存里每个 pubkey 只有一个版本
- 否则扫该 slot 的 AppendVec（允许 shrinking_in_progress）

`load_by_program_slot` 用它在「本 slot 写入的账户」里按 owner 过滤。这与「fork 可见最新版本」不同：它看的是**这个 slot 自己的 delta**。

## 13. Hash 计算

账户哈希已经从旧的 Merkle 账户哈希换成 **lattice hash（`solana-lattice-hash::LtHash`）**。本 crate 只提供：

- 单账户：`AccountLtHash`
- 全体账户：`AccountsLtHash`
- 零 lamport 的单账户哈希是恒等元 `ZERO_LAMPORT_ACCOUNT_LT_HASH = LtHash::identity()`，mix 进去是 no-op

### 13.1 单账户字节（必须与全网一致）

`hash_account_helper` / `generate_index_for_slot` 写入 blake3 的顺序：

```text
lamports.to_le_bytes()
|| data
|| [u8::from(executable)]
|| owner  (32 bytes)
|| pubkey (32 bytes)
```

**不含** `rent_epoch`。零 lamport 直接返回 identity，不哈希。`LtHash::with(&blake3_hasher)` 得到格哈希。

### 13.2 运行期：增量更新，不扫全库

`Bank` 持有 `Mutex<AccountsLtHash>`，`new_from_parent` 从父 Bank clone。每次 store 之前：

- 交易路径：`enqueue_on_chain_accounts_lt_hash_updates` — 反序去重，**同步** `load_with_fixed_root_do_not_populate_read_cache` 取旧版本（此时写缓存里往往还是旧值），把 `(prev, curr)` 丢给 4 线程 hasher pool
- 链下路径：`enqueue_off_chain_accounts_lt_hash_updates` — 调用方保证无重复；可用 thread pool 并行 load 旧值（分区奖励那种大批量）

hasher 对每个账户 `mix_out(lt_hash(prev))` 再 `mix_in(lt_hash(curr))`。`Bank::freeze` 必须 `finish_accounts_lt_hash_updates` 等到 `num_jobs_pending == 0`，然后 `hash_internal_state`：

```text
hash = hashv(parent_hash, signature_count, last_blockhash)
hash = hashv(hash, accounts_lt_hash 的原始字节)
可选 hard_fork 再混一次
```

`rehash()` 只重算 bank hash，**不**改 `accounts_lt_hash`（所以 freeze 把 lt-hash 收尾放在 `hash_internal_state` 外面）。

细节在 `runtime/src/bank/accounts_lt_hash.rs`，应与 [21-Runtime与Bank.md](21-Runtime与Bank.md) 对照；本 crate 的责任是提供 `lt_hash_account` 和启动时的全量重算。

### 13.3 启动时：从索引全量重算

`calculate_accounts_lt_hash_at_startup_from_index(ancestors)`：

1. 并行扫每个 index bin，对每个 pubkey `get_with_and_then` + 从 storage load，非零 lamport 则 `mix_in`
2. 再扫写缓存里的 pubkey：把索引里那一版 `mix_out`，把缓存版 `mix_in`（缓存可能比已 flush 的更新）

`generate_index` 扫描 AppendVec 时已经按同样字节流累加了一份 `calculated_accounts_lt_hash`，给 snapshot 重建后的校验用。`skip_initial_hash_calc` 可跳过（snapshot minimizer / 测试）。

`test_hash_stored_account` 锁单账户哈希；runtime 侧 `test_calculate_accounts_lt_hash_at_startup_from_index` 对照增量与全量。

## 14. Partitioned rewards 配置边界

`partitioned_rewards.rs` **不是**奖励计算。它只提供：

```text
MAX_PARTITIONED_REWARDS_PER_BLOCK = 4096
PartitionedEpochRewardsConfig { stake_account_stores_per_block }
```

注释：目标是每个 entry/tick 64 笔奖励，一个 400ms block 最少 64 ticks → 4096。这是共识相关的基线；更短 slot 时间由 `Bank` 按比例缩小。真正的分区计算、佣金、按 partition store stake 账户在 `runtime/src/bank/partitioned_epoch_rewards/`，见 21。

`AccountsDb` 持有这份 config，是历史放置位置（注释：feature 激活后这块可以删）。不要在 AccountsDb 里实现奖励算法。

## 15. 与 snapshot 的关系边界

本 crate **不**打包 tar、不下载、不算 snapshot hash 的归档格式。边界如下。

### 15.1 拍快照时 AccountsDb 必须保证的

`AccountsBackgroundService::handle_snapshot_request`：

1. full snapshot：`set_latest_full_snapshot_slot(bank.slot())` — 之后 clean 可以彻底丢掉 `≤` 该 slot 的零 lamport
2. `force_flush_accounts_cache` — `≤ bank.slot()` 的 root 必须都在 AppendVec 里；写缓存里的更新否则会从包中消失
3. `clean_accounts` / `shrink_ancient_slots` / `shrink_candidate_slots`
4. `Bank::get_snapshot_storages(base_slot)` → `AccountsDb::get_storages(start..=bank.slot())`，只返回 `has_accounts()` 的 storage
   - full：`base_slot = None` → 从 0 到当前
   - incremental：`base_slot = Some(full_slot)` → **高于** full_slot 的 storage

`get_storages` 不管 root 集合：调用方必须已经 flush。测试 `test_get_snapshot_storages_only_roots` 证明未 root+flush 的 slot 不会出现在结果里（因为还在写缓存、storage map 里没有文件）。`test_get_snapshot_storages_only_non_empty` / `_exclude_empty` 证明空文件被跳过。

打包、hard link、归档是 24 的 `SnapshotPackage` / `agave-snapshots`。

### 15.2 从快照恢复

`runtime/src/serde_snapshot.rs::reconstruct_accountsdb_from_fields`：

1. `AccountsDb::new_with_config`
2. `storage.initialize(已打开的 AccountStorageEntry 集合)` + 恢复 `next_id`
3. `generate_index(limit, verify)`：按 slot 排序（可 truncate 掉最新的若干 slot），多线程扫每个 AppendVec，`insert_new_if_missing_into_primary_index`，累加 capitalization / accounts_data_len / lt-hash
4. 同 slot 重复 pubkey → panic（契约：一个 slot 一个最新版本）
5. 零 lamport 账户会进索引，同时进入 `uncleaned_pubkeys` 等第一次 clean

`reconstruct_single_storage`：

- 用 `AccountsFile::new_for_startup`，**文件 size 就是 current_len**
- 从 archive 恢复时 obsolete 列表为 `None`（序列化时已物理去掉）
- 从 snapshot 目录 / fastboot 恢复时可能带 `ObsoleteAccounts`

启动后 `Bank` 可用 `calculate_accounts_lt_hash_at_startup_from_index` 与 snapshot 里保存的值对照。这属于 24/21 的校验流程。

### 15.3 Snapshot minimizer

`purge_slots_for_snapshot_minimizer` 是唯一「连已 flush 的 storage 也删」的 purge。普通 `purge_slot` 只清写缓存 + 未 root 元数据，已 flush 的交给 clean。minimizer 路径带 `dev-context-only-utils`。

## 16. bucket_map：磁盘索引底层

crate `solana-bucket-map`。`BucketMap<T>`：把 key 空间分成 `max_buckets`（必须是 2 的幂）个 `BucketApi`，每个 bucket 是 mmap 文件。

`BucketMapHolder` 把它接到 `AccountsIndex`：

- `disk: Option<BucketMap<(Slot, AccountInfo)>>`
- 滚动 `age`：后台按 bin 轮转 flush/evict
- `should_write_through`：当条目变「正常」（单 slot、refcount 1）时尽快写盘，以便能从内存驱逐
- `restart_config_file`：可选，记录当前 bucket 文件状态，进程重启后不必 wipe drives

`index_entry.rs` 描述 bucket 内 occupied header、`ref_count` 打包、按 pubkey 探测。`MaxSearch` 默认 32：插入时最多探测这么多槽位。空间不够返回 `BucketMapError::DataNoSpace` / `IndexNoSpace`，上层扩容。

**索引磁盘文件不是 snapshot 的一部分。** 启动权威来源永远是 AppendVec + `generate_index`。bucket_map 只是运行期把主索引从 RAM 卸到 mmap 的优化。`AccountInfo` 注释也写了：disk buckets 会在启动时重建。

测试默认 `IndexLimit::InMemOnly`，单元测试通常不碰到磁盘索引。`in_mem_accounts_index.rs` 里有 `test_get_or_create_index_entry_for_pubkey_existing_on_disk`、`test_flush_internal_evicts_in_should_write_through_mode` 覆盖磁盘路径。

## 17. 并发、失败与副作用

| 机制 | 行为 |
|---|---|
| AppendVec append_lock | 单写者 |
| `AccountStorage` DashMap + shrink map | 读者三次查找；找不到就重读索引 |
| `account_locks` | 交易账户互斥，与磁盘无关 |
| 写缓存 DashMap | 按 slot / pubkey 分片 |
| 索引 bin RwLock | 同 bin 互斥更新 slot_list |
| `ScanGuard` | 阻塞 clean 越过 pinned root |
| `purge_slot` vs ABS | 若启用了 `bank_drop_callback`，Bank::drop 必须与 ABS 串行，否则 panic（`BANK_DROP_SAFETY`） |
| Geyser | store 时 `write_version.fetch_add`；失败不影响账户写入 |
| load 失败 | 索引无条目或零 lamport → `None`；storage 竞态 → 重试；逻辑错误（index 有、storage 被 reset）→ expect/panic |

`is_bank_drop_callback_enabled` 打开后，非 ABS 串行的 `purge_slot` 视为 bug。生产节点由 ABS 收 `DroppedSlots` 再 purge。

metrics：`accounts_db_store_timings`、`accounts_db-flush_accounts_cache`、`clean_accounts`、`shrink_candidate_slots`、`slot_repeated_writes`、`accounts_cache_size` 等 datapoint。线程名 `solAcctsDbFg*`、`solAcctsDbBg*`、`solGenIndex*`。

## 18. 测试如何覆盖这些路径

测试布局：

| 位置 | 内容 |
|---|---|
| `accounts-db/src/accounts_db/tests.rs` | 转调 `tests/impl.rs` 与 `tests/append_vec.rs` |
| `accounts-db/src/accounts_db/tests/impl.rs` | 主体：root、ancestors、store/load、flush、clean、shrink、scan、snapshot storages、hash |
| `accounts-db/src/accounts.rs` `#[cfg(test)]` | 锁、lookup table、store_for_tests |
| `accounts-db/src/accounts_cache.rs` | `load_latest` 优先级、flush 后可见性、index refcount |
| `accounts-db/src/accounts_index.rs` 及子模块 | upsert、scan filter、二级索引、磁盘驱逐 |
| `accounts-db/src/append_vec.rs` | 文件大小校验、append、对齐、crafted executable 字节 |
| `accounts-db/src/accounts_scan.rs` | ScanGuard pin/unpin、bank 被删 |
| 旧 `accounts-db/tests/accounts_db.rs`（已删除） | load 与 unrooted restore 竞态 |
| `accounts-db/tests/read_only_accounts_cache.rs` | 淘汰 |
| `runtime/src/bank/accounts_lt_hash.rs` | 增量 vs 全量哈希 |
| `runtime/src/serde_snapshot/tests.rs` | 序列化往返后 `generate_index` + lt-hash |
| `runtime/src/accounts_background_service.rs` 测试 | ABS 循环里 flush/clean/shrink 顺序 |

未覆盖 / 缺口（推断）：

- 生产规模的磁盘索引 + 真实 snapshot 下载不在本 crate 单测里。
- `ancient_append_vecs` 有大量单测，但与 ABS 调度、epoch 边界的组合靠 runtime / local-cluster。
- Geyser 通知时序只在 `geyser_plugin_utils.rs` 用 mock。

本任务未执行 `cargo test -p solana-accounts-db`。

## 19. 关键代码关系表

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `runtime/src/bank.rs:commit_transactions` | 调用 | `Accounts::store_accounts_seq` | 交易成功提交；`(slot, accounts)`、`bank_id`、`ancestors` | 账户进入写缓存 | freeze 后 assert；Geyser 通知；lt-hash 任务已事先入队 |
| `runtime/src/bank.rs:store_accounts` | 调用 | `Accounts::store_accounts_par` | sysvar/奖励/测试；无重复 pubkey | 同上，二级索引可并行 | 先更新 `stakes_cache` |
| `Accounts::_store_accounts` | 调用 | `AccountsDb::store_accounts_unfrozen` | `StorableAccounts`、`UpdateIndexThreadSelection`、`ancestors` | 写缓存 + 二级索引 | 不碰主索引、不碰 AppendVec |
| `AccountsDb::write_accounts_to_cache` | 调用 | `AccountsCache::store` | 本批每个 pubkey 最后一次；跳过 ephemeral 零 lamport | `BitVec` 标记哪些下标被存 | 更新 cache index refcount |
| `Bank: TransactionProcessingCallback::get_account_shared_data` | 调用 | `Accounts::load_with_fixed_root` | SVM 加载交易账户 | `(AccountSharedData, Slot)` 或 None | 填充只读缓存；零 lamport 变 None |
| `AccountsDb::do_load` | 调用 | `AccountsCache::load_latest` 然后 `AccountsIndex::get_with_and_then` | `ancestors`、`LoadHint` | 缓存命中直接返回；否则 index→storage | 与 flush/shrink 竞态则 retry |
| `AccountsIndex::latest_slot` | 选择 | slot_list 中 ancestors 最大 slot，否则 `≤ max_root` 最大 root | 读索引 | `Option<usize>` | 非祖先的更高 root 不可见 |
| `Accounts::add_root` | 调用 | `AccountsDb::add_root` → `AccountsCache::add_root` | slot 成为 root | 更新 `max_root`、`unflushed_roots` | 不写盘 |
| `Bank::force_flush_accounts_cache` | 调用 | `AccountsDb::flush_accounts_cache(true, Some(slot))` | snapshot 前或测试 | rooted 缓存变成 AppendVec + 主索引 | 可能 `handle_reclaims` 删旧文件 |
| `AccountsDb::update_index_for_flush` | 调用 | `AccountsIndex::upsert` / `delete` | 刚写入的 `AccountInfo` 列表 | `reclaims` 交给 `handle_reclaims` | 零 lamport+ReclaimOldSlots 删整条 pubkey |
| `ABS::handle_snapshot_request` | 调用 | `set_latest_full_snapshot_slot`、`force_flush`、`clean_accounts`、`shrink_*`、`Bank::get_snapshot_storages` | full/incremental 请求 | `SnapshotPackage` 入队 | full snapshot 打开零 lamport 闸门 |
| `serde_snapshot::reconstruct_accountsdb_from_fields` | 调用 | `AccountsDb::generate_index` | 已 `initialize` 的 storages | `IndexGenerationInfo`（data_len、lt-hash、capitalization） | 同 slot 重复 pubkey panic |
| `AccountsDb::scan_accounts` | 持有 | `ScanGuard` pin `max_root` | RPC/内部扫描；`bank_id` | 回调每个可见 `(pubkey, account, slot)` | bank 已移除 → `ScanError::SlotRemoved` |
| `AccountsDb::shrink_storage` | 调用 | `store_accounts_for_shrink` → `AccountsIndex::replace` | 候选 slot 的活账户 | 新 AppendVec 替换 map | 仍在写缓存则 skip；tombstone 不进索引 |
| `Bank::enqueue_on_chain_accounts_lt_hash_updates` | 调用 | `Accounts::load_with_fixed_root_do_not_populate_read_cache` | store 之前取旧版本 | hasher 线程 `mix_out`/`mix_in` | freeze 等待 `num_jobs_pending` |
| `InMemAccountsIndex` | 委托 | `bucket_map::BucketApi` | 磁盘索引开启且条目 dirty/正常 | mmap 持久化 slot_list | 启动时仍以 AppendVec 为准重建 |

```mermaid
sequenceDiagram
  participant SVM as SVM AccountLoader
  participant Bank as Bank
  participant Acc as Accounts
  participant Cache as AccountsCache
  participant Idx as AccountsIndex
  participant AV as AppendVec
  SVM->>Bank: get_account_shared_data(pubkey)
  Bank->>Acc: load_with_fixed_root(ancestors, pubkey)
  Acc->>Cache: load_latest
  alt 写缓存命中
    Cache-->>SVM: AccountSharedData
  else 未命中
    Acc->>Idx: get_with_and_then + latest_slot
    Idx-->>Acc: (slot, AccountInfo)
    Acc->>AV: get_account_shared_data(offset)
    AV-->>SVM: AccountSharedData
  end
```

## 20. 必须保持的契约 vs 可替换实现

**必须保持（协议 / 重启正确性）：**

- 读可见性：ancestors 优先，然后才是 `≤` 允许 root 的最新 root；另一 fork 的更高 root 不可见。
- `load` 对外隐藏零 lamport。
- 零 lamport 的物理删除不得越过最新 full snapshot slot（否则增量快照丢删除）。
- 单账户 lt-hash 字节顺序与零 lamport = identity。
- 一个 slot 一个 pubkey 只有一个最新版本；AppendVec 追加顺序即该 slot 内次序。
- `StoredMeta`/`AccountMeta`/`ObsoleteAccountHash` 的 `repr(C)` 布局与 136 字节 overhead、8 字节对齐、16 GiB 上限。
- freeze 之后禁止 store；lt-hash 必须在 bank hash 之前收尾。

**可以替换（实现选择）：**

- 写缓存用 DashMap 还是别的并发 map；15 GB 默认限额。
- 只读缓存分片数（65536）、高低水位（3.0/3.1 GB）。
- 索引 bin 数量、是否启用 bucket_map 磁盘索引。
- shrink 选 `TotalSpace` 还是 `IndividualStore`；ancient 打包启发式。
- `AccountsFile` 将来增加新变体（枚举已预留，当前只有 AppendVec）。
- rayon 线程数、Geyser 是否开启。
- `RollingBitField` 窗口 8192：只要 `Ancestors` 的 contains/min/max 语义不变。

## 21. 源码阅读建议顺序

1. `accounts.rs` 的 `Accounts`、`load_with_fixed_root`、`store_accounts_seq`、`lock_accounts` — 先看 Bank 边界。
2. `ancestors.rs` + `test_accountsdb_latest_ancestor*` — 建立 fork 可见性。
3. `accounts_cache.rs::load_latest` / `store` — 写路径真正落地的地方。
4. `accounts_db.rs::do_load` 与 `retry_to_get_account_accessor` 的注释图。
5. `accounts_index.rs::latest_slot` / `upsert` / `AccountMapEntry`。
6. `account_info.rs` + `append_vec/meta.rs` + `append_vec.rs::append_accounts` — 磁盘记录。
7. `flush_accounts_cache` → `store_accounts_for_flush` → `update_index_for_flush`。
8. `clean_accounts` 与 `shrink_storage`，对照 `impl.rs` 里 zero-lamport / tombstone 测试。
9. `accounts_scan.rs` + `scan_accounts`。
10. `accounts_hash.rs` + `hash_account_helper` + `runtime/src/bank/accounts_lt_hash.rs`。
11. `runtime/src/serde_snapshot.rs::reconstruct_*` 与 `generate_index` — 再读 24。
12. `bucket_map/` 仅在关心内存上限时深入。

## 22. 重新实现检查清单

- [ ] 存在共享的账户仓库；每个 Bank 只带自己的 `Ancestors` 和 `bank_id`，不复制账户字节。
- [ ] store 只写入「当前 slot 的写缓存」，同 slot 同 pubkey 保留最后一次。
- [ ] load：写缓存 → 主索引 `latest_slot` → 文件 offset；零 lamport 返回空。
- [ ] root 只标记「可以 flush」，不立刻改文件。
- [ ] flush 为每个 rooted slot 产生至多一个追加文件，并更新索引指针。
- [ ] clean 只回收已被更新覆盖的旧 root 版本；零 lamport 删除受 full snapshot slot 约束。
- [ ] shrink 重写活账户 + 必要 tombstone；读者在双文件窗口能通过 store_id 找到数据或重读索引。
- [ ] 扫描 pin 住 max_root；与 clean 互斥推进。
- [ ] 单账户哈希字节顺序与全量/增量 lt-hash 可互换验证。
- [ ] 从仅含 `{slot}.{id}` 文件的目录能 `generate_index` 重建出相同可见状态。
- [ ] 交易账户锁与持久化分离：锁失败不写账户。
- [ ] 有测试覆盖：多 slot 更新、root 后旧 ancestors 仍可读、flush 前后 load 一致、shrink 不复活已死账户、未 root slot 不进 snapshot storage 列表。

对照文档：[06-数据模型持久化与状态机.md](06-数据模型持久化与状态机.md)（slot/root 状态机）、[21-Runtime与Bank.md](21-Runtime与Bank.md)（Bank 如何调用本 crate）、[24-快照与启动引导.md](24-快照与启动引导.md)（打包与下载）。
