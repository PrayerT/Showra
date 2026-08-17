from __future__ import annotations

from market_research.b2b_directory_parse import (
    parse_b2b_directory_page,
    redact_personal_contact,
)

# 真实世界工厂网「济南元懿液压」商铺页正文（保留换行，含个人联系方式）
_SAMPLE = (
    "济南元懿液压设备有限公司 实名认证 企业认证 工商信息 0151-54196819\n"
    "主营产品： 液压维修,液压泵,液压马达,液压配件\n"
    "公司地址： 北徐花园18号楼\n"
    "联系方式 电话： 0151-54196819 传真： 0156-28769571 手机： 15169082723 "
    "QQ： 2412127800 邮箱： a@qq.com"
)

# 2026-08 真实详情页：字段为「主　营：」「地　址：」（NBSP 分隔），联系方式在正文末。
_REAL_PROFILE = (
    "主\u00a0\u00a0\u00a0\u00a0\u00a0营：\n"
    "液压维修,液压泵,液压马达,液压配件\n"
    "地\u00a0\u00a0\u00a0\u00a0\u00a0址：\n"
    "北徐花园18号楼\n"
    "济南元懿液压设备有限公司 \u00a0\u00a0手机：15169082723 \u00a0\u00a0电话：0151-54196819"
    " \u00a0\u00a0地址：北徐花园18号楼"
)


def test_redact_personal_contact_removes_and_counts() -> None:
    redacted, removed = redact_personal_contact(_SAMPLE)
    assert "15169082723" not in redacted
    assert "2412127800" not in redacted
    assert "a@qq.com" not in redacted
    assert removed == 3  # 手机 + QQ + 邮箱


def test_parse_extracts_industry_tags() -> None:
    parsed = parse_b2b_directory_page(_SAMPLE, company_name="济南元懿液压设备有限公司")
    assert parsed.industry_tags == ("液压维修", "液压泵", "液压马达", "液压配件")


def test_parse_extracts_corporate_channels_and_not_personal() -> None:
    parsed = parse_b2b_directory_page(_SAMPLE, company_name="济南元懿液压设备有限公司")
    kinds = [c["kind"] for c in parsed.public_contact]
    values = [c["value"] for c in parsed.public_contact]
    assert "LANDLINE" in kinds
    assert "ADDRESS" in kinds
    assert "0151-54196819" in values
    assert "北徐花园18号楼" in values
    # 个人手机/QQ/邮箱绝不进入 public_contact
    assert all("15169082723" not in v for v in values)
    assert all("2412127800" not in v for v in values)
    assert parsed.removed_contact_count == 3


def test_parse_handles_real_profile_field_names() -> None:
    parsed = parse_b2b_directory_page(_REAL_PROFILE, company_name="济南元懿液压设备有限公司")

    assert parsed.industry_tags == ("液压维修", "液压泵", "液压马达", "液压配件")
    kinds = [c["kind"] for c in parsed.public_contact]
    values = [c["value"] for c in parsed.public_contact]
    assert "LANDLINE" in kinds
    assert "ADDRESS" in kinds
    assert "0151-54196819" in values
    assert "北徐花园18号楼" in values
    # 手机被脱敏，座机/地址保留
    assert all("15169082723" not in v for v in values)
    assert parsed.removed_contact_count == 1


def test_parse_deduplicates_repeated_landline() -> None:
    text = "电话：0151-54196819 电话：0151-54196819 电话：0151-54196819 地址：北徐花园18号楼"
    parsed = parse_b2b_directory_page(text, company_name="济南元懿液压设备有限公司")

    landlines = [c for c in parsed.public_contact if c["kind"] == "LANDLINE"]
    assert len(landlines) == 1
    assert landlines[0]["value"] == "0151-54196819"
