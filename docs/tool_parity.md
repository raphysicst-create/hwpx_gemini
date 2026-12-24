# 도구 대응표

이 저장소의 도구가 (1) 이 공개판을 떼어 온 첫 MCP 판(도구 5개, 파일을 base64로 주고받던 판)과 (2) 원작
[hwpxskill](https://github.com/Canine89/hwpxskill) 스크립트가 하던 일을 어디서 하는지 적는다.
빠진 것은 "빠짐"으로 적고 이유를 붙인다. 시험은 `tests/test_file_tools.py`(흐름), `tests/test_inputs.py`(남용 거부).

## 1. 첫 MCP 판 도구 입력 칸 → 이 저장소

| 첫 판 도구 · 칸 | 이 저장소 도구 · 칸 | 비고 |
|---|---|---|
| `create_hwpx` · `template` | 빠짐 | 새로 만들기는 계획(안) 한 종류만 둔다(이 저장소의 정한 범위). 계획(안)은 `compose_hwpx` |
| `create_hwpx` · `title` | `compose_hwpx` · `title` | |
| `create_hwpx` · `slot_values` | `compose_hwpx` → `edit_hwpx` · `hwpx_link` + `slot_values` | 만든 링크를 그대로 넣어 고친다 |
| `create_hwpx` · `replacements` | `compose_hwpx` → `edit_hwpx` · `hwpx_link` + `replacements` | 위와 같음 |
| `create_hwpx` · `allow_over_budget` | `edit_hwpx` · `allow_over_budget` | |
| `extract_text` · `hwpx_base64` | `read_hwpx` · `hwpx_base64` (또는 `hwpx_link` · `hwpx_path`) | |
| `extract_text` · `format` (plain·markdown) | `read_hwpx` · `format` (plain·markdown·structure) | structure는 원작 `analyze_template.py` 출력(새로 더함) |
| `extract_text` · `include_tables` | `read_hwpx` · `include_tables` | 기본 참(첫 판과 같음) |
| `get_slots` · `hwpx_base64` | `slots_hwpx` · `hwpx_base64` (또는 `hwpx_link` · `hwpx_path`) | |
| `get_slots` · `include_empty_cells` | `slots_hwpx` · `include_empty_cells` | |
| `edit_hwpx` · `hwpx_base64` | `edit_hwpx` · `hwpx_base64` (또는 `hwpx_link` · `hwpx_path`) | |
| `edit_hwpx` · `slot_values` | `edit_hwpx` · `slot_values` | 키 꼴 같음(`p:<번호>`, `cell:<표>:<줄>:<칸>`) |
| `edit_hwpx` · `replacements` | `edit_hwpx` · `replacements` | 막는 조건 같음(옛 글 2자 이상, 새 글 안에 옛 글 없음, 늘어나는 양 상한). 늘어나는 양은 첫 판처럼 hp:t 글을 한 번씩 세어 잰다(표 칸 글 포함, 시험 `tests/test_inputs.py`) |
| `edit_hwpx` · `allow_over_budget` | `edit_hwpx` · `allow_over_budget` | 넘친 자리는 `notes`로 알린다 |
| `check_hwpx` · `hwpx_base64` | `check_hwpx` · `hwpx_base64` (또는 `hwpx_link` · `hwpx_path`) | |
| `check_hwpx` · `reference_base64` | `check_hwpx` · `reference_base64` (또는 `reference_link` · `reference_path`) | page_guard 비교 |
| `check_hwpx` · `gonmun_lint` | `check_hwpx` · `gonmun_lint` | 원작 문서 문체 검사. 골라 쓰는 항목(기본 거짓) |

첫 판에 없던 칸: `edit_hwpx` · `fields`(누름틀·이름표 옆 빈칸 채우기)와 `slots_hwpx` 결과의 `fields`(그 이름 목록. 문서가 너무 크면 `fields_not_listed`로 이유), `read_hwpx` 결과의 `to_fill_blanks`(안내 한 줄). 시험 `tests/test_fields.py`, `tests/test_labels.py`, `tests/test_blank_limits.py`, `tests/test_name_clock.py`.
`slots_hwpx`의 빈 표 칸 `max_chars`는 0이 아니라 칸 크기로 어림한 글자 수다(원작은 0).

빠진 칸: 1개(`create_hwpx` · `template`, 이유 위).

결과 칸: 첫 판은 늘 `hwpx_base64`로 돌려줬다. 이 저장소는 `download_url`(링크)을 주고, base64로 받은 파일을 고친 결과처럼
링크로 다시 만들 수 없는 경우와 `return_base64: true`일 때 `hwpx_base64`를 준다(README "받은 파일 고치기").

## 2. 원작 스크립트가 하던 일 → 이 저장소

| 원작 스크립트 · 하는 일 | 이 저장소 | 비고 |
|---|---|---|
| `text_extract.py` 글 뽑기(plain·markdown·표 포함) | `read_hwpx` | 스크립트 원작 그대로 |
| `analyze_template.py` 구조 분석(글꼴·테두리·글자/문단 모양·쪽·본문) | `read_hwpx` · `format: structure` | 스크립트 원작 그대로 |
| `analyze_template.py --extract-header/--extract-section`(XML 파일로 꺼내기) | 빠짐 | 서버는 파일을 남기지 않는다. 사람이 XML을 손으로 고치는 길이라 MCP 도구의 일이 아니다(아래 `office/`와 같은 이유) |
| `hwpx_slots.py` 자리 뽑기 | `slots_hwpx` | |
| `edit_hwpx.py --slot/--slot-json/--paragraph/--cell` | `edit_hwpx` · `slot_values` | 문단·칸 지정은 자리 키로 한다(`p:<번호>` = `--paragraph`, `cell:…` = `--cell`) |
| `edit_hwpx.py --replace` | `edit_hwpx` · `replacements` · `changes` | 원작은 차례로 두 번 바꿨다. 이 저장소는 한 번만 훑고, 숫자의 일부('25명' 속 '5명')는 바꾸지 않으며, 모든 구역을 고친다(시험 `tests/test_edit_engine.py`) |
| `edit_hwpx.py --allow-over-budget` | `edit_hwpx` · `allow_over_budget` | |
| `edit_hwpx.py --max-hangul-run`(붙여 쓴 한글 상한) | 고정값 24(원작 기본값) | 칸을 두지 않았다: 바꿀 일이 드물고, 칸이 늘면 AI가 잘못 채울 곳이 는다 |
| `fix_namespaces.py` | `compose_hwpx`·`edit_hwpx` 안에서 늘 | |
| `finalize_hwpx.py --strip-linesegarray` | `edit_hwpx` 안에서 늘 | 원작 순서 그대로(고치기 → 네임스페이스 → 줄 배치 캐시 제거) |
| `finalize_hwpx.py --layout`, `validate.py --layout` | `edit_hwpx`·`check_hwpx`의 `validate.layout_warnings` | |
| `validate.py` | `edit_hwpx`·`check_hwpx`의 `validate` | `compose_hwpx`는 통과 못 하면 링크를 주지 않는다 |
| `page_guard.py`(문단·쪽 나눔·표 수·표 모양, 글자 예산) | `edit_hwpx`의 `page_guard`(원본과 비교), `check_hwpx` · `reference_*` | 원작 README의 양식 편집 조합(`--skip-text-drift --no-strict-paragraph-budget`)과 같은 비교: 문단·쪽 나눔·표 수·표 모양, 표 칸과 표 밖 문단의 글자 예산(문단 예산은 R3에서 원작대로 되살림, 시험 `tests/test_checks.py`) |
| `page_guard.py --write-structure`(구조 지문 저장·비교) | 빠짐 | 첫 MCP 판 기록에 원작 함수가 XML 주석이 든 문서에서 멈춘다고 되어 있어 넣지 않았다(이 판에서 다시 재 보지는 않음). 표 모양·개수 비교는 위 page_guard가 한다 |
| `content_guard.py` 금지·필수 낱말(`forbid`·`require`) | `check_hwpx` · `forbid` · `require` | 스크립트 원작 그대로 |
| `content_guard.py` 자리표시 찾기(○○, `{{…}}`, TODO 등) | `check_hwpx` · `check_placeholders`(기본 참) | `{{…}}`·`<<…>>` 두 규칙만 같은 답을 내는 선형 방법으로 돌린다(아래 3절) |
| `content_guard.py --max-unchanged-ratio`(원본과 같은 줄 비율) | `check_hwpx` · `max_unchanged_ratio` + `reference_*` | |
| `content_guard.py` 정규식(`forbid_regex`·`require_regex`, 규칙 파일의 `placeholder_regex`) | 빠짐(자리표시는 원작 기본 꼴만 `check_placeholders`로) | 남이 보낸 정규식을 서버에서 돌리면 한 요청으로 서버를 오래 붙잡을 수 있다(정규식 폭주). 낱말 목록으로 대신한다 |
| `gonmun_lint.py` 문서 문체 검사 | `check_hwpx` · `gonmun_lint` | 스크립트의 규칙 원작 그대로. 글은 `text_extract`로 뽑아 넣는다(원작의 정규식 글 뽑기 대신). 규칙 하나(`MONEY_CHEONWON`)만 같은 일치를 내는 선형 정규식으로 돌린다(아래 3절) |
| `build_hwpx.py`(바탕 서식 + 본문으로 묶기) | `compose_hwpx` 안에서 | 바탕 서식은 `base` 하나 |
| `create_document.py`, `templates/` 다른 서식(보고서·회의록·제안서 등) | 빠짐 | 새로 만들기는 계획(안) 한 종류만 둔다(정한 범위) |
| `office/pack.py`·`office/unpack.py`(XML 폴더로 풀고 다시 묶기) | 빠짐 | 사람이 XML 파일을 직접 고칠 때 쓰는 파일 작업이다. 서버는 파일을 남기지 않고, 양식 그대로 고치기는 `edit_hwpx`가 한다 |

## 3. 상한과 넣지 않은 검사

- 출력 상한(넘으면 잘랐다는 칸을 함께 준다): `read_hwpx` 글 300,000자(`truncated`), `slots_hwpx` 자리 3,000개(`truncated`),
  검사 찾은 곳 100개(`finding_count`에 전체 수).
- 낱말·자리표시·문체 검사는 원작처럼 줄 전체를 훑고 글을 자르거나 나누지 않는다. 원작 정규식 가운데 줄 길이의 제곱으로
  느려지는 셋(자리표시 `{{…}}`·`<<…>>`, 문체 `MONEY_CHEONWON`)만 같은 답을 내는 선형 방법으로 바꿨다(50만 자 한 줄 최악 입력에서
  원작 정규식 추정 72초·104초·1,062초 → 바꾼 뒤 검사 전체 0.11초). 무작위 글 4,000여 개에서 원작 함수와 결과 차이 0개.
  글 전체가 500,000자를 넘으면 그 검사만 `NOT_RUN`(통과가 아님)으로 보고한다. 시험: `tests/test_checks.py`.
- 한컴오피스로 실제 열어 보는 검사(원작 README가 권하는 마지막 눈 확인)는 도구에 없다. 서버(Vercel·로컬)에 한글 프로그램이 없고,
  사람이 결과 파일을 열어 보는 일이기 때문이다. 만든 계획(안)은 앞 임무에서 한글로 한 번 열어 확인했고(`docs/fresh_clone_check.md`), 고친 파일은 한글로 열어 보지 않았다(validate·page_guard만).
