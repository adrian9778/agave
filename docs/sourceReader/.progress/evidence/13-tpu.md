# 证据：13-TPU交易处理流水线.md 刷新（HEAD a949e797668070e5493bca693c5f1e9fced8b161，分支 adrian）

## 1. Drift 结论（sr_drift.py 实跑）

### 1.1 单文件判定（`sr_drift.py FILE...`）
```
BASELINE-ONLY      core/src/cluster_info_vote_listener.rs   （基线有、已删除）
BASELINE-ONLY      core/src/banking_trace.rs                （基线有、已删除）
NEW-UNDOCUMENTED   core/src/repair/standard_reply.rs        （基线即无：早于文档基线删除）
NEW-UNDOCUMENTED   core/src/latest_validator_vote_packet.rs （基线即无；正确路径是 core/src/banking_stage/latest_validator_vote_packet.rs，也已删除）
NEW-UNDOCUMENTED   runtime/src/leader_slot_metrics.rs       （基线即无；正确路径 core/src/banking_stage/leader_slot_metrics.rs，也已删除）
```
磁盘实存性核对：以上 5 个路径在 HEAD 工作区**全部不存在**（`for f in ...; do [ -e ]` 实测）。

### 1.2 `--gone core`（基线有、现已删，TPU 相关）
- core/src/banking_stage/latest_validator_vote_packet.rs
- core/src/banking_stage/leader_slot_metrics.rs
- core/src/banking_stage/vote_packet_receiver.rs
- core/src/banking_stage/vote_storage.rs
- core/src/banking_stage/vote_worker.rs
- core/src/banking_trace.rs
- core/src/cluster_info_vote_listener.rs
- core/src/cluster_slots_service.rs（+ cluster_slots.rs、slot_supporters.rs）
- core/src/next_leader.rs
- core/src/voting_service.rs
- core/src/warm_quic_cache_service.rs
- core/src/banking_simulation.rs
（consensus/ 下 tower 系列删除属 16 篇范围；此处仅列 TPU 篇相关）

### 1.3 `--new core/src`（HEAD 新增）
- core/src/banking_channels.rs
- core/src/banking_stage/alpenglow_timing.rs
（注：`--new` 只报「基线之后新增」；tpu.rs/fetch_stage/sigverify_stage/sigverify/banking_stage 等在基线已存在但内容大改，属 CHANGED，需按当前代码重写）

### 1.4 任务清单 vs 实存核对（重要：以下任务点名文件在 HEAD **不存在**，严禁虚构写入）
| 任务清单中的路径 | HEAD 实况 |
|---|---|
| core/src/tpu/（目录） | 不存在；tpu 逻辑全在单文件 core/src/tpu.rs（324 行） |
| core/src/sigverify/（目录） | 不存在；单文件 core/src/sigverify.rs（288 行） |
| core/src/quic_mesh.rs | 不存在（git ls-files 全仓无 quic_mesh） |
| core/src/udp.rs | 不存在 |
| core/src/transport.rs | 不存在（仅 votor-transport/src/transport.rs，属 25 篇） |
| core/src/banking_stage/packet_descriptions.rs / forward_states.rs / unread_packet_requests.rs / immediate_execution* | 均不存在 |
| core/src/banking_stage/leader_slot_metrics.rs | 已删；现存同族文件 core/src/banking_stage/leader_slot_timing_metrics.rs |
| core/src/banking_stage/transaction_scheduler/gossip_priority_scheduler.rs | 不存在 |
| unified-scheduler-pool/ | 存在（src/lib.rs 4218 行 + sleepless_testing.rs） |
| unified-scheduler-logic/ | 存在（src/lib.rs 2606 行） |
| scheduling-utils/ | 存在（error.rs / lib.rs / pubkeys_ptr.rs / responses_region.rs / thread_aware_account_locks.rs / transaction_ptr.rs） |
| banking-stage-ingress-types/ | 存在（src/lib.rs 101 行） |
| xdp/ | 存在（agave_xdp：device/ecn_codepoint/gre/lpm/neighbors/netlink/packet/program/route/route_monitor/socket/transmitter/tx_loop/umem） |
| io-uring/ | 存在（lib.rs/ring.rs/slab.rs）——属 27 篇低层 crate，本篇仅带过 |
| tls-utils/ | 存在（agave_tls_utils）——QUIC TLS 配置来源 |
| net-utils/src/quic_socket.rs | 存在（into_quic_sockets） |

## 2. Anchors / offsets 摘录（sr_tools.py 实测，HEAD 行号）

### 2.1 core/src/tpu.rs（324 行，全文已读）
- `Tpu` struct 持有：fetch_stage / sigverify_stage / banking_stage / forwarding_stage / broadcast_stage / tpu_quic_t / tpu_forwards_quic_t / tpu_entry_notifier: Option<TpuEntryNotifier> / staked_nodes_updater_service
- `TpuSockets`：broadcast、transactions_quic、transactions_forwards_quic、vote_forwarding_client（legacy）——**没有 UDP 交易 socket**
- `Tpu::new_with_client` 内：into_quic_sockets 造 QUIC；spawn_server（普通 QUIC，solQuicTpu）+ spawn_stake_weighted_qos_server（stake-weighted QoS，solQuicTpuFwd）；FetchStage::new 只喂 forwarded 包；SigVerifyStage::new(one vernier: priority floor + forward sender)；BankingStage::new_num_threads(block_production_method…)；spawn_forwarding_stage；TpuEntryNotifier::new（PohRecorder entry_receiver → entry_notification_sender → broadcast）；BroadcastStage::new(turbine_xdp_sender, votor_event_sender)
- `Tpu::join`（L304-323）：按 fetch→sigverify→banking→forwarding→staked_nodes→quic×2→（notifier）→broadcast 收尾

### 2.2 core/src/fetch_stage.rs（163 行，全文已读）
- `ForwardingStats`（L17）REPORT_INTERVAL=2s；字段 num_packets_sent/discarded/dropped
- `FetchStage::new`（L66 附近）：spawn 线程 solRcvFwdTpu；只接 forwarded 包通道
- `FetchStage::handle_forwarded_packets`（L100 附近）：≤1024 包一批循环；leader_state.next_leader_slot_range() + alpenglow_slot_clock 判 near_leader_window（HOLD_TRANSACTIONS_SLOT_OFFSET 提前量）；would_be_leader 才 try_send（Full=dropped 计数，Disconnected=Err(Send)）；否则 num_packets_discarded
- `FetchStage::join`（L160-162）

### 2.3 core/src/sigverify_stage.rs（402 行）
- 常量 L28-30：DEDUPER_NUM_BITS=63_999_979、MAX_DEDUPER_AGE=2s、DEDUPER_FALSE_POSITIVE_RATE=0.001
- `SigVerifyStage`（L32）：servicer_thread_hdl + _worker_pool(SigVerifyWorkerPool)
- `SigVerifyStage::new`：wake_channel bounded(1024) 造 worker 输入；EvictingSender 包装 banking sender；priority_floor: Option<Arc<SchedulerPriorityFloor>>；forward_stage_sender；should_forward: bool；sharable_banks
- 主循环 servicer：recv packet → deduper 去重 → 分发给 worker pool（SigVerifyWorkers）→ valid batch 才发 banking（先 apply_priority_floor）
- 测试 L348 附近 test_sigverify_stage_v1_transaction（BytesPacket v1 交易 + sentinel，verified_r 收两批）

### 2.4 core/src/sigverify.rs（288 行）
- `SigVerifyWorkerStats`（L30）：total_dedup/total_valid_packets/eviction_drops/total_dropped_below_priority_floor/total_priority_floor_time_us 等
- `SigVerifyWorkerState`（L46）
- `run_transaction_task`：deduper check → 逐批 verify → banking_stage_sender.send（EvictingSender 满驱逐）→ should_forward 时 try_forward
- `try_forward`（L245-252）：forward_stage_sender.try_send，Full 时 warn "forwarding stage channel is full, dropping packets."
- `apply_priority_floor_to_batch`（L261-288）：calculate_priority_from_bytes(bank, data)；priority <= floor → set_discard(true)；返回 (dropped, all_below)

### 2.5 core/src/banking_channels.rs（104 行，全文已读）
- `VOTE_CHANNEL_CAPACITY = 1024*8`（L8）、`NON_VOTE_CHANNEL_CAPACITY = 1024*16`（L13）
- `Channels{ non_vote_*, tpu_vote_*, gossip_vote_* }`（L17-25）；`Channels::new`（L27-40）
- **tpu_vote_*、gossip_vote_* 在全仓仅 banking_channels.rs 自身出现（grep 实测）= 死通道**；validator.rs:1090 只建 Channels，tpu.rs:152 只解构 non_vote 两端
- `BankingPacketSender`（L60）：包 EvictingSender，`send`（L68）满时驱逐最旧 batch；测试 test_send_evicts_oldest_batch_when_full（L93）

### 2.6 core/src/banking_stage.rs（1052 行）
- `BankingStage::new_num_threads` → 中心调度器路径 spawn_internal_central：8×solBnkChk（check workers）+ N×solCoWorker（consume workers）+ 1×solBnkTxSched（SchedulerController+GreedyScheduler 线程）
- `BankingMgr` 管理线程（async）：BankingControlMsg 处理；mpsc banking_control_receiver 由 Tpu 传入
- `BankingControlMsg::External`（unified scheduler 外部接入，agave_scheduler_handshake::AgaveSession；Unix）
- `spawn_external`：外部调度器路径（block_production_method）
- `record_channels`：TransactionRecorder 通道（PohRecorder MaxHeightReached 语义，测试 L1015-1031）
- `create_slow_genesis_config*`（L1033-1051）：ticks_per_slot *= 1024

### 2.7 transaction_scheduler/
- scheduler_controller.rs（1447 行）：
  - CHECK_CHUNK=128（L40）；SATURATION_BUFFER_PCT=99（L45）、DESATURATION_BUFFER_PCT（L47 附近，=95 区间）【DESATURATION 具体数值待回读 L46-48】
  - `BankTransitionStatus`（L50）
  - `SchedulerConfig`（L76）+ Default（L81：scheduler_pacing=FillTimeMillis(DEFAULT_SCHEDULER_PACING_FILL_TIME_MILLIS)）
  - `SaturationState`（L95）：saturation_watermark=capacity*99/100、desaturation_watermark=capacity*95/100；update()（L117-127）；publish_floor()（L130-132：priority_floor.set(floor)）；Drop（L135-141：clear()）
  - `SchedulerController::new`（L185-218）：priority_floor.clear()；container=StateContainer::with_capacity(TOTAL_BUFFERED_PACKETS)
  - `SchedulerController::run`（L220-352）：decision → receive_completed → bank 转换（等 in-flight；Transitioned 时 flush_held_transactions + CostPacer 重建；pacing_fill_time>slot 时钳到 slot 时间）→ drain_check_results → scheduling_enabled 才 process_transactions（Consume: schedule；Forward: 清容器不转发；Hold/ForwardAndHold: 不消费）→ 无 bank 时 incremental_recheck → receive_and_buffer_packets → update_receiving_metrics → update_scheduler_priority_floor → maybe_report
  - `update_scheduler_priority_floor`（L407-424 附近）：饱和条件 buffer≥99% 或 capacity 丢包；floor=queue 最小优先级；<95% 且无丢包 → clear(0)
  - `CostPacer`（L580）：scheduling_budget()（L588-604）：按 fill_time 摊销 block_limit
  - 测试：test_schedule_consume_single_threaded_no_conflicts（L1018）/ _conflict（L1078）/ test_unexpected_batch_id（L993）/ test_clear_container_clears_nonce_entry（L836）/ test_incremental_recheck_clears_nonce_entry（L871）/ test_receive_then_schedule（L958）/ test_scheduling_bank_waits_for_in_flight_and_adopts_latest_bank（L653）/ test_create_transaction_view_receive_and_buffer（L704）
- greedy_scheduler.rs：`GreedySchedulerConfig`（default_target_scheduled_cus=MAX_BLOCK_UNITS/4 附近）、`GreedyScheduler::schedule`（含 scheduling_budget/scan 限制/batch size/entry bytes target/local fee markets）测试 test_schedule_single_threaded_scheduling_cu_limit（L525）/ scan_limit（L551）/ batch_size（L577）/ entry_bytes_target（L603）/ conflict（L640）/ thread_selection（L662）/ scan_past_highest_priority（L682）/ local_fee_markets（L722）
- check_worker.rs：`spawn_check_workers`（L16-45，solBnkChk{index:02}）；`run_check_worker`（L47-65：recv Bytes → preferred_working_bank（leader working bank 未 complete 优先）→ precheck_transaction → result_sender.send 阻塞背压）；`preferred_working_bank`（L67-79）；测试 bounded_result_queue_does_not_drop_results（L117）、prefers_active_leader_bank_over_highest_working_fork（L148）
- receive_and_buffer.rs：`precheck_transaction`（L92）、`PrecheckedTransaction`（L85）、`ReceiveAndBuffer` trait（L320）、`TransactionViewReceiveAndBuffer`（L339）实现（L359-460）：check_capacity/process_packet_batch/admit_prechecked_transaction；`ReceivingStats`（L236）
- scheduler.rs：`Scheduler` trait（schedule() 返回错误类型）；greedy_scheduler 实现之
- mod.rs：re-export（transaction_scheduler 引用路径 = `transaction_scheduler::...` 外层 crate 名为 agave-banking-stage-ingress-types? 【待确认：banking_stage.rs L45 `use transaction_scheduler::{check_worker::spawn_check_workers, ...}` —— 这是 re-export】）
- transaction_state.rs / transaction_state_container.rs / transaction_priority_id.rs / batch_id_generator.rs / in_flight_tracker.rs / scheduler_error.rs / scheduler_metrics.rs / scheduler_common.rs（存在，未逐个 anchor【待确认细节】）

### 2.8 banking_stage/ 其余
- decision_maker.rs（97 行全文）：`BufferedPacketsDecision{Consume/Forward/ForwardAndHold/Hold}`（L11）；`make_consume_or_forward_decision_at`（L55：working_bank 存在→Consume，否则 alpenglow）；`make_decision_alpenglow`（L65：next_leader_slot_range None→Forward；slot_clock None→Forward；current_slot>last→Forward；slots_until_leader<FORWARD_TRANSACTIONS_TO_LEADER_AT_SLOT_OFFSET(2)→Hold；<HOLD_TRANSACTIONS_SLOT_OFFSET(20)→ForwardAndHold；else Forward）；alpenglow_slot_progress（banking_stage/alpenglow_timing.rs，新文件）
- committer.rs：`Committer::commit_transactions`（L55：bank.commit_transactions + prioritization_fee_cache.update + collect_balances_and_send_status_batch）；`CommitTransactionDetails{Committed{compute_units,loaded_accounts_data_size,fee_payer_post_balance,result}/NotCommitted}`（L24）
- consume_worker.rs：`ConsumeWorker::run`（L69-104：try_recv + backoff 空转退避）；`consume`（L106-144：active_leader_state→bank.slot()==target_slot 校验→consumer.process_and_record_aged_transactions→FinishedConsumeWork{retryable_indexes}）；`retry_drain`（L150）/`retry`（L164：全量 immediately_retryable）
- consumer.rs：process_and_record_transactions / process_and_record_aged_transactions / execute_and_commit_transactions_locked（行号【待补】）
- qos_service.rs：`QosService::select_and_accumulate_transaction_costs`（L38）/compute_transaction_costs（L58）/select_transactions_per_cost（L84）/remove_or_update_costs（L134）/remove_or_update_recorded_transaction_costs（L159）/remove_unrecorded_transaction_costs（L207）
- scheduler_messages.rs：ConsumeWork/FinishedConsumeWork/CheckWork 等（存在）
- leader_slot_timing_metrics.rs：LeaderExecuteAndCommitTimings（现存文件）
- tpu_to_pack.rs / progress_tracker.rs（存在，职责【待确认】）

### 2.9 装配与外围
- validator.rs：L1090 `let banking_channels = Channels::new();`；L1525 banking_stage_sender_for_bcl = non_vote_sender.clone()（给 BlockCreationLoop）；L1667-1710 `Tpu::new_with_client(...)` 实参全集（TpuSockets{broadcast, transactions_quic: node.sockets.tpu_quic, transactions_forwards_quic, vote_forwarding_client: tpu_vote_forwarding_client}；banking_control_receiver；enable_scheduler_bindings→(ledger_path.join("scheduler_bindings.ipc"), banking_control_sender)；config.filter_keys；enable_block_production_forwarding；tpu_sigverify_threads 等）
- validator.rs：DefaultSchedulerPool::new(unified_scheduler_handler_threads, ...) → bank_forks.install_scheduler_pool（unified-scheduler-pool 挂 BankForks，属 26 篇主场，本篇带过+交叉链接）
- block_creation_loop.rs（2229 行）：BlockCreationLoop{new L102/join L127}；start_loop（L259）；reset_poh_recorder（L416）；refresh_next_leader_slot（L433）；produce_slot/produce_window/record_and_complete_block（L679/725/768）【细节待补，本篇只写与 TPU 管道交接：non_vote sender 注入 + TpuEntryNotifier + PohRecorder】
- tpu_entry_notifier.rs：`TpuEntryNotifier::new`（L46）/`send_entry_notification`（L82）/`join`（L162）；测试 test_block_footer_notification_and_forwarding（L181）
- forwarding_stage.rs + forwarding_stage/packet_container.rs：anchors 已取（spawn_forwarding_stage、ForwardingClientConfig、ForwardAddressGetter、packet_container 重试/容量）【行号摘录待补】
- scheduler_bindings_server.rs（31 行全文）：`spawn`（L6-30）：tokio runtime 起 solBindingSrv 线程；agave_scheduler_handshake::Server 监听 scheduler_bindings.ipc；每连接 spawn BankingControlMsg::External 到 mpsc（Unix only）
- banking-stage-ingress-types/src/lib.rs（101 行全文）：BankingPacketBatch=Arc<PacketBatch>（L16）；to_*_packet 辅助（L20-64）；`SchedulerPriorityFloor(AtomicU64)`（L77）new/set/clear/get（L80-95）

## 3. 旧篇必须删除/改写为历史的描述（对照旧稿 1036 行）
- §1.1 banking_stage.rs 模块测试中的 test_vote_storage_full_send 等 vote 通道灌包测试 → vote_storage.rs 已删，测试不存在
- §1.2 decision_maker 推断常量、scheduler_controller/greedy_scheduler 测试名 → 保留但按新行号与主题更新（vote 相关删除）
- §3.1 Tpu 持有 TpuVote socket / vote_forwarding_client 语义 → 现仅 legacy vote_forwarding_client（转发客户端），无 vote QUIC 服务
- §3.2 Channel 容量数字（旧 vote/non-vote 容量）→ 换成 banking_channels.rs 新数字（8K/16K）+ wake_channel 1024 + check 队列
- §3.3 Vote 与 non-vote 路径对照 → 投票不再走 BankingStage VoteWorker；投票入口属 Votor（16 篇），TPU 侧只剩 legacy tpu_vote_forwarding_client 与（死通道）tpu_vote/gossip_vote Channels
- §4.2 Tpu::new_with_client 旧装配序列（TpuVote 服务器、warm_quic_cache_service、ClusterInfoVoteListener）→ 全部重写
- §6.8 VoteWorker → 已删（banking_stage/vote_worker.rs gone）
- §8 ForwardingStage：旧「与 BankingStage Forward 决策的关系」→ 现由 sigverify.rs try_forward + FetchStage would_be_leader 决定；ForwardingStage 自身仍存在（需按现行实现重写）
- §9 Gossip 投票监听 ClusterInfoVoteListener → 整节删除（cluster_info_vote_listener.rs gone；投票确认属 16 篇 Votor）
- §11 时序图里 vote 路径、ClusterInfoVoteListener 节点 → 重画
- §12 线程清单：solTpuVote/solRecvVote/solGossipVoteListener/等旧线程名 → 按当前代码重列（solQuicTpu/solQuicTpuFwd/solRcvFwdTpu/solBnkChk/solCoWorker/solBnkTxSch/solBnkTxSched/solBnkJsh/solFwdTpu/solBindingSrv…以代码为准）
- §13 阅读顺序中 leader_slot_metrics.rs / vote_storage.rs / vote_worker.rs / cluster_info_vote_listener.rs → 删或改历史

## 4. 待确认项（严禁虚构，verify 前需逐条消掉或标注）
1. DESATURATION_BUFFER_PCT 精确值（scheduler_controller.rs L46-48 未回读）
2. consumer.rs 关键函数行号（process_and_record_transactions / execute_and_commit_transactions_locked）
3. forwarding_stage.rs / packet_container.rs anchors 行号摘录
4. block_creation_loop.rs 与 TPU 交接细节（banking_stage_sender 用法、TpuEntryNotifier 数据流）
5. streamer/src/quic.rs spawn_server / spawn_stake_weighted_qos_server 签名与行号；SwQosQuicStreamerConfig 字段
6. net-utils/src/quic_socket.rs into_quic_sockets 签名/行号
7. validator/src/commands/run/execute.rs QUIC 配置行号（max_streams_per_second 等当前值）
8. banking_stage.rs 中 BankingMgr 主循环行号、BankingControlMsg 变体全集行号、TOTAL_BUFFERED_PACKETS 值
9. transaction_scheduler/mod.rs re-export 结构；banking_stage.rs L45 `use transaction_scheduler::...` 的来源（crate re-export 机制）
10. tpu_to_pack.rs / progress_tracker.rs 职责
11. task 点名的 quic_mesh.rs / udp.rs / transport.rs / packet_descriptions.rs / forward_states.rs / unread_packet_requests.rs / immediate_execution* / gossip_priority_scheduler.rs 在 HEAD 全不存在——任务清单疑为其他分支/未来工作，写入「待确认项」，不得当现状写
12. SchedulerPacing 变体（FillTimeMillis）定义位置（validator.rs?）

## 2.10 tpu.rs 常量与装配细节（补充）
- `TPU_CHANNEL_SIZE = 50_000`（streamer→sigverify 通道）、`TPU_FORWARD_CHANNEL_SIZE = 50_000`（forwards streamer→fetch）
- `TpuSockets{broadcast: Vec<UdpSocket>, transactions_quic, transactions_forwards_quic, vote_forwarding_client}`；注释：vote_forwarding_client "Retained until callers no longer provide the legacy vote-forwarding socket."
- `Tpu` struct 字段：fetch/sigverify/banking(BankingStageHandle)/forwarding(JoinHandle)/broadcast/tpu_quic_t/tpu_forwards_quic_t/tpu_entry_notifier:Option/staked_nodes_updater_service
- 装配序列（new_with_client）：①packet_sender=bounded(50_000)+forwarded_packet_sender=bounded(50_000)；②FetchStage::new(&packet_sender, forwarded_packet_receiver, shared_leader_state, alpenglow_slot_clock)；③StakedNodesUpdaterService::new；④Channels 解构 non_vote 两端；⑤into_quic_sockets(transactions_quic_sockets, quic_xdp_sender) → spawn_stake_weighted_qos_server("solQuicTpu","quic_streamer_tpu",…, tpu_quic_server_config)；⑥同法 solQuicTpuFwd（tpu_fwd_quic_server_config）；⑦forward_stage_sender/receiver=bounded(50_000)；⑧scheduler_priority_floor=Arc::new(SchedulerPriorityFloor::new())；⑨SigVerifyStage::new(packet_receiver, transaction_sender, forward_stage_sender.clone(), tpu_sigverify_threads, enable_block_production_forwarding, sharable_banks, Some(priority_floor))；⑩BankingStage::new_num_threads(...)；⑪(unix) scheduler_bindings_server::spawn(path, banking_control_sender)；⑫spawn_forwarding_stage(forward_stage_receiver, tpu_forwarding_client_config, sharable_banks, ForwardAddressGetter::new(...))→JoinHandle solFwdStage；⑬TpuEntryNotifier::new（entry_receiver→broadcast_message_sender bounded(WORKING_BANK_CHANNEL_CAPACITY)，注释"if BroadcastStage falls behind, the notifier blocks here and propagates backpressure to PohRecorder"）；⑭BroadcastStage::new(... turbine_xdp_sender, votor_event_sender)；⑮key_notifiers.add(KeyUpdaterType::{Tpu,TpuForwards,Forward}, key_updater/forwards_key_updater/client_updater)
- Tpu::join 收尾顺序（L304-323）

## 2.11 forwarding_stage.rs（705行，anchors）
- 常量：MAX_BYTES_PER_SECOND=12_000_000、FORWARD_BATCH_SIZE=128、SCHEDULER_CHANNEL_CAPACITY=FORWARD_BATCH_SIZE、WORKER_CHANNEL_CAPACITY=FORWARD_BATCH_SIZE
- `ForwardingClientConfig`（L54）：stake_identity/tpu_client_socket(UdpSocket)/runtime_handle/cancel
- `ForwardAddressGetter`（L80）：cluster_info/leader_schedule_cache/sharable_banks/alpenglow_slot_clock；new L88；leader_pubkeys L102（当前 slot + FORWARD_TRANSACTIONS_TO_LEADER_AT_SLOT_OFFSET + i×NUM_CONSECUTIVE_LEADER_SLOTS，查 leader_schedule_cache.slot_leader_at）；transaction_forwarding_addresses L119（lookup_contact_info tpu_forwards(Protocol::QUIC)）
- `spawn_forwarding_stage`（L136）：TpuClientNextClient::new → ForwardingStage::new → Builder name "solFwdStage" spawn run
- `ForwardingStage`（L167）：new L177 / run L198 / receive_and_buffer L210 / buffer_packet_batches L237 / forward_buffered_packets L290
- `forward_buffered_packets`（L290-326）：packet_container.pop_max()；data_budget.consume_tokens(packet.meta().size) 超预算丢（packets_dropped_on_data_budget）；满 FORWARD_BATCH_SIZE 调 send_batch_if_full；尾包 client.send_transactions_in_batch
- `ForwardingClientError`（L332）、`ForwardingClient` trait（L345 send_transactions_in_batch L348）
- `TpuClientNextClient`（L361）：new L369 / create_config L401 / send_transactions_in_batch L425 / update_key L441；impl NotifyKeyUpdate
- `calculate_priority`（L463）、`send_batch_if_full`（L504）、`ForwardingStageMetrics`（L522）
- 测试 L595 mod tests：test_initial_packet_meta_filter（L654）、test_forwarding（L654）【行号从 sed L595+59/60 推算，待用 anchors 复核准】

## 2.12 core/src/banking_stage/consumer.rs（1566行）
- `Consumer` impl：process_and_record_transactions L129 / process_and_record_aged_transactions L165 / process_and_record_transactions_with_pre_results L185 / execute_and_commit_transactions_locked L266
- execute_and_commit_transactions_locked（L266-...）：lock_results 遍历归类 RetryableIndex：AccountInUse→immediately_retryable=true；WouldExceedMaxBlockCostLimit / WouldExceedMaxVoteCostLimit→immediately_retryable=false
- 测试：test_bank_process_and_record_transactions L768 / _all_unexecuted L920 / cost_tracker L967 / cost_tracker_noop L1093 / account_in_use L1143

## 2.13 streamer/src/quic.rs + net-utils/quic_socket.rs
- `SwQosQuicStreamerConfig`（L562）：quic_streamer_config: QuicStreamerConfig + qos_config: SwQosConfig
- `QuicStreamerConfig` Default：max_connections_per_ipaddr_per_min=DEFAULT_MAX_CONNECTIONS_PER_IPADDR_PER_MINUTE、wait_for_chunk_timeout=DEFAULT_WAIT_FOR_CHUNK_TIMEOUT、num_threads=NonZero(num_cpus::get().min(1))、stream_receive_window_size=PACKET_DATA_SIZE、max_stream_data_bytes=PACKET_DATA_SIZE、stake_revalidation_interval=DEFAULT_STAKE_REVALIDATION_INTERVAL
- `spawn_runtime_and_server<Q,C>`（L595）通用 QUIC server（QoS 泛型 + ChannelSend sink）
- `spawn_stake_weighted_qos_server`（L645）：SwQos::new(qos_config, stats, staked_nodes, cancel) → spawn_runtime_and_server
- net-utils/src/quic_socket.rs：`into_quic_sockets`（L102）：sockets.into_iter().map(每个 UdpSocket→into_quic_socket(socket, quic_xdp_sender))
- 注意：普通 spawn_server（非 stake-weighted）在本分支 streamer 中未单独导出，TPU 入口只用 spawn_stake_weighted_qos_server（solQuicTpu + solQuicTpuFwd）

## 2.14 tpu.rs 全量 anchors（sr_tools 复核）
- 仅 4 个符号：`TpuSockets`(L57)、`Tpu`(L74)、`new_with_client`(L88 in impl Tpu)、`join`(L304 in impl Tpu)
- **任务清单误点**：`core/src/tpu.rs` 的 `VotingService` / `latest_switch_request` **不存在**（grep 实测：VotingService 在 core/src/tvu.rs:34/105/532，属 TVU/回放；latest_switch_request 在 core/src/replay_stage/tests.rs，属 ReplayStage）。两者均不属 TPU 交易管道本篇。写待确认项。

## 6. 文档改写与 verify 闭环结果（2026-12-09）
- 完成整篇重写（旧稿 1036 行 → 新稿 16 章双层结构），文首元信息区已更新（状态/基准/上一版基准/源码范围/生成方式）。
- verify 终值：**X=0，D=0，S=22，C=3，F=0，N=134，M=2，DOC=29**。闭环达成。
- 修正过程：
  - X 2→0：源码索引表里 `core/src/banking_stage/check_worker.rs`、`core/src/banking_stage/receive_and_buffer.rs` 改为正确路径 `core/src/banking_stage/transaction_scheduler/{check_worker,receive_and_buffer}.rs`。
  - D 18→0：在 §1.1 已删文件表的每一行「已删除文件」列追加 `（已删除）`、在「当前替代」列补 `已拆/已迁/不存在` 等 NEG_WORD（verify 按行判否定词，表头「已删除」不计入行内）；§1.2 的 `leader_slot_metrics.rs` 阅读顺序行改为引用现存 `leader_slot_timing_metrics.rs`。
  - S 桶（说明性引用）16 项：§1.1/§1.2 中所有「已删除/已迁/不存在」的合法历史说明行。
- 新增章节：§1 已移除能力历史与对照、§7 背压与优先级调度、§16 源码索引表；§4 装配、§5 SigVerify、§6 BankingStage 全部按当前代码重写。
- 删除章节：旧 §9 Gossip 投票监听与确认（整章）、旧 §11.2 投票时序、旧 §6.8 VoteWorker、投票路径对照。

## 7. 待确认项（最终，写入报告）
1. 任务清单点名的 quic_mesh.rs / udp.rs / transport.rs / packet_descriptions.rs / forward_states.rs / unread_packet_requests.rs / immediate_execution* / gossip_priority_scheduler.rs / core/src/tpu/(目录) / core/src/sigverify/(目录) 在 HEAD 全部不存在——疑为其他分支/未来工作，未当现状写入。
2. `core/src/tpu.rs` 的 VotingService / latest_switch_request 不存在（在 tvu.rs / replay_stage），已按实况不写入，并在证据记录。
3. consumer.rs 其余测试用例的精确行号（_all_unexecuted 等）已列；`test_banking_stage_entryfication` 断言细节未逐行回读（锚点 L884）。
4. bank_utils::find_and_send_votes 的 ReplayVoteSendType 相关调用（旧稿有、新稿未展开，因投票已迁 Votor）。
5. unified-scheduler-logic / unified-scheduler-pool 的内部调度逻辑未深入（属 26 篇），本篇仅标注装配点（validator.rs L1112 DefaultSchedulerPool + install_scheduler_pool）。
6. `DEFAULT_SCHEDULER_PACING_FILL_TIME_MILLIS` 的精确值在 validator.rs 定义，未回读具体数字。
7. 转发 vote UDP 分支：旧稿有 VoteClient（UDP），现只看到 TpuClientNextClient（QUIC）；`vote_forwarding_client` 的发送路径未逐一确认（legacy 保留物）。
8. 14 篇/25 篇/26 篇交叉链接依赖（repair 拆分、unified-scheduler）的具体篇名未确认。

## 5. 测试用例索引（#[cfg(test)]，仅静态记录，未运行）
- banking_stage.rs：record_channels 测试 L1015-1031 区域、create_slow_genesis_config* L1033-1051【待精确行号】
- scheduler_controller.rs：test_receive_then_schedule L958 / test_unexpected_batch_id L993 / test_schedule_consume_single_threaded_no_conflicts L1018 / _conflict L1078 / test_clear_container_clears_nonce_entry L836 / test_incremental_recheck_clears_nonce_entry L871 / test_scheduling_bank_waits_for_in_flight_and_adopts_latest_bank L653 / test_create_transaction_view_receive_and_buffer L704
- greedy_scheduler.rs：test_schedule_single_threaded_scheduling_cu_limit L525 / scan_limit L551 / batch_size L577 / entry_bytes_target L603 / conflict L640 / thread_selection L662 / scan_past_highest_priority L682 / local_fee_markets L722
- check_worker.rs：bounded_result_queue_does_not_drop_results L117 / prefers_active_leader_bank_over_highest_working_fork L148
- consume_worker.rs（2953行）：test_validate_message L979 / test_validate_message_flags L1006 / test_consume_response_iterator L1022 / test_all_or_nothing_translate_iterator L1168 / test_reason_from_packet_handling_error L1215 / test_run_invalid_message L1244 / test_run_execute_without_active_bank L1279 / test_run_execute_max_working_slot_exceeded L1308 / test_run_execute_all_or_nothing_translation_failure L1337 / test_process_message_drains_execute_with_available_bank L1374 / test_run_execute_happy_path L1427 / test_run_execute_failed_transaction L1461 / test_simulation_worker_uses_handshake_queues L1494 / test_simulation_workers_handle_mpmc_backpressure_without_committing L1548 / test_run_multiple_messages_in_order L1698 / test_run_execute_stale_blockhash L1752 / test_worker_consume_no_bank L2424 / test_worker_consume_no_bank_drains_queue L2472 / test_worker_consume_wrong_slot L2525 / test_worker_consume_simple L2583 / test_worker_consume_self_conflicting L2637 / test_worker_consume_multiple_messages L2695 / test_worker_ttl L2776 / test_backoff L2937
- consumer.rs：test_bank_process_and_record_transactions L768 / _all_unexecuted L920 / cost_tracker L967 / cost_tracker_noop L1093 / account_in_use L1143
- qos_service.rs：test_compute_transaction_costs L244 / test_select_transactions_per_cost L279 / test_update_and_remove_transaction_costs_committed L328 / _not_committed L408 / _mixed_execution L453 / test_min_one_page_cost_reserved L550 / test_requested_zero_loaded_accounts_data_size_refund L582 / _no_refund L635
- sigverify_stage.rs：test_sigverify_stage_with_same_tx L287 / test_sigverify_stage_without_same_tx L292 / test_sigverify_stage L296 / test_sigverify_stage_tx_v1 L357
- sigverify.rs：**无 #[cfg(test)] 用例**（grep 实测）
- fetch_stage.rs：**无 #[cfg(test)] 用例**（grep 实测）
- forwarding_stage.rs：test_initial_packet_meta_filter / test_forwarding（L654 附近，anchors 复核）
- tpu_entry_notifier.rs：test_block_footer_notification_and_forwarding L181
- banking_channels.rs：test_send_evicts_oldest_batch_when_full L93
- decision_maker.rs：test_alpenglow_decision_with_stopped_ticks L110
- banking_stage.rs：test_banking_stage_shutdown1 L720 / test_banking_stage_entries_only_central_scheduler L772 / test_banking_stage_entryfication L884 / test_bank_record_transactions L992
