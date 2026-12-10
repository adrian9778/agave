# 04 API、命令、事件与接口契约

> 状态：已复核（HEAD 对齐）
> 生成日期：2026-08-15
> 基准提交：`a949e797668070e5493bca693c5f1e9fced8b161`（当前 HEAD）
> 复核日期：2026-12-09（对照 `adrian @ a949e797668070e5493bca693c5f1e9fced8b161` 重核）
> 上一版基准：`edced10bf1f55b169ba72484804a39e5c3a891a1`（区间 1492 提交）
> 工作区：clean
> 源码范围：`validator/src/main.rs`、`validator/src/cli.rs`、`validator/src/commands/**`、`validator/src/admin_rpc_service.rs`、`rpc/src/rpc.rs`、`rpc/src/rpc_service.rs`、`rpc/src/rpc_pubsub.rs`、`rpc/src/rpc_pubsub_service.rs`、`rpc-client-api/src/custom_error.rs`（旧 `geyser-plugin-interface/src/geyser_plugin_interface.rs` 已移除，插件接口现为外部 crate `agave-geyser-plugin-interface`）、`gossip/src/{crds_data,crds_value,protocol}.rs`、`votor-messages/src/**`
> 生成方式：源码、测试、配置与部署资产静态分析（**未运行测试**）

## 快速摘要

### 架构总览（模块与依赖）

验证节点对外有四类**稳定契约**，对内还有两类**集群协议**：

| 面 | 传输 | 入口符号 | 调用方 |
|---|---|---|---|
| CLI 子命令 | 进程 argv | `validator/src/main.rs:main` 的 `match` | 运维 / systemd / 脚本 |
| Admin RPC | ledger 目录下 Unix socket（Windows named pipe） | `AdminRpc` trait | **同一二进制的其它子命令**，不是公网客户端 |
| JSON-RPC + PubSub | TCP `rpc_port` / `rpc_port+1` | `rpc_minimal`…`rpc_full`、`RpcSolPubSub` | `solana` CLI、RPC 客户端、索引器 |
| Geyser 插件 | `dlopen` + 回调 | `GeyserPlugin` trait | 验证节点运行时 → 插件 .so |
| Gossip CRDS | UDP Gossip | `CrdsData` / `Protocol` | 对等节点 |
| Votor 消息 | QUIC（votor-transport） | `ConsensusMessage` / `Vote` / `Certificate` | Alpenglow 投票路径 |

依赖方向：CLI 子命令（除 `run`/`init`）→ Admin RPC → 进程内 `BankForks`/`ClusterInfo`；公网 JSON-RPC **不**走 Admin RPC。Geyser 是单向通知，插件不能通过该 trait 改账本。

### 核心调用序列（逐步逻辑）

1. 运维执行 `agave-validator <subcommand> --ledger DIR`。
2. `run`/`init` 走 `commands/run/execute.rs`（见 [02](02-运行入口与生命周期.md)）；其余子命令 `connect(ledger)` 打开 `DIR/admin.rpc`。
3. `AdminRpcImpl` 多数方法要求 `post_init` 已写入，否则 `invalid_params("Retry once validator start up is complete")`。
4. 公网客户端打 JSON-RPC：`rpc_service.rs` 永远注册 `rpc_minimal`；`--full-rpc-api` 才挂上 bank/accounts/scan/full。
5. WebSocket 客户端走 `RpcSolPubSub`；实现侧还有 `RpcSolPubSubInternal`（返回 `SubscriptionId` 的非 pubsub 宏版本）。
6. 对等节点：Gossip `Protocol::{Push,Pull,Prune,Ping,Pong}` 搬运签名后的 `CrdsValue`；Votor 把 `Vote`/`Certificate` 编成 `VersionedWireConsensusMessage`。

### 易错点与边界条件

- 空子命令等于 `run`（`cli::app.after_help`）。`blockstore` 子命令 `AppSettings::Hidden`，帮助里默认看不见。
- Admin RPC 不是 JSON-RPC 公网端口；没有 `admin.rpc` 文件时 `connect` 返回 `RpcError::Client("… does not exist")`。
- `full_api == false` 时，钱包常用的 `getLatestBlockhash` / `sendTransaction` / `getAccountInfo` **都不注册**。生产 RPC 节点必须 `--full-rpc-api`（外加常开的 `--enable-rpc-transaction-history`）。
- PubSub 的 `blockSubscribe` / `voteSubscribe` 默认关闭，需 CLI 打开，否则方法返回错误（实现里检查 `PubSubConfig`）。
- Gossip 若干 `CrdsData` 变体已 Deprecated，`sanitize()` 直接 `InvalidValue`；不要在新实现里再发它们。
- Geyser `update_account` 自 4.3.0 deprecated，应实现 `update_account_from_snapshot` / `update_account_for_bank`。
- 本任务**未运行测试**。

---

## 目录

- [1. Why：契约为什么拆成六类](#1-why契约为什么拆成六类)
- [2. CLI 子命令（每个 execute 入口）](#2-cli-子命令每个-execute-入口)
- [3. Admin RPC](#3-admin-rpc)
- [4. JSON-RPC（按模块分组）](#4-json-rpc按模块分组)
- [5. PubSub WebSocket](#5-pubsub-websocket)
- [6. Geyser 插件 trait](#6-geyser-插件-trait)
- [7. Gossip CRDS 与 Protocol](#7-gossip-crds-与-protocol)
- [8. votor-messages](#8-votor-messages)
- [9. 错误码对照](#9-错误码对照)
- [10. 源码阅读建议顺序](#10-源码阅读建议顺序)
- [11. 重新实现检查清单](#11-重新实现检查清单)

交叉阅读：[01-架构总览.md](01-架构总览.md)、[02-运行入口与生命周期.md](02-运行入口与生命周期.md)、[03-核心模块与类型关系.md](03-核心模块与类型关系.md)、[07-配置体系与环境依赖.md](07-配置体系与环境依赖.md)、[17-Gossip集群发现.md](17-Gossip集群发现.md) / [23-RPC与Geyser.md](23-RPC与Geyser.md)（规划中）。

---

## 1. Why：契约为什么拆成六类

如果把「停节点、换 identity、查余额、收账户变更、发现邻居、投 Alpenglow 票」做成同一个 TCP JSON API：

- 停节点会暴露在公网；
- 插件热加载会与钱包流量抢线程；
- Gossip 的毫秒级 push/pull 会被 JSON 编码拖死；
- BLS 证书无法复用 JSON-RPC 的 commitment 模型。

所以代码里的边界是：

1. **人类 / 脚本**：clap。`run` 是唯一创建 `Validator` 的命令；其它命令是已运行进程的遥控器。
2. **本机运维通道**：Admin RPC，绑定到 ledger 目录权限（谁能写该目录谁就能管理节点）。
3. **公网只读 + 提交交易**：JSON-RPC / PubSub，可关、可只开 minimal。
4. **旁路索引**：Geyser，进程内回调，避免 RPC 轮询。
5. **集群成员关系**：Gossip CRDS。
6. **共识投票**：votor-messages，与 Tower 投票交易并存（见 [03](03-核心模块与类型关系.md)）。

必须保持：Admin 方法不能挂到 `rpc_port`；Geyser 不能写 `Bank`；CRDS 值必须带签名。

```mermaid
flowchart TB
    subgraph operators [运维面]
        CLI["agave-validator clap"]
        Admin["admin.rpc AdminRpc"]
        CLI -->|"run/init"| Exec["commands/run/execute.rs"]
        CLI -->|"其余子命令"| Admin
    end
    subgraph public [公网面]
        HTTP["JSON-RPC rpc_minimal..rpc_full"]
        WS["PubSub RpcSolPubSub"]
    end
    subgraph plugins [旁路面]
        Geyser["GeyserPlugin callbacks"]
    end
    subgraph cluster [集群面]
        Gossip["Protocol + CrdsData"]
        Votor["ConsensusMessage"]
    end
    Exec --> Validator["core Validator"]
    Admin --> Validator
    HTTP --> Bank["BankForks / Blockstore"]
    WS --> Subs["RpcSubscriptions"]
    Validator --> Geyser
    Validator --> Gossip
    Validator --> Votor
```

---

## 2. CLI 子命令（每个 execute 入口）

注册：`validator/src/cli.rs:app`。分发：`validator/src/main.rs` 的 `match (subcommand, maybe_subcommand_matches)`。失败统一 `println!("Validator command failed: {err}"); exit(1)`。

错误类型：`commands::Error` = `AdminRpc(jsonrpc_core_client::RpcError)` | `Clap` | `Dynamic` | `Io` | `TryFromInt`。

### 2.1 总表

| 子命令 | `command()` / 注册 | `execute` 文件 | 是否连 Admin RPC | 作用 |
|---|---|---|---|---|
| `""` / `run` | `SubCommand::run` + 默认 | `commands/run/execute.rs` | 否（自己起服务） | 启动节点 |
| `init` | `SubCommand::init` | 同上，`Operation::Initialize` | 否 | 只初始化账本后退出 |
| `exit` | `commands/exit/mod.rs` | 同文件 | 是 | 优雅退出 |
| `monitor` | `commands/monitor/mod.rs` | 同文件 | 间接（Dashboard） | TUI 监控 |
| `contact-info` | `commands/contact_info/mod.rs` | 同文件 | `contactInfo` | 打印本机 ContactInfo |
| `set-identity` | `commands/set_identity/mod.rs` | 同文件 | `setIdentity*` | 热换 identity |
| `set-log-filter` | `commands/set_log_filter/mod.rs` | 同文件 | `setLogFilter` | 热改 `RUST_LOG` 语法的 filter |
| `authorized-voter` | `commands/authorized_voter/mod.rs` | 同文件 | `addAuthorizedVoter*` / `removeAllAuthorizedVoters` | 热改投票人 |
| `plugin` | `commands/plugin/mod.rs` | 同文件 | `list/load/unload/reloadPlugin` | Geyser 热加载 |
| `staked-nodes-overrides` | `commands/staked_nodes_overrides/mod.rs` | 同文件 | `setStakedNodesOverrides` | 热改质押覆盖 |
| `wait-for-restart-window` | `commands/wait_for_restart_window/mod.rs` | 同文件 | Admin + 公网 RPC | 等到适合重启的窗口 |
| `repair-shred-from-peer` | `commands/repair_shred_from_peer/mod.rs` | 同文件 | `repairShredFromPeer` | 向指定 peer 要 shred |
| `repair-whitelist` | `commands/repair_whitelist/mod.rs` | 同文件 | `repairWhitelist` / `setRepairWhitelist` | 维修白名单 |
| `set-public-address` | `commands/set_public_address/mod.rs` | 同文件 | `setPublicTpu*` / `setPublicTvuAddress` | 改 gossip 广告地址 |
| `manage-block-production` | `commands/manage_block_production/mod.rs` | 同文件 | `manageBlockProduction` | 热切换出块调度 |
| `blockstore` | `commands/blockstore/mod.rs`（Hidden） | 同文件 | `blockstorePurge` | 按 slot 删块 |

全局 `--ledger` 所有子命令都需要；Admin 客户端用它定位 socket，不重新解析 `run` 的上百个 flag。

### 2.2 `run` / `init`

| 项 | 内容 |
|---|---|
| 谁调用 | `main`：`("", _)` / `("run", _)` → `Operation::Run`；`("init", _)` → `Initialize` |
| 参数 | 见 [07](07-配置体系与环境依赖.md)：`RunArgs` + 其余 clap |
| 返回 | `Result<(), Box<dyn Error>>`；`init` 在 `Validator::new_with_exit` 之前返回 |
| 错误 | 配置 / bootstrap / `Validator::new_with_exit` 失败 → `main` 打 `"Failed to start/initialize validator"` 后 `exit(1)`；`ledger.lock` 冲突直接 `exit(1)` |

### 2.3 `exit`

| 项 | 内容 |
|---|---|
| 谁调用 | `main` → `exit::execute` |
| 参数 | `ExitArgs`：`--force` 跳过窗口；`--no-wait-for-exit`；`--min-idle-time` 默认 10 分钟；`--max-delinquent-stake` 默认 5%；`--skip-new-snapshot-check` / `--skip-health-check` |
| 调用链 | 非 force → `wait_for_restart_window`；然后 `pid()`（若要等待）+ `exit()` |
| 返回 | `Ok(())`；Linux 上 `kill(pid, 0)` 轮询直到 `ESRCH` |
| 错误 | Admin 连不上；旧进程无 `pid` 方法时 wait 失败；非 Linux 不能 wait；`EPERM` |

`exit` RPC **异步**：方法返回时进程几乎肯定还活着。实现会先请求 fastboot snapshot（最多等 5s），再 `Exit::exit()`，再等 packager backpressure，最后用 `SOLANA_VALIDATOR_EXIT_TIMEOUT`（默认 5s）后 `process::exit(0)`。

### 2.4 `monitor`

| 项 | 内容 |
|---|---|
| 谁调用 | `main` → `monitor::execute` → `Dashboard::new(ledger, None, None).run(2s)` |
| 参数 | 无（只用全局 ledger） |
| 返回 | `Ok(())`（通常阻塞直到用户中断） |
| 错误 | Dashboard 内部连 Admin/RPC 失败时自己处理（推断：循环重试而非立刻返回） |

### 2.5 `contact-info`

| 项 | 内容 |
|---|---|
| 参数 | `--output json\|json-compact`，默认 Display |
| 调用 | `contact_info()` → 打印 `AdminRpcContactInfo` |
| 错误 | `post_init` 未就绪；socket 不存在 |

### 2.6 `set-identity`

| 项 | 内容 |
|---|---|
| 参数 | 可选 keypair 路径（缺省 stdin JSON）；`--require-tower`；`--do-not-require-vote-history`（默认**要求** vote history） |
| 调用 | 有文件 → `setIdentity(path, require_tower, require_vote_history)`；stdin → `setIdentityFromBytes(bytes, …)` |
| 副作用 | **只影响当前进程**（after_help 写明）；需能加载对应 tower / vote history |
| 错误 | canonicalize 失败；keypair 非法；缺 tower/history 且 require 为真 |

### 2.7 `set-log-filter`

| 项 | 内容 |
|---|---|
| 参数 | 位置参数 `filter`（`RUST_LOG` 语法） |
| 调用 | `setLogFilter(filter)`（**无** meta，不检查 post_init） |
| 错误 | 缺 filter 时 clap 失败 |

### 2.8 `authorized-voter`

子命令：`add [KEYPAIR]`、`remove-all`。

| 项 | 内容 |
|---|---|
| `add` 有路径 | `addAuthorizedVoter(canonical_path)` |
| `add` 无路径 | stdin keypair → `addAuthorizedVoterFromBytes` |
| `remove-all` | `removeAllAuthorizedVoters` |
| 副作用 | 仅当前进程；清空后等价于暂停投票（`vat_status` 用 keypairs 是否 empty 判断 `voting_enabled`） |

### 2.9 `plugin`

`AppSettings::SubcommandRequiredElseHelp`。

| 子命令 | Admin 方法 | 参数 | 返回 |
|---|---|---|---|
| `list` | `listPlugins` | 无 | `Vec<String>` 打印 |
| `load CONFIG` | `loadPlugin` | 插件 JSON 路径 | 插件 `name()` |
| `unload NAME` | `unloadPlugin` | 名称 | `()` |
| `reload NAME CONFIG` | `reloadPlugin` | 名称 + 新配置 | `()` |

无 Geyser 服务时 Admin 返回 `InvalidRequest("No geyser plugin service")`。`--geyser-plugin-always-enabled` 就是为了让空节点也能 `load`。

### 2.10 `staked-nodes-overrides`

| 项 | 内容 |
|---|---|
| 参数 | 必填 `PATH`（JSON `HashMap<Pubkey, u64>`） |
| 调用 | `setStakedNodesOverrides(path)` |
| 错误 | 文件读失败在服务端；格式见 `load_staked_nodes_overrides` |

### 2.11 `wait-for-restart-window`

| 项 | 内容 |
|---|---|
| 参数 | 同 exit 的 idle/delinquent/skip 开关，外加 `--identity` 监控别人 |
| 调用 | Admin：`rpcAddress`、`startProgress`、`isGeneratingSnapshots`、`contactInfo`；再对公网 RPC 做 health / leader schedule / delinquent stake |
| 返回 | 窗口到达 → `Ok`；不适合重启 → 非零退出（after_help） |
| 错误 | JSON-RPC `ErrorCode` 经 `RpcError` 传播 |

`exit --force` 以外的退出路径都会先走这里。

### 2.12 `repair-shred-from-peer`

| 项 | 内容 |
|---|---|
| 参数 | `--slot` `--shred` 必填；`--pubkey` 可选 |
| 调用 | `repairShredFromPeer(pubkey, slot, shred)` → `RepairService::request_repair_for_shred_from_peer` |
| 返回 | 只表示请求已入队，不保证 shred 到达 |

### 2.13 `repair-whitelist`

| 子命令 | 调用 | 参数 |
|---|---|---|
| `get [--output]` | `repairWhitelist` | 打印 `AdminRpcRepairWhitelist` |
| `set --whitelist PK…` | `setRepairWhitelist` | 去重后的 `Vec<Pubkey>`；空列表直接 `Ok` 不 RPC |
| `remove-all` | `setRepairWhitelist([])` | 清空 |

仅当前进程。空白名单 = 不限制 repair 对象。

### 2.14 `set-public-address`

`ArgGroup` 要求至少一个 `--tpu` / `--tpu-forwards` / `--tvu`。

分别调用 `setPublicTpuAddress`、`setPublicTpuForwardsAddress`、`setPublicTvuAddress`。repair-only 模式未发布对应端口时服务端 `internal_error`。

### 2.15 `manage-block-production`

| 项 | 内容 |
|---|---|
| 参数 | `--block-production-method`、`--transaction-structure`、`--block-production-num-workers`、`--block-production-pacing-fill-time-millis`（默认来自 `DefaultArgs`） |
| 调用 | `manageBlockProduction(method, struct, workers, pacing)` → `BankingControlMsg::Internal` |
| 错误 | workers > `BankingStage::max_num_workers()` → `invalid_params`；channel 已有切换 → `internal_error` |
| 注意 | `TransactionStructure::Sdk` 对出块无效果（实现里 warn） |

### 2.16 `blockstore purge`

Hidden。参数：位置 / `--maximum-purge-slot`。调用 `blockstorePurge(slot)`：删除 **≤ 该 slot** 的块。高危运维，默认藏起来。

### 2.17 CLI → Admin 调用表

| 调用方文件与符号 | 关系 | 被调用方 | 触发与输入 | 返回与后续 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `exit::execute` | IPC | `AdminRpc::pid` + `exit` | 非 force 先等窗口 | 打印 Exit request sent；可选等 PID 消失 | 无 pid 方法则不能 wait |
| `plugin::execute` | IPC | `list/load/unload/reloadPlugin` | 名称 / config 路径 | 打印成功 | 无 plugin 服务 |
| `set_identity::execute` | IPC | `setIdentity*` | 文件或 stdin bytes | 当前进程 identity 变 | tower/history require |
| `authorized_voter::execute` | IPC | `addAuthorizedVoter*` / `removeAll*` | 文件或 stdin | 投票人集合变 | 仅当前进程 |
| `contact_info::execute` | IPC | `contactInfo` | 无 | 格式化打印 | 需 post_init |
| `set_log_filter::execute` | IPC | `setLogFilter` | filter 字符串 | logger 立即变 | 不需 post_init |
| `repair_shred_from_peer::execute` | IPC | `repairShredFromPeer` | pubkey/slot/shred | 入队 repair | 需 post_init |
| `repair_whitelist::execute` | IPC | `repairWhitelist` / `setRepairWhitelist` | pubkey 列表 | 热改 Arc\<RwLock\> | 仅当前进程 |
| `set_public_address::execute` | IPC | `setPublicTpu*` / `setPublicTvuAddress` | `SocketAddr` | 改 ClusterInfo 广告 | repair-only 失败 |
| `manage_block_production::execute` | IPC | `manageBlockProduction` | method/workers/pacing | BankingStage 换调度 | channel 忙 |
| `blockstore::execute` | IPC | `blockstorePurge` | max slot | 删 CF 数据 | 不可逆 |
| `staked_nodes_overrides::execute` | IPC | `setStakedNodesOverrides` | JSON 路径 | QoS 权重变 | 解析失败 |
| `wait_for_restart_window::execute` | IPC + HTTP | 多个 Admin + `RpcClient` | idle/delinquent | 阻塞直到窗口 | 健康检查失败则非零退出 |
| `monitor::execute` | 读 Admin/RPC | `Dashboard::run` | 2s 刷新 | TUI | 节点挂了循环失败 |

---

## 3. Admin RPC

### 3.1 传输与生命周期

| 项 | 内容 |
|---|---|
| 服务启动 | `admin_rpc_service::run(ledger_path, metadata)`，线程名 `solAdminRpc`，event loop `solAdminRpcEl`（3 worker） |
| 路径 | Unix：`ledger_path.join("admin.rpc")`；Windows：`\\.\pipe\{ledger_filename}-admin.rpc` |
| 客户端 | `connect(ledger_path)` → jsonrpc IPC `gen_client::Client` |
| 元数据 | `AdminRpcRequestMetadata`：`validator_exit`、`start_progress`、`authorized_voter_keypairs`、`post_init`、可选 `rpc_to_plugin_manager_sender` |
| 守卫 | `with_post_init`：`post_init` 仍为 `None` → `invalid_params("Retry once validator start up is complete")` |

`run`/`init` 在 `execute` 里**先** `admin_rpc_service::run`，**后** `Validator::new_with_exit` 填 `post_init`。因此启动早期只有 `exit` / `pid` / `startProgress` / `setLogFilter` 这类不依赖 post_init 的方法安全可用。

### 3.2 `AdminRpc` 方法清单

实现：`AdminRpcImpl`。jsonrpc 名字见 `#[rpc(name = "...")]`。

| RPC name | Rust 方法 | 参数 | 返回 | 需 post_init | 谁调用 | 错误 / 副作用 |
|---|---|---|---|---|---|---|
| `exit` | `exit` | meta | `()` | 否（snapshot 可选） | `exit::execute` | 异步停机；timeout 后 `process::exit(0)` |
| `pid` | `pid` | meta | `u32` | 否 | `exit` 等待 | 无 |
| `reloadPlugin` | `reload_plugin` | name, config_file | `BoxFuture<()>` | 否，但要 plugin sender | `plugin reload` | 无 geyser 服务 → InvalidRequest |
| `unloadPlugin` | `unload_plugin` | name | `BoxFuture<()>` | 同上 | `plugin unload` | 同上；oneshot 等待 manager |
| `loadPlugin` | `load_plugin` | config_file | `BoxFuture<String>` | 同上 | `plugin load` | 返回插件名；覆盖已有名应失败（help：用 reload） |
| `listPlugins` | `list_plugins` | 无 | `BoxFuture<Vec<String>>` | 同上 | `plugin list` | 无服务 → 错误 |
| `rpcAddress` | `rpc_addr` | meta | `Option<SocketAddr>` | 读 metadata 上的 rpc | `wait-for-restart-window` | `None` = 没开 JSON-RPC |
| `setLogFilter` | `set_log_filter` | filter: String | `()` | 否 | `set-log-filter` | 立即改全局 logger |
| `startTime` | `start_time` | meta | `SystemTime` | 否 | 监控 | 进程启动时间 |
| `startProgress` | `start_progress` | meta | `ValidatorStartProgress` | 否 | 监控 / 窗口 | 枚举见 [02](02-运行入口与生命周期.md) |
| `addAuthorizedVoter` | `add_authorized_voter` | keypair_file | `()` | 否（改 keypairs lock） | `authorized-voter add` | 读文件失败 |
| `addAuthorizedVoterFromBytes` | `add_authorized_voter_from_bytes` | keypair: Vec\<u8\> | `()` | 否 | stdin 路径 | 字节非法 |
| `removeAllAuthorizedVoters` | `remove_all_authorized_voters` | 无 | `()` | 否 | `remove-all` | 清空后不再投票 |
| `setIdentity` | `set_identity` | keypair_file, require_tower, require_vote_history | `()` | 是 | `set-identity` | 缺 tower/history |
| `setIdentityFromBytes` | `set_identity_from_bytes` | bytes, 两 require | `()` | 是 | stdin | 同上 |
| `setStakedNodesOverrides` | `set_staked_nodes_overrides` | path | `()` | 是 | CLI | JSON 失败 |
| `contactInfo` | `contact_info` | 无 | `AdminRpcContactInfo` | 是 | `contact-info` | gossip/tpu/tvu/rpc 等地址 |
| `validatorAdmissionTicketStatus` | `vat_status` | 无 | `AdminRpcValidatorAdmissionTicketStatus` | 是 | 运维查 VAT | 缺 epoch vote accounts → internal_error |
| `selectActiveInterface` | `select_active_interface` | IpAddr | `()` | 是 | 多网卡（无独立 CLI 子命令） | `Node` 未初始化 / switch 失败 |
| `repairShredFromPeer` | `repair_shred_from_peer` | pubkey?, slot, shred_index | `()` | 是 | CLI | 只入队 |
| `repairWhitelist` | `repair_whitelist` | 无 | `AdminRpcRepairWhitelist` | 是 | CLI get | |
| `setRepairWhitelist` | `set_repair_whitelist` | Vec\<Pubkey\> | `()` | 是 | CLI set | 写 `Arc<RwLock<HashSet>>` |
| `setPublicTpuAddress` | `set_public_tpu_address` | SocketAddr | `()` | 是 | CLI | 未发布 TPU QUIC → internal_error |
| `setPublicTpuForwardsAddress` | `set_public_tpu_forwards_address` | SocketAddr | `()` | 是 | CLI | 同上 forwards |
| `setPublicTvuAddress` | `set_public_tvu_address` | SocketAddr | `()` | 是 | CLI | 未发布 TVU UDP |
| `manageBlockProduction` | `manage_block_production` | method, TransactionStructure, workers, pacing | `()` | 是 | CLI | workers 过大 / channel 忙 |
| `isGeneratingSnapshots` | `is_generating_snapshots` | 无 | `bool` | 要 snapshot_controller | wait-for-restart-window | controller 不可用 → invalid_params |
| `blockstorePurge` | `blockstore_purge` | maximum_purge_slot | `()` | 是 | hidden CLI | 删块 |

`selectActiveInterface` 没有对应 clap 子命令（当前 `main` 未挂）。推断：预留给多网卡运维工具或未来 CLI。

### 3.3 返回结构（运维可见字段）

`AdminRpcContactInfo`：`id, gossip, tvu, serve_repair_quic, tpu, tpu_quic, tpu_forwards, tpu_vote, rpc, rpc_pubsub, serve_repair, last_updated_timestamp, shred_version`。

`AdminRpcValidatorAdmissionTicketStatus`：vote account、是否在投、当前 epoch VAT 成员与 stake、下一 epoch VAT 失败原因。

---

## 4. JSON-RPC（按模块分组）

文件 `rpc/src/rpc.rs` 极大，**不要按行抄方法体**。公开契约是五个 `#[rpc]` 模块 + `JsonRpcRequestProcessor` 上的同名实现函数。注册在 `rpc/src/rpc_service.rs`：

```text
io.extend_with(rpc_minimal::MinimalImpl.to_delegate());
if full_api {
    io.extend_with(rpc_bank::BankDataImpl.to_delegate());
    io.extend_with(rpc_accounts::AccountsDataImpl.to_delegate());
    io.extend_with(rpc_accounts_scan::AccountsScanImpl.to_delegate());
    io.extend_with(rpc_full::FullImpl.to_delegate());
}
```

`full_api` 来自 `--full-rpc-api` → `JsonRpcConfig.full_api`。谁调用：`solana` CLI、`rpc-client`、交易所/索引器、`wait-for-restart-window` 里的 `RpcClient`。

通用错误：`rpc-client-api/src/custom_error.rs` 的 `RpcCustomError`（§9）。参数校验失败用 jsonrpc `invalid_params`。Bank 选择走 `RpcContextConfig.commitment` / `min_context_slot`。

### 4.1 `rpc_minimal`（始终注册）

实现：`MinimalImpl`；处理器函数在 `JsonRpcRequestProcessor`。

| JSON-RPC name | 处理器符号 | 参数 | 返回 | 错误 |
|---|---|---|---|---|
| `getBalance` | `get_balance` | pubkey, `RpcContextConfig?` | `RpcResponse<u64>` | 非法 pubkey |
| `getEpochInfo` | （impl 内读 bank） | config? | epoch/slot/blockHeight | |
| `getGenesisHash` | `get_genesis_hash` | 无 | `String` | |
| `getHealth` | `get_health` | 无 | `"ok"` | 落后超过 `health_check_slot_distance` → `NodeUnhealthy`（-32005） |
| `getIdentity` | `get_identity` | 无 | `RpcIdentity` | |
| `getSlot` | `get_slot` | config? | `Slot` | `MinContextSlotNotReached` |
| `getBlockHeight` | `get_block_height` | config? | `u64` | 同上 |
| `getHighestSnapshotSlot` | （packager/snapshot） | 无 | `RpcSnapshotSlotInfo` | `NoSnapshot`（-32008） |
| `getTransactionCount` | `get_transaction_count` | config? | `u64` | |
| `getVersion` | 版本宏 | 无 | `RpcVersionInfo` | |
| `getVoteAccounts` | `get_vote_accounts` | `RpcGetVoteAccountsConfig?` | current/delinquent | 源码 TODO：仅为 `wait-for-restart-window` 留在 minimal，将来可挪走 |
| `getLeaderSchedule` | （epoch schedule） | slot?, config? | `Option<RpcLeaderSchedule>` | 同上 TODO |

`getHealth` 可被 `disable_health_check`（测试）跳过。`skip_preflight_health_check` 只影响 `sendTransaction` 预检，不影响 `getHealth`。

### 4.2 `rpc_bank`（需 full_api）

| JSON-RPC name | 处理器符号 | 参数 | 返回 | 错误 |
|---|---|---|---|---|
| `getMinimumBalanceForRentExemption` | `get_minimum_balance_for_rent_exemption` | data_len | `u64` | |
| `getInflationGovernor` | `get_inflation_governor` | commitment? | governor | |
| `getInflationRate` | `get_inflation_rate` | 无 | `RpcInflationRate` | |
| `getEpochSchedule` | `get_epoch_schedule` | 无 | `EpochSchedule` | |
| `getSlotLeader` | `get_slot_leader` | config? | pubkey 字符串 | |
| `getSlotLeaders` | `get_slot_leaders` | start, limit | `Vec<Pubkey>` | limit 过大 |
| `getAgGenesisCert` | `get_ag_genesis_cert` | 无 | `Option<WireBlockCertMessage>` | Alpenglow genesis 证书；无则为 None |
| `getBlockProduction` | （leader 生产统计） | config? | `RpcBlockProduction` | |

### 4.3 `rpc_accounts`（需 full_api）

| JSON-RPC name | 处理器符号 | 参数 | 返回 | 错误 |
|---|---|---|---|---|
| `getAccountInfo` | `get_account_info` | pubkey, `RpcAccountInfoConfig?` | `RpcResponse<Option<UiAccount>>` | 非法 pubkey；编码失败 |
| `getMultipleAccounts` | `get_multiple_accounts` | pubkeys, config? | 账户数组 | 超过 `max_multiple_accounts` |
| `getBlockCommitment` | `get_block_commitment` | slot | `RpcBlockCommitment` | |
| `getTokenAccountBalance` | `get_token_account_balance` | pubkey, commitment? | UiTokenAmount | 非 token 账户 |
| `getTokenSupply` | `get_token_supply` | mint, commitment? | UiTokenAmount | |

### 4.4 `rpc_accounts_scan`（需 full_api；重扫描）

这些方法扫索引/全账户，受 `scan_results_limit_bytes`、`account_indexes` include/exclude 约束。

| JSON-RPC name | 处理器符号 | 参数 | 返回 | 错误 |
|---|---|---|---|---|
| `getProgramAccounts` | `get_program_accounts` | program_id, config? | 账户列表或 keyed | `ScanError`（-32012）；key 被 exclude → -32010 |
| `getLargestAccounts` | `get_largest_accounts` | config? | 最大账户 | 有缓存路径 |
| `getSupply` | `get_supply` | config? | 供应 | |
| `getTokenLargestAccounts` | `get_token_largest_accounts` | mint, commitment? | 最大 token 账户 | 需 token 索引 |
| `getTokenAccountsByOwner` | `get_token_accounts_by_owner` | owner, filter, config | token 账户 | filter 非法 |
| `getTokenAccountsByDelegate` | `get_token_accounts_by_delegate` | delegate, filter, config | token 账户 | 同上 |

### 4.5 `rpc_full`（需 full_api；交易与区块）

历史类方法先 `check_if_transaction_history_enabled`：未开 `--enable-rpc-transaction-history` → `TransactionHistoryNotAvailable`（-32011）。

| JSON-RPC name | 处理器符号 | 参数 | 返回 | 错误 |
|---|---|---|---|---|
| `getInflationReward` | `get_inflation_reward` | addresses, config? | 每地址奖励 | 奖励期未结束 → -32017 |
| `getClusterNodes` | ClusterInfo | 无 | `Vec<RpcContactInfo>` | |
| `getRecentPerformanceSamples` | 性能采样环 | limit? | samples | |
| `getSignatureStatuses` | `get_signature_statuses` | signatures, searchHistory? | 状态数组 | |
| `getMaxRetransmitSlot` | `get_max_retransmit_slot` | 无 | `Slot` | |
| `getMaxShredInsertSlot` | `get_max_shred_insert_slot` | 无 | `Slot` | |
| `requestAirdrop` | faucet | pubkey, lamports, config? | signature | 无 `faucet_addr` 则不可用 |
| `sendTransaction` | `_send_transaction` | 编码交易, config? | signature 字符串 | 预检失败 -32002；验签 -32003；不健康 |
| `simulateTransaction` | 模拟执行 | 交易, config? | `RpcSimulateTransactionResult` | 预编译 -32006 |
| `minimumLedgerSlot` | `minimum_ledger_slot` | 无 | `Slot` | 账本空 |
| `getBlock` | `get_block` | slot, `RpcBlockConfig?` | `Option<UiConfirmedBlock>` | `BlockCleanedUp` / `BlockNotAvailable` / `SlotSkipped` / `BlockStatusNotAvailableYet`；可回源 Bigtable |
| `getBlockTime` | `get_block_time` | slot | `Option<UnixTimestamp>` | 同上 |
| `getBlocks` | `get_blocks` | start, end?, commitment | `Vec<Slot>` | 范围过大 |
| `getBlocksWithLimit` | `get_blocks_with_limit` | start, limit, commitment | `Vec<Slot>` | |
| `getTransaction` | `get_transaction` | signature, config? | `Option<EncodedConfirmedTransaction>` | history 未开；版本不支持 -32015 |
| `getSignaturesForAddress` | `get_signatures_for_address` | address, config? | 签名列表 | |
| `getFirstAvailableBlock` | `get_first_available_block` | 无 | `Slot` | |
| `getLatestBlockhash` | `get_latest_blockhash` | config? | `RpcBlockhash` + lastValidBlockHeight | |
| `isBlockhashValid` | `is_blockhash_valid` | blockhash, config? | `RpcResponse<bool>` | |
| `getFeeForMessage` | 算费 | encoded message, config? | `RpcResponse<Option<u64>>` | 消息非法 |
| `getStakeMinimumDelegation` | `get_stake_minimum_delegation` | config? | `RpcResponse<u64>` | |
| `getRecentPrioritizationFees` | `get_recent_prioritization_fees` | addresses? | 近期优先费 | |

`getBlock` 调用链（代表性）：HTTP → `FullImpl::get_block` → `JsonRpcRequestProcessor::get_block` → `check_if_transaction_history_enabled` → `check_is_at_least_confirmed` → `blockstore.get_rooted_block` 或 Bigtable → encode。slot 大于 `max_complete_transaction_status_slot` → `BlockStatusNotAvailableYet`。

### 4.6 JSON-RPC 调用关系表

| 调用方 | 关系 | 被调用方 | 输入 | 返回 | 错误 / 副作用 |
|---|---|---|---|---|---|
| `rpc_service` 线程 `solJsonRpcSvc` | 注册 | `MinimalImpl` 等 `to_delegate()` | HTTP JSON | JSON | CORS Any；`max_request_body_size` |
| `FullImpl::sendTransaction` | 调用 | `_send_transaction` → `SendTransactionService` | 原始交易 | signature | 写入 TPU 通道；不在此函数里入块 |
| `FullImpl::getBlock` | 调用 | `JsonRpcRequestProcessor::get_block` | slot + 编码 | Ui 块 | 可能读 Bigtable |
| `wait_for_restart_window` | HTTP 客户端 | `getHealth` / leader schedule / vote accounts | 本机 rpc_addr | 窗口判断 | 落后则不退出 |
| `solana` CLI（仓库 `cli/`） | HTTP | 几乎全部 full API | 用户 argv | stdout | 不持有 Bank |

Header `x-bigtable: disabled` 会让该请求用 `clone_without_bigtable()` 的 processor，避免某次查询打到 GCP。

---

## 5. PubSub WebSocket

| 项 | 内容 |
|---|---|
| 地址 | `rpc_addrs.1` = `rpc_port + 1` |
| 服务 | `PubSubService` 线程 `solRpcPubSub` |
| 配置 | `PubSubConfig`：`enable_block_subscription`、`enable_vote_subscription`、`max_active_subscriptions`、队列容量、worker/notification 线程 |
| 谁调用 | web3.js / RPC websocket 客户端 |
| 谁生产通知 | `RpcSubscriptions`（runtime/replay 在 root/slot/账户变化时推） |

两套 trait（同一组方法名）：

1. `RpcSolPubSub`：jsonrpc `pubsub` 宏，subscribe 参数带 `Subscriber<T>`，由框架推送。
2. `RpcSolPubSubInternal`：普通 `#[rpc(name = "accountSubscribe")]`，返回 `SubscriptionId`，便于单测 `IoHandler`。

| JSON-RPC name | 参数 | 通知负载 | 开关 / 错误 |
|---|---|---|---|
| `accountSubscribe` / `Unsubscribe` | pubkey, `RpcAccountInfoConfig?` | `RpcResponse<UiAccount>` | 非法 pubkey；订阅数达上限 |
| `programSubscribe` / `Unsubscribe` | program_id, `RpcProgramAccountsConfig?` | `RpcResponse<RpcKeyedAccount>` | 同上 |
| `logsSubscribe` / `Unsubscribe` | `RpcTransactionLogsFilter`, config? | `RpcLogsResponse` | filter：all / allWithVotes / mentions |
| `signatureSubscribe` / `Unsubscribe` | signature, config? | `RpcSignatureResult` | 确认后通常自动结束（实现细节见 rpc_pubsub） |
| `slotSubscribe` / `Unsubscribe` | 无 | `SlotInfo` | |
| `slotsUpdatesSubscribe` / `Unsubscribe` | 无 | 更细的 slot 更新 | 流量大 |
| `blockSubscribe` / `Unsubscribe` | filter, config? | 编码块 | **需** `enable_block_subscription`，且通常要开交易历史 |
| `voteSubscribe` / `Unsubscribe` | 无 | 投票通知 | **需** `enable_vote_subscription` |
| `rootSubscribe` / `Unsubscribe` | 无 | rooted slot | |
| `getVersion` | 无 | 版本 | PubSub 端口上也提供 |

Unsubscribe 一律：`id: SubscriptionId` → `Result<bool>`（false = 未知 id）。

队列：`queue_capacity_items` / `queue_capacity_bytes`。满时丢通知而不是阻塞 replay（推断：否则会把共识热路径卡住；具体 drop 策略见 `rpc_subscription_tracker.rs`）。

---

## 6. Geyser 插件 trait

Crate：`geyser-plugin-interface`。动态库必须导出 C 函数 `_create_plugin`，返回 `GeyserPlugin` 实现。配置 JSON 必须含 `libpath`。

谁调用：`geyser-plugin-manager` 在账户更新、slot 状态、交易落块、Gossip ContactInfo 变化时回调。谁实现：外部 .so（本仓库只给接口）。

`type Result<T> = Result<T, GeyserPluginError>`。

### 6.1 `GeyserPlugin` 方法

| 方法 | 参数 | 返回 | 默认 | 何时调用 |
|---|---|---|---|---|
| `setup_logger` | `&'static dyn Log`, `LevelFilter` | `Result<()>` | Ok | load/reload 第一次，先于其它回调 |
| `name` | 无 | `&'static str` | 必实现 | `listPlugins` / load 返回值 |
| `on_load` | config_file, is_reload | `Result<()>` | Ok | 加载；读 JSON |
| `on_unload` | 无 | `()` | 空 | 卸载前清理 |
| `update_account` | `ReplicaAccountInfoVersions`, slot, is_startup | `Result<()>` | Ok | **deprecated 4.3.0** |
| `update_account_from_snapshot` | account, slot | `Result<()>` | 转调 deprecated | 启动从 snapshot 灌账户 |
| `update_account_for_bank` | account, slot, bank_id | `Result<()>` | 转调 deprecated | 交易执行中账户变 |
| `notify_end_of_startup` | 无 | `Result<()>` | Ok | snapshot 账户回放结束 |
| `update_slot_status` | slot, parent, `SlotStatus` | `Result<()>` | Ok | processed/confirmed/rooted/dead |
| `update_bank_status` | 含 bank_id 的 slot 状态 | `Result<()>` | 转调 slot 版本 | 分叉感知 |
| `notify_transaction` | `ReplicaTransactionInfoVersions`, slot | `Result<()>` | Ok | 执行后（含 meta） |
| `notify_transaction_for_bank` | 同上 + bank_id | `Result<()>` | 转调 | |
| `notify_entry` | `ReplicaEntryInfoVersions` | `Result<()>` | Ok | entry 级 |
| `notify_entry_for_bank` | + bank_id | `Result<()>` | 转调 | |
| `notify_block_footer` | footer 版本 | `Result<()>` | Ok | 块尾 |
| `notify_block_metadata` | `ReplicaBlockInfoVersions` | `Result<()>` | Ok | 块元数据 |
| `notify_block_metadata_for_bank` | + bank_id | `Result<()>` | 转调 | |
| `notify_contact_info` | gossip 联系人 | `Result<()>` | Ok | CRDS ContactInfo 变 |
| `notify_contact_info_removed` | pubkey bytes | `Result<()>` | Ok | 节点从 CRDS 消失 |
| `notify_deshred_transaction` | `ReplicaDeshredTransactionInfoVersions` | `Result<()>` | Ok | **执行前**，shred 拼出交易 |
| `notify_entry_update_parent` / `notify_deshred_update_parent` | parent 修正 | `Result<()>` | Ok | 分叉父槽更正 |

开关（插件返回 false 则节点跳过昂贵回调，默认 false 除特别注明）：

- `account_data_notifications_enabled`
- `account_data_snapshot_notifications_enabled`
- `transaction_notifications_enabled`
- `entry_notifications_enabled`
- `block_footer_notifications_enabled`
- `contact_info_notifications_enabled`
- `deshred_transaction_notifications_enabled`
- `deshred_transaction_alt_resolution_enabled`（ALT 用 rooted bank 解析；失败则 `loaded_addresses = None`）

### 6.2 版本枚举（ABI 演进）

| 枚举 | 变体 | 用途 |
|---|---|---|
| `ReplicaAccountInfoVersions` | V0_0_1 / V2（+txn_signature）/ V3（+`SanitizedTransaction`） | 账户 |
| `ReplicaTransactionInfoVersions` | V1 / V2（+index）/ V3（VersionedTx + message_hash） | 执行后交易 |
| `ReplicaDeshredTransactionInfoVersions` | V1 / V2（+completed data set shred 范围） | 执行前交易 |
| `SlotStatus` | Processed / Confirmed / Rooted / Dead(error) | slot 生命周期 |

插件必须 `match` 全部变体，否则将来加版本会编译失败——这是接口演进策略。

### 6.3 `GeyserPluginError`

`ConfigFileOpenError`、`ConfigFileReadError`、`AccountsUpdateError`、`SlotStatusUpdateError`、`TransactionUpdateError`、`Custom`。Admin `loadPlugin` 把这些映射成 JSON-RPC 错误字符串（oneshot `Result`）。

### 6.4 调用表

| 调用方 | 关系 | 被调用方 | 触发 | 返回 | 错误 / 副作用 |
|---|---|---|---|---|---|
| plugin manager `load` | `dlopen` + `_create_plugin` | 插件 `on_load` | CLI `--geyser-plugin-config` 或 Admin load | `Result<()>` | 失败则该插件不可用；启动路径可能中止（待确认是否 fail-fast） |
| AccountsDb / Bank 提交 | 回调 | `update_account_for_bank` | 账户 lamports/data 变 | `Result<()>` | 插件错误应记录，不应回滚 Bank（推断：通知失败不得影响共识） |
| Replay / Banking | 回调 | `notify_transaction*` | 交易执行完 | | 含 `TransactionStatusMeta` |
| Window / deshred | 回调 | `notify_deshred_transaction` | shred 拼成 entry | | **无** status meta |
| Gossip | 回调 | `notify_contact_info*` | CRDS ContactInfo | | 与 JSON-RPC `getClusterNodes` 同源数据 |
| Admin RPC | channel `GeyserPluginManagerRequest` | load/unload/reload | 运维 CLI | oneshot | 无 manager → InvalidRequest |

---

## 7. Gossip CRDS 与 Protocol

### 7.1 谁调用谁

| 方向 | 符号 | 说明 |
|---|---|---|
| 出站 | `cluster_info.rs` 组装 `Protocol`，UDP 发出 | push 主动扩散；pull 用 Bloom `CrdsFilter` 请求缺失值 |
| 入站 | `deserialize_protocol` → 验签 `CrdsValue::verify` → `Crds` 表 upsert | 失败丢包 / 记 metrics |
| 应用方 | TVU repair、snapshot 哈希选择、duplicate shred、RPC `getClusterNodes` | 读 `ClusterInfo` |

载荷上限：`MAX_CRDS_OBJECT_SIZE = 928`；Push 包 payload ≤ `PACKET_DATA_SIZE - 44`。

### 7.2 传输枚举 `Protocol`（`gossip/src/protocol.rs`，`pub(crate)`）

| 变体 | 参数 | 返回（对端） | 错误 |
|---|---|---|---|
| `PullRequest` | `CrdsFilter`, 调用者 `CrdsValue`（通常是自己的 ContactInfo） | `PullResponse` | Bloom 过大、wallclock 非法 |
| `PullResponse` | from `Pubkey`, `Vec<CrdsValue>` | 写入本地 CRDS | 验签失败丢弃 |
| `PushMessage` | from `Pubkey`, `Vec<CrdsValue>` | 可能 `PruneMessage` | 重复 push 记 duplicate |
| `PruneMessage` | from, `PruneData`（pubkey, prunes, signature, destination, wallclock） | 对端从 push set 删边 | 签名/destination 不符 |
| `PingMessage` / `PongMessage` | ping-pong token | 保活、探测 NAT | token 不匹配忽略 |

`PruneData` 必须由 `pubkey` 签名，且 `destination` 是预期接收者，防止伪造剪枝。

### 7.3 `CrdsValue`

```text
struct CrdsValue {
    signature: Signature,  // 对 CrdsData 的签名
    data: CrdsData,
    hash: Hash,            // 不在线上；deserialize 后重算 sha256(signature||data)
}
```

`Signable`：`pubkey()` 来自 data 内的节点公钥；`verify()` 失败则不得入库。

`CrdsValueLabel`：同一 pubkey 下按类型索引的键：`Vote(ix, pk)`、`LowestSlot(pk)`、`EpochSlots(ix, pk)`、`DuplicateShred(ix, pk)`、`SnapshotHashes(pk)`、`ContactInfo(pk)`，以及两个 Restart*（已弃用但仍有 label）。

### 7.4 `CrdsData` 变体（`gossip/src/crds_data.rs`）

| 变体 | 活跃？ | 内容 | 谁写 | 谁读 | sanitize |
|---|---|---|---|---|---|
| `ContactInfo(ContactInfo)` | 是 | gossip/TPU/TVU/RPC 地址、shred_version | 本节点周期更新 | 全网发现、Admin `contactInfo`、Geyser | 校验地址 |
| `Vote(VoteIndex, Vote)` | 是 | Tower 风格 vote 的 gossip 副本 | 投票路径 | 其它节点看最近投票 | index < 32（`OLD_MAX_VOTES`） |
| `LowestSlot(u8, LowestSlot)` | 是 | 节点声称的最低 slot | 本节点 | 修复/剪枝参考 | u8 必须为 0 |
| `EpochSlots(EpochSlotsIndex, EpochSlots)` | 是 | 已有 slots 位图 | 本节点 | repair 找谁有块 | index < 255 |
| `DuplicateShred(DuplicateShredIndex, DuplicateShred)` | 是 | 重复 shred 证据 | 检测重复时 | 共识/duplicate handler | index < `MAX_DUPLICATE_SHREDS` |
| `SnapshotHashes(SnapshotHashes)` | 是 | 全量/增量快照哈希 | packager | bootstrap 选下载源 | |
| `LegacyContactInfo` 等 Legacy* | 否 | Deprecated | 不得发送 | `sanitize` → `InvalidValue` | |
| `AccountsHashes` / `Version` / `NodeInstance` | 否 | Deprecated | 同上 | 同上 | |
| `RestartLastVotedForkSlots` / `RestartHeaviestFork` | 标记 Deprecated | 重启协调 | 旧路径 | sanitize 仍调用内层 sanitize | 新实现不要依赖 |

谁调用入库：`Crds` 的 insert，route 为 `GossipRoute::{LocalMessage, PullRequest, PushMessage}`。本地插入不经过网络验签路径但仍有 sanitize。

错误：`SanitizeError::ValueOutOfBounds` / `InvalidValue`；签名失败不进入 CRDS。过期 wallclock（`MAX_WALLCLOCK`）在 protocol 层拒绝。

---

## 8. votor-messages

Crate 守门：`#![cfg(feature = "agave-unstable-api")]`。给 **所有 Alpenglow 客户端** 一个共同编码，不只是 agave 进程内部。

谁发送：本节点 `votor` 在重放/出块后产生 `Vote`，BLS 签名后经 `votor-transport` QUIC 发出。谁接收：对等 Votor 端点 → `bls-sigverify` / `bls-cert-verify` → `votor` event loop。

### 8.1 核心类型

| 类型 | 文件 | 字段 / 变体 | 作用 |
|---|---|---|---|
| `Block` | `consensus_message.rs` | `slot`, `block_id: Hash` | Alpenglow 块身份 |
| `Vote` | `vote.rs` | `Notarize` / `Finalize` / `Skip` / `NotarizeFallback` / `SkipFallback` / `Genesis` | 单节点投票 |
| `VoteMessage` | `consensus_message.rs` | `vote`, `signature: BLSSignature`, `rank: u16`, `stake: NonZero<u64>` | 带 BLS 与委员会 rank |
| `Certificate` | `certificate.rs` | `cert_type`, 聚合 `signature`, `bitmap` | 多节点聚合 |
| `CertificateType` | `certificate.rs` | `Finalize(Slot)`、`FinalizeFast(Block)`、`Notarize(Block)`、`NotarizeFallback(Block)`、`Skip(Slot)`、`Genesis(Block)` | 阈值：多数 60%，FastFinalize 80%，Genesis 用 `GENESIS_VOTE_THRESHOLD` |
| `ConsensusMessage` | `consensus_message.rs` | `Vote(VoteMessage)` \| `Certificate(Certificate)` | 逻辑消息 |
| `VersionedWireConsensusMessage` | `wire.rs` | 版本 + `shred_version` + 扁平 tag | **线上**实际发送 |
| `DecodedWireConsensusMessage` | `wire.rs` | `UnverifiedVoteMessage` \| `UnverifiedCertificate` | 收包后先比 shred_version，避免误封禁 |
| `BLS_KEYPAIR_DERIVE_SEED` | `b"alpenglow"` | 从 identity 派生 BLS 密钥 | 必须保持一致否则证书对不上 |

签名载荷必须包含 `shred_version`（`get_vote_payload_to_sign`）：同集群才能验过。证书本身不带 shred_version 字段，但验证时用本地 shred_version 重建 vote payload；不过线包装了外层 `shred_version` 做快速过滤，避免不同集群节点互相 ban。

`Vote::slot()` / `block_id()`：Finalize/Skip 只有 slot；Notarize/Genesis 带 `block_id`。

### 8.2 调用表

| 调用方 | 关系 | 被调用方 | 输入 | 返回 | 错误 / 副作用 |
|---|---|---|---|---|---|
| `votor` 事件循环 | 构造 | `Vote::new_notarization_vote(block)` 等 | `Block` 或 `Slot` | `Vote` | 无 |
| 发送路径 | 签名 | `get_vote_payload_to_sign` + BLS | vote + shred_version | `VoteMessage` | 无 BLS 密钥则不能发 |
| `votor-transport` | 编码 | `VersionedWireConsensusMessage` | `ConsensusMessage` | 字节 | 超 MTU 应分包（实现于 transport） |
| 接收路径 | 解码 | `DecodedWireConsensusMessage` | 字节 + 本地 shred_version | Unverified* | shred 不匹配：丢弃且**不** ban |
| `bls-sigverify` | 验签 | `VoteMessage` | Unverified vote | 已验证 `VoteMessage` | 失败可 ban 发送者（wire.rs 注释） |
| 聚合器 | 构造 | `Certificate` / `CertificateType::threshold` | 多份 vote + bitmap | `ConsensusMessage::Certificate` | 不足阈值不能当证书 |
| RPC `getAgGenesisCert` | 读 | 已存 genesis 证书 | 无 | `Option<WireBlockCertMessage>` | 迁移完成前可能 None |

`VerifiedVoterSlotsSender`（`votor-messages/src/lib.rs`）：验证后把 `(Pubkey, Vec<Slot>)` 送给其它组件（例如 replay 看谁投了哪些槽）。

---

## 9. 错误码对照

### 9.1 CLI / Admin

| 场景 | 码 / 类型 | 消息要点 |
|---|---|---|
| clap 非法 argv | clap `ErrorKind`，进程非零 | 不进 `commands::Error` |
| `ledger.lock` | `exit(1)` | Unable to lock directory |
| 无 `admin.rpc` | `RpcError::Client` | path does not exist |
| 启动未完成 | jsonrpc `invalid_params` | Retry once validator start up is complete |
| 无 Geyser 服务 | `InvalidRequest` | No geyser plugin service |
| workers 过多 | `invalid_params` | exceeds maximum allowed |
| 热切换出块忙 | `internal_error` | Banking stage already switching |
| repair-only 改广告地址 | `internal_error` | 地址未发布 |

### 9.2 JSON-RPC `RpcCustomError`（`rpc-client-api`）

与 web3.js `errors.ts` 同步（文件头注释）。

| 常量 | 码 | 变体 |
|---|---|---|
| `BLOCK_CLEANED_UP` | -32001 | `BlockCleanedUp` |
| `SEND_TRANSACTION_PREFLIGHT_FAILURE` | -32002 | 预检失败，`data` 带 simulate 结果 |
| `TRANSACTION_SIGNATURE_VERIFICATION_FAILURE` | -32003 | |
| `BLOCK_NOT_AVAILABLE` | -32004 | |
| `NODE_UNHEALTHY` | -32005 | `getHealth` / send 预检 |
| `TRANSACTION_PRECOMPILE_VERIFICATION_FAILURE` | -32006 | |
| `SLOT_SKIPPED` | -32007 | |
| `NO_SNAPSHOT` | -32008 | |
| `LONG_TERM_STORAGE_SLOT_SKIPPED` | -32009 | Bigtable 无该槽 |
| `KEY_EXCLUDED_FROM_SECONDARY_INDEX` | -32010 | |
| `TRANSACTION_HISTORY_NOT_AVAILABLE` | -32011 | 未开 history |
| `SCAN_ERROR` | -32012 | |
| `TRANSACTION_SIGNATURE_LEN_MISMATCH` | -32013 | |
| `BLOCK_STATUS_NOT_AVAILABLE_YET` | -32014 | status 尚未写完 |
| `UNSUPPORTED_TRANSACTION_VERSION` | -32015 | |
| `MIN_CONTEXT_SLOT_NOT_REACHED` | -32016 | |
| `EPOCH_REWARDS_PERIOD_ACTIVE` | -32017 | |
| `SLOT_NOT_EPOCH_BOUNDARY` | -32018 | |
| `LONG_TERM_STORAGE_UNREACHABLE` | -32019 | Bigtable 挂了 |
| `FILTER_TRANSACTION_NOT_FOUND` | -32020 | |
| `NO_SLOT_HISTORY` | -32021 | |

### 9.3 Geyser / Gossip / Votor

- Geyser：`GeyserPluginError` 枚举，不进 JSON-RPC 公网。
- Gossip：sanitize / 验签失败 = 丢包，不是给客户端的错误。
- Votor：shred_version 不匹配 = 静默丢弃；BLS 失败 = 可惩罚发送者。

---

## 10. 源码阅读建议顺序

1. `validator/src/main.rs` 的 `match` — 所有人类入口。
2. 任选一个 Admin 子命令（建议 `exit/mod.rs`）对照 `admin_rpc_service.rs` 的 trait + `impl`。
3. `admin_rpc_service.rs`：`with_post_init`、`run`、`connect`、`admin_rpc_path`。
4. `rpc/src/rpc_service.rs` 注册段（约 `extend_with`）→ `rpc.rs` 里五个 `pub mod rpc_*` 的 **trait 定义**（不要先读几千行 processor）。
5. `rpc/src/rpc_pubsub.rs` 的 `RpcSolPubSub` / `RpcSolPubSubInternal`。
6. `GeyserPlugin` trait：旧 `geyser-plugin-interface/src/geyser_plugin_interface.rs` 已移除（接口拆为外部 crate `agave-geyser-plugin-interface`）；仓内对应阅读点是 `geyser-plugin-host/src/lib.rs:116 GeyserPluginHost`。
7. `gossip/src/protocol.rs` 的 `Protocol` → `crds_data.rs` 的 `CrdsData` → `crds_value.rs` 的签名。
8. `votor-messages/src/{vote,certificate,consensus_message,wire}.rs`。
9. 回到 [07](07-配置体系与环境依赖.md) 看 `--full-rpc-api` / `--rpc-port` / Geyser config 如何打开这些面。

测试（静态对照，未运行）：各 `commands/*/mod.rs` 的 `verify_args_struct_by_command_*`；`admin_rpc_service.rs` 底部 `TestValidatorWithAdminRpc`；`rpc.rs` 内对 `MinimalImpl`/`FullImpl` 的 `MetaIoHandler` 单测；`rpc_pubsub.rs` 的 `IoHandler` 订阅测试。

---

## 11. 重新实现检查清单

必须保持的契约：

1. **子命令集合**与 `cli::app` + `main` match 一致；默认子命令是 `run`；`blockstore` 默认 hidden。
2. **Admin RPC** 走 ledger IPC，方法名与 §3.2 的 `#[rpc(name)]` 一致；启动完成前 `with_post_init` 失败信息稳定，方便脚本重试。
3. **JSON-RPC**：无 `full_api` 只有 minimal 12 个方法；full 再挂 bank/accounts/scan/full。错误码与 `RpcCustomError` 数字一致（web3.js 依赖）。
4. **PubSub** 在 `rpc_port+1`；`blockSubscribe`/`voteSubscribe` 默认拒绝直到配置打开。
5. **Geyser**：`_create_plugin` + `GeyserPlugin`；版本枚举可扩展；插件错误不得回滚共识（实现时应隔离）。
6. **CRDS**：`CrdsValue` 必须签名；废弃变体 sanitize 失败；`ContactInfo` / `SnapshotHashes` / `Vote` / `EpochSlots` / `DuplicateShred` / `LowestSlot` 为活跃集。
7. **Votor**：`Vote` 六种 + `CertificateType` 六种；线上用带 `shred_version` 的 versioned wire；阈值 60%/80% 与 `certificate.rs` 一致；BLS seed `b"alpenglow"`。
8. **验收**：对空 ledger 调 `contact-info` 应因无 socket 失败；节点 `Running` 后 `contact-info` 打印 pubkey 与端口；`getHealth` 在落后时返回 -32005；未开 history 时 `getBlock` 返回 -32011。

可以替换：clap → 其它 CLI；JSON-RPC 框架 → 其它 HTTP JSON 库（方法名与错误码不变）；Geyser 用进程内 Rust trait 而不用 `dlopen`（教学实现可以，生产要保持热加载）。不可替换：Admin 与公网 RPC 混端口；把 BLS 证书改成 JSON-RPC 推送作为唯一共识通道。
