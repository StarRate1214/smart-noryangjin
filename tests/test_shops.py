import datetime
import json

import pytest

import shops

SAMPLE = """🐟국내산

🅰️방어 (축양)     kg 2.3 만원  (8.0-10.0kg)( 반/반)

🅰️돌가자미         kg 1.5 만원 (1.0-3.0kg )

(한쪽 알잇지만 상태 매우 좋아요)

🅰️붉바리    (자연산) kg 5.0만원 (600-700g)/

(⚠️쥐치/줄돔/붉바리 작업비용은 마리당 받는다고합니다)

🅰️광어  (완도) kg3.8만원(3.5-4.0kg↕️)(반/반)

● 🐟일본산 ●

🅰️방 어(1번)    kg 3.2 만원  (6.0-7.5kg )(반/반)
"""


def test_parse_message_reads_items_sections_and_notes():
    items, notes, bad = shops.parse_message(SAMPLE)
    assert bad == []
    assert [(i["name"], i["species"], i["origin"], i["detail"], i["price"]) for i in items] == [
        ("방어", "방어", "국내산", "축양", 23000),
        ("돌가자미", "돌가자미", "국내산", "", 15000),
        ("붉바리", "붉바리", "국내산", "자연산", 50000),
        ("광어", "넙치", "국내산", "완도", 38000),
        ("방어", "방어", "일본산", "1번", 32000),
    ]
    by = {(i["name"], i["detail"]): i for i in items}
    assert by[("방어", "축양")]["size_min"] == 8.0 and by[("방어", "축양")]["size_max"] == 10.0
    assert by[("방어", "축양")]["half"] is True and by[("돌가자미", "")]["half"] is False
    assert by[("붉바리", "자연산")]["size_min"] == 0.6 and by[("붉바리", "자연산")]["size_max"] == 0.7  # g → kg
    assert by[("돌가자미", "")]["note"] == "한쪽 알잇지만 상태 매우 좋아요"
    assert "note" not in by[("붉바리", "자연산")]
    assert any("작업비용은 마리당" in n for n in notes)


@pytest.mark.parametrize("line,price", [
    ("우럭 kg 2.3만원", 23000),
    ("우럭 kg23,000원", 23000),
    ("우럭 kg당 2만3천원", 23000),
    ("우럭 2.3만/kg", 23000),
    ("우럭 kg 2.3", 23000),  # 단위가 없으면 만원
    ("우럭 kg 15천원", 15000),
])
def test_price_formats(line, price):
    assert shops.parse_item(shops.clean(line))["price"] == price


def test_line_without_price_is_not_an_item():
    assert shops.parse_item("오늘 물건 좋습니다") is None
    # 숫자가 있는데 가격으로 못 읽은 줄만 unparsed, 숫자 없는 줄('kg' 열 이름 등)은 공지로 둔다
    _, notes, bad = shops.parse_message("오늘 물건 좋습니다\n방어 kg 시세 문의\n방어 시세 2만원대 문의")
    assert notes == ["오늘 물건 좋습니다", "방어 kg 시세 문의"] and bad == ["방어 시세 2만원대 문의"]


YUNHO = """2026년12월 13일 윤호수산 시세단가
(원산지.      무게.          kg단가)

양식제주광어(2.3k)업다운ㅡ35000

통영참돔(2~2.2k)업다운ㅡ26000  2마리있음. 완판

##중국산###

아 ~~없다

###일본산#####

일산방어(5.7~6.3k)업다운ㅡ36000  6마리있음

###노르웨이##
연어1k20000(6~7k사이)10시전에주문주세요
"""


def test_parse_dash_price_board():
    items, notes, bad = shops.parse_message(YUNHO)
    assert bad == [] and notes == ["2026년12월 13일 윤호수산 시세단가"]
    got = [(i["name"], i["species"], i["origin"], i["detail"], i["price"], i["size_min"], i["size_max"],
            i.get("sold_out", False), i.get("note")) for i in items]
    assert got == [
        ("광어", "넙치", "국내산", "양식 제주", 35000, 2.3, 2.3, False, None),
        ("참돔", "참돔", "국내산", "통영", 26000, 2.0, 2.2, True, "2마리있음. 완판"),
        ("방어", "방어", "일본산", "", 36000, 5.7, 6.3, False, "6마리있음"),
        ("연어", "연어", "노르웨이산", "", 20000, 6.0, 7.0, False, "10시전에주문주세요"),
    ]


def test_numbered_name_and_whole_only():
    items, _, _ = shops.parse_message("국내산\n도미  2번(통영) kg 2.7만원 (2.0-2.4kg) (마리)")
    assert [(i["name"], i["species"], i["detail"], i["half"]) for i in items] == [("도미", "참돔", "2번 통영", False)]


def test_build_skips_test_messages(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    rows = [{"ts": "2026-12-13T09:00:00+09:00", "room": "테스트방", "shop": "테스트", "text": SAMPLE, "hash": "t"},
            {"ts": "2026-12-13T09:00:00+09:00", "room": "가게방", "shop": "가게A", "text": SAMPLE, "hash": "a"}]
    text = "\n".join(json.dumps(r, ensure_ascii=False) for r in rows)
    (inbox / "2026-12-13.jsonl").write_text(text, encoding="utf-8")
    monkeypatch.setattr(shops, "INBOX_DIR", inbox)
    data = shops.build(datetime.date(2026, 12, 13))
    assert {i["shop"] for i in data["items"]} == {"가게A"}
    assert data["received"] == {"가게A": "2026-12-13T09:00:00+09:00"}  # 시험 메시지는 수집 시각에서도 뺀다


def test_build_dedupes_and_keeps_recent(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    msg = {"ts": "2026-12-13T09:00:00+09:00", "room": "방", "shop": "가게A", "text": SAMPLE, "hash": "x"}
    old = dict(msg, ts="2026-09-01T09:00:00+09:00", hash="old")
    line = json.dumps(msg, ensure_ascii=False)
    (inbox / "2026-12-13.jsonl").write_text(line + "\n" + line + "\n\n{broken\n", encoding="utf-8")
    (inbox / "2026-09-01.jsonl").write_text(json.dumps(old, ensure_ascii=False) + "\n", encoding="utf-8")
    monkeypatch.setattr(shops, "INBOX_DIR", inbox)
    data = shops.build(datetime.date(2026, 12, 13))
    assert len(data["items"]) == 5  # 같은 hash 는 한 번만, 60일 넘은 파일은 뺀다
    assert {i["shop"] for i in data["items"]} == {"가게A"} and data["items"][0]["date"] == "2026-12-13"
    assert data["notices"][0]["shop"] == "가게A"


def test_repository_inbox_parses():
    data = shops.build()
    for item in data["items"]:
        assert item["price"] > 0 and item["shop"]


@pytest.mark.parametrize("line, name, detail, price, lo, hi", [
    ("완도광어2.3~2.4k업ㅡ39000", "광어", "완도", 39000, 2.3, 2.4),           # 괄호 없이 이름에 붙인 크기
    ("제주광어. 2.1~2.3kㅡ35000", "광어", "제주", 35000, 2.1, 2.3),
    ("통영도미2.k~2.5kㅡ23000", "도미", "통영", 23000, 2.0, 2.5),              # '2.k' 오타
    ("자연산붉바리500~400gㅡ38000", "붉바리", "자연산", 38000, 0.4, 0.5),      # 거꾸로 쓴 범위
    ("자연산붉바리(600~700)ㅡ45000", "붉바리", "자연산", 45000, 0.6, 0.7),     # 단위 없는 g
    ("참숭어(1.2~1.4)업다운ㅡ13000", "참숭어", "", 13000, 1.2, 1.4),           # 단위 없는 kg
    ("자연산 돌도다리(800~1k)ㅡ14000", "돌도다리", "자연산", 14000, 0.8, 1.0),  # 앞쪽만 g
    ("도미3k업다운28000. A급", "도미", "", 28000, 3.0, 3.0),                  # 대시 없는 가격
    ("자연산감성돔(1.5~1.7k)업28000", "감성돔", "자연산", 28000, 1.5, 1.7),
    ("잿방어 3다운ㅡ38000", "잿방어", "", 38000, 3.0, 3.0),
    ("이백이 2~2.5k 동해 소방어ㅡ14000", "이백이", "동해 소방어", 14000, 2.0, 2.5),
])
def test_dash_board_size_variants(line, name, detail, price, lo, hi):
    item = shops.parse_item(shops.clean(line))
    assert (item["name"], item["detail"], item["price"], item["size_min"], item["size_max"]) == (
        name, detail, price, lo, hi)


def test_china_section_is_not_domestic_and_untitled_top_is_domestic():
    text = "참숭어(1.2~1.3k)업다운ㅡ15000\n##중국산###\n농어(2.8k)업ㅡ28000\n###일본산#####\n일산방어(4k)업ㅡ26000"
    items, _, bad = shops.parse_message(text)
    assert bad == [] and [i["origin"] for i in items] == ["국내산", "중국산", "일본산"]


def test_dash_price_typos():
    # 'ㅡ350'은 35000 에서 00 을 빠뜨린 오타로 읽고 표시해 둔다. 띄어 쓴 '2 9000'은 못 읽은 줄로 남긴다
    items, notes, bad = shops.parse_message("시마아지(1.3k업다운)ㅡ350\n전복10~11미ㅡ2 9000")
    assert [(i["name"], i["price"], i["price_fixed"], i["size_min"]) for i in items] == [
        ("시마아지", 35000, "350→35000", 1.3)]
    assert notes == [] and bad == ["전복10~11미ᅳ2 9000"]
    assert shops.parse_item(shops.clean("방어 ㅡ 12")) is None and shops.parse_item(shops.clean("쥐치ㅡ020")) is None


def test_build_merges_hourly_revisions_and_marks_sold_out(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    v1 = "국내산\n광어(2.3k)ㅡ35000\n참돔(2k)ㅡ26000\n농어(2.8k)ㅡ28000"
    v2 = "국내산\n광어(2.3k)ㅡ36000\n참돔(2k)ㅡ26000 완판\n농어(2.8k)ㅡ28000"
    v3 = "국내산\n광어(2.3k)ㅡ36000\n참돔(2k)ㅡ26000 완판"  # 농어 줄이 빠짐
    rows = [{"ts": "2026-12-13T%02d:00:00+09:00" % h, "room": "방", "shop": "가게A", "text": t, "hash": t}
            for h, t in ((9, v1), (10, v2), (11, v3))]
    (inbox / "2026-12-13.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows),
                                             encoding="utf-8")
    monkeypatch.setattr(shops, "INBOX_DIR", inbox)
    by = {i["name"]: i for i in shops.build(datetime.date(2026, 12, 13))["items"]}
    assert len(by) == 3  # 판이 여러 개여도 품목은 한 번씩
    assert by["광어"]["price"] == 36000 and by["광어"]["price_first"] == 35000 and not by["광어"].get("sold_out")
    assert by["참돔"]["sold_out"] and by["참돔"]["sold_out_at"] == "2026-12-13T10:00:00+09:00"
    assert by["농어"]["sold_out"] and by["농어"]["sold_out_at"] == "2026-12-13T11:00:00+09:00"
    assert by["농어"]["price"] == 28000 and by["농어"]["ts"] == "2026-12-13T09:00:00+09:00"
    assert by["광어"]["updated"] == "2026-12-13T11:00:00+09:00"


def test_llm_validate_drops_values_not_in_source():
    import shops_llm

    text = "광어(2.3k)업다운ㅡ35000\n시마아지(1.3k업다운)ㅡ350"
    items = [
        {"name": "광어", "price": 35000, "price_text": "35000", "line": "광어(2.3k)업다운ㅡ35000"},
        {"name": "시마아지", "price": 35000, "price_text": "35000", "line": "시마아지(1.3k업다운)ㅡ350"},  # 지어낸 가격
        {"name": "참돔", "price": 26000, "price_text": "26000", "line": "참돔ㅡ26000"},  # 원문에 없는 줄
    ]
    assert [i["name"] for i in shops_llm.validate(items, text)] == ["광어"]


def test_build_uses_llm_cache_without_api(tmp_path, monkeypatch):
    import shops_llm

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    text = "오늘의 시세\n광어 삼만오천원/키로 (2.3k)"  # 규칙 해석기가 못 읽는 꼴
    msg = {"ts": "2026-12-13T09:00:00+09:00", "room": "방", "shop": "가게A", "text": text, "hash": "h"}
    (inbox / "2026-12-13.jsonl").write_text(json.dumps(msg, ensure_ascii=False), encoding="utf-8")
    cache = tmp_path / "llm_cache.json"
    cache.write_text(json.dumps({shops_llm.text_hash(text): {"model": "m", "at": "t", "items": [
        {"name": "광어", "price": 35000, "price_text": "삼만오천원", "line": "광어 삼만오천원/키로 (2.3k)",
         "size_min": 2.3, "origin": "국내산"}]}}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(shops, "INBOX_DIR", inbox)
    monkeypatch.setattr(shops_llm, "CACHE_FILE", cache)
    monkeypatch.setattr(shops_llm, "_price_forms", lambda p: {"삼만오천원"})
    items = shops.build(datetime.date(2026, 12, 13))["items"]
    assert [(i["name"], i["species"], i["price"], i["size_max"], i["source"]) for i in items] == [
        ("광어", "넙치", 35000, 2.3, "llm")]


def test_llm_is_primary_and_rule_parser_checks(tmp_path, monkeypatch):
    import shops_llm

    text = "국내산\n광어(2.3k)ㅡ35000\n참돔 이만육천원 (2k)\n농어(2k)ㅡ28000"
    cache = tmp_path / "llm_cache.json"
    cache.write_text(json.dumps({shops_llm.text_hash(text): {"model": "m", "at": "t", "items": [
        {"name": "광어", "price": 36000, "price_text": "35000", "line": "광어(2.3k)ㅡ35000"},  # 검증에서 빠짐
        {"name": "참돔", "price": 26000, "price_text": "이만육천원", "line": "참돔 이만육천원 (2k)", "size_min": 2},
        {"name": "농어", "price": 28000, "price_text": "28000", "line": "농어(2k)ㅡ28000", "size_min": 2},
    ]}}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(shops_llm, "CACHE_FILE", cache)
    monkeypatch.setattr(shops_llm, "_price_forms", lambda p: {str(p), "이만육천원"})
    items, notes, bad = shops.parse_message(text)
    assert bad == ["참돔 이만육천원 (2k)"]
    items, bad, checks = shops.choose(text, items, bad, allow_api=False)
    assert bad == []
    assert sorted((i["name"], i["price"], i.get("source", "rule")) for i in items) == [
        ("광어", 35000, "rule"), ("농어", 28000, "llm"), ("참돔", 26000, "llm")]
    assert [c["kind"] for c in checks] == ["llm_missed"]


def test_llm_price_diff_is_reported(tmp_path, monkeypatch):
    import shops_llm

    text = "방어 kg 2.3만원 (8-10kg) 23000"
    cache = tmp_path / "llm_cache.json"
    cache.write_text(json.dumps({shops_llm.text_hash(text): {"model": "m", "at": "t", "items": [
        {"name": "방어", "price": 23000, "price_text": "23000", "line": text}]}}), encoding="utf-8")
    monkeypatch.setattr(shops_llm, "CACHE_FILE", cache)
    items, _, bad = shops.parse_message(text)
    items[0]["price"] = 24000  # 규칙 해석기가 다르게 읽었다고 치자
    items, bad, checks = shops.choose(text, items, bad, allow_api=False)
    assert [i["price"] for i in items] == [23000]
    assert checks == [{"kind": "price_diff", "line": text, "rule": 24000, "llm": 23000}]


def test_llm_three_digit_typo_and_lone_price_line():
    import shops_llm

    text = "시마아지(1.3k업다운)ㅡ350\n연어 최상급(6~8kg)\n‼️ 20.000원 ‼️"
    items = [
        {"name": "시마아지", "price": 35000, "price_text": "350", "line": "시마아지(1.3k업다운)ㅡ350"},
        {"name": "연어", "price": 20000, "price_text": "20.000원", "line": "연어 최상급(6~8kg)"},
    ]
    good = shops_llm.validate(items, text)
    assert [(i["name"], i.get("price_fixed")) for i in good] == [("시마아지", "350→35000"), ("연어", None)]


def test_won_price_with_dot_thousands_and_grade():
    # 참조은수산: 'SSS 이름 23.000원 (크기)' 형식, 🚫 는 품절
    text = ("*국내산*\n"
            "SSS 자연산 축양방어 23.000원 (8~10kg↕️) 정품 상태최강\n"
            "SS 완도전복 38.000원 (10~11미) 정품 상태최강\n"
            "🚫SS 참돔(통영) 27.000원 (2~2.4kg↕️)\n"
            "**일본산**\n"
            "SSSS 방어(일본산) 33.000원 (5.8~6.8kg↕️)정품 상태최강\n"
            "예시 잿방어.방어.대도미.대농어 202 등등\n")
    items, notes, bad = shops.parse_message(text)
    got = [(i["name"], i["price"], i["size_min"], i["size_max"], i["origin"], i.get("sold_out", False)) for i in items]
    assert got == [("방어", 23000, 8.0, 10.0, "국내산", False), ("전복", 38000, None, None, "국내산", False),
                   ("참돔", 27000, 2.0, 2.4, "국내산", True), ("방어", 33000, 5.8, 6.8, "일본산", False)]
    assert items[0]["detail"].startswith("SSS 자연산 축양") and bad == []


def test_lone_price_line_joins_previous_item():
    # 참조은수산 연어: 가격이 품목 줄 몇 줄 아래에 따로 적혀 있다
    text = ("🐥🐥🐥노르웨이🐥🐥🐥\n☆☆\n"
            "연어 최상급(6~8kg) !!전날주문받아요!!예약판매입니다. !!! 마리주문받습니다!!!\n"
            "《《《반마리는 전날매칭시 진행합니다》》》\n"
            "‼️‼️‼️ 20.000원‼️‼️‼️  \n")
    items, notes, bad = shops.parse_message(text)
    assert [(i["name"], i["price"], i["size_min"], i["size_max"], i["origin"]) for i in items] == [
        ("연어", 20000, 6.0, 8.0, "노르웨이산")]
    assert bad == []
    # 너무 멀리 떨어진 가격은 붙이지 않는다
    far = "연어(6~8kg) 예약\n가\n나\n다\n라\n20.000원\n"
    assert shops.parse_message(far)[0] == []


def test_blend_takes_names_from_llm_and_sizes_from_rules(tmp_path, monkeypatch):
    import shops_llm

    text = "국내산\n진도보리숭어1.2~1.5k ㅡ13000\n도미(2.3~2,4k)업ㅡ25000\n일산방어(7k업)ㅡ38000 ❌️"
    cache = tmp_path / "llm_cache.json"
    cache.write_text(json.dumps({shops_llm.text_hash(text): {"model": "m", "at": "t", "items": [
        {"name": "보리숭어", "detail": "진도", "origin": "진도", "price": 13000, "price_text": "13000",
         "line": "진도보리숭어1.2~1.5k ㅡ13000", "size_min": 1.2, "size_max": 1.2, "half": True},
        {"name": "도미", "price": 25000, "price_text": "25000", "line": "도미(2.3~2,4k)업ㅡ25000"},
    ]}}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(shops_llm, "CACHE_FILE", cache)
    items, _, bad = shops.parse_message(text)
    items, bad, checks = shops.choose(text, items, bad, allow_api=False)
    by = {i["name"]: i for i in items}
    assert by["보리숭어"]["detail"] == "진도" and by["보리숭어"]["origin"] == "국내산"
    assert (by["보리숭어"]["size_min"], by["보리숭어"]["size_max"], by["보리숭어"]["half"]) == (1.2, 1.5, False)
    assert (by["도미"]["size_min"], by["도미"]["size_max"]) == (2.3, 2.4)  # '2,4' 는 소수점
    assert by["방어"]["sold_out"] and [c["kind"] for c in checks] == ["llm_missed"]  # ❌ 는 품절


def test_build_uses_web_items_as_is(tmp_path, monkeypatch):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    msg = {"ts": "2026-12-16T07:10:00+09:00", "room": "nodosi.co.kr", "shop": "노도시", "text": "표", "hash": "w",
           "items": [{"name": "광어", "detail": "양식 제주", "price": 32000, "size_min": 2.0, "size_max": 2.0,
                      "half": False, "origin": "국내산", "source": "web", "note": "2kg 이상"}]}
    (inbox / "2026-12-16.jsonl").write_text(json.dumps(msg, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(shops, "INBOX_DIR", inbox)
    data = shops.build(datetime.date(2026, 12, 16))
    assert [(i["shop"], i["name"], i["species"], i["price"], i["source"]) for i in data["items"]] == [
        ("노도시", "광어", "넙치", 32000, "web")]


def test_partial_revision_does_not_sell_out_others():
    # 채팅으로 한 품목만 올린 글(partial)은 공지의 다른 품목을 완판으로 돌리지 않는다
    a = {"name": "방어", "detail": "", "price": 22000, "size_min": 9.0, "size_max": 9.0, "half": False,
         "origin": "국내산"}
    b = dict(a, name="참돔", price=20000, size_min=2.0, size_max=2.0)
    b2 = dict(b, price=18000)
    rows = shops.merge_revisions("2026-12-18", "가게", [("t1", [a, b]), ("t2", [b2], True)])
    got = {r["name"]: r for r in rows}
    assert not got["방어"].get("sold_out")
    assert got["참돔"]["price"] == 18000 and got["참돔"]["price_first"] == 20000
    rows = shops.merge_revisions("2026-12-18", "가게", [("t1", [a, b]), ("t2", [b2])])
    assert {r["name"]: r for r in rows}["방어"]["sold_out"]


def test_price_change_notice_is_not_an_item():
    # 윤호수산 12/24: 구역 제목에 인상 안내를 붙여 썼다. 1,500원짜리 품목이 아니고, 구역은 노르웨이로 바뀐다
    text = "###일본산###\n일산방어(6k)ㅡ42000\n###노르웨이## 내일부터1500원정도인상\n연어1k20000(6~7k사이)\n"
    items, notes, bad = shops.parse_message(text)
    assert [(i["name"], i["price"], i["origin"]) for i in items] == [
        ("방어", 42000, "일본산"), ("연어", 20000, "노르웨이산")]
    assert any("인상" in n for n in notes) and bad == []


def test_lowered_price_is_still_an_item():
    items, _, _ = shops.parse_message("***국내산***\n방어 28000원 인하 (8~10kg)\n")
    assert [(i["name"], i["price"]) for i in items] == [("방어", 28000)]


def _row(detail, price, size=(2.4, 2.8), name="참돔"):
    return {"name": name, "species": name, "detail": detail, "price": price, "size_min": size[0], "size_max": size[1],
            "half": False, "origin": "국내산"}


def test_merge_joins_same_item_with_reworded_detail():
    # Gemini 가 판마다 세부를 다르게 적어도 한 품목이다. 앞 표현이 가짜 완판으로 남지 않는다
    rows = shops.merge_revisions("2026-12-22", "참조은수산", [
        ("t1", [_row("SS 통영", 28000), _row("SSS 제주", 36000, name="넙치")]),
        ("t2", [_row("SS 정품 상태최강", 27000), _row("SSS 제주 정품", 36000, name="넙치")])])
    assert [(r["detail"], r["price"], r.get("sold_out"), r["ts"]) for r in rows] == [
        ("SS 통영", 27000, None, "t1"), ("SSS 제주", 36000, None, "t1")]
    assert rows[0]["price_first"] == 28000


def test_merge_keeps_different_grade_number_and_kind_apart():
    rows = shops.merge_revisions("2026-12-22", "가게", [
        ("t1", [_row("1번", 30000), _row("SS", 28000, (1, 2)), _row("양식", 20000, (3, 4))]),
        ("t2", [_row("2번", 30000), _row("SSS", 28000, (1, 2)), _row("자연산", 20000, (3, 4))])])
    assert len(rows) == 6 and sum(bool(r.get("sold_out")) for r in rows) == 3
