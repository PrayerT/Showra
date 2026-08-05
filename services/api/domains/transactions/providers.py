import hashlib
from decimal import Decimal
from functools import partial
from html import escape
from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle


class LocalQuoteDocumentProvider:
    """Deterministic local document provider; it performs no external network call."""

    @staticmethod
    def generate(version):
        if version.pdf_content and version.pdf_hash:
            frozen = bytes(version.pdf_content)
            if LocalQuoteDocumentProvider.verify(frozen, version.pdf_hash):
                return frozen
        pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
        buffer = BytesIO()
        document = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            leftMargin=14 * mm,
            rightMargin=14 * mm,
            topMargin=14 * mm,
            bottomMargin=14 * mm,
            title=f"Showra 报价单 {version.quote.number} V{version.version}",
            author="Showra LocalQuoteDocumentProvider",
            pageCompression=0,
        )
        styles = getSampleStyleSheet()
        body = ParagraphStyle(
            "QuoteBody",
            parent=styles["BodyText"],
            fontName="STSong-Light",
            fontSize=9,
            leading=13,
        )
        title = ParagraphStyle(
            "QuoteTitle",
            parent=body,
            fontSize=18,
            leading=24,
            alignment=TA_CENTER,
            spaceAfter=8 * mm,
        )
        small = ParagraphStyle("QuoteSmall", parent=body, fontSize=7, leading=10)

        def text(value, style=body):
            return Paragraph(escape(str(value or "—")), style)

        story = [text("Showra 正式报价单", title)]
        metadata = [
            [
                text("报价编号"),
                text(version.quote.number),
                text("版本"),
                text(f"V{version.version}"),
            ],
            [
                text("客户"),
                text(version.quote.inquiry.contact.company or version.quote.inquiry.contact.name),
                text("币种"),
                text(version.currency),
            ],
            [
                text("有效期至"),
                text(version.valid_until.isoformat() if version.valid_until else "—"),
                text("贸易条款"),
                text(version.trade_terms),
            ],
        ]
        meta_table = Table(metadata, colWidths=[24 * mm, 60 * mm, 24 * mm, 60 * mm])
        meta_table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                    ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#F1F5F9")),
                    ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#F1F5F9")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.extend([meta_table, Spacer(1, 7 * mm)])
        rows = [
            [
                text("产品/SKU"),
                text("数量"),
                text("单价"),
                text("MOQ"),
                text("交期(天)"),
                text("小计"),
            ]
        ]
        for line in version.lines.all().order_by("created_at"):
            rows.append(
                [
                    text(f"{line.product_name}\n{line.model_number} / {line.sku}"),
                    text(line.quantity),
                    text(line.unit_price),
                    text(line.moq),
                    text(line.lead_time_days),
                    text((line.quantity * line.unit_price).quantize(Decimal("0.01"))),
                ]
            )
        line_table = Table(
            rows,
            repeatRows=1,
            colWidths=[64 * mm, 22 * mm, 26 * mm, 18 * mm, 22 * mm, 28 * mm],
        )
        line_table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0F766E")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        story.extend([line_table, Spacer(1, 6 * mm)])
        totals = [
            [text("产品金额"), text(f"{version.currency} {version.subtotal}")],
            [text("税费"), text(f"{version.currency} {version.tax_amount}")],
            [text("运费"), text(f"{version.currency} {version.shipping_amount}")],
            [text("报价总额"), text(f"{version.currency} {version.total_amount}")],
            [text("定金比例"), text(f"{version.deposit_percent}%")],
        ]
        totals_table = Table(totals, colWidths=[35 * mm, 55 * mm], hAlign="RIGHT")
        totals_table.setStyle(
            TableStyle(
                [
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#CBD5E1")),
                    ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#CCFBF1")),
                    ("LEFTPADDING", (0, 0), (-1, -1), 5),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]
            )
        )
        story.extend(
            [
                totals_table,
                Spacer(1, 6 * mm),
                text(f"付款条款：{version.payment_terms}"),
                text(f"备注：{version.notes}"),
                Spacer(1, 4 * mm),
                text(f"报价快照校验 SHA-256：{version.snapshot_hash}", small),
                text(
                    "此文件由 Showra 本地确定性文档服务生成；外部合同效力以电子签服务为准。", small
                ),
            ]
        )

        def add_page_number(canvas, doc):
            canvas.saveState()
            canvas.setFont("STSong-Light", 8)
            canvas.drawRightString(A4[0] - 14 * mm, 8 * mm, f"第 {doc.page} 页")
            canvas.restoreState()

        document.build(
            story,
            onFirstPage=add_page_number,
            onLaterPages=add_page_number,
            canvasmaker=partial(Canvas, invariant=1),
        )
        return buffer.getvalue()

    @staticmethod
    def verify(content, expected_hash):
        return content.startswith(b"%PDF-") and hashlib.sha256(content).hexdigest() == expected_hash


class ProviderUnavailable(RuntimeError):
    pass


class _MockProvider:
    prefix = "mock"

    @classmethod
    def ensure_available(cls, config):
        if not config or not config.enabled:
            raise ProviderUnavailable("该外部服务未启用。")
        if config.environment != "SANDBOX":
            raise ProviderUnavailable("当前仅实现 Sandbox，不能作为生产服务使用。")
        if config.failure_mode:
            raise ProviderUnavailable("Sandbox Provider 当前模拟停机，可恢复后重试。")

    @classmethod
    def external_id(cls, value):
        digest = hashlib.sha256(f"{cls.prefix}:{value}".encode()).hexdigest()[:20]
        return f"{cls.prefix.upper()}-{digest}"


class MockESignProvider(_MockProvider):
    prefix = "env"

    @classmethod
    def create_envelope(cls, config, version):
        cls.ensure_available(config)
        return cls.external_id(version.id)


class MockPaymentProvider(_MockProvider):
    prefix = "pay"

    @classmethod
    def create_checkout(cls, config, version, attempt_number):
        cls.ensure_available(config)
        return cls.external_id(f"{version.id}:{attempt_number}")


class MockOrderProvider(_MockProvider):
    prefix = "ord"

    @classmethod
    def create_order(cls, config, version):
        cls.ensure_available(config)
        return cls.external_id(version.id)


class MockCarrierProvider(_MockProvider):
    prefix = "shp"

    @classmethod
    def create_shipment(cls, config, order):
        cls.ensure_available(config)
        external_id = cls.external_id(order.id)
        return external_id, f"TRACK-{external_id[-12:]}"


class MockCrmProvider(_MockProvider):
    prefix = "crm"

    @classmethod
    def upsert_contact_and_deal(cls, config, quote):
        cls.ensure_available(config)
        return {
            "contact": cls.external_id(f"contact:{quote.inquiry.contact_id}"),
            "deal": cls.external_id(f"deal:{quote.id}"),
        }
