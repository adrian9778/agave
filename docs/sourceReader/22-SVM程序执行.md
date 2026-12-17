# 22 SVM 程序执行

> 状态：已复核（HEAD 对齐）
> 基准提交：`cce236efca337cc2cc1590503a9ff66304c11878`
> 复核日期：2026-12-17（对照 `adrian @ cce236efca337cc2cc1590503a9ff66304c11878` 重核）
> 上一版基准：`a949e797668070e5493bca693c5f1e9fced8b161`
> 工作区：clean
> 源码范围：`svm/src/**`、`svm-callback/`、`svm-feature-set/`、`svm-log-collector/`、`svm-measure/`、`svm-timings/`、`svm-type-overrides/`、`program-runtime/src/**`（含 `program-cache/` 子目录）、`syscalls/`、`transaction-context/`、`precompiles/`、`builtins/`、`programs/system`、`programs/vote`、`programs/bpf_loader`、`programs/compute-budget`、`programs/zk-elgamal-proof`、`compute-budget/`、`compute-budget-instruction/`、`unified-scheduler-pool/`（`execute_batch` 衔接）、`runtime/src/transaction_execution.rs`、`runtime/src/account_saver.rs`、`runtime/src/bank.rs`（SVM 回调与 commit）、`svm-conformance/`、`svm/tests/**`
> 生成方式：源码、测试、配置与部署资产静态分析（未运行测试）
> 交叉链接：[05-核心业务流程与调用链.md](05-核心业务流程与调用链.md)、[13-TPU交易处理流水线.md](13-TPU交易处理流水线.md)、[21-Runtime与Bank.md](21-Runtime与Bank.md)

## 快速摘要

### 架构总览（模块与依赖）

SVM（Solana Virtual Machine）是验证节点里**真正执行一笔已验签交易**的层。它不负责收包、验签、出块或分叉选择；那些分别在 [13](13-TPU交易处理流水线.md)、[05](05-核心业务流程与调用链.md)、[21](21-Runtime与Bank.md)。SVM 的职责是：把一批 sanitized 交易变成「账户变更 + 日志 + CU 消耗 + 成功/失败状态」，再交给 `Bank` 决定写回 AccountsDB 还是只扣手续费。

依赖方向必须保持：

```text
unified-scheduler-pool / BankingStage / ReplayStage
        ↓
runtime::Bank::load_and_execute_transactions / execute_batch
        ↓
svm::TransactionBatchProcessor          ← 批编排、加载、执行、批内回滚视图
        ↓
program-runtime::InvokeContext          ← 指令栈、CU 计量、builtin / SBF 分派
        ↓
transaction-context::TransactionContext ← 账户借用、指令 trace、return data
        ↓
syscalls + solana_sbpf::EbpfVm          ← SBF 程序的宿主能力
        ↑
programs/{system,vote,bpf_loader,compute-budget}  ← 作为 Builtin 注册进缓存
precompiles/{ed25519,secp256k1,secp256r1}         ← 由 Bank 回调验证，不进 VM
```

真实类型名是 `TransactionBatchProcessor`（`svm/src/transaction_processor.rs`），口语里常叫 TransactionProcessor。它持有全局 `ProgramCache`、每块预填的 builtin 缓存、`SysvarCache` 和本 epoch 的 `ProgramRuntimeEnvironment`。账户从 `Bank`（实现 `TransactionProcessingCallback`）读出，经批内 `AccountLoader` 去重；程序 ELF 经 `program_loader::load_program_with_pubkey` 编译后进缓存。

内置程序（builtin）是 native Rust 函数，由 `builtins::BUILTINS` 注册，owner 为 `native_loader`。SBF 程序是链上 ELF，owner 为某个 BPF loader；执行时先走 loader 的 builtin 入口，再由 `program-runtime/src/vm.rs:execute` 创建 `EbpfVm`。预编译程序（ed25519 / secp256k1 / secp256r1）既不是 builtin 也不是 SBF：`InvokeContext::process_message` 发现 `is_precompile` 后走 `Bank::process_precompile`。

### 核心调用序列（逐步逻辑）

代表性功能选的是：**统一调度器或 BankingStage 提交一批交易后，SVM 加载账户、加载程序、执行指令，再由 Bank 按成功/失败写回或回滚。** 理由：这是 `agave-validator` 出块与重放共用的执行内核；`svm/tests/integration_test.rs:svm_integration` 用同一入口覆盖转账、nonce、批内账户复用、all-or-nothing 与 drop-on-failure。

1. 上游把交易排成 `TransactionBatch`：TPU 路径见 [13](13-TPU交易处理流水线.md)，TVU 重放与调度器路径见 [05](05-核心业务流程与调用链.md)。统一调度器 `unified-scheduler-pool/src/lib.rs:DefaultTaskHandler::handle` 对单笔交易构造 `TransactionBatchWithIndexes`，调用 `runtime/src/transaction_execution.rs:execute_batch`。
2. `execute_batch` → `Bank::load_execute_and_commit_transactions_with_pre_commit_callback`（`runtime/src/bank.rs`）。重放侧 `pre_commit_callback` 是 `get_first_error`：批里第一笔错误会取消整批 commit。
3. `Bank::load_and_execute_transactions` 先 `check_transactions`：解析 compute budget、算手续费、检查 blockhash/nonce，产出 `Vec<TransactionCheckResult>`（即 `Result<CheckedTransactionDetails>`）。
4. 组装 `TransactionProcessingEnvironment`（blockhash、feature set、execution/deployment 两套 runtime environment、rent），调用 SVM 主入口 `TransactionBatchProcessor::load_and_execute_sanitized_transactions`。
5. 对每笔交易：**校验 nonce + 扣 fee payer** → **`load_transaction` 加载账户** → **`filter_executable_program_accounts` + `replenish_program_cache` 加载程序** → **`execute_loaded_transaction` 执行**。成功则把写账户写进 `AccountLoader` 供同批后续交易看见（SIMD-83）；失败则按配置要么整笔丢弃，要么只提交 rollback 账户（fee payer + 已推进的 nonce）。
6. `execute_loaded_transaction` 创建 `TransactionContext` 与 `InvokeContext`，调用 `InvokeContext::process_message`。顶层指令若是预编译则 `process_precompile`；否则 `process_instruction` → `process_executable_chain`，按程序 owner 分派 builtin 或 BPF loader。
7. BPF loader 在「管理指令」路径处理 deploy/upgrade/close；在「调用已部署程序」路径从缓存取出 `ProgramCacheEntryType::Loaded`，调用 `vm::execute`：序列化参数 → 创建 `EbpfVm` → `vm.execute_program` → syscall（含 CPI）→ 反序列化写回。
8. 执行后 `verify_changes` 检查租金不变量，核对 lamports 守恒。结果装进 `ProcessedTransaction::{Executed,FeesOnly,NoOp}`。
9. `Bank::commit_transactions` 用 `runtime/src/account_saver.rs:collect_accounts_to_store` 决定写哪些账户：成功写全部 writable 变更；失败/FeesOnly 只写 `RollbackAccounts`。成功部署的程序再 merge 进全局 `ProgramCache`。

### 易错点与边界条件

- **SVM 自己不写 AccountsDB。** 批内「提交」只更新 `AccountLoader` 哈希表；真正持久化在 `Bank::commit_transactions`。把 `ProcessedTransaction` 当成已上链会设计错。
- **失败交易仍可能上链。** 默认重放配置 `drop_on_failure=false`：指令失败仍提交 fee payer（已扣费）和已推进的 nonce。只有 leader 侧 `drop_on_failure` / `drop_noop_transactions` 才会把失败交易从账本里丢掉。证据：`svm_integration` 的 `drop_on_failure_batch` 与 `all_or_nothing`。
- **fee 在执行前扣除。** `validate_transaction_fee_payer` 从 fee payer 减掉 `fee_details.total_fee()`，再把扣费后的账户放进 `RollbackAccounts`。CU 耗尽或 `InstructionError` 不会退回这笔费。
- **账户缺失分两种。** fee payer 不存在 → `TransactionError::AccountNotFound`（可能 Unprocessable 或 SIMD-0290 下的 NoOp）；被调用程序账户不存在 → `ProgramAccountNotFound`，降级为 FeesOnly。普通指令账户缺失会加载成 lamports=0 的默认账户，不是加载失败。
- **CU 耗尽是 `InstructionError::ComputationalBudgetExceeded`。** `ComputeMeter::consume_checked` 在余额不足时返回该错误；SBF 侧 VM 指令计量耗尽也会变成同一类失败。`deplete_cu_meter_on_vm_failure` 打开时，非 syscall 的 VM 异常会把剩余 CU 一次扣光。
- **新部署的程序本 slot 不可见。** `DELAY_VISIBILITY_SLOT_OFFSET = 1`；`ProgramCacheForTxBatch::find` 对同 slot 刚部署的 `Loaded` 条目返回 `DelayVisibility` tombstone，调用方得到 `UnsupportedProgramId`。
- **builtin 与 SBF 走同一条 `process_executable_chain`。** 差别只在缓存条目类型：builtin 用 `EbpfVm::invoke_function` 直接调 native；SBF 由 loader 再进 `vm::execute`。`compute-budget` 程序本体是空 builtin（固定 150 CU），真正的 limit/price 在进入 SVM **之前** 由 `compute-budget-instruction` 解析。
- **批内顺序不可并行改同一账户。** SIMD-83 要求同批交易按账本顺序执行，因为后一笔可能读前一笔写过的账户。`load_and_execute_sanitized_transactions` 是串行 for 循环。
- **本任务未运行测试**；下列行为以源码与测试名交叉验证，标「待确认」的是未在本机执行的运行参数。

---

## 目录

- [1. Why：为什么执行必须独立成 SVM](#1-why为什么执行必须独立成-svm)
- [2. 给新手的执行心智模型](#2-给新手的执行心智模型)
- [3. What：模块、类型与术语](#3-what模块类型与术语)
- [4. How：从 execute_batch 到账户写回](#4-how从-execute_batch-到账户写回)
- [5. TransactionBatchProcessor 处理一批交易](#5-transactionbatchprocessor-处理一批交易)
- [6. InvokeContext 与 TransactionContext](#6-invokecontext-与-transactioncontext)
- [7. BPF loader：deploy 与 execute](#7-bpf-loaderdeploy-与-execute)
- [8. Syscall 注册与 CPI](#8-syscall-注册与-cpi)
- [9. Compute budget、手续费与执行的关系](#9-compute-budget手续费与执行的关系)
- [10. 内置程序 vs SBF 程序 vs 预编译](#10-内置程序-vs-sbf-程序-vs-预编译)
- [11. 失败路径：InstructionError、账户缺失、CU 耗尽](#11-失败路径instructionerror账户缺失cu-耗尽)
- [12. 关键调用表](#12-关键调用表)
- [13. 流程图与时序图](#13-流程图与时序图)
- [14. 测试如何证明这些行为](#14-测试如何证明这些行为)
- [15. 必须保持的契约 vs 可替换实现](#15-必须保持的契约-vs-可替换实现)
- [16. 重新实现检查清单](#16-重新实现检查清单)
- [17. 源码阅读建议顺序](#17-源码阅读建议顺序)
- [18. 源码索引](#18-源码索引)

---

## 1. Why：为什么执行必须独立成 SVM

验证节点要同时当领导者打包交易和当复制者重放别人的区块（见 [05](05-核心业务流程与调用链.md)）。两条路径的网络与调度完全不同，但**执行语义必须字节级一致**：同样的账户快照 + 同样的交易字节，必须得到同样的账户写回、同样的错误码、同样的 CU 消耗。否则分叉无法收敛。

因此执行被抽成独立 crate 边界：

1. **可单独测试。** `svm/tests/integration_test.rs` 用 `MockBankCallback` 跑完整加载/执行，不必起 Gossip、PoH 或 AccountsDB。`svm-conformance` 再把同一内核暴露成 Firedancer 对测的 FFI。
2. **可单独替换调度。** BankingStage 的消费线程、统一调度器的 `DefaultTaskHandler`、ReplayStage 的批执行，最终都落到同一个 `load_and_execute_sanitized_transactions`。调度策略可以变，执行不变量不能变。
3. **把「不可信字节码」关进沙箱。** 用户部署的 SBF 只能通过已注册 syscall 碰账户、时钟、CPI；builtin 是 native，但仍受同一套账户借用、权限升级检查和 CU 计量约束。
4. **费用与执行解耦但顺序固定。** 先解析 compute budget、先扣费，再执行。失败也收费，这是抗 DoS 的协议选择，不是实现细节。

把执行塞进 `Bank` 内部或塞进 TPU 线程会让重放与出块悄悄分叉。当前结构强制：`Bank` 提供账户与 feature set，SVM 只做纯函数式的「输入账户 → 输出账户 + 状态」。

---

## 2. 给新手的执行心智模型

先不要看 ELF 加载器。先记住四层对象和三种程序。

### 2.1 四层对象

| 层 | 真实类型 | 存活范围 | 干什么 |
|---|---|---|---|
| 批处理器 | `TransactionBatchProcessor`（`svm/src/transaction_processor.rs:TransactionBatchProcessor+0`） | 跟 `Bank` 走；`new_from(slot, epoch)` 每个 slot 克隆一份视图 | 编排一批交易，持有全局程序缓存 |
| 批内账户缓存 | `AccountLoader` | 一次 `load_and_execute_sanitized_transactions` | 避免同批重复读 AccountsDB；成功交易的写集对后续交易可见 |
| 交易上下文 | `TransactionContext` | 一笔交易 | 账户数组、指令栈、CPI trace、return data |
| 调用上下文 | `InvokeContext` | 一笔交易（包着上面那个） | CU 计量、程序缓存局部视图、syscall/builtin 入口 |

### 2.2 三种「程序」

| 种类 | owner | 怎么被调用 | 例子 |
|---|---|---|---|
| Builtin | `native_loader` | `process_executable_chain` 查缓存 `ProgramCacheEntryType::Builtin`，`EbpfVm::invoke_function` | system、vote、bpf_loader、compute-budget |
| SBF | bpf_loader / upgradeable / v4 | 先进入对应 loader builtin，再 `vm::execute` 跑 ELF | 用户合约、部分已迁移的 core BPF |
| Precompile | 自身 program id | `process_message` 短路，不进 VM | ed25519、secp256k1、secp256r1 |

### 2.3 一笔交易的四种结局

`svm/src/transaction_processing_result.rs:ProcessedTransaction`：

- `Executed`：账户加载成功并跑过指令。`execution_details.status` 仍可能是 `Err`（指令失败），此时写回用 `RollbackAccounts`。
- `FeesOnly`：账户加载失败（例如程序账户不存在），但仍能扣费、推进 nonce。
- `NoOp`：SIMD-0290/0297 下某些校验失败变成「可上链但不改状态」；leader 可用 `drop_noop_transactions` 丢掉。
- `Err(TransactionError)`（外层 `TransactionProcessingResult`）：完全不处理。`Unprocessable`、`drop_on_failure` 触发的失败、`all_or_nothing` 取消、`ProgramCacheHitMaxLimit` 都走这里。

### 2.4 小型输入输出例子

假设一笔 legacy 转账：fee payer A（有余额）、收款人 B、指令 `system_program::transfer(A→B, 1_000)`，CU limit 默认 200_000（无 compute-budget 指令时由 `DEFAULT_INSTRUCTION_COMPUTE_UNIT_LIMIT` 推导；空消息则 0，见 `compute-budget-instruction` 测试）。

1. `check_transactions` 算出 `FeeDetails` 和 `SVMTransactionExecutionBudget`。
2. `validate_transaction_fee_payer` 从 A 减去手续费，把扣费后的 A 放进 `RollbackAccounts::FeePayerOnly`。
3. `load_transaction` 加载 A、B、system program。
4. `process_message` 调 system builtin（先扣 150 CU），转 1_000 lamports。
5. `verify_changes` 通过，lamports 守恒（手续费已在执行前从 A 扣走，不进入指令层守恒——守恒比较的是 `TransactionContext` 里账户总和，fee 已反映在 A 的加载余额中）。
6. 成功：`AccountLoader` 更新 A、B；`Bank::commit_transactions` 把它们写入 AccountsDB。

若 transfer 因余额不足失败：指令返回 `InstructionError`，包装为 `TransactionError::InstructionError(0, …)`。A 的链上状态回滚到「只扣了手续费」的 `RollbackAccounts`，B 不变。

---

## 3. What：模块、类型与术语

### 3.1 Crate 地图

| Crate / 路径 | 职责 |
|---|---|
| `svm/` | 批编排。主文件 `transaction_processor.rs`、`account_loader.rs`、`program_loader.rs`，辅助模块 `transaction_balances.rs`、`transaction_commit_result.rs`、`rent_calculator.rs`、`account_overrides.rs` |
| `svm-callback/` | SVM 对上游的回调 trait：`InvokeContextCallback`、`AccountLoadCallback`、`TransactionProcessingCallback` |
| `svm-feature-set/` | SVM 独立的 feature 开关集 `SVMFeatureSet` |
| `svm-log-collector/` | 执行日志收集器 `LogCollector`（替代旧 svm 内联日志缓冲） |
| `svm-measure/` | 计时原语 `Measure` 与 `measure!` 系列宏 |
| `svm-timings/` | 执行计时分类 `ExecuteTimingType` / `ProgramTiming` / `Metrics` |
| `svm-type-overrides/` | std/futures/rand 导入的 Shuttle 可替换层（并发测试用） |
| `program-runtime/` | `InvokeContext`、`program_cache/`（`ProgramCache` 等九个子模块）、`vm::execute`、`cpi`、`deploy`、`execution_budget` |
| `transaction-context/` | `TransactionContext`、账户借用、指令帧、VM 地址空间 |
| `syscalls/` | `create_program_runtime_environment`：把宿主函数注册进 `BuiltinProgram` |
| `programs/bpf_loader` | Loader v1/v2/v3 的 native 入口：管理指令 + 调起 SBF |
| `programs/system`、`programs/vote`、`programs/compute-budget` | 对应 builtin 实现 |
| `builtins/` | `BUILTINS: &[BuiltinPrototype]`，Bank 启动时 `add_builtin` 的真相源 |
| `precompiles/` | 三条预编译验签（`Precompile`、`verify_if_precompile`） |
| `compute-budget/` | `ComputeBudget` / `ComputeBudgetLimits` 类型，re-export execution budget |
| `compute-budget-instruction/` | **进入 SVM 之前**解析 CU limit/price/heap/loaded-accounts |
| `unified-scheduler-pool/` | 调度线程调 `execute_batch`；不实现 SVM |
| `svm-conformance/` | Firedancer 对测 FFI：`sol_compat_*` |

### 3.2 `TransactionBatchProcessor` 字段

`svm/src/transaction_processor.rs`：

| 字段 | 含义 |
|---|---|
| `slot` / `epoch` | 当前 Bank 的 slot/epoch |
| `sysvar_cache` | 转发给 `InvokeContext` 的 sysvar 快照 |
| `epoch_boundary_preparation` | epoch 边界预编译下一环境 |
| `global_program_cache` | 验证节点全局程序缓存（`ProgramCache`，`program_cache/global.rs:ProgramCache+0`；不再持有 fork graph，分叉关系改在 `prune` 时以参数传入） |
| `program_runtime_environment` | 本 epoch 的 syscall 注册表 + VM Config |
| `builtin_program_ids` | 已注册 builtin 的 pubkey 集合 |
| `builtin_program_cache` | `new_from()` 时从全局缓存抽出的 builtin 快照，避免每批都 `extract` |
| `execution_cost` | syscall 单价表 `SVMTransactionExecutionCost` |

`new_from(slot, epoch)` 每个新 Bank/slot 调用一次：继承全局缓存，重置 sysvar cache，预填 builtin。`set_execution_cost` 由 Bank 在构造时写入。

### 3.3 加载结果类型

`svm/src/account_loader.rs`：

- `CheckedTransactionDetails`：上游（Bank）已经算好的 nonce 地址 + `SVMTransactionExecutionAndFeeBudgetLimits`。
- `TransactionValidationResult::{Loadable, NoOp, Unprocessable}`：fee payer / nonce 校验后。
- `TransactionLoadResult::{Loaded, FeesOnly, NoOp, Unprocessable}`：账户加载后。
- `LoadedTransaction`：账户向量、`touched_flags`、`fee_details`、`rollback_accounts`、`compute_budget`、`loaded_accounts_data_size`。
- `FeesOnlyTransaction`：`load_error` + 仍可提交的 rollback 账户。
- `NoOpTransaction`：`validation_error` + 上报用的 CU/数据上限（不扣费）。

### 3.4 程序缓存条目

`program-runtime/src/program_cache/entry.rs:56 pub enum ProgramCacheEntryType`（旧单文件 `program-runtime/src/program_cache_entry.rs` 已不存在，缓存模块拆分为 `program-runtime/src/program_cache/` 子模块；`DELAY_VISIBILITY_SLOT_OFFSET` 现定义于 `program-runtime/src/program_cache/mod.rs:17`）：

| 变体 | 含义 |
|---|---|
| `Loaded(Executable)` | 已验证（可能已 JIT 或 parrot 编译）的 SBF；编译模式选择见 `program-runtime/src/vm.rs:enable_parrot_jit` |
| `Builtin(BuiltinProgram)` | native 入口 |
| `Unloaded(env)` | 统计还在，ELF 被驱逐，下次用时重加载 |
| `FailedVerification(env)` | 当前 feature set 下验证失败的墓碑 |
| `Closed` | 关闭或从未部署；也用于 loader 的 buffer 账户 |
| `DelayVisibility` | **从不入库**；`find()` 对「已加载但尚未生效」的条目现场构造 |

`DELAY_VISIBILITY_SLOT_OFFSET = 1`：部署 slot 的下一 slot 才可见。

### 3.5 术语

- **CU（compute unit）**：执行资源的抽象计数。不是墙上时间。交易有 `compute_unit_limit`；syscall 和 builtin 按 `SVMTransactionExecutionCost` 扣费。
- **SBF / SBPF**：Solana Bytecode Format，基于 eBPF 的链上 VM ISA。当前执行引擎是 `solana_sbpf`（re-export 自 `program-runtime`）。仓库里没有可执行的 RISC-V 运行时；SBPF 版本由 feature 门控在 V0..=V3。
- **CPI（cross-program invocation）**：正在执行的程序调用另一程序。SBF 走 `sol_invoke_signed_{rust,c}`；builtin 走 `InvokeContext::native_invoke_signed`。
- **SIMD-83**：同批交易按顺序执行，写集对后续交易可见。
- **SIMD-186**：加载账户按「元数据基数 + data 长度」计入 `loaded_accounts_data_size`；LUT 另计 8248 字节。
- **SIMD-290 / 297**：无效 fee payer（blockhash 交易）或无效 nonce 可变成 NoOp 而非丢弃（重放必须处理；leader 通常 drop）。
- **SIMD-268**：CPI 栈深从 5 提到 9（`MAX_INSTRUCTION_STACK_DEPTH_SIMD_0268`）。

---

## 4. How：从 execute_batch 到账户写回

这是代表性功能的端到端调用栈。谁创建对象、谁调用谁、错误在哪一层被包装，全部落在真实符号上。

### 4.1 上游如何进入 SVM

统一调度器（重放与部分出块路径）：

1. `SchedulerPool` 里的工作线程拿到 `Task`。
2. `DefaultTaskHandler::handle`（`unified-scheduler-pool/src/lib.rs`）用 `bank.prepare_unlocked_batch_from_single_tx(transaction)` 做成单笔 `TransactionBatch`，再包成 `TransactionBatchWithIndexes { batch, transaction_indexes: [task_id] }`。
3. 调用 `runtime/src/transaction_execution.rs:execute_batch`。

`execute_batch` 做四件事，SVM 只是其中第一步：

1. `bank.load_execute_and_commit_transactions_with_pre_commit_callback(...)`，`pre_commit_callback = get_first_error`。
2. `get_transaction_costs` + `check_block_cost_limits`（块级 CU/账户限制，属于 [21](21-Runtime与Bank.md) 的 Bank 成本模型，不是 SVM 内部 CU meter）。
3. `bank_utils::find_and_send_votes` 把成功的 vote 交易转给 Replay。
4. 可选：更新 `PrioritizationFeeCache`、经 `TransactionStatusSender` 发 RPC/Geyser 状态。

BankingStage 消费路径不经过 `execute_batch`，而是 `core/src/banking_stage/consumer.rs` 直接调 `bank.load_and_execute_transactions`（细节见 [13](13-TPU交易处理流水线.md)）。两条路径在 SVM 入口处汇合。

### 4.2 Bank 包一层检查，再把回调自己传进去

`Bank::load_and_execute_transactions`（`runtime/src/bank.rs`）：

1. `check_transactions` → `check_age_and_compute_budget_limits`：从交易的 `transaction_configuration(feature_set)` 取出 CU limit / heap / loaded-accounts 上限和优先费，用 `calculate_fee_details` 算 `FeeDetails`，再用 blockhash queue 检查年龄或 nonce。成功则 `CheckedTransactionDetails::new(nonce_address, compute_budget_and_limits)`。
2. 填 `TransactionProcessingEnvironment`：`blockhash`、`feature_set.runtime_features()`、`ProgramRuntimeEnvironments::new(execution_env, deployment_env)`。deployment env 按 `slot + DELAY_VISIBILITY_SLOT_OFFSET` 所在 epoch 选取，这样本 slot 部署的程序用「它真正开始执行时」的 syscall 集来验证。
3. `self.transaction_processor.load_and_execute_sanitized_transactions(self, sanitized_txs, check_results, &processing_environment, &processing_config)`。`Bank` 同时 impl `TransactionProcessingCallback`（`get_account_shared_data` 走 AccountsDB `load_with_fixed_root`）和 `InvokeContextCallback`（epoch stake、`is_precompile` / `process_precompile`）。

`do_load_execute_and_commit_transactions_with_pre_commit_callback` 给重放用的配置是：`drop_on_failure: false`、`all_or_nothing: false`、`strict_nonce_size_check: false`、`drop_noop_transactions: false`。Leader 侧过滤策略不能用于重放，注释写在 `TransactionProcessingConfig` 上。

### 4.3 执行之后谁写盘

`Bank::commit_transactions`：

1. `collect_accounts_to_store`（`runtime/src/account_saver.rs`）：
   - `Executed` 且 `status.is_ok()`：收集 writable 且被 touch 的账户（fee payer 强制 touch）。
   - `Executed` 且失败，或 `FeesOnly`：只收集 `RollbackAccounts`。
   - `NoOp` 或外层 `Err`：不写账户。
2. `store_accounts_seq` 写入 AccountsDB（见 [21](21-Runtime与Bank.md)、[20](20-AccountsDB账户存储.md)）。
3. 成功交易里 `programs_modified_by_tx` merge 进 `global_program_cache`。
4. 更新 stakes cache、transaction status、手续费累计。
5. `create_commit_results` 把 `ProcessedTransaction` 压成 `TransactionCommitResult` 给 RPC/Geyser。

**状态变化总结：** SVM 返回的是「建议写回的账户视图」；Bank 是唯一把视图变成 AccountsDB 副作用的地方。调度器的 `*result = execute_batch(...)` 只保存 `TransactionResult<()>`（块限制或第一笔错误），详细 commit 结果走 status sender。

---

## 5. TransactionBatchProcessor 处理一批交易

主函数：`TransactionBatchProcessor::load_and_execute_sanitized_transactions`。

### 5.1 进入循环之前

1. `debug_assert_eq!(sanitized_txs.len(), check_results.len())`。长度不一致会因 `zip` 截断而产生静默少处理；测试 `test_check_results_txs_length_mismatch` 覆盖这个断言路径。
2. 按批内账户 key 总数预分配 `AccountLoader`。`AccountOverrides` 目前只用于模拟时覆盖 `SlotHistory`。
3. 可选 `BalanceCollector`（RPC 要 pre/post 余额时）。
4. `program_cache_for_tx_batch = builtin_program_cache.clone()`。若这份快照已经 `hit_max_limit`，整批立刻返回全部 `Err(ProgramCacheHitMaxLimit)`，且 `balance_collector = None`（leader 不会提交这批）。

### 5.2 对每笔交易：加载账户 → 加载程序 → 执行 → 批内 commit/rollback

循环体严格按交易在 entry 中的顺序（SIMD-83）。

#### 步骤 A：校验 nonce 与 fee payer

`validate_transaction_nonce_and_fee_payer`：

1. 若 `CheckedTransactionDetails.nonce_address` 有值：`load_transaction_account` 加载 nonce，`verify_nonce_account` 确认 owner 是 system、状态是 Initialized、存储的 durable nonce 等于消息 blockhash。权威签名且 nonce 可推进时，把账户写成下一个 `DurableNonce::from_blockhash(environment_blockhash)`。失败 → `Unprocessable(BlockhashNotFound)`。`strict_nonce_size_check` 为 true 时，长度不等于 `NonceState::size()` 也当 blockhash 无效（leader 过滤，重放关闭）。
2. 无条件 `validate_transaction_fee_payer`：加载 index 0，`update_rent_exempt_status_for_account`，`validate_fee_payer` 检查 lamports>0、账户是 System 或 Nonce、扣费后仍满足 nonce 最低租金。扣费成功后构造 `RollbackAccounts`（`FeePayerOnly` / `SameNonceAndFeePayer` / `SeparateNonceAndFeePayer`）。
3. fee payer 失败时：若 `relax_fee_payer_constraint` 且这是 blockhash 交易（非 nonce）→ `NoOp`；否则 `Unprocessable`。nonce 交易的 fee payer 失败仍丢弃（注释写明等 SIMD-0297 再统一）。

`validate_fee_payer` 把 fee payer lamports==0 也映射成 `AccountNotFound`（测试 `test_validate_fee_payer`）。

#### 步骤 B：加载交易账户

`load_transaction`：

- `Unprocessable` / `NoOp` 原样传递。
- `Loadable` → `load_transaction_accounts`。失败则 `FeesOnly { load_error, rollback_accounts, fee_details, loaded_accounts_data_size }`。

`load_transaction_accounts`：

1. 先为每张地址查找表加上 `ADDRESS_LOOKUP_TABLE_BASE_SIZE`（8248）的 SIMD-186 基数。
2. fee payer 直接使用校验阶段已加载的账户（不再读一遍）。
3. 其余账户：`instructions` sysvar 由 `construct_instructions_account` 现场构造；其余 `load_transaction_account`。不存在的普通账户变成 `AccountSharedData::default()`（lamports=0，rent_epoch=MAX），**不是错误**。
4. Loader v3 程序会额外加载 programdata 并计入 loaded size，但 programdata 缺失**不是**加载失败（程序稍后执行才会失败）。
5. 对每条指令的 `program_id`：账户必须存在，否则 `ProgramAccountNotFound`；owner 必须是 `native_loader` 或 `PROGRAM_OWNERS`（upgradeable / bpf_loader / deprecated / loader_v4），否则 `InvalidProgramForExecution`。

测试锚点：`test_load_accounts_unknown_program_id`、`test_load_transaction_accounts_program_account_no_data`、`test_load_accounts_bad_owner`、`test_load_accounts_not_executable`。

#### 步骤 C：加载程序

仅 `Loaded` 分支：

1. `filter_executable_program_accounts`：遍历消息账户 key，已在批缓存中的加 usage counter；否则若 owner 是某个 loader，产出 `ProgramToLoad`。
2. `replenish_program_cache`：循环 `ProgramCache::extract`。命中则填进 `ProgramCacheForTxBatch`；缺失则 `load_program_with_pubkey`（读账户 → 按 loader 版本切 ELF → `ProgramCacheEntry::load` 验证/编译；失败变 `FailedVerification` tombstone；账户数据非法变 `Closed` tombstone）→ `finish_cooperative_loading_task` 写回全局缓存。其它线程正在加载同一 key 时，`LoadingTaskWaiter::wait` 阻塞后重试。
3. `limit_to_load_programs` 且 assign 失败时，整批 `hit_max_limit`，返回全部 `ProgramCacheHitMaxLimit`。

`load_program_with_pubkey` 按 owner 分支（`svm/src/program_loader.rs`）：

| Loader | 账户布局 | 部署 slot |
|---|---|---|
| v1 `bpf_loader_deprecated` | 整个 data 是 ELF | 0 |
| v2 `bpf_loader` | 整个 data 是 ELF | 0 |
| v3 upgradeable | program 账户存 `programdata_address`；ELF 在 programdata 的 metadata 之后 | programdata 里的 `slot` |
| v4 | `LoaderV4State` 之后是 ELF；`Retracted` 当非法 | state.slot |

测试：`test_load_program_not_found`、`test_load_program_program_loader_v1_or_v2`、`test_load_program_program_loader_v3`、`test_replenish_program_cache_with_nonexistent_accounts`。

#### 步骤 D：执行

`execute_loaded_transaction` 详见第 6 节。返回 `ExecutedTransaction`。

#### 步骤 E：批内 commit / rollback

| 执行 status | `drop_on_failure` | 行为 |
|---|---|---|
| `Ok` | 任意 | `AccountLoader::update_accounts_for_successful_tx`（只写 writable + touched + 非「仅 invoked 非 instruction account」）；`program_cache_for_tx_batch.merge(programs_modified_by_tx)`；结果 `Executed` |
| `Err` | `true` | 不更新账户；外层 `Err(err)`，这笔不会被 Bank commit |
| `Err` | `false` | `update_accounts_for_failed_tx(rollback_accounts)`；结果仍是 `Executed`（status 为失败） |
| `FeesOnly` | `true` | 外层 `Err(load_error)` |
| `FeesOnly` | `false` | 更新 rollback 账户；结果 `FeesOnly` |
| `NoOp` | `drop_on_failure \|\| drop_noop_transactions` | 外层 `Err(validation_error)` |
| `NoOp` | 否则 | 结果 `NoOp` |

`all_or_nothing && processing_result.is_err()`：把已处理的结果改成 `CommitCancelled`，当前失败保留，剩余全部 `CommitCancelled`，立即返回且 `balance_collector = None`。

循环结束后，若本批 `loaded_missing || merged_modified`，全局缓存 `evict_using_random_selection(90%, slot)`，把占用压到 `MAX_LOADED_ENTRY_COUNT` 的 90%。

---

## 6. InvokeContext 与 TransactionContext

### 6.1 谁创建、谁持有

`execute_loaded_transaction`：

1. `mem::take` 出 `LoadedTransaction.accounts`。
2. 求和 lamports 作为守恒基线。
3. `TransactionContext::new(accounts, rent, max_instruction_stack_depth, max_instruction_trace_length, tx.num_instructions())`。
4. `TransactionAccountStateInfo::new_pre_exec` 记录每个 writable 账户的租金状态、余额、data 长度、owner。
5. 可选 `LogCollector`。
6. `InvokeContext::new(&mut transaction_context, program_cache_for_tx_batch, EnvironmentConfig { blockhash, callback: Bank, feature_set, program_runtime_environments, sysvar_cache }, log_collector, compute_budget, execution_cost)`。`compute_meter` 初值为 `compute_budget.compute_unit_limit`。
7. `invoke_context.process_message(tx, timings, &mut executed_units)`。错误 `(index, InstructionError)` 映射为 `TransactionError::InstructionError(index, err)`。
8. `drop(invoke_context)` 释放对 `TransactionContext` 的可变借用。
9. `new_post_exec` + `verify_changes`；再检查 lamports 总和，失败则 `UnbalancedTransaction`。
10. `deconstruct_transaction`：可选把 CPI trace 编成 `InnerInstructionsList`；`TransactionContext` 转成 `ExecutionRecord { accounts, return_data, touched_flags, accounts_resize_delta }`。fee payer 的 touched 强制为 true。
11. 成功才填 `AccountsDeltas`；失败时 `accounts_deltas = None`。
12. `programs_modified_by_tx = program_cache_for_tx_batch.drain_modified_entries()`。

### 6.2 TransactionContext 是什么

`transaction-context/src/transaction.rs`。一笔交易期间的共享状态：

- `accounts: Rc<TransactionAccounts>`：消息里每个 key 对应一个可借用账户。重复出现的账户在指令层用 `index_in_transaction` 去重，避免别名写。
- `instruction_stack` / `instruction_trace`：栈深受 `max_instruction_stack_depth` 限制；trace 长度受 `max_instruction_trace_length` 限制。超出 → `InstructionError::CallDepth` 或 trace 超限错误。测试：`test_instruction_stack_height`、`test_max_instruction_trace_length_top_level`、`test_max_instruction_trace_length_cpi`。
- `return_data_bytes` + `TransactionFrame`：ABI v2 下还给 SBF 一块 return-data / CPI scratchpad 的 VM 地址。
- `push` / `pop`：进入/离开一条指令。`InvokeContext::push` 额外禁止「非直接递归」的重入（`ReentrancyNotAllowed`）。

账户借用：`try_borrow_instruction_account` 失败 → `InstructionError`（`AccountBorrowFailed` 等）。测试 `transaction-context/src/transaction_accounts.rs:test_missing_account`、`test_invalid_borrow`。

### 6.3 InvokeContext 如何跑一条消息

`process_message`：

1. `prepare_top_level_instructions`：按消息把每条顶层指令的账户 meta、data（`Cow::Borrowed` 指向交易字节）、program 下标写入 trace。
2. 按序对每条指令：
   - `is_precompile(program_id)`（转发 `InvokeContextCallback`，Bank 里查 `precompiles::is_precompile`）为真 → `process_precompile`：push 栈帧，`callback.process_precompile(data, 全部指令 data)`，pop。预编译**不消耗** `compute_units_consumed` 累加器里的 VM CU（该变量保持 0），但交易仍受整体 limit 约束于其它指令。
   - 否则 `process_instruction`：`push` → `process_executable_chain` → 无论成功失败都 `pop`（`.and(self.pop())`，保证栈平衡）。

`process_executable_chain`：

1. 看当前指令程序账户的 owner：
   - `native_loader` → builtin id = 程序自己的 pubkey。
   - 某个 BPF loader → builtin id = **loader** 的 pubkey（所以用户程序调用会先进入 loader）。
   - 其它 → `UnsupportedProgramId`。
2. 在 `program_cache_for_tx_batch.find(builtin_id)` 里取 `Builtin` 的 function registry，查找 Murmur3("entrypoint") = `0x71E3CF81`。
3. 清空 return data，打 `program_invoke` 日志。
4. 放一个不会被使用的空 `MemoryMapping`，`EbpfVm::new` + `invoke_function`。
5. 成功打 `program_success`；`SyscallError` 若 downcast 成 `InstructionError` 则原样返回，否则 `ProgramFailedToComplete`。
6. `compute_units_consumed = pre_remaining - post_remaining`。
7. 若 builtin_id == program_id（纯 builtin 指令）且成功且消耗 0 CU → `BuiltinProgramsMustConsumeComputeUnits`。这是强制 builtin 必须声明基础 CU 的不变量。

### 6.4 CPI

两条入口最终都到 `process_instruction`：

- SBF：`syscalls/src/cpi.rs` 的 `SyscallInvokeSignedRust` / `SyscallInvokeSignedC` → `program-runtime/src/cpi.rs:cpi_common`。先扣 `invoke_units`，翻译 VM 里的 `Instruction` 与 `AccountInfo`，`check_authorized_program`（禁止 CPI 进预编译和某些 loader 管理路径），`prepare_next_cpi_instruction`，同步 caller→callee 账户，调用 `process_instruction`，返回前再 callee→caller 写回。
- Builtin：`native_invoke_signed(instruction, signer_seeds)`。用调用者 program id 和 seeds 派生 PDA（**不能**把任意钱包变成 signer），再 `prepare_next_cpi_instruction`。BPF loader 的 `DeployWithMaxDataLen` 用它 CPI 进 system program 创建 programdata。

`prepare_next_cpi_instruction` 强制：callee 的 writable/signer 不能超出 caller 已有权限或 PDA 派生签名，否则 `PrivilegeEscalation`；未知账户 `MissingAccount`。测试：`program-runtime/src/invoke_context.rs:1961 test_native_invoke_signed_instruction_account_limit`、`:1978 test_native_invoke_signed_with_valid_pda_signer`、`:2001 test_native_invoke_signed_with_invalid_seeds`、`program-runtime/src/cpi.rs:1728 test_translate_instruction`、`:1772 test_translate_signers`、`:1810 test_translate_accounts_rust`、`:1874 test_translate_accounts_v2`（原 `program-test/tests/cpi.rs` 集成测试已随 program-test crate 删除）。

---

## 7. BPF loader：deploy 与 execute

文件：`programs/bpf_loader/src/lib.rs`。同一个 `Entrypoint` 服务三个 program id：`bpf_loader_deprecated`、`bpf_loader`、`bpf_loader_upgradeable`（`builtins::BUILTINS` 里三次 `solana_bpf_loader_program::Entrypoint::register`）。

### 7.1 入口分流 `process_instruction_inner`

看**正在执行的程序账户**的 owner（注意：这是 loader 自己被调用，还是用户程序被调用）：

1. owner == `native_loader`：**管理指令**。
   - 目标是 upgradeable loader：扣 `UPGRADEABLE_LOADER_COMPUTE_UNITS = 2370`，`process_loader_upgradeable_instruction`。
   - 目标是 v2 loader：扣 570 CU，返回 `UnsupportedProgramId`（「BPF loader management instructions are no longer supported」）。
   - 目标是 deprecated loader：扣 1140 CU，同样拒绝管理指令。
2. 否则：**程序调用**。`program_cache_for_tx_batch.find(program_id)`：
   - `FailedVerification` / `Closed` / `DelayVisibility` → 日志 "Program is not deployed"，`UnsupportedProgramId`。
   - `Loaded(executable)` → `vm::execute(executable, invoke_context, &executor)`。
   - 其它 → `UnsupportedProgramId`。

这意味着：调用一个刚在本 slot `DeployWithMaxDataLen` 的程序会失败（DelayVisibility）；调用未部署、验证失败或已 close 的程序同样失败。测试：`svm/tests/integration_test.rs` 的 `program_cache_loaderv3_update_tombstone`、`program_cache_create_account`；`programs/bpf_loader` 的 `test_bpf_loader_invoke_main`。

### 7.2 Upgradeable loader 管理指令

`process_loader_upgradeable_instruction` 反序列化 `UpgradeableLoaderInstruction`：

| 指令 | 作用 | 关键检查 |
|---|---|---|
| `InitializeBuffer` | buffer 从未初始化 → `Buffer { authority }` | 账户尚未初始化 |
| `Write { offset, bytes }` | 把 ELF 片段写入 buffer | 权威签名、buffer 可变、不越界 |
| `DeployWithMaxDataLen { max_data_len }` | 从 buffer 部署新程序 | 见下 |
| `Upgrade` | 用新 buffer 替换已有 programdata | 权威、programdata 派生地址、租金 |
| `SetAuthority` / `SetAuthorityChecked` | 改 upgrade/buffer 权威 | 旧权威签名；Checked 还要新权威签名 |
| `Close` | 关闭 buffer / program / programdata，lamports 退回 | 不能在仍被引用时关掉 programdata |
| `ExtendProgram` / `ExtendProgramChecked` | 扩大 programdata | `MINIMUM_EXTEND_PROGRAM_BYTES` |

#### DeployWithMaxDataLen 逐步逻辑

账户约定（代码里 `check_number_of_instruction_accounts(8)`）：0 payer、1 programdata、2 program、3 buffer、4 rent sysvar、5 clock sysvar、7 authority。

1. program 必须是 `Uninitialized`、够大、租金豁免。
2. buffer 可写、owner 是 loader、状态 `Buffer`、权威匹配且已签名、含非空 ELF。
3. `max_data_len >= buffer ELF 长度`，且最终 programdata 大小 ≤ `MAX_PERMITTED_DATA_LENGTH`。
4. programdata 地址必须是 `find_program_address([program_id], loader)`。
5. 把 buffer 的 lamports 抽到 payer（buffer 随后会被截断）。
6. `native_invoke_signed(system_instruction::create_account(...), seeds=[program_id, bump])` 创建 programdata，owner 为 loader。
7. `deploy_program!` 宏 → `program-runtime/src/deploy.rs:deploy_program`：
   - `morph_into_deployment_environment`：从 deployment env 克隆 Config，`reject_broken_elfs = true`，可选禁用 V0/V1/V2，**不注册** `sol_alloc_free_`。
   - `Executable::load` + `verify::<RequisiteVerifier>`。失败 → `InvalidAccountData`。
   - 向批缓存 `store_modified_entry` 一个 **`Unloaded`** 条目（不是立即 `Loaded`）。可见性仍受 delay 约束。
8. 把 ELF 从 buffer 拷到 programdata，buffer 截成空；program 写成 `Program { programdata_address }` 并 `set_executable(true)`。

`Upgrade` 类似，但不创建账户，而是覆盖已有 programdata，并 `deploy_program!` 替换缓存条目。测试：`test_bpf_loader_upgradeable_deploy_with_max_data_len`、`test_bpf_loader_upgradeable_upgrade`、`test_program_usage_count_on_upgrade`。

v1/v2 的「把 ELF 直接写进 program 账户」部署路径在当前入口已被拒绝；链上遗留的 v1/v2 程序仍可通过「程序调用」分支执行（`program_loader` 仍能从整账户 data 加载 ELF）。

### 7.3 `vm::execute`：一次 SBF 调用

`program-runtime/src/vm.rs:execute`：

1. 按 feature 决定是否 direct mapping、是否调整虚拟地址空间。
2. `serialization::serialize_parameters` 把当前 `InstructionContext` 的账户编成 VM 输入（对齐/非对齐由 loader 决定；deprecated loader 非对齐）。
3. `set_memory_context`：rodata / stack / heap / 账户区域。heap 大小来自交易的 `compute_budget.heap_size`。
4. `create_vm!` 宏：先按 32KiB 页收取 `heap_cost`（`calculate_heap_cost`），再从 thread-local `MEMORY_POOL` 取 stack/heap。
5. `vm.registers[1] = MM_INPUT_START`，`registers[2] = instruction_data_offset`。
6. `vm.execute_program(executable, PreferJit, call_frames)`。调试器 feature 下改 Interpreted。
7. 归还 pool；记录 interpreter/jit 统计。
8. 日志 `Program {id} consumed {used} of {limit} compute units`。
9. `ProgramResult::Ok(status)` 且 status != `SUCCESS`：把 u64 转成 `InstructionError`（程序 `return err`）。
10. `ProgramResult::Err`：syscall 错误尽量还原成 `InstructionError`；AccessViolation 映射成更具体的账户写保护错误；`deplete_cu_meter_on_vm_failure` 时非 syscall 故障扣光剩余 CU。
11. 成功则反序列化参数，把 lamports/data/owner 写回 `TransactionContext`。

---

## 8. Syscall 注册与 CPI

### 8.1 谁在何时注册

`syscalls/src/lib.rs:create_program_runtime_environment(feature_set, compute_budget, reject_deployment_of_broken_elfs, debugging_features)` 返回 `ProgramRuntimeEnvironment`（`Arc<BuiltinProgram<InvokeContext>>`）。

Bank / TransactionBatchProcessor 在 epoch 开始（以及 epoch 边界准备）时调用它，得到 execution 与 deployment 两套环境。`ProgramRuntimeEnvironments` 把二者配对：执行用当前 epoch 的注册表；部署用「程序真正生效那个 epoch」的注册表（可能是下一个 epoch）。

`BuiltinProgram::new_loader(Config { ... })` 后逐个 `Foo::register(&mut result, "sol_...")`。`register_feature_gated_function!` 按 `SVMFeatureSet` 决定是否注册。`gen-syscall-list` 的 build.rs 扫描这些 `register` 调用生成 syscall 列表，改函数名必须同步改生成器。

### 8.2 注册表（当前源码）

**始终注册：**

| 符号名 | 实现 | 作用 |
|---|---|---|
| `abort` | `SyscallAbort` | 程序 abort |
| `sol_panic_` | `SyscallPanic` | panic 文件名/行号 |
| `sol_log_` / `sol_log_64_` / `sol_log_pubkey` / `sol_log_compute_units_` / `sol_log_data` | logging 模块 | 日志；消耗 CU |
| `sol_create_program_address` / `sol_try_find_program_address` | PDA | 派生地址 |
| `sol_sha256` / `sol_keccak256` | hasher | 哈希 |
| `sol_secp256k1_recover` | recover |  |
| `sol_get_clock_sysvar` 等 | sysvar 模块 | 读缓存的 sysvar |
| `sol_memcpy_` / `memmove_` / `memset_` / `memcmp_` | mem_ops | 重叠检查失败 → `CopyOverlapping` |
| `sol_get_processed_sibling_instruction` / `sol_get_stack_height` |  | CPI 内省 |
| `sol_set_return_data` / `sol_get_return_data` |  | 返回数据，上限 `MAX_RETURN_DATA` |
| `sol_invoke_signed_c` / `sol_invoke_signed_rust` | CPI | 见第 6.4 节 |

**Feature 门控：**

| Feature 字段 | 符号 |
|---|---|
| `blake3_syscall_enabled` | `sol_blake3` |
| `enable_sha512_syscall` | `sol_sha512` |
| `curve25519_syscall_enabled` | `sol_curve_validate_point` / `group_op` / `multiscalar_mul` |
| `enable_bls12_381_syscall` | `sol_curve_decompress` / `sol_curve_pairing_map` |
| `!disable_fees_sysvar` | `sol_get_fees_sysvar` |
| `last_restart_slot_sysvar` | `sol_get_last_restart_slot` |
| `!reject_deployment_of_broken_elfs` | `sol_alloc_free_`（**部署环境故意不注册**） |
| `enable_alt_bn128_syscall` | `sol_alt_bn128_group_op` |
| `enable_big_mod_exp_syscall` | `sol_big_mod_exp` |
| `enable_poseidon_syscall` | `sol_poseidon` |
| `remaining_compute_units_syscall_enabled` | `sol_remaining_compute_units` |
| `enable_alt_bn128_compression_syscall` | `sol_alt_bn128_compression` |
| `get_sysvar_syscall_enabled` | `sol_get_sysvar` |
| `enable_get_epoch_stake_syscall` | `sol_get_epoch_stake` |

SBPF 版本：`disable_sbpf_v0_execution` 且未 `reenable_sbpf_v0_execution` 时 min=V3，否则 min=V0；max 固定 V3。

测试：`syscalls/src/lib.rs` 大量 `test_syscall_*`；`test_sol_alloc_free_registration`、`test_sol_big_mod_exp_registration` 断言 feature 与部署检查如何改变注册集。`svm-conformance/src/syscall.rs` 的 `test_sol_log`、`test_sol_memset`、`test_sol_panic_surfaces_error` 走 FFI 对测。

### 8.3 翻译与计量

Syscall 实现通过 `translate_type` / `translate_slice` 把 VM 地址变成宿主引用；对齐失败 → `SyscallError::UnalignedPointer`。几乎每个 syscall 先扣 `syscall_base_cost` 再扣工作量（哈希按字节、曲线按运算类型）。`ComputeMeter::consume_checked` 失败 → `InstructionError::ComputationalBudgetExceeded`，作为 `EbpfError::SyscallError` 冒泡到 `vm::execute`。

---

## 9. Compute budget、手续费与执行的关系

这里有**三层**，不要混成一个 crate。

### 9.1 交易想要多少 CU：`compute-budget-instruction`

在进入 SVM **之前**，`Bank::check_age_and_compute_budget_limits` 调用交易的 `transaction_configuration(feature_set)`，底层是 `compute-budget-instruction/src/instructions_processor.rs:process_compute_budget_instructions`。

它扫描消息里发给 compute-budget program id 的指令，`ComputeBudgetInstructionDetails::sanitize_and_convert_to_compute_budget_limits` 得到 `ComputeBudgetLimits { updated_heap_bytes, compute_unit_limit, compute_unit_price, loaded_accounts_bytes }`。

契约（测试 `test_process_instructions`）：

- 没有 compute-budget 指令、也没有其它指令：`compute_unit_limit = 0`。
- 有普通指令但没设 limit：默认每条非 builtin 指令 `DEFAULT_INSTRUCTION_COMPUTE_UNIT_LIMIT = 200_000`，builtin 另有 SIMD-170 上限 `MAX_BUILTIN_ALLOCATION_COMPUTE_UNIT_LIMIT = 3_000`（过滤器在 `builtin_programs_filter.rs`）。
- `SetComputeUnitLimit` 超过 `MAX_COMPUTE_UNIT_LIMIT = 1_400_000` 时被夹紧到最大值。
- `RequestHeapFrame` 必须在 `[MIN_HEAP_FRAME_BYTES, MAX_HEAP_FRAME_BYTES]`（32KiB..256KiB）且 1KiB 对齐。
- 重复同类 compute-budget 指令是错误（`DuplicateInstruction`）。

优先费：`compute_unit_price * compute_unit_limit` 微 lamports，向上取整到 lamports（`get_prioritization_fee`）。这只影响排队与 `FeeDetails`，不增加 VM 里的 CU。

### 9.2 类型与单价：`compute-budget` crate + `execution_budget`

`compute-budget/src/compute_budget.rs:ComputeBudget` 是 `SVMTransactionExecutionBudget`（限制）和 `SVMTransactionExecutionCost`（单价）的扁平视图，方便测试与 `program-test`。

真正进 SVM 的是 `SVMTransactionExecutionAndFeeBudgetLimits { budget, loaded_accounts_data_size_limit, fee_details }`。`TransactionBatchProcessor.execution_cost` 是节点级单价表（hash、CPI、曲线……），由 `set_execution_cost` 注入；交易级 limit 在 `LoadedTransaction.compute_budget`。

Heap：默认 `HEAP_LENGTH`（32KiB）。额外 32KiB 页收 `DEFAULT_HEAP_COST = 8` CU（`calculate_heap_cost`）。

### 9.3 链上 compute-budget 程序：几乎是空操作

`programs/compute-budget/src/lib.rs`：

```text
declare_process_instruction!(Entrypoint, DEFAULT_COMPUTE_UNITS /* 150 */, |_invoke_context| Ok(()))
```

执行期这条指令只消耗 150 CU、什么都不做。Limit/price 已经在 sanitizing 阶段生效。把它做成 builtin 是为了让消息里的指令有合法 program id，并能走同一套「builtin 必须消耗 CU」检查。

### 9.4 手续费何时扣、扣多少

1. `Bank` 用 `solana_fee::calculate_fee` / `calculate_fee_details`（签名数、优先费、feature）得到 `FeeDetails`。
2. SVM `validate_fee_payer` **先扣费**，再执行。
3. 执行失败：写回的是扣费后的 fee payer（加已推进 nonce），不是执行前快照。
4. `NoOp` 的 `fee_details` 是 0（`ProcessedTransaction::fee_details`）。
5. 加载期 `loaded_accounts_data_size` 超过交易自己的 limit → `MaxLoadedAccountsDataSizeExceeded`，变 FeesOnly（仍扣费）。

`program-test/tests/compute_units.rs`（`overflow_compute_units`、`max_compute_units`）已随 program-test crate 删除。现行 CU 回归：SVM conformance `svm/src/conformance/txn/harness.rs:430 test_execute_txn_cu_avail_choke_execution` 把可用 CU 掐死，断言执行失败。

---

## 10. 内置程序 vs SBF 程序 vs 预编译

### 10.1 Builtin 注册真相源

`builtins/src/lib.rs:BUILTINS`（Bank 启动时遍历，feature 未激活的跳过）：

| name | program_id | register_fn | 基础 CU |
|---|---|---|---|
| `solana_system_program` | system | `system_processor::Entrypoint::register` | 150 |
| `solana_vote_program` | vote | `vote_processor::Entrypoint::register` | 2_100（BLS PoP 另加 34_500） |
| `solana_bpf_loader_program` | bpf_loader_deprecated | bpf_loader `Entrypoint` | 管理 1_140 / 调用走 VM |
| `solana_bpf_loader_program` | bpf_loader | 同上 | 管理 570 |
| `solana_bpf_loader_upgradeable_program` | bpf_loader_upgradeable | 同上 | 管理 2_370 |
| `compute_budget_program` | compute_budget | compute-budget `Entrypoint` | 150 |
| `zk_token_proof_program` | 需 `zk_token_sdk_enabled` | zk token proof |  |
| `zk_elgamal_proof_program` | 需 `zk_elgamal_proof_program_enabled` | zk elgamal proof |  |

`TransactionBatchProcessor::add_builtin` 把 `ProgramCacheEntry`（`Builtin` 变体）写入全局缓存和 builtin 批缓存。`declare_process_instruction!` 宏把「先扣固定 CU，再跑闭包」包装成 sbpf builtin function。

`STATELESS_BUILTINS` 当前为空数组。Core BPF 迁移配置在非 `dev-context-only-utils` 下全是 `None`；生产路径仍是 native builtin。

### 10.2 System 与 Vote 做什么

System（`programs/system/src/system_processor.rs`）：`CreateAccount` / `CreateAccountWithSeed` / `Assign` / `Transfer` / `Allocate` 以及 nonce 的 initialize/advance/withdraw/authorize。创建账户时检查签名、租金、地址是否已被占用、是否试图写 sysvar。测试名即行为清单：`test_create_account`、`test_transfer_lamports`、`test_create_already_in_use`、`test_nonce_*`。

Vote（`programs/vote/src/vote_processor.rs`）：初始化、授权、withdraw、`TowerSync`、commission、v4 状态与 BLS PoP。`is_alpenglow_migration_succeeded` 或 `deprecate_legacy_vote_ixs` 时拒绝旧 vote 指令。测试：`test_tower_sync_rejected_after_alpenglow_migration_succeeds`、`test_vote_process_instruction`、大量 `vote_state` 状态机测试。共识语义见 [16](16-共识Votor与Alpenglow.md)；本篇只关心它作为 SVM builtin 被调用。

### 10.3 对比表

| | Builtin | SBF | Precompile |
|---|---|---|---|
| 代码在哪 | 验证节点二进制 | 链上账户 ELF | 验证节点二进制 |
| 进入路径 | `process_executable_chain` → `invoke_function` | 先 loader builtin，再 `vm::execute` | `process_precompile`，不进 VM |
| 缓存类型 | `ProgramCacheEntryType::Builtin` | `Loaded` / tombstones | 不进 ProgramCache |
| 计量 | 宏里固定 CU + 额外 `consume_checked` | 每条 SBF 指令 + syscall 单价 + heap 页 | 不走 ComputeMeter（费用仍按交易签名/CU limit 在外层收） |
| 能否 CPI 出去 | `native_invoke_signed` | `sol_invoke_signed_*` | 否 |
| 部署 | `add_builtin` | loader 指令 + delay visibility | 创世/feature |

### 10.4 预编译

`precompiles/src/lib.rs:PRECOMPILES`：secp256k1、ed25519、secp256r1，均 `feature: None`（始终启用）。`Bank::process_precompile` 调 `Precompile::verify`。输入是本条指令 data + **整笔交易所有指令 data**（ed25519 等按偏移去别的指令里取消息字节）。失败变成 `InstructionError`（由 `PrecompileError` 转换）。测试：`test_ed25519`、`test_secp256k1`、`test_secp256r1`、`test_ed25519_malleability`；`invoke_context.rs:test_precompile`。

---

## 11. 失败路径：InstructionError、账户缺失、CU 耗尽

### 11.1 错误如何分层

```text
SyscallError / CpiError / EbpfError
        ↓（downcast 或 From）
InstructionError          ← 单条指令失败
        ↓  process_message 带上指令下标
TransactionError::InstructionError(index, err)
        ↓  或加载/校验阶段直接
TransactionError::{AccountNotFound, ProgramAccountNotFound, InsufficientFundsForFee, ...}
        ↓
TransactionProcessingResult = Result<ProcessedTransaction, TransactionError>
        ↓  Bank commit
TransactionCommitResult
```

`ProcessedTransaction::status()`：Executed 用 `execution_details.status`；FeesOnly 用 `load_error`；NoOp 用 `validation_error`。所以「处理成功」(`was_processed`) 和「执行成功」(`was_processed_with_successful_result`) 不是一回事。

### 11.2 账户缺失

| 场景 | 错误 | 批结果（默认重放配置） |
|---|---|---|
| fee payer 不存在或 lamports==0 | `AccountNotFound` | Unprocessable；SIMD-0290 + blockhash 交易 → NoOp |
| nonce 账户不存在/无法验证 | `BlockhashNotFound` | Unprocessable |
| 指令 program id 账户不存在 | `ProgramAccountNotFound` | FeesOnly |
| program owner 不是 loader/native | `InvalidProgramForExecution` | FeesOnly |
| CPI 引用了交易账户列表之外的 pubkey | `InstructionError::MissingAccount` | Executed(失败)，rollback fee/nonce |
| 普通指令账户不存在 | 加载为默认空账户 | 继续执行；system `CreateAccount` 可以把它变成真账户 |

`AccountLoader` 对 lamports==0 的缓存条目返回 `None`（视为已释放），但**不从 map 删除**，以免重新从 AccountsDB 读到本批之前的旧状态。这是 SIMD-83 批内释放/重建的关键。测试：`simd83_account_deallocate`、`simd83_fee_payer_deallocate`、`test_load_accounts_error`。

### 11.3 CU 耗尽

1. Builtin 入口：`declare_process_instruction!` 先 `consume_checked(固定值)`。150 CU 的 system 指令在 limit=0 的交易里会立刻失败。
2. 执行中：`invoke_units`、哈希、mem、heap 页、BLS PoP（34_500）等。
3. SBF：VM 指令计量；`enable_instruction_meter: true`。耗尽由 sbpf 报错，最终映射为 `ComputationalBudgetExceeded` 或 `ProgramFailedToComplete`（取决于错误类型）。
4. `consume_checked` 在 `remaining < amount` 时仍把 meter 减到 0（saturating_sub），再返回错误——失败指令会显示「用尽了预算」。

`test_process_instruction_compute_unit_consumption`、`test_invoke_context_compute_budget`、`test_execute_txn_cu_avail_choke_execution`、`program-test` 的 `overflow_compute_units` 覆盖这条链。

### 11.4 执行后不变量失败

即使指令返回 Ok，`execute_loaded_transaction` 仍可能把 status 改成错误：

- `verify_changes`：writable 账户的租金状态非法 → `InsufficientFundsForRent` / `InvalidRentPayingAccount`。SIMD-0392（`relax_post_exec_min_balance_check`）放宽「缩小 data 时不必补租金」等规则。测试：`test_verify_changes`、`test_basic_rent_transition_violation`、`simd0392_balance_checks`。
- lamports 总和变化 → `UnbalancedTransaction`（手续费已在加载时扣除，指令层必须守恒）。
- 这些失败同样走 rollback 账户，不提交指令对 B、C、D 的修改。

### 11.5 整批失败

- `ProgramCacheHitMaxLimit`：整批每个结果都是该错误，不收集余额。
- `all_or_nothing`：任一外层 `Err` 则已处理的改 `CommitCancelled`。
- `execute_batch` 的 `get_first_error`：SVM 已执行完，但 Bank **拒绝 commit**（重放遇到失败交易时常用）。这与 SVM 内部 `drop_on_failure` 不同：前者可能已经改过 `AccountLoader`，靠「不调用 store」撤销；后者连 `ProcessedTransaction` 都不返回成功加载的失败交易。

推断：统一调度器每笔一个 batch，`get_first_error` 与单笔失败等价；BankingStage 多笔一批时才显现「第一笔错误取消整批 commit」的差异。

---

## 12. 关键调用表

| 调用方文件与符号 | 关系 | 被调用方文件与符号 | 触发与输入 | 返回与后续处理 | 错误、状态与副作用 |
|---|---|---|---|---|---|
| `unified-scheduler-pool/...:DefaultTaskHandler::handle` | 调用 | `runtime/src/transaction_execution.rs:execute_batch` | 调度器取出 `Task`，单笔 `TransactionBatchWithIndexes` | `TransactionResult<()>` 写回 task result | 块成本超限或 pre-commit 失败向上返回；成功则账户已由 Bank 存储 |
| `execute_batch` | 调用 | `Bank::load_execute_and_commit_transactions_with_pre_commit_callback` | `ExecutionRecordingConfig` 取决于是否有 status sender | `(commit_results, balance_collector)` | `pre_commit_callback` 失败则不 commit |
| `Bank::load_and_execute_transactions` | 调用 | `Bank::check_transactions` | sanitized txs、lock results、max_age | `Vec<TransactionCheckResult>` | 年龄/CU 解析失败记入 `error_counters` |
| `Bank::check_age_and_compute_budget_limits` | 调用 | `tx.transaction_configuration` → 底层 `process_compute_budget_instructions` | 消息指令迭代、`FeatureSet` | `ComputeBudgetLimits` + `FeeDetails` 装进 `CheckedTransactionDetails` | 非法 CU 指令 → `TransactionError`，`invalid_compute_budget++` |
| `Bank::load_and_execute_transactions` | 调用 | `TransactionBatchProcessor::load_and_execute_sanitized_transactions` | `callbacks=self`（Bank）、txs、check_results、environment、config | `LoadAndExecuteSanitizedTransactionsOutput` | Bank 累加 metrics；不在此写盘 |
| `load_and_execute_sanitized_transactions` | 调用 | `validate_transaction_nonce_and_fee_payer` | `AccountLoader`、消息、`CheckedTransactionDetails` | `TransactionValidationResult` | 扣费；可能 NoOp/Unprocessable |
| 同上 | 调用 | `account_loader::load_transaction` | validation 结果 | `TransactionLoadResult` | 超 loaded-size → FeesOnly |
| 同上 | 调用 | `filter_executable_program_accounts` + `replenish_program_cache` | 缺失的可执行账户 | 填满 `ProgramCacheForTxBatch` | 协作加载；可能 `hit_max_limit` |
| 同上 | 调用 | `execute_loaded_transaction` | `LoadedTransaction` | `ExecutedTransaction` | 见下一行 |
| `execute_loaded_transaction` | 构造 | `TransactionContext::new` + `InvokeContext::new` | 已加载账户、budget、env | 局部对象 | InvokeContext 可变借用 context |
| `execute_loaded_transaction` | 调用 | `InvokeContext::process_message` | `SVMTransaction`、timings、CU 累加器 | `Result<(), (u8, InstructionError)>` | 映射为 `TransactionError::InstructionError` |
| `process_message` | 分支 | `process_precompile` 或 `process_instruction` | program_id 是否预编译 | 指令结果 | 失败停止后续顶层指令 |
| `process_instruction` | 调用 | `process_executable_chain` | 当前栈帧 | `InstructionError` 或 Ok | 必须 pop |
| `process_executable_chain` | 查表 | `ProgramCacheForTxBatch::find` + `EbpfVm::invoke_function` | builtin id（程序或 loader） | builtin 返回值 | 0 CU 成功的纯 builtin 非法 |
| bpf_loader `process_instruction_inner` | 调用 | `vm::execute` | `ProgramCacheEntryType::Loaded` | SBF 返回码 | DelayVisibility → UnsupportedProgramId |
| `vm::execute` | 调用 | `serialization::serialize_parameters`、`EbpfVm::execute_program` | executable、InvokeContext | ProgramResult | CU 耗尽、AccessViolation、syscall 错误 |
| SBF CPI | 调用 | `cpi::cpi_common` → `process_instruction` | VM 中的 Instruction | 嵌套执行 | PrivilegeEscalation / MissingAccount |
| loader `DeployWithMaxDataLen` | 调用 | `InvokeContext::native_invoke_signed` → system `create_account` | PDA seeds | 新建 programdata | 创建失败回滚整笔 |
| 同上 | 调用 | `deploy::deploy_program` | ELF 字节、deployment env | `Unloaded` 条目进 modified_entries | 验证失败 → InvalidAccountData |
| `load_and_execute_sanitized_transactions` | 调用 | `AccountLoader::update_accounts_for_successful_tx` / `update_accounts_for_failed_tx` | 执行结果、config 标志 | 批内缓存更新 | 后续交易看见新状态或 rollback 状态 |
| `Bank::commit_transactions` | 调用 | `account_saver::collect_accounts_to_store` | processing_results | `(pubkey, account)` 列表 | 成功写写集；失败写 RollbackAccounts；NoOp 不写 |
| `Bank` as callback | 实现 | `TransactionProcessingCallback::get_account_shared_data` | pubkey | `(AccountSharedData, Slot)` | `load_with_fixed_root` |
| `Bank` as callback | 实现 | `InvokeContextCallback::process_precompile` | program_id、data、全部 ix data | `Result<(), PrecompileError>` | 转 InstructionError |

---

## 13. 流程图与时序图

### 13.1 批处理状态机（加载账户 → 加载程序 → 执行 → commit/rollback）

```mermaid
flowchart TD
  A["Bank::load_and_execute_transactions"] --> B["check_transactions<br/>CU + fee + blockhash"]
  B --> C["TransactionBatchProcessor::load_and_execute_sanitized_transactions"]
  C --> D["validate_transaction_nonce_and_fee_payer"]
  D -->|Unprocessable| Z1["Err 不写账户"]
  D -->|NoOp| Z2["ProcessedTransaction::NoOp"]
  D -->|Loadable| E["load_transaction"]
  E -->|账户/程序缺失等| F["FeesOnly + rollback"]
  E -->|Loaded| G["filter + replenish_program_cache"]
  G -->|hit_max_limit| Z3["整批 ProgramCacheHitMaxLimit"]
  G --> H["execute_loaded_transaction"]
  H --> I["InvokeContext::process_message"]
  I --> J{"status 与 drop_on_failure"}
  J -->|Ok| K["AccountLoader 写入写集<br/>merge 程序缓存"]
  J -->|"Err 且 drop"| Z1
  J -->|"Err 且保留"| L["AccountLoader 写入 RollbackAccounts"]
  K --> M["ProcessedTransaction::Executed"]
  L --> M
  F --> N["Bank::commit_transactions"]
  M --> N
  Z2 --> N
  N --> O["collect_accounts_to_store → AccountsDB"]
```

### 13.2 一笔 SBF 交易的时序

```mermaid
sequenceDiagram
  participant Sched as DefaultTaskHandler
  participant Exec as execute_batch
  participant Bank as Bank
  participant SVM as TransactionBatchProcessor
  participant Loader as AccountLoader
  participant IC as InvokeContext
  participant TC as TransactionContext
  participant BPF as bpf_loader Entrypoint
  participant VM as vm::execute
  participant Sys as syscalls

  Sched->>Exec: handle(task)
  Exec->>Bank: load_execute_and_commit(...)
  Bank->>Bank: check_transactions
  Bank->>SVM: load_and_execute_sanitized_transactions(self)
  SVM->>Loader: validate fee payer / nonce
  Loader-->>SVM: RollbackAccounts + 扣费后账户
  SVM->>Loader: load_transaction_accounts
  SVM->>SVM: replenish_program_cache
  SVM->>TC: TransactionContext::new
  SVM->>IC: InvokeContext::new
  SVM->>IC: process_message
  IC->>TC: prepare_top_level_instructions / push
  IC->>BPF: process_executable_chain → loader entrypoint
  BPF->>VM: execute(Loaded ELF)
  VM->>Sys: sol_log_ / sol_invoke_signed_rust / ...
  Sys->>IC: consume CU; 可能再 process_instruction
  VM-->>BPF: ProgramResult
  BPF-->>IC: Ok 或 InstructionError
  IC->>TC: pop
  SVM->>SVM: verify_changes + lamports 守恒
  SVM-->>Bank: ProcessedTransaction
  Bank->>Bank: collect_accounts_to_store + store_accounts_seq
  Exec-->>Sched: Result
```

### 13.3 程序缓存与 DelayVisibility

```mermaid
stateDiagram-v2
  [*] --> Closed: 账户不存在或 buffer
  Closed --> Unloaded: DeployWithMaxDataLen 验证通过
  Unloaded --> Loaded: 后续 slot 加载/JIT
  Loaded --> DelayVisibility: find() 且 slot == deployment_slot
  DelayVisibility --> Loaded: 下一 slot 起 find() 返回真条目
  Loaded --> Loaded: Upgrade 替换 ELF
  Loaded --> Closed: Close
  Loaded --> FailedVerification: epoch 环境变化验证失败
  FailedVerification --> Loaded: 新环境重新验证通过
  Loaded --> Unloaded: 缓存驱逐保留统计
```

---

## 14. 测试如何证明这些行为

先读测试再读实现时，下面这些名字就是行为规格。本任务**未执行**它们。

### 14.1 `svm/` 集成（最接近生产编排）

`svm/tests/integration_test.rs:svm_integration` 用 `#[test_case]` 驱动：

- `program_medley`：混合 builtin / SBF。
- `simple_nonce`：nonce 付费与否。
- `simd83_intrabatch_account_reuse` / `simd83_nonce_reuse` / `simd83_account_deallocate` / `simd83_fee_payer_deallocate` / `simd83_account_reallocate`：批内可见性。
- `simd0392_balance_checks`：执行后租金。
- `all_or_nothing(AbortReason::{None,Unprocessable,DropOnFailure})`。
- `drop_on_failure_batch(&[bool…])`：失败是否从批中消失。

其它：`program_cache_create_account`、`program_cache_loaderv3_update_tombstone`、`program_cache_loaderv3_buffer_swap`、`program_cache_stats`、`svm_inspect_account`、`fee_only_loaded_transaction_data_size`、`svm_metrics_accumulation`。

`svm/tests/concurrent_tests.rs`：`test_program_cache_with_{probabilistic,random,exhaustive}_scheduler`、`test_svm_with_probabilistic_scheduler` —— 协作加载与并发批。

单元测试按文件：`transaction_processor.rs` 覆盖 fee payer/nonce/sysvar/builtin；`account_loader.rs` 覆盖加载失败与 SIMD-186 尺寸；`program_loader.rs` 覆盖四个 loader；`rollback_accounts.rs` 覆盖三种 rollback 形态。

### 14.2 `svm-conformance/`

FFI 对测入口：`elf_loader`（`test_load_noop_aligned`、`test_load_sbpf_v3_with_feature_enabled`）、`instr`（`test_duplicate_accounts_panic_with_invariant_violation`）、`serialization`、`syscall`、`txn`（`test_execute_txn_proto`）。`svm/src/conformance/` 是 Agave 侧 harness：`test_system_program_exec`、`test_execute_message_with_multiple_transfers`、`test_execute_txn_cu_avail_choke_execution`。

### 14.3 `program-test/`

走完整 `Bank`：`test_add_bpf_program`、`test_max_accounts`、`cpi` / `cpi_dupes` / `stack_height`、`overflow_compute_units`、`return_data`、`realloc_smaller_in_cpi`、`test_bpf_loader_upgradeable_present`、`test_vended_core_bpf_programs`。适合验证「SVM + Bank commit」而不是孤立 SVM。

### 14.4 程序与运行时

- bpf_loader：`test_bpf_loader_upgradeable_{initialize_buffer,write,upgrade,deploy_with_max_data_len,set_upgrade_authority,close}`。
- system / vote：见第 10.2 节测试名。
- `program-runtime`：栈深、CU、只读权限、预编译、CPI 账户翻译（`cpi.rs:test_translate_*`）、缓存驱逐与 prune（旧 `loaded_programs.rs` 已不存在，内容拆分为 `program-runtime/src/program_cache/` 子模块；测试现集中在 `program_cache/global.rs:912 test_eviction`、`:1675 test_prune_empty`、`:1729 test_prune_removes_programs_with_no_entries`、`:1754 test_prune_across_the_root`、`:1796 test_prune_across_the_root_ancestors`）。
- `unified-scheduler-pool`：`test_scheduler_schedule_execution_{success,failure_*}` 证明 `execute_batch` 衔接，不重复测 SVM 内部。

### 14.5 覆盖缺口（静态观察）

- RISC-V 执行路径：源码中不存在可运行实现。
- `sol_alloc_free_` 在部署环境的缺席 vs 旧程序执行环境的存在，依赖 feature 与 `reject_deployment_of_broken_elfs` 组合，conformance 有部分覆盖，生产 epoch 边界组合「待确认」。
- BankingStage 多笔一批 + `get_first_error` 与 SVM `all_or_nothing` 的交互主要在 runtime/core 测试，不在 `svm/` crate。

---

## 15. 必须保持的契约 vs 可替换实现

**必须保持（协议 / 重放一致性）：**

- 同一账户快照 + 同一交易字节 → 同一 `TransactionError` / 同一账户写回 / 同一 executed_units（在相同 feature set 下）。
- 先扣费再执行；失败保留 fee 与已推进 nonce。
- SIMD-83 批内顺序与写集可见性。
- Delay visibility = 1 slot。
- Loader v3 的 PDA programdata、upgrade 权威、ELF 验证失败不部署。
- CPI 不得权限升级；PDA signer 必须由调用者 program id 派生。
- Builtin 成功路径必须消耗 >0 CU。
- compute-budget 指令在执行前解析；链上程序本身无副作用。

**可以替换（实现选择）：**

- JIT vs 解释器（`ExecutionMode::PreferJit`）；结果必须一致。
- `ProgramCache` 驱逐用随机选择压到 90%，可换成其它近似 LRU，但不能改变 DelayVisibility 与 tombstone 语义。
- 协作加载的等待实现（`LoadingTaskWaiter`）。
- `AccountLoader` 用 `AHashMap`；可换哈希表，不可换「lamports==0 视为缺失且不删 key」。
- 统一调度器 vs BankingStage 线程模型（见 [13](13-TPU交易处理流水线.md)）。
- syscall 内部曲线库，只要 CU 与输出字节兼容。

---

## 16. 重新实现检查清单

按阶段做出可运行闭环。每阶段验收必须能对照测试名，而不是「感觉能跑」。

### 阶段 0：纯 builtin 单笔、内存账户

- [ ] 实现账户 map + `TransactionContext` 借用模型。
- [ ] 实现 `ComputeMeter` 与 `declare_process_instruction` 等价的「先扣 CU」。
- [ ] 注册 system 的 Transfer/CreateAccount。
- [ ] 先扣 `FeeDetails`，再执行；失败写回扣费后的 fee payer。
- [ ] 验收：`programs/system` 的 `test_transfer_lamports`、`test_create_account` 逻辑；自写：余额不足失败仍扣费。

### 阶段 1：批处理与 SIMD-83

- [ ] `AccountLoader` 批内缓存；成功写集对下一笔可见；lamports=0 不回读旧状态。
- [ ] `drop_on_failure` / `all_or_nothing` / `FeesOnly` / `NoOp` 四种结局。
- [ ] 验收：对照 `svm_integration` 的 simd83_*、`all_or_nothing`、`drop_on_failure_batch`。

### 阶段 2：程序缓存与 BPF loader 部署

- [ ] `ProgramCacheEntryType` 全套 tombstone。
- [ ] `DeployWithMaxDataLen`：PDA programdata、`deploy_program` 验证 ELF、本 slot DelayVisibility。
- [ ] `load_program_with_pubkey` 四 loader。
- [ ] 验收：`test_bpf_loader_upgradeable_deploy_with_max_data_len`、`program_cache_loaderv3_update_tombstone`。

### 阶段 3：SBF VM 与 syscall

- [ ] 参数序列化 + `EbpfVm`（或兼容解释器）。
- [ ] `create_program_runtime_environment` 同等注册表；部署环境去掉 `sol_alloc_free_`。
- [ ] CPI：`cpi_common` 权限检查 + 账户同步。
- [ ] 验收：`program-test` 的 `cpi`、`return_data`、`stack_height`；`syscalls` 的 `test_syscall_sol_log`、`test_create_program_address`；conformance `test_sol_panic_surfaces_error`。

### 阶段 4：Budget、费用、预编译、vote

- [ ] 执行前 `process_compute_budget_instructions`。
- [ ] 夹紧 1.4M CU、heap 页成本、loaded accounts 64MiB 默认上限。
- [ ] 预编译三条验签。
- [ ] vote builtin 至少能 Initialize + TowerSync（或 Alpenglow 后的替代指令）。
- [ ] 验收：`compute-budget-instruction` 的 `test_process_instructions`；`test_execute_txn_cu_avail_choke_execution`；`precompiles` 的 `test_ed25519`。

### 阶段 5：接到 Bank / 调度器

- [ ] `TransactionProcessingCallback` / `InvokeContextCallback`。
- [ ] `collect_accounts_to_store` 成功 vs rollback。
- [ ] `execute_batch` 的 pre-commit 与块成本。
- [ ] 验收：`program-test` 全套；`unified-scheduler-pool` 的 `test_scheduler_schedule_execution_success`；与 [21](21-Runtime与Bank.md) 的 Bank 提交对齐。

### 客观验收（阶段 5 完成时应全部为真）

1. 对同一 fixture 账户集重放 `svm/tests` 里 `simple_transfer` / `simple_nonce` 类交易，账户 lamports 与 `execution_details.status` 与 Agave 一致。
2. 部署后同 slot 调用程序得到 `UnsupportedProgramId`；下一 slot 成功。
3. CU limit=0 的非空交易无法执行 builtin；limit 耗尽返回 `InstructionError` 且 fee 已扣。
4. 批内第一笔写账户、第二笔读到新值；第一笔释放账户后第二笔看不到 AccountsDB 旧值。
5. 指令失败不修改非 rollback 账户。
6. conformance FFI（若对接 Firedancer 向量）在 `instr`/`txn`/`syscall` 向量上无 diff。

---

## 17. 源码阅读建议顺序

1. `svm/src/transaction_processing_result.rs` + `account_loader.rs` 里的结果枚举 —— 先建立四种结局。
2. `svm/tests/integration_test.rs` 里 `svm_integration` 的 `test_case` 列表和 `SvmTestEnvironment::execute`。
3. `svm/src/transaction_processor.rs`：`load_and_execute_sanitized_transactions` 整函数，再 `execute_loaded_transaction`。
4. `program-runtime/src/invoke_context.rs`：`process_message` → `process_executable_chain`。
5. `programs/bpf_loader/src/lib.rs`：`process_instruction_inner` + `DeployWithMaxDataLen`。
6. `program-runtime/src/vm.rs:execute` + `syscalls/src/lib.rs:create_program_runtime_environment`。
7. `program-runtime/src/cpi.rs:cpi_common` 与 `syscalls/src/cpi.rs`。
8. `compute-budget-instruction/src/instructions_processor.rs` + `programs/compute-budget/src/lib.rs`（对比「解析」与「执行」）。
9. `builtins/src/lib.rs` + system/vote 的 `declare_process_instruction!` 入口。
10. `runtime/src/transaction_execution.rs:execute_batch` + `runtime/src/account_saver.rs` + `Bank` 的两个 callback impl。
11. `unified-scheduler-pool/src/lib.rs:DefaultTaskHandler::handle` 作为回到 [05](05-核心业务流程与调用链.md) / [13](13-TPU交易处理流水线.md) 的接口。

不要从 `syscalls/src/lib.rs` 的曲线实现或 `vote_state` 的 lockout 数学开始；那些只有在调用链到达时才影响执行语义。

---

## 18. 源码索引

| 路径 | 关键符号 |
|---|---|
| `svm/src/transaction_processor.rs` | `TransactionBatchProcessor`、`load_and_execute_sanitized_transactions`、`execute_loaded_transaction`、`replenish_program_cache`、`add_builtin` |
| `svm/src/account_loader.rs` | `AccountLoader`、`load_transaction`、`validate_fee_payer`、`PROGRAM_OWNERS` |
| `svm/src/program_loader.rs` | `load_program_with_pubkey`、`filter_executable_program_accounts` |
| `svm/src/rollback_accounts.rs` | `RollbackAccounts` |
| `svm/src/transaction_processing_result.rs` | `ProcessedTransaction` |
| `svm/src/transaction_execution_result.rs` | `ExecutedTransaction`、`TransactionExecutionDetails` |
| `svm/src/transaction_account_state_info.rs` | `new_pre_exec` / `new_post_exec` / `verify_changes` |
| `program-runtime/src/invoke_context.rs` | `InvokeContext`、`process_message`、`native_invoke_signed`、`ComputeMeter` |
| `program-runtime/src/program_cache/global.rs:89` | `ProgramCache`（旧 `program-runtime/src/loaded_programs.rs` 已删除，内容拆分为 `program_cache/` 子模块） |
| `program-runtime/src/program_cache/tx_batch.rs:15` | `ProgramCacheForTxBatch` |
| `program-runtime/src/program_cache/env.rs:61` | `ProgramRuntimeEnvironments` |
| `program-runtime/src/program_cache/entry.rs:56` | `ProgramCacheEntryType`；`DELAY_VISIBILITY_SLOT_OFFSET` 在 `program_cache/mod.rs:17` |
| `program-runtime/src/vm.rs` | `execute`、`create_vm!`、`calculate_heap_cost` |
| `program-runtime/src/cpi.rs` | `cpi_common` |
| `program-runtime/src/deploy.rs` | `deploy_program`、`deploy_program!` |
| `program-runtime/src/execution_budget.rs` | `SVMTransactionExecutionBudget` / `Cost`、CU 常量 |
| `transaction-context/src/transaction.rs` | `TransactionContext` |
| `syscalls/src/lib.rs` | `create_program_runtime_environment`、`SyscallError` |
| `syscalls/src/cpi.rs` | `SyscallInvokeSignedRust` / `C` |
| `programs/bpf_loader/src/lib.rs` | `Entrypoint`、`process_instruction_inner`、`process_loader_upgradeable_instruction` |
| `programs/system/src/system_processor.rs` | `Entrypoint`、`DEFAULT_COMPUTE_UNITS` |
| `programs/vote/src/vote_processor.rs` | `Entrypoint` |
| `programs/compute-budget/src/lib.rs` | 空 `Entrypoint` |
| `builtins/src/lib.rs` | `BUILTINS` |
| `precompiles/src/lib.rs` | `PRECOMPILES`、`verify_if_precompile` |
| `compute-budget-instruction/src/instructions_processor.rs` | `process_compute_budget_instructions` |
| `compute-budget/src/compute_budget_limits.rs` | `ComputeBudgetLimits`、优先费 |
| `unified-scheduler-pool/src/lib.rs` | `DefaultTaskHandler::handle` |
| `runtime/src/transaction_execution.rs` | `execute_batch` |
| `runtime/src/account_saver.rs` | `collect_accounts_to_store` |
| `runtime/src/bank.rs` | `load_and_execute_transactions`、`commit_transactions`、callback impl |
| `runtime/src/bank/check_transactions.rs` | `check_age_and_compute_budget_limits` |
| `svm/tests/integration_test.rs` | `svm_integration` 及 program cache 测试 |
| `svm-conformance/src/lib.rs` | FFI 模块入口 |
| `program-test/tests/*.rs` | BanksClient 级执行/CPI/CU 测试 |

上游衔接：[05](05-核心业务流程与调用链.md)（出块/重放如何把交易送到执行）、[13](13-TPU交易处理流水线.md)（BankingStage 消费）、[21](21-Runtime与Bank.md)（Bank、feature set、AccountsDB 提交）。
