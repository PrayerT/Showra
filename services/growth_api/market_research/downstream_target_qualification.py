"""Deterministic downstream-target qualification logic.

口径（2026-08-17）：目标客户 = 真实主体 + 下游匹配 + 可触达渠道。不要求公开招标 /
ACTIVE buyer signal，不要求企业信用登记。

- 下游匹配是模型判断，落在 DownstreamMatchReceiptV1（receipt，非事实）。
- 最终准入由 derive_target_decision 的三 AND 确定性门收口；模型/AI 不能反向把
  候选标为 VERIFIED。
- 本模块为纯 Python/Pydantic，不导入 Django/Temporal/Provider SDK（与
  providers/contracts.py 同边界）；产生 verdict 的 LLM 调用在适配层，这里只做
  关闭式校验与确定性推导。
"""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import AwareDatetime, Field

from providers.contracts import (
    ContentHash,
    Identifier,
    NonEmptyText,
    ReasonCode,
    StrictProviderDTO,
)

DOWNSTREAM_MATCH_RECEIPT_VERSION_V1 = "showra.downstream-match-receipt.v1"
TARGET_ACCOUNT_QUALIFICATION_VERSION_V1 = "showra.target-account-qualification.v1"


class DownstreamVerdict(StrEnum):
    DOWNSTREAM = "DOWNSTREAM"  # 会采购粉末冶金件的下游厂商
    UPSTREAM = "UPSTREAM"  # 粉末冶金原料/设备供应商
    PEER = "PEER"  # 自身就是粉末冶金厂（同行）
    UNRELATED = "UNRELATED"  # 无关
    UNKNOWN = "UNKNOWN"  # 信息不足


class GateOutcome(StrEnum):
    PASS = "PASS"
    FAIL = "FAIL"
    UNKNOWN = "UNKNOWN"


class TargetAccountDecision(StrEnum):
    QUALIFIED = "QUALIFIED"  # 三 AND 全 PASS
    UNQUALIFIED = "UNQUALIFIED"  # 任一 FAIL（有证据，明确不满足）
    UNKNOWN = "UNKNOWN"  # 证据不足（无 FAIL 但有 UNKNOWN）


class DownstreamMatchReceiptV1(StrictProviderDTO):
    schema_version: Literal["showra.downstream-match-receipt.v1"] = (
        DOWNSTREAM_MATCH_RECEIPT_VERSION_V1
    )
    candidate_ref: Identifier
    candidate_hash: ContentHash
    input_refs: tuple[Identifier, ...]  # 引用的证据 ref（B2B 行业分类 + 官网产品线）
    verdict: DownstreamVerdict
    rationale: NonEmptyText = Field(max_length=4000)
    model: Identifier
    prompt_version: Identifier
    produced_at: AwareDatetime
    receipt_hash: ContentHash
    qualification_grants: tuple[()] = ()
    customer_side_effect_count: Literal[0] = 0
    external_write_count: Literal[0] = 0


class TargetAccountQualificationV1(StrictProviderDTO):
    schema_version: Literal["showra.target-account-qualification.v1"] = (
        TARGET_ACCOUNT_QUALIFICATION_VERSION_V1
    )
    candidate_ref: Identifier
    entity_outcome: GateOutcome  # 真实主体：官网归属 或 B2B 目录记录
    downstream_outcome: GateOutcome  # 下游匹配：verdict == DOWNSTREAM
    reachable_outcome: GateOutcome  # 可触达：存在公开企业渠道
    decision: TargetAccountDecision
    reason_codes: tuple[ReasonCode, ...] = ()
    qualification_hash: ContentHash


def parse_downstream_verdict(raw: str) -> DownstreamVerdict:
    """关闭式校验模型的结构化 verdict，非法输入显式失败。"""
    try:
        return DownstreamVerdict((raw or "").strip().upper())
    except ValueError as exc:
        raise ValueError("INVALID_DOWNSTREAM_VERDICT") from exc


def downstream_outcome_from_verdict(verdict: DownstreamVerdict) -> GateOutcome:
    """把模型 verdict 映射到资格门的 single-predicate outcome。"""
    if verdict is DownstreamVerdict.DOWNSTREAM:
        return GateOutcome.PASS
    if verdict is DownstreamVerdict.UNKNOWN:
        return GateOutcome.UNKNOWN
    return GateOutcome.FAIL  # UPSTREAM / PEER / UNRELATED


def derive_target_decision(
    *,
    entity: GateOutcome,
    downstream: GateOutcome,
    reachable: GateOutcome,
) -> tuple[TargetAccountDecision, tuple[ReasonCode, ...]]:
    """确定性三 AND 门。缺证据永不伪造 PASS，矛盾（FAIL）永不放宽。"""
    if (
        entity is GateOutcome.PASS
        and downstream is GateOutcome.PASS
        and reachable is GateOutcome.PASS
    ):
        return TargetAccountDecision.QUALIFIED, ()

    reasons: list[ReasonCode] = []
    if entity is GateOutcome.FAIL:
        reasons.append("ENTITY_NOT_VERIFIED")
    elif entity is GateOutcome.UNKNOWN:
        reasons.append("ENTITY_UNVERIFIED")
    if downstream is GateOutcome.FAIL:
        reasons.append("NOT_DOWNSTREAM")
    elif downstream is GateOutcome.UNKNOWN:
        reasons.append("DOWNSTREAM_UNKNOWN")
    if reachable is GateOutcome.FAIL:
        reasons.append("NO_PUBLIC_CHANNEL")
    elif reachable is GateOutcome.UNKNOWN:
        reasons.append("REACHABILITY_UNKNOWN")

    if any(
        outcome is GateOutcome.FAIL for outcome in (entity, downstream, reachable)
    ):
        return TargetAccountDecision.UNQUALIFIED, tuple(reasons)
    return TargetAccountDecision.UNKNOWN, tuple(reasons)


__all__ = [
    "DOWNSTREAM_MATCH_RECEIPT_VERSION_V1",
    "TARGET_ACCOUNT_QUALIFICATION_VERSION_V1",
    "DownstreamVerdict",
    "GateOutcome",
    "TargetAccountDecision",
    "DownstreamMatchReceiptV1",
    "TargetAccountQualificationV1",
    "parse_downstream_verdict",
    "downstream_outcome_from_verdict",
    "derive_target_decision",
]
