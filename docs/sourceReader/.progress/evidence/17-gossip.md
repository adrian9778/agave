# 17-gossip 漂移取证

采集时间：2026-12-09 14:20 (Asia/Shanghai)
采集人：drift-17（subagent）
命令基线：`python3 docs/sourceReader/.progress/sr_drift.py --gone core` / `--new core` / `--pairs core`，均在本仓库根执行，输出为原始逐行摘录。

## 漂移取证（--gone/--new/--pairs）

### --gone core（BASELINE-ONLY removed，共 30 条；与 gossip / cluster_info / vote_listener / cluster_slots / next_leader / epoch_slots / duplicate_shred 相关的行如下）

gossip 主题相关（6 条）：

- `core/src/cluster_info_vote_listener.rs`
- `core/src/cluster_slots_service.rs`
- `core/src/cluster_slots_service/cluster_slots.rs`
- `core/src/cluster_slots_service/slot_supporters.rs`
- `core/src/next_leader.rs`
- `core/src/unfrozen_gossip_verified_vote_hashes.rs`

按关键词逐项对照说明：

- `gossip`：命中 `core/src/unfrozen_gossip_verified_vote_hashes.rs`（文件名含 gossip）
- `cluster_info`：命中 `core/src/cluster_info_vote_listener.rs`
- `vote_listener`：同上，`core/src/cluster_info_vote_listener.rs`
- `cluster_slots`：命中 `core/src/cluster_slots_service.rs`、`core/src/cluster_slots_service/cluster_slots.rs`、`core/src/cluster_slots_service/slot_supporters.rs`
- `next_leader`：命中 `core/src/next_leader.rs`
- `epoch_slots`：**0 命中**（--gone 输出中无任何 epoch_slots 路径）
- `duplicate_shred`：**0 命中**（--gone 输出中无任何 duplicate_shred 路径）

--gone 全量 30 条原始输出（供交叉核对，非仅 gossip 主题）：

```
BASELINE-ONLY removed (30):
  core/.gitignore
  core/benches/consensus.rs
  core/src/banking_simulation.rs
  core/src/banking_stage/latest_validator_vote_packet.rs
  core/src/banking_stage/leader_slot_metrics.rs
  core/src/banking_stage/vote_packet_receiver.rs
  core/src/banking_stage/vote_storage.rs
  core/src/banking_stage/vote_worker.rs
  core/src/banking_trace.rs
  core/src/cluster_info_vote_listener.rs
  core/src/cluster_slots_service.rs
  core/src/cluster_slots_service/cluster_slots.rs
  core/src/cluster_slots_service/slot_supporters.rs
  core/src/consensus/fork_choice.rs
  core/src/consensus/latest_validator_votes_for_frozen_banks.rs
  core/src/consensus/tower1_14_11.rs
  core/src/consensus/tower1_7_14.rs
  core/src/consensus/tower_storage.rs
  core/src/consensus/tower_vote_state.rs
  core/src/consensus/vote_stake_tracker.rs
  core/src/next_leader.rs
  core/src/optimistic_confirmation_verifier.rs
  core/src/repair/ancestor_hashes_service.rs
  core/src/repair/cluster_slot_state_verifier.rs
  core/src/repair/duplicate_repair_status.rs
  core/src/unfrozen_gossip_verified_vote_hashes.rs
  core/src/vote_simulator.rs
  core/src/voting_service.rs
  core/src/warm_quic_cache_service.rs
  core/tests/fork-selection.rs
```

注：`core/src/repair/cluster_slot_state_verifier.rs` 含 "cluster" 但不含完整关键词 `cluster_slots`/`cluster_info`，按用户给定关键词集不计入 gossip 主题行，仅在此备注。

### --new core（NEW-UNDOCUMENTED，共 2 条；gossip 相关行摘录）

gossip 主题相关：**0 条**。

--new 全量 2 条原始输出：

```
NEW-UNDOCUMENTED (2):
  core/src/banking_channels.rs
  core/src/banking_stage/alpenglow_timing.rs
```

两个新增未归档路径均属 banking 主题，与 gossip 无关。

### --pairs core（removed-path vs live-path sharing the same basename，共 2 对；gossip 相关摘录）

gossip 主题相关：**0 对**。

--pairs 全量 2 对原始输出：

```
removed-path vs live-path sharing the same basename:
  core/benches/consensus.rs  ->  core/src/consensus.rs
  core/src/voting_service.rs  ->  votor/src/voting_service.rs
```

两对搬家对照分别为 consensus 与 voting_service（后者搬去 votor crate），均非 gossip 主题。

## gossip 文件清单

用户指定路径 `core/src/gossip/` **不存在**（`ls` 报 `No such file or directory`）。全仓 `find -type d -iname "*gossip*"` 实际定位 gossip 代码位于顶层 crate 目录 `gossip/`（另有 `gossip-cli/` 与 `conformance/tests/gossip/` 两个相邻目录）。以下按实际存在目录 `gossip/src/` 记录行数（`wc -l`，共 27 个 .rs 文件，合计 15179 行）：

```
    3560 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/cluster_info.rs
     663 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/cluster_info_metrics.rs
    1147 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/contact_info.rs
     197 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/contact_info_notifier.rs
    1780 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/crds.rs
     294 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/crds_data.rs
     111 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/crds_entry.rs
      24 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/crds_filter.rs
     469 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/crds_gossip.rs
       8 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/crds_gossip_error.rs
    1584 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/crds_gossip_pull.rs
     659 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/crds_gossip_push.rs
     336 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/crds_shards.rs
     434 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/crds_value.rs
       9 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/epoch_specs.rs
      28 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/gossip_error.rs
     563 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/gossip_service.rs
      38 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/lib.rs
     345 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/node.rs
     703 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/ping_pong.rs
     772 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/protocol.rs
     360 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/push_active_set.rs
     258 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/received_cache.rs
      78 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/sigverify_cache.rs
     191 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/tlv.rs
     568 /Users/vincent/workspace/13_RUST/solana/agave/gossip/src/weighted_shuffle.rs
   15179 total
```

目录结构补充（`gossip/` 完整文件树）：

```
gossip/.gitignore
gossip/Cargo.toml
gossip/benches/crds.rs
gossip/benches/crds_gossip_pull.rs
gossip/benches/crds_shards.rs
gossip/benches/weighted_shuffle.rs
gossip/src/*.rs   （27 个，见上表）
gossip/tests/crds_gossip.rs
gossip/tests/gossip.rs
```

## 搬家对照

--pairs 输出中与 gossip 主题相关的「删除路径 -> 现存同基名路径」搬家对照：**无**。

全量 2 对（非 gossip 主题，仅备查）：

| 删除路径 | 现存同基名路径 |
|---|---|
| `core/benches/consensus.rs` | `core/src/consensus.rs` |
| `core/src/voting_service.rs` | `votor/src/voting_service.rs` |

gossip 主题在 --gone 中被删的 6 个路径（cluster_info_vote_listener / cluster_slots_service{,/cluster_slots,/slot_supporters} / next_leader / unfrozen_gossip_verified_vote_hashes）**没有同基名现存文件**与之配对，即 --pairs 未发现它们的搬家落点；结合 `gossip/src/` 现有文件清单中也不存在这些基名，这 6 个删除路径在当前工作区没有同基名继任者（去向需按符号级迁移另行取证，非本文件范围）。

---

## 附：refresh-17 补充取证（2026-12-09，gossip/ crate 内删除与新形态）

注：`sr_tools.py` 无 `anchors` 子命令（调用报错）；改用 `sr_tools.py offset` / `outline` / `git grep` 取证。以下均为对 HEAD `a949e797668070e5493bca693c5f1e9fced8b161`（分支 adrian）直接取证。

### A. git diff edced10b..HEAD -- gossip/ 中被删除的文件（git --name-status D）

- `gossip/src/duplicate_shred.rs`（基线 1223 行）、`gossip/src/duplicate_shred_handler.rs`（516 行）、`gossip/src/duplicate_shred_listener.rs`（132 行）
- `gossip/src/epoch_slots.rs`（700 行）
- `gossip/src/restart_crds_values.rs`（585 行）
- `gossip/src/harness.rs`（59 行）、`gossip/src/wire_format_tests.rs`（69 行）
- `gossip/tests/conformance/{main,fixtures,helpers,tests}.rs`（conformance 整目录）

### B. 基线存在、HEAD 已删除的 ClusterInfo 方法（git grep edced10b -- gossip/src/cluster_info.rs 命中行）

- `pub fn push_lowest_slot(&self, min: Slot)`（基线 L770）
- `pub fn push_epoch_slots(&self, mut update: &[Slot])`（基线 L792）
- `pub fn push_vote_at_index(&self, vote: Transaction, vote_index: u8, self_keypair: &Keypair)`（基线 L895）
- `pub fn push_vote(&self, tower: &[Slot], vote: Transaction)`（基线 L952）
- `pub fn get_votes(&self, cursor: &mut Cursor) -> Vec<Transaction>`（基线 L1023）
- `pub fn get_votes_with_labels(...)`（基线 L1039）
- `pub fn push_duplicate_shred(...)`（基线 L1058）

### C. `ClusterInfo::push_epoch_state` 在基线全仓 `git grep -rn "push_epoch_state" edced10b` 零命中（exit 0 无输出）→ 本篇不将其列为「已删除的 ClusterInfo 方法」，作为待确认项上报。

### D. HEAD `CrdsData` 只剩两个活跃变体（gossip/src/crds_data.rs L37..70）

- 活跃：`SnapshotHashes`、`ContactInfo`。
- 其余 12 个变体全部 `Deprecated`（`Vote` / `LowestSlot` / `EpochSlots` / `NodeInstance` / `DuplicateShred` / `LegacyVersion` / `Version` / `LegacyContactInfo` / `LegacySnapshotHashes` / `AccountsHashes` / `RestartLastVotedForkSlots` / `RestartHeaviestFork`），反序列化被 `reject_deserialize!` 拒绝（crds_data.rs L21、L266..293 `test_deprecated_values_fail_deserialization`）。
- `gossip/src/crds_filter.rs` `should_retain_crds_value`（L6..23）：仅 ContactInfo 与 SnapshotHashes 返回 true，其余全 false。
- `gossip/src/crds_value.rs` `CrdsValueLabel`（L82）只剩 `SnapshotHashes(Pubkey)` / `ContactInfo(Pubkey)` 两变体。

### E. HEAD 关键常量（实测行号）

- gossip/src/cluster_info.rs：`GOSSIP_SLEEP_MILLIS=100`(L93)、`PULL_REQUEST_PERIOD=5`(L95)、`SIGVERIFY_BATCH_CAPACITY=64`(L102)、`CHANNEL_CONSUME_CAPACITY=4`(L118)、`GOSSIP_INGRESS_CHANNEL_CAPACITY=128`(L124)、`GOSSIP_CHANNEL_CAPACITY=4096`(L130)、`GOSSIP_PING_CACHE_CAPACITY=126976`(L132)、`GOSSIP_PING_CACHE_TTL=1280s`(L133)、`GOSSIP_PING_CACHE_OUTSTANDING_PING_TIMEOUT_MS=1000..2000`(L135)、`GOSSIP_PULL_SCAN_BUDGET_*`(L138..142)、`CRDS_UNIQUE_PUBKEY_CAPACITY=8192`(L156)、`DEFAULT_NUM_TVU_RETRANSMIT_SOCKETS=12`(L162)、`DEFAULT_NUM_VOTOR_QUIC_ENDPOINTS=1`(L165)。
- gossip/src/crds.rs：`CRDS_SHARDS_BITS=12`(L57)、`SIGNATURE_SAMPLE_LEADING_ZEROS=19`(L63)、`LOCK_CHUNK_SIZE=128`(L66)。
- gossip/src/crds_gossip_push.rs：`CRDS_GOSSIP_PUSH_FANOUT=9`(L46)、`CRDS_GOSSIP_PUSH_MSG_TIMEOUT_MS=15000`(L50)、`CRDS_GOSSIP_PRUNE_MSG_TIMEOUT_MS=500`(L51)、`CRDS_GOSSIP_PRUNE_STAKE_THRESHOLD_PCT=0.15`(L52)、`CRDS_GOSSIP_PRUNE_MIN_INGRESS_NODES=2`(L53)、`CRDS_GOSSIP_PUSH_ACTIVE_SET_SIZE=12`(L54)。
- gossip/src/protocol.rs：`PUSH_MESSAGE_MAX_PAYLOAD_SIZE=PACKET_DATA_SIZE-44`(L30)、`MAX_INCREMENTAL_SNAPSHOT_HASHES=25`(L38)、`MAX_PRUNE_DATA_NODES=32`(L41)、`GOSSIP_PING_TOKEN_SIZE=32`(L45)、`PULL_RESPONSE_MIN_SERIALIZED_SIZE=161`(L47)。
- gossip/src/sigverify_cache.rs：`CAPACITY=16384`(L25)；`SigVerifyCache` L10（`verifying_keys` + `verified_values` 双 LRU）。
- gossip/src/push_active_set.rs：`NUM_PUSH_ACTIVE_SET_ENTRIES=25`(L11)。
- gossip/src/received_cache.rs：`MIN_NUM_UPSERTS=20`(L20)。
- gossip/src/contact_info.rs：`SOCKET_TAG_*` 常量 L38..51（GOSSIP=0 / SERVE_REPAIR_QUIC=1(not in use) / RPC=2 / RPC_PUBSUB=3 / SERVE_REPAIR=4 / TPU=5(not in use) / TPU_FORWARDS=6(not in use) / TPU_FORWARDS_QUIC=7 / TPU_QUIC=8 / TPU_VOTE=9(not in use) / TVU=10 / TVU_QUIC=11(not in use) / TPU_VOTE_QUIC=12(not in use) / **ALPENGLOW=13**）、`SOCKET_CACHE_SIZE=14`(L52)。

### F. HEAD `sr_tools.py offset` 锚点（file :: symbol -> def lines）

- gossip/src/cluster_info.rs :: ClusterInfo -> [186, 208(impl), 2308, 2352, 2414, 2427, 2579, 2630, 2645, 3206, 3282]
- gossip/src/cluster_info.rs :: Sockets -> [2103]；NodeConfig -> [2133]

### G. refresh-17 已通读的文件与关键结论（供正文引用）

- gossip/src/crds_data.rs（全文 294 行）：Deprecated 哨兵类型 L20；`MAX_WALLCLOCK`(L14)/`MAX_SLOT`(L15)；测试 `mod test` L266、`test_deprecated_values_fail_deserialization` L271。
- gossip/src/crds_value.rs（全文 434 行）：`CrdsValue` L35（signature+data+hash，hash 不上线、反序列化时手写 SchemaRead 重算 L251）；`verify_with_cache` L101 走 `SigVerifyCache`；序列化用 wincode。
- gossip/src/crds_filter.rs（全文 24 行）。
- gossip/src/epoch_specs.rs（全文 9 行）：`pub trait EpochSpecs` L6（`current_epoch_staked_nodes` + `clone_box`）。
- gossip/src/gossip_error.rs（全文 28 行）：`GossipError::DuplicateNodeInstance` 仍在（L11）。
- gossip/src/lib.rs（全文 38 行）：27 个模块导出表。
- gossip/src/sigverify_cache.rs（全文 78 行）：`VerifiedCrdsCache` L31（LRU<Hash,()>，命中即跳过验签）；`VerifyingKeyCache` L59（缓存解压后的 Ed25519 公钥，容量=CRDS_UNIQUE_PUBKEY_CAPACITY）。
- gossip/src/protocol.rs（L1..165）：`Protocol` enum L74 六变体（PullRequest/PullResponse/PushMessage/PruneMessage/PingMessage/PongMessage）；`Protocol::verify(&self, cache: &SigVerifyCache)` L152。
- gossip/src/node.rs（全文 345 行）：`Node::new_with_external_ip` L136 绑定全部套接字；ContactInfo 写入 `set_gossip`(L258) / `set_tvu`(UDP L259) / `set_tpu`(UDP 占位 port 1, L266) / `set_tpu`(QUIC L271) / `set_tpu_forwards`(UDP 占位, L278) / `set_tpu_forwards`(QUIC L283) / `set_serve_repair`(UDP L289) / `set_serve_repair`(QUIC 占位 port 1, L294) / `set_alpenglow`(L295)；测试 `test_tpu_forwards_quic_uses_correct_port` L328。
- gossip/src/gossip_service.rs（全文 563 行）：`GossipService::new` L49 起 6 条线程（solRcvrGossip L69、socket_consume L80、listen L87、gossip L94、responder L107(solRspndrGossip，UDP 或 XDP)、solGossipMetr L113）；XDP 支持 `GossipResponderSocket` L350 / `GossipXdpSender` L398；CLI 工具 `discover_peers` L171 / `spy` L243 / `make_node` L314；测试 `test_exit` L467、`test_gossip_services_spy` L489。
- gossip/src/push_active_set.rs（全文 360 行）：`PushActiveSet` L18（25 个 stake bucket，IndexMap<Pubkey, ConcurrentBloom<Pubkey>>：node→已 prune origins）。
- gossip/src/received_cache.rs（全文 258 行）：`ReceivedCache` L10（按 origin 记录各 node 投递的及时性得分；prune 门槛 MIN_NUM_UPSERTS=20 + stake_threshold + min_ingress_nodes）。
- gossip/src/contact_info.rs（outline + L1..165）：`ContactInfo` L99（pubkey/wallclock/outset/shred_version/version/addrs/sockets/extensions(TLV)/cache[14] 不上线）；`SocketEntry` L128（key/index/port offset 增量编码）；`define_tlv_enum!(pub(crate) enum Extension {})` L146 当前零变体；`ContactInfoLite` L153 线格式→`TryFrom` L563；方法 `new` L234 / `outset` L264 / `hot_swap_pubkey` L285 / `set_socket` L382 / `get_socket` L350 / `new_gossip_entry_point` L465 / `new_localhost` L478 / `new_with_socketaddr` L498 / `check_duplicate` L524 / `overrides` L534 / `get_node_outset` L547。
- gossip/src/crds.rs（outline）：`Crds` L68、`GossipRoute` L97、`VersionedCrdsValue` L124、`Cursor` L137、`NodesCursor` L155、`insert` L331、`get` L412、`get_shred_version` L420、`get_nodes` L425、`get_nodes_contact_info` L430、`should_trim`/`trim`/`drop_random`(L550 区间，含 keep_pubkeys)。
- gossip/src/crds_gossip.rs（outline）：`CrdsGossip` L36 = push+pull 门面；`new_pull_request` L130、`generate_pull_responses` L159、`process_pull_responses` L195、`make_timeouts` L213、`purge` L222。
- gossip/src/crds_gossip_pull.rs（outline）：`CrdsFilter`/`CrdsFilterSet`（SAMPLE_RATE=8 L207）、`CrdsGossipPull` L273、`new_pull_request` L295、`generate_pull_responses` L361、`filter_pull_responses` L439、`process_pull_responses` L508、`build_crds_filters` L560、`CrdsTimeouts` L650。
- gossip/src/crds_gossip_push.rs（outline）：`CrdsGossipPush` L56、`prune_received_cache` L94、`process_push_message` L127、`new_push_messages` L169、`process_prune_msg` L228、`refresh_push_active_set` L241。
- gossip/src/ping_pong.rs：Ping/Pong + PingCache（PONG_CACHE/LRU，details 见 outline，待读透部分见下）。
- gossip/src/cluster_info.rs（outline）：常量区 L93..169、`ClusterInfo` L186、`new` L209、`refresh_push_active_set` L256、`insert_info` L280、`set_entrypoint(s)` L288/292、`set_trim_keep_pubkeys` L298、`set_contact_info_sender` L312、`save_contact_info` L316、`restore_contact_info` L397、`lookup_contact_info` L484、`query_contact_infos` L499、`lookup_contact_info_by_gossip_addr` L516、`push_message` L737、`push_snapshot_hashes` L744、`get_snapshot_hashes_for_node` L766、`get_node_version` L774、`rpc_peers` L797、`all_peers` L811、`contact_infos` L819、`gossip_peers` L826、`tvu_peers` L838、`repair_peers` L850、`tpu_peers` L882、`refresh_my_gossip_contact_info` L896、`append_entrypoint_to_pulls` L915、`new_pull_requests` L971、`flush_push_queue` L1020、`new_push_requests` L1031、`generate_new_gossip_requests` L1077、`run_gossip` L1099、`process_entrypoints` L1130、`handle_purge` L1153、`trim_crds_table` L1168、`gossip` L1190、`handle_batch_prune_messages` L1265、`handle_batch_pull_requests` L1311、`update_data_budget` L1330、`check_pull_request` L1347、`try_consume_pull_request_scan_budget` L1384、`handle_pull_requests` L1404、`handle_batch_pull_responses` L1494、`handle_pull_response` L1510、`handle_batch_ping_messages` L1554、`handle_batch_pong_messages` L1568、`handle_batch_push_messages` L1582、`generate_prune_messages` L1615、`retain_matching_shred_versions` L1685、`process_packets` L1752、`run_socket_consume` L1864、`run_listen` L1948、`start_socket_consume_thread` L1986、`listen` L2018、`gossip_contact_info` L2065、`gossip_node` L2072、`spy_node` L2087、`Sockets` L2103、`NodeConfig` L2133、`mod tests` L2273（34 个测试，test_pull_request_scan_budget_exhaustion_isolated_per_ip L2348 等）。

### H. 阅读路线补充（refresh-17 计划通读，未完成部分如实标注）

- 待通读：cluster_info.rs 函数体细节（L209..2273）、crds.rs L309..1700、crds_gossip_pull.rs L295..740、ping_pong.rs、weighted_shuffle.rs、cluster_info_metrics.rs、contact_info_notifier.rs、crds_entry.rs、crds_shards.rs、gossip/tests/{gossip,crds_gossip}.rs 测试行号。
- 调用方取证（validator/tvu/serve_repair/turbine/votor peer_list_updater）待完成。

---

## 附：refresh-17 消费者与共识关系取证（第2批，2026-12-09）

### I. ClusterInfo 查询 API 的当前消费者（HEAD）

- `forwarding_stage.rs:122` `lookup_contact_info(&leader_pubkey, |node| node.tpu_forwards(Protocol::QUIC))` — 转发交易取对端 TPU_FORWARDS_QUIC。
- `repair/serve_repair.rs:1009` `cluster_info.lookup_contact_info(&pubkey, |node| node.serve_repair(Protocol::UDP))`；`serve_repair.rs:1893` `self.cluster_info.repair_peers()` — Repair 取 serve_repair UDP。
- Turbine：`turbine/src/cluster_nodes.rs` 用 `ClusterInfo::tvu_peers`（取 TVU UDP）建广播树。待确认：具体行号。
- `votor/src/peer_list_updater.rs:130` `cluster_info.query_contact_infos(gossip_lookups.iter(), |node| node.alpenglow())` — Votor datagram 端点 peer_list 每 500ms（PEER_LIST_REFRESH_INTERVAL，L19）从 gossip 解析每个质押 validator 的 alpenglow QUIC socket；`PeerListUpdater::new` L31；`PeerListService::new`（L150 区）起线程；发布用 `peer_list_sender.send_replace`。**这证明「vote 相关地址不再走 CRDS Vote 值」，而是 Votor 直接从 ContactInfo.alpenglow 构建 datagram 端点 peer_list。**
- `contact_info.rs:316` `get_socket!(alpenglow, SOCKET_TAG_ALPENGLOW)`；`contact_info_notifier.rs:87` 快照含 `alpenglow`；`cluster_info.rs:682` contact_info_trace 打印 `alpenglow`。
- `core/src/tvu.rs:213` `verified_voter_slots_sender: EvictingSender<VerifiedVotorSlotsMessage>`；`:214` receiver；`:336` 传给 `RepairServiceChannels::new`；`:689` 建 channel；`:740/741` 传入。这是 BLS datagram 与 TVU 的接线，与 gossip 无 CRDS 交互。

### J. `repair_peers`/`tvu_peers`/`tpu_peers` 当前语义（cluster_info.rs，实测）

- `tvu_peers<R>(query)` L838：本机排除 + TVU UDP 地址通过 `socket_addr_space.check`；返回 query(node)。
- `repair_peers()` L850：本机排除 + TVU UDP + serve_repair(UDP) 都合法（**不再有 LowestSlot 过滤** — 旧稿「且 LowestSlot.lowest <= slot」已过时）。
- `tpu_peers()` L882：本机排除 + TPU QUIC 合法。
- `is_spy_node` L868：`node.tpu(QUIC)`、`node.gossip()`、`node.tvu(UDP)` 三者任一非法即 spy。

### K. GossipService::new（HEAD 签名与线程，gossip_service.rs L49..）

`GossipService::new(cluster_info, epoch_specs: Option<Box<dyn EpochSpecs>>, gossip_socket: UdpSocket, xdp_sender: Option<XdpSender>, gossip_validators, should_check_duplicate_instance, stats_reporter_sender, exit)`。
- `solRcvrGossip` L69 streamer::receiver；`solGossipConsum` L80 `start_socket_consume_thread`；`solGossipListen` L87 `listen`；`solGossip` L94 `gossip`；responder L107（UDP 或 XDP，`GossipResponderSocket` L350）；`solGossipMetr` L113。
- `EpochSpecs` trait（gossip/src/epoch_specs.rs L6）：`current_epoch_staked_nodes(&mut self) -> Arc<HashMap<Pubkey,u64>>` + `clone_box`。
- `core/src/validator.rs:1392-1393` 构造 `crate::epoch_specs::EpochSpecs::from(bank_forks.clone())`；`:1477` `GossipService::new(..., Some(epoch_specs), ...)`。`core/src/epoch_specs.rs` 按 root bank epoch 缓存 `current_epoch_staked_nodes`。

### L. 测试清单（第2批，实测 grep 产出行号，只列用例名+行号，不声称运行过）

见 /tmp/gossip_tests.txt（42 行完整清单）。要点：cluster_info.rs 25 用例（2334..3413）、crds.rs 22 用例（841..1744）、crds_gossip_pull.rs 22 用例（818..1549）、crds_gossip_push.rs 10（338..633）、protocol.rs 22（389..739）、ping_pong.rs 7（358..671）、contact_info.rs 6（759..1051）、weighted_shuffle.rs 8（319..552）、push_active_set.rs 3（178..277）、received_cache.rs 3（148..224）、crds_data.rs `test_deprecated_values_fail_deserialization` L271、crds_value.rs 4（280..391）、gossip_service.rs `test_exit` L467 / `test_gossip_services_spy` L489、node.rs `test_tpu_forwards_quic_uses_correct_port` L328、tlv.rs 2（136..166）、crds_gossip.rs `test_get_gossip_nodes` L340 / `test_prune_errors` L403、contact_info_notifier.rs 2（134..167）、crds_entry.rs `test_get_crds_entry` L75、crds_shards.rs 3（197..303）。集成：gossip/tests/crds_gossip.rs `test_star_network_pull_50` L663 / `_pull_100` L670 / `_push_star_200` L677 / `_push_rstar_200` L684[ignore] / `_push_ring_200` L691 / `test_connected_staked_network` L702[ignore] / 大网 ignore L731/739/747/755 / `test_prune_errors` L762；gossip/tests/gossip.rs `gossip_ring` L118 / `gossip_ring_large` L136[ignore] / `gossip_star` L152 / `gossip_rstar` L171 / `cluster_info_retransmit` L190。`gossip/tests/gossip.rs` 有 `run_gossip_topo`、`test_node`（L118 区）；无 `cluster_info_scale`（旧稿提到，已删）。

### M. 待确认项（refresh-17）

- 任务书背景所称 `gossip/src/staked_nodes.rs`、`gossip/legacy/contact_info.rs`、`gossip/src/deprecated/`、`core/src/cluster_info.rs` 均不存在（实测 git ls-files 0 命中）→ 不写为现有文件。
- `core/src/gossip/` 目录不存在；gossip 在顶层 `gossip/src/`。
- Turbine `cluster_nodes.rs` 内 `tvu_peers` 的确切行号未取证（仅 grep 命中文件），正文引用以文件+符号记，不落行号。
- `next_leader.rs` 已删：旧稿「next_leader 取 tpu_vote」无当前对应物，仅以历史对照写出（tpu_vote tag 仍在 ContactInfo，但查询它的调用方待确认）。

## 附：refresh-17 完成记录（2026-12-09 14:53）

- `docs/sourceReader/17-Gossip集群发现.md` 已整篇重写为 984 行（旧版 953 行），基准改为 HEAD `a949e797668070e5493bca693c5f1e9fced8b161`。
- verify 闭环：**X=0, D=0**（exit 0）；S=22（合法历史说明，同行含否定词），N=158（裸名短写，多数在元信息区与正文散文引用），C=0，F=0，M=2，DOC=8。
- 章节变更：新增「0. 相对旧基线 edced10b 的漂移结论」与「17. 已移除能力的历史与对照」；原 17 节(EpochSlots/DuplicateShred)改写为历史对照；原 §18-23 重写；新增「24. 源码索引」；4 张 Mermaid（线程模型、CRDS push/pull 数据流、validator 时序、消费者图）。
- 关键改写点：CrdsData 仅 ContactInfo/SnapshotHashes 活跃、其余 Deprecated；repair_peers 不再按 LowestSlot 过滤；vote 路径改由 Votor datagram（ContactInfo.alpenglow, SOCKET_TAG_ALPENGLOW=13）承载；测试清单按 HEAD 实测行号（证据 §L）。

---

### 备注

- 全部三条 sr_drift 命令均一次执行成功，无报错，未触发重试。
- 本文件仅写入 `docs/sourceReader/.progress/evidence/17-gossip.md`，未改动任何其他 .md 文档。
- 行数统计口径：`wc -l`（物理行），采集命令与输出均原样记录于上文。
