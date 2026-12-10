# 证据：16 共识（Alpenglow Votor）— HEAD a949e797 核实

## 已确认删除（物理不存在，grep 全仓无匹配）
`core/src/consensus/{tower_vote_state,tower_storage,tower1_7_14,tower1_14_11,fork_choice,vote_stake_tracker,latest_validator_votes_for_frozen_banks}.rs`；
`core/src/{voting_service.rs 的 VoteOp/Tower 语义需重核}`（文件存在性待核）、`core/src/optimistic_confirmation_verifier.rs`、
`core/src/cluster_info_vote_listener.rs`、`core/src/cluster_slots_service.rs`、`core/src/banking_trace.rs`、`core/src/poh_service.rs`、`core/src/next_leader.rs`、
`core/src/repair/{ancestor_hashes_service,duplicate_shred_handler,epoch_slots_fundamental_verification,epoch_slots_full_replies,standard_reply}.rs`、`core/src/serve_repair/addr_cache.rs`。
`grep -rln 'TowerVoteState|tower_vote_state|Tower1_7_14|struct Tower\b|TowerStorage'` → 0 命中（全仓，排除 target）。
⇒ 旧篇 4/5/6/7/8/9/11/12 章（Tower 投票锁、浅阈值、切换证明、select_vote_and_reset_forks、TowerStorage、旧 vote tx）全部要改写为「已移除」+ 当前替代。

## core/src/consensus.rs（3 行，实测全文）
```
pub mod heaviest_subtree_fork_choice;
pub mod progress_map;
pub mod tree_diff;
```
⇒ 旧篇「3.1 consensus.rs 导出什么」（Tower/阈值/collect_vote_lockouts）完全失效。

## HSFC 现存使用方（grep）
`core/src/repair/repair_weighted_traversal.rs`、`core/src/repair/repair_weight.rs`、`core/src/repair/repair_generic_traversal.rs`、`core/src/consensus.rs`（仅 mod 声明）。
⇒ HSFC 现在只服务修复选路，不再服务投票选 fork。文件 `core/src/consensus/heaviest_subtree_fork_choice.rs` 存在。

## MigrationStatus（votor-messages/src/migration.rs，681 行）
- `enum MigrationPhase` +0 (L99) 五相位：`PreFeatureActivation` / `Migration { migration_slot, genesis_block: Option<Block>, genesis_cert: Option<Arc<GenesisCert>> }` / `ReadyToEnable { genesis_cert }` / `AlpenglowEnabled { genesis_cert }` / `FullAlpenglowEpoch { full_alpenglow_epoch(#[allow(dead_code)]), genesis_cert }`
- `struct MigrationStatus` +0 (L273)；`impl MigrationStatus` (L302..681)：
  `fn new +2`(304) `post_migration_status +13`(315) `enable_alpenglow_for_tests +31`(333) `initialize +46`(348) `set_pubkey +90`(392) `my_pubkey +95`(397) `log_phase +100`(402) `record_feature_activation +130`(432) `migration_slot +152`(454) `eligible_genesis_block +163`(465) `set_genesis_block +175`(477) `set_genesis_certificate +236`(538) `enable_alpenglow_during_startup +288`(590) `alpenglow_rooted_new_epoch +314`(616) `genesis_block +336`(638) `genesis_certificate +341`(643) `wait_for_migration_or_exit +360`(662)
- `impl MigrationPhase` (L143..269) 门闩：`is_pre_feature_activation +2`(145) `is_in_migration +7`(150) `is_ready_to_enable +12`(155) `is_alpenglow_enabled +18`(161) `is_full_alpenglow_epoch +25`(169) `is_alpenglow_block +32`(175) `qualifies_for_genesis_discovery +45`(188) `should_report_commitment_or_root +62`(205) `should_root_during_startup +76`(219) `should_publish_epoch_slots +86`(232) `should_send_votor_event +98`(244) `should_respond_to_ancestor_hashes_requests +103`(249) `should_have_alpenglow_ticks +110`(255) `should_allow_block_markers +115`(260) `should_use_double_merkle_block_id +121`(266)
- `const GENESIS_VOTE_THRESHOLD` +0 (L84) = `Fraction::from_percentage(82)`；注释 L81-83：`SWITCH_FORK_THRESHOLD - (1 - GENESIS_VOTE_THRESHOLD) = MIGRATION_MALICIOUS_THRESHOLD`，取 38% ⇒ 82%。
- 文件头注释 L10-15：跟踪 `GENESIS_VOTE_THRESHOLD`% 票、发现 ancestor block `G`。
- panic 文案 L522 / L575：两个不同 fork 都达到 `{GENESIS_VOTE_THRESHOLD}` ⇒ "We cannot recover without operator intervention"。

## VotorEvent（votor/src/event.rs · enum VotorEvent +0 = L50）13 变体（逐字）
`Block(CompletedBlock)` / `BlockNotarized(Block)` / `BlockNotarFallback(Block)` / `FirstShred(Slot)` / `ParentReady{slot,parent_block}` / `TimeoutCrashedLeader(Slot)` / `Timeout(Slot)` / `SafeToNotar(Block)` / `SafeToSkip(Slot)` / `ProduceWindow(LeaderWindowInfo)` / `Finalized{block, finalization_type}` / `Standstill(Slot)` / `SetIdentity`
`impl VotorEvent · fn should_ignore` 忽略 root 以下事件。

## EventHandler（votor/src/event_handler.rs）
`struct EventHandlerContext` L62；`enum EventLoopError` L78；`struct EventHandler` L87；`fn first_shred_event` L96；`struct LocalContext` L100；
`impl EventHandler` L114..1051：`fn new +1`(115，线程 `solVotorEvLoop` L117) `event_loop +14`(128) `handle_parent_ready_event +134`(248) `handle_event +184`(298) `record_window_start +503`(617) `add_missing_parent_ready +537`(651) `handle_set_identity +584`(698) `send_vote_history_to_consensus_pool +634`(748) `get_block_parent_block +651`(765) `try_notar +680`(794) `check_pending_blocks +737`(851) `try_final +771`(885) `try_skip_window +802`(916) `refresh_votes +833`(947) `check_rootable_blocks_and_bank_hash_mismatches +869`(983) `join +1034`(1048)
自由函数 `fn request_repair` L1054、`fn request_switch` L1065。`mod tests` L1073。

## 常量（votor/src/common.rs，实测）
`MAX_NOTAR_FALLBACK_BLOCKS = 4`(L10)；`SAFE_TO_NOTAR_MIN_NOTARIZE_ONLY = Fraction::from_percentage(40)`(L12)；
`SAFE_TO_NOTAR_MIN_NOTARIZE_FOR_NOTARIZE_OR_SKIP = 20%`(L13-14)；`SAFE_TO_NOTAR_MIN_NOTARIZE_AND_SKIP = 60%`(L15-16)；
`SAFE_TO_SKIP_THRESHOLD = 40%`(L17)；`DELTA = 250ms`(L20)；`DELTA_TIMEOUT = 400ms`(L25)；`DELTA_STANDSTILL = 10_000ms`(L28)；
`fn nonblocking_send`（满则丢，warn）、`fn blocking_send`（满则阻塞）。

## timer（votor/src/timer_manager/timers.rs）
`const MAX_TIMEOUT = 3600s`(L14)；`fn calculate_timeout_multiplier`(L19) → `1.05_f64.powi(leader_windows)`(L29)；
超时 = `delta_timeout * multiplier` clamp 到 MAX_TIMEOUT(L45)；字段 `delta_first_fec_set`(L37)、注释 L92-94：正确 leader 最多花 `delta_first_fec_set`，超时点 = `delta_first_fec_set + delta_timeout` 之后。`MAX_TIMEOUT` 溢出保护测试 L488。

## 证书（votor-messages/src/certificate.rs）
`struct GenesisCert` L21、`struct NotarCert` L30、`struct FinalizeCert` L39、`struct FastFinalizeCert` L48；
`enum CertificateType` L70（变体含 `Notarize(Block)`、`NotarizeFallback`、`Skip`、`Finalize`、`FinalizeFast(Block)` L74、`Genesis(Block)` L82）；
`impl CertificateType · fn threshold`(L111)：Finalize/Skip/Notarize/NotarizeFallback = 60%(L113-116)，FinalizeFast = 80%(L117)，Genesis = GENESIS_VOTE_THRESHOLD(L118)。
`votor/src/consensus_pool.rs · impl ConsensusPool · fn get_highest_finalization_certs`(L582) 返回 `Option<ValidatedBlockFinalizationCert>`。

## ConsensusPool（votor/src/consensus_pool.rs）
`fn add_pool_msg`(L263) `highest_finalized_slot`(L411) `block_has_notar_fallback_or_stronger`(L479) `take_pending_safe_to_notar`(L486) `add_to_pending_safe_to_notar`(L491) `maybe_prune(root)`(L536) `maybe_report`(L551) `do_report`(L555) `get_certs_for_standstill`(L559) `get_highest_finalization_certs`(L582)。
子模块目录：`votor/src/consensus_pool/{parent_ready_tracker.rs, slot_stake_counters.rs, stats.rs, vote_pool.rs}`；
`votor/src/consensus_pool_service/{staked_status.rs, stats.rs}`；`votor/src/event_handler/stats.rs`；`votor/src/timer_manager/{stats.rs, timers.rs}`。
线程名 `solVotorPoolSvc`（consensus_pool_service.rs L168）；standstill 判定 `standstill_timer.elapsed() > DELTA_STANDSTILL`（consensus_pool_service.rs L311）。

## VoteHistory / 落盘（votor/src/vote_history.rs、vote_history_storage.rs）
`enum VoteHistoryVersions` L25；`struct VoteHistory` L49；`impl VoteHistory` L91..329：
`new +1`(92) `voted +10`(101) `initialize_genesis +18`(109) `voted_notar +44`(135) `voted_notar_fallback +50`(141) `voted_skip_fallback +58`(149) `skipped +64`(155) `its_over +70`(161) `votes_cast_since +77`(168) `bad_window +91`(182) `is_block_notarized +98`(189) `is_parent_ready +102`(193) `root +109`(200) `add_vote +114`(205) `add_block_notarized +165`(256) `add_parent_ready +175`(266) `highest_parent_ready_slot +191`(282) `highest_parent_ready +195`(286) `set_root +207`(298) `save +221`(312) `restore +232`(323)；`enum VoteHistoryError` L332。
存储：`type VoteHistoryWincodeConfig` L24、`fn vote_history_wincode_config` L27、`enum SavedVoteHistoryVersions` L42（`try_into_vote_history +5`(47)、`serialize_into +28`(70)、`pubkey +33`(75)）、`struct SavedVoteHistory` L97（`impl SavedVoteHistory · fn new +9`(106)）、
`trait VoteHistoryStorage` L125（`load` L126 / `store` L127）、`struct NullVoteHistoryStorage` L131（`impl VoteHistoryStorage for NullVoteHistoryStorage` L133：`load +1`(134) `store +7`(140)）、
`struct FileVoteHistoryStorage` L146（`impl FileVoteHistoryStorage` L150：`new +1`(151)、`filename +5`(155)）。
（votor/src/vote_history_storage.rs L244（测试）断言 `MAX_NOTAR_FALLBACK_BLOCKS == 4`。）

## 投票发送（votor/src/voting_utils.rs、voting_service.rs）
`enum GenerateVoteTxResult` L37（`is_non_voting +2`(69)、`is_hot_spare +6`(73)、`is_invalid_config +10`(77)、`is_transient_error +22`(89)）；
`enum VoteError` L103；`struct VotingContext` L115；`fn get_or_insert_bls_keypair` L134；`fn generate_vote_tx` L152；`fn create_vote_message` L235；
`fn handle_skippable_vote_error` L267；`fn insert_vote_and_create_bls_message` L288；`fn create_and_send_own_vote_message` L313；`fn generate_refresh_vote_message` L357。
`voting_service.rs`：`const STANDSTILL_REFRESH_BATCH_SIZE = 20`(L36)；`fn votor_rate_limit_pps`(L59) = `new_packets_per_second + STANDSTILL_REFRESH_BATCH_SIZE`(L54)；注释 L43：`pps = NEW_PACKETS_PER_SLOT * 1000 / slot_duration_ms + STANDSTILL_REFRESH_BATCH_SIZE`；
`reward_slot = vote.slot() + NUM_SLOTS_FOR_REWARD`(L156)；线程 `solVotorVoteSvc`(L96)。
`peer_list_updater.rs`：线程 `solVotorPeerUpd`(L178)；epoch 选取注释 L67-71：`epoch(root - NUM_SLOTS_FOR_REWARD)`、`epoch(root)`，接近 epoch 末加 `epoch(root)+1`；`NUM_SLOTS_FOR_VERIFY` 是「票/证书被接受时相对 root 最远」。

## 传输（votor-transport）
`lib.rs`：`MAX_ALPENGLOW_VOTE_ACCOUNTS = 2000`(L40)、`MAX_INBOUND_CONNECTIONS_PER_PEER = 2`(L46)、`PEER_RATE_LIMIT_BURST_WINDOW = 1s`(L62)、`PEER_RATE_LIMIT_DOS_WINDOW = 60s`(L71)、
`HANDSHAKE_GLOBAL_RATE = MAX_ALPENGLOW_VOTE_ACCOUNTS`(L81)、`HANDSHAKE_BURST = 400`(L86)、`MAX_INFLIGHT_HANDSHAKES = HANDSHAKE_GLOBAL_RATE * HANDSHAKE_TIMEOUT_ms / 1000`(L102-103)、
`HANDSHAKE_DRAIN_RATE`(L108)、`MAX_INCOMING_DELAY = HANDSHAKE_BURST*1000/HANDSHAKE_GLOBAL_RATE = 200ms`(L123)、`ALPENGLOW_ALPN = b"alpenglow-v1"`(L129)、`MAX_ENDPOINTS = 8`(L132)。
`transport.rs`：`MAX_IDLE_TIMEOUT = 5s`(L18)、`KEEP_ALIVE_INTERVAL = 2s`(L21)、`fn compute_max_incoming`、`new_transport_config` / `new_server_config` / `new_client_config`、`cfg.retry_token_lifetime(MAX_IDLE_TIMEOUT)`(L78)、per-endpoint rate = `HANDSHAKE_DRAIN_RATE / num_endpoints`(L30)。
`endpoint.rs`：`QuicDatagramEndpoint` 定义 L62、`impl QuicDatagramEndpoint` L77、`fn spawn +15`(L92)、`ENDPOINT_SHUTDOWN_TIMEOUT = 2s`、`BAN_CHANNEL_CAPACITY = 4000`；ingress = crossbeam `Sender<Datagram>`；egress = tokio mpsc `Sender<EgressMessage>`（`Broadcast(Bytes)` / `Unicast{peer,message}`）。
`server.rs`：`impl AcceptLoop · fn new / fn run +20`；`impl InboundLoop · fn new / fn run +46`。
`client.rs`：`RECONCILE_INTERVAL = 1s`、`impl OutboundLoop · fn new / fn run +24`。

## BLS 验签（bls-sigverify、bls-cert-verify）
`bls_sigverifier.rs`：`NUM_SLOTS_FOR_VERIFY = MAX_SHRED_SLOT_DISTANCE_FROM_ROOT`(L59)、注释 L67「接受到 R + NUM_SLOTS_FOR_VERIFY」、
`MAX_VOTE_SLOT_DISTANCE_FROM_ROOT = NUM_SLOTS_FOR_VERIFY + 1 + MAX_VOTE_SLOT_DISTANCE_FROM_PARENT_READY`(L71-72)、`MAX_VOTE_SLOT_DISTANCE_FROM_PARENT_READY = 40`、
`fn max_admitted_vote_slot(root_slot, highest_parent_ready_slot)`(L74)、字段 `highest_parent_ready: Arc<RwLock<(Slot, Block)>>(L89/L144)`、
证书丢弃判断 `cert_slot > root_slot + NUM_SLOTS_FOR_VERIFY`(L370)、`BAN_TIMEOUT = 10s`(L83)、主线程 `solSigVerBLS`(L134)、rayon 工作线程 `solSigVerBLS{i:02}`(L172)、`const SOFT_RECEIVE_CAP = 5000`(L197 局部)、ban 调用 `self.ban_sender.ban(pk, BAN_TIMEOUT)`(L520)。
`bls-cert-verify/src/cert_verify.rs`：`pub fn verify_certificate`(L74)、`fn verify_stake`(L121)、`pub fn verify_base2<S: AsSignatureAffine>`(L144)、`fn verify_base3`(L178)、`fn check_disjoint(ranks,&BitVec<u8>, fallback_ranks)`(L272)。
crate 存在：workspace members 含 `bls-cert-verify`、`bls-sigverify`（Cargo.toml L12-13；依赖 L196-197 `=5.0.0-alpha.2`）。
BLS 库为外部 crate：`Cargo.toml` L372 `solana-bls-signatures = { version = "4.1.0", features = ["portable","serde"] }`（无本地 bls-signature/ 目录）。

## Votor 装配（core/src/tvu.rs，行号实测）
`bls_sigverifier::spawn_service`(L322) → `SigVerifierChannels::new`(L333) → `ShredFetchStage::new`(L348) → `RetransmitStage::new`(L362) → `spawn_shred_sigverify`(L373) →
`repair_event_sender/receiver = bounded(100)`(L393) → `BlockIdRepairChannels`(L400) → `LatestSwitchRequest::default()`(L406) → `WindowService::new`(L430，内含 `RepairServiceChannels::new(verified_voter_slots_receiver)` L422、`WindowServiceChannels::new` L423) →
`AggregateCommitmentService::new`(L447) → `VotorConfig{...}`(L456) → `Votor::new`(L490) → `ReplaySenders`(L492)/`ReplayReceivers`(L507)/`ReplayStageConfig`(L515) →
`VotingService::new`(L532) → `CostUpdateService`(L541) → `DropBankService`(L543) → `ReplayStage::new`(L545) → `BlockstoreCleanupService`(L547)。
`(bls_sender, bls_receiver) = bounded(MAX_BLS_MESSAGES_TO_SEND)`(L445)；`(footer_certs_sender, footer_certs_receiver) = bounded(MAX_ALPENGLOW_PACKET_NUM)`(L454)。
结构体字段：`votor: Votor`(L109)、`commitment_service`(L110)、`votor_transport_endpoint: QuicDatagramEndpoint`(L111)、`votor_transport_runtime: Option<TokioRuntime>`(L113)、`peer_list_service: PeerListService`(L106)。
`AlpenglowInitializationState`(L224)、`votor_server_sockets: Vec<QuicSocket>`(L179)、`votor_client_socket: QuicSocket`(L181)、`votor_peer_overrides: Arc<ArcSwap<HashMap<Pubkey, Option<SocketAddr>>>>`(L183)。
`verified_voter_slots_sender: EvictingSender<VerifiedVotorSlotsMessage>`(L213)。

## ReplayStage（core/src/replay_stage.rs，2211 行；旧篇引用 4000+ 行已失效）
`mod dead_slots` L78、`mod update_parent` L81；`enum ForkReplayMode` L95；`enum ReplayStageError` L101；`struct Finalizer` L115；
`struct ReplaySlotFromBlockstore` L132（`fn freshest_leader_window` L151）；`struct BankReplayTracker` L162；`struct BankReplayResultTracker` L171；`enum SchedulerReplayOutcome` L179；
`struct CompletedBankReplay` L184；`struct ActiveBanksOutcome` L195；`struct ProcessActiveBanksContext` L202；`struct ProcessBankForksContext` L218；`struct NewBankForksContext` L250；
`struct ReplayStageConfig` L266；`struct ReplaySenders` L283；`struct ReplayReceivers` L298；`struct ReplayLoopTiming` L308（`impl ReplayLoopTiming` L323：`update +1`(324)、`maybe_submit +14`(337)）；
`struct ReplayStage` L401；`impl ReplayStage` L405..2211：
`has_active_leader_bank +1`(406) `new +14`(419) `alpenglow_handle_newly_frozen_banks +328`(733) `initialize_progress +354`(773) `process_switch_bank_events +402`(807) `leader_bank_shreds_pending +561`(966) `clear_slots +567`(972) `recycle_async_verification +684`(1089) `replay_blockstore_into_bank +696`(1101) `maybe_report_vat_health +728`(1133) `prepare_active_bank_for_replay +765`(1170) `prepare_active_banks_for_replay +817`(1222) `replay_active_bank +853`(1258) `leader_is_me +895`(1300) `replay_active_banks +899`(1304) `complete_scheduler_replay +965`(1370) `complete_replay_verification +987`(1392) `complete_bank_replay +1015`(1420) `process_replay_results +1051`(1456) `process_active_banks +1314`(1719) `maybe_notify_of_optimistic_parent +1353`(1758) `try_send_latest_optimistic_parent +1421`(1826) `process_bank_forks_commands +1488`(1893) `process_set_root_command +1510`(1915) `process_bank_forks_command +1562`(1967) `generate_new_bank_forks +1624`(2029) `join +1803`(2208)。
字段 `migration_status: Arc<MigrationStatus>` L215；import `migration::MigrationStatus` L20。
⇒ 无 `select_vote_and_reset_forks`、无 `compute_bank_stats`、无 `handle_votable_bank`、无 `collect_vote_lockouts`。

## ProgressMap（core/src/consensus/progress_map.rs）
`struct ForkProgress` L26（`new +11`(37)、`new_from_bank +30`(55)、`mark_dead +48`(73)）；`struct ProgressMap` L79（`insert +22`(101)、`increment_num_bank_switches +31`(110)、`handle_new_root +40`(119)）。

## commitment / root（votor/src）
`commitment.rs`：`enum CommitmentType` L7、`struct CommitmentAggregationData` L15、`fn update_commitment_cache` L21。
`root_utils.rs`：`struct RootContext` L30、`fn set_root` L37、`fn check_and_handle_new_root` L102、`fn set_bank_forks_root` L203。
`consensus_metrics.rs`：线程 `solVotorMetrics`(L115，Builder L114)。

## 特性开关与 CLI
`feature-set/src/lib.rs`：字段 `pub alpenglow: bool`(L46)、`pub alpenglow_fast_leader_handover: bool`(L47)；`alpenglow: is_active(&alpenglow::ID)`(L141)；`pub mod alpenglow`(L1365)、`pub mod alpenglow_fast_leader_handover`(L1602)；激活清单 L2586 / L2790。
`validator/src/commands/run/args.rs`：`num_votor_endpoints`（long `--num-votor-endpoints`，L563-569）、`votor_peer_overrides`（long `--votor-peer-overrides`，L572-580）。

## 补核：votor-messages 类型（实测，HEAD a949e797）
- `votor-messages/src/vote.rs`：`enum Vote` L10 六变体 = `Notarize(NotarizationVote)` / `Finalize(FinalizationVote)` / `Skip(SkipVote)` / `NotarizeFallback(NotarizationFallbackVote)` / `SkipFallback(SkipFallbackVote)` / `Genesis(GenesisVote)`（注释：Genesis 仅用于 TowerBFT→Alpenglow 迁移）；构造函数 `new_notarization_vote(Block)` L25、`new_finalization_vote(Slot)` L28、`new_skip_vote(Slot)` L31；子结构 `NotarizationVote{block}` L139、`FinalizationVote{slot}` L146、`SkipVote{slot}` L155（注释「表示要 skip 的一段 slot，两端含」）、`NotarizationFallbackVote{block}` L162、`SkipFallbackVote{slot}` L169、`GenesisVote{block}` L176。
- `votor-messages/src/consensus_message.rs`：`const BLS_KEYPAIR_DERIVE_SEED: &[u8;9] = b"alpenglow"` L21；`struct BlockId` L47（`as_bytes` L65、`to_hash` L70）；`struct Block{slot, block_id}` L105；`struct VoteMessage{vote, signature: SignatureAffine, rank: u16, stake: NonZeroStake}` L125；`enum ConsensusMessage{Vote(VoteMessage), Certificate(Certificate)}` L139。
- `votor-messages/src/finalized_slot.rs`：`enum FinalizedSlot{Slow(Slot), Fast(Slot)}` L9；`impl Ord` 注释「同 slot 时优先 Fast」。
- `votor-messages/src/wire.rs`：`struct WireCertSignature` L113、`struct WireBlockCertMessage` L145、`struct ExpectedShredVersion(pub u16)` L261、`struct WireConsensusMessageV1` L266、`enum VersionedWireConsensusMessage` L338（`deserialize_with_expected_shred_version` L376、`new` L389、`new_from_vote` L395、`new_from_cert` L401、`slot` L407）、`enum VotePayloadToSign` L426（`new_from_vote` L479、`to_hashed_msg` L521）、`fn get_vote_payload_to_sign(vote, shred_version)` L555。
- `votor-messages/src/reward_certificate.rs`：`const NUM_SLOTS_FOR_REWARD: u64 = 8` L20；`enum RewardCertError` L24、`struct SkipRewardCertificate` L34、`struct NotarRewardCertificate` L88、`enum BuildRewardCertsRespError` L147。

## 补核：votor/src 其余模块（实测）
- `votor/src/lib.rs` L1 `#![cfg(feature = "agave-unstable-api")]`；pub mod：aggregate_accumulator, commitment, common, consensus_metrics, consensus_pool, event, peer_list_updater, root_utils, slot_clock, vote_history, vote_history_storage, voting_service, voting_utils, votor；私有 mod：consensus_pool_service, event_handler, timer_manager。
- `votor/src/event.rs`：`enum SwitchBankEvent` L156（唯一变体 `Switch{block: Block}`）；`impl Ord` L173：先比 slot，同 slot **较小 block_id 优先**；`struct LatestSwitchRequest(Arc<Mutex<Option<SwitchBankEvent>>>)` L194（`try_advance` L200 只接受严格更新、`take` L211）。注释 L188-192：用单格而非 channel，因为 replay 只关心最新事件，满 channel 会阻塞 Votor。
- `votor/src/aggregate_accumulator.rs`：`enum AggregateAccumulatorError` L21、`struct AggregateAccumulator` L39（`new(max_validators)` L47、`add_aggregate` L66、`add_own_vote_message` L81、`try_build_base2_cert` L98、`into_sig_and_ranks` L182、`stake` L192）。
- `votor/src/slot_clock.rs`：`struct AlpenglowSlotInfo` L13、`struct SharedAlpenglowSlotClock(Arc<ArcSwapOption<AlpenglowSlotInfo>>)` L24（`update` L31、`update_leader` L51、`load` L67）。
- `votor/src/consensus_pool/vote_pool.rs`：`struct VotePool` L28（`impl` L33..171：`new +1`34、`try_produce_cert +8`41、`add_pool_vote +115`148）、`enum VotePoolError` L174、`struct VotePools` L188（`impl` L195..276：`new +1`196、`add_pool_vote +16`211、`purge +53`248）、`struct AccumulatorsFreeList` L280（`allocate +1`298、`recycle +8`305）。
- `core/src/voting_service.rs` **不存在**（旧 vote-tx 投票服务整体删除）。
- `ExitOnDrop`（定义于 votor/src/votor.rs）使用点：event_handler.rs L142、consensus_pool_service.rs L171、timer_manager.rs L11 —— 任一 votor 线程退出即触发 validator Exit。
- 文件时间戳：votor/**、core/** 关键文件 mtime = 2026-12-09 10:28（HEAD 检出）；`votor/src/timer_manager/stats.rs` 2026-08-08（该文件自基线未变）。

## 待核（尚未逐行验证，写文档时须标 [待核] 或再查）
- `runtime/src/bank_forks_controller.rs` 内部实现细节（trait 已核：`insert_bank` 71 / `enqueue_set_root(Block)` 73 / `clear_bank` 75）。
- `VotorConfig` 各字段的默认值/构造位置（字段清单已核，见 b7 记录）。
