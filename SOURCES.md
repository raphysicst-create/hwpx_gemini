# 출처 표

원작: [Canine89/hwpxskill](https://github.com/Canine89/hwpxskill) (확인한 판: `main` 커밋 `cb5f25b` "Add HWPX finalization guards").
원작 저장소에는 LICENSE 파일과 README 라이선스 표시가 없습니다(그 판 기준).
원작자 사용 허락 받음(2026-12-08). 라이선스 표시는 원작자와 정한 뒤 적습니다.

구분
- **원작 그대로**: 원작 파일과 내용이 같다(줄 끝 CRLF/LF만 다를 수 있음).
- **원작 고침**: 원작 파일에서 시작해 고쳤다(버그·보안 고침, 기능 추가, 쓰지 않는 부분 정리).
- **새로 씀**: 원작에 해당 파일이 없다(이 저장소 작성자가 씀).

바뀐 줄 수는 원작 파일과 줄 끝을 맞춘 뒤 `diff`로 센 더해지고 빠진 줄의 합입니다(2026-12-08 기준. 2026-12-22에 `edit_hwpx.py`·
`hwpx_slots.py`·`page_guard.py`·`validate.py`를 더 고친 뒤에는 다시 세지 않았습니다).

## 원작에서 온 파일

| 이 저장소 경로 | 원작 경로 | 구분 | 비고 |
|---|---|---|---|
| `scripts/build_hwpx.py` | `scripts/build_hwpx.py` | 원작 고침 | 바뀐 줄 184 |
| `scripts/fix_namespaces.py` | `scripts/fix_namespaces.py` | 원작 고침 | 바뀐 줄 62 |
| `scripts/validate.py` | `scripts/validate.py` | 원작 고침 | 바뀐 줄 217 |
| `scripts/edit_hwpx.py` | `scripts/edit_hwpx.py` | 원작 고침 | 바뀐 줄 632. `edit_hwpx` 도구(양식 그대로 고치기)와 zip 보존 쓰기(`write_raw_preserving_zip`) |
| `scripts/hwpx_slots.py` | `scripts/hwpx_slots.py` | 원작 고침 | 바뀐 줄 130. `slots_hwpx` 도구, `edit_hwpx.py`가 읽고, 합계 확인(`tools.py`)이 표 칸을 찾을 때 쓴다 |
| `scripts/page_guard.py` | `scripts/page_guard.py` | 원작 고침 | 바뀐 줄 503. `edit_hwpx`·`check_hwpx`의 비교. 끝의 `_slots_by_key`·`compare_text_budget_profile`과 표 밖 문단 예산 수집(`collect_text_budget_profile` 앞부분·도움 함수 3개)은 원작에서 옮김 |
| `scripts/finalize_hwpx.py` | `scripts/finalize_hwpx.py` | 원작 고침 | 바뀐 줄 154. 줄 배치 캐시 제거·줄 배치 경고 |
| `scripts/text_extract.py` | `scripts/text_extract.py` | 원작 그대로 | `read_hwpx`, 검사용 글 뽑기 |
| `scripts/analyze_template.py` | `scripts/analyze_template.py` | 원작 그대로 | `read_hwpx` · `format: structure` |
| `scripts/content_guard.py` | `scripts/content_guard.py` | 원작 그대로 | `check_hwpx`의 낱말·자리표시·같은 줄 비율 |
| `scripts/gonmun_lint.py` | `scripts/gonmun_lint.py` | 원작 그대로 | `check_hwpx` · `gonmun_lint`(골라 쓰는 문서 문체 검사) |
| `templates/base/Contents/content.hpf` | `templates/base/Contents/content.hpf` | 원작 그대로 | 줄 끝만 다름 |
| `templates/base/Contents/header.xml` | `templates/base/Contents/header.xml` | 원작 그대로 | 줄 끝만 다름. `mcp_server/hwpx_styles.py`가 이 위에 서식을 더한다 |
| `templates/base/Contents/section0.xml` | `templates/base/Contents/section0.xml` | 원작 그대로 | 줄 끝만 다름 |
| `templates/base/META-INF/container.rdf` | `templates/base/META-INF/container.rdf` | 원작 그대로 | |
| `templates/base/META-INF/container.xml` | `templates/base/META-INF/container.xml` | 원작 그대로 | 줄 끝만 다름 |
| `templates/base/META-INF/manifest.xml` | `templates/base/META-INF/manifest.xml` | 원작 그대로 | 줄 끝만 다름 |
| `templates/base/Preview/PrvImage.png` | `templates/base/Preview/PrvImage.png` | 원작 그대로 | |
| `templates/base/Preview/PrvText.txt` | `templates/base/Preview/PrvText.txt` | 원작 그대로 | |
| `templates/base/mimetype` | `templates/base/mimetype` | 원작 그대로 | |
| `templates/base/settings.xml` | `templates/base/settings.xml` | 원작 그대로 | 줄 끝만 다름 |
| `templates/base/version.xml` | `templates/base/version.xml` | 원작 그대로 | 줄 끝만 다름 |

원작의 다른 파일(`SKILL.md`, `references/`, `scripts/create_document.py`, `scripts/office/`, `templates/`의 다른 서식들, `tests/`)은
이 저장소에 넣지 않았습니다. 이유는 [docs/tool_parity.md](docs/tool_parity.md)에 있습니다.

## 새로 쓴 파일

| 이 저장소 경로 | 비고 |
|---|---|
| `scripts/hwpx_fields.py` | 누름틀 찾기·채우기 |
| `scripts/hwpx_labels.py` | 이름표가 붙은 빈칸(표의 '성명' 옆 칸, '성명: ____') 찾기·채우기 |
| `scripts/name_clock.py` | 이름으로 빈칸 찾기·채우기의 시간 상한 |
| `mcp_server/compose.py` | 계획(안)·일반 문서 모양 엔진(블록 → 본문 XML). 원작에 없음 |
| `mcp_server/hwpx_styles.py` | 서식표(글자·문단·테두리 모양) 만들기. 원작 `templates/base/Contents/header.xml`을 읽어 그 위에 더한다 |
| `mcp_server/fixups.py` | 날짜·요일·금액 표기 바로잡기, 빈칸 찾기 |
| `mcp_server/tools.py`, `mcp_server/tool_schemas.py` | `compose_hwpx`·`create_hwpx` 도구와 도구 목록·설명. 원작 스크립트(`build_hwpx`·`fix_namespaces`·`validate`·`hwpx_slots`)를 함수로 부른다 |
| `mcp_server/file_tools.py` | `read_hwpx`·`slots_hwpx`·`edit_hwpx`·`check_hwpx`와 링크로 다시 만들기. 원작 스크립트를 함수로 부른다 |
| `mcp_server/inputs.py`, `mcp_server/xml_safety.py` | 파일 넣는 네 길(base64·링크·올린 파일 번호·로컬 폴더)과 zip·XML 안전 검사 |
| `mcp_server/protocol.py`, `mcp_server/auth.py`, `mcp_server/download_link.py`, `mcp_server/__init__.py` | MCP HTTP 서버, 비밀 값, 내려받기 링크 |
| `mcp_server/blob_store.py` | 선택 보관 칸(Vercel Blob) REST 호출(짧은 링크 토큰, 올린 파일 암호문) |
| `mcp_server/checks.py` | `check_hwpx`·`edit_hwpx`의 검사 보고. 원작 `content_guard`·`page_guard`를 부르고, 원작 정규식 일부를 대조해 선형 시간으로 다시 썼다 |
| `mcp_server/upload_store.py` | 올리기 링크와 올린 파일 암호화 보관. 새로 씀 |
| `mcp_server/upload_http.py` | 올리기 화면과 파일 받기. 새로 씀 |
| `mcp_server/edit_inputs.py` | 고치기 입력(changes·slot_changes·replacements·slot_values) 합치기와 공백 맞추기. 새로 씀 |
| `mcp_server/edit_safety.py` | 날짜 칸 채우기·치환 단위 정리와 새 단위 겹침 경고. 새로 씀 |
| `mcp_server/document_style.py` | 일반 문서의 제목·소제목·본문을 장 상자 없이 그린다. 새로 씀 |
| `api/mcp.py`, `vercel.json`, `.vercelignore`, `run_local.py`, `requirements.txt` | 실행·배포 |
| `tests/*`, `tools/*`, `.github/*` | 시험, 시험·공개 전 검사 도구, 자동 시험 설정 |
| `tests/test_round2.py` | 날짜·학교장 줄, 예산 거부, 겹친 단위와 링크 재생성 시험. 새로 씀 |
| `README.md`, `SOURCES.md`, `docs/*`, `.gitignore` | 문서 |
