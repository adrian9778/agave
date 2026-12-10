# 证据：20 AccountsDB 账户存储 — HEAD a949e797 核实

基准：HEAD `a949e797668070e5493bca693c5f1e9fced8b161`（分支 adrian）；旧文档基线 `edced10bf1f55b169ba72484804a39e5c3a891a1`；之间 1492 提交（`git rev-list --count edced10b..HEAD` = 1492）。
工作区：`git status --short` → `?? docs/sourceReader/`、`?? scripts/sync.sh`（均为文档/脚本侧未跟踪件，与 accounts-db 源码无关 ⇒ accounts-db 源码相对 HEAD 干净）。
取证方式：纯静态分析（read / grep / glob + sr_drift.py / sr_tools.py）。**未运行 cargo，未运行任何测试。**

## 0. 文件清单（accounts-db/src/，ls 实测）

顶层 37 项：account_info.rs, account_locks.rs, account_storage.rs + account_storage/, account_storage_entry.rs, account_storage_reader.rs, accounts.rs, accounts_cache.rs, accounts_db.rs + accounts_db/, accounts_file.rs, accounts_hash.rs, accounts_index.rs + accounts_index/, accounts_scan.rs, accounts_update_notifier_interface.rs, active_stats.rs, ancestors.rs, ancient_append_vecs.rs, append_vec.rs + append_vec/, bank_id.rs, blockhash_queue.rs, contains.rs, is_loadable.rs, is_zero_lamport.rs, lib.rs, obsolete_accounts.rs, partitioned_rewards.rs, pubkey_bins.rs, read_only_accounts_cache.rs, split_file/, stake_rewards.rs, storable_accounts.rs, utils.rs, waitable_condvar.rs
- `accounts-db/src/accounts_db/`：accounts_db_config.rs, geyser_plugin_utils.rs, stats.rs, tests/, tests.rs
- `accounts-db/src/accounts_index/`：account_map_entry.rs, accounts_index_storage.rs, bucket_map_holder.rs, in_mem_accounts_index.rs, iter.rs, stats.rs
- `accounts-db/src/append_vec/`：meta.rs
- `accounts-db/src/account_storage/`：meta_entry_read.rs, stored_account_info.rs（实测见 §3）
- `accounts-db/src/split_file/`：as_bytes.rs 1493B, common.rs 1942B, data.rs 22894B, error.rs 5547B, meta.rs 31652B, mod.rs 85290B(2151 行), utils.rs 1526B
- 另有 `accounts-db/store-histogram/`（独立 crate，见 §14）

## 1. 新增未记录文件（sr_drift.py --new accounts-db → 11）

```
accounts-db/benches/utils/mod.rs
accounts-db/src/account_storage/meta_entry_read.rs
accounts-db/src/accounts_db/tests/split_file.rs
accounts-db/src/bank_id.rs
accounts-db/src/split_file/as_bytes.rs
accounts-db/src/split_file/common.rs
accounts-db/src/split_file/data.rs
accounts-db/src/split_file/error.rs
accounts-db/src/split_file/meta.rs
accounts-db/src/split_file/mod.rs
accounts-db/src/split_file/utils.rs
```

## 2. 基线有、HEAD 已不存在（sr_drift.py --gone accounts-db → 6）

```
accounts-db/benches/utils.rs            → 变为目录 benches/utils/mod.rs
accounts-db/src/accounts_index/secondary.rs   ← 二级索引模块整体删除
accounts-db/src/append_vec/test_utils.rs
accounts-db/src/rolling_bit_field.rs          ← Ancestors 底层换了实现
accounts-db/src/rolling_bit_field/iterators.rs
accounts-db/tests/accounts_db.rs              ← 顶层集成测试文件删除（旧篇引用过，须改语义）
```
交叉验证（ls / grep 实测）：
- `ls accounts-db/src/rolling_bit_field* runtime/src/rolling_bit_field*` → No such file or directory（两处皆无）
- `grep -rn "RollingBitField" accounts-db/src/ runtime/src/` → 0 命中 ⇒ RollingBitField 已彻底移除
- `grep -rn "AccountSecondaryIndexes|SecondaryIndex|AccountIndexBinaryBloom" accounts-db/src/` → 0 命中（排除 tests）⇒ 二级索引（program index / binary bloom）已删除
- `ls accounts-db/tests/` → 见 §15（tests/ 目录现状）

## 3. lib.rs（54 行，全文实测）→ 模块可见性

`#![cfg(feature = "agave-unstable-api")]`（L1）。mod 声明：
- `pub mod`: account_info, account_locks, account_storage, account_storage_entry, account_storage_reader, accounts, accounts_db, accounts_file, accounts_hash, accounts_index, accounts_scan, accounts_update_notifier_interface, ancestors, blockhash_queue, contains, is_loadable, partitioned_rewards, pubkey_bins, stake_rewards, storable_accounts, utils, waitable_condvar
- `mod`(私有): accounts_cache(L15), active_stats(L19), ancient_append_vecs(L21), is_zero_lamport(L27), obsolete_accounts(L28), split_file(L33)
- feature 门控（dev-context-only-utils 决定 pub 还是私有）：`append_vec`(L22-24)、`read_only_accounts_cache`(L30-32)
- `pub use`(L41-51)：`append_vec::{file_offset_from_logical as append_vec_file_offset_from_logical, logical_offset_from_file as append_vec_logical_offset_from_file}`（注释：runtime crate 反序列化 ObsoleteAccounts 暂时需要 append vec file offsets）+ `obsolete_accounts::{ObsoleteAccountItem, ObsoleteAccounts}`

## 4. 存储形态：AccountsFile 现在是两变体枚举，Split 成为默认

`accounts-db/src/accounts_file.rs`（606 行）：
- L48-53 `pub enum AccountsFileError { AppendVecError(#[from] AppendVecError), SplitFileError(#[from] SplitFileError) }`
- L63-66 `pub enum AccountsFile { AppendVec(AppendVec), Split(SplitFile) }` ← **旧文档写「只有 AppendVec，枚举已预留」，现已有第二变体**
- L70-73 `pub fn open_append_vec(file_info: FileInfo)`；L76-78 `pub fn open_split(meta: FileInfo, data: Option<FileInfo>)`
- L87-104 `pub fn open_append_vec_for_startup(file_info)`: 若 `file_info.size <= MAXIMUM_APPEND_VEC_FILE_SIZE` 走 AppendVec，否则 log "Converting AppendVec to Split" → `new_split_from_append_vec` → `fs::remove_file`（注释 L85-86：只应在启动时调用，可能产生大量磁盘 IO）
- L111 `let split = SplitFile::new(&append_vec_file_info.path)?;` + L116 `AppendVec::scan_reader(...)` 逐账户搬入
- L139-141 `reopen_as_readonly_file_io`（AppendVec / Split 两支）
- L146-151 `disable_remove_on_drop`（Detach on-disk file，见 AppendVec::disable_remove_on_drop）
- L154-160 `flush`；L163-168 `len`（注释 L162：返回字节数，不是账户数）；L170-175 `is_empty`
- L177-179 `pub fn file_name(slot: Slot, id: AccountsFileId) -> String { format!("{slot}.{id}") }`
- L188-… `get_stored_account_without_data_callback`（注释：只取 data len，不 load data；需要 data 用 `get_stored_account_callback`）
- L339-341 `calculate_stored_size`（注释 L339：这是写入 AppendVec 格式的大小）
- L380-397 `write_accounts`：AppendVec → `av.append_accounts`；Split → `split.write_accounts(accounts)` 返回 `(logical_offsets, stored_size)`，把 `split_file::LogicalOffset(offset)` 摊平成 offsets 后包成 `StoredAccountsInfo`
- L401-408 `fn account_data_file(&self) -> Option<(&File, FileSize)>`：AppendVec → `(av.file(), av.len())`；Split → `split.data_file().map(|f| (f, split.data_len()))`（**没有 data 文件则 None**）
- L415-435 `pub fn open_file_for_bulk_read(&self, use_direct_io: bool) -> io::Result<Option<OpenFileForBulkRead>>`：注释 L410-414 — 归档/index generation 的整文件顺序读，不是账户 load；`use_direct_io=true` 新开 `O_DIRECT` fd，否则借用现有 fd；split 无外部 data 文件返回 None
- L438-444 `pub enum AccountsFileProvider { AppendVec, #[default] Split }` ← **Split 是默认**
- L446-453 `impl AccountsFileProvider::new_writable(&self, path, file_size)`
- L455-463 `enum BulkReadFile { Borrowed(&File) /* 借 fd，无 O_DIRECT，走 page cache，与 direct-io 读不兼容 */, Owned(File) /* 新 fd，Linux 上通常 O_DIRECT */ }`
- L465-472 `impl AsRef<File> for OpenFileForBulkRead`

配置侧 `accounts-db/src/accounts_db/accounts_db_config.rs`：L42 `pub accounts_file_provider: AccountsFileProvider`；L63、L83 两个默认 config 都是 `AccountsFileProvider::Split`。
`accounts-db/src/accounts_db.rs`：L715 字段 `accounts_file_provider: AccountsFileProvider`；L864 从 config 取；L2554-2572 `fn create_store(&self, slot, size)`：L2560-2564 `if size <= append_vec::MAXIMUM_APPEND_VEC_FILE_SIZE { self.accounts_file_provider } else { AccountsFileProvider::Split }`（超 16 GiB 强制 Split）。

## 5. split_file 模块（新存储格式，2151 行 mod.rs）

`accounts-db/src/split_file/mod.rs`：
- 子模块 L1-6：`mod as_bytes; mod common; mod data; mod error; mod meta; mod utils;`
- L76-77 `pub use {common::LogicalOffset, error::Error as SplitFileError};`
- L61-69 `pub static SPLIT_FILE_STATS: SplitFileStats { num_open, num_dirty, num_empty, num_stored_bytes_meta, num_stored_bytes_data }`
- L72 `const META_SCAN_BUFFER_SIZE: usize = 16 * 1024;`
- L74-77 `const WRITE_BUFFER_CAPACITY: usize = 256 * 1024;`（注释：写落 page cache，缓冲只摊销 write syscall；AppendVec 观测 64 KiB 以上收益平坦，故取 256 KiB）
- L78-87 `pub struct SplitFile { is_dirty: AtomicBool, remove_on_drop: AtomicBool, inner: InnerState }`（doc L78-80 上方注释 L75-77：「Account storage backed by split metadata and data files. Account index offsets point into the meta file. Small account data is stored inline in the meta entry; larger data is stored in the sibling data file.」）
- L89-131 `impl Drop for SplitFile`：num_open −1；dirty −1；`InnerState::ReadOnly` 时减 num_stored_bytes_meta/data、无 data 文件减 num_empty；`remove_on_drop` 则 `fs::remove_file(meta_path())` 与 `data_path()`（失败 log::warn）
- L134-152 `pub fn new(base_path: impl AsRef<Path>) -> Result<Self, SplitFileError>`：`let uid = rand::random(); create_meta_file(&base_path, uid)?; let data_path = base_path.as_ref().with_added_extension("data");`（doc L136-137：`base_path` 不是目录而是文件名，例如 `<accounts-dir>/SLOT.ID`，与 AppendVec 文件名同形）→ 即 meta 文件名带 uid 派生，data 文件为 `<base>.data`；inner = `InnerState::Writable(WritableState { write_lock: Mutex<()>, meta_path, meta_file, … })`
- 从 meta.rs/data.rs 导入的关键函数（L14-24）：`calculate_data_entry_stored_size, create_data_file, parse_data_entry, read_data_entry, read_data_header, validate_data_entry_offset, write_data_entry`；`META_ENTRY_FIXED_SIZE, META_ENTRY_OFFSET_ALIGNMENT, META_HEADER_SIZE, MetaEntryRef, calculate_meta_entry_stored_size, create_meta_file, parse_meta_entry, parse_meta_entry_data_ref, parse_meta_entry_fixed, read_meta_entry, read_meta_entry_bytes, read_meta_header, should_store_account_data_in_meta_file, write_meta_entry`；`utils::{file_offset_from_logical, logical_offset_from_file}`；`common::{DataLen, DataRef, ExternalDataOffset, FileOffset}`
- 依赖 `crate::account_storage::meta_entry_read::{AccountFromMetaEntry, AccountMetaOwned, MetaEntryBuffer}` 与 `account_storage::stored_account_info::{StoredAccountInfo, StoredAccountInfoWithoutData}`
- git 关键提交（`git log --oneline -- accounts-db/src/split_file/`）：`844f1f0c4c Splits account reads into a meta entry read and a data entry read (#16734)`；`2e920661e5 accounts-db: Reorders SplitFile data entry's fields (#16882)`

## 6. append_vec.rs 现状（2524 行）

- L58 `pub const STORE_META_OVERHEAD: usize = 136;`
- L68 `pub const MAXIMUM_APPEND_VEC_FILE_SIZE: u64 = 16 * 1024 * 1024 * 1024; // 16 GiB`
- L70-73 `APPEND_VEC_OFFSET_ALIGNMENT_LOG2: u32 = 3` → `APPEND_VEC_OFFSET_ALIGNMENT == 8`（const assert）
- L76 `const MAX_LOGICAL_OFFSET: LogicalOffset = (1 << 31) - 1;`
- L85 `pub enum AppendVecError`
- L105 `struct ValidSlice<'a>(&'a [u8])`；L121 `struct AccountOffsets`；L128 `const APPEND_BUFFER_CAPACITY: usize = 256 * 1024;`
- L141 `impl ReadWriteState`；L165 `pub struct AppendVec`
- L192 `const PAGE_SIZE: usize = 4 * 1024;`；L200 `pub struct AppendVecStat`；L210 `impl Drop for AppendVec`
- 方法：L233 `new(file, size)`, L291 `flush`, L304 `disable_remove_on_drop`, L329 `len`, L333 `is_empty`, L338 `capacity`, L347 `new_for_startup(file_info)`, L355 `new_from_file_info_unchecked(file_info, current_len)`, L373 `new_for_store_tool(path)`, L411 `get_stored_account_without_data_callback`, L437 `get_stored_account_callback`, L576 `get_account_shared_data_if`, L691 `path`, L721 `scan_accounts_without_data`, L860 `scan_accounts_stored_meta_for_store_tool`, L873 `calculate_stored_size(data_len)`, L879 `calculate_unaligned_stored_size_checked(data_len)`, L927 `scan_pubkeys`, L989 `append_accounts`
- L1102 `fn align_offset(x: FileOffset)`；L1110 `struct ObsoleteAccountHash(#[expect(dead_code)] [u8; 32])`；L1191 `fn stored_account_from(stored_account_meta) -> StoredAccountInfo`
- L1140-1160 区域含 `logical_offset_from_file` / `file_offset_from_logical` 的 offset 换算（测试 L2470-2473 用 `MAXIMUM_APPEND_VEC_FILE_SIZE - 8` 与 `MAXIMUM_APPEND_VEC_FILE_SIZE` 断言 logical 换算边界：`logical_offset_from_file(MAXIMUM_APPEND_VEC_FILE_SIZE)` → None）
- 旧 `accounts-db/src/append_vec/test_utils.rs` 已删除；`accounts-db/src/append_vec/` 现在只有 `meta.rs`

## 7. account_info.rs（102 行）

- L16 `pub const MAX_OFFSET: Offset = (1 << 31) - 1;`
- L20-21 `pub enum StorageLocation { AccountsFile(AccountsFileId, Offset) }` ← 只有一个变体
- L36 `pub struct AccountInfo`；L42 `const _: () = assert!(size_of::<AccountInfo>() == 8);`（8 字节不变）
- L55 `pub fn new(storage_location: StorageLocation, is_zero_lamport: bool)`；L71 `store_id()`；L75 `offset()`；L79 `storage_location()` → `StorageLocation::AccountsFile(self.store_id, self.offset())`

## 8. AccountStorage / AccountStorageEntry / reader

- `accounts-db/src/account_storage.rs`（989 行）
  - L1 注释 `//! Manage the map of slot -> append vec`
  - L27-28 `pub(crate) mod meta_entry_read;` / `pub mod stored_account_info;`
  - L30 `pub type AccountStorageMap = DashMap<Slot, Arc<AccountStorageEntry>>;`
  - L32-40 `pub struct AccountStorage { map: AccountStorageMap, shrink_in_progress_map: RwLock<IntMap<Slot, Arc<AccountStorageEntry>>> }`（注释 L36-38：shrink 期间一个 slot 可短暂有两个 append vec）
  - L61-81 `fn get_account_storage_entry(&self, slot, store_id)`（三次查找：map → shrink_in_progress_map → map；注释 L52-57 说明调用方两选一）
  - L84-101 `fn get_account_accessor(&self, slot_list_item: LockedSlotListItem<'_, AccountInfo>) -> LoadedAccountAccessor`：`match …storage_location() { StorageLocation::AccountsFile(store_id, offset) => … }`（注释 L90-91：持有 index entry 锁 ⇒ storage 必然存在，用 `.expect("the storage of a locked index entry is present")`）
  - L104-106 `fn no_shrink_in_progress`；L110-115 `fn get_slot_storage_entry(slot)`（assert no shrink in progress）
  - L550 `pub struct LoadedAccountAccessor`；L557 `impl LoadedAccountAccessor`
- `accounts-db/src/account_storage_entry.rs`（425 行）：L6 import `AccountsFileProvider`；L66 `provider: AccountsFileProvider`（`AccountStorageEntry::new(...)` 参数）；测试 L361-364 `#[test_case(AccountsFileProvider::AppendVec)] #[test_case(AccountsFileProvider::Split)]`
- `accounts-db/src/account_storage_reader.rs`（781 行）：L4 `accounts_file::OpenFileForBulkRead`，L5 `append_vec::{AppendVec, AppendVecAccountWriter}`，L7-9 `agave_fs::buffered_reader::{self, BufReaderWithOverflow, RequiredLenBufFileRead}` ⇒ 新的「reader」抽象，取代旧的直接 mmap/自读路径

## 9. Ancestors（252 行）— RollingBitField 已被 Vec<(Slot, BankId)> 取代

`accounts-db/src/ancestors.rs`：
- L1-5 imports 含 `crate::bank_id::BankId`
- L7-10 `pub struct Ancestors { ancestors: Vec<(Slot, BankId)> }`（注释 L8：Sorted by slot, with at most one bank per slot）
- L12-16 `impl Debug` → prints `self.keys()`
- L19-27 `#[cfg(feature = "dev-context-only-utils")] impl From<Vec<Slot>> for Ancestors`（DCOU，把 slot 配成 `BankId::new(slot)`）
- L29-38 `impl From<Vec<(Slot, BankId)>>`：`sort_unstable_by_key` + `debug_assert!` 「ancestors cannot contain duplicate slots」
- L40-49 `keys()`, `iter_slots()`（DoubleEndedIterator）, `iter_bank_ids()`
- L51-54 `pub fn remove_max_slot(&mut self) -> Option<Slot>`（pop）
- L56-59 `contains_key(&Slot)` → `binary_search_by_key(…).is_ok()`
- L61-65 `pub fn bank_id(&self, slot: Slot) -> Option<BankId>`
- L67-71 `len()`, `is_empty()`
- git 关键提交：`2b8d71124b Convert Ancestors to a Vec<Slot, BankId> (#15857)`；`e1f69bb74e Rekey write cache with bank_id (#16102)`；`9f4fd751b6 rpc: track processed bank identity across replacement (#16366)`；`1a78f8e822 Read cache before index (#15489)`；`4fcf91aa90 Fast add_root (#12913)`
⇒ 旧篇「RollingBitField 窗口 8192」的表述全部失效（`grep -rn RollingBitField` = 0）。

## 10. bank_id.rs（36 行，新）

- L3-5 doc：「Identifies a bank. Unlike a `Slot`, it is unique within the process: two banks at the same slot (e.g. a dumped bank and its replacement) have different ids. It is also local to the process, so it is not agreed across the cluster and not stable across restarts.」
- L6-7 `pub struct BankId(u64)`（Clone/Copy/Debug/Default/PartialEq/Eq/PartialOrd/Ord/Hash）
- L10-11 `pub const FIRST: Self = Self(0)`（doc：process 里第一个 bank（genesis 或 snapshot bank），最老的 root）
- L13-15 `pub const fn new(bank_id: u64)`
- L18 `impl solana_nohash_hasher::IsEnabled for BankId`（"Hashes as its one u64"）
- L20+ `impl From<BankId> for u64`

## 11. AccountsCache（859 行）— 改为以 BankId 为键 + 新增引用计数索引

`accounts-db/src/accounts_cache.rs`：
- L22-24 `struct MaxFlushedRoot(AtomicU64)`（doc L22-25：内部存 `slot+1`，使默认 0 表示「no flushed roots」）；L25-38 `get()`（`checked_sub(1)`）/ `fetch_max(slot)`（存 slot+1，Acquire/Release）
- L40-55 `pub struct SlotCache { slot, cache: DashMap<Pubkey, Arc<CachedAccount>, ahash::RandomState>, same_account_writes, same_account_writes_size, unique_account_writes_size, size, total_size: Arc<AtomicU64>, is_frozen: AtomicBool, accounts_count, total_accounts_count }`
- L57+ `impl Drop for SlotCache`（从 total 里扣掉自己的 size/count）
- L68 `len()`, L72 `report_slot_store_metrics()`, L147 `slot()`, L151 `mark_slot_frozen()`, L155 `is_frozen()`, L159 `total_bytes()`；L165 `impl Deref for SlotCache`
- L173 `pub struct CachedAccount`；L178 `impl CachedAccount`；L179 `pubkey()`
- L186-239 `struct AccountsCacheIndex { entries: DashMap<Pubkey, (BankId, u32), ahash::RandomState>, num_unique_pubkeys: AtomicU64 }`（doc L184-186：记录当前持有该 pubkey 的 bank 与引用计数；`max_bank_id` 在移除后可能变陈旧，调用方必须回退到扫描所有 slot（见 load_latest））
  - L197-210 `insert(&pubkey, bank_id)`：已存在则 `*stored_bank_id = bank_id.max(*stored_bank_id)` 且 `ref_count += 1`
  - L212-232 `remove(pubkeys)`：ref_count −1，归零则 remove_entry；注释 L214-215：`max_bank_id` 不更新，会陈旧；找不到 → `panic!("pubkey {pubkey} not found in cache index during remove")`
  - L234-239 `max_bank_id_for_pubkey`（注释：只是上界）
- L241-255 `pub struct AccountsCache { cache: DashMap<BankId, Arc<SlotCache>, BuildNoHashHasher<BankId>>, index: AccountsCacheIndex, unflushed_roots: RwLock<BTreeMap<BankId, Slot>>, max_flushed_root: MaxFlushedRoot, total_size: Arc<AtomicU64>, total_accounts_count: Arc<AtomicU64> }`（注释 L245-248：rooted banks 仍留在写缓存，`add_root` 进入、slot cache flush 时 `remove_bank` 退出；roots 形成一条链，故 bank id 顺序 = slot 顺序）
- 方法偏移：L257 `new_inner(slot)`, L271 `size()`, L274 `report_size()`, L293 `store(...)`, L323 `load(&self, bank_id, pubkey)`, L331 `remove_bank(bank_id) -> Option<Vec<Pubkey>>`, L349 `load_latest(...)`, L396 `bank_cache(bank_id)`, L403 `add_root(bank_id) -> Option<Slot>`, L414 `num_unflushed_roots()`, L419 `unflushed_root_bank_id(slot)`, L428 `contains_unflushed_bank(bank_id)`, L435 `roots_to_flush(max_root) -> BTreeMap<Slot, BankId>`, L447 `contains(bank_id)`, L451 `contains_pubkey(pubkey)`, L466 `num_slots()`, L470 `fetch_max_flush_root()`, L474 `set_max_flush_root(root)`
⇒ 写缓存的键从 `Slot` 改为 `BankId`；`load_latest` 签名接收 `ancestors`。旧篇「按 slot 分桶」需改为「按 bank_id 分桶、slot 记录在 SlotCache 内」。

## 12. Accounts（1106 行）门面签名

`accounts-db/src/accounts.rs`：
- L70-71 `impl Accounts` / `pub fn new(accounts_db: Arc<AccountsDb>)`
- L80 `load_lookup_table_addresses`, L98 `load_lookup_table_addresses_into`
- L156 `pub fn load_with_filter(..., load_filter: Option<impl Fn(u64, &Pubkey, usize) -> bool>)`
- L168 `load_do_not_populate_read_cache`, L181 `load`
- L197 `pub fn scan_slot<F, B>(&self, slot: Slot, bank_id: BankId, func: F) -> Vec<B>`
- L232 `pub fn load_by_program_slot(&self, slot, bank_id: BankId, program_id: Option<&Pubkey>) -> Vec<KeyedAccountSharedData>` — 实现是 `self.scan_slot(...)` 过滤 owner（L238-243）⇒ **不再走二级索引**
- L246 `fn load_while_filtering`（L252 `account.is_loadable() && filter(account)`）
- L259 `pub fn load_by_program(&self, ancestors, bank_id, program_id) -> ScanResult<Vec<KeyedAccountSharedData>>` — 实现是 `accounts_db.scan_accounts(...)` 过滤 owner（L266-272）⇒ **不再走二级索引**
- L275 `scan_all(ancestors, bank_id, scan_func)`
- L291 `pub fn lock_accounts<'a>(&self, txs: impl Iterator<Item = &'a (impl TransactionWithMeta + 'a)>, results: ...)`（`#[must_use]`）；L316 `unlock_accounts`
- L335-366 `pub fn store_accounts<'a>(&self, accounts: impl StorableAccounts<'a>, bank_id: BankId, transactions: Option<&'a [&'a SanitizedTransaction]>, ancestors: &Ancestors)`：先 `if accounts_db.has_accounts_update_notifier()`（L343）→ 取 `accounts_db.write_version` 做 `fetch_add(accounts.len())`（L344-346）→ 逐 index `accounts.account_for_geyser(index, |pubkey, acct| accounts_db.notify_account_at_accounts_update(slot, bank_id, acct, &transaction, pubkey, current_write_version))`（L351-360）；最后 L365 `accounts_db.store_accounts_unfrozen(accounts, bank_id, ancestors)`
- L369+ `#[cfg(test)] mod tests`：L396-400 `const TEST_ACCOUNT_LOCK_LIMITS: TransactionAccountLockLimits { legacy/v0/v1: DEFAULT_TX_ACCOUNT_LOCKS }`；L551 `fn test_load_by_program_slot()`（L567-571 用 `BankId::new(0)`）

## 13. AccountsDb 结构与关键流程（5193 行）

字段与常量：
- L21-22 `mod accounts_db_config; mod geyser_plugin_utils;`
- L109 `const WRITE_CACHE_LIMIT_BYTES_DEFAULT: u64 = 15_000_000_000;`
- L111 `const DEFAULT_NUM_DIRS: u32 = 4;`
- L116 `pub const TOTAL_IO_URING_BUFFERS_SIZE_LIMIT: usize = 2_000_000_000;`
- L121 `const SHRINK_INSERT_ANCIENT_THRESHOLD: usize = 10;`
- L125 `const MIN_DATA_LEN_TO_READ_CACHE_ON_FLUSH: usize = 1024 * 1024;`
- L187 `pub struct AccountFromStorage`（L193 `impl IsZeroLamport`；L200-206 pubkey/stored_size/data_len）
- L226 `pub struct GetUniqueAccountsResult`；L231 `pub struct AccountsAddRootTiming`
- L252 `const ANCIENT_APPEND_VEC_DEFAULT_OFFSET: Option<i64> = Some(100_000);`
- L256 `const DEFAULT_ANCIENT_STORAGE_IDEAL_SIZE: u64 = 100_000;`
- L259 `pub const DEFAULT_MAX_ANCIENT_STORAGES: usize = 100_000;`
- L272-275 `pub const DEFAULT_ACCOUNTS_SHRINK_OPTIMIZE_TOTAL_SPACE: bool = true;` / `pub const DEFAULT_ACCOUNTS_SHRINK_RATIO: f64 = 0.80;` / `const DEFAULT_ACCOUNTS_SHRINK_THRESHOLD_OPTION: AccountShrinkThreshold`
- L292 `pub struct IndexGenerationInfo`；L307 `struct IndexGenerationAccumulator`（L336 new / L355 accumulate）；L386 `struct IndexGenerationSlotArena`（L392 ensure_empty）
- L404 `pub struct DuplicatesLtHash(pub LtHash)`（L406 Default）
- L413 `struct GenerateIndexTimings`（L434 report）
- L508/L514 `impl IsZeroLamport for AccountSharedData / for Account`
- L540-603 `impl LoadedAccount<'_>`：L541 pubkey, L548 take_account, L558 is_cached, L566 data_len；L571 `impl ReadableAccount for LoadedAccount`
- L605 `struct CleanKeyTimings`；L611 `pub fn get_temp_accounts_paths(count)`
- L632 `pub struct AccountsDb`；L751 `pub fn quarter_thread_count()`
- L780 `pub fn new_with_config`；L864 取 `accounts_file_provider`
- L887 `pub fn initialize_storages(&mut self, storage: AccountStorageMap, next_id: AccountsFileId)`；L897 `fn raise_next_id_above(max_id)`
- L905 `bank_hash_details_dir()`；L910 `has_accounts_update_notifier()`；L916 `fn next_id()`
- L927 `fn collect_reclaims`；L952 `fn clean_accounts_older_than_root(reclaims: &ReclaimsWithNewestSlot<AccountInfo>)`
- L981 `fn queue_shrink_candidates(slots) -> usize`；L1005 `fn queue_shrink_candidates_for_all_slots()`
- L1011 `pub fn finish_startup`
- L1027 `pub fn purge_keys_exact<C>`
- L1064 `fn max_clean_root(proposed_clean_root)`；L1080 `fn get_oldest_non_ancient_slot(epoch_schedule)`；L1086 `…_from_slot`
- L1105 `fn collect_uncleaned_slots_up_to_slot`；L1118 `fn remove_uncleaned_slots_up_to_slot_and_move_pubkeys`
- L1157 `fn construct_candidate_clean_keys`
- L1205 `fn sweep_slots_after_snapshot`
- L1245 `fn verify_index(max_slot_inclusive)`
- L1324 `pub fn clean_accounts(&self, max_clean_root_inclusive: Slot)`
- L1617 `fn handle_reclaims`；L1634 `fn process_dead_slots(dead_slots: &IntSet<Slot>, purge_stats: &PurgeStats)`
- L1661 `fn verify_accounts_index_for_shrink`
- L1703 `pub fn get_unique_accounts_from_storage`
- L1887 `fn shrink_storage(&self, store: Arc<AccountStorageEntry>)`
- L1985 `pub fn mark_dirty_dead_stores`
- L2031 `pub fn get_store_for_shrink`；L2049 `fn select_candidates_by_total_usage`（L2054 `struct StoreUsageInfo`）
- L2132 `fn get_sorted_potential_ancient_slots(oldest_non_ancient_slot)`；L2155 `pub fn shrink_ancient_slots(epoch_schedule)`；L2169 `pub fn shrink_candidate_slots(epoch_schedule) -> usize`
- L2270 `fn root_as_ancestors(root: Slot) -> Ancestors`
- L2282 `pub(crate) fn scan_accounts<F>(…)`
- L2412 `pub fn scan_cache_storage_fallback<R, B>(&self, slot, bank_id, cache_map_func, storage_fallback_func) -> ScanStorageResult<R,B>`：若在写缓存 → `ScanStorageResult::Cached`；否则注释 L2443-2445「slot 不在缓存 ⇒ 全部账户信息必然已 flush（只在 flush_slot_cache 完成后才把 rooted slot 移出缓存）」→ `get_slot_storage_entry_shrinking_in_progress_ok` → `ScanStorageResult::Stored`
- L2466-2476 `pub fn load(&self, ancestors, pubkey, populate_read_cache: PopulateReadCache, load_filter: Option<impl Fn(u64,&Pubkey,usize)->bool>) -> Option<(AccountSharedData, Slot)>`（注释 L2466：zero lamport 返回 None；实现 `.filter(|(account,_)| !account.is_zero_lamport())`）
- L2478-2551 `fn do_load`：**写缓存（L2486-2499 `accounts_cache.load_latest(pubkey, ancestors)`）→ 只读缓存（L2506-2519 `read_only_accounts_cache.load(pubkey, |slot| ancestors.is_ancestor(slot))`）→ 索引+storage（L2523-2530 `accounts_index.get_with_and_then(pubkey, ancestors, true, |slot_list_item| (slot_list_item.slot(), self.storage.get_account_accessor(slot_list_item)))`）**；注释 L2501-2505 解释只读缓存为什么可以先于索引（每个 pubkey 只存一个版本，flush 更新会 drop 该 entry）；L2535 `account_accessor.get_account_shared_data_if(load_filter)`；L2537-2549 只在 `populate_read_cache == PopulateReadCache::True && !is_zero_lamport` 且 `accounts_index.if_newest_and_then(pubkey, slot, …)` 持锁确认仍是最新时才写入只读缓存（注释 L2542-2544：`store_accounts_for_flush`、`store_accounts_for_squash`、`purge_slots_for_snapshot_minimizer` 的 read-cache 移除依赖这一点）
- L2553-2572 `fn create_store(slot, size)`（L2553 `#[cfg_attr(test, qualifiers(pub(crate)))]`）
- L2574 `pub fn enable_bank_drop_callback`；L2584 `pub fn purge_slot(&self, bank_id: BankId, is_serialized_with_abs: bool)`；L2608 `fn purge_slots_from_cache`；L2647 `fn handle_pubkeys_removed_from_cache`；L2658 `fn purge_dead_slots_from_storage`；L2703 `pub fn purge_slots_for_snapshot_minimizer`；L2770 `fn purge_slots(bank_ids: impl Iterator<Item = BankId> + Clone)`；L2801 `pub fn mark_banks_removed(&self, remove_slots: &[(Slot, BankId)])`
- L2824 `pub fn lt_hash_account(account: &impl ReadableAccount, pubkey: &Pubkey) -> AccountLtHash`；L2832 `lt_hash_account_with_hasher`；L2851 `pub fn add_account_to_lt_hash`；L2864 `fn write_account_hash_input<S: SingleLtHashUpdater>`
- L2877 `pub fn mark_bank_frozen(&self, bank_id: BankId)`
- L2888 `fn should_aggressively_flush_cache`；L2897 `pub fn flush_accounts_cache(&self, force_flush: bool, requested_flush_root: Option<Slot>)`
- L3005 `fn flush_rooted_accounts_cache_with_clean`；L3022 `fn flush_rooted_accounts_cache_without_clean`；L3032 `fn flush_rooted_accounts_cache`
- L3077 `fn select_pubkeys_to_store`；L3116 `fn do_flush_slot_cache`；L3218 `fn flush_slot_cache(&self, bank_id: BankId, pubkeys_to_store: &PubkeysToStore) -> FlushStats`；L3230 `fn report_store_stats`
- L3321 `pub fn calculate_accounts_lt_hash_at_startup_from_index`；L3402 `pub fn calculate_capitalization_at_startup_from_index(&self, ancestors: &Ancestors) -> u64`
- L3465 `fn apply_offset_to_slot(slot, offset)`；L3474 `pub fn get_pubkey_account_for_slot`
- L3507 `fn update_index_for_flush`；L3545 `fn update_index_for_shrink`；L3559 `fn should_not_shrink(alive_bytes, total_bytes)`；L3564 `fn can_purge_zero_lamport_accounts(&self, slot: Slot)`；L3581 `fn is_shrinking_productive(&self, store: &AccountStorageEntry)`
- L3615 `fn remove_dead_accounts`
- L3721-3766 `pub(crate) fn store_accounts_unfrozen(&self, accounts: impl StorableAccounts<'a>, bank_id: BankId, ancestors: &Ancestors)`：空则 return（L3729-3731）；L3735-3736 `write_accounts_to_cache(accounts.target_slot(), bank_id, &accounts, ancestors)`；然后 stats（num_initial_accounts_to_store / num_accounts_stored / num_duplicate_accounts_skipped / num_ephemeral_accounts_skipped / num_ancestors_zero_lamport_skipped / account_data_bytes_stored）
- L3771-3791 `pub(crate) fn store_accounts_for_squash(&self, accounts, storage: &AccountStorageEntry) -> StoreAccountsForSquashStats`（注释 L3770「This fn is to only be called by ancient squash」；内部调 `store_accounts_for_shrink` 后逐个 `read_only_accounts_cache.remove_assume_not_present`）
- L3798-… `pub fn store_accounts_for_shrink(&self, accounts: &impl StorableAccounts<'a>, storage: &AccountStorageEntry) -> StoreAccountsForShrinkStats`（doc L3793-3797：`UpsertReclaims` 设为 `IgnoreReclaims`…）
- L3825 `fn store_tombstones`；L3843 `fn store_accounts_for_flush`；L3940 `fn is_ancestor_zero_lamport(&self, pubkey, ancestors) -> Option<bool>`；L3959 `fn write_accounts_to_cache`；L4009 `fn write_accounts_to_storage`；L4050 `fn report_store_timings`
- L4139 `pub fn add_root(&self, bank_id: BankId) -> AccountsAddRootTiming`
- L4159 `pub fn get_storages`；L4176 `latest_full_snapshot_slot()`；L4181 `set_latest_full_snapshot_slot(slot)`；L4188 `set_last_swept_full_snapshot_slot(slot)`
- L4204 `fn generate_index_for_storages`；L4268 `fn generate_index_for_slot`；L4408 `pub fn generate_index`；L4444 `pub fn generate_index_from`；L4648 `fn reduce`（IndexGenerationAccumulator 内部）
- L4792 `fn mark_obsolete_accounts_at_startup`；L4834 `fn visit_duplicate_pubkeys_during_startup`
- L4886 `pub fn print_accounts_stats(label)`；L4891 `fn print_index`；L4906 `pub fn print_count_and_status(label)`
- L4964-4977 `impl AccountStorageEntry { fn accounts_count(&self) }`
- L4978+ `impl AccountsDb`（测试辅助，`#[cfg(feature="dev-context-only-utils")]`/test）：L4979 `default_for_tests`, L4983 `new_for_tests_with_config`, L4992 `get_len_of_slots_with_uncleaned_pubkeys`, L4997 `clean_accounts_for_tests`, L5009 `flush_accounts_cache_slot_for_tests`, L5017 `add_root_and_flush_write_cache`, L5022 `add_root_for_tests`, L5027 `slot_cache_for_tests`, L5037 `do_load_for_tests`, L5050 `assert_load_account`, L5056 `assert_not_load_account`, L5064 `contains`, L5068 `check_accounts`, L5084 `store_for_tests`, L5120 `modify_accounts`, L5127 `check_storage`, L5133 `create_account`, L5167 `alive_account_count_in_slot`, L5181 `flush_root_write_cache`, L5185 `all_account_count_in_accounts_file`

## 待补（取证进行中）
- accounts_index/ 子模块与 pubkey_bins
- ancient storage、obsolete_accounts、accounts_hash、stake_rewards、partitioned_rewards、store-histogram
- runtime 侧分工
- 测试用例名与行号

## 14. 账户索引 AccountsIndex（accounts_index.rs 1852 行 + accounts_index/ 子模块）

顶层常量：`accounts-db/src/accounts_index.rs` L43 `pub const BINS_DEFAULT: usize = 8192`；L44 `BINS_FOR_TESTING = 2`；L45 `BINS_FOR_BENCHMARKS = 8192`；L47 `FLUSH_THREADS_TESTING = NonZeroUsize::new(1)`；L54-61 `ACCOUNTS_INDEX_CONFIG_FOR_TESTING`；L62-69 `ACCOUNTS_INDEX_CONFIG_FOR_BENCHMARKS`（InMemOnly）。L70-74 类型：`SlotList<T> = SmallVec<[SlotListItem<T>; 1]>`、`ReclaimsSlotList<T> = Vec<SlotListItem<T>>`、`ReclaimsWithNewestSlot<T> = Vec<(SlotListItem<T>, Slot)>`（注释 L72：每个 reclaim 带该账户最新幸存条目的 slot）、`SlotListItem<T> = (Slot, T)`。L78-85 `pub(crate) struct InsertNewIfMissingIntoPrimaryIndexInfo { count, num_did_not_exist, num_existed_in_mem }`。L89-110 `pub enum ScanFilter { #[default] All, OnlyAbnormal, OnlyAbnormalWithVerify, OnlyAbnormalTest }`。L114-120 `pub enum UpsertReclaim { IgnoreReclaims, ReclaimOldSlots }`。L121-126 `pub trait IndexValue: 'static + IsZeroLamport + DiskIndexValue` / `pub trait DiskIndexValue: 'static + Clone + Debug + PartialEq + Copy + Default + Sync + Send`。L130-146 `pub enum IndexLimit { InMemOnly, Threshold(IndexLimitThreshold) }`（IndexLimitThreshold: num_bytes/num_entries_overhead/num_entries_to_evict）。L149-157 `pub struct AccountsIndexConfig { bins, num_flush_threads, drives, index_limit, ages_to_stay_in_cache, num_initial_accounts }`；L159-170 Default=InMemOnly。L172-174 `pub fn default_num_flush_threads() -> NonZeroUsize` = max(2, num_cpus/4)。L179-185 `pub struct AccountsIndex<T, U> { pub account_maps: Box<[Arc<InMemAccountsIndex<T,U>>]>, pub bin_calculator: PubkeyBinCalculator, storage: AccountsIndexStorage<T,U>, pub purge_older_root_entries_one_slot_list: AtomicUsize }`。L192-201 `new(config, exit)`。

- L242-249 `pub fn get_and_then<R>(&self, pubkey, callback: impl FnOnce(Option<&AccountMapEntry<T>>) -> (bool, R)) -> R`（回调返回 (should_add_to_in_mem_cache, R)）
- L251-268 `pub(crate) fn if_newest_and_then<R>(&self, pubkey, slot, f)` — doc「Calls f under pubkey's slot list lock if slot is its newest version」；内部 latest_slot(None, slot_list, None)
- L270-286 `pub(crate) fn get_with_and_then<R>(&self, pubkey, ancestors, should_add_to_in_mem_cache, callback: impl FnOnce(LockedSlotListItem) -> R) -> Option<R>` — max_root = ancestors.min_slot()
- L288-300 `pub(crate) fn get_account_info_with_and_then` — slot_list_read_lock + latest_slot + locked_item
- L302-312 `contains`（DCOU）/ L314-320 `pub fn handle_dead_keys` → bin.remove_if_slot_list_empty
- L322-356 `pub(crate) fn scan_accounts<F>(&self, ancestors, max_root, func, should_abort)` — 遍历 iter() 每个 bin 的 pubkeys，latest_slot(Some(ancestors), list, Some(max_root)) 后调 func；每个 pubkey 后检查 should_abort
- L358-380 `pub(crate) fn purge_exact(&self, pubkey, slots_to_purge: impl Contains<Slot>, reclaims)` — slot_list_mut + retain_and_count
- L382-415 `pub(crate) fn latest_slot(&self, ancestors: Option<&Ancestors>, slot_list: &[SlotListItem<T>], max_root_inclusive: Option<Slot>) -> Option<usize>`：① 有 ancestors 时倒序找最新 ancestor；命中则提前返回 `slot_list.len() - 1 - rv`（注释：root 比 newest ancestor 新但非 ancestor ⇒ 不同 fork 不能返回）；② 否则取 slot <= max_root_inclusive 的最大 slot
- L446-507 `pub(crate) fn scan<'a, F, I>(&self, pubkeys: I, callback: F, filter: ScanFilter)`（rayon 并行）
- L509-511 `get_bin(&self, pubkey) -> &InMemAccountsIndex<T,U>`（bin_calculator.bin_from_pubkey）；L513 `bins()`；L520-533 `pub fn write_through_pubkeys(Vec<Pubkey>)`
- L535-589 `insert_new_if_missing_into_primary_index`；L591-627 `insert_new_if_missing_into_in_mem_index`
- L629-647 `populate_and_retrieve_duplicate_keys_from_startup`
- L649-675 `pub fn upsert(&self, new_slot, old_slot, pubkey, account_info, reclaims, reclaim: UpsertReclaim)`（store_raw=true 注释 L652）
- L677-682 `pub fn replace(&self, new_slot, old_slot, pubkey, account_info)` — doc：shrink 专用；旧条目直接丢弃、不返回 reclaims；old_slot 不在则 panic
- L684-689 `pub fn delete(&self, pubkey, reclaims)`
- L691-704 `slot_list_len`（DCOU）
- L706-735 `fn purge_older_root_entries(slot_list: &mut SlotListWriteGuard<T>, reclaims: &mut ReclaimsWithNewestSlot<T>, max_clean_root_inclusive) -> bool` — 取 <= max_clean_root 的最大 slot 为 newest_slot，retain 小于它的全部；剩 0 条返回 true；L708-710 单条 slot list 计数器
- L737-762 `pub fn clean_rooted_entries(&self, pubkey, reclaims, max_clean_root_inclusive) -> bool` — 注释 L742-745：只剩单个 zero-lamport 时也 reclaim（将转成 tombstone）
- L764-777 `pub fn clean_rooted_entries_by_bin(&self, pubkeys_by_bin: &[Pubkey]) -> ReclaimsSlotList<T>` — 同一 bin 的 pubkeys 批量 clean（startup 用）
- L782-788 `pub(crate) enum Startup { Normal, Startup }`

### 子模块（`accounts-db/src/accounts_index/`）
- account_map_entry.rs（305 行）：L21 `pub struct AccountMapEntry<T> { slot_list: RwLock<SlotList<T>>, meta: AccountMapEntryMeta }`；L31 `const _: () = assert!(size_of::<AccountMapEntry<AccountInfo>>() == 48)`；L34-47 `new`；L49-63 dirty()/mark_dirty()/clear_dirty()；L65-84 age()/set_age()/try_exchange_age()；L86-92 slot_list_lock_read_len；L94-100 slot_list_read_lock → SlotListReadGuard；L102-107 slot_list_write_lock；L109-141 SlotListReadGuard（Deref；L121 locked_item(index) -> LockedSlotListItem；L126 locked_items）；L143-155 LockedSlotListItem（slot()/info()）；L157-210 SlotListWriteGuard（push/retain_and_count/clear/assign/clone_list/Deref/DerefMut）；L212-238 AccountMapEntryMeta（new_dirty/new_clean）；L240-267 PreAllocatedAccountMapEntry（Cache/Disk 变体 + IsZeroLamport + From→SlotListItem）；L271-304 new/allocate/into_account_map_entry
- accounts_index_storage.rs（129 行）：L19-25 `pub struct AccountsIndexStorage<T,U> { _bg_threads: BgThreads, pub storage: Arc<BucketMapHolder<T,U>>, pub in_mem: Box<[Arc<InMemAccountsIndex<T,U>>]> }`（doc L18「Manages the lifetime of the background processing threads」）；L33-49 BgThreads（Drop: exit=true + notify_all + join）
- bucket_map_holder.rs（816 行）：L24-25 `pub type Age = u8; pub type AtomicAge = AtomicU8`；L42/L52 `pub const DEFAULT_NUM_ENTRIES_OVERHEAD: usize = 5_000` / `DEFAULT_NUM_ENTRIES_TO_EVICT: usize = 10_000`（doc：high/low watermark）；L55 `pub const MINIMAL_THRESHOLD_NUM_BYTES: u64 = 25_000_000_000`（doc L54：deprecated minimal index limit）；L54-101 `pub struct BucketMapHolder { pub disk: Option<BucketMap<(Slot, U)>>, pub count_buckets_flushed, … ages: AtomicAge×3, age_ms: AtomicInterval, in_mem: Box<[Arc<InMemAccountsIndex>]> }`；L111-524 impl：L113 is_disk_index_enabled、L118 should_write_through、L124/L134 should_evict_based_on_count/free_entries、L148 max_evictions_for_threshold、L161 increment_age、L181 future_age_to_flush、L190 has_age_interval_elapsed、L211 wait_for_idle、L229 current_age、L233 bucket_flushed_at_current_age、L257/L262 maybe_advance_age(_internal)、L272-373 new、L374 calculate_target_entries_per_bin、L389 next_bucket_to_flush、L398 age_interval_ms、L403/L431 throttling_wait_ms(_internal)、L439 should_thread_sleep、L452 background（后台 flush/evict 线程主体）。测试 L549-814：test_next_bucket_to_flush, test_ages, test_age_increment, test_throttle, test_disk_index_enabled, test_should_evict_based_on_count_with_threshold_limit, test_should_evict_based_on_count_in_mem_only, test_should_evict_based_on_free_entries_with_threshold_limit, test_should_evict_based_on_free_entries_in_mem_only, test_max_evictions_threshold, test_age_time, test_age_broad
- in_mem_accounts_index.rs（2814 行）：L34 `type BinMap = DashMap<Pubkey, Arc<AccountMapEntry<T>>, BuildNoHashHasher<Pubkey>>`（确切形状待确认——grep 未展开）；L43 `pub struct InMemAccountsIndex<T,U> { pub map: BinMap, has_aged: AtomicBool, holder: Arc<BucketMapHolder<T,U>>, startup_stats: StartupStats }`（待确认字段名）；L121 new、L191 keys、L208 load_from_disk、L238 get_only_in_mem、L283 get_internal_inner、L326 remove_if_slot_list_empty_value、L343 remove_if_slot_list_empty_entry、L384 delete、L414 remove_if_slot_list_empty、L435 slot_list_mut、L464 write_to_disk、L493 write_through、L511 try_write_through、L532 clean_slot_list_on_startup、L562 upsert、L588 replace、L622 get_or_create_index_entry_for_pubkey、L812 disk_to_cache_entry、L824 startup_insert_only、L961 flush、L968/973 size_of_uninitialized/single_entry、L977 should_evict_based_on_age、L986 gather_possible_evict_candidates、L1015 evict_scan、L1040 write_startup_info、L1135 populate_and_retrieve_duplicate_keys_from_startup、L1217 exceeds_thresholds、L1251 flush_internal、L1326 reallocate_to_clear_tombstones、L1360 evict_from_cache、L1431 len_and_cap_for_startup、L1437 len
- iter.rs（168 行）：L11 `pub struct AccountsIndexPubkeyIterator`（next L32；遍历所有 bin 的 keys）。测试 L53 test_visits_all_bins, L62 test_exhausted, L87 test_some_empty_bins, L130 test_no_empty_bins
- stats.rs（604 行）：L18 `const STATS_INTERVAL_MS: u64 = 10_000`；L21 `pub struct Stats`；L177 report_stats

### pubkey_bins.rs（308 行）
- L7 `type ReadBytesType = u32`；L27-28 `const MAX_BINS_POW2: usize = 25`（注释 L15-26：读 4 字节 pubkey + 最多 7 bit 偏移 ⇒ 最大 2^25 bins）；L34-35 `const MAX_OFFSET: usize = 231`；L40-41 `const MAX_BYTE_OFFSET: usize = 28`
- L49-59 `pub struct PubkeyBinCalculator { byte_offset, bit_offset, mask }`（doc L44-48：可克隆，同 pubkey→bin 结果一致；用 `PubkeyBinCalculatorBuilder::with_bins` 构造）
- L61-73 `pub fn bin_from_pubkey(&self, pubkey) -> usize`（read_bytes → `>> bit_offset & mask`）
- L75-102 `fn read_bytes`（unsafe read_unaligned，避免越界检查；注释 L79-93 说明安全前提）
- L118-175 `pub struct PubkeyBinCalculatorBuilder`（L131 `with_bins(NonZeroUsize)`；L152 `with_bins_and_offset`）
- 测试：L183 test_bin_from_pubkey_is_deterministic, L207 test_builders_produces_unique_instances, L226 test_builders_with_same_offset_produce_identical_instances, L244 test_all_valid_bins, L257 test_all_valid_offsets, L271 test_num_bins_not_power_of_two_should_panic, L279 test_num_bins_too_large_should_panic, L287 test_bad_offset_should_panic, L297 test_not_enough_read_from_pubkey_should_panic

### 依赖：solana-bucket-map（仓库内 bucket_map/ crate，4417 行）
- bucket_map/src/：bucket.rs 1598, bucket_api.rs 155, bucket_item.rs 8, bucket_map.rs 700, bucket_stats.rs 43, bucket_storage.rs 751, index_entry.rs 533, lib.rs 11, restart.rs 618
- `accounts-db/Cargo.toml` L64 `solana-bucket-map = { workspace = true }`；workspace `Cargo.toml` L377 `solana-bucket-map = { path = "bucket_map", version = "=5.0.0-alpha.2" }`
- bucket_map/src/bucket_map.rs：L17 `pub struct BucketMapConfig { max_buckets }`；L37 `pub struct BucketMap<T>`；L78 new、L150 num_buckets、L155 read_value、L160 delete_key、L165 insert、L170 try_insert、L175 update、L182 get_bucket、L186 get_bucket_from_index、L191 bucket_ix
- accounts-db 只用两个入口：in_mem_accounts_index.rs L13 `solana_bucket_map::bucket_api::BucketApi`；bucket_map_holder.rs L9 `solana_bucket_map::bucket_map::{BucketMap, BucketMapConfig}`

## 15. 测试目录现状（关键变化：顶层集成测试删除）

- `accounts-db/tests/` 只剩 `read_only_accounts_cache.rs`（旧基线的 `accounts-db/tests/accounts_db.rs` 已删除；`git log --diff-filter=D` 可证）⇒ 测试主体迁入 `accounts-db/src/accounts_db/tests.rs`（44 行）+ `accounts-db/src/accounts_db/tests/`（append_vec.rs / impl.rs 265831B / split_file.rs 16 行）
- `accounts-db/src/accounts_db/tests.rs`：L1-2 `//! Accounts-db test suite.` `#![cfg(test)]`；L9-10 `mod append_vec; mod split_file;`；L12-15 `pub use { append_vec::DEFAULT_ACCOUNTS_DB_CONFIG as ACCOUNTS_DB_CONFIG_APPEND_VEC, split_file::DEFAULT_ACCOUNTS_DB_CONFIG as ACCOUNTS_DB_CONFIG_SPLIT_FILE };` ⇒ AppendVec/SplitFile 两种 provider 参数化跑同一套 impl.rs 测试
- benches/：accounts_index.rs, bench_accounts_file.rs, bench_hashing.rs, bench_lock_accounts.rs, bench_serde.rs, read_only_accounts_cache.rs, utils/
- tests/split_file.rs：`DEFAULT_ACCOUNTS_DB_CONFIG` with `AccountsFileProvider::Split`（L1-16）

## 16. ancient（ancient_append_vecs.rs 2627 行，全部收拢在一个文件）

- L1-4 模块 doc：「helpers for squashing append vecs into ancient append vecs」「multiple 'slots' squashed into a single older (ie. ancient) slot for convenience and performance」
- L34-44 `struct PackedAncientStorageTuning { max_ancient_slots, ideal_storage_size, max_resulting_storages }`
- L46-60 `struct SlotInfo`；L62-73 `struct AncientSlotInfos`；impl L75-252：add / filter_ancient_slots / sort_shrink_indexes_by_bytes_saved / choose_storages_to_shrink / truncate_to_max_storages / filter_by_smallest_capacity
- L254-259 `struct WriteAncientAccounts<'a> { shrinks_in_progress: HashMap<Slot, ShrinkInProgress<'a>>, metrics: SquashStatsSub }`
- `impl AccountsDb` L261-631：L267 `combine_ancient_slots_packed(&self, sorted_slots: Vec<Slot>)`（tuning: max_ancient_slots=max_ancient_storages, ideal=get_ancient_append_vec_capacity()=128 MiB, max_resulting_storages=10；`active_stats.activate(ActiveStatItem::SquashAncient)`）；L293 combine_ancient_slots_packed_internal；L361 collect_sort_filter_ancient_slots；L382 write_ancient_accounts；L420 calc_ancient_slot_info；L466 write_packed_storages；L504 get_unique_accounts_from_storage_for_combining_ancient_slots；L523 finish_combine_ancient_slots_packed_internal（L533-539 注释+panic：ancient squash 只跑在远早于 latest full snapshot 的 slot，squash 写路径无 tombstone 处理，出现 carry-forward tombstone 即 panic「ancient squash reached a carry-forward tombstone at slot {slot}」）；L578 calc_accounts_to_combine；L608 write_one_packed_storage（内部 store_accounts_for_squash → shrink_in_progress.new_storage()）
- L633-641 `struct AccountsToCombine`；L643-736 `struct PackedAncientStorage` + `pack()`
- L740-760 `pub const fn get_ancient_append_vec_capacity() -> u64 = 128 * 1024 * 1024`（const assert < MAXIMUM_APPEND_VEC_FILE_SIZE 且 % PAGE_SIZE==0）
- accounts_db.rs 侧入口：L2155-2168 `pub fn shrink_ancient_slots(&self, epoch_schedule)`：`if self.ancient_append_vec_offset.is_none() { return; }` → get_oldest_non_ancient_slot → get_sorted_potential_ancient_slots → combine_ancient_slots_packed；L2132-2150 `fn get_sorted_potential_ancient_slots`（storage.slots_less_than(max_slot_exclusive) 后排序）；L1080-1090 `get_oldest_non_ancient_slot(_from_slot)`（ancient_append_vec_offset 偏移）；L2203-2218 shrink_candidate_slots 内把 ancient slots 推入 `best_ancient_slots_to_shrink: RwLock<VecDeque<(Slot, u64)>>`（L745 字段）
- 配置：accounts_db.rs L252 `const ANCIENT_APPEND_VEC_DEFAULT_OFFSET: Option<i64> = Some(100_000)`；L256 `DEFAULT_ANCIENT_STORAGE_IDEAL_SIZE: u64 = 100_000`；L259 `pub const DEFAULT_MAX_ANCIENT_STORAGES: usize = 100_000`；L638-640 config 字段 ancient_append_vec_offset / ancient_storage_ideal_size / max_ancient_storages
- **已删除的旧符号（grep accounts-db/ 全 0 命中，可写进「已移除能力」）**：age_ancient_storages、combine_ancient_slots_internal、is_candidate_ancient_storage、should_cleanup_ancient_storages、verify_ancient_append_vecs、handle_expired_reference_count、initialize_append_vecs_for_ancient_verify、ancient_verify、old_sort_calculator、calculate_squash_ratio。`write_ancient_accounts` 仍在（27 命中，现为 write_packed_storages 内部步骤）

## 17. 引用计数与 obsolete_accounts（obsolete_accounts.rs 154 行，新文件）

- L4-17 `pub struct ObsoleteAccountItem { pub offset: Offset, pub data_len: usize, pub slot: Slot }`；L19-21 `pub struct ObsoleteAccounts { pub accounts: Vec<ObsoleteAccountItem> }`（Default）
- L26-39 `mark_accounts_obsolete(&mut self, newly_obsolete_accounts: impl ExactSizeIterator<Item=(Offset, usize)>, slot: Slot)`
- L44-56 `filter_obsolete_accounts(&self, slot: Option<Slot>) -> impl Iterator<Item=(Offset, usize)>`（None = 全部）
- L59-70 `obsolete_accounts_for_snapshots(&self, slot: Slot) -> ObsoleteAccounts`
- 测试：L75 test_mark_accounts_obsolete、L98 test_filter_obsolete_accounts、L136 test_obsolete_accounts_for_snapshots
- 挂载点：`accounts-db/src/account_storage_entry.rs` L57 `pub(crate) obsolete_accounts: RwLock<ObsoleteAccounts>` 字段；L140-143 obsolete_accounts_for_snapshots(slot)；L146-148 obsolete_accounts_read_lock()；L154-157 + L258-262 filter_obsolete_accounts 调用；L346-348 `pub(crate) fn obsolete_accounts()`；L390-394 测试内 mark。**每个 AccountStorageEntry 记录自己 storage 内已被更高版本覆盖/删除的 (offset,data_len,slot) 列表，clean/flush/snapshot 用它回收空间与生成快照元数据**
- accounts_db.rs 侧：L326 num_obsolete_accounts_skipped（IndexGenerationAccumulator 字段）；L426-429 GenerateIndexTimings mark_obsolete_accounts_us / num_obsolete_accounts_marked / num_obsolete_accounts_skipped；L4792 mark_obsolete_accounts_at_startup；L4955 `enum MarkAccountsObsolete`；FlushStats 有 num_obsolete_slots_removed / num_obsolete_bytes_removed（flush_accounts_cache datapoint L2979-2985）
- `MarkObsolete` 参数出现在 store_accounts_for_flush（L3843 起，待细读时再确认枚举值）

## 18. hash：accounts_hash.rs 仅剩 12 行 + runtime 侧

- `accounts-db/src/accounts_hash.rs` 全文 12 行：`pub struct AccountLtHash(pub LtHash)`（L5）、`pub const ZERO_LAMPORT_ACCOUNT_LT_HASH: AccountLtHash = AccountLtHash(LtHash::identity())`（L8）、`pub struct AccountsLtHash(pub LtHash)`（L12）
- git log（近 8 条）：8e190be809 Removes SerdeAccountsHash and SerdeIncrementalAccountsHash (#7215)、8d7eb9d32d Removes AccountHash (#7214)、520bb22183 Removes merkle-based accounts hash calculation (#7153)、2c271db7dd Removes accounts_hash and incremental_accounts_hash (#7131)、6f4447f474 Removes accounts delta hash (#7112)、092ec6b14a Removes MerkleOrLatticeAccountsHash enum (#7039) ⇒ **旧篇的 AccountsHash/IncrementalAccountsHash/Merkle 树/ delta hash 已全部删除，只剩 lattice hash**
- accounts_db.rs 提供单账户与启动全量：L2824 `pub fn lt_hash_account(account: &impl ReadableAccount, pubkey: &Pubkey) -> AccountLtHash`；L2832 lt_hash_account_with_hasher；L2851 add_account_to_lt_hash；L2864 write_account_hash_input；L3321 `pub fn calculate_accounts_lt_hash_at_startup_from_index(...)`；L3402 calculate_capitalization_at_startup_from_index
- 运行期 slot 级增量在 runtime：`runtime/src/bank/accounts_lt_hash.rs`（1651 行）L63 `pub fn enqueue_on_chain_accounts_lt_hash_updates`、L110 enqueue_off_chain_accounts_lt_hash_updates、L196 finish_accounts_lt_hash_updates、L238 AccountsLtHashAsyncProgress、L500 AccountsLtHashManager。**分工：accounts-db 负责单账户字节级 lt-hash 原语与启动重放；bank 侧负责交易执行期的增量累积与终值**
- AccountsDb::generate_index（L4408）返回 IndexGenerationInfo，内含 AccountsLtHash + DuplicatesLtHash（L404-410）

## 19. stake_rewards / partitioned_rewards / blockhash_queue / 小文件

- stake_rewards.rs（198 行）：L15 `pub struct StakeRewardInfo`；L23 `pub struct StakeReward`；L30-34 get_stake_reward() -> i64；L36-41 `impl IsZeroLamport for StakeReward`；L44-77 `impl StorableAccounts for &[StakeReward]`（account / account_for_geyser / is_zero_lamport / data_len / pubkey / slot / target_slot / len）；L99+ new_random(rent) / credit(amount)（测试用）。用途：partitioned rewards 每块发放 stake 奖励时作为 StorableAccounts 直接写入 AccountsDb（绕过 AccountSharedData 包装）
- partitioned_rewards.rs（46 行）：L10 `pub const MAX_PARTITIONED_REWARDS_PER_BLOCK: u64 = 4096`；L14 `pub struct PartitionedEpochRewardsConfig`；L25 `pub const DEFAULT_PARTITIONED_EPOCH_REWARDS_CONFIG`；L41 new_for_test
- blockhash_queue.rs（413 行）：从 runtime 移入（git log 头 `23df8f2284 accounts-db,version: digest BlockhashQueue and Version with wincode only (#15861)`）。BlockhashQueue/BlockhashOrdersAge/wincode 序列化（细节待确认项）
- bank_id.rs（36 行）：L7 `pub struct BankId(u64)`；L9-17 new()/FIRST；L19 `impl solana_nohash_hasher::IsEnabled for BankId`（nohash 直接按 u64 哈希）；L21-24 From<BankId> for u64；L30-34 `pub struct BankIdGenerator(AtomicU64)` + next()。**BankId 进程内唯一、不跨重启/跨节点；同 slot 换 bank ⇒ 不同 BankId**（doc L3-5）
- is_zero_lamport.rs（5 行）：`pub trait IsZeroLamport { fn is_zero_lamport(&self) -> bool; }`
- is_loadable.rs（15 行）：`pub trait IsLoadable { fn is_loadable(&self) -> bool; }`（AccountSharedData 默认实现 = lamports != 0 || data 非空，待确认）
- contains.rs（49 行）：`pub trait Contains<'a, T: Eq+Hash>`（contains / contains_iter + &[T]、HashSet、IntSet 三个 impl）
- active_stats.rs（86 行）：L6 ActiveStats、L17 `pub enum ActiveStatItem`（Scan/Flush/Clean/Shrink/SquashAncient/…）、L28 ActiveStatGuard（Drop 时 update_and_log）
- waitable_condvar.rs（83 行）：WaitableCondvar（queue/notify/wait/timed wait，供 index 后台线程与 BgThreads 用）
- utils.rs（203 行）：（细节待补——多为 small 辅助）

## 20. read_only_accounts_cache.rs（691 行）

- L1 doc：「ReadOnlyAccountsCache used to store accounts, such as executable accounts, which can be large, loaded many times, and rarely change.」
- L30-31 `const CACHE_ENTRY_SIZE = size_of::<ReadOnlyAccountCacheEntry>() + size_of::<ReadOnlyCacheKey>()`；L32 `type ReadOnlyCacheKey = Pubkey`
- L41-51 `struct ReadOnlyAccountCacheEntry { account: AccountSharedData, slot: Slot, last_update_time: AtomicU64 }`（注释：slot 记录入缓存时的 slot，load 时须 pubkey+slot 都匹配）
- L53-63 `pub struct ReadOnlyCacheStats { hits, misses, evicts, load_ns, store_ns, evict_us, evict_run_count }`；L64-76 AtomicReadOnlyCacheStats
- L78-88 `struct EvictorControl { exit: Mutex<bool>, wake: Condvar }`（背景 evictor 早停控制）
- L107-154 `pub(crate) struct ReadOnlyAccountsCache { cache: Arc<DashMap<Pubkey, ReadOnlyAccountCacheEntry, AHashRandomState>>, _max_data_size_lo/_hi, data_size, cache_len, stats, timer: Instant, evictor_thread_handle: ManuallyDrop<JoinHandle>, evictor_control }`（注意 max_data_size_lo/hi 带 `_` 前缀——evict 判定实际用 data_size 与 evict_in_background 的参数，细节待确认）
- L157-191 `new(max_data_size_lo, max_data_size_hi, evict_sample_size, num_shards)`（assert num_shards 是 2 的幂；spawn_evictor）
- L196-217 `pub(crate) fn load(&self, pubkey, valid_slot: impl FnOnce(Slot) -> bool) -> Option<(AccountSharedData, Slot)>` — doc L190-193：每 pubkey 只存一版；hit 即 storage 最新版
- L194-196 account_size；L204-248 store_with_timestamp / store；L250-291 do_remove（含 remove_assume_not_present）；L293-357 spawn_evictor；L359-419 evict（随机采样 evict_sample_size 个候选）；L421-428 timestamp；L430-452 `pub fn evict_in_foreground<R,C>(...)`；L454-467 Drop（唤醒+join evictor）
- accounts_db.rs 侧默认参数（L760-778）：`DEFAULT_MAX_READ_ONLY_CACHE_DATA_SIZE_LO = 3_000_000_000`（注释 L759：2025-08-15 mainnet-beta 稳态约 2.5 GB）、`..._HI = 3_100_000_000`、`DEFAULT_READ_ONLY_CACHE_EVICT_SAMPLE_SIZE = 8`、`DEFAULT_READ_ONLY_CACHE_NUM_SHARDS = 65536`（注释 L770-777：2^16 shards，平均每 shard ~1 账户，压低争用）
- 写入点：do_load（L2537-2549，`if_newest_and_then` 持锁确认仍是最新版才写入）；删除点：store_accounts_for_flush / store_accounts_for_squash / purge_slots_for_snapshot_minimizer（`remove_assume_not_present`）
- tests/（本文件内 cfg(test)）：L514 test_accountsdb_sizeof、L523 test_read_only_accounts_cache_random、L592 test_evict_in_background、L636 test_cache_len_sequential_add_remove、L685 test_update_stat；另有 `accounts-db/tests/read_only_accounts_cache.rs`（顶层集成测试，现存）

## 21. store-histogram（accounts-db/store-histogram/，独立 bin crate）

- Cargo.toml：`[package] name = "agave-store-histogram"`，description「Tool to calculate account storage histogram」，publish=false
- src/main.rs（340 行）：clap CLI，位置参数 `ledger`（PATH）、`--offset`（SLOT-OFFSET，默认 100_000）。读 `<ledger>/accounts/run/` 下所有 `<slot>.<id>` 文件名 + 文件大小 → 两种直方图：`======== Normal Histogram`（normal_bin_widths：以 432000 为基按 div 分桶）与 `======== Normal Ancient Histogram`（normal_ancient：[0, 432000-offset] 单桶）。输出 lowest/highest slot、slot range、ancient boundary、beyond-boundary 数、每桶 count/min/max/sum/avg + 星号条。**用途：运维诊断 ancient 归并效果——检查 accounts run 目录里 storage 文件按 slot 的分布**
- 测试：L322-339 `#[test] test_calc`

## 22. runtime 侧分工（runtime/src/accounts_background_service.rs，1146 行）

- 常量：L41-44 `MIN_LOOP_INTERVAL = Duration::from_millis(100)`；L46-49 `CLEAN_INTERVAL = Duration::from_secs(60)`（注释：≈ 增量快照间隔 200 slots/50s + buffer）；L50 `SHRINK_INTERVAL = Duration::from_secs(1)`；L51-54 `pub const ROOTED_SLOTS_TO_KEEP_IN_CACHE: Slot = 32`（注释：更新的 root 留在写缓存）；L56-59 BANK_DROP_SIGNAL_CHANNEL_REPORT_INTERVAL=60_000ms、L60-61 MAX_DROP_BANK_SIGNAL_QUEUE_SIZE=10_000
- 结构：PrunedBankQueueLenReporter（L64-）、AbsRequestHandler / SnapshotRequestHandler（L148 `pub fn handle_snapshot_requests`，snapshot 路径 L258-323：force_flush_accounts_cache → clean_accounts → shrink_ancient_slots → shrink_candidate_slots）；AccountsBackgroundService（L416 `pub fn new`；L456 启动时 `accounts_db.finish_startup()`；L611 `pub fn setup_bank_drop_callback` → DroppedSlotsReceiver；L1034 `accounts_db.enable_bank_drop_callback()`）
- 后台主循环（L520-600）：无 snapshot request 时——max_clean_slot_inclusive = min(next_snapshot_request_slot, max_flush_slot) − 1；`should_clean = elapsed > CLEAN_INTERVAL`；force_flush = should_clean；`accounts_db.flush_accounts_cache(force_flush, Some(max_clean_slot_inclusive))`；should_clean ⇒ `accounts_db.clean_accounts(max_clean_slot_inclusive)`；`should_shrink = elapsed > SHRINK_INTERVAL`；`(should_shrink || should_clean)` ⇒ should_clean 时 `bank.shrink_ancient_slots()` + 总是 `bank.shrink_candidate_slots()`；循环尾按 MIN_LOOP_INTERVAL 补眠
- bank drop 路径（L377-380）：`accounts_db.purge_slot(*bank_id, true)`
- **分工总结：ABS 只负责「什么时候做」（60s clean / 1s shrink / snapshot 前 force flush），全部实际能力（flush/clean/shrink/ancient squash/purge）都封装在 accounts-db（AccountsDb/Bank 委托）**

## 23. is_loadable / utils / accounts_scan（补遗）

- is_loadable.rs 全文 15 行：trait IsLoadable + blanket impl `<T: IsZeroLamport> IsLoadable for T` → `!self.is_zero_lamport()`（注释：zero-lamport 账户的存在性非确定 ⇒ 永不 load 进 runtime）
- utils.rs（203 行）：L13-14 `pub const ACCOUNTS_RUN_DIR: &str = "run"` / `ACCOUNTS_SNAPSHOT_DIR: &str = "snapshot"`；L16-30 create_all_accounts_run_dirs / create_accounts_run_dir；L32-60+ move_and_async_delete_path_contents / move_and_async_delete_path（rename → *_to_be_deleted + 后台线程删除 + IN_PROGRESS_DELETES 去重，防阻塞）。（其余为 DirectIoSupport 等 agave_fs 辅助，行号待确认项）
- accounts_scan.rs（405 行）：L10 `pub type ScanResult<T> = Result<T, ScanError>`；L12-21 `pub enum ScanError { SlotRemoved { slot, bank_id }, Aborted(String) }`（error 字符串：「Node detected it replayed bad version of slot {slot:?} with id {bank_id:?}, thus the scan on said slot was aborted」）；L23-38 `pub struct ScanTracker { ongoing_scan_roots: RwLock<BTreeMap<Slot, u64>>, pub removed_bank_ids: Mutex<HashSet<BankId>>, bank_removals: AtomicU64, pub active_scans: AtomicUsize, pub max_distance_to_min_scan_slot: AtomicU64 }`（注释：removed_bank_ids 记录被弃 fork 的 BankId——同一 slot 可有多 bank；bank drop 时移除）。ScanTracker impl：min_ongoing_scan_root / mark_banks_removed /（其余方法行号待确认项）

## 24. AccountsDb 结构体字段（accounts_db.rs L632-749，逐字段实测）

L632 `pub struct AccountsDb`（字段名 @ 行）：
accounts_index(L634 AccountInfoAccountsIndex)；ancient_append_vec_offset(L638)；ancient_storage_ideal_size(L639)；max_ancient_storages(L640)；skip_initial_hash_calc(L643)；storage(L646 AccountStorage)；accounts_cache(L649 AccountsCache)；write_cache_limit_bytes(L651 Option<u64>)；read_only_accounts_cache(L653)；next_id(L656 AtomicAccountsFileId)；shrink_candidate_slots(L659 Mutex<ShrinkCandidates>)；write_version(L662 AtomicU64)；paths(L665 Vec<PathBuf>)；bank_hash_details_dir(L668)；temp_paths(L671)；thread_pool_background(L674 ThreadPool，注释：ABS 与 flush/clean/shrink 共用的后台池)；stats(L677)；load_account_stats(L680)；store_accounts_unfrozen_stats(L683)；clean_accounts_stats(L686)；external_purge_slots_stats(L689)；shrink_stats(L692)；shrink_ancient_stats(L695)；scan_tracker(L698 ScanTracker)；uncleaned_pubkeys(L701-704 DashMap<Slot, Vec<Pubkey>, BuildNoHashHasher<Slot>>，注释：flush 写缓存时填充，驱动 clean_accounts)；is_bank_drop_callback_enabled(L707)；shrink_ratio(L710)；latest_full_snapshot_slot_advanced_since_clean(L713-715)；accounts_update_notifier(L718)；active_stats(L721)；verify_index(L724)；accounts_file_provider(L727 注释：storage format to use for new storages)；use_direct_io(L730 注释：index generation 时 direct I/O)；scan_filter_for_shrinking(L733)；partitioned_epoch_rewards_config(L736-738 注释：partitioned rewards 激活前临时放这)；latest_full_snapshot_slot(L741-743 SeqLock<Option<Slot>>，None=不做快照)；last_swept_full_snapshot_slot(L746)；max_cleaned_root(L748-751 AtomicU64，注释：已被 clean 至少一次的最高 root；clean 后每个账户在该 slot 以下至多一条)；best_ancient_slots_to_shrink(L754-760 RwLock<VecDeque<(Slot,u64)>>，按 dead bytes 从大到小)；max_root(L763 AtomicU64)。
L624-628：`type CleaningCandidatesBin`、`type CleaningCandidates`、`type AccountInfoAccountsIndex = AccountsIndex<AccountInfo, ...>`（确切泛型待确认项）。

## 25. storable_accounts.rs（889 行）/ account_locks.rs（316 行）/ blockhash_queue.rs（413 行）

- storable_accounts.rs：L1 模块 doc「trait for abstracting underlying storage of pubkey and account pairs to be written」；L18-21 `pub enum AccountForStorage<'a> { AddressAndAccount((&'a Pubkey, &'a AccountSharedData)), StoredAccountInfo(&'a StoredAccountInfo<'a>) }`（Copy/Clone；两个 From impl L23-36）；L38-42 IsZeroLamport for AccountForStorage；L60-89 ReadableAccount for AccountForStorage；L97-102 `pub struct StorableAccountsCacher { slot: Slot, storage: Option<Arc<AccountStorageEntry>> }`；L108-164 `pub trait StorableAccounts<'a>: Sync`（方法 @ 行：account L110, account_for_geyser L121, is_zero_lamport L127, data_len L129, pubkey L131, account_default_if_zero_lamport L133（默认实现：zero-lamport 先查省得读盘）, slot L150, slots_and_pubkeys L153（默认）, target_slot L157, is_empty L159, len L163）。后续 L166-889 为各具体类型 impl（(&Pubkey,&AccountSharedData)、&[AccountSharedData]、&[StakeReward] 等）
- account_locks.rs：L18-34 `pub struct TransactionAccountLockLimits { legacy, v0, v1 }` + `for_version()`；L36-40 `pub struct AccountLocks { write_locks: HashSet<Pubkey>, readonly_locks: HashMap<Pubkey, u64> }`（字段名待确认项）；impl L41-163：try_lock_transaction_batch L45, unlock_accounts L69, can_lock_accounts L79, lock_accounts L96, is_locked_readonly L107, is_locked_write L112, can_read_lock L116, can_write_lock L121, lock_readonly L126, lock_write L130, unlock_readonly L134, unlock_write L149；L166 validate_account_locks；L184 has_duplicates。测试 L212-315：test_transaction_account_lock_limits_for_version, test_validate_account_locks_valid_no_dynamic, test_validate_account_locks_too_many_no_dynamic, test_validate_account_locks_duplicate_no_dynamic, test_validate_account_locks_valid_dynamic, test_validate_account_locks_too_many_dynamic, test_validate_account_locks_duplicate_dynamic, test_has_duplicates_small, test_has_duplicates_large
- blockhash_queue.rs（自 runtime 迁入）：L18-28 `struct HashInfo`（lamports_per_signature）+ getter；L41-57 `pub struct BlockhashQueue`（字段含 HashInfo 数组/age 上限等，待确认项）；impl L65-183：new L66, last_hash L76, next_durable_nonce L80, refresh_durable_nonce L84, get_lamports_per_signature L90, is_hash_valid_for_age L97, get_hash_info_if_valid L103, get_hash_age L109, genesis_hash L115, is_hash_index_valid L129, register_hash L133, purge L149, set_max_age L157, get_recent_blockhashes L168, get_max_age L178。测试 L191-412：test_register_hash, test_next_durable_nonce, test_reject_old_last_hash, test_queue_init_blockhash, test_get_recent_blockhashes, test_len, test_get_hash_age, test_is_hash_valid_for_age, test_get_hash_info_if_valid, test_change_max_age

## 26. SplitFile 磁盘格式（split_file/meta.rs / data.rs / common.rs 实测）

- common.rs（59 行）：L7-14 `pub struct LogicalOffset(pub u32)`（load 账户用的逻辑偏移）/ `pub struct FileOffset(pub FileSize)`（真实文件偏移）；L17-20 `pub struct ExternalDataOffset(pub FileOffset)`（外部 data 文件内偏移）；L23-29 `pub struct WriteInfo { start: FileOffset, num_bytes_written: usize }`；L32-47 `pub struct DataLen(pub u32)` + `DataLen::MAX: u32 = 10 * 1024 * 1024`（TryFrom 越界报 DataLenError::TooLarge；测试 test_data_len_max 校验 == MAX_PERMITTED_DATA_LENGTH）；L50-60 `pub enum DataRef<'data> { NoData, Inline(&'data [u8]), External(ExternalDataOffset) }`
- meta.rs：L118 `META_HEADER_SIZE = 64`；L120-121 `META_MAGIC = b"agave meta file\0"`、`META_FORMAT_VERSION = Version::new(1,0,0)`；L124-125 `META_ENTRY_OFFSET_ALIGNMENT = 1 << 5`（32B 对齐）；L128 `META_ENTRY_MAX_SIZE = 4 * 1024`；L131 `META_ENTRY_INLINE_DATA_MAX_SIZE = META_ENTRY_MAX_SIZE - META_ENTRY_FIXED_SIZE`（=4096−88）；L134 `META_ENTRY_FIXED_SIZE = 88`；L137-143 字段偏移：address@0, owner@32, lamports@64, rent_epoch@72, is_executable@80, data_len@84, data_ref@88；L145 create_meta_file；L173 read_meta_header；L217 write_meta_entry；L320/335 read_meta_entry / read_meta_entry_bytes；L352/361/405 parse_meta_entry / parse_meta_entry_fixed / parse_meta_entry_data_ref；L451-456 calculate_meta_entry_stored_size（fixed + inline data 或 +8B ExternalDataOffset）；L461-463 `should_store_account_data_in_meta_file(data_len) = data_len <= META_ENTRY_INLINE_DATA_MAX_SIZE`；L486 MetaHeader（MetaHeaderSerde: magic16 + version3×u64 + uid + _unused16 = 64B）
- data.rs：L82 `DATA_HEADER_SIZE = 64`；L84-85 `DATA_MAGIC = b"agave data file\0"`、版本 1.0.0；L88-89 `DATA_ENTRY_OFFSET_ALIGNMENT = 1 << 12`（4 KiB 对齐）；L92 `DATA_ENTRY_FIXED_SIZE = 36`；L95-96 data_len@0, address@4；L99 create_data_file；L129 read_data_header；L176 write_data_entry；L236 read_data_entry；L295 validate_data_entry_offset；L337 parse_data_entry；L380 calculate_data_entry_stored_size(data_len)（36 + data_len 对齐到 4 KiB）
- 关键语义：**index 里的 offset 指向 meta 文件条目；账户数据 ≤4008B 内联在 meta 条目里，更大的数据放 `<slot>.<id>.data` 兄弟文件（4 KiB 对齐条目，meta 条目里存 8B ExternalDataOffset）**
- split_file/utils.rs（1526B）：`file_offset_from_logical` / `logical_offset_from_file`（logical→file 换算须考虑 META_HEADER_SIZE 与对齐）
- as_bytes.rs / error.rs：字节转换辅助 / SplitFileError 定义（ReadMetaEntryError::OffsetOverrun 等）

## 27. flush 内部细节（accounts_db.rs 实测）

- L125 `const MIN_DATA_LEN_TO_READ_CACHE_ON_FLUSH: usize = 1024 * 1024;`
- `store_accounts_for_flush(accounts, size_for_new_storage, reclaim_handling)` L3843-3925：①L3850 `create_store(slot, size_for_new_storage)`；②L3853 `write_accounts_to_storage` → StoredAccountsInfo；③L3858 `self.storage.insert(Arc::new(storage))`（注释 L3856-3857：先写 storage 再动 index，保证看到 index 条目的人一定能找到账户）；④L3860-3862 `update_index_for_flush(&infos, &accounts, reclaim_handling)` 返回 reclaims；⑤L3864-3885 只读缓存处理：`data_len >= MIN_DATA_LEN_TO_READ_CACHE_ON_FLUSH`（1 MiB）且 `accounts_index.if_newest_and_then(pubkey, slot, || read_only_accounts_cache.store(...))` 成功 ⇒ 替换成大账户新版；否则 `read_only_accounts_cache.remove_assume_not_present(pubkey)`；⑥L3887-3910 reclaims 非空 ⇒ `handle_reclaims(reclaims.iter(), &purge_stats, MarkAccountsObsolete::Yes(slot))` + `queue_shrink_candidates(reclaimed slots)`；⑦L3912-3917 `if !is_slot_dead { assert storage 存在; reopen_storage_as_readonly_shrinking_in_progress_ok(slot) }`（注释：全部账户变 tombstone 且被 latest full snapshot 覆盖时 reclaim 会把刚 flush 的 storage 清掉）
- `is_ancestor_zero_lamport(pubkey, ancestors)` L3940-3957：先 `accounts_cache.load_latest` 命中即返回（注释：write cache 命中是本 fork 最新可见版）；否则 `accounts_index.get_with_and_then(... is_zero_lamport)`

## 28. 锚点补录（sr_tools.py anchors 实测，impl 块边界 + 方法行）

- accounts_db.rs impl 块：L755..4922 `impl AccountsDb`；L4978..5193 第二个 `impl AccountsDb`（test/DCU）；L4964..4974 `impl AccountStorageEntry`（accounts_count）；L540..569 `impl LoadedAccount<'_>`；L571..602 `impl ReadableAccount for LoadedAccount`；L199..224 `impl AccountFromStorage`；L433..506 `impl GenerateIndexTimings`；L335..380 `impl IndexGenerationAccumulator`；L390..395 `impl IndexGenerationSlotArena`；L4647..4660 `impl DuplicatePubkeysVisitedInfo`；L148..169 `impl`（AccountFromStorage 相关）；L280..284 `impl Default for AccountShrinkThreshold`；L508..512 / L514..518 `impl IsZeroLamport for AccountSharedData / for Account`
- accounts_db.rs 方法行（全部 in impl AccountsDb L755）：initialize_storages 887, has_accounts_update_notifier 910, collect_reclaims 927, clean_accounts_older_than_root 952, queue_shrink_candidates 981, queue_shrink_candidates_for_all_slots 1005, finish_startup 1011, max_clean_root 1064, get_oldest_non_ancient_slot 1080, collect_uncleaned_slots_up_to_slot 1105, remove_uncleaned_slots_up_to_slot_and_move_pubkeys 1118, construct_candidate_clean_keys 1157, sweep_slots_after_snapshot 1205, verify_index 1245, clean_accounts 1324 (body 267), handle_reclaims 1617, process_dead_slots 1634, verify_accounts_index_for_shrink 1661, get_unique_accounts_from_storage 1703, shrink_storage 1887 (body 92), mark_dirty_dead_stores 1985, get_store_for_shrink 2031, shrink_ancient_slots 2155 (body 12), shrink_candidate_slots 2169 (body 97), scan_accounts 2282, scan_cache_storage_fallback 2412, load 2467, do_load 2478, create_store 2554 (body 18), purge_slot 2584 (body 19), purge_slots_for_snapshot_minimizer 2703, mark_banks_removed 2801 (body 20), lt_hash_account 2824, add_account_to_lt_hash 2851, mark_bank_frozen 2877 (body 6), should_aggressively_flush_cache 2888 (body 5), flush_accounts_cache 2897 (body 101), flush_rooted_accounts_cache_with_clean 3005, flush_rooted_accounts_cache_without_clean 3022, flush_rooted_accounts_cache 3032, select_pubkeys_to_store 3077, do_flush_slot_cache 3116, flush_slot_cache 3218 (body 10), calculate_accounts_lt_hash_at_startup_from_index 3321, calculate_capitalization_at_startup_from_index 3402 (body 60), update_index_for_flush 3507, update_index_for_shrink 3545, should_not_shrink 3559, can_purge_zero_lamport_accounts 3564, is_shrinking_productive 3581 (body 18), remove_dead_accounts 3615, store_accounts_unfrozen 3721, store_accounts_for_squash 3771, store_accounts_for_shrink 3798, store_tombstones 3825, store_accounts_for_flush 3843, is_ancestor_zero_lamport 3940 (body 13), write_accounts_to_cache 3959, write_accounts_to_storage 4009, add_root 4139 (body 12), latest_full_snapshot_slot 4176, set_latest_full_snapshot_slot 4181, generate_index_for_storages 4204, generate_index_for_slot 4268, generate_index 4408, generate_index_from 4444, mark_obsolete_accounts_at_startup 4792, visit_duplicate_pubkeys_during_startup 4834, print_accounts_stats 4886, print_count_and_status 4906；`pub enum PopulateReadCache` L528
- accounts_file.rs：impl AccountsFile L68..436（方法行同 evidence §4）；`struct OpenFileForBulkRead` L476 + impl L481..486 `read_limit` L483；`struct StoredAccountsInfo` L490；`fn new_scan_accounts_reader` L498 (body 18)；tests L519：test_new_split_from_append_vec L523, test_open_append_vec_for_startup_converts_large_append_vec L573, test_open_append_vec_for_startup_keeps_small_append_vec L591
- account_storage.rs：`mod meta_entry_read` L27 / `mod stored_account_info` L28；`type AccountStorageMap` L30；`struct AccountStorage` L33；impl L42..301：get_account_storage_entry 61, get_account_accessor 84, no_shrink_in_progress 104, get_slot_storage_entry 110, all_storages 119, replace_storage_with_equivalent 131, get_slot_storage_entry_shrinking_in_progress_ok 144, all_slots 151, slots_less_than 161, is_empty_entry 176, initialize 186, remove 198, iter 208, insert 217, shrinking_in_progress 232, len 271, get_if 283；`struct AccountStorageIter` L304；`struct ShrinkInProgress` L332 + impl Drop L342..362 + impl L364..371 new_storage 365 / old_storage 368；`struct AccountStoragesOrderer` L378（with_small_to_large_ratio 388, with_random_order 410, entries_len 419, original_index 428, iter 432, par_iter 436, into_concurrent_consumer 440）；`struct AccountStoragesConcurrentConsumer` L466；`fn select_from_range_with_start_end_rates` L530；`struct LoadedAccountAccessor` L550 + impl L557..595 `get_account_shared_data_if` L558
- account_storage_entry.rs：`struct AccountStorageEntry` L25；impl L60..341：new 61, reopen_as_readonly 87, new_existing 100, num_alive_accounts 119, num_alive_bytes 126, num_stored_bytes 133, obsolete_accounts_for_snapshots 140, obsolete_accounts_read_lock 146, get_obsolete_bytes 153, batch_insert_tombstone_offsets 164, tombstone_offsets_read_lock 179, num_tombstones 184, has_only_tombstones 190, alive_bytes_exclude_zero_lamport_accounts 197, has_accounts 204, slot 208, id 212, flush 216, disable_remove_on_drop 222, add_accounts 226, remove_accounts 236, excluded_offsets 258, write_accounts 271, scan_accounts 286, scan_accounts_with 297, scan_accounts_without_data 319, path 338；第二个 impl L344..349 obsolete_accounts 346；tests L352：test_scan_accounts_excludes_obsolete_and_tombstones L363
- account_storage_reader.rs：`type StorageFileBufReader` L34/L36（cfg 两支）；`fn storage_file_buf_reader` L42；`fn open_storage_files` L78；`enum TombstonesFilter` L89；`struct AccountStorageReader` L103；impl L110..210：new 116, len_for_archive 164, write_to 169 (body 40)；tests L213：test_account_storage_reader_no_obsolete_accounts 242, test_archive_split_without_data_file 282, test_account_storage_reader_with_excluded_accounts 359, test_account_storage_reader_filter_by_slot 523, test_write_to 684
- append_vec.rs：`mod meta` L7；`type LogicalOffset` L78 / `FileOffset` L79；`enum AppendVecError` L85；`struct ValidSlice` L105；`struct AccountOffsets` L121；`enum ReadWriteState` L133 + impl L141..158 (new 142, append_guard 152)；`struct AppendVec` L165；`struct AppendVecStat` L200；impl Drop L210..229；impl AppendVec L231..1081：new 233, sanitize_len_and_size 275, flush 291, disable_remove_on_drop 304, reopen_as_readonly_file_io 309, len 329, is_empty 333, capacity 338, new_for_startup 347, new_from_file_info_unchecked 355, new_for_store_tool 373, get_slice 383, get_type 396, get_stored_account_without_data_callback 411, get_stored_account_callback 437, get_stored_account_meta_callback 461, get_stored_account_no_data_callback 529, get_account_shared_data_if 576, read_account_from_meta_entry 600, account_from_meta_entry 614, read_account_data 653, read_meta_entry_bytes 678, path 691, next_account_offset 701, scan_accounts_without_data 721, scan_accounts_with 756, scan_reader 779, scan_accounts_stored_meta 793, scan_accounts_stored_meta_with 806, scan_accounts_stored_meta_for_store_tool 860, calculate_stored_size 873, calculate_unaligned_stored_size_checked 879, get_account_data_lens 884, scan_pubkeys 927, scan_stored_accounts_no_data 935, append_accounts 989
- split_file/mod.rs：mods L1-6；`struct SplitFile` L75；impl Drop L89..131；impl SplitFile L133..668：new 138, open 160, reopen_as_readonly 191, meta_path 231, data_path 239, meta_file 247, data_file 255, meta_len 263, data_len 271, len 279, is_empty 283, disable_remove_on_drop 287, flush 294 (body 30), write_accounts 334, writer 355, get_account_without_data 378, get_account_with_data 396, get_account_shared_data_if 434, read_account_from_meta_entry 458, account_from_meta_entry 470, read_account_data 498, read_external_data 515, scan_accounts_without_data 535, scan_accounts_with_data 582, get_account_data_lens 655；自由 fn stored_account_from 671, stored_account_without_data_from 683, validate_meta_entry_stored_size 701, advance_reader_position_to 721, calculate_logical_stored_size 736；`struct SplitFileWriter` L741 + impl L752..856 (write_accounts 763, finish 839)；`enum InnerState` L860；`struct ReadOnlyState` L866；`struct WritableState` L872；`struct SplitFileStats` L884；tests L902：test_new 917, test_open_ok_data_file_none 925, test_open_ok_data_file_some 936, test_open_bad_uids 955, test_reopen_as_readonly 977
- obsolete_accounts.rs：`struct ObsoleteAccountItem` L4；`struct ObsoleteAccounts` L14；impl L18..64：mark_accounts_obsolete 20, filter_obsolete_accounts 39, obsolete_accounts_for_snapshots 52；tests L66：test_mark_accounts_obsolete 70, test_filter_obsolete_accounts 89, test_obsolete_accounts_for_snapshots 120
- ancestors.rs：`struct Ancestors` L8；impl Debug L13..17；impl From<Vec<Slot>> L21..30；impl From<Vec<(Slot,BankId)>> L32..41；impl L43..95：keys 44, iter_slots 48, iter_bank_ids 52, remove_max_slot 57, contains_key 61, bank_id 67, len 74, is_empty 78, min_slot 82, max_slot 86, is_ancestor 92；DCU impl L98..108 insert 100；tests L111：test_bank_identity_lookup 115, test_ancestors_permutations 125, compare_ancestors 172, test_ancestors_smaller 189, test_ancestors_iter_matches_keys 242
- bank_id.rs：`struct BankId` L7；impl L9..16 new 13；`impl solana_nohash_hasher::IsEnabled for BankId` L19；impl From<BankId> for u64 L21..25；`struct BankIdGenerator` L30 + impl L32..36 next 33
- pubkey_bins.rs：`type ReadBytesType` L7；`struct PubkeyBinCalculator` L49；impl L58..102 bin_from_pubkey 61 / read_bytes 75；impl fmt::Debug L104..114；`struct PubkeyBinCalculatorBuilder` L118 + impl L120..175 with_bins 131 / with_bins_and_offset 152；tests L178：test_bin_from_pubkey_is_deterministic 183, test_builders_produces_unique_instances 207, test_builders_with_same_offset_produce_identical_instances 226, test_all_valid_bins 244, test_all_valid_offsets 257, test_num_bins_not_power_of_two_should_panic 271, test_num_bins_too_large_should_panic 279, test_bad_offset_should_panic 287, test_not_enough_read_from_pubkey_should_panic 297
- accounts_cache.rs：`struct MaxFlushedRoot` L23 + impl L25..37 (get 27, fetch_max 34)；`struct SlotCache` L40；impl Drop L57..65；impl SlotCache L67..163：len 68, report_slot_store_metrics 72, insert 102 (body 34), get_cloned 138, slot 147, mark_slot_frozen 151, is_frozen 155, total_bytes 159；impl Deref L165..170；`struct CachedAccount` L173 + impl L178..182 pubkey 179；`struct AccountsCacheIndex` L189 + impl L196..238 (insert 198, remove 214, max_bank_id_for_pubkey 235)；`struct AccountsCache` L241；impl L256..477：new_inner 257, size 271, report_size 274, store 293, load 323, remove_bank 331, load_latest 349, bank_cache 396, add_root 403, num_unflushed_roots 414, unflushed_root_bank_id 419, contains_unflushed_bank 428, roots_to_flush 435, contains 447, contains_pubkey 451, cached_pubkeys 458, num_slots 466, fetch_max_flush_root 470, set_max_flush_root 474；tests L480：test_remove_slots_le 500, test_slot_cache_len_tracks_unique_accounts 518, test_max_flushed_root_fetch_max 551, test_cache_index_insert_and_max_bank_id 574, test_cache_index_remove_decrements_count 595, test_remove_bank_cleans_up_index 651, test_load_latest_slot_priority 709, test_load_latest_ignores_non_ancestor_non_root_slot 747, test_visibility_after_flush 765, test_roots_to_flush_with_max_root 787, test_roots_to_flush_none_takes_all 811, test_remove_bank_drops_unflushed_root 834
- accounts_index.rs：mods L1-6；types L70-74；`struct InsertNewIfMissingIntoPrimaryIndexInfo` L78；`enum ScanFilter` L89；`enum UpsertReclaim` L114；traits L121/L123；`enum IndexLimit` L130；`struct IndexLimitThreshold` L139；`struct AccountsIndexConfig` L149 + impl Default L159..170；`fn default_num_flush_threads` L172；`struct AccountsIndex` L179；impl L187..777：default_for_tests 188, new 192, allocate_accounts_index 204, iter 225, is_disk_index_enabled 230, should_write_through 235, get_and_then 242, if_newest_and_then 251, get_with_and_then 270, get_account_info_with_and_then 288, contains 302, contains_with 308, handle_dead_keys 314, scan_accounts 322, purge_exact 358, latest_slot 382, stats 418, num_accounts 423, get_startup_stats 428, set_startup 432, scan 446, get_bin 509, bins 513, write_through_pubkeys 520, insert_new_if_missing_into_primary_index 535, insert_new_if_missing_into_in_mem_index 591, populate_and_retrieve_duplicate_keys_from_startup 629, upsert 649, replace 677, delete 684, slot_list_len 691, purge_older_root_entries 706, clean_rooted_entries 737, clean_rooted_entries_by_bin 764；`enum Startup` L782；tests L791（test_get_empty 800, test_insert_no_ancestors 815, test_insert_duplicates 843, test_insert_new_with_lock_no_ancestors 859, test_clean_rooted_entries_by_bin_empty 920 …）
- accounts_index/account_map_entry.rs：`struct AccountMapEntry` L21；impl L33..105（new 34, empty_for_tests 42, dirty 49, mark_dirty 53, clear_dirty 58, age 65, set_age 69, try_exchange_age 74, slot_list_lock_read_len 86, slot_list_read_lock 94, slot_list_write_lock 102）；`struct SlotListReadGuard` L109（impl L111..117 Deref；impl L119..137 locked_item 121, locked_items 126, clone_list 131）；`struct LockedSlotListItem` L143（slot 146, info 150）；`struct SlotListWriteGuard` L157（push 161, retain_and_count 168, clear 177, assign 182, clone_list 187；Deref L195..201；DerefMut L203..207）；`struct AccountMapEntryMeta` L212 + impl L219..237（new_dirty 220, new_clean 229）；`enum PreAllocatedAccountMapEntry` L240
- accounts_index/accounts_index_storage.rs：`struct AccountsIndexStorage` L19；impl Debug L26..30；`struct BgThreads` L33；impl Drop L39..49；impl BgThreads L51..99 new L52；impl L101..129（set_startup 105, new 111）
- accounts_index/bucket_map_holder.rs：`type Age` L24 / `AtomicAge` L25；`struct BucketMapHolder` L54；impl Debug L104..108；impl L111..524：is_disk_index_enabled 113, should_write_through 118, should_evict_based_on_count 124, should_evict_based_on_free_entries 134, max_evictions_for_threshold 148, increment_age 161, future_age_to_flush 181, has_age_interval_elapsed 190, get_startup 196, set_startup 203, wait_for_idle 211, current_age 229, bucket_flushed_at_current_age 233, all_buckets_flushed_at_current_age 243, all_buckets_flushed_at_current_age_internal 248, count_buckets_flushed 252, maybe_advance_age 257, maybe_advance_age_internal 262, new 272 (body 100), calculate_target_entries_per_bin 374, next_bucket_to_flush 389, age_interval_ms 398, throttling_wait_ms_internal 403, throttling_wait_ms 431, should_thread_sleep 439, background 452；`struct ThresholdEntriesPerBin` L528；tests L539：test_next_bucket_to_flush 549, test_ages 571, test_age_increment 590, test_throttle 610, test_disk_index_enabled 638, test_should_evict_based_on_count_with_threshold_limit 650, test_should_evict_based_on_count_in_mem_only 682, test_should_evict_based_on_free_entries_with_threshold_limit 697 …
- accounts_index/in_mem_accounts_index.rs：`struct StartupStats` L30；`type BinMap` L34 / `BinEntry` L35；`struct InMemAccountsIndex` L43；impl Debug L75..79；`enum InsertNewEntryResults` L83；`enum ExistedLocation` L93；`struct StartupInfoDuplicates` L99；`struct StartupInfo` L113；impl L120..1440：new 121, get_should_age 175, set_has_aged 181, last_age_flushed 186, keys 191, load_from_disk 208, load_account_entry_from_disk 229, get_only_in_mem 238, set_age_to_future 277, get_internal_inner 283, remove_if_slot_list_empty_value 326, delete_disk_key 335, remove_if_slot_list_empty_entry 343, delete 384, remove_if_slot_list_empty 414, slot_list_mut 435, write_to_disk 464, write_through 493, try_write_through 511, clean_slot_list_on_startup 532, upsert 562, replace 588, get_or_create_index_entry_for_pubkey 622, update_entry_stats 708, lock_and_update_slot_list 726, update_slot_list 756, disk_to_cache_entry 812, startup_insert_only 824, startup_update_duplicates_from_in_memory_only 840, insert_new_entry_if_missing_with_lock 857, flush 961, size_of_uninitialized 968, size_of_single_entry 973, should_evict_based_on_age 977, gather_possible_evict_candidates 986, evict_scan 1015, write_startup_info 1040, populate_and_retrieve_duplicate_keys_from_startup 1135, startup_take_duplicates_from_in_memory_only 1200, exceeds_thresholds 1217, flush_internal 1251, reallocate_to_clear_tombstones 1326, evict_from_cache 1360, stats 1412, update_stat 1416, update_time_stat 1422, len_and_cap_for_startup 1431, len 1437；`struct ReservoirState` L1444
- accounts_index/iter.rs：`struct AccountsIndexPubkeyIterator` L11（new L19；impl Iterator L28..；next L32）；tests L44：test_visits_all_bins 53, test_exhausted 62, test_some_empty_bins 87, test_no_empty_bins 130
- accounts.rs：`struct TransactionAccountLocksIterator` L34（new 39, accounts_with_is_writable 43）；`struct Accounts` L56；`enum AccountAddressFilter` L65；impl Accounts L70..367：new 71, load_lookup_table_addresses 80, load_lookup_table_addresses_into 98, load_with_filter 156, load_do_not_populate_read_cache 168, load 181, scan_slot 197, load_by_program_slot 232, load_while_filtering 246, load_by_program 259, scan_all 275, lock_accounts 291, unlock_accounts 316, store_accounts 335；tests L370（test_load_lookup_table_addresses_account_not_found 428, …_invalid_account_owner 451, …_invalid_account_data 479, test_load_lookup_table_addresses 507, test_load_by_program_slot 551, test_lock_accounts_with_duplicates 576, test_lock_accounts_with_too_many_accounts 597, test_accounts_locks 656, test_accounts_locks_multithreaded 770, test_demote_program_write_locks 854, test_accounts_locks_with_results 926, test_accounts_locks_intrabatch_conflicts 1016, huge_clean 1091）；DCU impl L911..923（store_for_tests 912, add_root_and_flush_write_cache 919）
- accounts_db/accounts_db_config.rs：`struct AccountsDbConfig` L17（body 28；含 accounts_file_provider L42、write_cache_limit_bytes、use_direct_io、ancient_append_vec_offset、max_ancient_storages、accounts_index 等；两个内置 config ACCOUNTS_DB_CONFIG_FOR_TESTING / ACCOUNTS_DB_CONFIG_FOR_BENCHMARKS 均 accounts_file_provider = Split L63 / L83）
- accounts_db/stats.rs：AccountsStats L12, StoreAccountsUnfrozenStats L24 (report 45), StoreAccountsForShrinkStats L98 (accumulate 105), StoreAccountsForSquashStats L114 (accumulate 120), StoreAccountsForFlushStats L129, PurgeStats L140 (report 156), FlushStats L226 (accumulate_store_accounts_for_flush 246, accumulate 261), CleanAccountsStats L282 (report 295), ShrinkAncientStats L301, ShrinkStatsSub L319, SquashStatsSub L328 (accumulate 335), ShrinkStats L344 (accumulate_sub_stats 374, accumulate_store_accounts_for_shrink_stats 393, report 405), ObsoleteAccountsStats L725 (impl Sum L730), WriteAccountsToCacheStats L747, LoadAccountsStats L757 (report 764)
- accounts_db/geyser_plugin_utils.rs：impl AccountsDb L9..36：notify_bank_creation 10, notify_account_at_accounts_update 16；tests L39（set_geyser_plugin_notifier 59, GeyserTestPlugin 65, impl AccountsUpdateNotifierInterface L71..114, test_notify_account_restore_from_snapshot 117, test_notify_bank_creation 191, test_notify_account_at_accounts_update 209, test_notify_closed_account 304）
- ancient_append_vecs.rs：`struct PackedAncientStorageTuning` L34；`struct SlotInfo` L46；`struct AncientSlotInfos` L62；impl L75..249（add 77, filter_ancient_slots 114, sort_shrink_indexes_by_bytes_saved 126, choose_storages_to_shrink 149, truncate_to_max_storages 167, filter_by_smallest_capacity 222）；`struct WriteAncientAccounts` L254；**impl AccountsDb L261..629**：combine_ancient_slots_packed 267, combine_ancient_slots_packed_internal 293, collect_sort_filter_ancient_slots 361, write_ancient_accounts 382, calc_ancient_slot_info 420, write_packed_storages 466, get_unique_accounts_from_storage_for_combining_ancient_slots 504, finish_combine_ancient_slots_packed_internal 523, calc_accounts_to_combine 578, write_one_packed_storage 608；`struct AccountsToCombine` L633；`struct PackedAncientStorage` L643（pack 653）；`fn get_ancient_append_vec_capacity` L740；tests L762（test_write_packed_storages_empty 1041, test_write_packed_storages_too_few_slots 1054, test_pack_ancient_storages_one_account_per_storage 1071, test_pack_ancient_storages_one_partial 1112, test_pack_ancient_storages_varying 1233, test_finish_combine_ancient_slots_packed_internal 1378, test_get_unique_accounts_from_storage_for_combining_ancient_slots 1451, test_calc_ancient_slot_info_one_alive_only 1523, …_one_dead 1574, …_several 1611, …_one_alive_one_dead 1660, test_filter_by_smallest_capacity_empty 1763 …）
- read_only_accounts_cache.rs：`type ReadOnlyCacheKey` L33；`struct ReadOnlyAccountCacheEntry` L41；`struct ReadOnlyCacheStats` L53；`struct AtomicReadOnlyCacheStats` L64；`struct EvictorControl` L78；`struct ReadOnlyAccountsCache` L85；impl L107..452：new 109, load 164, account_size 194, store 199, store_with_timestamp 204, remove_assume_not_present 235, remove 244, do_remove 250, cache_len 264, data_size 268, get_and_reset_stats 272, spawn_evictor 293, evict 359, timestamp 421, evict_in_foreground 430；impl Drop L454..467；impl ReadOnlyAccountCacheEntry L469..477 new 470；`fn update_stat` L481；tests L488：test_accountsdb_sizeof 514, test_read_only_accounts_cache_random 523, test_evict_in_background 592, test_cache_len_sequential_add_remove 636, test_update_stat 685（注意：与旧记录行号有偏移，以本条为准）
- account_storage/meta_entry_read.rs：`struct MetaEntryBuffer` L19（new 22, bytes_mut 32）；`enum AccountFromMetaEntry` L46；impl L62..75 passes_load_filter 63；`struct AccountMetaOwned` L78；impl L85..96 into_account_shared_data 87
- account_storage/stored_account_info.rs：`struct StoredAccountInfo` L10（pubkey 20；impl L25..47 new_from 31；IsZeroLamport L49..53；ReadableAccount L55..71）；`struct StoredAccountInfoWithoutData` L77（pubkey 87；impl L92..110 new_from 98；IsZeroLamport L112..116）
- active_stats.rs：`struct ActiveStats` L6；`enum ActiveStatItem` L17；`struct ActiveStatGuard` L28；impl Drop L33..39；impl ActiveStats L41..86：activate 44, update_and_log 54
- utils.rs：create_all_accounts_run_dirs L21, create_accounts_run_dir L26, move_and_async_delete_path_contents L34, move_and_async_delete_path L47, create_and_canonicalize_directories L108, create_and_canonicalize_directory L118, create_account_shared_data L125, validate_account_paths_for_direct_io L139；tests L177：test_create_all_accounts_run_dirs 181（ACCOUNTS_RUN_DIR="run" L13 / ACCOUNTS_SNAPSHOT_DIR="snapshot" L14）
- accounts_update_notifier_interface.rs：`trait AccountsUpdateNotifierInterface` L10（account_notifications_enabled 14, notify_bank_creation 19, snapshot_notifications_enabled 22, notify_account_update 25, notify_account_restore_from_snapshot 37, notify_end_of_restore_from_snapshot 45）；`type AccountsUpdateNotifier` L48；`struct AccountForGeyser` L52 + impl ReadableAccount L60..77
- stake_rewards.rs：`struct StakeRewardInfo` L15；`struct StakeReward` L23；impl L30..34 get_stake_reward 31；impl IsZeroLamport L36..40；impl StorableAccounts for &[StakeReward] L43..79（account 44, account_for_geyser 52, is_zero_lamport 60, data_len 63, pubkey 66, slot 69, target_slot 73, len 76）；DCU impl StakeReward L99..149（new_random 100, credit 144）；create_stake_account L152
- partitioned_rewards.rs：`struct PartitionedEpochRewardsConfig` L14；impl Default L30..36；impl L38..46 new_for_test 41；`pub const MAX_PARTITIONED_REWARDS_PER_BLOCK: u64 = 4096` L10；`pub const DEFAULT_PARTITIONED_EPOCH_REWARDS_CONFIG` L25
- runtime/src/accounts_background_service.rs：mods pending_snapshot_packages L5 / stats L6；type aliases L51-54；`struct PrunedBankQueueLenReporter` L62（report 67）；`struct SendDroppedBankCallback` L83 + impl DropCallback L87..98（callback 88, clone_box 95）；`struct SnapshotRequest` L112；`enum SnapshotRequestKind` L134；`struct SnapshotRequestHandler` L140 + impl L146..345（handle_snapshot_requests 148, get_next_snapshot_request 183, handle_snapshot_request 232, peek_next_snapshot_request_slot 329）；`struct PrunedBanksRequestHandler` L348 + impl L352..407（handle_request 354 → accounts_db.purge_slot L377 起, remove_dead_slots 386）；`struct AbsRequestHandlers` L409 + impl L414..424；`struct AccountsBackgroundService` L426 + impl L431..638（new 432 → finish_startup L456, setup_bank_drop_callback 611, join 630, status 635）；`struct AbsStatus` L642 + impl L649..667（is_running 651, stop 656, new_for_tests 661）；enable_bank_drop_callback 调用点 L1034

## 29. 测试目录与用例名（实测，只列名与行号；未运行）

- 参数化机制：`accounts-db/src/accounts_db/tests.rs`（44 行）`mod append_vec; mod split_file;` + `pub use append_vec::DEFAULT_ACCOUNTS_DB_CONFIG as ACCOUNTS_DB_CONFIG_APPEND_VEC / split_file::... as ACCOUNTS_DB_CONFIG_SPLIT_FILE`；`tests/append_vec.rs` 与 `tests/split_file.rs` 各 14-16 行，仅定义 `DEFAULT_ACCOUNTS_DB_CONFIG`（provider=AppendVec / Split）并以 `#[path = "impl.rs"] mod r#impl;` 引入同一实现 ⇒ **同一套 150 个测试在两种存储格式下各跑一遍**（`grep -c` 计 impl.rs 内 `fn test_` = 150）
- impl.rs 关键用例（行号为 impl.rs 内）：test_generate_index_duplicates_within_slot 104, test_generate_index_with_direct_io 130, test_generate_index_from_unexpected_number_of_storages 195, test_generate_index_with_load_limit 201, test_generate_index_for_single_ref_zero_lamport_slot 225, test_generate_index_collects_pubkeys_by_owner 264, test_accountsdb_count_stores 454, test_accounts_unsquashed 495, test_flush_slots_with_reclaim_old_slots 520, test_flush_defers_write_through_until_all_cached_slots_drop 572, test_flush_does_not_write_through_when_write_through_disabled 633, test_purge_unrooted_slot_writes_through_surviving_entry 661, test_purge_slot_keeps_other_bank_at_same_slot 755, test_clean_zero_lamport_and_dead_slot 1046, test_clean_dead_slot_removes_reclaimed_pubkey_entries 1083, test_clean_marks_reclaims_obsolete_at_new_slot 1115, test_clean_reclaim_tombstones_zero_lamport_single_ref 1163, test_shrink_does_not_resurrect_dead_account 1209, test_reclaiming_last_live_account_purges_tombstone_only_storage 1267, test_shrink_carries_or_purges_flush_tombstone 1315, test_clean_converts_zero_lamport_single_ref_account_to_tombstone_after_shrink 1393, test_shrink_collect_carries_forward_existing_tombstones 1483, test_fully_tombstoned_storage_reclaim 1545, test_alive_bytes_after_shrink 1607, test_alive_bytes_after_shrink_with_zero_lamport_single_ref_accounts 1688, test_clean_multiple_zero_lamport_slots 1749, test_clean_zero_lamport_and_old_roots 1805, test_clean_old_with_both_normal_and_zero_lamport_accounts 1842, test_clean_max_slot_zero_lamport_account 1881, test_accounts_db_purge_keep_live 1919, test_accounts_db_purge1 1988, test_cleanup_key_not_removed 2073, test_store_large_account 2107, test_hash_stored_account 2122, test_full_clean_refcount_no_first 2427, test_full_clean_refcount_first 2434, test_verify_index_small_dataset_detects_mismatch 2441, test_shrink_candidate_slots 2461, test_shrink_candidate_slots_with_dead_ancient_account 2519, test_select_candidates_by_total_usage_3_way_split_condition 2607, …_2_way_split_condition 2681, …_all_clean 2752, …_with_tombstones 2809, test_store_overhead 2943, test_store_clean_after_shrink 2955, test_clean_does_not_tombstone_zero_lamport_above_clean_root 3048, test_flush_purged_zero_lamport_account 3087, test_clean_removes_tombstone_from_index_and_storage 3124, test_store_load_cached 3149, test_store_flush_load_cached 3179, test_flush_accounts_cache 3206, test_flush_accounts_cache_if_needed 3254, test_read_only_accounts_cache_not_populated_from_older_ancestors 3323, test_flush_stores_large_accounts_in_read_cache 3441, test_load_with_read_only_accounts_cache 3506, test_load_filter_with_open_accounts 3601, test_load_filter_with_closed_accounts 3664, test_select_pubkeys_to_store 3733, test_flush_cache_clean 3770, test_flush_cache_dont_clean_zero_lamport_account 3802, test_flush_cache_without_clean_populates_uncleaned_pubkeys 3869, test_scan_flush_accounts_cache_then_clean_drop 3942, test_accounts_db_cache_clean_dead_slots 4253, test_accounts_db_cache_clean 4315, test_accounts_db_cache_clean_max_root 4457, …_with_scan 4463, …_with_cache_limit_hit 4478, …_with_cache_limit_hit_and_scan 4490, test_flush_rooted_accounts_cache_with_clean 4546, test_flush_rooted_accounts_cache_without_clean 4551, test_load_account_and_cache_flush_race 4867, test_load_during_batched_flush_returns_latest 4922, test_load_account_and_shrink_race 4978, test_calculate_storage_count_and_alive_bytes_obsolete_account 5292, test_mark_dirty_dead_stores_empty 5467, …_no_shrink_in_progress 5475, test_mark_dirty_dead_stores 5494, test_sweep_get_oldest_non_ancient_slot_max 5511, test_sweep_get_oldest_non_ancient_slot 5544, …2 5585, test_get_sorted_potential_ancient_slots 5632, …_bounded_by_max_cleaned_root 5694, test_shrink_collect_with_obsolete_accounts 5985, test_combine_ancient_slots_empty 6077, test_combine_ancient_slots_simple 6084, test_mark_obsolete_accounts_at_startup_none 6160, …_purge_slot 6176, …_multiple_bins 6214, test_do_load_returns_cache_value_for_cache_only_pubkey 6576, test_load_does_not_return_data_from_non_ancestor_root 6609, test_create_store_size_limit (test_case) 6638, test_lt_hash_account_matches_streamed_input 6657
- accounts-db/tests/ 顶层集成测试只剩 read_only_accounts_cache.rs（旧 tests/accounts_db.rs 已删除）

## 30. runtime 侧调用点（实测 grep）

- runtime/src/bank.rs:1401 clone parent accounts_db；2124 `accounts_db.notify_bank_creation`；3347 `accounts_db.add_root(*bank_id)`；4194 `accounts.unlock_accounts`；4198 `accounts_db.mark_banks_removed(slots)`；4616 `accounts.store_accounts(...)`；5305 `accounts.load(ancestors, pubkey)`；5565/5590 `accounts_db.calculate_accounts_lt_hash_at_startup_from_index(&self.ancestors)`；5606 `accounts_db.get_storages(requested_slots)`；5744 `skip_initial_hash_calc`；6069 `print_accounts_stats`
- LoadHint / `Accounts::load_with_fixed_root` / `store_accounts_seq` 在当前代码中不存在（grep 无命中，accounts-db 与 runtime 均无）；扫描 pin 由 `accounts-db/src/accounts_scan.rs` 的 `pub(crate) struct ScanGuard<'a>` L72 + `impl ScanGuard` L80（try_new）+ `impl Drop` L254 承担；load 的 read-cache 开关是 `pub enum PopulateReadCache` L528（accounts_db.rs）
- runtime/src/snapshot_bank_utils.rs、runtime/src/snapshot_minimizer.rs:361 是 snapshot/minimizer 侧的 accounts_db 入口（本篇只写边界，细节归 24 篇）

## 31. 旧篇 verify 基线（改写前）

`python3 docs/sourceReader/.progress/sr_tools.py verify 20-AccountsDB账户存储.md`（旧稿 913 行）：X=0, D=3（rolling_bit_field.rs @317；accounts-db/tests/accounts_db.rs @474；另有一处 D 计数为 3），S=0, C=0, F=0, N=53, M=9, DOC=14。N 桶集中在 L7（源码范围行的裸名）与 L147-165、768、772、815、892。
=== accounts-db/src/accounts_index/account_map_entry.rs (     305 lines)
L21  struct AccountMapEntry  body<=7
L33..105  impl
L34  fn new (in impl)  body<=5
L42  fn empty_for_tests (in impl)  body<=5
L49  fn dirty (in impl)  body<=2
L53  fn mark_dirty (in impl)  body<=2
L58  fn clear_dirty (in impl)  body<=5
L65  fn age (in impl)  body<=2
L69  fn set_age (in impl)  body<=2
L74  fn try_exchange_age (in impl)  body<=7
L86  fn slot_list_lock_read_len (in impl)  body<=2
L94  fn slot_list_read_lock (in impl)  body<=2
L102  fn slot_list_write_lock (in impl)  body<=2
L109  struct SlotListReadGuard  body<=0
L111..117  impl
L112  type Target (in impl)  body<=194
L114  fn deref (in impl)  body<=2
L119..137  impl
L121  fn locked_item (in impl)  body<=2
L126  fn locked_items (in impl)  body<=2
L131  fn clone_list (in impl)  body<=0
L143  struct LockedSlotListItem  body<=0
L145..153  impl
L146  fn slot (in impl)  body<=2
L150  fn info (in impl)  body<=2
L157  struct SlotListWriteGuard  body<=0
L159..193  impl
L161  fn push (in impl)  body<=2
L168  fn retain_and_count (in impl)  body<=0
L177  fn clear (in impl)  body<=2
L182  fn assign (in impl)  body<=2
L187  fn clone_list (in impl)  body<=0
L195..201  impl
L196  type Target (in impl)  body<=110
L198  fn deref (in impl)  body<=2
L203..207  impl
L204  fn deref_mut (in impl)  body<=2
L212  struct AccountMapEntryMeta  body<=5
L219..237  impl AccountMapEntryMeta {
L220  fn new_dirty (in impl AccountMapEntryMeta {)  body<=0
L229  fn new_clean (in impl AccountMapEntryMeta {)  body<=0
L240  enum PreAllocatedAccountMapEntry  body<=3
L245..254  impl
L246  fn is_zero_lamport (in impl)  body<=7
L256..263  impl
L257  fn from (in impl)  body<=5
L265..305  impl
L271  fn new (in impl)  body<=0
L284  fn allocate (in impl)  body<=0
L296  fn into_account_map_entry (in impl)  body<=0
=== accounts-db/src/accounts_index/accounts_index_storage.rs (     129 lines)
L19  struct AccountsIndexStorage  body<=5
L26..30  impl
L27  fn fmt (in impl)  body<=2
L33  struct BgThreads  body<=4
L39..49  impl Drop for BgThreads {
L40  fn drop (in impl Drop for BgThreads {)  body<=8
L51..99  impl BgThreads {
L52  fn new (in impl BgThreads {)  body<=0
L101..129  impl
L105  fn set_startup (in impl)  body<=3
L111  fn new (in impl)  body<=17
=== accounts-db/src/accounts_index/bucket_map_holder.rs (     816 lines)
L24  type Age  body<=793
L25  type AtomicAge  body<=792
L54  struct BucketMapHolder  body<=48
L104..108  impl
L105  fn fmt (in impl)  body<=2
L111..524  impl
L113  fn is_disk_index_enabled (in impl)  body<=2
L118  fn should_write_through (in impl)  body<=2
L124  fn should_evict_based_on_count (in impl)  body<=5
L134  fn should_evict_based_on_free_entries (in impl)  body<=10
L148  fn max_evictions_for_threshold (in impl)  body<=11
L161  fn increment_age (in impl)  body<=18
L181  fn future_age_to_flush (in impl)  body<=7
L190  fn has_age_interval_elapsed (in impl)  body<=3
L196  fn get_startup (in impl)  body<=2
L203  fn set_startup (in impl)  body<=5
L211  fn wait_for_idle (in impl)  body<=16
L229  fn current_age (in impl)  body<=2
L233  fn bucket_flushed_at_current_age (in impl)  body<=7
L243  fn all_buckets_flushed_at_current_age (in impl)  body<=2
L248  fn all_buckets_flushed_at_current_age_internal (in impl)  body<=2
L252  fn count_buckets_flushed (in impl)  body<=2
L257  fn maybe_advance_age (in impl)  body<=2
L262  fn maybe_advance_age_internal (in impl)  body<=8
L272  fn new (in impl)  body<=100
L374  fn calculate_target_entries_per_bin (in impl)  body<=11
L389  fn next_bucket_to_flush (in impl)  body<=5
L398  fn age_interval_ms (in impl)  body<=2
L403  fn throttling_wait_ms_internal (in impl)  body<=0
L431  fn throttling_wait_ms (in impl)  body<=5
L439  fn should_thread_sleep (in impl)  body<=10
L452  fn background (in impl)  body<=0
L528  struct ThresholdEntriesPerBin  body<=8
L539  mod tests  body<=277
L549  fn test_next_bucket_to_flush  body<=19
L571  fn test_ages  body<=16
L590  fn test_age_increment  body<=17
L610  fn test_throttle  body<=25
L638  fn test_disk_index_enabled  body<=8
L650  fn test_should_evict_based_on_count_with_threshold_limit  body<=28
L682  fn test_should_evict_based_on_count_in_mem_only  body<=11
L697  fn test_should_evict_based_on_free_entries_with_threshold_limit  body<=28
L729  fn test_should_evict_based_on_free_entries_in_mem_only  body<=11
L746  fn test_max_evictions_threshold  body<=22
L771  fn test_age_time  body<=29
L803  fn test_age_broad  body<=12
=== accounts-db/src/accounts_index/in_mem_accounts_index.rs (    2814 lines)
L30  struct StartupStats  body<=2
L34  type BinMap  body<=2781
L35  type BinEntry  body<=2780
L43  struct InMemAccountsIndex  body<=30
L75..79  impl
L76  fn fmt (in impl)  body<=2
L83  enum InsertNewEntryResults  body<=6
L93  enum ExistedLocation  body<=3
L99  struct StartupInfoDuplicates  body<=11
L113  struct StartupInfo  body<=5
L120..1440  impl
L121  fn new (in impl)  body<=0
L175  fn get_should_age (in impl)  body<=3
L181  fn set_has_aged (in impl)  body<=3
L186  fn last_age_flushed (in impl)  body<=2
L191  fn keys (in impl)  body<=15
L208  fn load_from_disk (in impl)  body<=16
L229  fn load_account_entry_from_disk (in impl)  body<=5
L238  fn get_only_in_mem (in impl)  body<=0
L277  fn set_age_to_future (in impl)  body<=2
L283  fn get_internal_inner (in impl)  body<=0
L326  fn remove_if_slot_list_empty_value (in impl)  body<=7
L335  fn delete_disk_key (in impl)  body<=4
L343  fn remove_if_slot_list_empty_entry (in impl)  body<=37
L384  fn delete (in impl)  body<=26
L414  fn remove_if_slot_list_empty (in impl)  body<=14
L435  fn slot_list_mut (in impl)  body<=0
L464  fn write_to_disk (in impl)  body<=0
L493  fn write_through (in impl)  body<=14
L511  fn try_write_through (in impl)  body<=17
L532  fn clean_slot_list_on_startup (in impl)  body<=0
L562  fn upsert (in impl)  body<=0
L588  fn replace (in impl)  body<=29
L622  fn get_or_create_index_entry_for_pubkey (in impl)  body<=0
L708  fn update_entry_stats (in impl)  body<=9
L726  fn lock_and_update_slot_list (in impl)  body<=0
L756  fn update_slot_list (in impl)  body<=0
L812  fn disk_to_cache_entry (in impl)  body<=8
L824  fn startup_insert_only (in impl)  body<=0
L840  fn startup_update_duplicates_from_in_memory_only (in impl)  body<=0
L857  fn insert_new_entry_if_missing_with_lock (in impl)  body<=0
L961  fn flush (in impl)  body<=4
L968  fn size_of_uninitialized (in impl)  body<=2
L973  fn size_of_single_entry (in impl)  body<=2
L977  fn should_evict_based_on_age (in impl)  body<=0
L986  fn gather_possible_evict_candidates (in impl)  body<=0
L1015  fn evict_scan (in impl)  body<=0
L1040  fn write_startup_info (in impl)  body<=89
L1135  fn populate_and_retrieve_duplicate_keys_from_startup (in impl)  body<=63
L1200  fn startup_take_duplicates_from_in_memory_only (in impl)  body<=3
L1217  fn exceeds_thresholds (in impl)  body<=31
L1251  fn flush_internal (in impl)  body<=66
L1326  fn reallocate_to_clear_tombstones (in impl)  body<=31
L1360  fn evict_from_cache (in impl)  body<=50
L1412  fn stats (in impl)  body<=2
L1416  fn update_stat (in impl)  body<=4
L1422  fn update_time_stat (in impl)  body<=4
L1431  fn len_and_cap_for_startup (in impl)  body<=3
L1437  fn len (in impl)  body<=2
L1444  struct ReservoirState  body<=4
L1450..1464  impl ReservoirState {
L1452  fn select (in impl ReservoirState {)  body<=11
L1473  struct FlushGuard  body<=2
L1477..1487  impl
L1481  fn lock (in impl)  body<=5
L1489..1493  impl Drop for FlushGuard {
L1490  fn drop (in impl Drop for FlushGuard {)  body<=2
L1499  struct CandidatesToEvict  body<=0
L1502  mod tests  body<=1312
L1515  fn new_for_test  body<=8
L1525  fn new_disk_buckets_for_test  body<=10
L1541  fn new_should_write_through_for_test  body<=0
L1568  fn test_get_or_create_index_entry_for_pubkey_insert_new  body<=27
L1598  fn test_get_or_create_index_entry_for_pubkey_existing_in_mem  body<=23
L1624  fn test_get_or_create_index_entry_for_pubkey_existing_on_disk  body<=43
L1677  fn flush_age_mixed_entries  body<=0
L1773  fn test_flush_internal_evicts_in_should_write_through_mode  body<=14
L1794  fn test_evict_from_cache_skips_multi_slot_entry  body<=33
L1833  fn test_get_or_create_index_entry_for_pubkey_empty_slot_list_assertion  body<=7
L1843  fn test_gather_possible_evict_candidates_with_max_evictions  body<=43
L1889  fn test_gather_possible_evict_candidates_skips_dirty  body<=35
L1927  fn test_age  body<=19
L1949  fn test_update_slot_list_other_reclaim_old_slots  body<=172
L2126  fn test_update_slot_list_new_slot_duplicate_panic  body<=20
L2149  fn test_flush_guard  body<=21
L2173  fn test_remove_if_slot_list_empty_entry  body<=45
L2223  fn test_delete_in_mem_entry  body<=20
L2248  fn test_delete_missing_pubkey  body<=9
L2263  fn test_delete_disk_only_entry  body<=26
L2292  fn test_lock_and_update_slot_list  body<=34
L2332  fn test_new_with_num_initial_accounts  body<=21
L2358  fn test_new_with_num_initial_accounts_clamped_to_threshold  body<=26
L2389  fn test_write_startup_info  body<=71
L2465  fn test_slot_list_mut_write_through  body<=22
L2491  fn test_try_write_through_clears_dirty  body<=27
L2525  fn test_try_write_through_skips_multi_slot_entry  body<=51
L2581  fn test_inline_eviction_when_bin_exceeds_threshold  body<=83
L2670  fn test_exceeds_thresholds_below_hwm_gate  body<=30
L2706  fn test_exceeds_thresholds_below_thresholds  body<=17
L2728  fn test_exceeds_thresholds_high_count  body<=15
L2749  fn test_reallocate_to_clear_tombstones_preserves_entries  body<=64
=== accounts-db/src/accounts_index/iter.rs (     168 lines)
L11  struct AccountsIndexPubkeyIterator  body<=3
L16..16  impl
L19  fn new  body<=5
L28..28  impl
L31  type Item  body<=138
L32  fn next  body<=8
L44  mod tests  body<=124
L53  fn test_visits_all_bins  body<=5
L62  fn test_exhausted  body<=21
L87  fn test_some_empty_bins  body<=39
L130  fn test_no_empty_bins  body<=37
=== accounts-db/src/accounts_index/stats.rs (     604 lines)
L21  struct Stats  body<=40
L63..604  impl Stats {
L64  fn new (in impl Stats {)  body<=5
L71  fn inc_insert (in impl Stats {)  body<=2
L75  fn inc_insert_count (in impl Stats {)  body<=3
L80  fn inc_delete (in impl Stats {)  body<=3
L85  fn inc_mem_count (in impl Stats {)  body<=2
L89  fn dec_mem_count (in impl Stats {)  body<=2
L93  fn add_mem_count (in impl Stats {)  body<=2
L97  fn sub_mem_count (in impl Stats {)  body<=2
L102  fn update_in_mem_capacity (in impl Stats {)  body<=14
L118  fn ms_per_age (in impl Stats {)  body<=0
L145  fn remaining_until_next_interval (in impl Stats {)  body<=3
L151  fn get_stats (in impl Stats {)  body<=12
L165  fn calc_percent (in impl Stats {)  body<=6
L173  fn total_count (in impl Stats {)  body<=2
L177  fn report_stats (in impl Stats {)  body<=0
