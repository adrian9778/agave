# 23 RPC 与 Geyser

> 状态：已复核（HEAD 对齐）
> 基准提交：`cce236efca337cc2cc1590503a9ff66304c11878`（分支 adrian）
> 复核日期：2026-12-17（对照 `adrian @ cce236efca337cc2cc1590503a9ff66304c11878` 重核）
> 上一版基准：`a949e797668070e5493bca693c5f1e9fced8b161`（103 提交前）
> 源码范围：`rpc/src/`、`geyser-plugin-host/`、`geyser-plugin-manager/`、`send-transaction-service/`、`transaction-status/`、`transaction-status-client-types/`、`account-decoder/`、`pubsub-client/`、`rpc-client*/`、`core/src/validator.rs`（装配段）
> 生成方式：源码静态分析（未运行测试）
> 分册边界：JSON-RPC 方法的完整字段契约见计划中的 04；本篇追踪 **进程内如何把 BankForks/Blockstore 接到 HTTP/WebSocket/插件**。CLI 客户端不在范围。

## 快速摘要

### 架构总览（模块与依赖）

RPC 与 Geyser 都是验证节点的**旁路观察者 + 交易入口**，不在 TPU/TVU 热路径上出块。

```text
Validator::new_with_exit
  ├─ GeyserPluginService::new_with_receiver   （在 load_blockstore 之前，才能通知 snapshot 账户）
  ├─ load_blockstore(..., accounts_update_notifier, transaction_notifier, deshred_transaction_notifier, entry_notifier, block_metadata_notifier, slot_status_notifier)
  ├─ 若 config.rpc_addrs: JsonRpcService / PubSubService / OptimisticallyConfirmedBankTracker
  └─ CompletedDataSetsService（RPC full_api 或 deshred_transaction_notifier 任一存在就启动）
```

依赖方向：`rpc/` 读 `BankForks`、`Blockstore`、`ClusterInfo`；`send-transaction-service` 把交易交给 TPU QUIC；`geyser-plugin-manager` 把 AccountsDb/Replay/Blockstore 事件 fan-out 到 `.so` 插件。插件 **不得** 回调进共识。

### 核心调用序列（逐步逻辑）

1. `GeyserPluginService::new_with_receiver` 读 JSON5 配置的 `libpath`，`Library::new` → `lib.get(b"_create_plugin")` → `Box::from_raw`，按插件声明打开账户/交易/entry/slot/deshred notifier。
2. `load_blockstore` 把 `AccountsUpdateNotifier` 注入 AccountsDb；snapshot 恢复时 `notify_account_restore_from_snapshot`，结束时 `notify_end_of_startup`。
3. `JsonRpcService::new_with_config` 建 Tokio runtime、TPU client、`JsonRpcRequestProcessor`、`SendTransactionService`，再 `ServerBuilder` 挂 `MetaIoHandler`。
4. HTTP JSON-RPC：`rpc_minimal` 永远注册；`rpc_config.full_api` 再挂 bank/accounts/full。`rpc_accounts` 仅提供 getBlockCommitment/getTokenAccountBalance/getTokenSupply；账户扫描类方法（`getProgramAccounts`、`getLargestAccounts`、`getSupply`、`getTokenLargestAccounts`、`getTokenAccountsByOwner`、`getTokenAccountsByDelegate`）已**完全移除**（`rpc_accounts_scan` 模块已删除，`scan_results_limit_bytes` 配置项也一并移除）。
5. 读请求：`JsonRpcRequestProcessor::bank(commitment)` 从 `OptimisticallyConfirmedBank` 或 `BlockCommitmentCache` + `BankForks.get(slot)` 取 `Arc<Bank>`；历史方法改走 `Blockstore`。
6. `sendTransaction`：可选 preflight `simulate_transaction`，再 `transaction_sender` → `SendTransactionService` 重试发往当前 leader TPU。
7. PubSub：`PubSubService` 接受 WebSocket；`RpcSubscriptions` 在 root/optimistic/slot 更新时推送；`voteSubscribe`/`voteUnsubscribe` **已移除**（TowerBFT 废弃）。
8. 运行期 Geyser：账户 store → `notify_account_update_for_bank`；交易状态服务 → `notify_transaction_for_bank`；slot 状态 → `SlotStatusNotifierImpl`；deshred → `DeshredTransactionNotifierImpl`；entry → `EntryNotifierImpl`；block footer → `notify_block_footer`。

### 易错点与边界条件

- 没有 `--rpc-port` 时 `rpc_addrs` 为 `None`，整个 JSON-RPC/PubSub 不启动；Geyser 仍可在无 RPC 时运行。`CompletedDataSetsService` 特意放在 `rpc_addrs` 块外面，让「只开插件、不开 RPC」仍能收到 deshred 交易。
- `full_api == false` 时只有 `rpc_minimal`（getAccountInfo/getMultipleAccounts/getHealth/getSlot/getVersion…），没有 `sendTransaction` / `getBlock`。PubSub 同样被关掉。`RpcSubscriptions` 仍会创建，但 broadcast 队列容量降为 1（而非默认 10M items），因为没有 notification threads 消费。
- `bank(commitment)` 找不到 slot 时 **warn 后回退 `root_bank()`**，不返回 JSON-RPC 错误。这是已知 snapshot/时序 bug 的缓解，不是协议保证。
- `sendTransaction` 在节点 `RpcHealthStatus::Behind` 且未 skip_preflight 时拒绝。健康检查看 optimistic bank 与 Votor finalization cert 的距离（`health_check_slot_distance`）。
- `voteSubscribe`/`voteUnsubscribe` 现在返回 -32601 错误（已移除）；`logsSubscribe` 带 `"allWithVotes"` 也返回 -32602。
- 插件 `update_account` / `notify_transaction` 自 4.3.0 deprecated，新插件应实现 `*_for_bank` / `*_from_snapshot`。默认实现会转到旧方法。
- Geyser 回调里阻塞会拖住 AccountsDb store 或 replay 通知线程（推断：notifier 在调用方线程同步 `plugin.update_*`）。
- HTTP 中间件还提供 `/snapshot-*.tar.zst` 和 genesis 下载；这是 bootstrap 的服务端，不是 JSON-RPC 方法。Unix 上 `open_no_follow` 防 symlink。
- **插件接口已移至外部 crate** `agave-geyser-plugin-interface = "=8.0.0"`（crates.io），不再存在于仓库的 `geyser-plugin-interface/` 目录。

---

## 目录

- [1. Why：RPC 不是节点本体](#1-whyrpc-不是节点本体)
- [2. Validator 如何装配](#2-validator-如何装配)
- [3. JsonRpcService::new_with_config](#3-jsonrpcservicenew_with_config)
- [4. rpc.rs：方法如何读 BankForks / Blockstore](#4-rpcrs方法如何读-bankforks--blockstore)
- [5. sendTransaction 与 SendTransactionService](#5-sendtransaction-与-sendtransactionservice)
- [6. PubSub](#6-pubsub)
- [7. Geyser 插件：加载与通知](#7-geyser-插件加载与通知)
- [8. 关键调用关系表](#8-关键调用关系表)
- [9. 测试证据](#9-测试证据)
- [10. 源码阅读建议顺序](#10-源码阅读建议顺序)
- [11. 重新实现检查清单](#11-重新实现检查清单)

---

## 1. Why：RPC 不是节点本体

客户端要三件事：查状态、订阅读、把交易塞进网络。这三件事都不该和 BankingStage 抢同一把锁。

因此 Agave 把对外协议做成：

- **JSON-RPC HTTP**：同步请求/响应，读 `Bank` 或 `Blockstore`。
- **PubSub WebSocket**：commitment 推进时推账户/日志/签名。
- **SendTransactionService**：独立线程池，按 leader schedule 把 wire transaction 发到 TPU。
- **Geyser**：把内部事件流给索引器，避免索引器轮询 RPC。

`01` 已经强调：出块不经过 JSON-RPC 热路径。本篇补充「读路径如何选对 Bank」和「插件如何在 snapshot 恢复阶段就开始收账户」。

必须保持的行为：commitment 语义（processed / confirmed / finalized）、preflight 失败不得进入重试池、插件加载失败应阻止启动（`ValidatorError::Other`）。

可以替换的实现：HTTP 框架（当前 `jsonrpc_http_server` + hyper）、WebSocket 库（`soketto`）、插件传输（gRPC/Postgres 等由 `.so` 决定）。

## 2. Validator 如何装配

`core/src/validator.rs:Validator::new_with_exit` 里与本篇相关的顺序（其它服务见 02）：

### 2.1 先于账本：Geyser

```text
geyser_plugin_config_files =
    on_start_geyser_plugin_config_files
    OR (geyser_plugin_always_enabled ? 空 vec : 不启动)

GeyserPluginService::new_with_receiver(
    confirmed_bank_receiver,      // 后面 OptimisticallyConfirmedBankTracker 会往 confirmed_bank_sender 发
    geyser_plugin_always_enabled,
    config_files,
    rpc_to_plugin_manager_receiver + exit,  // Admin RPC 热加载插件
)
```

然后从 service 取出六种 notifier，传入 `load_blockstore`。没有插件时全是 `None`，AccountsDb 走空实现。

`geyser_plugin_always_enabled` 即使没有 config 文件也会打开全部通知类型——给测试或「稍后热加载」用，成本是每笔账户更新仍走 notifier 路径。

### 2.2 账本加载之后：JSON-RPC 块

仅当 `config.rpc_addrs = Some((rpc_addr, rpc_pubsub_addr))`：

1. 再建一条 `bank_notification` channel；若前面 Geyser 已经 push 过 `confirmed_bank_sender`，把它放进 `confirmed_bank_subscribers`。
2. `RpcTpuClientArgs(identity, rpc_sts_client socket, tokio handle, cancel)`。
3. `JsonRpcServiceConfig { snapshot_config: snapshot_controller.snapshot_config().clone(), bank_forks, blockstore, poh_recorder, ... }`。
4. `JsonRpcService::new_with_config`。
5. `RpcSubscriptions::new_with_config(...)`。
6. `full_api` 才 `PubSubService::new`；exit 时 `trigger.cancel()`。
7. `full_api || geyser_plugin_service.is_some()` 才 `RpcCompletedSlotsService`（blockstore completed-slot 信号 → PubSub + Geyser slot completed）。
8. `enable_rpc_transaction_history` 才 `SamplePerformanceService`（给 `getRecentPerformanceSamples`）。
9. `OptimisticallyConfirmedBankTracker` 消费 `bank_notification_receiver`，更新 optimistic bank，通知 RPC 订阅者和 Geyser slot observer。

### 2.3 RPC 块之外：CompletedDataSetsService

`full_api || deshred_transaction_notifier.is_some()` 时启动。它读 blockstore 完整 data set，喂：

- `rpc_subscriptions`（`signatureSubscribe` 的 received/processed 路径之一）
- Geyser `DeshredTransactionNotifier`

注释写明：不要用「是否加载了插件」判断，而要用 notifier 是否存在，以免插件没订 deshred 时仍做 per-data-set 读盘。

## 3. JsonRpcService::new_with_config

`rpc/src/rpc_service.rs`。

### 3.1 配置对象

`JsonRpcServiceConfig` 字段就是 RPC 的依赖注入清单：

| 字段 | 用途 |
|---|---|
| `rpc_addr` / `rpc_config` | 绑定地址、线程数、`full_api`、BigTable、max body |
| `snapshot_config` | HTTP 下载 snapshot 档案；`None` 则中间件拒绝 snapshot GET |
| `bank_forks` / `blockstore` / `block_commitment_cache` | 读路径 |
| `cluster_info` / `poh_recorder` / `leader_schedule_cache` | 健康、leader、TPU 目标 |
| `genesis_hash` | `getGenesisHash` |
| `optimistically_confirmed_bank` / `highest_finalized` | confirmed / Alpenglow finalized |
| `send_transaction_service_config` | 重试间隔、batch、TPU peers |
| `rpc_tpu_client_args` | QUIC TPU client 的 identity 与 runtime |

### 3.2 `new_with_config` 做什么

1. `service_runtime(rpc_threads, rpc_blocking_threads, niceness)` 建专用 Tokio runtime。
2. 从 `bank_forks.migration_status()` 取 Alpenglow 迁移状态。
3. 若有 `poh_recorder`，构造 `ClusterTpuInfo`（按 leader schedule 找 TPU 地址）。
4. `create_leader_updater` + `create_client` → `(TpuSender, TpuClient)`。本节点 TPU 地址来自 `cluster_info.my_contact_info().tpu(QUIC)`，缺失则 `Err`。
5. 转入私有 `JsonRpcService::new`。

### 3.3 私有 `new`

1. `RpcHealth::new(optimistic_bank, blockstore, highest_finalized, migration_status, health_check_slot_distance, override_health_check)`。
2. 可选 BigTable `LedgerStorage`；`enable_bigtable_ledger_upload` 时再起 `BigTableUploadService`。
3. `JsonRpcRequestProcessor::new(...)`，内部 `unbounded` channel 的发送端留给 `sendTransaction`。
4. `SendTransactionService::new(bank_forks, receiver, tpu_sender, config, exit)`。
5. 线程 `solJsonRpcSvc`：`MetaIoHandler` 注册 impl，`ServerBuilder` + `RpcRequestMiddleware`，`start_http(rpc_addr)`。
6. `x-bigtable: disabled` 请求头会 `clone_without_bigtable()`，避免单次请求打到云存储。

中间件除了 JSON-RPC：

- `GET /genesis.tar.bz2`（`DEFAULT_GENESIS_DOWNLOAD_PATH`）
- 匹配 `FULL_SNAPSHOT_ARCHIVE_FILENAME_REGEX` / incremental 正则的档案流式下载，带超时（full 默认 12000s，incremental 250s 量级，按 10MB/s 估算）
- 健康检查相关短路径

`JsonRpcService` 持有 `CloseHandle` 和 `NotifyKeyUpdate`（identity 热更换时更新 TPU client 证书）。

## 4. rpc.rs：方法如何读 BankForks / Blockstore

`JsonRpcRequestProcessor` 是所有方法的 `Metadata`。它不拥有网络，只拥有 `Arc`。

### 4.1 选 Bank：`bank()` / `get_bank_with_config()`

```text
commitment 默认 processed（CommitmentConfig::default()）

is_confirmed()  →  OptimisticallyConfirmedBank.bank
else            →  BlockCommitmentCache.slot_with_commitment(level)
                   BankForks.get(slot) 或 warn 后 root_bank()

min_context_slot 若 bank.slot() < min → MinContextSlotNotReached
```

| Commitment | 实际来源 |
|---|---|
| `processed` | cache 里的 heaviest/working slot → `BankForks.get` |
| `confirmed` | 走 `is_confirmed()` 分支，**optimistic bank**，不是 supermajority 那条 cache 路径 |
| `finalized` | cache 的 rooted/finalized slot |

`Confirmed` 在 match 里标 `unreachable!`，因为已经在前面分流。这是对 deprecated `SingleGossip` 的残留。

账户扫描类方法（`getProgramAccounts`、`getLargestAccounts` 等）已完全移除（`rpc_accounts_scan` 模块及 `scan_results_limit_bytes` 配置项均已删除）。历史版本中这类方法会把 `bank.get_filtered_indexed_accounts` 丢进 `runtime.spawn_blocking`，避免在 RPC event loop 上做 AccountsDb scan。

### 4.2 方法分组（`full_api` 控制注册）

`rpc_minimal::MinimalImpl`（始终）：

`getAccountInfo`、`getMultipleAccounts`、`getBalance`、`getEpochInfo`、`getGenesisHash`、`getHealth`、`getIdentity`、`getSlot`、`getBlockHeight`、`getHighestSnapshotSlot`、`getTransactionCount`、`getVersion`，以及过渡期仍在 minimal 的 `getVoteAccounts` / `getLeaderSchedule`。

`rpc_bank::BankDataImpl`：`getMinimumBalanceForRentExemption`、`getInflationGovernor`、`getInflationRate`、`getEpochSchedule`、`getSlotLeader`、`getSlotLeaders`、`getAgGenesisCert`、`getVatActiveSetRankMap`、`getBlockProduction`。

`rpc_accounts::AccountsDataImpl`：`getBlockCommitment`、`getTokenAccountBalance`、`getTokenSupply`。

`rpc_full::FullImpl`：`sendTransaction`、`simulateTransaction`、`getBlock`、`getTransaction`、`getBlocks*`、`getSignatureStatuses`、`getLatestBlockhash`、`isBlockhashValid`、`getFeeForMessage`、`getInflationReward`、`getClusterNodes`、`getRecentPerformanceSamples`、`getMaxRetransmitSlot`、`getMaxShredInsertSlot`、`requestAirdrop`、`minimumLedgerSlot`、`getBlockTime`、`getSignaturesForAddress`、`getFirstAvailableBlock`、`getStakeMinimumDelegation`、`getRecentPrioritizationFees`。

### 4.3 读 Blockstore 的方法

这些方法 **不** 只看内存 `Bank`（Bank 只保留近期 status cache）：

| 方法 | 入口 | Blockstore API | 额外闸门 |
|---|---|---|---|
| `getBlock` | `get_block` | `get_rooted_block` 或 `get_complete_block` | `enable_rpc_transaction_history`；`check_blockstore_root` / `check_blockstore_writes_complete` |
| `getTransaction` | 按 commitment | `get_rooted_transaction` 或 `get_complete_transaction` | 同上；可能回落 BigTable |
| `getBlocks` / `getBlocksWithLimit` | rooted iterator | `rooted_slot_iterator` | start_slot 低于 blockstore 最低根则认为历史缺口 |
| `getBlockTime` | `get_rooted_block_time` | Blocktime CF | skipped slot 特殊错误 |
| `getSignaturesForAddress` | address signatures CF | | 分页 until signature |
| `minimumLedgerSlot` / `getFirstAvailableBlock` | 最低可用 slot | | BigTable 可更早 |
| `getRecentPerformanceSamples` | PerfSamples CF | 由 `SamplePerformanceService` 写入 | |

`check_blockstore_root`：slot ≥ `max_root()` 视为尚未 finalized；`is_skipped` 视为账本缺口。`check_blockstore_writes_complete` 避免 RPC 读到正在写的 slot。

`getAccountInfo` 则是纯 Bank：`bank.get_account` + 编码。commitment 决定「哪一个 slot 的视图」，不是「历史某个 slot 的账户」（历史账户要靠 Geyser 或自己重放）。

**base58 编码优化**：`getBlock` / `getTransaction`（`json` / `jsonParsed` 编码）现在使用 `solana_transaction_status_client_types::base58::encode` 做指令数据的 base58 编码，替代原来的 `bs58` crate。新实现把 4 字节输入吸收成 5 个 base58 数字的 limb，编码 4096 字节从 ~20ms 降到 ~1ms，与 `bs58` 输出字节级一致。

### 4.4 小型例子：getSlot / getAccountInfo

`getSlot(config)` → `get_bank_with_config` → `bank.slot()`。

`getAccountInfo(pubkey, config)` → 同一套选 bank → 读账户 → `UiAccount`。账户不存在返回 `value: null` 且 context slot 仍是该 bank（JSON-RPC 惯例，不是错误）。

## 5. sendTransaction 与 SendTransactionService

### 5.1 RPC 入口

`rpc_full::FullImpl::send_transaction`：

1. 解码 base58/base64 → `VersionedTransaction`。
2. `get_bank_with_config(preflight_commitment)`；`skip_preflight` 时用 processed。
3. `sanitize_transaction`（账户锁、reserved keys）。
4. 取 `last_valid_block_height`；durable nonce 或 skip_preflight 且高度为 0 时，退化为 `block_height + max_processing_age`。
5. 若未 skip_preflight：验签；`health.check()` 非 Ok 则 `NodeUnhealthy`；`preflight_bank.simulate_transaction` 失败则 `SendTransactionPreflightFailure`（带 logs）。
6. `_send_transaction` 把 `TransactionInfo` 丢进 channel，立即返回 signature 字符串。

**返回成功只表示进入重试池，不表示上链。** 上链要靠 `getSignatureStatuses` / `signatureSubscribe`。

### 5.2 SendTransactionService

`send-transaction-service/src/send_transaction_service.rs`：

- `receive_txn_thread`：收 `TransactionInfo`。
- `retry_thread`：按 `retry_rate_ms`（默认 2000）和 `batch_send_rate_ms`（默认 1）向 `TpuSender` 批量发送。
- 重试池上限 `MAX_TRANSACTION_RETRY_POOL_SIZE = 10_000`。
- 默认 `leader_forward_count = 2`（当前 + 后续 leader）。
- `max_retries` 默认实际上是 `usize::MAX`，真正停靠 blockhash 过期（对照 `BankForks` 的 working/root `BankPair`）。

TPU 发送失败只影响这一轮；服务不把错误同步回已经返回的 JSON-RPC 调用。

## 6. PubSub

### 6.1 进程结构

- `PubSubService::new(PubSubConfig, &RpcSubscriptions, pubsub_addr)` 起线程 `solRpcPubSub`，用 `Tripwire` 取消。
- `RpcSolPubSub` / `RpcSolPubSubInternal` 两套 trait：后者是实现；前者保留 `gen_client` 兼容。
- `PubSubConfig`：`enable_block_subscription` / `enable_vote_subscription` 默认关（生产要显式打开，因为体积大）；`max_active_subscriptions` 默认 1_000_000；队列 10M items / 256MiB。

订阅方法：`accountSubscribe`、`programSubscribe`、`logsSubscribe`、`signatureSubscribe`、`slotSubscribe`、`slotsUpdatesSubscribe`、`blockSubscribe`、`voteSubscribe`。

### 6.2 谁在推

`RpcSubscriptions` 的公开 notify：

| 方法 | 典型调用方 | 订阅 |
|---|---|---|
| `notify_subscribers(CommitmentSlots)` | commitment 推进 | account/program/logs |
| `notify_gossip_subscribers(slot)` | optimistic 确认 | confirmed 级订阅 |
| `notify_slot(slot, parent, root)` | Replay / tracker | `slotSubscribe` |
| `notify_slot_update(SlotUpdate)` | completed slots、dead、first shred | `slotsUpdatesSubscribe` |
| `notify_signatures_received` | CompletedDataSets | signature received |
| `notify_vote` | Replay 投票 | `voteSubscribe` |
| `notify_roots` | set_root | 根推进 |

`signatureSubscribe` 还依赖 `TransactionStatusService`（若开了交易历史或 Geyser 交易通知）把执行结果写成 processed/confirmed。

`OptimisticallyConfirmedBankTracker` 是 confirmed 级 PubSub 与 Geyser `SlotStatus::Confirmed` 的交汇点：它更新 `OptimisticallyConfirmedBank`，再 fan-out。

## 7. Geyser 插件：加载与通知

### 7.1 接口（`geyser-plugin-interface`）

插件必须：

- 实现 `GeyserPlugin`（`Send + Sync`）
- 导出 C 函数 `_create_plugin() -> *mut dyn GeyserPlugin`

生命周期：`setup_logger` → `on_load(config_file, is_reload)` → 多次 notify → `on_unload`。

账户：

- `update_account_from_snapshot`：启动从 snapshot 灌账户
- `update_account_for_bank(..., bank_id)`：运行期、带 `BankId` 区分分叉
- `notify_end_of_startup`

Slot：

- `update_slot_status`：无 bank 的状态（`FirstShredReceived`、`Completed`、`Dead`）
- `update_bank_status(..., bank_id)`：`CreatedBank`、`Processed`、`Confirmed`、`Rooted`

交易：`notify_transaction_for_bank`（旧 `notify_transaction` deprecated）。另有 deshred、entry、block footer、contact info 等扩展点。

`ReplicaAccountInfoVersions` / `ReplicaTransactionInfoVersions` 用 enum 做 ABI 演进：新字段加 V3，强迫插件 match。

`SlotStatus`：`Processed` / `Confirmed` / `Rooted` / `FirstShredReceived` / `Completed` / `CreatedBank` / `Dead(error)`。

### 7.2 管理器加载

`geyser_plugin_manager::load_plugin_from_config`：

1. 读 JSON5 文件。
2. 取 `libpath`（相对路径相对 config 文件）。
3. `libloading` 打开 `.so`，找 `_create_plugin`。
4. `on_load`。失败 → `GeyserPluginServiceError` → Validator 启动失败。

`GeyserPluginManager` 放在 `ArcSwap`，Admin RPC 可以热加载/卸载而不重启进程。`start_manager_rpc_handler` 线程消费 `GeyserPluginManagerRequest`。

### 7.3 Notifier 实现如何接到运行时

| Notifier | 实现 | 注入点 | 插件方法 |
|---|---|---|---|
| `AccountsUpdateNotifierImpl` | `AccountsUpdateNotifierInterface` | AccountsDb（经 `load_blockstore`） | `update_account_for_bank` / `from_snapshot` / `notify_end_of_startup` |
| `TransactionNotifierImpl` | `TransactionNotifier` | `TransactionStatusService` | `notify_transaction_for_bank` |
| `DeshredTransactionNotifierImpl` | ledger trait | `CompletedDataSetsService` | deshred 交易 |
| `EntryNotifierImpl` | `EntryNotifier` | Replay / blockstore processor | entry / footer |
| `SlotStatusNotifierImpl` | `SlotStatusNotifierInterface` | Replay、completed slots、optimistic tracker | `update_slot_status` / `update_bank_status` |
| `BlockMetadataNotifierImpl` | | 与 slot observer 一起 | 块元数据 |
| `SlotStatusObserver` | 线程 | `confirmed_bank_receiver` | 把 tracker 的 slot 通知转给插件 |

`AccountsUpdateNotifierImpl` 在 `plugin_manager.plugins` 为空时直接 return。每个插件错误只 `error!` 日志，不中止节点（与启动时 `on_load` 失败不同）。

账户 `write_version` 是 AccountsDb 全局单调计数，同一 slot 多次更新用它排序。

## 8. 关键调用关系表

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `Validator::new_with_exit` | 构造 | `GeyserPluginService::new_with_receiver` | 插件 config 路径、`confirmed_bank_receiver` | 六种 notifier | `on_load` 失败 → 启动失败 |
| `Validator::new_with_exit` | 注入 | `load_blockstore(..., accounts_update_notifier, transaction_notifier, entry_notifier)` | snapshot/genesis 恢复 | `BankForks`+`Blockstore` | snapshot 账户触发 Geyser startup 通知 |
| `Validator::new_with_exit` | 构造 | `JsonRpcService::new_with_config` | `JsonRpcServiceConfig`（含 `snapshot_config`、`bank_forks`） | HTTP 线程 | TPU 地址非法 → `Err(String)` |
| `JsonRpcService::new_with_config` | 调用 | `create_client` / `create_leader_updater` | identity、QUIC TPU socket、`ClusterTpuInfo` | `TpuSender` | 供 STS 使用 |
| `JsonRpcService::new` | 注册 | `rpc_minimal` 必选；`full_api` 时 bank/accounts/scan/full | `MetaIoHandler` | HTTP server | `full_api=false` 无 sendTransaction |
| `JsonRpcRequestProcessor::bank` | 读取 | `OptimisticallyConfirmedBank` 或 `BlockCommitmentCache` + `BankForks::get` | `CommitmentConfig` | `Arc<Bank>` | 缺 slot → warn + `root_bank()` |
| `JsonRpcRequestProcessor::get_account_info` | 读取 | `Bank` 账户视图 | pubkey、encoding | `UiAccount` | 不存在为 null |
| `FullImpl::get_block` | 读取 | `Blockstore::get_rooted_block` / `get_complete_block` | slot、encoding | 编码后的块 | 未开 history → `TransactionHistoryNotAvailable` |
| `FullImpl::send_transaction` | 发送 | channel → `SendTransactionService` | wire tx、preflight bank | signature 字符串 | preflight/health 失败不入队 |
| `SendTransactionService` | 调用 | `TpuSender` | `TransactionInfo`、leader_forward_count | 网络发送 | 池满/过期丢弃；RPC 已返回 |
| `Validator` | 构造 | `PubSubService::new` + `RpcSubscriptions::new_with_config` | `pubsub_config`、bank_forks、blockstore | WebSocket 线程 | `full_api=false` 则 `None` |
| `OptimisticallyConfirmedBankTracker` | 通知 | `RpcSubscriptions` + Geyser `confirmed_bank_subscribers` | replay/gossip 确认 | 更新 optimistic bank | 驱动 confirmed 级 RPC |
| `AccountsUpdateNotifierImpl::notify_account_update` | 回调 | 每个 `GeyserPlugin::update_account_for_bank` | slot、bank_id、account、txn、write_version | `Result<()>` 只记日志 | 同步调用；插件阻塞即阻塞 store |
| `mark_hard_dead_slot_notifications` | 回调 | `SlotStatusNotifier::notify_slot_dead` + `RpcSubscriptions::notify_slot_update` | dead slot | 插件 Dead + WS SlotUpdate | 见 06 |
| `RpcRequestMiddleware` | HTTP GET | 本地 snapshot/genesis 文件 | 正则匹配的路径 | 流式 body | 超时、`O_NOFOLLOW`；无 `snapshot_config` 则 404 |

端到端读路径：

`HTTP POST → MetaIoHandler → *Impl → JsonRpcRequestProcessor::get_bank_with_config → Bank 或 spawn_blocking(Blockstore) → JSON`

端到端写路径（交易）：

`sendTransaction → sanitize/simulate → SendTransactionService → TpuSender → 本机或 leader TPU →（之后才）BankingStage`

端到端插件路径：

`AccountsDb.store / Replay.freeze / Blockstore complete → NotifierImpl → GeyserPlugin::* → 外部存储`

---

## 9. 测试证据

| 测试 | 覆盖 | 缺口 |
|---|---|---|
| `rpc/src/rpc_service.rs::test_rpc_new` | 能绑端口、构造 `JsonRpcService`、对 mint 发 `getBalance` | 不覆盖 full_api 全方法、不覆盖真实 TPU |
| `rpc/src/rpc.rs` 大量 `#[cfg(test)]` | 各方法用 `BankForks`+临时 Blockstore 断言 JSON | 不覆盖 BigTable、不覆盖生产 health 距离 |
| `rpc_pubsub_service` 测试 | 订阅上限、队列 | 不覆盖 geyser 同时推 |
| `snapshots` 不在本 crate | HTTP 下载中间件较少单测 | bootstrap 侧在 validator 测试 |
| `geyser-plugin-manager` | load 失败路径、notifier 空插件列表 | 真实 `.so` 需集成环境 |

`local-cluster` 会起带 RPC 的 `Validator`，断言集群出块；它不是 RPC 契约测试。本任务未运行测试。

---

## 10. 源码阅读建议顺序

1. `core/src/validator.rs` 从 `GeyserPluginService::new_with_receiver` 读到 `JsonRpcService::new_with_config` 和 `CompletedDataSetsService` 注释。
2. `rpc/src/rpc_service.rs`：`JsonRpcServiceConfig`、`new_with_config`、`new` 里 handler 注册、中间件。
3. `rpc/src/rpc.rs`：`JsonRpcRequestProcessor::bank`、`get_account_info`、`send_transaction`、四个 `rpc_*` mod 的 `#[rpc(name)]` 列表。
4. `send-transaction-service/src/send_transaction_service.rs` 结构体与常量。
5. `rpc/src/rpc_subscriptions.rs` 的 `notify_*`。
6. `GeyserPlugin` trait：旧仓内 crate `geyser-plugin-interface/src/geyser_plugin_interface.rs` 已不存在，接口拆到外部依赖 `agave-geyser-plugin-interface = "=8.0.0"`（workspace Cargo.toml:204，docs.rs 提供文档）；仓内宿主入口是 `geyser-plugin-host/src/lib.rs:116 GeyserPluginHost`（`lib.rs:17` 引入 trait）。
7. `geyser-plugin-manager/src/geyser_plugin_service.rs:43 GeyserPluginService` + `geyser-plugin-manager/src/accounts_update_notifier.rs` + `geyser-plugin-manager/src/slot_status_notifier.rs`（另有新增 `deshred_transaction_notifier.rs`、`slot_status_observer.rs`、`contact_info_notifier.rs`）。

## 11. 重新实现检查清单

- [ ] RPC 是只读/提交旁路，不拥有 `BankForks` 的写锁生命周期。
- [ ] Geyser 在 `load_blockstore` **之前**创建，否则 snapshot 账户通知丢失。
- [ ] 无 `rpc_addrs` 时仍能只开 Geyser；deshred 服务不绑死在 RPC 块。
- [ ] `full_api=false` 只有 minimal 方法，无 PubSub、无 sendTransaction。
- [ ] commitment：confirmed → optimistic bank；finalized → cache root；processed → working/heaviest。
- [ ] 缺 bank slot 的降级策略若改变，必须评估 RPC 客户端兼容性。
- [ ] `sendTransaction` 成功返回 ≠ 上链；preflight 失败不得入重试池。
- [ ] 健康检查失败时拒绝未 skip 的发送。
- [ ] 历史方法必须检查 `enable_rpc_transaction_history` 和 blockstore root/skip。
- [ ] 插件 ABI 用 versions enum；加载用 `_create_plugin`；`on_load` 失败中止启动，运行期 notify 失败只记日志。
- [ ] 账户通知带 `write_version` 与 `bank_id`；snapshot 路径与运行期路径分开。
- [ ] HTTP 提供 genesis/snapshot 下载时防止 symlink follow，并设传输超时。

读完本篇应能回答：「一个 `getAccountInfo` 从哪把锁读哪个 Bank？一笔 `sendTransaction` 怎样到达 TPU？插件如何在 freeze 之前就看到账户更新？」快照档案如何生成与下载见 24。
