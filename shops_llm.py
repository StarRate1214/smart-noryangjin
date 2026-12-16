"""가게 시세표를 Gemini 로 읽는 주 해석기. 규칙 해석기(shops.parse_message)는 검사와 대체용이다.

- 결과는 (프롬프트 판 + 원문) hash 별로 data/shops/llm_cache.json 에 남긴다. 같은 원문은 다시 묻지 않으며,
  키가 없는 곳(GitHub Actions 등)에서도 캐시만으로 같은 prices.json 을 만든다.
- LLM 이 지어낸 값을 막으려고, 원문 줄과 가격 표기(그 줄이나 바로 아래 3줄 안)가 실제 원문에 있는 품목만 쓴다.
- 키: 환경 변수 GEMINI_API_KEY, 없으면 GEMINI_API_KEY_FILE 이 가리키는 파일. 둘 다 없으면 API 는 부르지 않는다.
"""

import datetime
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CACHE_FILE = ROOT / "data" / "shops" / "llm_cache.json"
# 앞 모델이 바쁘거나(429·503) 막히면 다음 모델로
MODELS = [m for m in os.environ.get("GEMINI_MODELS", "gemini-flash-latest,gemini-flash-lite-latest").split(",") if m]
API = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
TIMEOUT = 180
PAUSE = float(os.environ.get("GEMINI_PAUSE", "4"))  # 무료 등급 분당 한도를 넘지 않게 부른 뒤 쉰다
PROMPT_VERSION = "2"  # 프롬프트를 바꾸면 올린다(캐시를 새로 만든다)

PROMPT = """노량진 수산시장 가게의 시세표 원문이다. 가격이 적힌 품목을 빠짐없이 뽑아라.
- price: kg당(마리·팩 단위로만 적혔으면 그 단위) 원 단위 정수.
  '2.3만원'=23000, '35000'=35000, '23.000원'=23000, '1k20000'=1kg에 20000.
- price_text: 원문에 적힌 가격 표기 그대로(숫자 부분 포함). line: 그 품목 이름이 적힌 원문 한 줄 그대로.
  가격이 품목 줄 아래에 따로 한 줄로 적혀 있으면 line 은 품목 이름 줄, price_text 는 그 가격 줄의 표기다.
- 'ㅡ350'처럼 끝의 '00'을 빠뜨린 세 자리 가격은 ×100 해서 읽고(35000), price_text 는 '350' 으로 둔다.
- name: 어종 이름만(예: '방어', '참돔', '광어'). 산지·양식/자연산·축양·번호·등급(SSS 등)·품질(최상급 등)은 detail 로.
  띄어 쓴 이름('방 어')은 붙인다.
- origin: 구역 제목(국내산·일본산·중국산·노르웨이산 등) 또는 이름에 붙은 수입국. 제목이 없는 첫 구역은 국내산.
- size_min/size_max: kg. g 이면 kg 으로 바꾼다. 단위 없이 100 이상이면 g. 하나만 있으면 둘 다 같은 값.
- half: 반 마리 판매 가능 표시가 있으면 true. sold_out: 완판·품절·🚫 표시가 있으면 true. note: 그 밖의 짧은 메모.
- 택배비·손질비·포장비처럼 생선 시세가 아닌 가격은 넣지 마라. 원문에 없는 내용은 추측하지 마라.
원문:
"""

_STR = {"type": "STRING"}
SCHEMA = {
    "type": "OBJECT",
    "properties": {"items": {"type": "ARRAY", "items": {
        "type": "OBJECT",
        "properties": {
            "name": _STR, "detail": _STR, "origin": {"type": "STRING", "nullable": True},
            "price": {"type": "INTEGER"}, "price_text": _STR,
            "size_min": {"type": "NUMBER", "nullable": True}, "size_max": {"type": "NUMBER", "nullable": True},
            "half": {"type": "BOOLEAN"}, "sold_out": {"type": "BOOLEAN"}, "note": _STR, "line": _STR,
        },
        "required": ["name", "price", "price_text", "line"],
    }}},
    "required": ["items"],
}


def text_hash(text):
    return hashlib.sha1(("v%s\n%s" % (PROMPT_VERSION, text)).encode("utf-8")).hexdigest()


def load_cache():
    try:
        return json.loads(CACHE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_cache(cache):
    CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
    CACHE_FILE.write_text(json.dumps(cache, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")


def api_key():
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    path = os.environ.get("GEMINI_API_KEY_FILE", "")
    if not key and path and os.path.isfile(path):
        key = Path(path).read_text(encoding="utf-8").strip()
    return key


def call_gemini(text, key, model):
    body = {"contents": [{"parts": [{"text": PROMPT + text}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json", "responseSchema": SCHEMA}}
    req = urllib.request.Request(API % model, data=json.dumps(body).encode("utf-8"),
                                 headers={"x-goog-api-key": key, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        data = json.load(resp)
    parts = data["candidates"][0]["content"]["parts"]
    return json.loads(parts[0]["text"])["items"], data.get("modelVersion", model)


def _compact(s):
    return re.sub(r"\s+", "", s or "")


def _price_forms(price):
    man = price / 10000
    forms = {str(price), "{:,}".format(price), "{:,}".format(price).replace(",", ".")}
    forms.add(("%.2f" % man).rstrip("0").rstrip("."))
    forms.add("%.1f" % man)
    return forms


def validate(items, text):
    """원문에 그 줄이 있고, 가격 표기가 그 줄이나 바로 아래 3줄 안에 있는 품목만 남긴다.
    'ㅡ350'처럼 세 자리로 적힌 가격을 ×100 으로 읽은 것은 price_fixed 를 붙여 남긴다."""
    lines = [_compact(row) for row in text.splitlines() if row.strip()]
    good = []
    for it in items:
        line, ptext, price = _compact(it.get("line")), _compact(it.get("price_text")), it.get("price")
        if not line or not ptext or not isinstance(price, int) or not 1000 <= price <= 1000000:
            continue
        at = next((i for i, row in enumerate(lines) if line in row), None)
        if at is None:
            continue
        near = next((row for row in lines[at:at + 4] if ptext in row), None)
        if near is None:
            continue
        if any(f in ptext for f in _price_forms(price)) and any(f in near for f in _price_forms(price)):
            good.append(it)
        elif re.fullmatch(r"\D*(\d{3})\D*", ptext) and price == int(re.search(r"\d{3}", ptext).group()) * 100:
            good.append(dict(it, price_fixed="%s→%d" % (re.search(r"\d{3}", ptext).group(), price)))
    return good


def parse(text, allow_api=True, log=print):
    """시세표 원문 → 검증된 품목 목록(shops.parse_item 과 같은 꼴). 캐시에 없고 API 를 못 부르면 None."""
    cache = load_cache()
    h = text_hash(text)
    entry = cache.get(h)
    if entry is None:
        key = api_key() if allow_api else ""
        if not key:
            return None
        raw = None
        for model in MODELS:
            try:
                raw, model = call_gemini(text, key, model)
                break
            except urllib.error.HTTPError as e:  # 키가 메시지에 섞이지 않게 상태 코드만 남긴다
                log("Gemini %s 실패: HTTP %d" % (model, e.code))
            except (urllib.error.URLError, OSError, ValueError, KeyError, IndexError) as e:
                log("Gemini %s 실패: %s" % (model, type(e).__name__))
        if raw is None:
            return None
        time.sleep(PAUSE)
        entry = {"model": model, "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                 "items": raw}
        cache[h] = entry
        save_cache(cache)
    return validate(entry["items"], text)
