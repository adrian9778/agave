# 25 AccountsDB SplitFile 账户文件架构

> 状态：已复核（HEAD 对齐）
> 生成日期：2026-12-09（首稿）
> 复核日期：2026-12-09（对照 `adrian @ a949e797668070e5493bca693c5f1e9fced8b161` 重核）
> 基准提交：`a949e797668070e5493bca693c5f1e9fced8b161`（当前 HEAD）
> 上一版基准：`edced10bf1f55b169ba72484804a39e5c3a891a1`（区间 1492 提交）
> 工作区：clean（仅 docs/sourceReader/ 与 scripts/sync.sh 未跟踪）
> 源码范围：`accounts-db/src/split_file/`（`mod.rs` 2151、`meta.rs` 877、`data.rs` 646、`error.rs` 191、`common.rs` 64、`as_bytes.rs` 43、`utils.rs` 41）、`accounts-db/src/account_storage/meta_entry_read.rs` 96、`accounts-db/src/bank_id.rs` 36、衔接面 `accounts-db/src/accounts_file.rs`（`AccountsFile` 枚举 :64、`AccountsFileProvider` :440）、`accounts-db/src/account_storage.rs:33 AccountStorage`、对比参照 `accounts-db/src/append_vec.rs`
> 生成方式：源码、测试、配置与部署资产静态核实（未运行测试）

> ⚠️ 本篇是全新篇目：`split_file/` 整个目录是相对上一版基准（区间 1492 提交）新增的能力，此前 25 篇文档对其零覆盖。它是 AppendVec 之后的**第二代账户文件格式**，并且从本基准起是**新存储的默认格式**（`AccountsFileProvider::Split` 为 `#[default]`，accounts_file.rs:444-446）。

## 快速摘要

SplitFile 把「一个 slot 的账户存储」从单个 AppendVec 大文件拆成**两个文件**：meta（元数据+小账户内联）与 data（大账户数据外置）。账户索引里的 offset 指向 **meta 文件**；小账户数据直接内联在 meta entry 里，大账户数据写到兄弟 data 文件、meta entry 里存引用。目标是消灭 AppendVec 的两个顽疾：单文件 10 GiB 上限（超限文件在启动期被自动转换）与「读一个账户也要 mmap 扫大文件」的尾部放大。

### Why：为什么从 AppendVec 走向 SplitFile

| AppendVec 的问题 | SplitFile 的对策 |
|---|---|
| 单文件 `MAXIMUM_APPEND_VEC_FILE_SIZE` 上限（append_vec.rs:6 引入，超限无法继续 append） | meta/data 两个独立文件，data 侧按 4 KiB 对齐续写（data.rs:88-89），无单文件上限同款问题 |
| 读账户必须整个文件 mmap，冷数据也要付映射成本 | meta entry 读取走栈上缓冲（`MetaEntryBuffer`，meta_entry_read.rs:19），按 entry 定位，不 mmap 整个大文件 |
| 索引 offset 与文件布局强耦合（append vec 偏移） | 索引 offset 指向 meta 文件（`file_offset_from_logical` utils.rs:23 做逻辑/物理换算），data 引用是 `ExternalDataOffset`（common.rs:13） |
| shrink 需要重写整个文件 | `scan_accounts_*`（mod.rs:535/:582）配合 `ControlFlow` 提前终止，shrink 侧按需挑选存活账户（细节见 20 号篇） |

### What：一张图

```mermaid
flowchart TD
    IDX["AccountsIndex offset"] --> META["meta 文件<br/>64B MetaHeader（meta.rs:118）"]
    META --> E1["MetaEntry ≤4KiB（:128）<br/>FIXED 88B（:134）+ 内联数据"]
    E1 -->|小账户 data_len ≤ 内联上限| INLINE["数据在 entry 里（should_store_account_data_in_meta_file :461）"]
    E1 -->|大账户| REF["ExternalDataOffset（common.rs:13）"]
    REF --> DATA["data 文件<br/>64B DataHeader（data.rs:82）<br/>entry 36B 定长头（:92）+ 4KiB 对齐数据"]
    subgraph 装配
        AF["AccountsFile::Split(SplitFile)（accounts_file.rs:65）"] --> SF["SplitFile（mod.rs:75）"]
        PROVIDER["AccountsFileProvider::Split（默认）:440"] --> AF
    end
```

### 开发-生产对应（先生产后开发）

| 生产问题 | 源码位置 |
|---|---|
| `split_files_open` / `split_files_dirty` 等 metrics | `SPLIT_FILE_STATS`（mod.rs:65-72），上报在 accounts_db.rs:3279-3300 |
| 启动慢、日志出现 "Converting AppendVec to Split" | `AccountsFile::open_append_vec_for_startup`（accounts_file.rs:88-96）自动转换 |
| 读大账户慢 | data 侧 4 KiB 对齐 + `read_data_entry`（data.rs:236）预读 |
| 写放大 | 写缓冲 256 KiB（`WRITE_BUFFER_CAPACITY` mod.rs:61-64，与 AppendVec 实测持平） |

## 目录

- [1. 文件布局与常量](#1-文件布局与常量)
- [2. Meta 区：meta.rs](#2-meta-区metars)
- [3. Data 区：data.rs](#3-data-区datars)
- [4. 零拷贝读取：as_bytes.rs 与公共类型](#4-零拷贝读取as_bytesrs-与公共类型)
- [5. SplitFile 门面：mod.rs](#5-splitfile-门面modrs)
- [6. meta_entry_read.rs：栈上 entry 读取](#6-meta_entry_readrs栈上-entry-读取)
- [7. bank_id.rs：BankId](#7-bank_idrsbankid)
- [8. 与 AppendVec 的对比与衔接](#8-与-appendvec-的对比与衔接)

---

## 1. 文件布局与常量

两个文件都以 `SplitFile::new(base_path)`（mod.rs:138）给定的路径为基：`<base>.meta`（meta_file :247）与 `<base>.data`（data_file :255，可能不存在——没有大账户时 data 文件缺省，`data_path()` 返回 `Option` :239）。

| 常量 | 值 | 位置 | 含义 |
|---|---|---|---|
| `META_HEADER_SIZE` | 64 B | meta.rs:118 | meta 文件头定长 |
| `META_ENTRY_OFFSET_ALIGNMENT` | 32 B（LOG2=5） | meta.rs:124-125 | meta entry 起始对齐 |
| `META_ENTRY_MAX_SIZE` | 4 KiB | meta.rs:128 | 单个 meta entry 上限 |
| `META_ENTRY_FIXED_SIZE` | 88 B | meta.rs:134 | entry 定长部分；内联数据上限 = 4096-88（`META_ENTRY_INLINE_DATA_MAX_SIZE` :131） |
| `DATA_HEADER_SIZE` | 64 B | data.rs:82 | data 文件头定长 |
| `DATA_ENTRY_OFFSET_ALIGNMENT` | 4 KiB（LOG2=12） | data.rs:88-89 | data entry 对齐（对齐到页，配合 O_DIRECT/预读） |
| `DATA_ENTRY_FIXED_SIZE` | 36 B | data.rs:92 | data entry 定长头 |
| `DataLen::MAX` | 10 MiB | common.rs:30 | 单账户数据上限（`DataLenError` error.rs:188） |

`utils.rs` 两个换算：`file_offset_from_logical`（:23）与 `logical_offset_from_file`（:30，失败转 `SplitFileError`）——索引里的 offset 是「逻辑偏移」，落盘布局因对齐而放大，换算集中在这两个函数。

## 2. Meta 区：meta.rs

- `create_meta_file`（:145）/ `read_meta_header`（:173）建文件、验 `MetaHeader`（:486）；头里带版本与魔数，读错走 `ReadMetaHeaderError`（error.rs:112）。
- `write_meta_entry`（:217）：序列化一个 entry（定长部分 + 引用或内联数据），`calculate_meta_entry_stored_size`（:451）先算好对齐后大小。
- `read_meta_entry<Ret>`（:320）/ `read_meta_entry_bytes`（:335）：按 offset 读 entry；`parse_meta_entry`（:352）→ `parse_meta_entry_fixed`（:361，只解 88B 定长）→ `parse_meta_entry_data_ref`（:405，解出 `DataRef` 引用或内联切片）。分层解析是刻意的：只看定长部分就能判断数据在哪，不必碰 data 文件。
- `should_store_account_data_in_meta_file(data_len)`（:461）：`data_len ≤ META_ENTRY_INLINE_DATA_MAX_SIZE` 则内联。**大多数账户（lamport/owner 等 88B 定长 + 少量数据）都命中内联**，这正是 meta 文件独立存在的价值：只扫 meta 就能完成绝大多数读。
- `MetaEntryRef<'a>`（:537）是解析结果的零拷贝视图。

## 3. Data 区：data.rs

- `create_data_file`（:99）/ `read_data_header`（:129）管理 64B 文件头（`DataHeader` :407）；读错走 `ReadDataHeaderError`（error.rs:150）。
- `write_data_entry`（:176）：entry 头 36B + 数据，整体 4 KiB 对齐（`validate_data_entry_offset` :295 校验）；`calculate_data_entry_stored_size`（:380）算对齐后大小。
- `read_data_entry`（:236）/ `parse_data_entry`（:337）：从 `ExternalDataOffset` 定位并取回数据。读错走 `ReadDataEntryError`（error.rs:166）。
- 写错三类各自独立枚举：`WriteMetaHeaderError`（:71）/`WriteMetaEntryError`（:77）/`WriteDataHeaderError`（:90）/`WriteDataEntryError`（:96）。

## 4. 零拷贝读取：as_bytes.rs 与公共类型

- `as_bytes_ref<T: AsBytesRef>`（as_bytes.rs:20）/ `as_bytes_mut`（:33）：`const fn` 把 `&T` 转字节切片（repr(C) 类型专用），供 header/entry 直接按内存布局读写。
- `common.rs` 类型族：`LogicalOffset`（:5，索引视角）、`FileOffset`（:9，文件视角）、`ExternalDataOffset`（:13，指向 data 文件的引用）、`WriteInfo`（:17，写路径记录）、`DataLen`（:26）、`DataRef<'data>`（:46，`Inline(&[u8])` / `External(ExternalDataOffset)` 二选一）。
- 错误总线：`pub enum Error`（error.rs:10，即 `SplitFileError`，mod.rs:74 re-export）统括 9 个子枚举。


## 5. SplitFile 门面：mod.rs

`pub struct SplitFile`（:75）持 meta/data 两个 `File`、长度、路径与只读标记（`disable_remove_on_drop` :287——shrink 替换旧文件时防止误删）。生命周期三态：

- `new(base_path)`（:138）：新建可写存储（写侧路径）。
- `open(meta, data)`（:160）：从已有文件对打开（启动/快照路径；data 可缺省）。
- `reopen_as_readonly`（:191）：写毕转只读（flush 完成后的封存），返回 `Option` 表示已是只读时不动。

读路径：

| 方法 | 位置 | 行为 |
|---|---|---|
| `get_account_without_data<Ret>` | mod.rs:378 | 只读 meta entry，不碰 data 文件（`StoredAccountInfoWithoutData` 视角，索引/遍历用） |
| `get_account_with_data<Ret>` | :396 | 需要数据体：内联则切片，外部则 `read_data_entry` |
| `get_account_shared_data_if` | :434 | 带 load filter 的完整账户读取（`AccountSharedData`） |
| `scan_accounts_without_data` | :535 | 扫 meta（16 KiB 缓冲 `META_SCAN_BUFFER_SIZE` :58），`ControlFlow` 可提前退出——shrink 与 cache flush 的底座 |
| `scan_accounts_with_data` | :582 | 扫全量（含数据体） |
| `get_account_data_lens` | :655 | 批量取账户数据长度（cache flush 统计用） |

写路径：`write_accounts`（:334）快捷入口 → `writer()`（:355）拿 `SplitFileWriter<'a>`（:741）——批量写：`write_accounts`（:763）追加 entry（内部按 `should_store_account_data_in_meta_file` 分流内联/外置），`finish`（:839）刷缓冲、封口。写缓冲 256 KiB（`WRITE_BUFFER_CAPACITY` :61-64，注释明说「写在内核 page cache 里，缓冲只摊薄 syscall；AppendVec 实测 64 KiB 以上收益趋平，取 256 KiB 并避免过大分配」）。`flush`（:294）手动刷。度量 `SPLIT_FILE_STATS`（:65-72）：num_open/num_dirty/num_empty/num_stored_bytes_meta/num_stored_bytes_data（AtomicU64），accounts_db.rs:3279-3300 上报。

## 6. meta_entry_read.rs：栈上 entry 读取

`accounts-db/src/account_storage/meta_entry_read.rs`（96 行）是 meta entry 的**无堆分配**读取层，供热路径（账户加载）使用：

- `MetaEntryBuffer`（:19）：`[MaybeUninit<u8>; META_ENTRY_BUFFER_SIZE]` 栈上缓冲，`new`（:22）——读一个 meta entry 最多 4 KiB，栈上搞定，避免热路径 malloc。
- `AccountFromMetaEntry<'a>`（:46）：从 entry 解出的账户视图；`passes_load_filter`（:63）接受 `Fn(u64, &Pubkey, usize) -> bool`（slot/pubkey/data_len）——load 之前先过滤，不满足就不取数据体。
- `AccountMetaOwned`（:78）：拥有所有权的账户（数据体 `Vec<u8>` 由调用方喂入 `into_account_shared_data`（:87）转 `AccountSharedData`）。

## 7. bank_id.rs：BankId

`accounts-db/src/bank_id.rs`（36 行）：

- `pub struct BankId(u64)`（:7）：Bank 的唯一代号。上一版基准里 slot 是身份；Alpenglow 下同一 slot 可能有多个 bank 候选（votor 分叉），slot 不再唯一，`Ancestors` 的键从 `(Slot)` 变 `(Slot, BankId)`（见 20 号篇 `ancestors.rs:8 Ancestors { ancestors: Vec<(Slot, BankId)> }`）。
- `pub struct BankIdGenerator(AtomicU64)`（:30）：进程内单调分配，`next(&self)`（:33）。

## 8. 与 AppendVec 的对比与衔接

| 维度 | AppendVec | SplitFile |
|---|---|---|
| 文件数 | 1 | 2（meta + 可缺省 data） |
| 索引 offset 指向 | 文件内偏移 | meta 文件偏移（逻辑偏移，经 utils.rs 换算） |
| 单文件上限 | `MAXIMUM_APPEND_VEC_FILE_SIZE`（append_vec.rs:6） | data 侧 4 KiB 对齐续写；单账户数据上限 `DataLen::MAX` 10 MiB |
| 读小账户 | mmap 定位 | meta entry 定长段直接解（88B），零 data 访问 |
| 新存储默认 | — | **是**（`AccountsFileProvider::Split` `#[default]` accounts_file.rs:444-446；accounts_db.rs:2563 创建时用） |
| 超限 AppendVec | 启动报错 | 启动自动转 Split（`open_append_vec_for_startup` accounts_file.rs:88-96 → `new_split_from_append_vec` :107：扫 append vec、逐账户写入新 split、删旧文件） |

装配链：`AccountsFile` 枚举（accounts_file.rs:64-67，`AppendVec(AppendVec)` / `Split(SplitFile)`）是两种格式的统一门面；`AccountStorage`（account_storage.rs:33）的 map 里每 slot 挂 `Arc<AccountStorageEntry>`，entry 内部就是 `AccountsFile`。20 号篇的 shrink/scan/cache 流程对两种格式一视同仁，只在文件操作层分派。

阅读顺序：本篇 §1-§5 → 20 号篇（AccountsDB 全景，看 `AccountStorage` 与 shrink 如何消费 `scan_accounts_*`）→ 24 号篇（快照打包 storages 列表）。

## 9. 重新实现检查清单

- [ ] meta entry 定长 88B 先行解析；数据内联（≤4008B）或 `ExternalDataOffset`。
- [ ] data entry 4 KiB 对齐；meta entry 32 B 对齐；换算只经 `file_offset_from_logical`/`logical_offset_from_file`。
- [ ] 写缓冲 256 KiB；`finish` 封口后 `reopen_as_readonly`。
- [ ] scan 走 `ControlFlow` 提前终止；热路径读 entry 用栈上 `MetaEntryBuffer`。
- [ ] `BankId` 进入 Ancestors 键；`BankIdGenerator` 进程内单调。
- [ ] 启动期超限 AppendVec 自动转换并删除旧文件（幂等：转换成功才算成功）。
