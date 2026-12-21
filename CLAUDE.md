# smart-noryangjin 작업 규칙

이 저장소에서 일하는 모든 Claude 세션(수집폰 shopbot 포함)이 따른다.

## push 전 검사 (필수)

처음 한 번만 훅을 켠다.

```sh
git config core.hooksPath .githooks
python3 -m pip install -r requirements.txt -r requirements-dev.txt
```

이후 `git push`를 하면 `.githooks/pre-push`가 CI의 'lint + unit + data'와 같은 검사(`ruff check .`, `pytest -m "not browser"`)를 돌리고, 실패하면 push를 막는다. 자료(`data/` 아래)만 바뀐 push는 검사를 건너뛴다.

- 훅이 막으면 오류를 고친 뒤 다시 push한다. `git push --no-verify`로 건너뛰지 않는다.
- 훅을 켜지 않은 환경이라면 push 전에 직접 `ruff check .`와 `pytest -m "not browser"`를 돌려 둘 다 통과한 것을 확인한다.
- 한 줄은 120자 이하(ruff E501). 이름이 `l`, `O`, `I`인 변수는 쓰지 않는다(E741).

## 코드와 자료를 나눠 올린다

- 자료 커밋: `data/shops/` 아래(inbox, prices.json, status.json, llm_cache.json)만 바꾼 커밋은 main에 바로 올려도 된다. CI는 이런 커밋에서 돌지 않는다.
- 코드 커밋: `*.py`, `templates/`, `tests/`, `.github/` 등을 바꾸면 main에 바로 올리지 않고 `claude/` 아래 브랜치에서 PR을 연다. CI(lint + unit + data, browser smoke)가 통과한 뒤 머지한다.
- 화면(templates/dashboard.html)을 바꾸면 그 동작을 확인하는 `tests/test_page.py` 테스트도 같이 고친다. 테스트 기대값을 고치지 않은 화면 변경은 browser smoke를 깨뜨린다.
- 한 커밋에 코드와 자료를 섞지 않는다.

## 그 밖에

- 강제 push(`--force`)와 main 기록 다시 쓰기는 하지 않는다.
- 비밀값(토큰, API 키)은 저장소에 넣지 않는다. 수집폰의 토큰은 `~/.config/shopbot/` 아래에만 둔다.
- main CI가 실패하면 다른 코드 작업보다 먼저 원인을 고친다. 실패한 채로 두면 린트 단계에서 멈춰 browser smoke가 돌지 않아, 다른 실패가 가려진다.
