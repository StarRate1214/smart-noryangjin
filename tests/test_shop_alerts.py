import datetime
import json

import pytest

import alerts
import shop_alerts
import shops

TODAY = "2026-12-24"


def item(date=TODAY, price=30000, **kw):
    row = {"date": date, "ts": f"{date}T08:00:00+09:00", "shop": "가게가", "name": "방어", "species": "방어",
           "detail": "", "price": price, "size_min": 6.0, "size_max": 7.0, "origin": "일본산"}
    row.update(kw)
    return row


def config(**kw):
    return alerts.normalize_shop({"drop": {"enabled": False}, "restock": {"enabled": False}, **kw})


def fired(cfg, items):
    return [(a["kind"], a["item"]["shop"], a["item"]["price"]) for a in shop_alerts.evaluate(cfg, items, TODAY)]


def test_target_matches_species_origin_and_price():
    cfg = config(targets=[{"species": "방어", "origin": "일본산", "max_price": 33000}])
    items = [item(price=33000), item(price=31000), item(shop="가게나", price=34000),
             item(shop="가게다", price=20000, origin="국내산"), item(shop="가게라", price=20000, sold_out=True),
             item(date="2026-12-23", shop="가게마", price=20000)]
    assert fired(cfg, items) == [("target", "가게가", 31000)]  # 같은 가게는 가장 싼 것 하나
    any_origin = config(targets=[{"species": "방어", "origin": "", "max_price": 33000}])
    assert ("target", "가게다", 20000) in fired(any_origin, items)
    assert fired({**cfg, "enabled": False}, items) == []


@pytest.mark.parametrize("before,now,hit", [
    ({"price": 30000}, {"price": 27000}, True),
    ({"price": 30000}, {"price": 28000}, False),                               # 7% 만 내림
    ({"price": 30000}, {"price": 3000}, False),                                # 잘못 읽은 값으로 본다
    ({"price": 30000, "size_min": 9.0, "size_max": 10.0}, {"price": 25000}, False),  # 크기가 다름
    ({"price": 30000, "shop": "가게나"}, {"price": 25000}, False),
    ({"price": 30000, "detail": "자연산"}, {"price": 25000, "detail": "축양"}, False),
    ({"price": 30000, "date": "2026-12-10"}, {"price": 25000}, False),         # 너무 오래된 시세
])
def test_drop_compares_the_same_offer(before, now, hit):
    cfg = config(drop={"enabled": True, "pct": 10})
    rows = [item(**{"date": "2026-12-23", **before}), item(**now)]
    assert bool(fired(cfg, rows)) is hit


def test_drop_uses_first_price_of_the_day_and_species_filter():
    rows = [item(price=25000, price_first=30000)]
    assert fired(config(drop={"enabled": True, "pct": 10}), rows) == [("drop", "가게가", 25000)]
    assert fired(config(drop={"enabled": True, "pct": 10}, species=["넙치"]), rows) == []


def test_restock_needs_a_gap_the_shop_was_posting_through():
    cfg = config(restock={"enabled": True, "days": 5})
    rows = [item(date="2026-12-10"), item()]
    posting = [item(date=f"2026-12-{d}", species="넙치", name="광어") for d in (18, 20)]
    assert fired(cfg, rows + posting) == [("restock", "가게가", 30000)]
    assert fired(cfg, rows) == []                                   # 그 사이 시세를 못 모은 가게
    assert fired(cfg, posting + [item()]) == []                     # 처음 보는 어종
    recent = [item(date="2026-12-20", shop="가게나")]
    assert fired(cfg, rows + posting + recent) == []                # 다른 가게에 있었다


def test_picked_species_restocks_at_any_price_after_a_long_absence():
    restock = {"enabled": True, "days": 5}
    posting = [item(date=f"2026-12-{d}", species="넙치", name="광어") for d in (18, 20)]
    rows = posting + [item(species="잿방어", name="잿방어", price=38000)]
    target = {"species": "잿방어", "origin": "", "max_price": 30000}
    assert fired(config(restock=restock), rows) == []  # 고르지 않은 처음 보는 어종
    (alert,) = shop_alerts.evaluate(config(restock=restock, targets=[target]), rows, TODAY)
    assert alert["kind"] == "restock" and "38,000원/kg" in shop_alerts.describe(alert)
    assert fired(config(restock=restock, targets=[{**target, "origin": "국내산"}]), rows) == []
    assert fired(config(restock=restock, species=["잿방어"]), rows) == [("restock", "가게가", 38000)]
    # 관심 어종을 따로 정해도 목표가 어종의 재입고는 본다
    assert fired(config(restock=restock, species=["넙치"], targets=[target]), rows) == [("restock", "가게가", 38000)]
    # 다음 날에도 있으면 재입고가 아니다
    yesterday = [item(date="2026-12-23", species="잿방어", name="잿방어", price=38000)]
    assert fired(config(restock=restock, targets=[target]), rows + yesterday) == []
    # 목표가 이하로 다시 나오면 한 줄로 합친다
    cheap = posting + [item(species="잿방어", name="잿방어", price=28000)]
    (alert,) = shop_alerts.evaluate(config(restock=restock, targets=[target]), cheap, TODAY)
    assert alert["kind"] == "target" and "없다가 나옴" in alert["why"]


def run_at(monkeypatch, tmp_path, rows, hour, cfg):
    sent = []
    monkeypatch.setattr(shops, "PRICES_FILE", tmp_path / "prices.json")
    monkeypatch.setattr(shop_alerts, "SENT_FILE", tmp_path / "sent.json")
    monkeypatch.setattr(alerts, "load_config", lambda: {"shop": cfg})
    monkeypatch.setattr(alerts, "publish", lambda *a: sent.append(a))
    monkeypatch.setenv("NTFY_TOPIC", "topic")
    monkeypatch.setenv("PAGE_URL", "https://example.com/")
    (tmp_path / "prices.json").write_text(json.dumps({"items": rows}), encoding="utf-8")
    shop_alerts.run(send_now=True, now=datetime.datetime(2026, 12, 24, hour, tzinfo=shops.KST))
    return sent


def test_run_bundles_once_waits_for_morning_and_repeats_only_when_cheaper(monkeypatch, tmp_path):
    cfg = config(targets=[{"species": "방어", "origin": "일본산", "max_price": 33000}])
    rows = [item(), item(shop="가게나", price=32000)]
    assert run_at(monkeypatch, tmp_path, rows, 5, cfg) == []        # 밤에는 미룬다
    (message,) = run_at(monkeypatch, tmp_path, rows, 7, cfg)
    assert message[1] == "가게 시세 알림 2건" and message[2].count("\n") == 1
    assert "[목표가] 방어 일본산 30,000원/kg (가게가, 6~7kg) · 목표 33,000원 이하" in message[2]
    assert message[4] == "https://example.com/#shops?species=%EB%B0%A9%EC%96%B4"
    assert run_at(monkeypatch, tmp_path, rows, 8, cfg) == []        # 같은 값은 다시 보내지 않는다
    (again,) = run_at(monkeypatch, tmp_path, [item(price=29000), rows[1]], 9, cfg)
    assert again[1] == "가게 시세 알림 1건" and "29,000원" in again[2]


def test_failed_send_is_not_recorded(monkeypatch, tmp_path):
    cfg = config(targets=[{"species": "방어", "origin": "", "max_price": 33000}])

    def boom(*_):
        raise RuntimeError("ntfy")

    run_at(monkeypatch, tmp_path, [], 9, cfg)
    monkeypatch.setattr(alerts, "publish", boom)
    (tmp_path / "prices.json").write_text(json.dumps({"items": [item()]}), encoding="utf-8")
    with pytest.raises(RuntimeError):
        shop_alerts.run(send_now=True, now=datetime.datetime(2026, 12, 24, 9, tzinfo=shops.KST))
    assert not (tmp_path / "sent.json").exists()


def test_old_config_gets_defaults_and_bad_values_are_reported():
    assert alerts.normalize_shop(None) == alerts.SHOP_DEFAULT
    assert alerts.validate({"rules": []}) == []
    bad = {"rules": [], "shop": {"targets": [{"species": "", "origin": "달나라", "max_price": 0}], "drop": {"pct": 0},
                                 "restock": {"days": 99}}}
    assert len(alerts.validate(bad)) == 5
