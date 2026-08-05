import hashlib
import hmac
import json
import re
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import IntegrityError, models, transaction
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError

from domains.accounts.models import AuditLog
from domains.common.api import json_safe
from domains.products.models import Product, ProductVariant

from .models import (
    ApprovalPolicy,
    ContractEnvelope,
    ExternalEntityMapping,
    ExternalOrder,
    OrchestrationStep,
    PaymentAttempt,
    Quote,
    QuoteLine,
    QuoteVersion,
    Shipment,
    TransactionProviderConfig,
    TransactionTimelineEvent,
    WebhookReceipt,
)
from .providers import (
    LocalQuoteDocumentProvider,
    MockCarrierProvider,
    MockCrmProvider,
    MockESignProvider,
    MockOrderProvider,
    MockPaymentProvider,
    ProviderUnavailable,
)

SHIPMENT_RANK = {"CREATED": 10, "PICKED_UP": 20, "IN_TRANSIT": 30, "DELIVERED": 40}
CRM_STAGE_RANK = {
    "QUOTE_SENT": 10,
    "ACCEPTED": 20,
    "PAID": 30,
    "CREATED": 40,
    "PICKED_UP": 50,
    "IN_TRANSIT": 60,
    "DELIVERED": 70,
}
PROVIDER_DEFAULTS = {
    "ESIGN": "mock_esign",
    "PAYMENT": "mock_payment",
    "ORDER": "mock_order",
    "CARRIER": "mock_carrier",
    "CRM": "mock_crm",
}


def audit(*, organization, actor, action, entity, before=None, after=None):
    AuditLog.objects.create(
        organization=organization,
        actor=actor,
        action=action,
        entity_type=entity.__class__.__name__,
        entity_id=entity.id,
        before=json_safe(before or {}),
        after=json_safe(after or {}),
    )


def _timeline_quote_version(entity):
    """Return the explicit quote version behind a transaction timeline entity."""

    if entity is None:
        return None
    if isinstance(entity, QuoteVersion):
        return entity.version
    if isinstance(entity, Quote):
        return entity.current_version
    version = getattr(entity, "version", None)
    if isinstance(version, QuoteVersion):
        return version.version
    order = getattr(entity, "order", None)
    order_version = getattr(order, "version", None)
    if isinstance(order_version, QuoteVersion):
        return order_version.version
    if isinstance(entity, ExternalEntityMapping) and entity.entity_type == "DEAL":
        return (
            Quote.objects.filter(id=entity.internal_id)
            .values_list("current_version", flat=True)
            .first()
        )
    return None


def timeline(
    *,
    inquiry,
    event_type,
    title,
    status="",
    entity=None,
    external_id="",
    details=None,
    actor=None,
    dedupe_key,
):
    event_details = dict(details or {})
    quote_version_number = _timeline_quote_version(entity)
    if quote_version_number is not None:
        event_details.setdefault("quote_version", quote_version_number)
    event, _ = TransactionTimelineEvent.objects.get_or_create(
        organization=inquiry.organization,
        dedupe_key=dedupe_key,
        defaults={
            "inquiry": inquiry,
            "event_type": event_type,
            "title": title,
            "status": status,
            "entity_type": entity.__class__.__name__ if entity else "",
            "entity_id": entity.id if entity else None,
            "external_id": external_id,
            "details": json_safe(event_details),
            "occurred_at": timezone.now(),
            "actor": actor,
        },
    )
    return event


def ignored_status_timeline(
    *, inquiry, provider, event_id, classification, entity, target, occurred_at
):
    """Persist one uniform, non-operative evidence row for every ignored callback."""

    return timeline(
        inquiry=inquiry,
        event_type="STATUS_UPDATE_IGNORED",
        title=f"{provider.upper()} 状态更新已忽略：{classification}",
        status=classification,
        entity=entity,
        external_id=getattr(entity, "external_id", ""),
        details={
            "classification": classification,
            "provider": provider,
            "event_id": event_id,
            "current_status": getattr(entity, "status", None)
            or getattr(entity, "sync_status", None),
            "requested_status": target,
            "source_occurred_at": occurred_at.isoformat(),
            "downstream_triggered": False,
        },
        dedupe_key=f"webhook:{provider}:{event_id}:ignored",
    )


def crm_transition_classification(mapping, target, occurred_at):
    if target not in CRM_STAGE_RANK:
        raise ValidationError("CRM stage 无效。")
    if mapping is None:
        return "APPLIED"
    if mapping.status_occurred_at and occurred_at < mapping.status_occurred_at:
        return "IGNORED_OLD_EVENT"
    if target == mapping.sync_status:
        return "IGNORED_NO_CHANGE"
    current_rank = CRM_STAGE_RANK.get(mapping.sync_status, 0)
    if CRM_STAGE_RANK[target] < current_rank:
        return "IGNORED_INVALID_TRANSITION"
    return "APPLIED"


def fact_value(value, default=""):
    if isinstance(value, dict):
        if value.get("confirmation_status") != "confirmed":
            return default
        return value.get("value", default)
    return value if value not in (None, "") else default


def _decimal(value, name, minimum=None):
    try:
        result = Decimal(str(value))
    except Exception as error:
        raise ValidationError({name: "必须是有效数字。"}) from error
    if not result.is_finite():
        raise ValidationError({name: "必须是有限数字。"})
    if minimum is not None and result < Decimal(str(minimum)):
        raise ValidationError({name: f"不能小于 {minimum}。"})
    limit = Decimal("9999999999999.999") if name == "quantity" else Decimal("99999999999999.99")
    if result > limit:
        raise ValidationError({name: "数值超出系统可保存范围。"})
    return result


def version_payload(version):
    return {
        "version": version.version,
        "currency": version.currency,
        "tax_amount": str(version.tax_amount),
        "shipping_amount": str(version.shipping_amount),
        "deposit_percent": str(version.deposit_percent),
        "discount_percent": str(version.discount_percent),
        "trade_terms": version.trade_terms,
        "payment_terms": version.payment_terms,
        "validity_days": version.validity_days,
        "notes": version.notes,
        "lines": [
            {
                "product_id": str(line.product_id) if line.product_id else None,
                "variant_id": str(line.variant_id) if line.variant_id else None,
                "product_name": line.product_name,
                "model_number": line.model_number,
                "sku": line.sku,
                "quantity": str(line.quantity),
                "unit_price": str(line.unit_price),
                "list_unit_price": str(line.list_unit_price)
                if line.list_unit_price is not None
                else None,
                "unit_cost": str(line.unit_cost) if line.unit_cost is not None else None,
                "moq": line.moq,
                "lead_time_days": line.lead_time_days,
                "snapshot": line.snapshot,
            }
            for line in version.lines.all().order_by("created_at")
        ],
    }


@transaction.atomic
def create_version(*, quote, data, actor, allow_subsequent=False):
    quote = Quote.objects.select_for_update().select_related("inquiry").get(id=quote.id)
    if quote.accepted_version_id:
        raise ValidationError("买家已接受的报价不能再改版；请另建后续变更流程。")
    previous = quote.versions.select_for_update().order_by("-version").first()
    if previous and previous.status == "DRAFT":
        raise ValidationError("当前已有可编辑草稿版本。")
    if previous and not allow_subsequent:
        raise ValidationError("新版本必须由老板通过“发起修订”创建。")
    number = (previous.version + 1) if previous else 1
    lines_data = data.get("lines")
    if not isinstance(lines_data, list) or not lines_data:
        raise ValidationError({"lines": "报价至少需要一个行项目。"})
    if len(lines_data) > 100:
        raise ValidationError({"lines": "单个报价最多 100 个行项目。"})
    if any(not isinstance(item, dict) for item in lines_data):
        raise ValidationError({"lines": "每个报价行必须是对象。"})
    currency = str(data.get("currency", "USD")).upper()
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise ValidationError({"currency": "币种必须是 3 位大写 ISO 代码。"})
    try:
        validity_days = int(data.get("validity_days", 14))
    except (TypeError, ValueError) as error:
        raise ValidationError({"validity_days": "有效期必须是整数天。"}) from error
    if not 1 <= validity_days <= 365:
        raise ValidationError({"validity_days": "有效期必须在 1 到 365 天之间。"})
    version = QuoteVersion.objects.create(
        organization=quote.organization,
        quote=quote,
        version=number,
        currency=currency,
        tax_amount=_decimal(data.get("tax_amount", 0), "tax_amount", 0),
        shipping_amount=_decimal(data.get("shipping_amount", 0), "shipping_amount", 0),
        deposit_percent=_decimal(data.get("deposit_percent", 30), "deposit_percent", 0),
        discount_percent=_decimal(data.get("discount_percent", 0), "discount_percent", 0),
        trade_terms=str(data.get("trade_terms", quote.inquiry.trade_terms or "")),
        payment_terms=str(data.get("payment_terms", "30% deposit, balance before shipment")),
        validity_days=validity_days,
        notes=str(data.get("notes", "")),
        created_by=actor,
    )
    if version.deposit_percent > 100 or version.discount_percent > 100:
        raise ValidationError("百分比不能超过 100。")
    subtotal = Decimal("0")
    for item in lines_data:
        product = Product.objects.filter(
            id=item.get("product_id"), organization=quote.organization
        ).first()
        if not product:
            raise ValidationError({"product_id": "产品不存在或不属于当前企业。"})
        if not quote.inquiry.items.filter(product=product).exists():
            raise ValidationError({"product_id": "报价行必须来自当前询价的产品。"})
        variant = None
        if item.get("variant_id"):
            variant = ProductVariant.objects.filter(
                id=item["variant_id"], product=product, organization=quote.organization
            ).first()
            if not variant:
                raise ValidationError({"variant_id": "SKU 不属于该产品或当前企业。"})
        quantity = _decimal(item.get("quantity"), "quantity", "0.001")
        unit_price = _decimal(item.get("unit_price"), "unit_price", 0)
        commercial = product.commercial_terms if isinstance(product.commercial_terms, dict) else {}
        name = str(fact_value(product.name, "未命名产品"))
        model = str(fact_value(product.model_number, ""))
        snapshot = {
            "product_name": name,
            "model_number": model,
            "sku": variant.sku if variant else "",
            "variant_selection": item.get("variant_selection", {}),
            "commercial_terms": commercial,
            "captured_at": timezone.now().isoformat(),
        }
        try:
            moq = int(item.get("moq", commercial.get("moq", 1) or 1))
            lead_time_days = int(
                item.get("lead_time_days", commercial.get("lead_time_days", 0) or 0)
            )
        except (TypeError, ValueError) as error:
            raise ValidationError("MOQ 和交期必须是整数。") from error
        if not 1 <= moq <= 100_000_000:
            raise ValidationError({"moq": "MOQ 必须在 1 到 100000000 之间。"})
        if not 0 <= lead_time_days <= 3650:
            raise ValidationError({"lead_time_days": "交期必须在 0 到 3650 天之间。"})
        QuoteLine.objects.create(
            organization=quote.organization,
            version=version,
            product=product,
            variant=variant,
            product_name=name,
            model_number=model,
            sku=variant.sku if variant else "",
            quantity=quantity,
            unit_price=unit_price,
            list_unit_price=(
                _decimal(item["list_unit_price"], "list_unit_price", 0)
                if item.get("list_unit_price") is not None
                else None
            ),
            unit_cost=(
                _decimal(item["unit_cost"], "unit_cost", 0)
                if item.get("unit_cost") is not None
                else None
            ),
            moq=moq,
            lead_time_days=lead_time_days,
            snapshot=snapshot,
        )
        subtotal += quantity * unit_price
    version.subtotal = subtotal.quantize(Decimal("0.01"))
    version.total_amount = (
        version.subtotal + version.tax_amount + version.shipping_amount
    ).quantize(Decimal("0.01"))
    if version.total_amount > Decimal("99999999999999.99"):
        raise ValidationError({"lines": "报价总额超出系统可保存范围。"})
    payload = version_payload(version)
    version.snapshot_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()
    version.save(update_fields=["subtotal", "total_amount", "snapshot_hash", "updated_at"])
    quote.current_version = number
    quote.status = "DRAFT"
    quote.save(update_fields=["current_version", "status", "updated_at"])
    timeline(
        inquiry=quote.inquiry,
        event_type="QUOTE_VERSION_CREATED",
        title=f"报价 V{number} 已创建",
        status="DRAFT",
        entity=version,
        actor=actor,
        dedupe_key=f"quote-version:{version.id}:created",
        details={"total": str(version.total_amount), "currency": version.currency},
    )
    audit(
        organization=quote.organization,
        actor=actor,
        action="quote.version_created",
        entity=version,
        after={"snapshot_hash": version.snapshot_hash, "version": number},
    )
    return version


def approval_risks(version):
    policy = ApprovalPolicy.objects.filter(
        organization=version.organization, is_active=True
    ).first()
    if not policy:
        policy = ApprovalPolicy.objects.create(organization=version.organization)
    reasons = []
    if version.total_amount >= policy.amount_threshold:
        reasons.append("AMOUNT_THRESHOLD")
    if version.discount_percent >= policy.discount_threshold_percent:
        reasons.append("DISCOUNT_THRESHOLD")
    margins = []
    for line in version.lines.all():
        if line.unit_cost is not None and line.unit_price:
            margins.append((line.unit_price - line.unit_cost) / line.unit_price * 100)
    minimum_margin = min(margins) if margins else None
    if minimum_margin is not None and minimum_margin < policy.margin_floor_percent:
        reasons.append("MARGIN_FLOOR")
    return reasons, {
        "total_amount": str(version.total_amount),
        "discount_percent": str(version.discount_percent),
        "minimum_margin_percent": str(minimum_margin.quantize(Decimal("0.01")))
        if minimum_margin is not None
        else None,
        "amount_threshold": str(policy.amount_threshold),
        "discount_threshold_percent": str(policy.discount_threshold_percent),
        "margin_floor_percent": str(policy.margin_floor_percent),
    }


def freeze_and_document(version):
    if version.status not in {"APPROVED", "SENT"}:
        raise ValidationError("只有已批准版本可以生成正式 PDF。")
    if not version.frozen_at:
        version.frozen_at = timezone.now()
        version.valid_until = version.frozen_at + timedelta(days=version.validity_days)
        content = LocalQuoteDocumentProvider.generate(version)
        version.pdf_content = content
        version.pdf_hash = hashlib.sha256(content).hexdigest()
        version.save(
            update_fields=["frozen_at", "valid_until", "pdf_content", "pdf_hash", "updated_at"]
        )
        if not LocalQuoteDocumentProvider.verify(content, version.pdf_hash):
            raise ValidationError("报价 PDF 校验失败。")
    return version


def provider_config(organization, kind):
    return TransactionProviderConfig.objects.filter(organization=organization, kind=kind).first()


def provider_states(organization):
    current = {
        item.kind: item
        for item in TransactionProviderConfig.objects.filter(organization=organization)
    }
    return [
        {
            "kind": kind,
            "provider_key": (current[kind].provider_key if kind in current else key),
            "enabled": bool(kind in current and current[kind].enabled),
            "environment": current[kind].environment if kind in current else "SANDBOX",
            "health_status": current[kind].health_status if kind in current else "NOT_CONFIGURED",
            "failure_mode": bool(kind in current and current[kind].failure_mode),
            "state_label": "Sandbox 已启用"
            if kind in current and current[kind].enabled
            else "未启用",
        }
        for kind, key in PROVIDER_DEFAULTS.items()
    ]


def _run_step(version, name, operation):
    with transaction.atomic():
        step, _ = OrchestrationStep.objects.get_or_create(
            organization=version.organization, version=version, step=name
        )
        step = OrchestrationStep.objects.select_for_update().get(id=step.id)
        if step.status == "SUCCEEDED":
            return step
        if step.status == "RUNNING" and step.updated_at > timezone.now() - timedelta(minutes=5):
            return step
        step.status = "RUNNING"
        step.attempts += 1
        step.last_error = ""
        step.save()
    try:
        external_id = operation() or ""
    except ProviderUnavailable as error:
        with transaction.atomic():
            step = OrchestrationStep.objects.select_for_update().get(id=step.id)
            step.status = "FAILED"
            step.last_error = str(error)
            step.save()
        timeline(
            inquiry=version.quote.inquiry,
            event_type="ORCHESTRATION_FAILED",
            title=f"{name} 失败，可恢复后重试",
            status="FAILED",
            entity=step,
            details={"error": str(error), "attempts": step.attempts},
            dedupe_key=f"step:{step.id}:failed:{step.attempts}",
        )
        return step
    with transaction.atomic():
        step = OrchestrationStep.objects.select_for_update().get(id=step.id)
        step.status = "SUCCEEDED"
        step.external_id = external_id
        step.completed_at = timezone.now()
        step.save()
    return step


def ensure_crm(version, stage, occurred_at=None):
    stage = str(stage).upper()
    if stage not in CRM_STAGE_RANK:
        raise ValidationError(
            "CRM stage 必须是 QUOTE_SENT、ACCEPTED、PAID、CREATED、"
            "PICKED_UP、IN_TRANSIT 或 DELIVERED。"
        )
    occurred_at = occurred_at or timezone.now()
    if timezone.is_naive(occurred_at):
        raise ValidationError("CRM occurred_at 必须包含时区。")
    config = provider_config(version.organization, "CRM")
    if not config or not config.enabled:
        return None
    result = {}

    with transaction.atomic():
        current_deal = (
            ExternalEntityMapping.objects.select_for_update()
            .filter(
                organization=version.organization,
                provider="mock_crm",
                entity_type="DEAL",
                internal_id=version.quote_id,
            )
            .first()
        )
        preflight = crm_transition_classification(current_deal, stage, occurred_at)
    if preflight != "APPLIED":
        ignored_status_timeline(
            inquiry=version.quote.inquiry,
            provider="crm",
            event_id=f"manual-{version.id}-{stage}-{occurred_at.isoformat()}",
            classification=preflight,
            entity=current_deal or version,
            target=stage,
            occurred_at=occurred_at,
        )
        return {
            "deal": current_deal.external_id if current_deal else "",
            "classification": preflight,
        }

    def operation():
        ids = MockCrmProvider.upsert_contact_and_deal(config, version.quote)
        result.update(ids)
        now = timezone.now()
        with transaction.atomic():
            for entity_type, external_id in ids.items():
                internal = (
                    version.quote.inquiry.contact_id
                    if entity_type == "contact"
                    else version.quote_id
                )
                mapping = (
                    ExternalEntityMapping.objects.select_for_update()
                    .filter(
                        organization=version.organization,
                        provider="mock_crm",
                        entity_type=entity_type.upper(),
                        internal_id=internal,
                    )
                    .first()
                )
                classification = crm_transition_classification(mapping, stage, occurred_at)
                if classification != "APPLIED":
                    continue
                if mapping is None:
                    ExternalEntityMapping.objects.create(
                        organization=version.organization,
                        provider="mock_crm",
                        entity_type=entity_type.upper(),
                        internal_id=internal,
                        external_id=external_id,
                        sync_status=stage,
                        last_synced_at=now,
                        status_occurred_at=occurred_at,
                    )
                else:
                    mapping.external_id = external_id
                    mapping.sync_status = stage
                    mapping.last_synced_at = now
                    mapping.status_occurred_at = occurred_at
                    mapping.save()
        result["classification"] = "APPLIED"
        return ids["deal"]

    # CRM can be revisited at each authoritative milestone without creating duplicate entities.
    step = _run_step(version, f"CRM_{stage}", operation)
    if step.status == "SUCCEEDED":
        if not result:
            result = {"deal": step.external_id, "classification": "IGNORED_NO_CHANGE"}
        else:
            timeline(
                inquiry=version.quote.inquiry,
                event_type="CRM_SYNCED",
                title=f"CRM 已同步到 {stage}",
                status=stage,
                entity=version,
                external_id=step.external_id,
                details={"classification": "APPLIED", "source_occurred_at": occurred_at},
                dedupe_key=f"crm:{version.id}:{stage}",
            )
    return result or None


def ensure_contract_and_payment(version):
    esign = provider_config(version.organization, "ESIGN")
    envelope = None
    if esign and esign.enabled:

        def create_contract():
            external_id = MockESignProvider.create_envelope(esign, version)
            envelope, created = ContractEnvelope.objects.get_or_create(
                organization=version.organization,
                version=version,
                defaults={
                    "external_id": external_id,
                    "status": "SENT",
                    "sent_at": timezone.now(),
                    "status_occurred_at": timezone.now(),
                },
            )
            if created:
                timeline(
                    inquiry=version.quote.inquiry,
                    event_type="CONTRACT_SENT",
                    title="Sandbox 合同已发送",
                    status=envelope.status,
                    entity=envelope,
                    external_id=envelope.external_id,
                    dedupe_key=f"contract:{envelope.id}:sent",
                )
            return envelope.external_id

        _run_step(version, "ESIGN_CREATE", create_contract)
        envelope = ContractEnvelope.objects.filter(version=version).first()
    payment = provider_config(version.organization, "PAYMENT")
    # When e-sign is enabled, a provider-verified signature is the gate for payment creation.
    if (
        payment
        and payment.enabled
        and (not esign or not esign.enabled or (envelope and envelope.status == "SIGNED"))
    ):

        def create_payment():
            attempt_number = (
                version.payments.aggregate(models_max=models.Max("attempt_number"))["models_max"]
                or 0
            ) + 1
            external_id = MockPaymentProvider.create_checkout(payment, version, attempt_number)
            attempt, created = PaymentAttempt.objects.get_or_create(
                external_id=external_id,
                defaults={
                    "organization": version.organization,
                    "version": version,
                    "attempt_number": attempt_number,
                    "amount": (version.total_amount * version.deposit_percent / 100).quantize(
                        Decimal("0.01")
                    ),
                    "currency": version.currency,
                    "status": "PENDING",
                    "status_occurred_at": timezone.now(),
                },
            )
            if created:
                timeline(
                    inquiry=version.quote.inquiry,
                    event_type="PAYMENT_CREATED",
                    title="Sandbox 定金支付已创建",
                    status=attempt.status,
                    entity=attempt,
                    external_id=external_id,
                    dedupe_key=f"payment:{attempt.id}:created",
                )
            return attempt.external_id

        _run_step(version, "PAYMENT_CREATE", create_payment)


def _webhook_secret(provider):
    return hashlib.sha256(
        f"showra-tx-webhook:{provider}:{settings.SECRET_KEY}".encode()
    ).hexdigest()


def sign_webhook(provider, timestamp, body):
    return hmac.new(
        _webhook_secret(provider).encode(), f"{timestamp}.".encode() + body, hashlib.sha256
    ).hexdigest()


def process_webhook(*, organization, provider, event_id, payload, payload_hash, occurred_at):
    if provider not in {"esign", "payment", "carrier", "crm"}:
        raise ValidationError("未知 webhook provider。")
    if not isinstance(payload, dict):
        raise ValidationError("Webhook payload 必须是对象。")
    if str(payload.get("organization_id", "")) != str(organization.id):
        raise ValidationError("Webhook 租户不匹配。")
    if provider in {"esign", "payment", "carrier"}:
        if not isinstance(payload.get("external_id"), str) or not payload["external_id"]:
            raise ValidationError("Webhook 缺少 external_id。")
        if not isinstance(payload.get("status"), str) or not payload["status"]:
            raise ValidationError("Webhook 缺少 status。")
    with transaction.atomic():
        receipt, created = WebhookReceipt.objects.select_for_update().get_or_create(
            organization=organization,
            provider=provider,
            event_id=event_id,
            defaults={
                "payload_hash": payload_hash,
                "occurred_at": occurred_at,
                "payload": payload,
                "signature_verified": True,
                "last_attempt_at": timezone.now(),
            },
        )
        if not created:
            if receipt.payload_hash != payload_hash:
                raise ValidationError("EVENT_ID_CONFLICT")
            if receipt.status == "PROCESSED":
                return receipt, "DUPLICATE"
            if receipt.status == "PROCESSING":
                return receipt, "IN_PROGRESS"
            if receipt.status.startswith("IGNORED_"):
                return receipt, receipt.classification or receipt.status
            receipt.attempt_count += 1
            receipt.status = "PROCESSING"
            receipt.error = ""
            receipt.retryable = False
            receipt.last_attempt_at = timezone.now()
            receipt.save()
        else:
            receipt.status = "PROCESSING"
            receipt.last_attempt_at = timezone.now()
            receipt.save(update_fields=["status", "last_attempt_at", "updated_at"])
    try:
        if provider == "esign":
            classification = _apply_esign(organization, payload, event_id)
        elif provider == "payment":
            classification = _apply_payment(organization, payload, event_id)
        elif provider == "carrier":
            classification = _apply_carrier(organization, payload, event_id, occurred_at)
        elif provider == "crm":
            classification = _apply_crm(organization, payload, event_id, occurred_at)
        else:
            raise ValidationError("未知 webhook provider。")
    except (
        IntegrityError,
        ValidationError,
        ProviderUnavailable,
        KeyError,
        ObjectDoesNotExist,
    ) as error:
        with transaction.atomic():
            receipt = WebhookReceipt.objects.select_for_update().get(id=receipt.id)
            receipt.status = "FAILED"
            receipt.classification = "FAILED_RETRYABLE"
            receipt.retryable = True
            receipt.error = str(error)
            receipt.save(
                update_fields=[
                    "status",
                    "classification",
                    "retryable",
                    "error",
                    "updated_at",
                ]
            )
        audit(
            organization=organization,
            actor=None,
            action="transaction.webhook_failed",
            entity=receipt,
            after={"provider": provider, "event_id": event_id, "error": str(error)},
        )
        return receipt, "FAILED_RETRYABLE"
    with transaction.atomic():
        receipt = WebhookReceipt.objects.select_for_update().get(id=receipt.id)
        receipt.classification = classification
        receipt.status = "PROCESSED" if classification == "APPLIED" else classification
        receipt.retryable = False
        receipt.save(update_fields=["status", "classification", "retryable", "updated_at"])
    audit(
        organization=organization,
        actor=None,
        action="transaction.webhook_processed",
        entity=receipt,
        after={"provider": provider, "event_id": event_id, "status": receipt.status},
    )
    return receipt, classification


@transaction.atomic
def _apply_esign(organization, payload, event_id):
    envelope = (
        ContractEnvelope.objects.select_for_update()
        .select_related("version__quote__inquiry")
        .get(organization=organization, external_id=payload["external_id"])
    )
    target = str(payload["status"]).upper()
    transitions = {
        "CREATED": {"SENT"},
        "SENT": {"SIGNED", "DECLINED", "EXPIRED"},
        "SIGNED": set(),
        "DECLINED": set(),
        "EXPIRED": set(),
    }
    if target not in transitions:
        raise ValidationError("合同状态无效。")
    occurred_at = parse_datetime(payload["occurred_at"])
    if envelope.status_occurred_at and occurred_at < envelope.status_occurred_at:
        ignored_status_timeline(
            inquiry=envelope.version.quote.inquiry,
            provider="esign",
            event_id=event_id,
            classification="IGNORED_OLD_EVENT",
            entity=envelope,
            target=target,
            occurred_at=occurred_at,
        )
        return "IGNORED_OLD_EVENT"
    if target == envelope.status:
        ignored_status_timeline(
            inquiry=envelope.version.quote.inquiry,
            provider="esign",
            event_id=event_id,
            classification="IGNORED_NO_CHANGE",
            entity=envelope,
            target=target,
            occurred_at=occurred_at,
        )
        return "IGNORED_NO_CHANGE"
    if target not in transitions.get(envelope.status, set()):
        ignored_status_timeline(
            inquiry=envelope.version.quote.inquiry,
            provider="esign",
            event_id=event_id,
            classification="IGNORED_INVALID_TRANSITION",
            entity=envelope,
            target=target,
            occurred_at=occurred_at,
        )
        return "IGNORED_INVALID_TRANSITION"
    envelope.status = target
    if target == "SIGNED":
        envelope.signed_at = occurred_at
    envelope.status_occurred_at = occurred_at
    envelope.evidence_hash = hashlib.sha256(
        json.dumps(payload, sort_keys=True).encode()
    ).hexdigest()
    envelope.save()
    timeline(
        inquiry=envelope.version.quote.inquiry,
        event_type="CONTRACT_STATUS",
        title=f"合同状态：{target}",
        status=target,
        entity=envelope,
        external_id=envelope.external_id,
        dedupe_key=f"webhook:esign:{event_id}",
    )
    if target == "SIGNED":
        ensure_contract_and_payment(envelope.version)
    return "APPLIED"


@transaction.atomic
def _apply_payment(organization, payload, event_id):
    attempt = (
        PaymentAttempt.objects.select_for_update()
        .select_related("version__quote__inquiry")
        .get(organization=organization, external_id=payload["external_id"])
    )
    target = str(payload["status"]).upper()
    transitions = {
        "PENDING": {"FAILED", "SUCCEEDED"},
        "FAILED": {"SUCCEEDED"},
        "SUCCEEDED": {"REFUNDED"},
        "REFUNDED": set(),
    }
    if target not in transitions:
        raise ValidationError("支付状态无效。")
    occurred_at = parse_datetime(payload["occurred_at"])
    if attempt.status_occurred_at and occurred_at < attempt.status_occurred_at:
        ignored_status_timeline(
            inquiry=attempt.version.quote.inquiry,
            provider="payment",
            event_id=event_id,
            classification="IGNORED_OLD_EVENT",
            entity=attempt,
            target=target,
            occurred_at=occurred_at,
        )
        return "IGNORED_OLD_EVENT"
    if target == attempt.status:
        ignored_status_timeline(
            inquiry=attempt.version.quote.inquiry,
            provider="payment",
            event_id=event_id,
            classification="IGNORED_NO_CHANGE",
            entity=attempt,
            target=target,
            occurred_at=occurred_at,
        )
        return "IGNORED_NO_CHANGE"
    if target not in transitions.get(attempt.status, set()):
        ignored_status_timeline(
            inquiry=attempt.version.quote.inquiry,
            provider="payment",
            event_id=event_id,
            classification="IGNORED_INVALID_TRANSITION",
            entity=attempt,
            target=target,
            occurred_at=occurred_at,
        )
        return "IGNORED_INVALID_TRANSITION"
    attempt.status = target
    attempt.status_occurred_at = occurred_at
    if target == "SUCCEEDED":
        attempt.paid_at = attempt.paid_at or occurred_at
    if target == "REFUNDED":
        attempt.refunded_at = attempt.refunded_at or occurred_at
    attempt.save()
    timeline(
        inquiry=attempt.version.quote.inquiry,
        event_type="PAYMENT_STATUS",
        title=f"支付状态：{target}",
        status=target,
        entity=attempt,
        external_id=attempt.external_id,
        dedupe_key=f"webhook:payment:{event_id}",
    )
    if target == "SUCCEEDED":
        ensure_order(attempt.version)
        ensure_crm(attempt.version, "PAID", occurred_at=occurred_at)
    return "APPLIED"


def ensure_order(version):
    config = provider_config(version.organization, "ORDER")
    if not config or not config.enabled:
        return None
    created_box = {"value": False}

    def create_order():
        external_id = MockOrderProvider.create_order(config, version)
        order, created = ExternalOrder.objects.get_or_create(
            version=version,
            defaults={
                "organization": version.organization,
                "external_id": external_id,
                "idempotency_key": f"quote-version:{version.id}",
                "created_external_at": timezone.now(),
            },
        )
        created_box["value"] = created
        return order.external_id

    step = _run_step(version, "ORDER_CREATE", create_order)
    if step.status != "SUCCEEDED":
        return None
    order = ExternalOrder.objects.get(version=version)
    if created_box["value"]:
        timeline(
            inquiry=version.quote.inquiry,
            event_type="ORDER_CREATED",
            title="ERP/WMS Sandbox 订单已创建",
            status=order.status,
            entity=order,
            external_id=order.external_id,
            dedupe_key=f"order:{order.id}:created",
        )
    carrier = provider_config(version.organization, "CARRIER")
    if carrier and carrier.enabled:

        def create_shipment():
            shipment_id, tracking = MockCarrierProvider.create_shipment(carrier, order)
            shipment, ship_created = Shipment.objects.get_or_create(
                order=order,
                defaults={
                    "organization": version.organization,
                    "external_id": shipment_id,
                    "tracking_number": tracking,
                    "occurred_at": timezone.now(),
                    "history": [{"status": "CREATED", "occurred_at": timezone.now().isoformat()}],
                },
            )
            if ship_created:
                timeline(
                    inquiry=version.quote.inquiry,
                    event_type="SHIPMENT_STATUS",
                    title="物流单已创建",
                    status="CREATED",
                    entity=shipment,
                    external_id=shipment.external_id,
                    dedupe_key=f"shipment:{shipment.id}:created",
                )
            return shipment.external_id

        _run_step(version, "CARRIER_CREATE", create_shipment)
    return order


@transaction.atomic
def _apply_carrier(organization, payload, event_id, occurred_at):
    shipment = (
        Shipment.objects.select_for_update()
        .select_related("order__version__quote__inquiry")
        .get(organization=organization, external_id=payload["external_id"])
    )
    target = str(payload["status"]).upper()
    if target not in SHIPMENT_RANK:
        raise ValidationError("物流状态无效。")
    transitions = {
        "CREATED": {"PICKED_UP"},
        "PICKED_UP": {"IN_TRANSIT"},
        "IN_TRANSIT": {"DELIVERED"},
        "DELIVERED": set(),
    }
    rank = SHIPMENT_RANK[target]
    if shipment.occurred_at and occurred_at < shipment.occurred_at:
        ignored_status_timeline(
            inquiry=shipment.order.version.quote.inquiry,
            provider="carrier",
            event_id=event_id,
            classification="IGNORED_OLD_EVENT",
            entity=shipment,
            target=target,
            occurred_at=occurred_at,
        )
        return "IGNORED_OLD_EVENT"
    if target == shipment.status:
        ignored_status_timeline(
            inquiry=shipment.order.version.quote.inquiry,
            provider="carrier",
            event_id=event_id,
            classification="IGNORED_NO_CHANGE",
            entity=shipment,
            target=target,
            occurred_at=occurred_at,
        )
        return "IGNORED_NO_CHANGE"
    if target not in transitions.get(shipment.status, set()):
        ignored_status_timeline(
            inquiry=shipment.order.version.quote.inquiry,
            provider="carrier",
            event_id=event_id,
            classification="IGNORED_INVALID_TRANSITION",
            entity=shipment,
            target=target,
            occurred_at=occurred_at,
        )
        return "IGNORED_INVALID_TRANSITION"
    shipment.status = target
    shipment.status_rank = rank
    shipment.occurred_at = occurred_at
    history = list(shipment.history)
    history.append({"status": target, "occurred_at": occurred_at.isoformat(), "event_id": event_id})
    shipment.history = history
    if target == "DELIVERED":
        shipment.delivered_at = occurred_at
    shipment.save()
    version = shipment.order.version
    timeline(
        inquiry=version.quote.inquiry,
        event_type="SHIPMENT_STATUS",
        title=f"物流状态：{target}",
        status=target,
        entity=shipment,
        external_id=shipment.external_id,
        dedupe_key=f"webhook:carrier:{event_id}",
    )
    ensure_crm(version, target, occurred_at=occurred_at)
    return "APPLIED"


@transaction.atomic
def _apply_crm(organization, payload, event_id, occurred_at):
    mapping = ExternalEntityMapping.objects.select_for_update().get(
        organization=organization,
        provider="mock_crm",
        external_id=payload["external_id"],
    )
    if mapping.entity_type != "DEAL":
        raise ValidationError("CRM 状态事件只能更新商机，不能把联系人当作交易阶段。")
    target = str(payload.get("status", "")).upper()
    classification = crm_transition_classification(mapping, target, occurred_at)
    inquiry = Quote.objects.select_related("inquiry").get(id=mapping.internal_id).inquiry
    if classification != "APPLIED":
        ignored_status_timeline(
            inquiry=inquiry,
            provider="crm",
            event_id=event_id,
            classification=classification,
            entity=mapping,
            target=target,
            occurred_at=occurred_at,
        )
        return classification
    mapping.sync_status = target
    mapping.last_synced_at = timezone.now()
    mapping.status_occurred_at = occurred_at
    mapping.save()
    timeline(
        inquiry=inquiry,
        event_type="CRM_SYNCED",
        title=f"CRM webhook 已同步到 {target}",
        status=target,
        entity=mapping,
        external_id=mapping.external_id,
        details={"classification": "APPLIED", "source_occurred_at": occurred_at},
        dedupe_key=f"webhook:crm:{event_id}",
    )
    return "APPLIED"
