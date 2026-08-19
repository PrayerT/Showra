# Slice 7 通用 Network 生产加固 · 可勾选实现清单

> 来源：`docs/growth/slice-7-live-shadow-foundation.md` 的生产加固 backlog 与下一里程碑。
> 目的：增强『agent 自主抓取公开来源』的隔离、恢复和审计；它不再是公开企业读取的整体前置，且仍
> **不授权 Canary/发送**。
> 状态记号：`[x]` 完成 / `[~]` 部分 / `[ ]` 未开始。

## 历史工程基线（2026-08-14 复核）

- Slice 7 总体：`FOUNDATION_ACCEPTED`（**不是** `SLICE7_LIVE_SHADOW_ACCEPTED`）。
- Slice 7A：`SLICE_7A_SEARCH_ONLY_LEDGER_NO_SOCKET_IMPLEMENTED`（零 socket 的 search-only 账本切片）。
- `market_research.0012`（live_shadow_exact_operation_fence）已应用到实际 `showra_growth` PostgreSQL。
- `0011`（tenant capability 替代 organization GUC）：代码 + scratch fresh PostgreSQL 攻击矩阵已通过，**未迁移实际库**。
- 后端 CI：Ruff / format / 迁移漂移 / pytest 100% 全绿。

## 七项持续加固

- [ ] **① production Network adapter** — 三个 Worker 独立 OS/DB 身份与 deployment；Provider binding 引用独立 Admission issuer 签发、可撤销的准入证明；Network 只拿单次短期 capability；每次请求有 reservation/start/唯一终态；crash/timeout/cancel/replay 不产生未结算/重复请求；拒绝默认密码/测试 key/in-memory store。
- [ ] **② 加密、租户绑定 transfer store** — envelope encryption、每租户/用途 key scope、rotation/revocation、key 不落日志；object key 无敏感明文；capability 绑定 org/study/round/attempt/provider/policy/request/result hash/nonce/epoch/size/expiry；immutable put、精确一次 commit ack、幂等 reread、tombstone、TTL GC、审计；跨租户/错 hash/过期/重放失败关闭。
- [~] **③ Search→SourceFetch opaque locator capability** — V2 契约 + in-memory 加密 store + keyring 已实现；**2026-08-14 新增 `FilesystemEncryptedSourceLocatorStoreV1`**（`live_source_locator_store.py`：原子 put/tombstone 单次消费、跨实例持久化，5 项测试通过）；剩真实 SourceFetch 单次消费接线与 keyring→KMS/等价 0600 落盘。当前受控直连路径的 `max_source_fetches` 由 Mandate/Study 决定。
- [~] **④ Ledger server clock + 稳定 operation key** — Slice 7A 已实现：`SearchAttempt` 服务端派生 `operation_key`、`reservation_expires_at`、`ledger_completed_at` 均来自 PostgreSQL `clock_timestamp()`；固定锁序 SECURITY DEFINER 锁函数；`test_live_shadow_production_ledger.py` 已测（含并发）。剩完整 fresh-PG 并发/强杀/迟到 receipt/对账证据。
- [~] **⑤ egress allowlist / DNS/IP pin / redirect** — 2026-08-15 新增 `providers/network_egress.py`（`assert_resolved_addresses_public` + `resolve_and_pin_https_host`：DNS 解析固定、拒绝 loopback/RFC1918/link-local/multicast/保留/metadata/IPv4-mapped-IPv6 混合编码，13 项测试通过）；默认拒绝 OS/容器 egress、精确 host/port allowlist、TLS SNI/证书/Host 一致、每跳 redirect 重验仍未落地（需 Network Worker deployment）。
- [ ] **⑥ HMAC threat model 与密钥职责** — 冻结书面 threat model（Search/SourceFetch/transfer/Ledger verifier/Admission issuer 信任边界与 key custody）；区分第三方原生签名 vs Showra adapter attestation；独立用途 key、KMS、版本化、轮换/撤销、常量时间校验、canonicalization、日志脱敏。
- [ ] **⑦ RLS operation fence（0011 关闭条件）** — operation→Run/Attempt 数据库可验证血缘映射；RLS/SECURITY DEFINER 每次读写重验 exact operation；覆盖错 Run/错 Attempt/横向访问/并发重放；0011 迁移实际库。

## 实施顺序（8 步里程碑）

- [x] **S1** scratch fresh PostgreSQL 完成 0011 tenant capability 攻击矩阵（focused 11/11 passed）。
- [x] **S2** 冻结 HMAC、capability delivery、egress/DNS threat model（2026-08-15 已冻结：`docs/growth/slice-7-threat-model.md` 状态 `FROZEN`）。
- [~] **S3** Search-only production Ledger adapter 验收（Slice 7A 已实现；剩 Search success/transfer-store commit 注册、Admission 撤销/迟到 receipt/强杀/对账/并发证据）。
- [ ] **S4** 实现加密 transfer store + 单次 opaque locator capability。
- [ ] **S5** 实现 production Network adapter（OS egress、DNS/IP pin、最小 DB 权限）。
- [ ] **S6** fresh PostgreSQL + 真实 Temporal + Worker 强杀/Replay/对账 + 跨信任区攻击测试。
- [~] **S7** 保持发送=0，按已准入 Provider/来源运行真实只读 Search/SourceFetch；两垂类正式验收待完成。
- [ ] **S8** 3 轮次/30 盲标/Top-K 精度/证据覆盖/PII 门 → `LiveAdmissionDecision`。

## 下一步

公开企业读取与加固并行推进。首个交付先用受控只读路径完成两垂类验收；S3～S6 按独立基础设施计划
推进，不再阻塞甲方检查点。
