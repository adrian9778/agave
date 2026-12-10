# 18 Turbine 广播 — 取证记录

基准：branch `adrian` @ `a949e797668070e5493bca693c5f1e9fced8b161`；旧文档基线 `edced10bf1f55b169ba72484804a39e5c3a891a1`（区间 1492 提交）。

## A. 漂移取证（sr_drift.py）

### A1. `--gone core`（BASELINE-ONLY removed，共 30 项）
与本篇相关的：**没有** `core/src/broadcast_stage/*`、**没有** `core/src/retransmit_stage.rs` 出现在这份「已删除」清单里 —— 因为 `--gone` 只列「基线有、HEAD 没有」且需该路径在旧基线存在过；本清单里出现的 core 侧删除是 consensus / tower / cluster_slots / repair(ancestor_hashes,cluster_slot_state_verifier,duplicate_repair_status) / voting_service / warm_quic_cache_service / next_leader / optimistic_confirmation_verifier / cluster_info_vote_listener / banking_trace / banking_simulation / banking_stage/{latest_validator_vote_packet,leader_slot_metrics,vote_packet_receiver,vote_storage,vote_worker} / unfrozen_gossip_verified_vote_hashes / vote_simulator / tests/fork-selection.rs / benches/consensus.rs / .gitignore。
（另需实测确认：`core/src/broadcast_stage/`、`core/src/retransmit_stage.rs`、`core/src/window_service/` 目录在 HEAD 是否存在 → 见 B 节 ls 结果。）

### A2. `--new turbine` → `NEW-UNDOCUMENTED (0)`
turbine crate 的全部 .rs 已在文档基线的引用集合内（即「新增能力」不来自 turbine 新文件，而来自函数级细节缺失 + 旧路径搬家）。

### A3. `--new ledger` → `NEW-UNDOCUMENTED (1)`
- `ledger/src/shred/merkle/resigned_for_tests.rs`（测试专用 helper，需要确认是否只 #[cfg(test)] 编译）。

### A4. `--pairs core`（同名搬家对照）
- `core/benches/consensus.rs` → `core/src/consensus.rs`
- `core/src/voting_service.rs` → `votor/src/voting_service.rs`
（本篇不直接引用这两项；记录以免误判。）

## B. 文件地图实测（wc -l，HEAD 实际）

turbine crate：
- `turbine/src/lib.rs` 18
- `turbine/src/broadcast_stage.rs` 673
- `turbine/src/broadcast_stage/broadcast_metrics.rs` 326
- `turbine/src/broadcast_stage/broadcast_utils.rs` 707
- `turbine/src/broadcast_stage/standard_broadcast_run.rs` 1472
- `turbine/src/cluster_nodes.rs` 1097
- `turbine/src/retransmit_stage.rs` 916
- `turbine/src/sigverify_shreds.rs` 1321
（total 6530）

ledger shred：
- `ledger/src/shred.rs` 1431、`shred/common.rs` 26、`shred/filter.rs` 1622、`shred/merkle.rs` 2939、`shred/merkle_tree.rs` 311、`shred/payload.rs` 283、`shred/shred_code.rs` 58、`shred/shred_data.rs` 32、`shred/stats.rs` 279、`shred/traits.rs` 84、`shred/wire.rs` 604、`shred/merkle/resigned_for_tests.rs`（待统计）

shred wire-format crate：
- `shred/wire-format/src/lib.rs` 11、`kind.rs` 66、`headers.rs` 79、`error.rs` 10（total 525）

core 侧衔接：
- `core/src/shred_fetch_stage.rs` 284、`core/src/window_service.rs` 536（旧 `core/src/window_service/` 目录 → 单文件）、`core/src/tvu.rs` 780、`core/src/repair/serve_repair.rs` 3588、`core/src/repair/block_id_repair_service.rs` 2016

## C. turbine 近 8 次提交（git log --oneline -- turbine/）
- `2d9e7875c5` turbine: stop shuffling once a node with no children finds itself (#17182)
- `3fe0084b53` AG cleanup: rm broadcast duplicates run from Turbine (#17112)  ← 「duplicates broadcast run」被删
- `136f38a3a2` refactor ledger: wire in FEC set configuration consts from wire-format crate (#16834)
- `46f6f158fe` votor: send FirstShred from blockstore instead of retransmit (#16774) ← FirstShred 来源变了
- `a7e314452a` sigverify test: append nonces to repair packets (#17048)
- `985e19e2e9` shred insert: reuse shred merkle root computed in sigverify downstream (#16835)
- `e4be3fd481` Network: Remove Multihoming Support (#16883) ← 多宿主（broadcast 双地址）被移除
- `16aa83d905` turbine: removes support for MigrationStatus (#16931) ← MigrationStatus 移除

## D. sr_tools.py anchors 输出（全文，符号+行号，HEAD 实测）

### D1. `turbine/src/broadcast_stage.rs`
- L47 mod broadcast_metrics / L48 mod broadcast_utils / L49 mod standard_broadcast_run
- L69 `type RecordReceiver`、L70 `type TransmitReceiver`、L77 `fn try_send_or_block`
- L96 `fn dispatch_shreds`、L111 `enum Error`、L144 `type Result`、L148 `struct Finalizer`（L159 Drop::drop）、L164 `struct BroadcastStage`
- impl BroadcastStage (L168..332)：L170 `run`、L197 `should_exit_on_error`、L234 `new`、L326 `join`
- L334 `fn update_peer_stats`、L344 `enum BroadcastSocket`、L350 `fn next_broadcast_leader_pubkey`、L365 `fn broadcast_shreds`
- L447 `impl From<BroadcastStage> for ...`（body<=2）
- tests mod L453：L478 fixed_leader_schedule_cache、L494 test_next_broadcast_leader_pubkey、L538 MockBroadcastStage、L544 setup_dummy_broadcast_service、L613 test_broadcast_ledger

### D2. `turbine/src/broadcast_stage/standard_broadcast_run.rs`
- L33 `struct StandardBroadcastRun`、L66 `enum BroadcastError`
- impl (L70..669)：L71 new、L110 is_broadcast_blacklisted、L114 blacklist_broadcast_slot、L127 reinitialize_state、L189 finish_prev_slot、L219 component_to_shreds、L274 maybe_update_parent_from_component、L291 parent_info_leaf、L300 test_process_receive_results、L329 process_receive_results、L511 insert、L541 update_insertion_metrics、L550 broadcast、L588 update_transmit_metrics、L597 report_and_reset_stats、L611 run、L641 transmit、L652 record
- tests mod L672：setup L702、new_child_bank L746、test_leader_schedule_cache L755、deshred_component L759、test_slot_start_broadcasts_header_only L769、broadcast_shred_limits_for_slot_time_features L881、test_interrupted_slot_last_shred L943、test_slot_interrupt L980、test_buffer_data_shreds L1130、test_slot_finish L1196、test_broadcast_blacklist L1235、test_update_shred_limits_from_bank L1345、test_component_to_shreds_max L1372、test_update_parent L1406

### D3. `turbine/src/cluster_nodes.rs`
- L50 enum Error、L57 enum NodeId、L67 struct ContactInfo、L73 struct Node、L78 struct ClusterNodes、L93 type LruCacheOnce、L95 struct ClusterNodesCache
- impl Node (L100..124)：L102 pubkey、L110 contact_info、L118 contact_info_mut
- impl ContactInfo (L126..156)：L128 pubkey、L133 wallclock、L138 tvu、L148 remove_tvu_addr
- L159 submit_metrics（impl 块 L158..198）
- L201 fn turbine_rng
- impl ClusterNodes 第一块 (L205..219)：L206 new、L214 get_broadcast_peer
- impl ClusterNodes 第二块 (L221..302)：L222 get_retransmit_addrs、L261 get_retransmit_parent
- 自由函数：L304 new_cluster_nodes、L333 get_nodes、L380 sort_and_dedup_nodes、L391 cmp_nodes_stake、L410 dedup_tvu_addrs、L461 get_retransmit_peers、L501 get_retransmit_parent（另一签名）、L613 get_broadcast_protocol、L618 get_root_distance
- impl：L515 `impl ClusterNodesCache` · new（L514..527）、L530 `impl ClusterNodesCache` · get（L529..585）
- From 实现：L589 From<Node> for NodeId、L596 From<Pubkey> for NodeId、L603 From<(&ContactInfo/Pubkey...)> for ContactInfo（L601..610，具体泛型读码确认）
- tests mod L681：make_test_cluster L630、test_complete_cluster_coverage L695、test_cluster_nodes_retransmit L780、test_cluster_nodes_broadcast L819、check_retransmit_nodes L860、test_get_retransmit_nodes L896、test_get_retransmit_nodes_round_trip L1015、test_sort_and_dedup_nodes L1047

### D4. `turbine/src/retransmit_stage.rs`
- L77 RetransmitShredOutput、L88 RetransmitSlotStats、L102 RetransmitStats、L122 RetransmitNotifiers、L127 WorkerContext
- impl RetransmitStats (L139..192)：L140 maybe_submit
- L194 ShredDeduper + impl (L199..232)：L200 new、L207 maybe_reset、L216 dedup
- L234 `type SlotLeaderCache`、L237 BatchStats（impl L255..268：L256 record_slot_stats）
- L270 RetransmitSocket（impl L275..288：L276 new）
- 自由函数：L290 retransmit_batch、L369 retransmit_shred、L432 get_retransmit_addrs
- L451 struct RetransmitStage + impl (L455..537)：L465 new、L534 join
- L539 StatsThreadContext、L549 add_assign（impl AddAssign for RetransmitSlotStats L548..573）
- L581 process_stats_update、impl RetransmitStats 第二块 (L616..689)：L619 new、L641 insert_slot_stats、L662 submit_slot_stats、L674 accumulate_job_counters
- impl RetransmitSlotStats (L691..742)：L692 record、L709 submit
- L745 notify_subscribers
- tests mod L764：get_keypair L775、test_shred_deduper L787

### D5. `turbine/src/sigverify_shreds.rs`
- L53 ShredSigverifyError、L59 `type RepairNonceLocationLookup`、L62 WorkerStats（L72 accumulate、L79 add_batch）、L90 WorkerCounters、L98 WorkerContext
- 自由函数：L106 verify_batch、L185 parse_verified_shred、L320 spawn_shred_sigverify、L385 run_shred_sigverify、L461 maybe_clear_retransmitter_signature、L474 get_slot_leaders、L499 count_discards
- L218 BatchJob、L223 BatchResult、L228 ShredSigverifyWorkers + impl (L232..318)：L233 new、L274 process_batches
- L522 ShredSigVerifyStats + impl (L538..599)：L541 new、L558 maybe_submit
- tests mod L602：new_sigverify_workers L626、new_sigverify_workers_with_cache L645、test_dedup_ignores_retransmitter_signature L668、test_sigverify_worker_panic_is_propagated L709、test_sigverify_shreds_verify_batches L762、test_maybe_clear_retransmitter_signature L817、test_parse_verified_shred_bytes_packet_is_zero_copy L862、test_sigverify_workers_fanout_aggregates_stats L904、test_sigverify_workers_dedup_across_batches L959、test_sigverify_workers_repair_shreds_are_deduped_but_not_discarded L1010、test_sigverify_workers_merkle_root_matches_shred L1088、test_sigverify_workers_repair_unknown_block_location L1164、test_run_shred_sigverify_does_not_retransmit_repaired_shreds L1224

### D6. `turbine/src/broadcast_stage/broadcast_utils.rs`
- L28 BroadcastItem、L35 ReceiveResults、L41 get_target_batch_bytes_default、L47 get_target_batch_pad_bytes、L52 get_max_batch_byte_count、L59 keep_coalescing_entries、L90 recv_slot_components、L104 recv_slot_components_maybe_empty、L231 get_chained_merkle_root_from_parent、L259 set_block_id_and_send
- tests mod L275：setup_test L287、oversized_entry L310、test_recv_slot_components_1 L326、test_recv_slot_components_does_not_pre_drain_queue L365、test_recv_slot_components_2 L396、test_marker_carryover_does_not_advance_last_tick_height L457、test_marker_preserves_entry_ordering L501、test_bank_change_then_marker_skips_empty_entry_batch L563、test_keep_coalescing_exact_boundary_exits L627、test_keep_coalescing_near_boundary_exits L644、test_keep_coalescing_not_close_enough_continues L664、test_keep_coalescing_hit_max L683、test_keep_coalescing_slot_ended L700

### D7. `turbine/src/broadcast_stage/broadcast_metrics.rs`
- L3 trait BroadcastStats（L4 update、L5 report_stats）
- L9 BroadcastShredBatchInfo、L17 TransmitShredsStats（impl L29..73：L30 update、L39 report_stats）
- L76 InsertShredsStats（impl L80..117：L81 update、L85 report_stats）
- L121 BatchCounter（L132 num_batches）、L138 SlotBroadcastStats（L142 get、L145 update）
- tests mod L179：TestStats L183、test_update_broadcast L203、test_update_multi_threaded L283

### D8. `turbine/src/lib.rs`（全文 18 行）
- `#![cfg(feature = "agave-unstable-api")]`
- pub mod: broadcast_stage / cluster_nodes / retransmit_stage / sigverify_shreds
- `pub use solana_net_utils::PinnedXdpSender as XdpSender;` ← XDP 发送器直接从 net_utils 转出
