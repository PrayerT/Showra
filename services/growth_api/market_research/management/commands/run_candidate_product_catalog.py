"""出页：把一个筛选通过的候选企业出成一张多产品「产品图册」（真实只读，零外发）。

区别于 run_doubao_candidate_to_page（单产品研究预览），本命令产出 Catalog 原生
产品图册：把工厂 ACTIVE 的最新产品快照打包成一张 TARGETED 图册，收件方为筛选
通过的候选企业，CTA 为「浏览推荐产品」；不创建 message/channel/Journey/发送。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from urllib.parse import urljoin
from uuid import UUID

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from growth_runtime.spu_selection import generate_spu_selection
from market_research.models import LiveShadowStudy, SearchCandidateObservation
from portfolio.contracts import CatalogPublicationStatus
from portfolio.http_gateway import catalog_portfolio_gateway_from_settings
from portfolio.models import ProductSnapshot
from providers.catalog_showra_page import catalog_showra_page_provider_from_settings
from providers.contracts import ExecutionMode, ProductCatalogCreateRequest
from team_runtime.models import TeamRun


def _uuid(value, *, field_name):
    try:
        return UUID(str(value))
    except (TypeError, ValueError) as error:
        raise CommandError(f"{field_name} must be a UUID") from error


class Command(BaseCommand):
    help = "把筛选通过的候选企业出成一张多产品「产品图册」（零外发）"

    def add_arguments(self, parser):
        parser.add_argument("--organization-id", required=True)
        parser.add_argument("--candidate-id", required=True)
        parser.add_argument("--study-id", required=True)
        parser.add_argument("--title-hint", default="")
        parser.add_argument(
            "--execute-approved-read-only",
            action="store_true",
            help="确认执行这次真实只读出页（不产生任何客户侧写操作）",
        )

    def handle(self, *args, **options):
        organization_uuid = _uuid(options["organization_id"], field_name="organization_id")
        candidate_uuid = _uuid(options["candidate_id"], field_name="candidate_id")
        study_uuid = _uuid(options["study_id"], field_name="study_id")

        if not options["execute_approved_read_only"]:
            raise CommandError("PRODUCT_CATALOG_NEEDS_EXECUTE_APPROVAL")

        candidate = SearchCandidateObservation.objects.filter(
            id=candidate_uuid, organization_id=organization_uuid
        ).first()
        if candidate is None:
            raise CommandError("CANDIDATE_NOT_FOUND")
        recipient_name = (candidate.legal_name_hint or "").strip()
        if not recipient_name:
            raise CommandError("CANDIDATE_HAS_NO_NAME")

        study = LiveShadowStudy.objects.filter(
            id=study_uuid, organization_id=organization_uuid
        ).first()
        if study is None:
            raise CommandError("STUDY_NOT_FOUND")
        product = (
            ProductSnapshot.objects.select_related("portfolio_snapshot__catalog_organization_link")
            .filter(id=study.product_snapshot_id, organization_id=organization_uuid)
            .first()
        )
        if product is None:
            raise CommandError("STUDY_HAS_NO_FROZEN_SPU")
        catalog_organization_id = str(
            product.portfolio_snapshot.catalog_organization_link.catalog_organization_id
        )

        gateway = catalog_portfolio_gateway_from_settings()
        index = asyncio.run(
            gateway.fetch_portfolio_page(
                catalog_organization_id=catalog_organization_id,
                cursor=None,
                limit=60,
            )
        )
        active_products = tuple(
            item for item in index.products if item.status is CatalogPublicationStatus.PUBLISHED
        )
        if not active_products:
            raise CommandError("NO_ACTIVE_PRODUCTS")

        scope = (
            study.research_scope_document if isinstance(study.research_scope_document, dict) else {}
        )
        selection = generate_spu_selection(
            {
                "research_scope": scope,
                "products": [
                    {
                        "snapshot_id": str(item.snapshot_id),
                        "name": item.name,
                        "category": item.category or "未分类",
                        "model_number": item.model_number or "",
                    }
                    for item in active_products
                ],
            }
        )
        snapshot_ids = tuple(selection["selected_snapshot_ids"])
        if not snapshot_ids:
            frozen_ref = str(scope.get("product_snapshot_ref") or "").strip()
            snapshot_ids = (
                (frozen_ref,)
                if frozen_ref
                else tuple(str(item.snapshot_id) for item in active_products)
            )
        if not snapshot_ids:
            raise CommandError("SPU_SELECTION_EMPTY")

        digest = hashlib.sha256(
            f"product-catalog-v1:{organization_uuid}:{candidate_uuid}:"
            f"{','.join(snapshot_ids)}".encode()
        ).hexdigest()
        request = ProductCatalogCreateRequest(
            execution_mode=ExecutionMode.LIVE,
            organization_id=str(organization_uuid),
            journey_id=f"research-preview:{candidate_uuid}",
            campaign_id=f"research-preview:{study_uuid}",
            recipient_name=recipient_name,
            recipient_label="",
            product_snapshot_ids=snapshot_ids,
            title_hint=options["title_hint"],
            language="zh-CN",
            idempotency_key=f"product-catalog:{digest[:40]}",
        )
        provider = catalog_showra_page_provider_from_settings(
            catalog_organization_id=catalog_organization_id,
            execution_mode=ExecutionMode.LIVE,
        )
        try:
            result = provider.create_product_catalog(request)
        finally:
            close = getattr(provider, "close", None)
            if close is not None:
                close()

        origin = str(settings.GROWTH_SHOWROOM_PUBLIC_ORIGIN).rstrip("/") + "/"
        payload = {
            "page_version_id": result.page_version_id,
            "controlled_preview_ref": result.controlled_preview_ref,
            "preview_url": urljoin(origin, result.controlled_preview_ref.lstrip("/")),
            "status": result.status.value,
            "content_hash": result.content_hash,
            "product_count": result.product_count,
            "recipient_name": recipient_name,
            "selection_rationale": selection["rationale"],
            "model_provider": selection["model_provider"],
            "model_name": selection["model_name"],
            "model_request_count": selection["model_request_count"],
            "customer_side_effect_count": 0,
            "provider_send_count": 0,
        }
        with transaction.atomic():
            team_run = TeamRun.objects.select_for_update().get(
                id=study.portfolio_snapshot.team_run_id,
                organization_id=organization_uuid,
                execution_mode=ExecutionMode.LIVE,
                simulation=False,
            )
            result_refs = list(
                dict.fromkeys(
                    (
                        *team_run.result_refs,
                        f"product-catalog-candidate:{candidate.id}",
                        f"product-catalog-page-version:{result.page_version_id}",
                        f"product-catalog-preview:{result.controlled_preview_ref}",
                    )
                )
            )
            usage = dict(team_run.usage) if isinstance(team_run.usage, dict) else {}
            usage.update(
                {
                    "product_catalog_count": sum(
                        1 for ref in result_refs if ref.startswith("product-catalog-page-version:")
                    ),
                    "provider_send_count": 0,
                    "customer_side_effect_count": 0,
                }
            )
            team_run.result_refs = result_refs
            team_run.usage = usage
            team_run.full_clean()
            team_run.save(update_fields=["result_refs", "usage", "updated_at"])
        self.stdout.write(json.dumps(payload, ensure_ascii=False, sort_keys=True))
