# Slice 7 通用 Network 威胁模型与密钥职责（草案）

> 状态：FROZEN（S2 完成；2026-08-15 按甲方「7B 直接做」指令自评审冻结，独立 release reviewer 可随后复核）
> 前置：docs/growth/adr/0005-live-shadow-search-trust-boundary.md
> 本文件冻结 S2：HMAC、capability delivery、egress/DNS 的威胁模型；不新增任何网络或发送授权。
> **2026-08-19 边界更新：** 本模型描述完整三 Worker 生产加固，不再是受控公开企业网页只读采集的
> 整体前置；公开读取按 Mandate/Study、Provider/来源政策、预算和只读网络规则执行。Canary、发送和
> 第三方写操作仍不因本模型获准。

## 1. 目标

为 production Network adapter（S5）、加密 transfer store（S4）与 opaque locator（S3/S4）的后续
加固冻结书面 threat model，明确每个信任区的边界与密钥职责，并区分「第三方原生签名」与「Showra
adapter attestation」。本文件只描述完整隔离目标，不改变当前受控公开读取或外发的产品授权边界。

## 2. 信任区与密钥职责

| 信任区 | 职责 | 持有的密钥/凭据 | 禁止持有 |
| --- | --- | --- | --- |
| Admission issuer | 签发可撤销 SearchProviderAdmission（binding fingerprint、成本/频率上限、TTL） | Admission 私钥（或 KMS 等价） | Provider API key、transfer key |
| Ledger / Ledger Worker | reserve→begin→grant→终态；签发单次 SearchExecutionGrant；验签 receipt；server-clock 结算 | Ledger capability 私钥、transfer verifier key | Provider API key、Admission 私钥 |
| Network Worker | 执行真实 Search/SourceFetch；只连精确保白域名 | Provider API key（单用途） | 数据库凭据、Admission/transfer 签发 key |
| transfer store | 加密不可变 payload（原始 JSON、完整 URL、SourceDocument） | envelope encryption key（按租户/用途/key version 隔离） | — |
| Broker（0012） | post-intent 三个固定 RPC 的同步响应证明 | Broker HMAC secret（owner-backed） | 业务数据凭据 |
| Search/SourceFetch adapter | 把冻结 QueryVariant 逐字映射为 Provider 请求 | 无（透传 Network Worker 凭据） | — |
| Catalog 边界 | 签名 Catalog HTTP（版本化契约） | Catalog 服务签名 key（Showra 侧） | — |

关键不变式：Provider API key 只进 Network Worker；Admission/Ledger/transfer 签发 key 一律不进 Network
Worker；Network Worker 无数据库凭据。

## 3. 签名分类（第三方原生 vs Showra attestation）

| receipt/证明 | 性质 | 能证明什么 | 不能证明什么 |
| --- | --- | --- | --- |
| Provider 原生签名回执（DashScope/CNInfo/官方登记 signed receipt） | 第三方原生 | 该 Provider 确实返回该内容 | 内容在现实世界为真、企业已核验 |
| Showra HMAC（contract/conformance） | Showra adapter attestation | 两个 Showra 组件对同一 canonical payload 达成一致 | 第三方真实性、跨信任区不可伪造 |
| Broker RPC HMAC（0012） | Showra owner-backed attestation | 响应来自 exact 三个 RPC、结构未漂移 | 第三方 Provider 真实性 |

结论：只有「第三方原生签名」可进入 VERIFIED_* 证据链；Showra HMAC 只能作为 conformance/完整性证明。
当前开发期对称 HMAC 的共享持有者都能伪造，因此不得把 in-memory/测试 HMAC 当作跨信任区的不可伪造
证明。生产实现必须：独立用途/domain key、KMS 或等价保护、版本化 key、轮换/撤销 epoch、常量时间比较、
canonicalization 测试、日志脱敏；无法隔离对称签名者时应改用「可验证但验证侧不可伪造」的机制（如非对称签名）。

## 4. Capability delivery 模型

```
Admission issuer ──(签)──▶ SearchProviderAdmission
                              │（binding fingerprint、TTL、频率/成本上限）
Ledger Worker ──reserve──▶ 单次 SearchExecutionGrant
                              │（org/study/round/run/attempt/operation key
                              │  + provider binding + admission + request hash
                              │  + Temporal ns/wf/run/activity + nonce
                              │  + Network workload identity + issued/expires + revocation epoch）
Network Worker ──begin（原子消费一次）──▶ 外部请求
```

- 一个 grant 最多对应一次外部请求；响应不确定记 AMBIGUOUS 并停止，不静默重试。
- Ledger 不能靠直接插一行自授 Provider/source/network policy；只能引用独立 issuer 签发的 Admission。
- 重试复用同一 attempt/终态，不二次预留、不二次请求。

## 5. egress / DNS 威胁模型

- OS/容器 egress 默认拒绝，只允许冻结的精确 host:port allowlist；清除 proxy 环境。
- DNS 解析后固定目标 IP，拒绝 loopback、RFC1918、link-local、multicast、保留地址、云 metadata 及其 IPv4/IPv6 混合编码等价。
- TLS SNI、证书、HTTP Host 与冻结 hostname 一致；DNS 变化或 connect IP 漂移即失败。
- 禁止 redirect/Cookie/隐式重试；若未来允许 redirect，每一跳重验协议/hostname/port/IP，不转发凭据。
- 请求数、响应字节、解压后大小、总时限分别有硬上限。
- 负向测试覆盖：proxy、DNS rebinding、TOCTOU、redirect-to-private-IP、IPv4/IPv6 绕过。

## 6. 未覆盖 / 需后续

- 第三方 Provider 原生签名的具体验签实现（依赖各 Provider 的密钥/证书分发）。
- KMS 具体实现（当前账号无 KMS，见部署台账）。
- 每租户独立数据库或云原生 workload identity 的替代实现（接口保留，底层可换）。

## 7. 冻结条件

本草案经 release reviewer 复审、并与 docs/growth/adr/0005 一起确认无误后，方可视为 S2 完成，作为 S3～S5 代码实现的前置。
