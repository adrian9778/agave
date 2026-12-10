# 21-Runtime与Bank 刷新证据 (2026-12-09)

## 1. 基准信息
- **HEAD**: a949e797668070e5493bca693c5f1e9fced8b161
- **旧基线**: edced10bf1f55b169ba72484804a39e5c3a891a1

## 2. 核心文件变更与 Alpenglow 适配

### BankForksController (新引入)
- **文件**: `runtime/src/bank_forks_controller.rs`
- **核心 Trait**: `BankForksController` (L70)
  - `insert_bank`: L71
  - `enqueue_set_root`: L73
  - `clear_bank`: L75
- **实现**: `BankForksControllerHandle` (L80) 对 `BankForksController` 的实现 (L151-201)
  - `insert_bank`: L152 (发送 `InsertBank` 命令并等待响应)
  - `enqueue_set_root`: L165 (锁定 `pending_set_root` 并更新最高 slot，发送信号)
  - `clear_bank`: L191 (发送 `ClearBank` 命令并等待响应)

### Bank.rs 的 Alpenglow 扩展
- **字段**:
  - `block_id: RwLock<Option<BlockId>>`: L1003
  - `is_alpenglow: AtomicBool`: L1023
- **核心函数**:
  - `is_alpenglow`: L3617
  - `set_is_alpenglow`: L3621
  - `get_alpenglow_genesis_certificate`: L3598
  - `set_alpenglow_genesis_certificate`: L3626
  - `get_rank_map`: L2516

### 验证证书类 (新引入)
- **ValidatedBlockFinalizationCert**: `runtime/src/validated_block_finalization.rs` (L72)
  - `try_from_footer`: L88 (从 block footer 校验并构造)
- **ValidatedRewardCert**: `runtime/src/validated_reward_certificate.rs` (L76)
  - `try_new`: L85 (从奖励证书校验并构造)

## 3. 引用核实
- `ledger/src/blockstore_processor.rs`: 仍存在 (L1)，但增加了对 Alpenglow `BlockId` (L18) 和 `ChainedBlockIdCheck` (L92) 的支持。

## 4. 测试证据 (cfg(test))
- `runtime/src/bank_forks_controller.rs`:
  - `test_bank_forks_controller_keeps_highest_pending_set_root` (L233)
  - `test_bank_forks_controller_signals_pending_set_root` (L256)
  - `test_set_root_command_matches_frozen_bank` (L277)
- `runtime/src/validated_block_finalization.rs`:
  - `test_verify_final_cert_valid` (L492)
  - `test_slow_finalization_signers_include_notarize_and_finalize_signers` (L588)
- `runtime/src/validated_reward_certificate.rs`:
  - `test_extract_slot_rejects_tower_slots` (L242)
  - `validate_try_new` (L290)
