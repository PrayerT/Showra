from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import httpx
import pytest
from django.conf import settings
from django.db import DatabaseError, connection, transaction

from market_research.jiangsu_official_registry_orchestration import (
    run_jiangsu_official_registry_from_identifier_receipt_v1,
)
from market_research.jiangsu_registry_identifier_orchestration import (
    run_jiangsu_registry_identifier_discovery_v1,
)
from market_research.jiangsu_registry_identity_orchestration import (
    apply_jiangsu_registry_identity_from_receipt_v1,
)
from market_research.models import (
    CninfoIssuerProfileAttempt,
    JiangsuOfficialRegistryAttempt,
    SearchCandidateObservation,
    SearchRunStatus,
)
from market_research.related_target_discovery_orchestration import (
    execute_related_target_discovery_v1,
)
from market_research.services import _database_now
from providers.jiangsu_official_registry import (
    JIANGSU_OFFICIAL_REGISTRY_INDEX_URL,
    JIANGSU_OFFICIAL_REGISTRY_QUERY_URL,
)
from tests.test_cninfo_canonical_orchestration import _environment
from tests.test_production_search_round import (
    _redirect_broker_database_to_test,
    _require_production_dispatch,
)
from tests.test_related_target_discovery_exact_operation import _committed_observation

_BROKER_ALIAS_AVAILABLE = "live_shadow_broker" in settings.DATABASES
pytestmark = pytest.mark.django_db(
    databases=(["default", "live_shadow_broker"] if _BROKER_ALIAS_AVAILABLE else ["default"]),
    transaction=True,
)

SOURCE_LEGAL_NAME = "江苏雷利电机股份有限公司"
SOURCE_USCC = "913204007876980429"
SOURCE_DOMAIN = "www.jiangsu-leili.test"
TARGET_LEGAL_NAME = "示例液压股份有限公司"
TARGET_USCC = "91320400773797680R"
TARGET_DOMAIN = "www.example-hydraulic.test"


def _registry_environment() -> dict[str, str]:
    return {
        **_environment(),
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY": (
            "candidate-identity-identifier-receipt-key-v1"
        ),
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY_ID": (
            "candidate-identity-identifier-key"
        ),
        "GROWTH_LIVE_JIANGSU_IDENTIFIER_DISCOVERY_RECEIPT_HMAC_KEY_VERSION": "v1",
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY": (
            "candidate-identity-registry-receipt-key-v1"
        ),
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_ID": ("candidate-identity-registry-key"),
        "GROWTH_LIVE_JIANGSU_REGISTRY_RECEIPT_HMAC_KEY_VERSION": "v1",
    }


def _registry_transport(*, legal_name: str, uscc: str, name_only: bool) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == JIANGSU_OFFICIAL_REGISTRY_INDEX_URL:
            return httpx.Response(
                200,
                headers={
                    "content-type": "text/html;charset=UTF-8",
                    "set-cookie": "JSESSIONID=process-only; Path=/; HttpOnly",
                },
                content=b"<html><body>public registry</body></html>",
            )
        assert str(request.url.copy_with(query=None)) == (JIANGSU_OFFICIAL_REGISTRY_QUERY_URL)
        assert request.url.params["webQueryCondition[0].fieldQueryValue"] == legal_name
        if name_only:
            assert "webQueryCondition[1].fieldQueryValue" not in request.url.params
            assert "QYZCH" not in str(request.url)
        else:
            assert request.url.params["webQueryCondition[1].fieldQueryValue"] == uscc
        return httpx.Response(
            200,
            headers={"content-type": "text/html;charset=UTF-8"},
            content=(
                "<table><tbody><tr>"
                f"<td>{legal_name}</td><td>{uscc}</td><td></td><td>在业</td>"
                "</tr></tbody></table>"
            ).encode(),
        )

    return httpx.MockTransport(handler)


def _target_transport_with_secondary() -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/data20/companyOverview/getCompanyIntroduction":
            security_code = request.url.params["scode"]
            if security_code == "601100":
                legal_name = TARGET_LEGAL_NAME
                short_name = "示例液压"
                domain = TARGET_DOMAIN
            else:
                assert security_code == "300660"
                legal_name = SOURCE_LEGAL_NAME
                short_name = "示例轴承"
                domain = SOURCE_DOMAIN
            return httpx.Response(
                200,
                headers={"content-type": "application/json;charset=UTF-8"},
                json={
                    "code": 200,
                    "data": {
                        "total": 1,
                        "count": 1,
                        "records": [
                            {
                                "basicInformation": {
                                    "ORGNAME": legal_name,
                                    "ASECNAME": short_name,
                                    "ASECCODE": security_code,
                                    "MARKET": "深交所",
                                    "F004V": "江苏省常州市公开注册地址",
                                    "F011V": domain,
                                    "F032V": "通用设备制造业",
                                }
                            }
                        ],
                    },
                },
            )
        captured_at = _database_now()
        announcements = (
            ("601100", "示例液压", "9900021530", "1225000001"),
            ("300660", "示例轴承", "9900000001", "1225000002"),
        )
        return httpx.Response(
            200,
            headers={"content-type": "application/json;charset=UTF-8"},
            json={
                "totalRecordNum": 2,
                "announcements": [
                    {
                        "secCode": code,
                        "secName": short_name,
                        "orgId": organization_id,
                        "announcementId": announcement_id,
                        "shortTitle": "公开披露文件",
                        "announcementTime": int(
                            (captured_at - timedelta(seconds=1)).timestamp() * 1000
                        ),
                        "adjunctUrl": (f"finalpage/2026-08-11/{announcement_id}.PDF"),
                        "adjunctType": "PDF",
                    }
                    for code, short_name, organization_id, announcement_id in announcements
                ],
            },
        )

    return httpx.MockTransport(handler)


def _apply_registry_identity(
    *,
    organization_id: UUID,
    related_target_discovery_attempt_id: UUID,
    profile: CninfoIssuerProfileAttempt,
    candidate: SearchCandidateObservation,
    uscc: str,
):
    environment = _registry_environment()
    identifier = run_jiangsu_registry_identifier_discovery_v1(
        organization_id=organization_id,
        related_target_discovery_attempt_id=related_target_discovery_attempt_id,
        target_candidate_observation_id=candidate.id,
        environment=environment,
        transport=_registry_transport(
            legal_name=profile.result_document["legal_name"],
            uscc=uscc,
            name_only=True,
        ),
    )
    execution = run_jiangsu_official_registry_from_identifier_receipt_v1(
        organization_id=organization_id,
        identifier_lookup_attempt_id=identifier.attempt_id,
        environment=environment,
        transport=_registry_transport(
            legal_name=profile.result_document["legal_name"],
            uscc=uscc,
            name_only=False,
        ),
    )
    registry = JiangsuOfficialRegistryAttempt.objects.get(id=execution.attempt_id)
    application = apply_jiangsu_registry_identity_from_receipt_v1(
        organization_id=organization_id,
        registry_attempt_id=registry.id,
    )
    return registry, application.applied


def test_completed_related_target_identity_closure_is_exact_and_write_once(
    tmp_path,
) -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL Candidate trigger coverage")
    _require_production_dispatch()
    _redirect_broker_database_to_test()
    graph, observation = _committed_observation(
        tmp_path,
        "related-target-candidate-identity",
    )
    organization_id = graph["organization"].id
    target_execution = execute_related_target_discovery_v1(
        organization_id=organization_id,
        related_entity_observation_id=observation.observation_attempt_id,
        environment=_environment(),
        transport=_target_transport_with_secondary(),
    )
    discovery = target_execution.committed
    assert discovery is not None
    target_candidate = SearchCandidateObservation.objects.select_related("search_run").get(
        id=discovery.target_candidate_observation_id
    )
    assert target_candidate.search_run.status == SearchRunStatus.COMPLETED
    assert target_candidate.resolved_identity_id is None
    secondary_candidate = (
        SearchCandidateObservation.objects.filter(
            search_run_id=target_candidate.search_run_id,
            organization_id=organization_id,
        )
        .exclude(id=target_candidate.id)
        .get()
    )

    target_profile = CninfoIssuerProfileAttempt.objects.get(id=discovery.target_profile_attempt_id)
    _target_registry, target_identity = _apply_registry_identity(
        organization_id=organization_id,
        related_target_discovery_attempt_id=(discovery.related_target_discovery_attempt_id),
        profile=target_profile,
        candidate=target_candidate,
        uscc=TARGET_USCC,
    )
    target_candidate.refresh_from_db()
    assert target_candidate.resolved_identity_id == target_identity.legal_entity_id

    with (
        pytest.raises(
            DatabaseError,
            match="Completed related-target Candidate identity closure is invalid",
        ),
        transaction.atomic(),
    ):
        SearchCandidateObservation.objects.filter(id=secondary_candidate.id).update(
            resolved_identity_id=target_identity.legal_entity_id
        )
    secondary_candidate.refresh_from_db()
    assert secondary_candidate.resolved_identity_id is None

    with pytest.raises(DatabaseError), transaction.atomic():
        SearchCandidateObservation.objects.filter(id=target_candidate.id).update(
            notice_title="tampered completed target"
        )
    with pytest.raises(DatabaseError), transaction.atomic():
        SearchCandidateObservation.objects.filter(id=target_candidate.id).update(
            resolved_identity_id=None
        )
    target_candidate.refresh_from_db()
    assert target_candidate.resolved_identity_id == target_identity.legal_entity_id


def test_candidate_trigger_definition_contains_receipt_bound_closure() -> None:
    if connection.vendor != "postgresql":
        pytest.skip("PostgreSQL Candidate trigger coverage")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_get_functiondef(proc.oid) FROM pg_proc AS proc "
            "JOIN pg_namespace AS namespace ON namespace.oid = proc.pronamespace "
            "WHERE namespace.nspname = 'public' "
            "AND proc.proname = 'growth_enforce_market_research_candidate_scope' "
            "AND proc.pronargs = 0"
        )
        definition = cursor.fetchone()[0]
    normalized = " ".join(definition.split())
    for fragment in (
        "OLD.resolved_identity_id IS NULL",
        "NEW.resolved_identity_id IS NOT NULL",
        "candidate_run_status = 'COMPLETED'",
        "market_research_relatedtargetdiscoveryattempt",
        "market_research_cninfoissuerprofileattempt",
        "market_research_jiangsuofficialregistryattempt",
        "market_research_sourceevidencesnapshot",
        "market_research_legalentityidentity",
        "receipt_lineage_kind = 'JIANGSU_OFFICIAL_REGISTRY'",
        "snapshot.snapshot_hash = public.growth_canonical_sha256",
        "entity.identity_hash = public.growth_canonical_sha256",
        "run.status = 'RUNNING' OR related_target_identity_resolution",
    ):
        assert fragment in normalized
    assert "current_setting(" not in normalized
    roles = (
        "showra_growth_dry_run",
        "showra_growth_sandbox",
        "showra_growth_live",
        "showra_growth_live_shadow_broker",
        "showra_growth_live_shadow_ledger",
        "showra_growth_live_shadow_network",
    )
    table = "public.market_research_searchcandidateobservation"
    with connection.cursor() as cursor:
        for role in roles:
            cursor.execute(
                "SELECT has_table_privilege(%s, %s, 'INSERT'), "
                "has_table_privilege(%s, %s, 'UPDATE'), "
                "has_table_privilege(%s, %s, 'DELETE'), "
                "has_column_privilege(%s, %s, 'resolved_identity_id', 'UPDATE')",
                [role, table, role, table, role, table, role, table],
            )
            assert cursor.fetchone() == (False, False, False, False)
