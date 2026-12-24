"""가게 시세 알림: data/shops/prices.json 을 보고 살 만한 품목이 나오면 ntfy 로 보낸다.

실행:
    python shop_alerts.py            # 오늘 알림을 판정해 출력만 한다
    python shop_alerts.py --send     # NTFY_TOPIC 으로 보내고 data/shops/alerts_sent.json 에 기록한다

알림 종류(설정은 alerts.json 의 shop, 형식 검사는 alerts.py):
    목표가  정해 둔 어종·산지가 kg당 목표 가격 이하로 나왔을 때
    인하    같은 가게가 같은 품목(어종·산지·양식 구분·크기)을 직전 시세보다 N% 이상 내렸을 때
    재입고  며칠 동안 어느 가게에도 없던 어종·산지가 다시 나왔을 때. 목표가·관심 어종으로 정한 것은
            남겨 둔 시세(shops.KEEP_DAYS)에 아예 없다가 나와도, 목표가보다 비싸도 알린다
수집폰이 시세를 매시간 올리므로 한 번에 걸린 것은 메시지 하나로 묶고, 밤에는 미뤘다가 아침에 보낸다.
"""

import datetime
import json
import os
import sys
import urllib.parse

import alerts
import pipeline
import shops

SENT_FILE = shops.ROOT / "data" / "shops" / "alerts_sent.json"
QUIET_FROM, QUIET_TO = 23, 7  # KST. 이 사이에 걸린 것은 기록하지 않고 두어 아침 실행에서 보낸다
REPEAT_DAYS = 7   # 같은 가게·품목의 목표가 알림은 값이 더 내리지 않으면 이 기간에 다시 보내지 않는다
DROP_BASE_DAYS = 7  # 이보다 오래된 시세와는 견주지 않는다
MAX_DROP = 60     # %. 이보다 크게 내린 것은 잘못 읽은 값이거나 파는 단위가 달라진 것으로 보고 뺀다
MAX_LINES = 12
FARM_WORDS = ("자연", "축양", "양식")
KIND_NAMES = {"target": "목표가", "drop": "인하", "restock": "재입고"}


def days_before(date, days):
    return (datetime.date.fromisoformat(date) - datetime.timedelta(days=days)).isoformat()


def was_available(item):
    """처음 올라올 때부터 완판이던 품목은 살 수 있었던 것이 아니다."""
    return not (item.get("sold_out") and item.get("sold_out_at", item["ts"]) == item["ts"])


def same_kind(item):
    """가격을 견줄 수 있는 품목끼리 같은 값. 번호('1번')는 날마다 다른 크기에 붙어 쓰지 않는다."""
    text = f"{item['name']} {item.get('detail') or ''}"
    farm = next((w for w in FARM_WORDS if w in text), "")
    return item["shop"], item["species"], item.get("origin"), farm, "필렛" in text


def size_range(item):
    low = item.get("size_min")
    return (low, item.get("size_max") or low) if low else None


def sizes_overlap(a, b):
    x, y = size_range(a), size_range(b)
    if not x or not y:
        return x == y and a.get("detail") == b.get("detail")
    return max(x[0], y[0]) <= min(x[1], y[1])


def middle(item):
    size = size_range(item)
    return sum(size) / 2 if size else 0


def previous_price(item, items):
    """직전 시세. 오늘 안에서 값을 내렸으면 처음 값, 아니면 이 품목이 있던 가장 최근 날의 크기가 가장 비슷한 값."""
    if (item.get("price_first") or 0) > item["price"]:
        return item["price_first"]
    oldest = days_before(item["date"], DROP_BASE_DAYS)
    past = [p for p in items if oldest <= p["date"] < item["date"] and same_kind(p) == same_kind(item)
            and sizes_overlap(p, item)]
    if not past:
        return None
    last = max(p["date"] for p in past)
    return min((p for p in past if p["date"] == last), key=lambda p: abs(middle(p) - middle(item)))["price"]


def wanted(item, species):
    return not species or item["species"] in species


def find_targets(config, today_items):
    for target in config["targets"]:
        for item in today_items:
            if item["species"] != target["species"] or item["price"] > target["max_price"]:
                continue
            if target.get("origin") and item.get("origin") != target["origin"]:
                continue
            yield {"kind": "target", "item": item, "why": f"목표 {target['max_price']:,}원 이하"}


def find_drops(config, today_items, items):
    for item in today_items:
        before = previous_price(item, items) if wanted(item, config["species"]) else None
        if not before:
            continue
        cut = (before - item["price"]) * 100 / before  # 1 - 비율로 셈하면 딱 10% 내린 값이 소수 오차로 빠진다
        if config["drop"]["pct"] <= cut <= MAX_DROP:
            yield {"kind": "drop", "item": item, "why": f"{before:,}원에서 {cut:.0f}% 내림"}


def is_picked(item, config):
    """사용자가 목표가나 관심 어종으로 직접 고른 품목."""
    return item["species"] in config["species"] or any(
        t["species"] == item["species"] and t.get("origin") in (None, "", item.get("origin"))
        for t in config["targets"])


def find_restocks(config, today_items, items, today):
    groups = {}
    for item in today_items:
        if wanted(item, config["species"]) or is_picked(item, config):
            groups.setdefault((item["species"], item.get("origin")), []).append(item)
    for (species, origin), now in groups.items():
        seen = [i["date"] for i in items if i["date"] < today and i["species"] == species
                and i.get("origin") == origin and was_available(i)]
        if seen:
            last = max(seen)
            gap = (datetime.date.fromisoformat(today) - datetime.date.fromisoformat(last)).days
            if gap <= config["restock"]["days"]:
                continue
            why = f"{gap}일 만에 나옴"
        elif is_picked(now[0], config):
            last, why = days_before(today, shops.KEEP_DAYS), f"{shops.KEEP_DAYS}일 넘게 없다가 나옴"
        else:
            continue  # 고르지 않은 어종은 처음 보는 이름일 때 알리지 않는다(표기만 달라진 일이 많다)
        # 그 사이 시세를 안 올린(못 모은) 가게라면 없었는지 알 수 없다. 다른 품목은 올렸던 가게만 센다
        shops_now = {i["shop"] for i in now}
        posted = {(i["shop"], i["date"]) for i in items if last < i["date"] < today and i["shop"] in shops_now}
        known = [i for i in now if sum(shop == i["shop"] for shop, _ in posted) >= 2]
        if known:
            yield {"kind": "restock", "item": min(known, key=lambda i: i["price"]), "why": why}


def evaluate(config, items, today):
    """오늘 살 수 있는 품목에서 걸린 알림. 한 가게의 같은 어종·산지는 종류마다 가장 싼 것 하나만 둔다."""
    if not config["enabled"]:
        return []
    items = [i for i in items if i.get("price")]
    today_items = [i for i in items if i["date"] == today and not i.get("sold_out")]
    found = list(find_targets(config, today_items))
    if config["drop"]["enabled"]:
        found += find_drops(config, today_items, items)
    if config["restock"]["enabled"]:
        found += find_restocks(config, today_items, items, today)
    best = {}
    for alert in found:
        key = alert["kind"], alert["item"]["shop"], alert["item"]["species"], alert["item"].get("origin")
        if key not in best or alert["item"]["price"] < best[key]["item"]["price"]:
            best[key] = alert
    # 목표가에 걸린 품목이 값도 내렸거나 오랜만에 나왔으면 한 줄로 합친다
    out = []
    for (kind, *where), alert in best.items():
        target = best.get(("target", *where))
        if kind != "target" and target and target["item"] is alert["item"]:
            target["why"] += f", {alert['why']}"
        else:
            out.append(alert)
    order = list(KIND_NAMES)
    return sorted(out, key=lambda a: (order.index(a["kind"]), a["item"]["species"], a["item"]["price"]))


def record(alert, today):
    item = alert["item"]
    return {"date": today, "kind": alert["kind"], "shop": item["shop"], "species": item["species"],
            "origin": item.get("origin"), "price": item["price"]}


def already_sent(alert, sent, today, restock_days):
    new = record(alert, today)
    keep = {"target": REPEAT_DAYS, "drop": 0, "restock": restock_days}[alert["kind"]]
    since = days_before(today, keep)
    for old in sent:
        if old["date"] < since or any(old[k] != new[k] for k in ("kind", "species", "origin")):
            continue
        if alert["kind"] == "restock" or (old["shop"] == new["shop"] and old["price"] <= new["price"]):
            return True
    return False


def species_name(item):
    return pipeline.DISPLAY_NAMES.get(item["species"], item["name"])


def describe(alert):
    item = alert["item"]
    size = size_range(item)
    text = f"{size[0]:g}~{size[1]:g}kg" if size and size[0] != size[1] else f"{size[0]:g}kg" if size else ""
    where = ", ".join(x for x in (item["shop"], text) if x)
    name = " ".join(x for x in (species_name(item), item.get("origin")) if x)
    return f"[{KIND_NAMES[alert['kind']]}] {name} {item['price']:,}원/kg ({where}) · {alert['why']}"


def shops_link(page, found):
    """알림을 누르면 가게 시세 탭을 연다. 한 어종뿐이면 그 어종만 보인다."""
    if not page:
        return None
    species = {a["item"]["species"] for a in found}
    query = "?" + urllib.parse.urlencode({"species": species.pop()}, quote_via=urllib.parse.quote) \
        if len(species) == 1 else ""
    return f"{page.split('#')[0]}#shops{query}"


def load_sent():
    return json.loads(SENT_FILE.read_text(encoding="utf-8")) if SENT_FILE.exists() else []


def save_sent(sent, today):
    since = days_before(today, 35)  # 재입고 기준(최대 30일)보다 길게 둔다
    rows = [r for r in sent if r["date"] >= since]
    SENT_FILE.parent.mkdir(parents=True, exist_ok=True)
    SENT_FILE.write_text(json.dumps(rows, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")


def is_quiet(now):
    return now.hour >= QUIET_FROM or now.hour < QUIET_TO


def run(send_now=False, now=None):
    now = now or datetime.datetime.now(shops.KST)
    today = now.date().isoformat()
    config = alerts.normalize_shop(alerts.load_config().get("shop"))
    items = json.loads(shops.PRICES_FILE.read_text(encoding="utf-8"))["items"]
    sent = load_sent()
    found = [a for a in evaluate(config, items, today)
             if not already_sent(a, sent, today, config["restock"]["days"])]
    lines = [describe(a) for a in found]
    print("\n".join(lines))
    print(f"{today}: 새 가게 시세 알림 {len(found)}건")
    if not found or not send_now:
        return found
    if is_quiet(now):
        print(f"밤({QUIET_FROM}시~{QUIET_TO}시)이라 아침에 보냅니다")
        return found
    topic = os.environ.get("NTFY_TOPIC")
    if not topic:
        print("NTFY_TOPIC 이 없어 보내지 않습니다")
        return found
    shown = lines[:MAX_LINES] + ([f"그 밖에 {len(lines) - MAX_LINES}건"] if len(lines) > MAX_LINES else [])
    alerts.publish(topic, f"가게 시세 알림 {len(found)}건", "\n".join(shown), ["fish"],
                   shops_link(alerts.page_url(), found))
    save_sent(sent + [record(a, today) for a in found], today)
    return found


if __name__ == "__main__":
    run(send_now="--send" in sys.argv)
