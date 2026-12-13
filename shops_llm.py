"""규칙 해석기(shops.parse_message)가 못 읽은 시세표를 Gemini 로 읽는 보조 해석기.

- 결과는 원문 hash 별로 data/shops/llm_cache.json 에 남긴다. 같은 원문은 다시 묻지 않으며,
  키가 없는 곳(GitHub Actions 등)에서도 캐시만으로 같은 prices.json 을 만든다.
- LLM 이 지어낸 값을 막으려고, 가격 표기와 원문 줄이 실제 원문에 있는 품목만 쓴다.
- 키: 환경 변수 GEMINI_API_KEY, 없으면 GEMINI_API_KEY_FILE 이 가리키는 파일. 둘 다 없으면 API 는 부르지 않는다.
"""

import datetime
import hashlib
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CACHE_FILE = ROOT / "data" / "shops" / "llm_cache.json"
# 앞 모델이 바쁘거나(429·503) 막히면 다음 모델로
MODELS = [m for m in os.environ.get("GEMINI_MODELS", "gemini-flash-latest,gemini-flash-lite-latest").split(",") if m]
API = "https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent"
TIMEOUT = 180

PROMPT = """노량진 수산시장 가게의 시세표 원문이다. kg당 가격이 적힌 품목만 뽑아라.
- price: kg당 원 단위 정수. '2.3만원'=23000, '35000'=35000, '1k20000'=1kg에 20000.
- price_text: 원문에 적힌 가격 표기 그대로. line: 그 품목이 적힌 원문 한 줄 그대로.
- name: 어종 이름만(산지·양식/자연산·번호는 detail 로).
- origin: 구역 제목(국내산·일본산·중국산·노르웨이산 등). 제목이 없는 첫 구역은 국내산.
- size_min/size_max: kg. g 이면 kg 으로 바꾼다. 단위 없이 100 이상이면 g.
- half: 반 마리 판매 가능 표시가 있으면 true. sold_out: 완판·품절 표시가 있으면 true. note: 그 밖의 짧은 메모.
- 가격이 오타처럼 보이면(예: 'ㅡ350') 그 품목은 넣지 마라. 원문에 없는 내용은 추측하지 마라.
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
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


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
    forms = {str(price), "{:,}".format(price)}
    forms.add(("%.2f" % man).rstrip("0").rstrip("."))
    forms.add("%.1f" % man)
    return forms


def validate(items, text):
    """원문에 그 줄과 가격 표기가 실제로 있는 품목만 남긴다."""
    src = _compact(text)
    good = []
    for it in items:
        line, ptext, price = _compact(it.get("line")), _compact(it.get("price_text")), it.get("price")
        if not line or line not in src or not isinstance(price, int) or not 1000 <= price <= 1000000:
            continue
        if not ptext or ptext not in line or not any(f in line for f in _price_forms(price)):
            continue
        good.append(it)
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
        entry = {"model": model, "at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                 "items": raw}
        cache[h] = entry
        save_cache(cache)
    return validate(entry["items"], text)
