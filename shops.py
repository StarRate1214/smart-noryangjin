"""가게 시세 해석.

수집폰이 카카오톡 오픈채팅방에서 가게 계정의 시세표 메시지를 원문 그대로 data/shops/inbox/YYYY-MM-DD.jsonl 에
올린다(한 줄 = 메시지 하나: ts, room, shop, text, hash). 여기서는 그 원문에서 품목별로 어종,
산지 구분(국내산·일본산 등), 세부(축양·자연산·완도·1번 등), kg당 가격, 크기, 반 마리 가능 여부를 뽑아
data/shops/prices.json 으로 모은다.

가게마다 시세표 꼴이 조금씩 달라, 한 줄에 'kg 가격'이 있는 줄만 품목으로 보고 나머지 줄은 구역 제목(국내산·일본산)이나
앞 품목의 메모, 가게 공지로 다룬다. 가격을 못 읽은 줄은 버리지 않고 unparsed 에 남겨 규칙을 고칠 때 본다.
"""

import datetime
import json
import re
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INBOX_DIR = ROOT / "data" / "shops" / "inbox"
PRICES_FILE = ROOT / "data" / "shops" / "prices.json"
KEEP_DAYS = 60  # prices.json 에 남길 기간

# 구역 제목에 나오는 산지 구분. 앞에 있는 말이 먼저 걸린다
ORIGIN_GROUPS = [("국내산", "국내산"), ("국산", "국내산"), ("일본산", "일본산"), ("일본", "일본산"),
                 ("중국산", "중국산"), ("중국", "중국산"), ("노르웨이", "노르웨이산"), ("러시아", "러시아산"),
                 ("수입", "수입")]

# 가게에서 부르는 이름 → 시장 표기(pipeline.LABELS 의 반대 방향과 흔한 줄임말)
ALIASES = {
    "광어": "넙치", "도미": "참돔", "참도미": "참돔", "돌돔": "줄돔", "숭어": "감숭어", "킹크랩": "왕게",
    "히라스": "부시리", "시마아지": "흑점줄전갱이", "구문쟁이": "능성어", "이시가리": "줄가자미",
    "조피볼락": "우럭", "가숭어": "참숭어", "아나고": "붕장어", "하모": "갯장어", "오도리": "보리새우",
    "랍스터": "바다가재",
    "대방어": "방어", "중방어": "방어", "특방어": "방어", "잿방어": "잿방어",
}

# 'kg 2.3 만원', 'kg3.8만원', 'kg 23,000원', 'kg당 2만3천원', '2.3만/kg'
PRICE = re.compile(
    r"(?:kg\s*당?\s*(?P<a>\d+(?:[.,]\d+)*)\s*(?P<au>만\s*(?:\d+\s*천)?\s*원?|천\s*원|원)?"
    r"|(?P<b>\d+(?:[.,]\d+)*)\s*(?P<bu>만\s*(?:\d+\s*천)?\s*원?|천\s*원|원)\s*/\s*kg)",
    re.IGNORECASE,
)
# '(8.0-10.0kg)', '(600-700g)', '(2.0-2.4kg↕️)', '(1.5kg 내외)', '(3kg)'
SIZE = re.compile(
    r"(?P<lo>\d+(?:\.\d+)?)\s*(?P<lu>kg|g)?\s*(?:[-~∼]\s*(?P<hi>\d+(?:\.\d+)?))?\s*(?P<hu>kg|g)", re.IGNORECASE
)
# 괄호 줄이라도 작업비·손질비처럼 가게 전체에 걸린 안내는 공지로 둔다
SHOP_NOTE = re.compile(r"작업|손질|배송|택배|휴무|영업|/")
HALF = re.compile(r"반\s*/\s*반|반\s*마리|반반")
PAREN = re.compile(r"\(([^()]*)\)")


def clean(text):
    """이모지·장식 기호를 빼고 공백을 하나로 줄인다. 한글·영숫자·괄호·기본 문장부호는 남긴다."""
    text = unicodedata.normalize("NFKC", text)
    out = []
    for ch in text:
        cat = unicodedata.category(ch)
        if ch in "()/~-.,%:·+" or ch.isalnum() or ch.isspace() or "가" <= ch <= "힣":
            out.append(ch)
        elif cat.startswith("S") or cat in ("Mn", "Cf", "Co"):
            out.append(" ")  # 이모지, 화살표, 변형 선택자 등
        else:
            out.append(" ")
    return re.sub(r"\s+", " ", "".join(out)).strip()


def won(number, unit):
    """'2.3' + '만원' → 23000. 단위가 없으면 1,000 미만은 만원 단위로 본다(가게가 'kg 2.3'처럼 쓰는 경우)."""
    value = float(number.replace(",", ""))
    unit = (unit or "").replace(" ", "")
    if unit.startswith("만"):
        extra = re.search(r"(\d+)천", unit)
        return round(value * 10000 + (int(extra.group(1)) * 1000 if extra else 0))
    if unit.startswith("천"):
        return round(value * 1000)
    if unit == "원":
        return round(value)
    return round(value * 10000) if value < 1000 else round(value)


def to_kg(value, unit):
    return float(value) / 1000 if (unit or "kg").lower() == "g" else float(value)


def origin_group(line):
    for word, group in ORIGIN_GROUPS:
        if word in line:
            return group
    return None


def official_species(name):
    """품목 이름에서 시장 표기를 찾는다. '방 어' 처럼 띄어 쓴 이름도 붙여 본다."""
    compact = name.replace(" ", "")
    if compact in ALIASES:
        return ALIASES[compact]
    return compact or None


def parse_item(line):
    """'방어 (축양) kg 2.3 만원 (8.0-10.0kg)(반/반)' → 품목 하나. 가격이 없으면 None."""
    m = PRICE.search(line)
    if not m:
        return None
    price = won(m.group("a"), m.group("au")) if m.group("a") else won(m.group("b"), m.group("bu"))
    head, tail = line[: m.start()], line[m.end():]
    details = [d.strip() for d in PAREN.findall(head) if d.strip()]
    name = re.sub(r"\s+", " ", PAREN.sub(" ", head)).strip(" -:·")
    if name and all(len(tok) == 1 for tok in name.split()):
        name = name.replace(" ", "")  # '방 어' 처럼 글자 사이를 띄운 이름
    size_lo = size_hi = None
    for part in PAREN.findall(tail) + [tail]:
        s = SIZE.search(part)
        if s:
            lo_unit = s.group("lu") or s.group("hu")
            size_lo = round(to_kg(s.group("lo"), lo_unit), 3)
            size_hi = round(to_kg(s.group("hi"), s.group("hu")), 3) if s.group("hi") else size_lo
            break
    extra = [p.strip() for p in PAREN.findall(tail) if p.strip() and not SIZE.search(p) and not HALF.search(p)]
    return {
        "name": name,
        "species": official_species(name),
        "detail": " ".join(details + extra),
        "price": price,
        "size_min": size_lo,
        "size_max": size_hi,
        "half": bool(HALF.search(tail) or HALF.search(head)),
    }


def parse_message(text):
    """메시지 원문 → (품목 목록, 공지 목록, 못 읽은 줄 목록)."""
    items, notes, unparsed = [], [], []
    group = None
    for raw in text.splitlines():
        line = clean(raw)
        if not line:
            continue
        item = parse_item(line)
        if item:
            item["origin"] = group
            items.append(item)
            continue
        found = origin_group(line)
        if found and len(line) <= 12:  # '국내산', '일본산' 같은 짧은 구역 제목
            group = found
        elif line.startswith("(") and line.endswith(")") and items and not SHOP_NOTE.search(line):
            items[-1]["note"] = (items[-1].get("note", "") + " " + line[1:-1]).strip()  # 앞 품목의 메모
        elif "kg" in line.lower() or "만원" in line:
            unparsed.append(line)  # 가격처럼 보이는데 못 읽은 줄
        else:
            notes.append(line.strip("()"))
    return items, notes, unparsed


def read_inbox(since):
    messages = []
    for path in sorted(INBOX_DIR.glob("*.jsonl")):
        if path.stem < since:
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    messages.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return messages


def build(today=None):
    """inbox 의 최근 KEEP_DAYS 일 메시지를 해석해 prices.json 내용을 만든다."""
    today = today or datetime.date.today()
    since = (today - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    seen, rows, notices, unparsed = set(), [], [], []
    for msg in sorted(read_inbox(since), key=lambda m: m.get("ts", "")):
        key = msg.get("hash") or (msg.get("shop"), msg.get("text"))
        if key in seen or not msg.get("text"):
            continue
        seen.add(key)
        ts, shop = msg.get("ts", ""), msg.get("shop", "")
        items, notes, bad = parse_message(msg["text"])
        for item in items:
            rows.append({"date": ts[:10], "ts": ts, "shop": shop, **item})
        if notes:
            notices.append({"date": ts[:10], "ts": ts, "shop": shop, "notes": notes})
        unparsed += [{"ts": ts, "shop": shop, "line": line} for line in bad]
    return {"updated": today.isoformat(), "items": rows, "notices": notices, "unparsed": unparsed}


def main():
    data = build()
    PRICES_FILE.parent.mkdir(parents=True, exist_ok=True)
    PRICES_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"가게 시세: {len(data['items'])}개 품목, 못 읽은 줄 {len(data['unparsed'])}개")


if __name__ == "__main__":
    main()
