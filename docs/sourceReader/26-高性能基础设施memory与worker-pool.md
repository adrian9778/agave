# 26 高性能基础设施：memory / worker-pool / wake-channel / jemalloc

> 状态：已复核（HEAD 对齐）
> 生成日期：2026-12-09（首稿）
> 复核日期：2026-12-09（对照 `adrian @ a949e797668070e5493bca693c5f1e9fced8b161` 重核）
> 基准提交：`a949e797668070e5493bca693c5f1e9fced8b161`（当前 HEAD）
> 上一版基准：`edced10bf1f55b169ba72484804a39e5c3a891a1`（区间 1492 提交）
> 工作区：clean（仅 docs/sourceReader/ 与 scripts/sync.sh 未跟踪）
> 源码范围：`memory/src/`（`lib.rs` 13、`page_allocator.rs` 225、`page_options.rs` 98、`aligned_buffer.rs` 137、`mmap.rs` 276）、`worker-pool/src/`（`lib.rs` 407、`results.rs` 182）、`wake-channel/src/lib.rs` 662、`jemalloc/src/`（`lib.rs` 17、`jemalloc.rs` 608、`group.rs` 46）
> 生成方式：源码、测试、配置与部署资产静态核实（未运行测试）

> ⚠️ 本篇是全新篇目：`memory/`、`worker-pool/`、`wake-channel/`、`jemalloc/` 四个 crate 是相对上一版基准（区间 1492 提交）新增的能力，此前 25 篇文档对其零覆盖。它们是 2026 下半年高性能化改造（Alpenglow 签名验证、turbine 重传线程化、 BankingStage arena 隔离）的公共底座。

## 快速摘要

四个小 crate 各管一件事：**memory** 提供巨页对齐分配器与 `PageAllocator`（可当 Rust `Allocator` 用，让 HashMap 直接住巨页）；**worker-pool** 提供固定线程数、闭包工厂式的工作线程池（含带结果通道的变体）；**wake-channel** 用 futex 唤醒替代 crossbeam 的 `SyncWaker` 互斥锁，解决「消费者高频 drain」场景下的唤醒锁竞争；**jemalloc** 把 jemalloc 的 arena/tcache 控制成 RAII 句柄，供各 stage 绑定专属 arena。

### Why：为什么需要它们

| 痛点 | 对策 | 实际用点 |
|---|---|---|
| 索引 HashMap 走系统分配器，TLB miss 高 | `PageAllocator` + 巨页选项 | `in_mem_accounts_index.rs:39-40` `BIN_MAP_ALLOC` |
| 每 stage 手写 `thread::spawn` + channel 循环，无法统一背压 | `WorkerPool` 固定 worker + `MakeJobHandler` 工厂 | turbine sigverify/retransmit、parallel zstd |
| crossbeam 阻塞接收要走 `SyncWaker` 互斥锁，消费者高频 drain 时成瓶颈 | `WakeEvent` futex 唤醒，接收端只 `try_recv` | tpu/sigverify 包通道 |
| 全进程共享一个 jemalloc arena，跨 stage 互相干扰 | `Arena::bind_current_thread_permanently` | banking_stage/tvu/replay/tpu 各自 `ArenaGroup` |

### What：一张图（生产视角）

```mermaid
flowchart TD
    subgraph 出块与验证路径
        TPU["tpu.rs:134 bounded(TPU_CHANNEL_SIZE)"] --> WAKE["agave_wake_channel"]
        SV["sigverify_stage.rs:302/362 bounded(1024)"] --> WAKE
        WP1["turbine sigverify_shreds.rs:254 solSvrfyShred<br/>ResultWorkerPool"] --> WP["worker-pool"]
        WP2["retransmit_stage.rs:504 solRetransmit"] --> WP
    end
    subgraph 账本与快照
        IDX["in_mem_accounts_index BIN_MAP_ALLOC"] --> MEM["memory PageAllocator"]
        IO["fs io_uring new_io_buffer"] --> MEM2["memory AlignedBuffer"]
        SNAP["snapshots parallel_zstd solZstdDec"] --> WP
    end
    subgraph 分配器隔离
        BS["banking_stage.rs:19 Arena+DisableThreadTcacheOnDrop"] --> JE["jemalloc"]
        TV["tvu.rs:27 / replay_stage.rs:8 Arena"] --> JE
        TPU2["tpu.rs:23 / validator.rs:29 ArenaGroup"] --> JE
    end
```

### 开发-生产对应（先生产后开发）

| 生产问题 | 源码位置 |
|---|---|
| 线程名前缀（`solSvrfyShred`/`solRetransmit`/`solZstdDec`）出现在 perf/top | `WorkerPoolConfig::new` 第一参（worker-pool/src/lib.rs:74） |
| 内存占用多出巨页部分 | `HugePages::Transparent(HugePageAlign::End)`（page_options.rs:23/:43） |
| 想确认 arena 隔离生效 | `Arena::report_stats`（jemalloc.rs:164）周期上报 `ArenaStats` |
| 通道容量 | `agave_wake_channel::bounded(n)`，tpu 用 `TPU_CHANNEL_SIZE`、sigverify 用 1024 |

## 目录

- [1. memory：页分配器与对齐缓冲](#1-memory页分配器与对齐缓冲)
- [2. worker-pool：固定线程池](#2-worker-pool固定线程池)
- [3. wake-channel：futex 唤醒通道](#3-wake-channelfutex-唤醒通道)
- [4. jemalloc：arena RAII](#4-jemallocarena-raii)
- [5. 与既有文档的衔接](#5-与既有文档的衔接)

---


## 1. memory：页分配器与对齐缓冲

| 符号 | 位置 | 说明 |
|---|---|---|
| `pub struct PageAllocator` | `page_allocator.rs:16`，`const fn new(options: AllocOptions)` `:21` | 实现 `Allocator` 的全局分配器；作为 HashMap 第三泛型参数使用（见 `BIN_MAP_ALLOC`） |
| `HUGE_PAGE_SIZE = 2 MiB` | `page_options.rs:2` | 巨页粒度 |
| `pub fn page_size()` | `page_options.rs:4` | 运行时页大小 |
| `pub enum HugePages` / `HugePageAlign` | `page_options.rs:23` / `:43` | 巨页策略（`Transparent` 变体 = THP）与对齐方向（`End` = 尾部对齐） |
| `pub struct AllocOptions` | `page_options.rs:66`（`new` :72、`huge_pages` :79、`populate` :88） | 构造期选项，const 链式 |
| `pub struct AlignedBuffer` | `aligned_buffer.rs:26`（`new` :43、`new_page_aligned` :51、`new_with_options` :60、`as_mut_ptr` :73） | 按 `Layout`+`AllocOptions` 分配、Drop 归还的 RAII 缓冲 |

使用范式一（分配器当泛型参数）：`accounts-db/src/accounts_index/in_mem_accounts_index.rs:34` `type BinMap<T> = HashMap<Pubkey, Box<AccountMapEntry<T>>, ahash::RandomState, PageAllocator>`，静态实例 `BIN_MAP_ALLOC = PageAllocator::new(AllocOptions::new().huge_pages(HugePages::Transparent(HugePageAlign::End)))`（:39-40）。

使用范式二（io_uring 缓冲）：`fs/src/io_uring/memory.rs:9` `new_io_buffer(len, huge_pages)` → `AlignedBuffer::new_with_options(layout, AllocOptions::new().huge_pages(huge_pages))`。快照读取侧 `runtime/src/snapshot_bank_utils.rs:27` 与 `accounts_db.rs:71` 引入巨页选项。

`mmap.rs`（276 行）封装 mmap 族原语，供巨页对齐分配的底层实现复用。

## 2. worker-pool：固定线程池

| 符号 | 位置 | 说明 |
|---|---|---|
| `pub trait MakeJobHandler<J, O = ()>` | `lib.rs:37` | 每个 worker 的 handler 工厂（按 worker_index 构造闭包） |
| `pub struct WorkerPoolConfig` | `lib.rs:57`，`new(thread_name_prefix, num_workers)` `:74` | 线程名前缀 + 固定 worker 数 |
| `pub struct WorkerPool<J>` | `lib.rs:88` | `spawn` `:98`（配置+工厂→池）、`send` `:141`、`try_send` `:150`、`num_workers` `:157`、`queue_len` `:162`、`join` `:170` |
| `pub enum TrySendError<J>` | `lib.rs:181`（`into_inner` `:192`） | 满则失败，拿回 job |
| `ResultWorkerPool<J, O>` | `results.rs:12`（`spawn` `:22`、`recv` `:53`） | 带 O 结果通道的变体；`ResultRecvError` `:78` |

使用点：`turbine/src/sigverify_shreds.rs:254-256`（`WorkerPoolConfig::new("solSvrfyShred", num_workers)` + `ResultWorkerPool::spawn(config, SIGVERIFY_SHRED_BATCH_SIZE, |_worker_id| …)`）、`turbine/src/retransmit_stage.rs:504-507`（`"solRetransmit"`）、`snapshots/src/parallel_zstd.rs`（`"solZstdDec"`，见 24 号篇 §6.1）。

## 3. wake-channel：futex 唤醒通道

整 crate 是一个设计文档级别的 `lib.rs`（662 行，头注释即设计说明）：**接收端永不阻塞在 crossbeam 的 `SyncWaker` 互斥锁上**——只在通道上 `try_recv()`，空了就注册 waiter 并睡在 `WakeEvent`（futex）上；发送端入队后 `wake_one()`，没有睡者时这次唤醒是零成本的（`register_waiter`/`wake_*` 的 fence 保证第二次 `poll()` 与 `wake_one()` 观测要么前者见到数据、要么后者见到 waiter）。

| 符号 | 位置 | 说明 |
|---|---|---|
| `pub struct WakeEvent` | `lib.rs:67`（`wake_one` `:89`、`wake_all` `:100`） | futex 事件；可挂多个通道 |
| `pub fn recv_with<T>` | `lib.rs:118` | poll 闭包轮询任意多个不同类型通道合流成一个结果 |
| `pub struct Sender<T>` | `lib.rs:185`（`send` `:197`、`try_send` `:203`、`len` `:209`） | 发送端；满时 `send` 仍会阻塞在 crossbeam |
| `Receiver<T>` / `SharedEventReceiver<T>` | `:246` / `:250` | 单事件 / 共享事件接收端（`Receiver<T, Mode>` `:267`，只有 `try_recv`，**没有阻塞 recv**） |
| `SingleChannelEvent` / `MultiChannelEvent` | `:242` / `:243` | 事件模式标记 |

**使用纪律**（头注释原文约束）：同一事件上创建的通道，消费端必须在同一次 `recv_with` 里全部轮询；共享事件的接收端只支持轮询、不支持阻塞 `recv()`——`wake_one` 可能唤醒到「不负责这条通道」的睡者，消费不同通道集合要用不同事件。

使用点：`core/src/tpu.rs:134`（`bounded(TPU_CHANNEL_SIZE)`）、`core/src/sigverify_stage.rs:302/:362`（`bounded(1024)`）、`core/src/sigverify.rs:10`（`Receiver`/`RecvError`）。整个 crate `#![cfg(feature = "agave-unstable-api")]`。

## 4. jemalloc：arena RAII

| 符号 | 位置 | 说明 |
|---|---|---|
| `pub enum Error` | `jemalloc.rs:14` | mallctl 错误包装 |
| `pub struct Jemalloc` | `jemalloc.rs:43`（`current_thread_arena` `:53`、`disable_current_thread_tcache` `:58`、`advance_epoch` `:68`） | 全局入口；epoch 推进让 stats 刷新 |
| `pub struct ArenaId(c_uint)` | `jemalloc.rs:85` | arena 句柄值 |
| `pub struct Arena` | `jemalloc.rs:104` | `bind_current_thread_permanently` `:126`、`purge` `:150`、`stats` `:154`、`report_stats(metric_name, &ArenaStats)` `:164` |
| `pub struct DisableThreadTcacheOnDrop` | `jemalloc.rs:270` | Drop 时恢复 tcache 的 RAII 守卫 |
| `group.rs` `ArenaGroup` | group.rs（46 行） | 多 arena 成组管理 |

使用点：`core/src/banking_stage.rs:19-22`（`Arena`、`DisableThreadTcacheOnDrop`）、`core/src/tpu.rs:23` 与 `core/src/validator.rs:29`（`group::ArenaGroup`）、`core/src/tvu.rs:27` 与 `core/src/replay_stage.rs:8`（`Arena`）。模式是「stage 启动时把工作线程永久绑到专属 arena，生命周期内 tcache 行为由该 stage 控制」，跨 stage 的分配不再共享同一个 arena 的锁与碎片状态。


## 5. 与既有文档的衔接

- **18 号篇（Turbine）**：sigverify 与 retransmit 的线程池就是本篇 §2 的 `ResultWorkerPool`/`WorkerPool`（线程名 `solSvrfyShred`/`solRetransmit`）。
- **13 号篇（TPU）**：TPU 的包通道已换成 wake-channel（tpu.rs:134）；BankingStage 的 arena 隔离见 §4。
- **24 号篇（快照与启动）**：parallel zstd 解码线程池（`solZstdDec`）来自 §2；io_uring 的巨页缓冲来自 §1。
- **19/20 号篇（AccountsDB）**：内存索引的巨页 HashMap 见 §1 的 `BIN_MAP_ALLOC`。

## 6. 重新实现检查清单

- [ ] `PageAllocator` 作为 `Allocator` 泛型参数（不是全局替换 malloc）。
- [ ] worker 数固定（`NonZeroUsize`），handler 按 worker_index 工厂构造。
- [ ] wake-channel 接收端只 `try_recv` + `WakeEvent` 睡眠；消费不同通道集合用不同事件。
- [ ] SharedEventReceiver 无阻塞 recv——按设计如此，不是缺陷。
- [ ] arena 绑定用 `bind_current_thread_permanently`，一次性、永久；`DisableThreadTcacheOnDrop` 管恢复。
