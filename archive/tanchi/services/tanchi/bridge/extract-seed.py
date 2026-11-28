#!/usr/bin/env python3
"""Showra Catalog → tanchi 桥接：读取一个真实产品图册，生成 tanchi 的 seed JSON。

注意（领域边界）：本 Demo 为最快路径，只读地读取本地 Catalog 的 dev 数据库
（services/api/db.sqlite3）作为图册来源；这是**开发期快捷路径**。生产桥接必须
改为走版本化 HTTP API（`/api/v1/catalog/product-snapshots` 契约 + 服务签名），
不得直连 Catalog 数据表（见 Showra 根 AGENTS.md 业务域边界）。
"""
import json
import sqlite3
from pathlib import Path

_TANCHI_ROOT = Path(__file__).resolve().parent.parent  # services/tanchi
DB = str(_TANCHI_ROOT.parent / "api" / "db.sqlite3")  # services/api/db.sqlite3
OUT = str(_TANCHI_ROOT / "showra-seed.json")

ORG_ID = "f8d6181fcc13469fa75cad5406bb2d0a"  # SINTERA 精密烧结件有限公司
PRODUCT_ID = "d7f8894fdac94366b054ea87955fbb4c"  # 粉末冶金内外转子组件 (ACTIVE)
SHOWROOM_ORIGIN = "https://showra.yisuitec.com"


def j(x):
    try:
        return json.loads(x)
    except (TypeError, ValueError):
        return x


def main():
    db = sqlite3.connect(DB)
    db.row_factory = sqlite3.Row
    c = db.cursor()

    org = c.execute(
        "select name, brand_name, description from accounts_organization where id=?",
        (ORG_ID,),
    ).fetchone()
    p = c.execute("select * from products_product where id=?", (PRODUCT_ID,)).fetchone()

    name = j(p["name"]).get("value", "")
    model = j(p["model_number"]).get("value", "")
    selling_points = [s for s in j(p["selling_points"]) if isinstance(s, str)]
    description = j(p["description"]).get("value", "")

    # 参数（只保留有值的属性）
    params = []
    for a in c.execute(
        "select display_name, value, unit from products_productattribute "
        "where product_id=? order by display_name",
        (PRODUCT_ID,),
    ).fetchall():
        v = j(a["value"]) if a["value"] else None
        if v in (None, "", [], {}):
            continue
        label = a["display_name"]
        if a["unit"]:
            label = f"{a['display_name']} ({a['unit']})"
        params.append({"key": a["display_name"], "value": f"{v} {a['unit'] or ''}".strip()})

    # 应用场景（来自 PUBLISHED promotion profile 的 APPLICATION claim）
    applications = []
    for pr in c.execute(
        "select id from products_productpromotionprofile "
        "where product_id=? and status='PUBLISHED' order by version",
        (PRODUCT_ID,),
    ).fetchall():
        for cl in c.execute(
            "select claim_type, draft_text, confirmed_text, status from products_outboundclaim "
            "where profile_id=? order by ordinal",
            (pr["id"],),
        ).fetchall():
            txt = cl["confirmed_text"] or cl["draft_text"] or ""
            if txt.strip():
                applications.append(txt.strip())

    # 公开图片（PUBLIC 资产 → 公开访问 URL）
    images = []
    for a in c.execute(
        "select id from assets_asset where product_id=? and public_visibility='PUBLIC' "
        "order by created_at",
        (PRODUCT_ID,),
    ).fetchall():
        images.append(f"https://showra-api.yisuitec.com/api/v1/public/assets/{a['id']}/content")

    # 定制落地页（share link token → showroom /s/<token>）
    landing_page = ""
    for l in c.execute(
        "select token, page_id, label, source from pages_sharelink "
        "where organization_id=? and is_active=1 order by created_at",
        (ORG_ID,),
    ).fetchall():
        # 优先单产品「内外转子组件」落地页；否则取产品图册落地页
        if "内外转子" in (l["label"] or "") or "液压泵" in (l["label"] or ""):
            landing_page = f"{SHOWROOM_ORIGIN}/s/{l['token']}"
            break
    if not landing_page:
        # 回退：扬州海昌专属产品图册（协同制造图册，DIRECT 来源）
        for l in c.execute(
            "select token, source from pages_sharelink "
            "where organization_id=? and is_active=1 and source='DIRECT' order by created_at",
            (ORG_ID,),
        ).fetchall():
            landing_page = f"{SHOWROOM_ORIGIN}/s/{l['token']}"
            break

    seed = {
        "organization": {
            "company_name": "SINTERA PM",
            "full_name": org["name"],
            "website": SHOWROOM_ORIGIN,
            "company_profile": org["description"],
        },
        "product": {
            "name": name,
            "model_number": model,
            "selling_points": selling_points,
            "description": description,
            "application_scenarios": applications,
            "parameters": params,
            "images": images,
            "product_page_url": landing_page,
        },
        "market": {
            "name": "江苏液压泵/机油泵主机厂",
            "country": "CN",
            "outreach_language": "zh",
            "leads_per_day": 10,
        },
        "icp": {
            "name": "江苏液压泵与机油泵制造商",
            "archetype": "泵类主机厂/采购方",
            "description": "江苏及国内生产润滑油泵、机油泵、液压泵，采购粉末冶金内外转子组件的企业",
            "perceived_value": "内外转子配对开发、近净成形复杂型线、按图定制",
            "angle": "从泵体工况出发谈转子适配",
            "golden_rule": "只谈可工程确认的型线/材料/耐磨参数，不承诺未验证边界",
        },
    }

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(seed, f, ensure_ascii=False, indent=2)
    print(json.dumps(seed, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
