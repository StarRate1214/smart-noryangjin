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
    _, notes, bad = shops.parse_message("오늘 물건 좋습니다\n방어 kg 시세 문의")
    assert notes == ["오늘 물건 좋습니다"] and bad == ["방어 kg 시세 문의"]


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
