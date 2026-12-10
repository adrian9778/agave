# 证据：15 PoH 与出块 — HEAD a949e797668070e5493bca693c5f1e9fced8b161 核实

文档旧基准 `edced10bf1f55b169ba72484804a39e5c3a891a1`；当前分支 `adrian @ a949e79766`。区间 1492 提交。
本证据记录本篇重核所依据的代码事实（全部 grep/read 于 HEAD 工作区，未经测试运行）。

## 已确认删除的能力（grep 全仓无生产引用，物理不存在）

| 旧能力 | 现状证据 | 替代 |
|---|---|---|
| `poh/src/poh_service.rs` | git log 显示提交 `ccd378c073 "poh: remove PohService (#16781)"` 删除；`poh/src/lib.rs` 仅导出 3 模块 `poh_recorder/record_channels/transaction_recorder` | BCL 直接持有 record_receiver |
| `poh/src/poh_controller.rs` | 不存在；git ls-files 无匹配 | BCL 经 `poh_recorder.write().reset/set_bank` 同步切换，无异步 PohController |
| `core/src/poh_service.rs` | 不存在 | 同上 |
| Tower 出块路径（ReplayStage `maybe_start_leader`/`update_bank_forks_and_poh_recorder`/`poh_controller.set_bank`） | `core/src/replay_stage.rs` 无 `maybe_start_leader`；grep `poh_controller` 0 命中；`core/src/tvu.rs` 不再 set_bank/reset | BCL 唯一出块器；ReplayStage 仅发 `optimistic_parent_sender` |
| `PohRecorder::enable_alpenglow` | `poh/src/poh_recorder.rs` grep `fn enable_alpenglow` 0 命中 | 删除；BCL 不用它做交接 |
| `MigrationStatus::{set_poh_service_started,shutdown_poh,poh_service_is_shutting_down}` | `votor-messages/src/migration.rs` grep 0 命中 | 删除；BCL 启动即 `reset_poh_recorder`，无 PohService 交接 |
| `PohService::record_or_hash`/`tick_producer`/`check_for_service_message` | 全部随 poh_service.rs 删除 | BCL `start_loop` 循环内 `select_biased!` 驱动 |
| `BankingStage::Consumer::execute_and_commit_transactions_locked` | `core/src/banking_stage/consumer.rs` 无此名 | 改名 `process_and_record_transactions`(L129) / `process_and_record_transactions_with_pre_results`(L185) |
| `PohRecorder` 旧 `tick()` 依赖 `entry::poh::Poh` | `entry/src/poh.rs` 的 `Poh` struct 生产代码 0 引用（core/poh/runtime/ledger/tpu grep 无命中）；仅自身测试 | `PohRecorder::record`(L364) 直接 `hashv([last_entry_hash, mixin])`；`tick_alpenglow`(L1005) |

## 现存能力（仍保留，语义已变）

| 能力 | 现状 | 变化 |
|---|---|---|
| `PohRecorder::new_with_clear_signal` L256 | 仍在；validator.rs:1070 直接调用 | 签名不变；`new`(L230) 委托它 |
| `PohRecorder::reached_leader_slot` L792 / `reached_leader_tick` L834 | 仍在，但生产代码无调用方（仅 fetch_stage 用 `shared_leader_state.working_bank()/near_leader_window`） | 不再驱动出块；leader 判定改由 BCL `leader_schedule_cache.slot_leader_at`(block_creation_loop.rs:1391) |
| `PohRecorder::tick_alpenglow` L1005 | 仍在，BCL `record_and_complete_block` 调用 | 末 tick + footer 一起 flush |
| `PohRecorder::set_bank` L456 | 仍在 | 新增 `set_bank_and_send_slot_start`(L451) = set_bank + `RecorderMessage::SlotStart` |
| `record_channels.rs` `RecordReceiver` | 仍在；validator.rs:1083 `record_channels(...)` | `RecordReceiver::restart` 需 `bank_id`（BCL `create_and_insert_leader_bank` L1474 `restart(bank_id)`） |
| `entry/src/recorder_message.rs` `RecorderMessage` | 仍在，3 变体 | `SlotStart`(L15)/`Entry`(L17)/`Marker(VersionedBlockMarker)`(L19)；旧无 SlotStart |
| `WORKING_BANK_CHANNEL_CAPACITY` | `poh/src/poh_recorder.rs:59` = 2048 | 旧稿 record_channels 容量概念已不同；`send_working_bank_message`(L63) 满时阻塞而非丢弃 |

## BCL 出块（core/src/block_creation_loop.rs 逐函数）

- 线程名 `solBlkCreatLoop`：`BlockCreationLoop::new`(L102) 内 `Builder::new().name("solBlkCreatLoop")`，spawn `start_loop`，返回 `(Self, Sender<RewardInput>)`；`join`(L127)。
- `BlockCreationLoopConfig` L133-165（含 `record_receiver: RecordReceiver`、`leader_window_info_receiver`、`optimistic_parent_receiver`、`alpenglow_slot_clock`、`poh_recorder`）。
- `start_loop` L259-413：`reset_poh_recorder` → set-identity 检查 → 窗口选择（`select_freshest_window` 从 ParentReady/OptimisticParent 取最新）→ `produce_window`。
- `reset_poh_recorder` L416-431：`assert(record_receiver.is_shutdown() && is_safe_to_restart())`；`poh_recorder.reset(bank, next_leader_slot)`。
- `refresh_next_leader_slot` L433-465：用 `alpenglow_slot_clock` 算 search_after_slot → `update_next_leader_slot`。
- `produce_window` L725-759：`produce_first_slot` → 逐 `produce_intra_window_slot`。
- `produce_first_slot` L602-633 / `produce_intra_window_slot` L635-664：都 `request_reward_certs`(L669) 并行于 `start_leader_wait_for_parent_replay`(L1218)。
- `produce_slot` L679-721：`record_and_complete_block`；错误 → `abort_failed_working_bank`。
- `record_and_complete_block` L768-948：window_has_moved_on 循环内 `select_biased!{leader_window_info_receiver→process_parent_ready / record_receiver.inner()→on_received_record + poh_recorder.record}`；`block_time_left` 到 0 收尾；`shutdown_and_drain_record_receiver`(L1190) → `recv_reward_certs` → footer → `tick_alpenglow(max_tick_height, footer)` → 清 working bank。
- `maybe_start_leader` L1339-1374：leader 判定在 `create_and_insert_leader_bank`。
- `create_and_insert_leader_bank` L1378-1481：`leader_schedule_cache.slot_leader_at`(L1391) → 自我检查(L1402) → `ReplayStage::new_bank_from_parent_with_notify().mark_leader_bank()`(L1434) → `bank_forks_controller.insert_bank`(L1458) → `poh_recorder.write().set_bank_and_send_slot_start(tpu_bank)`(L1467) → `record_receiver.restart(bank_id)`(L1474)。
- `process_parent_ready` L955-982 / `handle_parent_ready` L1045-1168（sad 路径：`shutdown_and_drain_record_receiver` 先于 `send_update_parent` L1021，防 UpdateParent 后旧 bank 造成分叉；`poh_recorder.clear_bank(true)`）。
- `abort_working_bank` L1003-1015 / `abort_failed_working_bank` L993-999。
- 常量：`TIME_TO_COMPLETE_BLOCK_BROADCAST=6ms`(L80)、`BLOCK_PRODUCTION_BUFFER=50ms`(L86)、`ParentSource` enum(L89)。

## 块完成 → VotorEvent::Block

BCL 自身无 `votor_event_sender`。块完成（shredding+broadcast 或 replay）后：
- 若 leader bank 无 block_id（L1641-1650 注释）：replay 端 `bank.block_id().is_some()` 才发；leader bank 由 broadcast_stage 通知 votor（replay_stage.rs:1635-1638 注释）。
- `core/src/replay_stage.rs:1647` `votor_event_sender.send(VotorEvent::Block(CompletedBlock{slot, bank: bank.clone_without_scheduler()}))`。
- `votor_event_sender` 由 validator.rs:1577 `bounded(1000)`，tvu.rs:171 持 `VotorEventSender`。

## votor 衔接（ProduceWindow / LeaderWindowInfo）

- `votor/src/event.rs`：`LeaderWindowInfo`(L22-27) `{start_slot,end_slot,parent_block:Block,block_timer:Instant}`；`VotorEvent::ProduceWindow(LeaderWindowInfo)`(L81)；`CompletedBlock`(L14) `{slot, bank}`。
- `votor/src/consensus_pool_service.rs`：`main_loop`(L290) 里 `add_produce_block_event`(L388-462)：`slot_leader_at(highest_parent_ready)` 非本 leader 则 return；`last_of_consecutive_leader_slots` 定 end_slot；`parent_ready_tracker.block_production_parent(start_slot)` 三分支（MissedWindow→warn / ParentNotReady→unreachable! / Parent→push ProduceWindow）。
- `votor/src/slot_clock.rs`：`AlpenglowSlotInfo`(L13-19) `{slot,started_at,slot_duration}`；`SharedAlpenglowSlotClock`(L24) = `Arc<ArcSwapOption<AlpenglowSlotInfo>>`；`update`(L28)/`update_leader`(L45)/`load`(L62)。

## 消息/迁移/银行侧

- `votor-messages/src/consensus_message.rs`：`BlockId`(L47) = `pub struct BlockId(Hash)`；`Block`(L105) = `pub struct Block{slot: Slot, block_id: BlockId}`。
- `votor-messages/src/migration.rs`：`should_have_alpenglow_ticks`(L255)=`is_alpenglow_block(slot)`；`should_allow_block_markers`(L260)=同；`should_use_double_merkle_block_id`(L266)=同；`is_alpenglow_block`(L175-183)：`PreFeatureActivation|Migration|ReadyToEnable`→false，`AlpenglowEnabled{genesis_cert}`→`slot>genesis_cert.block.slot`，`FullAlpenglowEpoch`→true。
- `runtime/src/bank.rs`：`block_id: RwLock<Option<BlockId>>`(L1003)；`is_alpenglow: AtomicBool`(L1023)；`is_alpenglow()`(L3617)；`set_is_alpenglow()`(L3621 store true)；调用点 L1363（genesis 证书存在时）。

## 相关常量/工具函数

- `runtime/src/leader_schedule_utils.rs`：`last_of_consecutive_leader_slots`(L80)、`leader_slot_index`(L86)；`NUM_CONSECUTIVE_LEADER_SLOTS` 来自 `solana_leader_schedule` crate。
- `ledger/src/leader_schedule_cache.rs:30` `pub struct LeaderScheduleCache`。
- `poh/src/poh_recorder.rs`：`GRACE_TICKS_FACTOR=2`(L51)、`MAX_GRACE_SLOTS=2`(L52)；BCL import L37 与 reset_poh_recorder L424 使用。

## 测试用例（只列 #[cfg(test)] 名与行号，未运行）

- `core/src/block_creation_loop.rs`：`test_default_block_user_agent_fits_footer`(1697)、`test_freshest_window_highest`(1705)、`test_freshest_window_tie`(1721)、`test_leader_bank_skips_stale_identity_and_recovers`(1765)、`test_reward_certs_requested_before_parent_replay`(1862)、`test_abort_failed_working_bank`(1904)、`test_marker_send_clears_bank`(1953)、`test_moved_on_aborts`(1987)、`test_sad_leader_handover_same_parent_slot`(2029)、`test_sad_leader_handover_different_parent_slot`(2034)。
- `poh/src/poh_recorder.rs`：`test_poh_recorder_clear`(1137)、`test_send_marker_error`(1162)、`test_alpenglow_tick_send_error`(1244)、`test_alpenglow_tick_timeout`(1274)、`test_poh_recorder_block_entries_verify`(1297)、`test_poh_recorder_record_bad_slot`(1367)、`test_poh_recorder_record_after_block_complete_fails`(1403)、`test_poh_recorder_does_not_keep_start_bank_alive`(1470)、`test_current_poh_slot`(1562)、`test_reached_leader_tick`(1605)、`test_reached_leader_slot`(1777)、`test_would_be_leader_soon`(2025)、`test_compute_leader_slot_tick_heights`(2076)。
- `poh/src/record_channels.rs`（shuttle 测试）：`test_record_channels`(377)、`test_record_channels_track_indexes`(423)、`test_sender_shutdown_safety_race`(465)、`test_try_recv_waits_active`(515)、`test_drain_shutdown_waits_active`(543)。
- `entry/src/poh.rs`：`test_target_poh_time`(175)、`test_target_poh_time_after_record`(202)、`test_target_poh_time_hashes_per_tick`(220)、`test_poh_verify`(228)、`test_poh_verify_assert`(310)、`test_poh_tick`(324)、`test_poh_tick_large_batch`(334)、`test_poh_tick_too_soon`(348)、`test_poh_record_not_permitted_at_final_hash`(356)。
- `votor/src/slot_clock.rs`：`test_shared_alpenglow_slot_clock`、`test_shared_alpenglow_slot_clock_mid_window_recovery`（行号未单独核对，属待确认项）。

## 待确认项

1. `votor/src/slot_clock.rs` 两个测试用例的确切行号未逐一核对（outline 显示 `update`/`update_leader`/`load`，测试在文件末尾）。
2. BCL `handle_parent_ready` 内 `banking_stage_sender` 重注入 `accumulated_txs` 的 BytesPacket 丢弃策略细节未逐行展开（注释说"至多丢一批"）。
3. `poh/src/transaction_recorder.rs` 顶部 doc 注释 "Waits for response up to 1s" 与实现（纯 try_send 无等待）不一致，疑为残留注释，未改代码仅标记。
