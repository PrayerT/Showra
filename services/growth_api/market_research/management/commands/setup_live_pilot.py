"""搭建旧版 search-only Pilot 诊断数据链。

在真实组织上建立：LIVE research-only Mandate → LIVE_SHADOW RuntimeBinding →
真实 Catalog 产品事实物化 → 研究假设选择 → DashScope 搜索 binding/admission →
3 轮 LiveShadowStudy。全部步骤幂等（固定 idempotency key），可安全重跑。

不产生任何外发与真实网络 I/O；真实搜索由 run_production_search_round 执行。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from market_research.production_pilot import (
    build_dashscope_provider_binding,
    ensure_search_provider_admission,
)
from market_research.services import create_live_shadow_study
from organizations.models import Membership, Organization, OrganizationStatus, OrganizationType
from portfolio.http_gateway import catalog_portfolio_gateway_from_settings
from portfolio.live_hypothesis_services import (
    LiveResearchHypothesisSelectionV1,
    select_live_research_hypothesis,
)
from portfolio.live_operational_services import materialize_live_operational_product_truth
from portfolio.models import (
    PortfolioSnapshot,
    ProductPromotionAssessment,
    ProductPromotionGateResult,
    ProductSnapshot,
)
from providers.contracts import canonical_sha256
from team_runtime.models import TeamRun
from teams.live_shadow_services import (
    LIVE_SHADOW_RESEARCH_SCOPE,
    authorize_live_shadow_research,
)
from teams.models import ExecutionMode, GrowthMandate, MandateStatus
from teams.services import create_growth_mandate

# 命令级稳定占位命名空间（非凭据；仅保证跨重跑幂等）
_PILOT_NAMESPACE = UUID("6f9f4f14-56c1-4d6e-9a0e-2c8d7a1b3f05")

# 冻结的初始查询策略文档
INITIAL_QUERY_STRATEGY_DOCUMENT = {
    "contract_version": "live-search-query-strategy-v1",
    "description": (
        "Demo Pilot 初始策略：按产品/应用事实词构造买家证据查询，只读搜索，产出 UNVERIFIED 候选。"
    ),
}
INITIAL_QUERY_STRATEGY_HASH = canonical_sha256(INITIAL_QUERY_STRATEGY_DOCUMENT)


def _key(organization, step: str) -> str:
    return f"live-pilot:{organization.slug}:{step}:v1"


class Command(BaseCommand):
    help = "仅供旧账本诊断；正式获客由 Agent-led LIVE research Supervisor 启动"

    def add_arguments(self, parser):
        parser.add_argument("--organization-slug", default="sintera-pm")
        parser.add_argument("--operator-email", default="owner@sintera-pm.example")
        parser.add_argument("--product-model-number", default="")
        parser.add_argument("--rounds", type=int, default=3)
        parser.add_argument(
            "--budget-micros",
            type=int,
            default=10_000_000,
            help="study 预算（micros，默认 10 元，覆盖真实搜索 API 成本）",
        )
        parser.add_argument("--downstream-industry", default="液压设备")
        parser.add_argument("--account-type", default="液压设备 OEM")
        parser.add_argument(
            "--legacy-search-only-diagnostic",
            action="store_true",
            help="显式确认只创建旧版 search-only 诊断对象，不代表正式 Agent 团队运行",
        )

    def handle(self, *args, **options):
        if not options.get("legacy_search_only_diagnostic", False):
            raise CommandError(
                "LEGACY_LIVE_PILOT_SETUP_DISABLED: 请从产品的‘授权并启动’入口启动 "
                "Agent-led LIVE research Supervisor；如仅复核历史账本，必须显式传入 "
                "--legacy-search-only-diagnostic。"
            )
        # 事务边界：mandate 建图（含 select_for_update）用短事务；materialize
        # 是 asyncio 多线程，绝不能包在外层 atomic 里（跨线程 ORM 会开新连接
        # 抢同一行锁而互相等待）；selection/binding/study 服务自带事务。
        with transaction.atomic():
            organization = (
                Organization.objects.filter(
                    slug=options["organization_slug"],
                    status=OrganizationStatus.ACTIVE,
                    type=OrganizationType.SUPPLIER,
                )
                .select_for_update()
                .first()
            )
            if organization is None:
                raise CommandError(
                    f"active supplier organization {options['organization_slug']!r} not found"
                )
        self._build(organization, options)

    def _build(self, organization, options) -> None:
        actor = get_user_model().objects.filter(email=options["operator_email"]).first()
        if (
            actor is None
            or not Membership.objects.filter(
                organization=organization,
                user=actor,
                is_active=True,
            ).exists()
        ):
            raise CommandError(
                f"active operator {options['operator_email']!r} not found for organization"
            )

        self.stdout.write(f"organization: {organization.slug} / {organization.name}")

        # 1) LIVE research-only Mandate（零发送能力；短事务包裹 select_for_update）。
        #    若组织已有 research-only ACTIVE LIVE mandate 则幂等复用（前次运行
        #    可能在授权后中断，重跑不能重建）。
        existing_mandate = (
            GrowthMandate.objects.filter(
                organization=organization,
                execution_mode=ExecutionMode.LIVE,
                status=MandateStatus.ACTIVE,
                budget_period="LIVE_SHADOW_RESEARCH",
            )
            .order_by("-version")
            .first()
        )
        if existing_mandate is not None:
            mandate = existing_mandate
            self.stdout.write(
                f"reusing mandate: {mandate.id} v{mandate.version} [{mandate.status}]"
            )
        else:
            with transaction.atomic():
                mandate = create_growth_mandate(
                    organization=organization,
                    actor=actor,
                    values={
                        "execution_mode": ExecutionMode.LIVE,
                        "portfolio_scope": dict(LIVE_SHADOW_RESEARCH_SCOPE),
                        "allowed_product_ids": [
                            str(uuid5(_PILOT_NAMESPACE, "gold-product-placeholder"))
                        ],
                        "excluded_product_ids": [],
                        "allowed_regions": ["CN-JS"],
                        "blocked_regions": [],
                        "blocked_industries": [],
                        "allowed_account_types": ["POWDER_METALLURGY_PARTS_OEM"],
                        "allowed_channels": [],
                        "daily_delivery_limit": 0,
                        # 研究边界：发送预算为 0，但研究预算覆盖真实搜索 API 成本
                        # （总预算 100 元 = 100_000_000 micros，供 study 预算消耗）
                        "total_budget": "100.00",
                        "budget_period": "LIVE_SHADOW_RESEARCH",
                        "max_followups": 0,
                        "allowed_claim_policy": {},
                        "handoff_rules": {},
                        "allow_auto_create_experiment": False,
                        "allow_auto_promote": False,
                        "max_active_experiments": 0,
                        "max_active_programs": 0,
                        "experiment_budget_cap": "0.00",
                        "program_budget_cap": "0.00",
                        "effective_from": timezone.now() - timedelta(minutes=1),
                        "expires_at": timezone.now() + timedelta(days=40),
                    },
                    idempotency_key=_key(organization, "mandate:create"),
                    request_id="setup-live-pilot",
                )
                self.stdout.write(f"mandate: {mandate.id} v{mandate.version} [{mandate.status}]")

        # 2) LIVE_SHADOW RuntimeBinding（授权研究，不发 Temporal）。
        #    DRAFT→ACTIVE 首次授权后不可重放；前次运行已建则直接复用绑定。
        from team_runtime.models import RuntimeObservedState, TeamRuntimeBinding

        runtime_binding = (
            TeamRuntimeBinding.objects.filter(
                organization=organization,
                mandate=mandate,
                execution_mode=ExecutionMode.LIVE,
            )
            .order_by("-activation_epoch")
            .first()
        )
        if runtime_binding is None:
            provision = authorize_live_shadow_research(
                organization=organization,
                mandate_id=mandate.id,
                actor=actor,
                idempotency_key=_key(organization, "mandate:authorize"),
                request_id="setup-live-pilot",
            )
            runtime_binding = provision.runtime_binding
        else:
            self.stdout.write(
                f"reusing runtime binding: {runtime_binding.id} "
                f"epoch={runtime_binding.activation_epoch} gen={runtime_binding.generation}"
            )
        self.stdout.write(
            f"runtime binding: {runtime_binding.id} "
            f"epoch={runtime_binding.activation_epoch} gen={runtime_binding.generation}"
        )
        # 2.5) demo 控制面即运行时：推进 binding 运行时确认（PROVISIONED→RUNNING）。
        #      Temporal Agent Worker 不参与 PostgreSQL broker 形态；运行时确认
        #      由 demo 执行器扮演（production_pilot 同一声明）。
        if runtime_binding.observed_state == RuntimeObservedState.PROVISIONED:
            runtime_binding.observed_state = RuntimeObservedState.RUNNING
            runtime_binding.last_heartbeat_at = timezone.now()
            runtime_binding.save(
                update_fields=["observed_state", "last_heartbeat_at", "updated_at"]
            )
            self.stdout.write("runtime binding confirmed RUNNING (demo control plane)")

        # 3) 真实 Catalog 产品事实物化（经 HTTP gateway 拉取）。
        #    materialize 幂等键纳入预算维度：预算决定研究计划，不同预算物化
        #    独立链（child_workflow_id 派生自幂等键），旧链（旧 study 引用）
        #    保留为历史基线，不重建不冲突。
        materialized = asyncio.run(
            materialize_live_operational_product_truth(
                organization=organization,
                actor=actor,
                mandate_id=mandate.id,
                runtime_binding_id=runtime_binding.id,
                idempotency_key=_key(organization, f"materialize:budget{options['budget_micros']}"),
                request_id="setup-live-pilot",
                gateway=catalog_portfolio_gateway_from_settings(),
            )
        )
        self.stdout.write(
            f"materialized: run={materialized.team_run_id} "
            f"portfolio={materialized.portfolio_snapshot_id} "
            f"products={materialized.product_count} "
            f"assessments={len(materialized.assessment_ids)}"
        )
        if not materialized.assessment_ids:
            raise CommandError("materialization produced no product assessments")

        # 4) 黄金产品与团队级假设。selection 是团队唯一的（LIVE SELECTED/
        #    TESTING 只能有一个）：已存在时复用其冻结 lineage（旧链基线，
        #    study 挂同一 hypothesis），不重建不冲突。
        from portfolio.models import ProductMarketHypothesis, ProductMarketHypothesisStatus

        existing_hypothesis = (
            ProductMarketHypothesis.objects.filter(
                team=mandate.company_growth_team,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
                status__in=[
                    ProductMarketHypothesisStatus.SELECTED,
                    ProductMarketHypothesisStatus.TESTING,
                ],
            )
            .order_by("-version")
            .first()
        )
        if existing_hypothesis is not None:
            hypothesis = existing_hypothesis
            portfolio = PortfolioSnapshot.objects.get(id=hypothesis.portfolio_snapshot_id)
            product = ProductSnapshot.objects.get(id=hypothesis.product_snapshot_id)
            assessment = ProductPromotionAssessment.objects.get(
                id=hypothesis.product_promotion_assessment_id
            )
            team_run = TeamRun.objects.get(id=portfolio.team_run_id)
            self.stdout.write(
                f"reusing hypothesis: {hypothesis.id} v{hypothesis.version} "
                f"score={hypothesis.product_market_score} (team-unique selection)"
            )
        else:
            portfolio = PortfolioSnapshot.objects.get(id=materialized.portfolio_snapshot_id)
            products = list(
                ProductSnapshot.objects.filter(portfolio_snapshot=portfolio).order_by("id")
            )
            if not products:
                raise CommandError("materialization produced no product snapshots")
            if options["product_model_number"]:
                product = next(
                    (p for p in products if p.model_number == options["product_model_number"]),
                    None,
                )
                if product is None:
                    raise CommandError(
                        f"product model_number {options['product_model_number']!r} not found"
                    )
            else:
                product = products[0]
            assessment = ProductPromotionAssessment.objects.get(
                portfolio_snapshot=portfolio,
                product_snapshot=product,
            )
            gate_by_id = {
                str(gate.id): gate
                for gate in ProductPromotionGateResult.objects.filter(portfolio_snapshot=portfolio)
            }
            gates = tuple(gate_by_id[str(gate_id)] for gate_id in assessment.gate_result_ids)
            team_run = TeamRun.objects.get(id=materialized.team_run_id)

            # 应用场景来自真实产品事实（Catalog applications）；行业/账号类型为
            # 研究假设（--downstream-industry / --account-type 可覆盖，记入 assumptions）
            application_scenario = next(
                (
                    fact["value"]
                    for fact in product.applications
                    if fact.get("key") == "application_scenario" and fact.get("value")
                ),
                f"{product.product_name} 应用场景",
            )
            assumptions = (
                "目标行业可能存在相符应用",
                f"推断行业:{options['downstream_industry']}，账号类型:{options['account_type']}",
            )
            selection = LiveResearchHypothesisSelectionV1(
                schema_version="1.0",
                team_id=str(team_run.team_id),
                mandate_id=str(mandate.id),
                mandate_version=mandate.version,
                runtime_binding_id=str(runtime_binding.id),
                runtime_activation_epoch=runtime_binding.activation_epoch,
                runtime_generation=runtime_binding.generation,
                team_run_id=str(team_run.id),
                portfolio_snapshot_id=str(portfolio.id),
                portfolio_snapshot_content_hash=portfolio.content_hash,
                product_snapshot_id=str(product.id),
                product_snapshot_content_hash=product.content_hash,
                product_promotion_assessment_id=str(assessment.id),
                product_promotion_assessment_content_hash=assessment.content_hash,
                assessment_gate_content_hashes=tuple(gate.content_hash for gate in gates),
                application_scenario=application_scenario,
                downstream_industry=options["downstream_industry"],
                target_account_type=options["account_type"],
                geographic_region="CN-JS",
                value_proposition=f"基于获准产品事实验证 {product.product_name} 的公开买家证据",
                conversion_action="形成公开企业研究候选，不进行触达",
                supporting_evidence=(
                    f"catalog-product:{product.catalog_product_id}",
                    f"growth-product-snapshot:{product.id}",
                    f"product-promotion-assessment:{assessment.id}",
                    f"growth-mandate:{mandate.id}:v{mandate.version}",
                ),
                assumptions=assumptions,
                unknowns=("具体企业需求尚未研究",),
                risks=("不得把研究优先级解释为采购概率或发送许可",),
                research_source_feasibility="PASS",
                product_market_score=82,
                score_version="live-research-score-v1",
                confidence=0.82,
            )
            selection_result = select_live_research_hypothesis(
                organization=organization,
                actor=actor,
                selection=selection,
                idempotency_key=_key(
                    organization, f"select-hypothesis:budget{options['budget_micros']}"
                ),
                request_id="setup-live-pilot",
            )
            hypothesis = selection_result.hypothesis
            self.stdout.write(
                f"hypothesis: {hypothesis.id} v{hypothesis.version} "
                f"score={hypothesis.product_market_score}"
            )

        # 5) DashScope 搜索 binding + admission（fail-closed 装载）
        provider_binding = build_dashscope_provider_binding(organization)
        admission = ensure_search_provider_admission(organization, provider_binding)
        self.stdout.write(f"provider binding: {provider_binding.id} / admission: {admission.id}")

        # 6) 3 轮研究 study（schedule 冻结在窗口内）。
        #    study 窗口必须落在 provider binding 覆盖范围内（账本行不可变，
        #    覆盖范围只可延长自新 binding）；binding 覆盖不足时窗口收缩。
        #    study 幂等键纳入预算维度：预算决定研究计划，不同预算不幂等复用。
        now = datetime.now(UTC)
        admitted_at = max(now - timedelta(minutes=10), provider_binding.admitted_at)
        expires_at = min(now + timedelta(days=30), provider_binding.expires_at)
        if expires_at <= admitted_at:
            raise CommandError(
                "provider binding does not cover any study window; "
                "create a fresh binding before retrying"
            )
        study = create_live_shadow_study(
            organization_id=organization.id,
            study_key=_key(organization, f"study:budget{options['budget_micros']}"),
            product_snapshot_id=product.id,
            product_promotion_assessment_id=assessment.id,
            product_market_hypothesis_id=hypothesis.id,
            provider_binding_id=provider_binding.id,
            mandate_id=mandate.id,
            runtime_binding_id=runtime_binding.id,
            planned_round_count=options["rounds"],
            schedule_document={
                "rounds": [
                    {
                        "round_number": index,
                        "scheduled_for": (now + timedelta(days=(index - 1) * 7)).isoformat(),
                    }
                    for index in range(1, options["rounds"] + 1)
                ]
            },
            initial_query_strategy_hash=INITIAL_QUERY_STRATEGY_HASH,
            budget_limit_micros=options["budget_micros"],
            admitted_at=admitted_at,
            expires_at=expires_at,
        )
        self.stdout.write(
            self.style.SUCCESS(
                f"study: {study.id} rounds={study.planned_round_count} "
                f"state={study.lineage_state} — legacy search-only diagnostic ready"
            )
        )
