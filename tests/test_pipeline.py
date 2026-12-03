import datetime
import json
import re

import pandas as pd
import pytest

import pipeline
from tests.conftest import FROZEN_TODAY

FIELDS = pipeline.ROW_FIELDS


def as_dicts(rows):
    return [dict(zip(FIELDS, r)) for r in rows]


BANGEO = pd.DataFrame(
    {
        "어종": ["(활)방어", "(활)방어", "(선)방어", "(선)방어", "(활)잿방어", "(활)우럭조개", "(활)우럭"],
        "산지": ["일본", "포항", "일본", "속초", "일본", "여수", "통영"],
        "규격": ["1미", "1미", "1미", "4미", "1미", "", "2미"],
        "포장": ["kg", "kg", "kg", "S/P", "kg", "kg", "kg"],
        "수량": [135.9, 506.6, 15.2, 25.0, 340.6, 12.0, 3.0],
        "중량": [1, 1, 1, 4, 1, 1, 1],
        "낙찰고가": [33000, 22000, 10000, 5000, 37000, 9000, 30000],
        "낙찰저가": [15000, 10000, 9000, 5000, 15000, 9000, 25000],
        "평균가": [29400, 14400, 9600, 5000, 30800, 9000, 27000],
    }
)


def test_table_rows_keep_every_species_with_official_names():
    rows = as_dicts(pipeline.table_rows("2026-09-29", BANGEO))
    assert len(rows) == len(BANGEO)
    by_species = {}
    for r in rows:
        by_species.setdefault(r["species"], []).append(r)
    # 상태 표기를 뗀 이름으로 정확히 나뉘어야 한다(잿방어·우럭조개가 방어·우럭에 섞이면 안 된다)
    assert sorted(by_species) == ["방어", "우럭", "우럭조개", "잿방어"]
    assert max(r["high"] for r in by_species["방어"] if r["pack"] == "kg") == 33000
    assert {r["state"] for r in by_species["방어"]} == {"활", "선"}


def test_box_lot_weight_is_kept():
    rows = as_dicts(pipeline.table_rows("2026-09-29", BANGEO))
    (box,) = [r for r in rows if r["pack"] == "S/P"]
    assert box["weight"] == 4.0 and box["qty"] * box["weight"] == 100.0


def test_missing_weight_defaults_to_one():
    table = pd.DataFrame({"어종": ["(활)방어"], "산지": ["일본"], "포장": ["kg"], "수량": [3.0], "낙찰고가": [1000]})
    (row,) = as_dicts(pipeline.table_rows("2026-09-29", table))
    assert row["weight"] == 1.0
    assert row["size"] == ""


def test_labels_and_table_use_official_names():
    officials = {official for _, official, _ in pipeline.TABLE_ROWS}
    assert {"감숭어", "줄돔", "전어"} <= officials
    assert pipeline.LABELS["왕게"] == "킹크랩"
    # 화면 이름은 모두 '통상명(표준명)' 꼴이다
    assert pipeline.display_name("우럭") == "우럭(조피볼락)"
    assert pipeline.display_name("넙치") == "광어(넙치)"
    assert pipeline.display_name("왕게") == "킹크랩(왕게)"
    assert pipeline.display_name("방어") == "방어"
    assert pipeline.STANDARD_NAMES <= set(pipeline.LABELS)
    assert pipeline.priority_species()[:3] == ["넙치", "농어", "참돔"]
    assert "왕게" in pipeline.priority_species()


def test_species_order_puts_table_species_first_then_volume():
    rows = [
        ["2026-09-29", "전복", "", "활", "완도", "", "kg", 9000.0, 1.0, 1, 1, 1],
        ["2026-09-29", "개불", "", "활", "여수", "", "kg", 100.0, 1.0, 1, 1, 1],
        ["2026-09-29", "방어", "", "활", "포항", "", "kg", 1.0, 1.0, 1, 1, 1],
        ["2026-09-29", "넙치", "양식", "활", "제주도", "", "kg", 1.0, 1.0, 1, 1, 1],
    ]
    assert pipeline.species_order(rows) == ["넙치", "방어", "전복", "개불"]


@pytest.mark.parametrize(
    "species, origin, kind",
    [
        ("넙치", "제주도", "양식"),
        ("넙치", "완도", "자연산"),
        ("참돔", "일본", "양식"),
        ("농어", "서천", "자연산"),
        ("줄돔", "일본", "수입"),
        ("감성돔", "여수", "국산"),
        ("방어", "일본", "수입"),  # 활어 입하량 표처럼 국산·수입으로 나눈다
        ("방어", "포항", "국산"),
        ("우럭", "통영", ""),
    ],
)
def test_kind_of(species, origin, kind):
    assert pipeline.kind_of(species, origin) == kind


def write_daily(daily_dir, date, rows=2):
    daily_dir.mkdir(parents=True, exist_ok=True)
    names = ["(활)방어", "(활)넙치"] * rows
    pd.DataFrame(
        {"어종": names[:rows], "산지": ["일본"] * rows, "규격": ["1미"] * rows, "포장": ["kg"] * rows,
         "수량": [10.0] * rows, "중량": [1] * rows, "낙찰고가": [20000] * rows, "낙찰저가": [10000] * rows,
         "평균가": [15000] * rows}
    ).to_csv(daily_dir / f"{date}.csv", index=False)


def test_collect_live_skips_existing_past_dates_but_always_refetches_recent(daily_dir, monkeypatch):
    monkeypatch.setattr(pipeline, "BACKFILL_DAYS", 5)
    day = lambda n: FROZEN_TODAY - datetime.timedelta(days=n)  # noqa: E731
    for n in (3, 1, 0):
        write_daily(daily_dir, day(n))
    calls = []
    monkeypatch.setattr(pipeline, "fetch_live", calls.extend)

    pipeline.collect_live()

    assert calls == [day(4), day(2), day(1), day(0)]


def test_collect_live_default_fetches_today_and_yesterday(daily_dir, monkeypatch):
    monkeypatch.setattr(pipeline, "BACKFILL_DAYS", 0)
    calls = []
    monkeypatch.setattr(pipeline, "fetch_live", calls.extend)
    pipeline.collect_live()
    assert calls == [FROZEN_TODAY - datetime.timedelta(days=1), FROZEN_TODAY]


def test_collect_live_without_refresh_skips_recent_dates_already_saved(daily_dir, monkeypatch):
    monkeypatch.setattr(pipeline, "BACKFILL_DAYS", 3)
    monkeypatch.setattr(pipeline, "REFRESH_RECENT", False)
    day = lambda n: FROZEN_TODAY - datetime.timedelta(days=n)  # noqa: E731
    for n in (2, 0):
        write_daily(daily_dir, day(n))
    # 오늘 원본은 경매 집계 뒤(05시 이후)에 받은 것
    pipeline.FETCH_LOG.write_text(json.dumps({day(0).isoformat(): f"{day(0)}T07:00"}), encoding="utf-8")
    calls = []
    monkeypatch.setattr(pipeline, "fetch_live", calls.extend)

    pipeline.collect_live()

    assert calls == [day(1)]


def test_fetch_live_with_no_dates_does_not_contact_the_site(daily_dir, monkeypatch):
    def unreachable():
        raise AssertionError("세션을 열면 안 됩니다")

    monkeypatch.setattr(pipeline.noryangjin, "new_session", unreachable)
    pipeline.fetch_live([])


def test_fetch_live_requests_all_species_and_saves_by_date(daily_dir, monkeypatch):
    requested = []

    def fake_fetch_day(session, species, date):
        requested.append(species)
        return BANGEO if date == FROZEN_TODAY else pd.DataFrame()

    monkeypatch.setattr(pipeline.noryangjin, "new_session", lambda: None)
    monkeypatch.setattr(pipeline.noryangjin, "fetch_day", fake_fetch_day)
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: None)
    pipeline.fetch_live([FROZEN_TODAY - datetime.timedelta(days=1), FROZEN_TODAY])
    assert requested == ["", ""]  # 빈 검색어 = 전체 어종
    assert [p.stem for p in daily_dir.glob("*.csv")] == [FROZEN_TODAY.isoformat()]  # 휴장일은 파일을 만들지 않는다


def test_live_rows_keeps_only_window(daily_dir):
    oldest_kept = FROZEN_TODAY - datetime.timedelta(days=pipeline.WINDOW_DAYS - 1)
    write_daily(daily_dir, oldest_kept - datetime.timedelta(days=1))
    write_daily(daily_dir, oldest_kept)
    write_daily(daily_dir, FROZEN_TODAY, rows=2)
    dates = sorted({r[0] for r in pipeline.live_rows()})
    assert dates == [oldest_kept.isoformat(), FROZEN_TODAY.isoformat()]


def extract_payload(html):
    match = re.search(r"const DATA = (.*?);\n", html)
    assert match, "페이지에서 데이터 JSON 을 찾지 못했습니다"
    return json.loads(match.group(1))


def test_render_page_embeds_escaped_json():
    row = ["2026-09-29", "방어", "", "활", "</script><b>x", "1미", "kg", 1.0, 1.0, 1000.0, 500.0, 800.0]
    html = pipeline.render_page([row], "live")
    assert "/*__DATA__*/" not in html
    assert "</script><b>" not in html
    payload = extract_payload(html)
    assert payload["fields"] == FIELDS
    assert payload["rows"][0][4] == "</script><b>x"
    assert payload["table"] == [list(r) for r in pipeline.TABLE_ROWS]
    assert payload["species"] == ["방어"]
    assert payload["labels"] == pipeline.LABELS
    assert payload["names"]["넙치"] == "광어(넙치)"
    assert payload["sample"] is False


def test_sample_rows_have_all_fields():
    rows = pipeline.sample_rows()
    assert rows and all(len(r) == len(FIELDS) for r in rows)


def test_fetch_live_exits_cleanly_when_site_is_unreachable(daily_dir, monkeypatch):
    def unreachable():
        raise pipeline.noryangjin.FetchError("공식 홈페이지에 3번 접속하지 못했습니다: timeout")

    monkeypatch.setattr(pipeline.noryangjin, "new_session", unreachable)
    with pytest.raises(SystemExit, match="3번 접속하지 못했습니다"):
        pipeline.fetch_live([FROZEN_TODAY])
    assert not daily_dir.exists()


@pytest.mark.parametrize("date, months, expected", [
    (datetime.date(2026, 11, 4), -12, datetime.date(2025, 11, 4)),
    (datetime.date(2026, 5, 31), -3, datetime.date(2026, 2, 28)),
    (datetime.date(2026, 1, 15), -3, datetime.date(2025, 10, 15)),
])
def test_add_months_clamps_to_month_end(date, months, expected):
    assert pipeline.add_months(date, months) == expected


def test_reference_spans_cover_recent_months_and_last_year_month():
    recent, last_year = pipeline.reference_spans(datetime.date(2026, 11, 4))
    assert recent == (datetime.date(2026, 8, 4), datetime.date(2026, 11, 4))
    assert last_year[0] <= datetime.date(2025, 10, 5) and last_year[1] == datetime.date(2025, 11, 30)


def test_summarize_weights_average_by_qty_and_splits_states():
    rows = [
        ["2026-11-03", "방어", "", "활", "포항", "1미", "kg", 3.0, 1.0, 30000.0, 20000.0, 25000.0],
        ["2026-11-03", "방어", "", "활", "통영", "2미", "kg", 1.0, 1.0, 22000.0, 15000.0, 17000.0],
        ["2026-11-03", "방어", "", "활", "통영", "2미", "S/P", 2.0, 10.0, 99000.0, 99000.0, 99000.0],
        ["2026-11-03", "방어", "", "선", "포항", "1미", "kg", 1.0, 1.0, 9000.0, 8000.0, 8500.0],
    ]
    ref = pipeline.summarize(rows)
    assert ref["dates"] == ["2026-11-03"]
    # 평균가 (25000x3 + 17000x1)/4, 고가·저가는 kg 거래만, 경락량은 모든 거래의 수량 x 중량
    assert ref["series"]["방어|활"] == [[0, 23000, 30000, 15000, 4.0, 24]]
    assert ref["series"]["방어|선"] == [[0, 8500, 9000, 8000, 1.0, 1]]


def test_collect_range_skips_saved_and_no_trade_dates_and_respects_limit(daily_dir, monkeypatch, tmp_path):
    no_trade = tmp_path / "no_trade.txt"
    no_trade.write_text("2025-11-02\n", encoding="utf-8")
    monkeypatch.setattr(pipeline, "NO_TRADE_FILE", no_trade)
    monkeypatch.setattr(pipeline, "BACKFILL_FROM", "2025-11-01")
    monkeypatch.setattr(pipeline, "BACKFILL_TO", "2025-11-06")
    monkeypatch.setattr(pipeline, "BACKFILL_LIMIT", 2)
    write_daily(daily_dir, datetime.date(2025, 11, 1))
    calls = []
    monkeypatch.setattr(pipeline, "fetch_live", lambda dates, pause=1: calls.append((dates, pause)))
    pipeline.collect_range()
    assert calls == [([datetime.date(2025, 11, 3), datetime.date(2025, 11, 4)], pipeline.BACKFILL_PAUSE)]


def test_empty_past_day_is_recorded_as_no_trade_but_recent_day_is_not(daily_dir, monkeypatch, tmp_path):
    no_trade = tmp_path / "no_trade.txt"
    monkeypatch.setattr(pipeline, "NO_TRADE_FILE", no_trade)
    monkeypatch.setattr(pipeline.noryangjin, "new_session", lambda: None)
    monkeypatch.setattr(pipeline.noryangjin, "fetch_day", lambda session, species, date: pd.DataFrame())
    monkeypatch.setattr(pipeline.time, "sleep", lambda s: None)
    old = FROZEN_TODAY - datetime.timedelta(days=5)
    pipeline.fetch_live([old, FROZEN_TODAY])
    assert pipeline.no_trade_dates() == {old.isoformat()}


def test_retry_run_refetches_today_saved_before_the_auction_closed(daily_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(pipeline, "FETCH_LOG", tmp_path / "fetched.json")
    monkeypatch.setattr(pipeline, "BACKFILL_DAYS", 0)
    monkeypatch.setattr(pipeline, "REFRESH_RECENT", False)
    yesterday = FROZEN_TODAY - datetime.timedelta(days=1)
    for d in (yesterday, FROZEN_TODAY):
        write_daily(daily_dir, d)
    log = {yesterday.isoformat(): f"{yesterday}T07:10", FROZEN_TODAY.isoformat(): f"{FROZEN_TODAY}T02:30"}
    pipeline.FETCH_LOG.write_text(json.dumps(log), encoding="utf-8")
    calls = []
    monkeypatch.setattr(pipeline, "fetch_live", calls.extend)
    pipeline.collect_live()
    assert calls == [FROZEN_TODAY]  # 02:30 에 받은 오늘 원본만 다시 받는다

    log[FROZEN_TODAY.isoformat()] = f"{FROZEN_TODAY}T06:50"
    pipeline.FETCH_LOG.write_text(json.dumps(log), encoding="utf-8")
    calls.clear()
    pipeline.collect_live()
    assert calls == []


def test_is_partial_without_fetch_record(daily_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(pipeline, "FETCH_LOG", tmp_path / "fetched.json")
    old = FROZEN_TODAY - datetime.timedelta(days=3)
    write_daily(daily_dir, old)
    write_daily(daily_dir, FROZEN_TODAY)
    assert not pipeline.is_partial(old)        # 기록 없는 지난 원본은 완전하다고 본다
    assert pipeline.is_partial(FROZEN_TODAY)   # 기록 없는 오늘 원본은 다시 받는다


def test_fetch_records_time(daily_dir, monkeypatch, tmp_path):
    monkeypatch.setattr(pipeline, "FETCH_LOG", tmp_path / "fetched.json")
    monkeypatch.setattr(pipeline.noryangjin, "new_session", lambda: None)
    monkeypatch.setattr(pipeline.noryangjin, "fetch_day", lambda session, species, date: BANGEO)
    pipeline.fetch_live([FROZEN_TODAY])
    assert FROZEN_TODAY.isoformat() in pipeline.fetch_log()


@pytest.mark.parametrize("fetched, partial", [("04:30", True), ("05:00", False), ("10:05", False)])
def test_day_counts_as_complete_from_05_kst(daily_dir, fetched, partial):
    write_daily(daily_dir, FROZEN_TODAY)
    pipeline.FETCH_LOG.write_text(json.dumps({FROZEN_TODAY.isoformat(): f"{FROZEN_TODAY}T{fetched}"}), encoding="utf-8")
    assert pipeline.is_partial(FROZEN_TODAY) is partial


def test_season_stats_picks_months_with_volume_surge():
    """입하량이 평소의 1.3배 이상인 달만 추천하고, 입하량이 많고 값이 쌀수록 앞에 둔다."""
    dates = [f"2026-{m:02d}-{d:02d}" for m in range(1, 13) for d in range(1, 11)]
    series = {}

    def add(key, volume, price=10000):
        series[key] = [[i, price(int(dates[i][5:7])) if callable(price) else price, None, None, 1,
                        volume(int(dates[i][5:7]))] for i in range(len(dates))]

    add("방어|활", lambda m: 1000 if m in (12, 1) else 100, lambda m: 15000 if m in (12, 1) else 10000)
    add("도다리|활", lambda m: 900 if m in (1, 4) else 100, lambda m: 7000 if m == 1 else 10000)
    add("평범|활", lambda m: 300)
    add("잡어|활", lambda m: 2000 if m == 1 else 100)  # 묶음 이름은 빼다
    add("희귀|활", lambda m: 30 if m == 1 else 1)  # 경락량이 적으면 빼다
    result = pipeline.season_stats({"dates": dates, "series": series})
    assert result["picks"]["활"]["1"] == ["도다리", "방어"]  # 둘 다 입하량이 늘었고 도다리는 값도 쌌다
    assert result["picks"]["활"]["12"] == ["방어"]
    assert "2" not in result["picks"]["활"]
    assert "평범|활" in result["items"] and "잡어|활" not in result["items"] and "희귀|활" not in result["items"]
    month, price_idx, volume_idx, price, daily = result["items"]["방어|활"][0]
    assert month == 1 and price_idx == 1.5 and volume_idx == 4.0 and price == 15000 and daily == 1000
    assert result["from"] == "2026-01-01" and result["to"] == "2026-12-10"


def test_sample_season_has_picks():
    season = pipeline.sample_season()
    assert season["picks"]["활"] and all(season["picks"]["활"].values())


def test_weekday_stats_removes_trend_and_centers_weekdays():
    """시세가 꾸준히 올라도(흐름) 요일 차이만 남기고, 월~토 평균이 0 이 되게 맞춘다."""
    start = datetime.date(2026, 1, 5)  # 월요일
    days = [start + datetime.timedelta(days=i) for i in range(140)]
    dates = [d.isoformat() for d in days]
    bump = {0: 0.0, 1: -0.05, 2: -0.05, 3: 0.0, 4: 0.05, 5: 0.05}
    series = {"넙치|활": [[i, 10000 * (1 + i * 0.002) * (1 + bump[d.weekday()]), None, None, 1, 100]
                          for i, d in enumerate(days) if d.weekday() != 6],
              "드문|활": [[i, 10000, None, None, 1, 1] for i, d in enumerate(days) if d.weekday() == 0]}
    result = pipeline.weekday_stats({"dates": dates, "series": series})
    values, counts = result["items"]["넙치|활"]
    assert values[1] < -3 and values[2] < -3 and values[4] > 3 and values[5] > 3
    assert abs(values[0]) < 2 and abs(values[3]) < 2
    assert abs(sum(values)) < 1
    assert counts[0] >= 19 and "드문|활" not in result["items"]
    assert result["market"]["활"] == [values, 1]


def test_sample_weekday_is_cheap_midweek():
    market = pipeline.sample_weekday()["market"]["활"][0]
    assert min(market) in (market[1], market[2]) and max(market) == market[5]
