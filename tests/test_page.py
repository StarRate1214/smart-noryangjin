"""생성된 대시보드를 실제 브라우저로 여는 스모크 테스트.

외부 네트워크 없이 돌도록 cdn.plot.ly 요청은 plotly 파이썬 패키지에 든 plotly.js 로 돌려준다.
"""
import base64
import datetime
import functools
import http.server
import json
import os
import re
import threading
from pathlib import Path

import pytest

import alerts
import pipeline
import shops
from tests.conftest import ROOT

pytestmark = pytest.mark.browser
playwright_api = pytest.importorskip("playwright.sync_api")
plotly = pytest.importorskip("plotly")

PLOTLY_JS = Path(plotly.__file__).parent / "package_data" / "plotly.min.js"
ARTIFACTS = ROOT / "test-artifacts"


def template_plotly_version():
    html = pipeline.TEMPLATE_FILE.read_text(encoding="utf-8")
    return re.search(r"cdn\.plot\.ly/plotly-([\d.]+)\.min\.js", html).group(1)


def test_bundled_plotly_matches_template():
    head = PLOTLY_JS.read_text(encoding="utf-8")[:200]
    assert f"plotly.js v{template_plotly_version()}" in head, (
        "requirements-dev.txt 의 plotly 가 템플릿의 plotly.js 버전과 다릅니다"
    )


@pytest.fixture(scope="module")
def browser():
    with playwright_api.sync_playwright() as p:
        # 로컬에서 Playwright 가 받은 브라우저가 없으면 CHROMIUM_PATH 로 실행 파일을 지정할 수 있다
        b = p.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None)
        yield b
        b.close()


def build_rows(kind):
    return pipeline.sample_rows() if kind == "sample" else pipeline.live_rows()


@functools.lru_cache(maxsize=None)
def build_season(kind):
    """제철 추천은 원본 전체를 읽어 느리므로 한 번만 만든다."""
    if kind == "sample":
        return pipeline.sample_season()
    return pipeline.season_stats(pipeline.summarize(pipeline.all_rows()))


@functools.lru_cache(maxsize=None)
def build_weekday(kind):
    if kind == "sample":
        return pipeline.sample_weekday()
    return pipeline.weekday_stats(pipeline.summarize(pipeline.all_rows()))


def build_reference(kind, rows):
    if kind == "sample":
        return pipeline.sample_reference(rows)
    latest = datetime.date.fromisoformat(max(r[0] for r in rows))
    return pipeline.summarize(pipeline.reference_rows(latest))


SHOP_BOARD = """국내산
광어 (완도) kg 3.8만원 (3.5-4.5kg)(반/반)
방어 (축양) kg 2.3 만원 (8.0-10.0kg)(반/반)
일본산
방 어(1번) kg 3.8만원 (6.8-7.8kg)(반/반)
돌가자미 kg 1.8 만원 (1.0-1.5kg)
"""
SHOP_BOARD_2 = """일산방어(5.7~6.3k)업다운ㅡ36000  6마리있음
일산방어(4~4.5k)업다운ㅡ34000. 완판
"""


def shop_prices(date):
    """가게 시세 탭용 prices.json: 두 가게가 마지막 거래일에 올린 시세표."""
    rows = []
    for shop, text in (("가게가", SHOP_BOARD), ("가게나", SHOP_BOARD_2)):
        items, _, _ = shops.parse_message(text)
        rows += [{"date": date, "ts": f"{date}T09:00:00+09:00", "shop": shop, **i} for i in items]
    notices = [{"date": date, "ts": f"{date}T09:00:00+09:00", "shop": "가게가", "notes": ["작업비는 마리당"]}]
    received = {"가게가": f"{date}T09:00:00+09:00", "가게나": f"{date}T11:30:00+09:00"}
    return {"updated": date, "received": received, "items": rows, "notices": notices, "unparsed": []}


@pytest.fixture(params=["sample", "real"])
def site(request, tmp_path, frozen_today):
    rows = build_rows(request.param)
    # 알림 설정은 저장소의 실제 alerts.json 대신 기본 설정으로 연다(테스트가 사용자 규칙에 흔들리지 않게)
    alert_info = {"config": json.loads(json.dumps(alerts.DEFAULT_CONFIG)), "fired": [], "date": None, "error": "",
                  "watch": [[alerts.watch_id(s, k), s, k] for s, k in alerts.WATCH_LIST]}
    year_ago = pipeline.year_ago_volumes(rows) if request.param == "real" else None
    html = pipeline.render_page(rows, request.param, build_reference(request.param, rows), alert_info,
                                build_season(request.param), build_weekday(request.param), year_ago)
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    history = pipeline.summarize(pipeline.all_rows() if request.param == "real" else rows)
    (tmp_path / "history.json").write_text(json.dumps(history, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "data" / "shops").mkdir(parents=True)
    (tmp_path / "data" / "shops" / "prices.json").write_text(
        json.dumps(shop_prices(max(r[0] for r in rows)), ensure_ascii=False), encoding="utf-8")
    last = max(r[0] for r in rows)
    (tmp_path / "data" / "shops" / "status.json").write_text(  # 수집폰이 매시간 공지를 확인한 시각
        json.dumps({"checked": {"가게가": f"{last}T13:05:00+09:00", "가게나": f"{last}T13:04:00+09:00"}}),
        encoding="utf-8")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(tmp_path))
    http.server.SimpleHTTPRequestHandler.log_message = lambda *a: None
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield {"url": f"http://127.0.0.1:{server.server_port}/index.html", "rows": rows, "kind": request.param}
    server.shutdown()


@pytest.fixture
def page(request, browser, site):
    context = browser.new_context(viewport={"width": 1100, "height": 900}, locale="ko-KR", timezone_id="Asia/Seoul")
    js = PLOTLY_JS.read_bytes()
    context.route("https://cdn.plot.ly/**", lambda route: route.fulfill(body=js, content_type="application/javascript"))
    pg = context.new_page()
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.on("console", lambda m: m.type == "error" and errors.append(m.text))
    pg.goto(site["url"])
    pg.wait_for_selector("#weekTable tbody tr", state="attached")
    pg.errors = errors
    yield pg
    report = getattr(request.node, "rep_call", None)
    if report is not None and report.failed:
        ARTIFACTS.mkdir(exist_ok=True)
        pg.screenshot(path=str(ARTIFACTS / f"{request.node.name}.png"), full_page=True)
    context.close()
    assert not errors, f"브라우저 오류: {errors}"


def number(text):
    return float(text.replace(",", "").replace("−", "-").replace("+", "") or 0)


def expected_week_totals(rows):
    """페이지 스크립트와 같은 방식으로 마지막 주(월~토)의 열 합계를 계산한다."""
    every = [dict(zip(pipeline.ROW_FIELDS, r)) for r in rows]
    live = [r for r in every if r["state"] == "활"]
    # 영업일은 상태와 관계없이 거래가 있었던 날이다
    every_days = sorted({r["date"] for r in every})
    def monday(d):
        day = datetime.date.fromisoformat(d)
        return day - datetime.timedelta(days=day.weekday())

    days = [d for d in every_days if monday(d) == monday(every_days[-1])]
    wanted = {(official, kind) for _, official, kind in pipeline.TABLE_ROWS}
    kinds_by_species = {}
    for s, k in wanted:
        kinds_by_species.setdefault(s, set()).add(k)
    totals = []
    for d in days:
        total = 0.0
        for r in live:
            if r["date"] != d or r["species"] not in kinds_by_species:
                continue
            kinds = kinds_by_species[r["species"]]
            # 구분 없는 행("")은 모든 구분을 더하고, 구분 행은 해당 구분만 더한다
            counted = ("" in kinds) + (r["kind"] in kinds and r["kind"] != "")
            total += r["qty"] * r["weight"] * counted
        totals.append(total)
    return totals


def test_weekly_table(page, site):
    rows = page.locator("#weekTable tbody tr")
    assert rows.count() == len(pipeline.TABLE_ROWS)
    names = page.locator("#weekTable tbody td:first-child").all_inner_texts()
    assert any(n.startswith("광어(넙치)") for n in names) and any(n.startswith("우럭(조피볼락)") for n in names)
    cells = page.locator("#weekTable tbody td:not(:first-child)").all_inner_texts()
    assert any(number(c) > 0 for c in cells if re.fullmatch(r"[\d,]+", c)), "주간 표가 모두 0 입니다"
    foot = page.locator("#weekTable tfoot td").all_inner_texts()
    expected = expected_week_totals(site["rows"])
    shown = [number(t) for t in foot[1 : 1 + len(expected)]]
    assert shown == pytest.approx(expected, abs=1.0)


def test_row_click_opens_species_chart(page, site):
    page.click("#tab-week")  # 처음 열면 오늘 추천 탭이 보인다
    official = "줄돔" if site["kind"] == "real" else "넙치"
    row = page.locator(f'#weekTable tbody tr[data-species="{official}"]').first
    row.click()
    assert page.locator("#tab-price").get_attribute("aria-selected") == "true"
    if site["kind"] == "real":
        # 공식 표기(줄돔)로 선택되고, 화면에는 흔히 쓰는 이름(돌돔)이 함께 보여야 한다
        assert page.locator('#species .chip[aria-pressed="true"]').get_attribute("data-species") == "줄돔"
        assert "줄돔(돌돔)" in page.inner_text("#chartTitle")


def test_favorite_moves_species_first_after_reload(page):
    page.click("#tab-price")
    last = page.locator("#species .chip.species").last
    name = last.get_attribute("data-species")
    last.locator(".star").click()
    page.reload()
    page.wait_for_selector("#weekTable tbody tr", state="attached")
    page.click("#tab-price")
    first = page.locator("#species .chip.species").first
    assert "★" in first.inner_text() and first.get_attribute("data-species") == name


def test_origin_filter_updates_title(page):
    page.click("#tab-price")
    chip = page.locator("#origins .chip").nth(1)
    origin = chip.inner_text().split("\n")[0].strip()
    chip.click()
    assert origin in page.inner_text("#chartTitle")
    assert page.locator("#plot .main-svg").count() > 0


# 휴대폰(390), 갤럭시 Z 폴드7 접은 화면(412)과 펼친 화면(1968x2184 화소: 배율 2.625면 750x832, 2면 984x1092)
@pytest.mark.parametrize("width,height", [(390, 844), (412, 960), (750, 832), (984, 1092)])
def test_no_horizontal_scroll_on_phone(page, width, height):
    page.set_viewport_size({"width": width, "height": height})
    for tab in ("#tab-week", "#tab-today", "#tab-price", "#tab-shops", "#tab-season", "#tab-calc", "#tab-alert"):
        page.click(tab)
        if tab == "#tab-shops":
            page.wait_for_selector("#shopList .shop-group")
        assert page.evaluate("document.documentElement.scrollWidth") <= width


def trace_field(page, field):
    """차트의 각 트레이스 이름(상한선은 이름이 없어 '상한')별로 field 값을 돌려준다."""
    script = "f => Object.fromEntries(document.getElementById('plot').data.map(t => [t.name || '상한', t[f]]))"
    return page.evaluate(script, field)


def trace_visibility(page):
    return trace_field(page, "visible")


def test_chart_draws_high_avg_low_and_band(page):
    page.click("#tab-price")
    names = [n for n in trace_visibility(page)]
    for expected in ("고가", "평균가", "저가", "경락량"):
        assert expected in names
    assert any(n.startswith("가성비 구간") for n in names)
    ys = trace_field(page, "y")
    for high, avg, low in zip(ys["고가"], ys["평균가"], ys["저가"]):
        if None not in (high, avg, low):
            assert low <= avg <= high


def test_series_checkboxes_hide_traces_and_persist(page):
    page.click("#tab-price")
    page.uncheck('#series input[data-series="low"]')
    page.uncheck('#series input[data-series="volume"]')
    shown = trace_visibility(page)
    assert shown["저가"] is False and shown["경락량"] is False
    assert shown["고가"] is True and shown["평균가"] is True
    page.reload()
    page.wait_for_selector("#weekTable tbody tr", state="attached")
    page.click("#tab-price")
    assert not page.is_checked('#series input[data-series="low"]')
    assert trace_visibility(page)["저가"] is False


def test_origin_chip_cycles_include_exclude_clear(page):
    page.click("#tab-price")
    chip = page.locator("#origins .chip").nth(1)
    origin = chip.inner_text().split("\n")[0].strip()
    target = page.locator("#origins .chip", has_text=origin).first

    target.click()  # 포함
    assert target.get_attribute("data-state") == "in"
    assert page.locator("#origins .chip").first.get_attribute("aria-pressed") == "false"

    target.click()  # 제외
    target = page.locator("#origins .chip", has_text=origin).first
    assert target.get_attribute("data-state") == "out"
    assert f"({origin} 제외)" in page.inner_text("#chartTitle")
    # 제외만 있으면 '전체'는 여전히 선택된 상태다
    assert page.locator("#origins .chip").first.get_attribute("aria-pressed") == "true"

    target.click()  # 해제
    target = page.locator("#origins .chip", has_text=origin).first
    assert target.get_attribute("data-state") is None
    assert "제외" not in page.inner_text("#chartTitle")


def test_excluded_origin_is_left_out_of_chart(page):
    page.click("#tab-price")
    page.locator("#ranges .chip", has_text="30일").click()
    before = sum(v or 0 for v in trace_field(page, "y")["경락량"])
    page.locator("#origins .chip").nth(1).click()
    page.locator("#origins .chip").nth(1).click()
    after = sum(v or 0 for v in trace_field(page, "y")["경락량"])
    assert after < before


def test_species_search_filters_chips_and_enter_selects(page, site):
    page.click("#tab-price")
    query = "킹크랩" if site["kind"] == "real" else "방어"
    expected = "왕게" if site["kind"] == "real" else "방어"
    page.fill("#speciesSearch", query)
    chips = page.locator("#species .chip.species")
    assert chips.count() >= 1
    assert expected in [chips.nth(i).get_attribute("data-species") for i in range(chips.count())]
    page.press("#speciesSearch", "Enter")
    assert page.locator('#species .chip[aria-pressed="true"]').get_attribute("data-species") == expected
    page.fill("#speciesSearch", "없는어종명")
    assert page.locator("#species .chip.species").count() == 0
    assert "맞는 어종이 없습니다" in page.inner_text("#species")


def test_more_button_reveals_all_species(page, site):
    page.click("#tab-price")
    payload_species = page.evaluate("DATA.species.length")
    more = page.locator("#species .chip.more")
    if payload_species <= 21:
        assert more.count() == 0
        return
    before = page.locator("#species .chip.species").count()
    more.click()
    assert page.locator("#species .chip.species").count() == payload_species > before


def test_price_lines_use_stock_colors(page):
    page.click("#tab-price")
    colors = page.evaluate(
        "Object.fromEntries(document.getElementById('plot').data.map(t => [t.name || '상한', t.line && t.line.color]))"
    )
    assert colors["고가"] == "#E03131"
    assert colors["저가"] == "#1C7ED6"
    assert colors["평균가"] == "#F08C00"


def hover_items(page):
    drag = page.locator("#plot .nsewdrag").first
    drag.scroll_into_view_if_needed()  # 필터가 길면 차트가 화면 아래에 있다
    box = drag.bounding_box()
    page.mouse.move(box["x"] + box["width"] * 0.5, box["y"] + box["height"] * 0.5)
    page.wait_for_selector("#plot .hoverlayer .legend text", state="attached")
    return page.evaluate(
        "Array.from(document.querySelectorAll('#plot .hoverlayer .legend text')).map(t => t.textContent)"
    )


def assert_order(items, labels):
    order = [next(i for i, item in enumerate(items) if item.startswith(label)) for label in labels]
    assert order == sorted(order), f"호버 순서가 다릅니다: {items}"


def test_hover_lists_high_band_avg_low_in_order(page):
    page.click("#tab-price")
    page.locator("#ranges .chip", has_text="30일").click()
    assert_order(hover_items(page), ["고가", "구간 상한 80%", "구간 하한 60%", "평균가", "저가"])


def expected_zone(rows, species):
    """페이지와 같은 규칙: 평균가(수량 가중) + (고가 - 평균가) x 60~80%."""
    by_date = {}
    for r in (dict(zip(pipeline.ROW_FIELDS, r)) for r in rows):
        if r["species"] == species and r["state"] == "활" and r["pack"].lower() == "kg" and (r["high"] or 0) > 0:
            by_date.setdefault(r["date"], []).append(r)
    out = {}
    for date, group in by_date.items():
        priced = [r for r in group if (r["avg"] or 0) > 0]
        if not priced:
            continue
        weights = [r["qty"] if (r["qty"] or 0) > 0 else 1 for r in priced]
        avg = sum(r["avg"] * w for r, w in zip(priced, weights)) / sum(weights)
        high = max(r["high"] for r in group)
        avg = min(avg, high)
        out[date] = (round(avg + (high - avg) * 0.6), round(avg + (high - avg) * 0.8), avg)
    return out


def test_zone_sits_between_average_and_high(page, site):
    page.click("#tab-price")
    page.locator("#ranges .chip", has_text="30일").click()
    if site["kind"] == "real":  # 고가·저가 차이가 작아 예전 계산(고가 x 70~80%)이 저가 아래로 내려가던 어종
        page.fill("#speciesSearch", "흰다리새우")
        page.press("#speciesSearch", "Enter")
    species = page.evaluate("view.species")
    expected = expected_zone(site["rows"], species)
    ys = trace_field(page, "y")
    xs = page.evaluate("lastDays.map(d => d.date)")
    lower = dict(zip(xs, ys["가성비 구간 (평균가~고가 60~80%)"]))
    upper = dict(zip(xs, ys["구간 상한 80%"]))
    avg = dict(zip(xs, ys["평균가"]))
    checked = 0
    for date, (lo, hi, _) in expected.items():
        if lower.get(date) is None:
            continue
        assert abs(lower[date] - lo) <= 1 and abs(upper[date] - hi) <= 1, (date, lower[date], upper[date], lo, hi)
        assert lower[date] >= avg[date] - 1  # 구간은 평균가보다 아래로 내려가지 않는다
        checked += 1
    assert checked > 0


def test_zoom_buttons_narrow_range_and_rescale(page):
    page.click("#tab-price")
    page.locator("#ranges .chip", has_text="30일").click()
    total = page.evaluate("lastDays.length")
    assert page.is_disabled("#zoomOut") and page.is_disabled("#zoomReset")
    page.click("#zoomIn")
    xr = page.evaluate("view.xr")
    assert xr and xr[1] - xr[0] + 1 < total
    layout = page.evaluate("document.getElementById('plot').layout")
    assert layout["xaxis"]["range"] == [xr[0] - 0.5, xr[1] + 0.5]
    # 세로축은 보이는 구간의 값에 맞춰 다시 잡힌다
    lo, hi = layout["yaxis"]["range"]
    visible_high = [v for v in trace_field(page, "y")["고가"][xr[0]:xr[1] + 1] if v is not None]
    assert lo <= min(visible_high) and hi >= max(visible_high)
    page.click("#panLeft")
    assert page.evaluate("view.xr")[0] <= xr[0]
    page.click("#zoomReset")
    assert page.evaluate("view.xr") is None
    assert "/" + str(total) + "일" in page.inner_text("#zoomInfo")


def test_week_table_modes_add_and_remove_species(page):
    page.click("#tab-week")  # 처음 열면 오늘 추천 탭이 보인다
    page.select_option("#weekMode", "top30")
    rows = page.locator("#weekTable tbody tr")
    assert 0 < rows.count() <= 30
    sums = [number(t) for t in page.locator("#weekTable tbody td.sum").all_inner_texts()]
    assert sums == sorted(sums, reverse=True)  # 경락량 순서
    page.select_option("#weekMode", "base")
    base = page.locator("#weekTable tbody tr").count()
    assert base == len(pipeline.TABLE_ROWS)

    candidates = page.evaluate("DATA.species.filter(s => !DATA.table.some(r => r[1] === s))")
    if candidates:  # 샘플 데이터에는 기본 표에 없는 어종이 없다
        add_and_remove(page, candidates[0], base)

    page.fill("#weekAdd", "없는어종명")
    page.click("#weekAddBtn")
    assert "찾지 못했습니다" in page.inner_text("#weekAddMsg")


def add_and_remove(page, target, base):
    page.fill("#weekAdd", target)
    page.click("#weekAddBtn")
    assert page.locator("#weekTable tbody tr").count() == base + 1
    assert page.locator(f'#weekTable tbody tr[data-species="{target}"] .remove').count() == 1
    page.reload()
    page.wait_for_selector("#weekTable tbody tr", state="attached")
    page.click("#tab-week")
    assert page.locator(f'#weekTable tbody tr[data-species="{target}"]').count() == 1  # 새로고침 뒤에도 유지
    page.click(f'#weekTable tbody tr[data-species="{target}"] .remove')
    assert page.locator("#weekTable tbody tr").count() == base


def test_week_table_state_switch(page):
    page.click("#tab-week")  # 처음 열면 오늘 추천 탭이 보인다
    page.locator("#weekStates .chip", has_text="선어").click()
    assert "선어" in page.inner_text("#weekTitle")
    page.locator("#weekStates .chip", has_text="전체").click()
    assert page.inner_text("#weekTitle") == "노량진 전체 경락량"


def test_band_never_drops_below_low_line(page, site):
    """고가·저가 차이가 작은 어종(예: 흰다리새우)에서 구간이 저가선 아래로 내려가던 문제가 다시 생기지 않게 한다."""
    page.click("#tab-price")
    page.locator("#ranges .chip", has_text="30일").click()
    species = "흰다리새우" if site["kind"] == "real" else page.evaluate("view.species")
    page.fill("#speciesSearch", species)
    page.press("#speciesSearch", "Enter")
    assert page.evaluate("view.species") == species
    ys = trace_field(page, "y")
    lower_name = next(n for n in ys if n.startswith("가성비 구간"))
    checked = 0
    for low, lower in zip(ys["저가"], ys[lower_name]):
        if low is not None and lower is not None:
            assert lower >= low - 1, (low, lower)
            checked += 1
    assert checked > 0


def test_reference_lines_are_drawn_and_toggle(page, site):
    page.click("#tab-price")
    shown = trace_visibility(page)
    assert shown["작년 같은 주 평균가"] is True and shown["직전 3개월 평균가"] is True
    ys = trace_field(page, "y")
    m3 = {v for v in ys["직전 3개월 평균가"] if v is not None}
    assert len(m3) <= 1  # 직전 3개월 평균은 수평선이다
    if site["kind"] == "sample":
        assert m3 and any(v is not None for v in ys["작년 같은 주 평균가"])
    page.uncheck('#series input[data-series="yoy"]')
    assert trace_visibility(page)["작년 같은 주 평균가"] is False


def test_level_card_compares_with_last_year_and_recent_months(page, site):
    page.click("#tab-price")
    if site["kind"] != "sample":
        return  # 실제 원본은 작년 자료가 쌓이기 전일 수 있다
    value = page.inner_text("#levelValue")
    assert "작년" in value and "직전 3개월 대비" in value
    assert re.search(r"[+−±]\d+%", value)
    assert page.locator("#gauge").is_visible()
    assert page.locator("#gauge .now").count() == 1


def test_saved_series_gains_new_reference_lines_once(page):
    page.evaluate("""() => { localStorage.setItem('nr.series', JSON.stringify(['high', 'avg']));
                             localStorage.removeItem('nr.seriesRef'); }""")
    page.reload()
    page.wait_for_selector("#weekTable tbody tr", state="attached")
    page.click("#tab-price")
    assert page.is_checked('#series input[data-series="yoy"]') and page.is_checked('#series input[data-series="m3"]')
    assert not page.is_checked('#series input[data-series="low"]')
    page.uncheck('#series input[data-series="m3"]')
    page.reload()
    page.wait_for_selector("#weekTable tbody tr", state="attached")
    page.click("#tab-price")
    assert not page.is_checked('#series input[data-series="m3"]')  # 한 번 켠 뒤로는 사용자의 선택을 따른다


def open_alert_tab(page):
    page.evaluate("() => { localStorage.removeItem('nr.alertDraft'); localStorage.removeItem('nr.ghToken'); }")
    page.reload()
    page.wait_for_selector("#weekTable tbody tr", state="attached")
    page.click("#tab-alert")


def test_alert_rule_editor_builds_config(page, site):
    open_alert_tab(page)
    assert "저장된 설정과 같습니다" in page.inner_text("#saveState")
    page.click("#ruleAdd")
    rule = page.locator(".rule").first
    rule.locator("input[type=text]").fill("*")
    rule.locator("input[type=text]").dispatch_event("change")
    cond = rule.locator(".cond").first
    selects = cond.locator("select")
    selects.nth(0).select_option("volume")      # 항목: 입하량
    selects.nth(2).select_option("6")           # 기준: 직전 1주(6거래일) 평균
    selects.nth(3).select_option("up")          # 방향: 상승
    page.locator(".rule .cond").first.locator("select").nth(4).select_option("ratio")  # 단위: 배
    assert "입하량이 직전 6거래일 평균의 2배 이상" in page.locator(".rule .says").first.inner_text()
    config = json.loads(page.inner_text("#jsonPreview"))
    saved = config["rules"][0]
    assert saved["species"] == "*" and saved["match"] == "all"
    assert saved["conditions"] == [{"metric": "volume", "type": "change", "base_days": 6, "direction": "up",
                                    "unit": "ratio", "value": 2}]
    assert "저장하지 않은 변경" in page.inner_text("#saveState")

    # 두 번째 조건을 더하고 OR 로 묶는다
    page.locator(".rule .add-cond").first.click()
    page.locator(".rule .rule-head select").nth(1).select_option("any")
    second = page.locator(".rule .cond").nth(1)
    assert second.locator(".join").inner_text() == "또는"
    second.locator("select").nth(1).select_option("level")  # 조건 종류: 수준
    rule_json = json.loads(page.inner_text("#jsonPreview"))["rules"][0]
    assert rule_json["match"] == "any" and len(rule_json["conditions"]) == 2
    level = rule_json["conditions"][1]
    assert level["type"] == "level" and level["op"] == "above" and "base_days" not in level
    assert " 또는 " in page.locator(".rule .says").first.inner_text()
    # 임시 저장된 편집은 새로 고쳐도 남는다
    page.reload()
    page.wait_for_selector("#weekTable tbody tr", state="attached")
    page.click("#tab-alert")
    assert page.locator(".rule").count() == 1


def test_alert_editor_flags_unknown_species_and_blocks_save(page):
    open_alert_tab(page)
    page.click("#ruleAdd")
    box = page.locator(".rule input[type=text]").first
    box.fill("없는물고기")
    box.dispatch_event("change")
    assert "최근 거래된 어종이 아닙니다" in page.inner_text("#ruleErrors")
    assert page.is_disabled("#saveGitHub")


def test_alert_rules_save_to_github_with_token(page):
    calls = []

    def github(route):
        req = route.request
        calls.append((req.method, req.headers.get("authorization"), req.post_data))
        if req.method == "GET":
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"sha": "abc"}))
        else:
            route.fulfill(status=200, content_type="application/json", body="{}")

    page.context.route("https://api.github.com/**", github)
    open_alert_tab(page)
    page.click("#ruleAdd")
    page.fill("#ghToken", "tok")
    page.click("#saveGitHub")
    page.wait_for_function("document.getElementById('saveState').textContent.includes('저장했습니다')")
    method, auth, body = calls[-1]
    assert method == "PUT" and auth == "Bearer tok"
    payload = json.loads(body)
    assert payload["sha"] == "abc" and payload["branch"] == "main"
    saved = json.loads(base64.b64decode(payload["content"]).decode("utf-8"))
    assert len(saved["rules"]) == 1
    assert saved["auto"]["mode"] == "both" and saved["auto"]["price"]["direction"] == "down"
    assert page.is_disabled("#saveGitHub")  # 저장한 뒤에는 바뀐 것이 없다


def test_season_tab_lists_monthly_picks_and_opens_chart(page, site):
    page.click("#tab-season")
    assert page.is_visible("#view-season")
    month = datetime.date.today().month
    assert page.inner_text("#seasonTitle").startswith(f"{month}월 제철 추천")
    season = build_season(site["kind"])
    # 추천이 있는 달을 고르고 활어 목록과 달력이 계산 결과와 같은지 본다
    pick_month = next(int(m) for m, v in season["picks"]["활"].items() if v)
    page.locator("#seasonMonths .chip", has_text=f"{pick_month}월").first.click()
    expected = season["picks"]["활"][str(pick_month)]
    shown = page.locator("#seasonList li").evaluate_all("els => els.map(e => e.dataset.species)")
    assert shown == expected
    assert "입하량 평소의" in page.inner_text("#seasonList li >> nth=0")
    calendar = page.locator("#seasonCalendar tbody tr").evaluate_all("els => els.map(e => e.dataset.species)")
    assert set(expected) <= set(calendar)
    # 선택한 달은 저장되어 다시 열어도 유지된다
    page.reload()
    page.click("#tab-season")
    assert page.inner_text("#seasonTitle").startswith(f"{pick_month}월")
    page.locator("#seasonList li").first.click()
    assert page.locator("#tab-price").get_attribute("aria-selected") == "true"
    assert page.evaluate("view.species") == expected[0]


def test_obok_fillet_to_calculator_sets_fee_and_half(page, site):
    # 오복상회 필렛 품목을 계산기에 넣으면 필렛 공임 3,500원/kg 과 반 마리가 들어간다
    it = page.evaluate("""shopCalcFields({shop: '오복상회', source: 'fillet', name: '방어', species: '방어',
        price: 22000, size_min: 9.8, size_max: 9.8, detail: '축양 필렛 반마리', date: '2026-12-17'})""")
    assert it["prep"] == "obokFillet" and it["prepCost"] == 3500 and it["unit"] == "half" and it["weight"] == 9.8
    assert page.evaluate("ITEM_DEFAULT.prep") == "fillet" and page.evaluate("ITEM_DEFAULT.prepCost") == 2000


def test_calculator_needed_weight_and_cost(page, site):
    page.click("#tab-calc")
    item = lambda i, cls: f'.calc-item[data-index="{i}"] .{cls}'  # noqa: E731
    # 기본값: 4명 x 250g / 0.4 = 2.5kg 한 마리, 큰 생선이면 5kg 반 마리
    need = page.inner_text("#calcNeed")
    assert "2.50kg짜리 한 마리 또는 5.00kg짜리 반 마리를 사세요" in need
    page.fill("#calcPeople", "6")
    page.fill("#calcYield", "0.5")
    assert "3.00kg짜리 한 마리" in page.inner_text("#calcNeed")
    page.fill("#calcPeople", "1")
    assert "반 마리" not in page.inner_text("#calcNeed")  # 0.5kg x 2 = 1kg 은 큰 생선이 아니다
    page.fill("#calcPeople", "6")
    page.click(item(0, "ci-use"))
    assert page.input_value(item(0, "ci-weight")) == "3"
    page.fill(item(0, "ci-price"), "20000")
    page.select_option(item(0, "ci-prep"), "fillet")
    assert page.input_value(item(0, "ci-prepCost")) == "2000"
    cost = page.inner_text("#calcCost")
    assert "66,000원" in cost and "1인당 11,000원" in cost  # 20,000 x 3 + 2,000 x 3
    # 수율(위에서 가져온 0.5)로 나오는 회: 3kg x 0.5 = 1,500g = 6명 x 250g
    assert page.input_value(item(0, "ci-yield")) == "0.5"
    assert "1,500g" in cost and "6.0인분" in cost
    # 손질비를 고치면 '직접 입력'
    page.fill(item(0, "ci-prepCost"), "2500")
    assert page.input_value(item(0, "ci-prep")) == "custom" and "67,500원" in page.inner_text("#calcCost")
    # 반 마리: 6kg 한 마리의 반(3kg)을 산다
    page.select_option(item(0, "ci-unit"), "half")
    page.click(item(0, "ci-use"))
    assert page.input_value(item(0, "ci-weight")) == "6"
    assert "6kg 반 마리" in page.inner_text(item(0, "ci-result"))
    assert "67,500원" in page.inner_text("#calcCost")
    # 어종 추가: 두 번째 줄 1kg x 30,000원 + 필렛 2,000원(기본 손질) → 합계에 더해진다
    page.click("#calcAdd")
    assert page.locator(".calc-item").count() == 2
    page.fill(item(1, "ci-price"), "30000")
    page.fill(item(1, "ci-weight"), "1")
    cost = page.inner_text("#calcCost")
    assert "합계(2종)" in cost and "99,500원" in cost  # 67,500 + 32,000
    assert "2,000g" in cost and "8.0인분" in cost  # 새 줄은 앞 줄 수율(0.5)을 이어받는다: 1,500g + 1kg x 0.5
    # 상품권 할인은 원물에만: 원물 90,000원의 10% = 9,000원, 손질비 9,500원은 그대로
    page.select_option("#calcDiscountPreset", "10")
    assert page.input_value("#calcDiscount") == "10"
    cost = page.inner_text("#calcCost")
    assert "90,500원" in cost and "상품권 할인 9,000원(10%)" in cost and "할인 전 99,500원" in cost
    assert "상품권 할인 6,000원" in page.inner_text(item(0, "ci-result"))  # 첫 줄 원물 60,000원의 10%
    # 직접 입력: 15% → 13,500원 할인, 빠른 선택은 '직접 입력'
    page.fill("#calcDiscount", "15")
    assert page.input_value("#calcDiscountPreset") == "custom" and "86,000원" in page.inner_text("#calcCost")
    # 어종을 고르면 최근 거래일 평균 경락가가 들어간다
    species = page.evaluate("DATA.species.find((s) => latestPrice(s))")
    page.fill(item(1, "ci-species"), species)
    page.dispatch_event(item(1, "ci-species"), "change")
    assert int(page.input_value(item(1, "ci-price"))) == page.evaluate(f"latestPrice({json.dumps(species)}).price")
    assert "평균 경락가" in page.inner_text(item(1, "ci-note"))
    # 입력값은 다시 열어도 남고, 줄을 뺄 수 있다
    page.reload()
    page.click("#tab-calc")
    assert page.input_value("#calcPeople") == "6" and page.input_value(item(0, "ci-prepCost")) == "2500"
    assert page.input_value("#calcDiscount") == "15" and page.input_value("#calcDiscountPreset") == "custom"
    assert page.locator(".calc-item").count() == 2 and page.input_value(item(1, "ci-species")) == species
    page.click(item(1, "ci-remove"))
    assert page.locator(".calc-item").count() == 1 and "합계(2종)" not in page.inner_text("#calcCost")


def test_chart_dates_show_weekday(page):
    page.click("#tab-price")
    xs = page.evaluate("document.getElementById('plot').data[0].x")
    assert xs and all(re.fullmatch(r"\d{1,2}/\d{1,2}\([일월화수목금토]\)", x) for x in xs)
    last = datetime.date.fromisoformat(page.evaluate("dailySeries().slice(-1)[0].date"))
    assert xs[-1] == f"{last.month}/{last.day}({'월화수목금토일'[last.weekday()]})"


def test_weekday_panel_shows_species_and_market(page, site):
    page.click("#tab-price")
    stats = build_weekday(site["kind"])
    species = page.evaluate("view.species")
    data = page.evaluate("document.getElementById('weekdayPlot').data")
    assert data[0]["x"] == ["월", "화", "수", "목", "금", "토"]
    own = stats["items"].get(f"{species}|활")
    summary = page.inner_text("#weekdaySummary")
    if own:
        assert data[0]["y"] == own[0]
        cheapest = "월화수목금토"[own[0].index(min(own[0]))]
        assert f"{cheapest}요일이 가장 싸고" in summary
    assert data[-1]["y"] == stats["market"]["활"][0]


def test_update_button_runs_workflow_and_reports_done(page):
    calls = []
    run = {"id": 7, "status": "in_progress", "conclusion": None, "html_url": "https://github.com/run/7"}

    def github(route):
        req = route.request
        calls.append((req.method, req.url, req.headers.get("authorization"), req.post_data))
        if req.method == "POST":
            route.fulfill(status=204, body="")
        elif "/runs?" in req.url:
            created = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            route.fulfill(status=200, content_type="application/json",
                          body=json.dumps({"workflow_runs": [{**run, "created_at": created}]}))
        else:
            run.update(status="completed", conclusion="success")
            route.fulfill(status=200, content_type="application/json", body=json.dumps(run))

    page.context.route("https://api.github.com/**", github)
    page.evaluate("update.delay = { find: 10, poll: 10, deploy: 10 }")
    page.click("#refreshOpen")
    assert page.is_visible("#updateDialog")
    page.click("#updateStart")
    assert "토큰을 넣으세요" in page.inner_text("#updateState")
    page.fill("#updateToken", "tok")
    page.click("#updateStart")
    page.wait_for_function("document.getElementById('updateState').textContent.includes('완료했습니다')")
    method, url, auth, body = calls[0]
    assert method == "POST" and url.endswith("/actions/workflows/update.yml/dispatches") and auth == "Bearer tok"
    assert json.loads(body) == {"ref": "main"}
    assert page.get_attribute("#updateRunLink", "href") == "https://github.com/run/7"
    assert page.evaluate("localStorage.getItem('nr.ghToken')") == json.dumps("tok")


def test_update_button_explains_missing_permission(page):
    page.context.route("https://api.github.com/**", lambda route: route.fulfill(
        status=403, content_type="application/json", body=json.dumps({"message": "Resource not accessible"})))
    page.click("#refreshOpen")
    page.fill("#updateToken", "tok")
    page.click("#updateStart")
    page.wait_for_function("document.getElementById('updateState').textContent.includes('하지 못했습니다')")
    assert "Actions 읽기·쓰기 권한" in page.inner_text("#updateState")
    assert page.is_enabled("#updateStart")
    # 일부러 낸 403 응답은 브라우저가 콘솔 오류로 남긴다
    page.errors[:] = [e for e in page.errors if "403" not in e]


@pytest.mark.parametrize("key, title, text", [
    ("token", "GitHub 토큰 만드는 법", "Read and write"),
    ("ntfy", "휴대폰 알림(ntfy) 설정", "NTFY_TOPIC"),
    ("auto", "자동 감시는 어떻게 판단하나요", "사기 좋은 날"),
    ("rules", "알림 규칙 만드는 법", "2 배"),
])
def test_help_buttons_open_and_close_explanations(page, key, title, text):
    page.click("#tab-alert")
    page.locator(f'button.help[data-help="{key}"]').first.click()
    dialog = page.locator("#helpDialog")
    assert dialog.is_visible()
    assert page.inner_text("#helpTitle") == title and text in page.inner_text("#helpBody")
    page.click("#helpClose")
    assert not dialog.is_visible()
    page.locator(f'button.help[data-help="{key}"]').first.click()
    page.keyboard.press("Escape")
    assert not dialog.is_visible()



def test_auto_watch_options_and_presets(page):
    open_alert_tab(page)
    says = page.locator("#autoSays")
    expected = "감시 어종 29개의 활어에서, 입하량이 평소의 1.5배 이상·300kg 이상 늘고 그리고 평균가가 10% 이상 내림"
    assert expected in says.inner_text()
    page.click('#autoBox button[data-preset="few"]')
    auto = json.loads(page.inner_text("#jsonPreview"))["auto"]
    assert auto["volume"] == {"ratio": 2, "min_kg": 500, "strength": 2} and auto["price"]["pct"] == 15
    page.locator("#autoBox select").first.select_option("price")  # 감지 방식: 가격 변화만
    assert page.locator('#autoBox input[aria-label="입하량 배수"]').count() == 0
    price = page.locator('#autoBox input[aria-label="가격 변동률"]')
    price.fill("25")
    price.dispatch_event("change")
    auto = json.loads(page.inner_text("#jsonPreview"))["auto"]
    assert auto["mode"] == "price" and auto["price"]["pct"] == 25
    assert "평균가가 25% 이상 내림 (직전 12거래일 대비)" in says.inner_text()
    ratio_mode = page.locator("#autoBox select").first
    ratio_mode.select_option("both")
    ratio = page.locator('#autoBox input[aria-label="입하량 배수"]')
    ratio.fill("0.5")
    ratio.dispatch_event("change")
    assert "입하량 배수는 1~20" in page.inner_text("#ruleErrors")
    assert page.is_disabled("#saveGitHub")



def test_auto_watch_species_switches(page):
    open_alert_tab(page)
    switches = page.locator("#autoBox .switch input")
    assert switches.count() == 29
    assert "광어(넙치) 양식" in page.inner_text("#autoBox .watch-grid")
    assert "우럭(조피볼락)" in page.inner_text("#autoBox .watch-grid")
    page.locator('#autoBox .switch:has(input[data-watch="넙치#양식"])').click()
    auto = json.loads(page.inner_text("#jsonPreview"))["auto"]
    assert auto["off"] == ["넙치#양식"]
    assert "28/29" in page.inner_text("#autoBox .watch-head") and "감시 어종 28개" in page.inner_text("#autoSays")
    page.locator("#autoBox .watch-head button", has_text="모두 끄기").click()
    assert len(json.loads(page.inner_text("#jsonPreview"))["auto"]["off"]) == 29
    page.locator("#autoBox .watch-head button", has_text="모두 켜기").click()
    box = page.locator('#autoBox input[aria-label="감시 어종 추가"]')
    box.fill("방어")  # 표의 방어는 국산·수입으로 나뉘어 있어, 둘을 합친 방어를 따로 더할 수 있다
    box.press("Enter")
    assert json.loads(page.inner_text("#jsonPreview"))["auto"]["extra"] == ["방어"]
    page.locator('#autoBox .chip.extra button[aria-label="방어 빼기"]').click()
    assert json.loads(page.inner_text("#jsonPreview"))["auto"]["extra"] == []


def test_alert_link_in_address_opens_species_chart(page):
    url = page.url.split("#")[0]
    page.goto(url + "#price?species=%EB%84%99%EC%B9%98&state=%ED%99%9C&kind=%EC%96%91%EC%8B%9D")  # 넙치 활 양식
    page.wait_for_selector("#weekTable tbody tr", state="attached")
    assert page.is_visible("#view-price")
    assert page.locator("#species .chip[aria-pressed=true]").first.get_attribute("data-species") == "넙치"
    assert "#price" not in page.url  # 새로 고침해도 다시 열리지 않게 주소를 지운다
    pressed = page.locator('#origins .chip[data-state="in"]').all_inner_texts()
    assert pressed and all(t.split("\n")[0] in ("제주도",) for t in pressed)  # 양식 넙치 = 제주도


def test_fired_alert_item_opens_species_chart(browser, site, tmp_path):
    fired = {"date": "2026-09-29", "label": "(활)광어(넙치) 양식", "metric": "volume", "up": False,
             "id": "auto:both", "key": "넙치#양식|활", "text": "(활)광어(넙치) 양식 입하량 ..."}
    alert_info = {"config": json.loads(json.dumps(alerts.DEFAULT_CONFIG)), "error": "", "date": "2026-09-29",
                  "watch": [], "fired": [fired]}
    rows = build_rows(site["kind"])
    html = pipeline.render_page(rows, site["kind"], build_reference(site["kind"], rows), alert_info)
    path = tmp_path / "fired.html"
    path.write_text(html, encoding="utf-8")
    context = browser.new_context(viewport={"width": 1100, "height": 900}, locale="ko-KR")
    js = PLOTLY_JS.read_bytes()
    context.route("https://cdn.plot.ly/**", lambda route: route.fulfill(body=js, content_type="application/javascript"))
    pg = context.new_page()
    pg.goto(path.as_uri())
    pg.click("#tab-alert")
    pg.locator("#fired li.link").first.click()
    assert pg.is_visible("#view-price")
    assert pg.locator("#species .chip[aria-pressed=true]").first.get_attribute("data-species") == "넙치"
    context.close()



def test_level_cards_compare_average_and_high(page, site):
    page.click("#tab-price")
    if site["kind"] != "sample":
        return  # 실제 원본은 작년 자료가 없는 어종일 수 있다
    for value_id, gauge_id, label_id, name in (("#levelValue", "#gauge", "#levelLabel", "평균가"),
                                               ("#levelHighValue", "#gaugeHigh", "#levelHighLabel", "고가")):
        assert name in page.inner_text(label_id)
        text = page.inner_text(value_id)
        assert "작년" in text and "직전 3개월 대비" in text and re.search(r"[+−±]\d+%", text)
        assert page.locator(gauge_id).is_visible()
    assert "고가 평균" in page.inner_text("#levelHighDetail")


def test_week_table_shows_one_day_on_phone(page):
    page.click("#tab-week")  # 처음 열면 오늘 추천 탭이 보인다
    # 이번 주가 월·화처럼 거래일이 적으면 좁은 화면에도 다 들어가 압축 표가 되지 않는다(월·화에 실행하면 실패했다).
    # 지난주(월~토가 다 찬 주)로 옮겨 실행 요일과 상관없이 확인한다
    page.click("#weekPrev")
    page.set_viewport_size({"width": 390, "height": 844})
    page.wait_for_function("document.querySelectorAll('#weekTable thead th').length === 5")
    heads = page.locator("#weekTable thead th").all_inner_texts()
    assert heads[0] == "어종" and heads[-3:] == ["합계", "전주", "작년"]
    chips = page.locator("#weekDays .chip")
    assert chips.count() >= 2 and page.is_visible("#weekDays")
    chips.first.click()  # 첫 거래일(보통 월요일)
    assert page.locator("#weekTable thead th").nth(1).inner_text().endswith("(월)") or chips.count() < 7
    page.locator("#weekDays .chip", has_text="전체").click()
    assert page.locator("#weekTable thead th").count() == chips.count() - 1 + 4
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    # 넓은 화면으로 돌아가면 모든 요일이 다시 나온다
    page.set_viewport_size({"width": 1100, "height": 900})
    page.wait_for_function("!document.getElementById('weekTable').classList.contains('compact')")
    assert not page.is_visible("#weekDays")


def test_price_chart_long_and_custom_ranges(page, site):
    page.click("#tab-price")
    short = page.evaluate("document.getElementById('plot').data[0].x.length")
    page.locator("#ranges .chip", has_text="전체").click()
    if site["kind"] == "sample":
        # 샘플은 원본이 30일뿐이라 긴 기간도 원본으로 그린다.
        # history.json 을 받기 전에는 참고 요약(REF, 작년 구간 포함)의
        # 첫날로 '전체'를 정해 잠깐 요약으로 그리므로, 받은 뒤를 본다(CI 에서 받기 전에 읽어 실패한 적 있음)
        page.wait_for_function("historyState === 'ready'")
        page.wait_for_function("!document.getElementById('chartSub').textContent.includes('하루 합계')")
        assert "하루 합계" not in page.inner_text("#chartSub") and page.is_visible("#origins")
        return
    page.wait_for_function("document.getElementById('chartSub').textContent.includes('하루 합계')")
    page.wait_for_function("historyState === 'ready'")
    assert not page.is_visible("#origins") and page.is_visible("#rangeNote")
    longer = page.evaluate("document.getElementById('plot').data[0].x.length")
    assert longer > short
    page.locator("#ranges .chip", has_text="직접 설정").click()
    first = page.evaluate("HISTORY.dates[0]")
    page.fill("#rangeFrom", first)
    page.dispatch_event("#rangeFrom", "change")
    assert page.inner_text("#chartSub").startswith(first[2:].replace("-", "."))
    page.reload()
    page.click("#tab-price")
    assert page.locator("#ranges .chip[aria-pressed=true]").inner_text() == "직접 설정"  # 기간 선택은 저장된다
    page.locator("#ranges .chip", has_text="2주").click()
    assert page.is_visible("#origins") and not page.is_visible("#rangeNote")


def test_today_tab_ranks_cheap_species_and_opens_chart(page):
    page.click("#tab-today")
    assert page.is_visible("#view-today")
    assert "추천" in page.inner_text("#todayTitle")
    assert "직전 12거래일" in page.inner_text("#todayHint")
    cards = page.locator("#todayGood li[data-species]")
    for i in range(cards.count()):
        assert "비쌈" not in cards.nth(i).inner_text()
    dear = page.locator("#todayDear li[data-species]")
    for i in range(dear.count()):
        assert "비쌈" in dear.nth(i).inner_text()
    before = page.inner_text("#todayDate")
    page.click("#todayPrev")
    assert page.inner_text("#todayDate") != before
    page.locator("#todayStates .chip", has_text="선어").click()
    assert "선어" in page.inner_text("#todayTitle")
    target = page.locator("#todayGood li[data-species], #todayDear li[data-species]").first
    if target.count():
        species = target.get_attribute("data-species")
        target.click()
        assert page.locator("#tab-price").get_attribute("aria-selected") == "true"
        assert page.evaluate("view.species") == species


def test_week_table_year_ago_column(page, site):
    heads = page.locator("#weekTable thead th").all_inner_texts()
    assert heads[-1] == "작년 같은 주"
    foot = page.locator("#weekTable tfoot td").all_inner_texts()
    if site["kind"] == "sample":
        assert foot[-1] == "—"  # 샘플에는 작년 자료가 없다
        return
    # 이번 주 거래일을 364일 앞당긴 날들의 표 어종 경락량 합계와 같다
    every = [dict(zip(pipeline.ROW_FIELDS, r)) for r in site["rows"]]
    days = sorted({r["date"] for r in every})

    def monday(d):
        day = datetime.date.fromisoformat(d)
        return day - datetime.timedelta(days=day.weekday())

    week_days = [d for d in days if monday(d) == monday(days[-1])]
    ya_days = {(datetime.date.fromisoformat(d) - datetime.timedelta(days=364)).isoformat() for d in week_days}
    ya = pipeline.year_ago_volumes(site["rows"])
    wanted = {}
    for _, official, kind in pipeline.TABLE_ROWS:
        wanted.setdefault(official, set()).add(kind)
    total = 0.0
    for di, si, kind, state, v in ya["rows"]:
        species = ya["species"][si]
        if state != "활" or ya["dates"][di] not in ya_days or species not in wanted:
            continue
        kinds = wanted[species]
        total += v * (("" in kinds) + (kind in kinds and kind != ""))
    assert number(foot[-1]) == pytest.approx(total, abs=2.0)


def test_shop_prices_tab_groups_compares_and_fills_calculator(page):
    page.click("#tab-shops")
    page.wait_for_selector("#shopList .shop-group")
    groups = page.locator("#shopList .shop-group h3").all_inner_texts()
    # 같은 어종도 산지(국내산·일본산)가 다르면 따로 견준다
    assert "방어 · 국내산 · 1곳" in groups and "방어 · 일본산 · 2곳" in groups
    bangeo = page.locator("#shopList .shop-group").filter(has_text="방어 · 일본산")
    rows = bangeo.locator("li")
    assert rows.count() == 3
    # 싼 값부터, 완판은 맨 뒤에 흐리게
    prices = [number(t.split("원")[0]) for t in bangeo.locator(".si-price b").all_inner_texts()]
    assert prices == [36000, 38000, 34000]
    assert "sold" in rows.nth(2).get_attribute("class") and "완판" in rows.nth(2).inner_text()
    assert "가장 쌈" in rows.nth(0).inner_text() and "가장 쌈" not in rows.nth(1).inner_text()
    # 파는 곳이 한 곳뿐이면 '가장 쌈'을 붙이지 않는다
    assert "가장 쌈" not in page.locator("#shopList .shop-group").filter(has_text="방어 · 국내산").inner_text()
    if page.evaluate("DATA.species.includes('방어')"):
        assert "경락가" in rows.nth(0).inner_text() and "배" in rows.nth(0).inner_text()
    assert "가게가: 작업비는 마리당" in page.text_content("#shopNotices")
    # 어종 칩으로 거르기
    page.locator("#shopSpecies .chip", has_text="돌가자미").click()
    assert page.locator("#shopList .shop-group").count() == 1
    # 계산기에 넣기: 가격과 크기 가운데 값이 들어간다
    page.locator("#shopList .si-use").first.click()
    assert not page.is_hidden("#view-calc")
    last = page.locator("#calcItems .calc-item").last
    assert last.locator(".ci-price").input_value() == "18000"
    assert last.locator(".ci-weight").input_value() == "1.25"
    assert "가게가" in last.locator(".ci-note").inner_text()


def test_calculator_picks_shop_price(page):
    page.click("#tab-calc")
    item = page.locator("#calcItems .calc-item").first
    page.wait_for_function("!(document.querySelector('#calcItems .ci-shop') || {}).disabled")
    options = item.locator(".ci-shop option").all_inner_texts()
    assert len(options) == 7 and options[0].startswith("가게 시세에서 고르기")  # 안내 + 6품목
    assert any("(완판)" in o for o in options)
    # 어종을 넣으면 그 어종만 남는다
    item.locator(".ci-species").fill("돌가자미")
    item.locator(".ci-species").dispatch_event("change")
    options = item.locator(".ci-shop option").all_inner_texts()
    assert len(options) == 2 and "가게가" in options[1] and "18,000원/kg" in options[1]
    item.locator(".ci-shop").select_option("0")
    item = page.locator("#calcItems .calc-item").first
    assert item.locator(".ci-price").input_value() == "18000"
    assert item.locator(".ci-weight").input_value() == "1.25"
    assert "가게가" in item.locator(".ci-note").inner_text()
    assert "18,000원" in item.locator(".ci-result").inner_text()


def test_shop_prices_by_shop_view(page):
    page.click("#tab-shops")
    page.wait_for_selector("#shopList .shop-group")
    page.locator("#shopModes .chip", has_text="가게별").click()
    assert page.inner_text("#shopFilterLabel") == "가게"
    heads = page.locator("#shopList .shop-group h3").all_inner_texts()
    assert heads[0].startswith("가게가 · 4품목") and heads[1].startswith("가게나 · 2품목 (완판 1)")
    first = page.locator("#shopList .shop-group").first
    names = [t.split("\n")[0] for t in first.locator(".si-shop").all_inner_texts()]
    assert names[0].startswith("광어") and "방어" in names[1]  # 국내산 먼저, 일본산은 뒤
    assert "가게가 공지 1건" in first.inner_text()
    # 일본산 방어는 두 가게가 팔아 더 싼 가게나(36,000원)에 '가장 쌈', 가게가(38,000원)에는 없다
    assert "가장 쌈" not in first.inner_text()
    assert "가장 쌈" in page.locator("#shopList .shop-group").nth(1).locator("li").first.inner_text()
    page.locator("#shopSpecies .chip", has_text="가게나").click()
    assert page.locator("#shopList .shop-group").count() == 1
    # 다시 열어도 가게별 보기가 유지된다
    page.reload()
    page.wait_for_selector("#weekTable tbody tr", state="attached")
    page.click("#tab-shops")
    page.wait_for_selector("#shopList .shop-group")
    assert page.locator("#shopModes .chip[aria-pressed=true]").inner_text() == "가게별"


def test_shop_prices_show_sync_time(page, site):
    # '오래됨' 경고는 지금 시각에 달려 있다. 실제 자료는 마지막 거래일이 오늘일 수 있어(CI 에서 실패했다)
    # 브라우저 시계를 마지막 날짜 사흘 뒤로 고정한다
    last = datetime.date.fromisoformat(max(r[0] for r in site["rows"]))
    page.clock.set_fixed_time(datetime.datetime.combine(last + datetime.timedelta(days=3), datetime.time(12),
                                                        tzinfo=datetime.timezone(datetime.timedelta(hours=9))))
    page.reload()
    page.wait_for_selector("#weekTable tbody tr", state="attached")
    page.click("#tab-shops")
    page.wait_for_selector("#shopList .shop-group")
    sync = page.inner_text("#shopSync")
    # 공지가 그대로여도 수집폰이 매시간 확인한 시각(status.json)과 시세가 마지막으로 바뀐 시각을 따로 보인다
    assert re.search(r"마지막 확인 \d+/\d+\(.\) 13:05 \(", sync)
    assert re.search(r"시세 변경 \d+/\d+\(.\) 11:30 \(", sync)
    assert "수집폰 소식이 없습니다" in sync  # 테스트 자료는 고정된 지난 날짜라 오래된 것으로 보인다
    page.locator("#shopModes .chip", has_text="가게별").click()
    heads = page.locator("#shopList .shop-group h3").all_inner_texts()
    assert any("11:30 마지막 수집" in h and "13:04 확인" in h for h in heads)


def test_first_visit_opens_today_tab_and_tab_order(page):
    tabs = page.locator("nav button").all_inner_texts()
    assert tabs == ["오늘 추천", "제철 추천", "주간 경락량", "어종별 시세", "가게 시세", "계산기", "알림 설정"]
    assert page.get_attribute("#tab-today", "aria-selected") == "true" and not page.is_hidden("#view-today")
    page.click("#tab-price")
    page.reload()
    page.wait_for_selector("#weekTable tbody tr", state="attached")
    assert not page.is_hidden("#view-price")  # 다음부터는 마지막에 연 탭


def test_shop_alert_editor_builds_config(page):
    open_alert_tab(page)
    page.click("#shopTargetAdd")
    assert "어종을 넣으세요" in page.inner_text("#ruleErrors")
    species = page.locator('#shopAlertBox input[aria-label="목표 어종"]')
    species.fill("광어")  # 통상명으로 넣어도 시장 표기로 저장한다
    species.dispatch_event("change")
    page.locator('#shopAlertBox select[aria-label="목표 산지"]').select_option("국내산")
    price = page.locator('#shopAlertBox input[aria-label="목표 가격"]')
    price.fill("33000")
    price.dispatch_event("change")
    page.locator('#shopAlertBox .switch', has_text="재입고").click()
    shop = json.loads(page.inner_text("#jsonPreview"))["shop"]
    assert shop["targets"] == [{"species": "넙치", "origin": "국내산", "max_price": 33000}]
    assert shop["restock"]["enabled"] is False and shop["drop"] == {"enabled": True, "pct": 10}
    assert alerts.validate({"rules": [], "shop": shop}) == [] and page.inner_text("#ruleErrors") == ""
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth") <= 390


def test_shop_alert_link_opens_shop_tab(page, site):
    page.goto("about:blank")  # 알림을 눌렀을 때처럼 새로 연다
    page.goto(site["url"] + "#shops?species=방어")
    page.wait_for_selector("#shopList .shop-group")
    assert not page.is_hidden("#view-shops")
    heads = page.locator("#shopList .shop-group h3").all_inner_texts()
    assert heads and all(h.startswith("방어") for h in heads)
