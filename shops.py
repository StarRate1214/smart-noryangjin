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
TEST_NAME = re.compile(r"테스트|test", re.IGNORECASE)

# 구역 제목에 나오는 산지 구분. 앞에 있는 말이 먼저 걸린다
# '중국산'에 '국산'이 들어 있으므로 중국을 국산보다 먼저 본다
ORIGIN_GROUPS = [("중국산", "중국산"), ("중국", "중국산"), ("국내산", "국내산"), ("국산", "국내산"),
                 ("일본산", "일본산"), ("일본", "일본산"), ("노르웨이", "노르웨이산"), ("러시아", "러시아산"),
                 ("수입", "수입")]

# 가게에서 부르는 이름 → 시장 표기(pipeline.LABELS 의 반대 방향과 흔한 줄임말)
ALIASES = {
    "광어": "넙치", "도미": "참돔", "참도미": "참돔", "돌돔": "줄돔", "숭어": "감숭어", "킹크랩": "왕게",
    "히라스": "부시리", "시마아지": "흑점줄전갱이", "구문쟁이": "능성어", "이시가리": "줄가자미",
    "조피볼락": "우럭", "가숭어": "참숭어", "아나고": "붕장어", "하모": "갯장어", "오도리": "보리새우",
    "랍스터": "바다가재",
    "대방어": "방어", "중방어": "방어", "특방어": "방어", "잿방어": "잿방어",
}

# 'kg 2.3 만원', 'kg3.8만원', 'kg 23,000원', 'kg당 2만3천원', '2.3만/kg', '1k20000'(1kg에 20,000원)
PRICE = re.compile(
    r"(?:kg\s*당?\s*(?P<a>\d+(?:[.,]\d+)*)\s*(?P<au>만\s*(?:\d+\s*천)?\s*원?|천\s*원|원)?"
    r"|(?P<b>\d+(?:[.,]\d+)*)\s*(?P<bu>만\s*(?:\d+\s*천)?\s*원?|천\s*원|원)\s*/\s*kg"
    r"|(?<![\d.])1\s*kg?\s*(?P<c>\d{4,6}|\d{1,3}(?:,\d{3})+)\s*원?)",
    re.IGNORECASE,
)
# '양식제주광어(2.3k)업다운ㅡ35000'처럼 kg 표시 없이 줄 끝 쪽에 'ㅡ 가격'만 쓰는 가게.
# NFKC 를 거치면 'ㅡ'(U+3161)는 'ᅳ'(U+1173)가 된다. 4자리 이상 숫자만 가격으로 본다(크기·수량과 헷갈리지 않게)
# '도미3k업다운28000', '감성돔(1.5~1.7k)업28000'처럼 '업·다운' 바로 뒤에 대시 없이 가격을 붙이기도 한다
DASH_PRICE = re.compile(
    r"(?:(?:업\s*다운|업|다운|엡)\s*[ㅡᅳ\-—–=:]*|[ㅡᅳ\-—–=:]+)\s*(?P<d>\d{4,6}|\d{1,3}(?:,\d{3})+)\s*원?")
# '방어 23.000원 (8~10kg)'처럼 kg 표시 없이 'N원'만 쓰는 가게(점을 천 단위 구분으로 쓰기도 한다).
# 1,000원 단위 구분(23.000, 23,000)이나 4~6자리 숫자만 가격으로 본다
WON_PRICE = re.compile(r"(?<![\d.,])(?P<e>\d{1,3}(?:[.,]\d{3})+|\d{4,6})\s*원(?!\s*/)")
# 품목 줄과 떨어져 혼자 적힌 가격 줄('‼️ 20.000원 ‼️'). 바로 앞 몇 줄 안의 못 읽은 품목 줄에 붙여 읽는다
LONE_PRICE = re.compile(r"^\s*(?:\d{1,3}(?:[.,]\d{3})+|\d{4,6})\s*원\s*$")
LONE_PRICE_REACH = 3  # 품목 줄에서 가격 줄까지 사이에 낄 수 있는 줄 수
# 이름 앞의 상품 등급 표시('SSS 광어', 'SS 참돔')
GRADE = re.compile(r"^(?P<g>S{1,5}\+?|A{1,3})\s+(?=[가-힣])")
# 'ㅡ350'처럼 끝의 '00'을 빠뜨린 세 자리 가격(35000 의 오타). ×100 으로 읽고 price_fixed 에 남긴다
DASH_TYPO = re.compile(r"[ㅡᅳ]\s*(?P<d>[1-9]\d{2})(?![\d.,])\s*원?")
# 괄호 없이 이름에 붙여 쓴 크기: '농어2.8k', '광어. 2.1~2.3k', '도미2.k~2.5k', '붉바리500~400g', '잿방어 3다운'
NAME_SIZE = re.compile(
    r"[\s.]*(?P<lo>\d+(?:\.\d*)?)\s*(?P<lu>kg|k|g)?\s*(?:[-~∼]\s*(?P<hi>\d+(?:\.\d*)?)\s*(?P<hu>kg|k|g)?)?"
    r"\s*(?P<ud>업\s*다운|업|다운|엡)?",
    re.IGNORECASE,
)
# 단위 없이 숫자만 쓴 괄호 크기: '(600~700)', '(1.2~1.4)', '(8~9)', '(800)', '(1.2)'
BARE_SIZE = re.compile(r"^\s*(?P<lo>\d+(?:\.\d+)?)\s*(?:[-~∼]\s*(?P<hi>\d+(?:\.\d+)?))?\s*(?:업\s*다운|업|다운)?\s*$")
# 가격처럼 보이는데 못 읽은 줄: 'ㅡ350', '2.3k ...' 같은 것
PRICE_LIKE = re.compile(r"[ㅡᅳ]\s*\d|\d\s*k(?![a-z])", re.IGNORECASE)
# '(8.0-10.0kg)', '(600-700g)', '(2.0-2.4kg↕️)', '(1.5kg 내외)', '(3kg)'
# '(2.3k)', '(2~2.2k)'처럼 kg을 k로만 쓰는 가게도 있다
SIZE = re.compile(
    r"(?P<lo>\d+(?:\.\d+)?)\s*(?P<lu>kg|k(?![a-z])|g)?\s*(?:[-~∼]\s*(?P<hi>\d+(?:\.\d+)?))?\s*"
    r"(?P<hu>kg|k(?![a-z])|g)",
    re.IGNORECASE,
)
# 괄호 줄이라도 작업비·손질비처럼 가게 전체에 걸린 안내는 공지로 둔다
SHOP_NOTE = re.compile(r"작업|손질|배송|택배|휴무|영업|/")
HALF = re.compile(r"반\s*/\s*반|반\s*마리|반반")
SOLD_OUT = re.compile(r"완판|품절|매진|소진")
# 이름 앞에 붙여 쓰는 양식·자연산 구분과 산지. 떼어 세부로 옮긴다('양식제주광어' → 광어, 세부 '양식 제주')
NAME_PREFIXES = ["자연산", "자연", "양식", "축양", "국산", "국내산", "일산", "일본산", "중국산", "노르웨이",
                 "제주", "완도", "통영", "거제", "여수", "남해", "동해", "서해", "포항", "태안", "강원", "부산", "목포"]
PREFIX_ORIGIN = {"국산": "국내산", "국내산": "국내산", "일산": "일본산", "일본산": "일본산", "중국산": "중국산",
                 "노르웨이": "노르웨이산"}
# 국내 산지 이름이 붙으면 구역 제목이 없어도 국내산으로 본다
DOMESTIC_PLACES = {"제주", "완도", "통영", "거제", "여수", "남해", "동해", "서해", "포항", "태안", "강원", "부산",
                   "목포"}
# 시세표 머리의 열 이름 줄('(원산지. 무게. kg단가)')
COLUMN_HEAD = re.compile(r"원산지.*(?:무게|단가)|품목.*단가")
# 구역 아래 '없음', '아 ~~없다' 같은 줄은 버린다
NOTHING = re.compile(r"^\W*(?:\S{0,3}\s*)?[~\s]*없(?:음|다|어요|습니다)\W*$")
# 품목 이름 뒤 '1번', '2번' 같은 번호는 세부로 옮긴다
NUMBERED = re.compile(r"\s*(\d+\s*번)$")
# 크기 뒤에 붙는 '(마리)'는 반 마리가 안 된다는 뜻이다
WHOLE_ONLY = re.compile(r"^(?:한\s*)?마리$")
PAREN = re.compile(r"\(([^()]*)\)")
# '노르웨이 내일부터1500원정도인상'처럼 얼마 오르고 내린다는 안내. 품목 가격이 아니다.
# '방어 28000원 인하'는 내린 값 자체일 수 있어 5,000원 미만만 안내로 본다
PRICE_CHANGE = re.compile(
    r"(?<![\d.,])(?P<n>\d{1,2}[.,]?\d{3}|\d{3})\s*원?\s*(?:정도|가량|씩)?\s*(?:인상|인하|상승|하락)")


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
    text = re.sub(r"\s+", " ", "".join(out)).strip()
    # '2.3~2,4k'처럼 소수점을 쉼표로 쓴 크기(쉼표 뒤 숫자가 하나뿐이면 천 단위 구분이 아니다)
    return re.sub(r"(?<=\d),(?=\d(?!\d))", ".", text)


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


def size_range(lo, lu, hi, hu):
    """크기 범위를 kg 으로. 단위가 빠진 쪽은 다른 쪽 단위를 따르되, 100 이상이면 g 으로 본다('800~1k', '600~700')."""
    def one(value, unit, other):
        unit = (unit or other or "").lower()
        if not unit:
            unit = "g" if float(value) >= 100 else "kg"
        elif unit != "g" and float(value) >= 100:
            unit = "g"
        return round(to_kg(value, "g" if unit == "g" else "kg"), 3)

    lo = lo.rstrip(".")
    a = one(lo, lu, hu)
    b = one(hi.rstrip("."), hu, lu) if hi else a
    return (a, b) if a <= b else (b, a)


def split_prefixes(name):
    """'양식제주광어' → ('광어', ['양식', '제주'], None), '일산방어' → ('방어', [], '일본산')."""
    words, origin = [], None
    changed = True
    while changed:
        changed = False
        for word in NAME_PREFIXES:
            rest = name[len(word):].lstrip()
            if name.startswith(word) and len(rest) >= 1 and rest != name:
                if word in PREFIX_ORIGIN:
                    origin = PREFIX_ORIGIN[word]
                else:
                    words.append(word)
                name, changed = rest, True
                break
    return name, words, origin


def price_change(line):
    m = PRICE_CHANGE.search(line)
    return bool(m) and int(re.sub(r"[.,]", "", m.group("n"))) < 5000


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
    fixed = None  # 세 자리 오타 가격을 고쳐 읽었으면 '350→35000'
    grade = GRADE.match(line)
    if grade:
        line = line[grade.end():]
    m = PRICE.search(line)
    if m:
        if m.group("a"):
            price = won(m.group("a"), m.group("au"))
        elif m.group("b"):
            price = won(m.group("b"), m.group("bu"))
        else:
            price = won(m.group("c"), "원")
    else:
        m = DASH_PRICE.search(line)
        if not m:
            w = WON_PRICE.search(line)
            if w and re.search(r"[가-힣]", line[: w.start()]):
                m = w
        if not m:
            m = DASH_TYPO.search(line)
            if m:
                fixed = "%s→%d" % (m.group("d"), int(m.group("d")) * 100)
        if not m or not re.search(r"[가-힣]", line[: m.start()]):
            return None
        if m.re is WON_PRICE:
            price = int(re.sub(r"[.,]", "", m.group("e")))
        else:
            price = int(m.group("d")) * 100 if fixed else won(m.group("d"), "원")
        if fixed and not 5000 <= price <= 300000:
            return None
    # '잿방어 3다운ㅡ38000'처럼 '업·다운'이 가격 쪽에 붙으면 이름 끝 숫자가 크기다
    updown = "d" in m.re.groupindex and bool(re.match(r"\s*(?:업|다운|엡)", m.group(0)))
    head, tail = line[: m.start()], line[m.end():]
    # 크기는 이름 쪽 괄호('광어(2.3k)', '붉바리(600~700)')에 있기도 하다
    head_parens = PAREN.findall(head)
    head_sizes = [d for d in head_parens if SIZE.search(d)]
    head_bare = [d for d in head_parens if not SIZE.search(d) and BARE_SIZE.match(d)]
    details = [d.strip() for d in head_parens if d.strip() and not SIZE.search(d) and not BARE_SIZE.match(d)]
    name = re.sub(r"\s+", " ", PAREN.sub(" ", head)).strip(" -:·")
    if name and all(len(tok) == 1 for tok in name.split()):
        name = name.replace(" ", "")  # '방 어' 처럼 글자 사이를 띄운 이름
    # 괄호 없이 이름에 붙인 크기('농어2.8k업')는 떼어 크기로 쓰고, 그 뒤 말('동해 소방어')은 세부로 옮긴다
    name_size = None
    for s in NAME_SIZE.finditer(name):
        unit_ok = s.group("lu") or s.group("hu") or s.group("ud") or (updown and s.end() == len(name))
        if unit_ok and re.search(r"[가-힣]", name[: s.start()]):
            name_size = size_range(s.group("lo"), s.group("lu"), s.group("hi"), s.group("hu"))
            after = name[s.end():].strip(" .-:·")
            name = name[: s.start()].strip(" .-:·")
            if after:
                details.append(after)
            break
    name = name.strip(" .")
    number = NUMBERED.search(name)
    if number and len(name) > len(number.group(0)):
        details.insert(0, number.group(1).replace(" ", ""))
        name = name[: number.start()].strip()
    quality = re.search(r"\s+(최상급|상급|특상|특품|정품)$", name)  # '연어 최상급' → 이름 '연어', 세부 '최상급'
    if quality:
        details.insert(0, quality.group(1))
        name = name[: quality.start()]
    name, prefixes, name_origin = split_prefixes(name)
    details = prefixes + details
    if grade:
        details.insert(0, grade.group("g"))
    size_lo = size_hi = None
    if name_size:
        size_lo, size_hi = name_size
    else:
        for part in head_sizes + PAREN.findall(tail) + [tail]:
            s = SIZE.search(part)
            if s:
                size_lo, size_hi = size_range(s.group("lo"), s.group("lu"), s.group("hi"), s.group("hu"))
                break
        else:
            if head_bare:
                b = BARE_SIZE.match(head_bare[0])
                size_lo, size_hi = size_range(b.group("lo"), None, b.group("hi"), None)
    parens = [p.strip() for p in PAREN.findall(tail) if p.strip()]
    extra = [p for p in parens if not SIZE.search(p) and not HALF.search(p) and not WHOLE_ONLY.match(p)]
    # 괄호 밖 꼬리('2마리있음. 완판', '10시전에주문주세요')는 메모로 남긴다
    rest = re.sub(r"\s+", " ", PAREN.sub(" ", tail)).strip(" .,-:·/")
    rest = re.sub(r"^업\s*다운\s*", "", rest)
    if SIZE.fullmatch(rest.strip()):
        rest = ""
    item = {
        "name": name,
        "species": official_species(name),
        "detail": " ".join(details + extra),
        "price": price,
        "size_min": size_lo,
        "size_max": size_hi,
        "half": bool(HALF.search(tail) or HALF.search(head)),
    }
    if name_origin:
        item["origin_hint"] = name_origin
    elif DOMESTIC_PLACES & set(prefixes):
        item["origin_hint"] = "국내산"
    if SOLD_OUT.search(tail):
        item["sold_out"] = True
    if fixed:
        item["price_fixed"] = fixed
    if rest:
        item["note"] = rest
    return item


def parse_message(text):
    """메시지 원문 → (품목 목록, 공지 목록, 못 읽은 줄 목록)."""
    items, notes, unparsed = [], [], []
    group = None
    headed = False
    pending = None  # (못 읽은 품목 줄, 그 뒤로 지난 줄 수): 따로 적힌 가격 줄을 기다린다
    for raw in text.splitlines():
        line = clean(raw)
        if not line:
            continue
        if price_change(line):
            # 구역 제목에 붙여 쓴 안내면('###노르웨이## 내일부터…') 구역은 바꾼다
            found = origin_group(line) if raw.lstrip().startswith(("#", "*", "●", "○", "■")) else None
            if found:
                group, headed = found, True
            notes.append(line.strip("()"))
            continue
        if pending and LONE_PRICE.match(line):
            # 가격은 이름·크기 괄호 바로 뒤에 끼워 넣는다('연어 최상급(6~8kg) 20.000원 전날주문...')
            cut = pending[0].find(")") + 1 or len(pending[0])
            joined = parse_item("%s %s %s" % (pending[0][:cut], line.strip(), pending[0][cut:]))
            if joined:
                unparsed.remove(pending[0])
                joined["origin"] = joined.pop("origin_hint", None) or group
                joined["_line"] = pending[0]
                items.append(joined)
                pending = None
                continue
        if pending:
            pending = (pending[0], pending[1] + 1) if pending[1] < LONE_PRICE_REACH else None
        item = parse_item(line)
        if item:
            if "🚫" in raw or "❌" in raw:  # 품절 표시를 이모지로 하는 가게(참조은수산 🚫, 윤호수산 ❌)
                item["sold_out"] = True
            item["origin"] = item.pop("origin_hint", None) or group
            item["_line"] = line  # LLM 결과와 맞춰 볼 때 쓴다(build 가 지운다)
            items.append(item)
            continue
        if NOTHING.match(line) or COLUMN_HEAD.search(line):
            continue
        found = origin_group(line)
        if found and len(line) <= 12:  # '국내산', '일본산' 같은 짧은 구역 제목
            if not headed and found != "국내산":
                # 첫 구역 제목이 '중국산'·'일본산'이면 그 위 제목 없는 품목들은 국내산이다
                for it in items:
                    if it["origin"] is None:
                        it["origin"] = "국내산"
            group, headed = found, True
        elif line.startswith("(") and line.endswith(")") and items and not SHOP_NOTE.search(line):
            items[-1]["note"] = (items[-1].get("note", "") + " " + line[1:-1]).strip()  # 앞 품목의 메모
        elif re.search(r"\d", line) and ("kg" in line.lower() or "만원" in line or PRICE_LIKE.search(line)):
            unparsed.append(line)  # 가격처럼 보이는데 못 읽은 줄
            pending = (line, 0)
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


def item_key(item):
    return (item["name"], item["detail"], item["size_min"], item["size_max"], item.get("origin"))


# 이것이 서로 다르면 크기·산지가 같아도 다른 품목이다: 등급, 번호, 양식·자연산·축양
MARKS = [re.compile(r"(?<![A-Za-z])(?:S{1,5}|A{1,3})(?![A-Za-z])"), re.compile(r"\d+번"),
         re.compile(r"자연산|양식|축양")]


def same_item(a, b):
    """세부 표현만 다른 같은 품목인가. Gemini 는 같은 줄의 세부를 판마다 조금씩 다르게 적는다('SS 통영' / 'SS 정품')."""
    if any(a.get(k) != b.get(k) for k in ("species", "origin", "size_min", "size_max")):
        return False
    for mark in MARKS:
        x, y = set(mark.findall(a["detail"])), set(mark.findall(b["detail"]))
        if x and y and not (x <= y or y <= x):
            return False
    return True


def match_keys(items, merged):
    """이번 판 품목마다 앞 판의 어느 품목인지 key 를 정한다. 세부까지 같은 것을 먼저 잇고, 남은 것은 same_item 으로
    잇는다(값이 같은 것 먼저, 값이 다르면 후보가 하나뿐일 때만). 이을 것이 없으면 새 품목이다."""
    keys = [item_key(i) if item_key(i) in merged else None for i in items]
    free = [k for k in merged if k not in keys]
    for same_price in (True, False):
        for n, item in enumerate(items):
            if keys[n] is not None:
                continue
            found = [k for k in free if same_item(item, merged[k])]
            if same_price:
                found = [k for k in found if merged[k]["price"] == item["price"]]
            elif len(found) > 1 or sum(k is None and same_item(item, i) for k, i in zip(keys, items)) > 1:
                continue
            if found:
                keys[n] = found[0]
                free.remove(found[0])
    return [k if k is not None else item_key(i) for k, i in zip(keys, items)]


def merge_revisions(date, shop, revisions):
    """같은 날 같은 가게의 시세표 여러 판(수집폰이 공지를 매시간 다시 읽은 것)을 합친다.

    가격 기록은 지우지 않는다. 품목은 처음 본 시각(ts)을 두고, 나중 판에서 '완판'이 붙거나 줄이 빠지면
    sold_out 과 그 시각(sold_out_at)을 남긴다. 다시 나타나면 sold_out 을 푼다.
    가격이 바뀌면 처음 값을 price_first 로 둔다.
    revisions 의 원소는 (ts, items) 또는 (ts, items, partial). partial 판(채팅으로 몇 품목만 올린 글)은
    품목을 더하거나 고치기만 하고, 거기 없는 품목을 완판으로 돌리지 않는다.
    """
    merged = {}
    for rev in revisions:
        ts, items = rev[0], rev[1]
        partial = len(rev) > 2 and rev[2]
        if not items:
            continue  # 해석된 품목이 없는 판으로 전체를 소진 처리하지 않는다
        present = set()
        for key, item in zip(match_keys(items, merged), items):
            present.add(key)
            row = merged.get(key)
            if row is not None:
                item = dict(item, detail=row["detail"])  # 세부는 처음 읽은 표현으로 둔다
            if row is None:
                row = merged[key] = {"date": date, "ts": ts, "shop": shop, **item}
                if item.get("sold_out"):
                    row["sold_out_at"] = ts
                continue
            first = row.get("price_first", row["price"])
            sold_at = row.get("sold_out_at") if row.get("sold_out") else None
            row = merged[key] = {"date": date, "ts": row["ts"], "shop": shop, **item}
            if first != item["price"]:
                row["price_first"] = first
            if item.get("sold_out"):
                row["sold_out_at"] = sold_at or ts
        for key, row in merged.items():
            if partial:
                break
            if key not in present and not row.get("sold_out"):
                row["sold_out"], row["sold_out_at"] = True, ts
                row["note"] = (row.get("note", "") + " 공지에서 빠짐").strip()
        if len(revisions) > 1:
            for row in merged.values():
                row["updated"] = ts
    return list(merged.values())


KST = datetime.timezone(datetime.timedelta(hours=9))


def from_llm(item):
    """shops_llm 결과 한 품목 → parse_item 과 같은 꼴."""
    name = re.sub(r"\s+", "", item.get("name") or "")
    row = {
        "name": name,
        "species": official_species(name),
        "detail": " ".join((item.get("detail") or "").replace(",", " ").split()),
        "price": item["price"],
        "size_min": item.get("size_min"),
        "size_max": item.get("size_max") if item.get("size_max") is not None else item.get("size_min"),
        "half": bool(item.get("half")),
        "origin": item.get("origin") or None,
        "source": "llm",
    }
    if row["size_min"] is None:
        row["size_min"] = row["size_max"]
    # 세부는 짧게: 괄호 안 설명('(엄청통통하고 좋아요)')은 메모로 옮긴다
    extra = re.findall(r"\(([^()]*)\)", row["detail"])
    if extra:
        row["detail"] = " ".join(re.sub(r"\([^()]*\)", " ", row["detail"]).split())
        item = dict(item, note=" ".join([(item.get("note") or "").strip()] + extra).strip())
    if item.get("sold_out"):
        row["sold_out"] = True
    if item.get("price_fixed"):
        row["price_fixed"] = item["price_fixed"]
    if (item.get("note") or "").strip():
        row["note"] = item["note"].strip()
    return row


def _squash(s):
    return re.sub(r"\s+", "", clean(s or ""))


LLM_ORIGINS = {"국산": "국내산", "국내": "국내산", "일본": "일본산", "일산": "일본산", "중국": "중국산",
               "노르웨이": "노르웨이산", "러시아": "러시아산"}


def llm_origin(value):
    """Gemini 가 준 원산지를 규칙 해석기와 같은 말로. 국내 지명('완도')이면 국내산."""
    v = re.sub(r"\s+", "", value or "")
    if not v:
        return None
    if v in DOMESTIC_PLACES or v in {"진도", "보령", "서산", "인천", "강릉"}:
        return "국내산"
    return LLM_ORIGINS.get(v, v)


def blend(rule, ai):
    """같은 줄을 두 해석기가 모두 읽었을 때 항목별로 더 믿을 만한 쪽을 쓴다.
    Gemini: 이름·어종·세부(이름 정리를 잘한다), 메모. 규칙: 원산지·크기·반 마리(Gemini 가 지어내곤 한다).
    품절은 어느 한쪽이라도 보면 품절. 가격은 둘이 다르면 Gemini 값(choose 가 검사 결과로 남긴다)."""
    row = dict(rule)
    row.update(name=ai["name"] or rule["name"], species=ai["species"] or rule["species"],
               detail=ai["detail"] or rule["detail"], price=ai["price"], source="llm")
    if rule.get("origin") is None:
        row["origin"] = ai.get("origin")
    if rule.get("size_min") is None:
        row["size_min"], row["size_max"] = ai.get("size_min"), ai.get("size_max")
    if ai.get("sold_out"):
        row["sold_out"] = True
    if ai.get("note") and not rule.get("note"):
        row["note"] = ai["note"]
    if ai.get("price_fixed"):
        row["price_fixed"] = ai["price_fixed"]
    return row


def choose(text, items, bad, allow_api):
    """Gemini 결과를 주로 쓰고 규칙 해석기 결과로 검사한다. (품목, 못 읽은 줄, 검사 결과)를 돌려준다.

    - Gemini 결과가 없으면(키·캐시 없음, 실패) 규칙 해석기 결과를 그대로 쓴다.
    - 두 해석기가 같은 줄을 읽었으면 blend 로 항목별로 합친다. 가격이 다르면 'price_diff' 로 남긴다.
    - Gemini 만 읽은 줄은 Gemini 결과를 쓴다(원산지는 규칙 해석기 말로 맞춘다).
    - 규칙 해석기만 읽은 줄은 그 결과를 쓰고 'llm_missed' 로 남긴다(검증에서 빠진 품목도 여기로 온다).
    """
    import shops_llm  # 필요할 때만

    llm = shops_llm.parse(text, allow_api=allow_api)
    if llm is None:
        return items, bad, []
    rows = []
    for i in llm:
        if price_change(clean(i.get("line") or "")):
            continue
        row = from_llm(i)
        row["origin"] = llm_origin(row["origin"])
        row["_line"] = _squash(i["line"])
        rows.append(row)
    checks, used = [], set()

    def match(rule_line):
        r = _squash(rule_line)
        return [n for n, x in enumerate(rows)
                if x["_line"] == r or (len(x["_line"]) >= 4 and (x["_line"] in r or r in x["_line"]))]

    out = []
    for item in items:
        same = [n for n in match(item["_line"]) if n not in used]
        # 줄이 달리 잡혔어도(따로 적힌 가격 줄 등) 같은 어종·가격·원산지이고 다른 규칙 줄에 안 맞으면 같은 품목
        if not same:
            same = [n for n, x in enumerate(rows) if n not in used and x["price"] == item["price"]
                    and x["species"] == item["species"] and x.get("origin") == item.get("origin")
                    and not any(_squash(r["_line"]) == x["_line"] for r in items)]
        if not same:
            out.append(item)
            checks.append({"kind": "llm_missed", "line": item["_line"], "rule": item["price"]})
            continue
        pick = next((n for n in same if rows[n]["price"] == item["price"]), same[0])
        used.add(pick)
        if rows[pick]["price"] != item["price"]:
            checks.append({"kind": "price_diff", "line": item["_line"], "rule": item["price"],
                           "llm": rows[pick]["price"]})
        out.append(blend(item, rows[pick]))
    out += [x for n, x in enumerate(rows) if n not in used]
    covered = {x["_line"] for x in rows}
    bad = [b for b in bad if not any(c in _squash(b) or _squash(b) in c for c in covered if len(c) >= 4)]
    return out, bad, checks


def build(today=None, allow_api=False):
    """inbox 의 최근 KEEP_DAYS 일 메시지를 해석해 prices.json 내용을 만든다.

    품목은 Gemini 결과(캐시 data/shops/llm_cache.json)를 주로 쓰고 규칙 해석기로 검사한다(choose).
    allow_api 이고 키가 있으면 캐시에 없는 것만 Gemini 에 묻는다. 없으면 규칙 해석기 결과를 쓴다.
    """
    today = today or datetime.datetime.now(KST).date()
    since = (today - datetime.timedelta(days=KEEP_DAYS)).isoformat()
    seen, groups, rows, notices, unparsed, checks = set(), {}, [], [], [], []
    received = {}  # 가게별로 수집폰이 마지막으로 메시지를 올린 시각(같은 내용을 다시 올린 것도 센다)
    for msg in sorted(read_inbox(since), key=lambda m: m.get("ts", "")):
        if TEST_NAME.search(msg.get("shop", "")) or TEST_NAME.search(msg.get("room", "")):
            continue  # 수집폰을 시험할 때 올린 메시지
        if msg.get("shop") and msg.get("ts"):
            received[msg["shop"]] = max(received.get(msg["shop"], ""), msg["ts"])
        key = msg.get("hash") or (msg.get("shop"), msg.get("text"))
        if key in seen or not msg.get("text"):
            continue
        seen.add(key)
        ts, shop = msg.get("ts", ""), msg.get("shop", "")
        if isinstance(msg.get("items"), list):  # 웹 시세(노도시): 표에서 바로 만든 품목이라 해석하지 않는다
            items = [dict(i, species=official_species(i["name"])) for i in msg["items"]]
            notes, bad, found = [], [], []
        else:
            items, notes, bad = parse_message(msg["text"])
            items, bad, found = choose(msg["text"], items, bad, allow_api)
        for item in items:
            item.pop("_line", None)
        groups.setdefault((ts[:10], shop), []).append((ts, items, notes, bad, found, bool(msg.get("partial"))))
    for (date, shop), revs in groups.items():
        rows += merge_revisions(date, shop, [(ts, items, part) for ts, items, _, _, _, part in revs])
        full = [r for r in revs if not r[5]] or revs
        ts, _, notes, bad, found, _ = full[-1]  # 공지·못 읽은 줄·검사 결과는 마지막 (전체) 판 것만
        if notes:
            notices.append({"date": date, "ts": ts, "shop": shop, "notes": notes})
        unparsed += [{"ts": ts, "shop": shop, "line": line} for line in bad]
        checks += [dict(c, ts=ts, shop=shop) for c in found]
    return {"updated": today.isoformat(), "received": dict(sorted(received.items())),
            "items": rows, "notices": notices, "unparsed": unparsed, "checks": checks}


def main():
    import os

    data = build(allow_api=os.environ.get("SHOPS_LLM", "") == "1")
    PRICES_FILE.parent.mkdir(parents=True, exist_ok=True)
    PRICES_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"가게 시세: {len(data['items'])}개 품목, 못 읽은 줄 {len(data['unparsed'])}개")


if __name__ == "__main__":
    main()
