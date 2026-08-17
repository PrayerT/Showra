from __future__ import annotations

from market_research.b2b_directory_search_parse import (
    B2bSearchCandidate,
    parse_b2b_gongchang_search_results,
)

_SEARCH_HTML = """
<html><body>
<div class="search-list">
  <div class="item">
    <a href="https://qiye.gongchang.com/jinanyy/" target="_blank">济南元懿液压设备有限公司</a>
    <a href="https://chanpin.gongchang.com/show/900576052/">齿轮泵 CBK系列</a>
  </div>
  <div class="item">
    <a href="https://qiye.gongchang.com/powder-metallurgy/">苏州示例粉末冶金有限公司</a>
    <a href="https://chanpin.gongchang.com/show/900576053/">粉末冶金齿轮</a>
  </div>
  <div class="item">
    <a href="https://qiye.gongchang.com/yy/">上海航欧机电设备有限公司</a>
  </div>
</div>
</body></html>
"""


def test_parse_extracts_and_deduplicates_downstream_candidates():
    candidates = parse_b2b_gongchang_search_results(_SEARCH_HTML)

    assert candidates == (
        B2bSearchCandidate("济南元懿液压设备有限公司", "https://qiye.gongchang.com/jinanyy/"),
        B2bSearchCandidate("上海航欧机电设备有限公司", "https://qiye.gongchang.com/yy/"),
    )


def test_parse_filters_powder_metallurgy_peers():
    candidates = parse_b2b_gongchang_search_results(_SEARCH_HTML)
    names = {candidate.company_name for candidate in candidates}

    assert "苏州示例粉末冶金有限公司" not in names
    assert "济南元懿液压设备有限公司" in names


def test_parse_ignores_product_page_links():
    candidates = parse_b2b_gongchang_search_results(_SEARCH_HTML)
    urls = {candidate.profile_url for candidate in candidates}

    assert all("chanpin.gongchang.com/show" not in url for url in urls)
    assert all("qiye.gongchang.com" in url for url in urls)


def test_parse_accepts_made_in_china_profiles():
    html = '<a href="https://cn.made-in-china.com/showroom/xiamen-qianqiu/">厦门乾球自动化科技有限公司</a>'
    candidates = parse_b2b_gongchang_search_results(html)

    assert candidates == (
        B2bSearchCandidate(
            "厦门乾球自动化科技有限公司",
            "https://cn.made-in-china.com/showroom/xiamen-qianqiu/",
        ),
    )


def test_parse_handles_real_gongchang_anchor_structure():
    # 真实世界工厂网搜索页：target 在 href 前、anchor 文本含换行与 vip <span>、
    # 同一公司多个商铺（按公司名去重，保留第一个 profile_url）。
    html = (
        '<a target="_blank" href="https://qiye.gongchang.com/jinanyy/">\n'
        "                                    济南元懿液压设备有限公司</a>\n"
        '<a target="_blank" href="https://qiye.gongchang.com/shhangou319/">\n'
        '                                    <span class="vip vip1"></span>\n'
        "                        上海航欧机电设备有限公司</a>\n"
        '<a target="_blank" href="https://qiye.gongchang.com/shho/">\n'
        '                                    <span class="vip vip1"></span>\n'
        "                        上海航欧机电设备有限公司</a>"
    )
    candidates = parse_b2b_gongchang_search_results(html)

    assert candidates == (
        B2bSearchCandidate("济南元懿液压设备有限公司", "https://qiye.gongchang.com/jinanyy/"),
        B2bSearchCandidate("上海航欧机电设备有限公司", "https://qiye.gongchang.com/shhangou319/"),
    )
