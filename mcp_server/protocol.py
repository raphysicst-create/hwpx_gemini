"""MCP Streamable HTTP(상태 없음, JSON 응답) 처리기. 표준 라이브러리만 쓴다.

경로
  POST /mcp/<비밀 값>     기본 열쇠 주소. 비밀 값이 틀리거나 열린 모드이면 404(있다는 것도 숨김).
  POST /mcp 또는 /mcp/    HWPX_MCP_OPEN=1인 열린 모드에서만 허용. 기본 모드에서는 404.
                          두 모드 모두 JSON-RPC(initialize·ping·tools/list·tools/call). GET(SSE)·DELETE는 405.
  GET  /download?d=<토큰>  내려받기 링크(download_link.py). 토큰이 곧 열쇠(암호화·서명, 기본 1일·HWPX_LINK_TTL_MINUTES로 바꿈). 문서는 file_tools.render_download가 다시 만든다.
  GET  /d/<이름>          짧은 내려받기 링크(보관소가 켜진 서버만). 이름으로 보관소에서 토큰을 꺼내 위와 똑같이 검사·처리한다.
  GET/POST /upload?u=…   선택 보관소가 켜진 서버에서 한글 파일 올리기(upload_http.py).
  GET  /                  서버가 켜졌는지와 설정이 맞는지만 알려 준다(비밀 값은 알려 주지 않는다).
  그 밖은 404.
  HWPX_MCP_SECRET이 없거나 짧으면, 또는 HWPX_LINK_TTL_MINUTES가 틀리면 알려진 경로를 503으로 거부한다.
  HWPX_MCP_OPEN이 틀리면 모든 경로를 503으로 거부한다. / 는 무엇이 틀렸는지 알려 준다(auth.py, download_link.ttl_problem).
  Vercel은 vercel.json rewrite로 /api/mcp?r=<이름>(열쇠 주소는 &k=<비밀 값>, 짧은 링크는 &n=<이름>)을 주고,
  로컬(run_local.py)은 원래 경로가 온다. 둘 다 받는다.
  로그에는 도구 이름·걸린 시간·성공 여부만 남긴다(요청 경로에는 비밀 값과 링크 토큰이 있어 남기지 않는다).

검증: py -3 tests/test_server.py; py -3 tests/test_security.py; py -3 tests/test_upload.py; py -3 tests/test_open_address.py
"""

from __future__ import annotations

import ipaddress
import json
import re
import sys
import time
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

from mcp_server import auth, download_link, file_tools, tools, upload_http, xml_safety
from mcp_server.tool_schemas import SERVER_INSTRUCTIONS, TOOLS

SERVER_NAME = "hwpx_gemini"
SERVER_VERSION = "0.1.0"
MAX_BODY_BYTES = 9 * 1024 * 1024    # base64 파일 두 개(각 3MB → 약 4MB)와 글. Vercel 함수 요청 한도(4.5MB)는 README에 적는다
SUPPORTED_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
DEFAULT_VERSION = "2025-06-18"
HOST_RE = re.compile(r"^[A-Za-z0-9.-]{1,253}(:\d{1,5})?$")
ROUTES = ("home", "mcp", "download", "short", "upload")
MCP_PATH_RE = re.compile(r"^/mcp/([^/]{1,200})/?$")
SHORT_PATH_RE = re.compile(r"^/d/([^/]{1,100})/?$")
SOCKET_TIMEOUT = 30
DRAIN_MAX_BYTES = 64 * 1024         # 거부할 요청의 본문을 이만큼까지는 읽어 버린다(연결 끊김 막기)


# ---------------------------------------------------------------- JSON-RPC

def _rpc_result(req_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _rpc_error(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _tool_error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": f"오류: {message}"}], "isError": True}


def _log_call(name: str, started: float, outcome: str) -> None:
    """도구 이름·걸린 시간·결과 종류만 남긴다. 문서 글·입력·오류 글은 남기지 않는다."""
    ms = int((time.monotonic() - started) * 1000)
    print(f"[tool] {name} {ms}ms {outcome}", file=sys.stderr, flush=True)


def _call_tool(params: dict[str, Any], ctx: dict[str, Any]) -> dict[str, Any]:
    name = params.get("name")
    func = file_tools.TOOL_FUNCS.get(name) if isinstance(name, str) else None
    if func is None:
        raise KeyError(name)
    args = params.get("arguments") or {}
    if not isinstance(args, dict):
        return _tool_error("arguments는 객체여야 합니다.")
    started = time.monotonic()
    try:
        result = func(args, ctx)
    except tools.ToolError as exc:
        _log_call(name, started, "error")
        return _tool_error(str(exc))
    except Exception as exc:  # 예상 못 한 오류도 서버를 죽이지 않는다. 경로·스택은 돌려주지 않는다.
        _log_call(name, started, f"internal {type(exc).__name__}")
        return _tool_error(f"내부 오류({type(exc).__name__})")
    _log_call(name, started, "ok")
    return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False)}], "isError": False}


def handle_message(msg: Any, ctx: dict[str, Any]) -> dict[str, Any] | None:
    """JSON-RPC 메시지 하나를 처리한다. 알림이면 None. ctx: {"base_url": 이 서버 주소}."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0" or not isinstance(msg.get("method"), str):
        return _rpc_error(None, -32600, "Invalid Request")
    method = msg["method"]
    params = msg.get("params") or {}
    if "id" not in msg:
        return None  # notifications/initialized 등
    req_id = msg["id"]
    if not isinstance(params, dict):
        return _rpc_error(req_id, -32602, "params must be an object")
    if method == "initialize":
        asked = params.get("protocolVersion")
        return _rpc_result(req_id, {
            "protocolVersion": asked if asked in SUPPORTED_VERSIONS else DEFAULT_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": SERVER_INSTRUCTIONS,
        })
    if method == "ping":
        return _rpc_result(req_id, {})
    if method == "tools/list":
        return _rpc_result(req_id, {"tools": TOOLS})
    if method == "tools/call":
        try:
            return _rpc_result(req_id, _call_tool(params, ctx))
        except KeyError:
            return _rpc_error(req_id, -32602, f"Unknown tool: {str(params.get('name'))[:60]}")
    return _rpc_error(req_id, -32601, f"Method not found: {method[:60]}")


# ---------------------------------------------------------------- HTTP

def resolve_route(raw_path: str) -> tuple[str, str | None]:
    """요청이 갈 곳과 주소 속 값(mcp는 비밀 값 또는 None, short는 짧은 링크 이름)."""
    parts = urlsplit(raw_path)
    path = parts.path
    if path == "/":
        return "home", None
    if path in ("/mcp", "/mcp/"):
        return "mcp", None
    m = MCP_PATH_RE.match(path)
    if m:
        return "mcp", m.group(1)
    if path.rstrip("/") == "/download":
        return "download", None
    if path.rstrip("/") == "/upload":
        return "upload", None
    m = SHORT_PATH_RE.match(path)
    if m:
        return "short", m.group(1)
    if path.rstrip("/") == "/api/mcp":          # Vercel rewrite
        query = parse_qs(parts.query)
        named = query.get("r", [""])[0]
        if named in ROUTES:
            field = {"mcp": "k", "short": "n"}.get(named)
            return named, (query.get(field, [""])[0] or None) if field else None
    return "none", None


def _is_local(name: str) -> bool:
    """인증서를 받을 수 없는 내부 주소인가: 이 컴퓨터, 공유기 안 IP(192.168.…), 점 없는 컴퓨터 이름, .local."""
    try:
        return not ipaddress.ip_address(name).is_global
    except ValueError:
        return "." not in name or name.endswith(".local")


def base_url(host: str | None) -> str | None:
    if not host or not HOST_RE.match(host):
        return None
    scheme = "http" if _is_local(host.split(":")[0].lower()) else "https"
    return f"{scheme}://{host.lower()}"


class McpHandler(BaseHTTPRequestHandler):
    server_version = SERVER_NAME
    sys_version = ""
    timeout = SOCKET_TIMEOUT          # 본문을 보내다 멈춘 연결을 오래 붙잡지 않는다(로컬 실행)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # 기본 로그는 요청 줄(비밀 값·링크 토큰이 든 경로)을 찍는다. 아무것도 남기지 않는다.
        return

    def send_error(self, code: int, message: str | None = None, explain: str | None = None) -> None:
        # 기본 처리기가 모르는 메서드도 /upload에서는 동일한 설정 검사와 405 응답을 거친다.
        if code == 501 and resolve_route(self.path)[0] == "upload":
            return self._dispatch(self.command)
        super().send_error(code, message, explain)

    def _drain_unread_body(self) -> None:
        """본문을 읽지 않고 응답(거부·503·405)하면 Windows는 남은 본문 때문에 연결을 끊어(RST) 응답을 잃는다.
        Content-Length가 DRAIN_MAX_BYTES 안이면 읽어 버리고, 더 크거나 길이를 모르면 응답 뒤 연결을 닫는다."""
        if getattr(self, "_body_read", False):
            return
        self._body_read = True
        length = self.headers.get("Content-Length") if self.headers else None
        if length is None or length == "0":
            if self.headers and self.headers.get("Transfer-Encoding"):
                self.close_connection = True
            return
        if length.isdigit() and int(length) <= DRAIN_MAX_BYTES:
            self.rfile.read(int(length))
        else:
            self.close_connection = True

    def _send(self, status: int, body: bytes = b"", content_type: str = "application/json",
              extra: dict[str, str] | None = None) -> None:
        self._drain_unread_body()
        self.send_response(status)
        headers = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex", "X-Content-Type-Options": "nosniff",
                   "Referrer-Policy": "no-referrer"}
        if body:
            headers["Content-Type"] = content_type
        headers["Content-Length"] = str(len(body))
        if status == 405:
            headers["Allow"] = "POST"
        headers.update(extra or {})
        for key, value in headers.items():
            self.send_header(key, value)
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, status: int, obj: Any) -> None:
        try:
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        except UnicodeEncodeError:                    # 요청에 든 짝 없는 유니코드 조각(\ud800)을 되돌려 줄 때
            body = json.dumps(obj).encode("ascii")
        self._send(status, body)

    def _send_text(self, status: int, text: str) -> None:
        self._send(status, text.encode("utf-8"), "text/plain; charset=utf-8")

    def _deny(self) -> None:
        self._send(404, b'{"error":"not found"}')

    def _dispatch(self, method: str) -> None:
        xml_safety.use_safe_parser()                  # 이 요청 스레드의 lxml 기본 파서: DTD·엔티티·네트워크 끔
        self._body_read = False                       # 같은 연결의 다음 요청마다 새로
        route, key = resolve_route(self.path)
        open_mode = auth.open_address()
        if route == "none" and open_mode is not None:  # 열린 주소 설정 오류는 알 수 없는 경로도 503
            return self._deny()
        if route == "home":
            return self._home(method)
        if auth.secret() is None or open_mode is None or download_link.ttl_minutes() is None:
            return self._send(503, b'{"error":"server not configured"}')
        if route in ("download", "short"):
            return self._download(method, key if route == "short" else None)
        if route == "upload":
            return upload_http.handle(self, method)
        allowed = key is None if open_mode else auth.matches(key)
        if not allowed:
            return self._deny()
        if method == "POST":
            return self._handle_rpc()
        if method == "OPTIONS":
            return self._send(204, extra={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, Mcp-Protocol-Version, Mcp-Session-Id",
                "Access-Control-Max-Age": "600",
            })
        self._send(405, b'{"error":"use POST (stateless, no SSE stream)"}')

    def _home(self, method: str) -> None:
        if method != "GET":
            return self._send(405, b'{"error":"use GET"}')
        why = auth.problem() or auth.open_problem() or download_link.ttl_problem()
        if why:
            return self._send_text(503, f"HWPX 문서 MCP 서버: 설정이 필요합니다. {why} 모든 요청을 거부합니다.\n")
        path = "/mcp" if auth.open_address() else "/mcp/<비밀 값>"
        self._send_text(200, f"HWPX 문서 MCP 서버가 켜져 있습니다. AI 앱에는 {path} 주소를 붙이세요.\n")

    def _download(self, method: str, short_name: str | None = None) -> None:
        """GET /download?d=<토큰> 또는 /d/<이름>: 링크 속 입력으로 문서를 다시 만들어 파일로 준다(링크가 열쇠)."""
        if method != "GET":
            return self._send(405, b'{"error":"use GET"}')
        if short_name is not None:
            claims = download_link.read_short(short_name)
        else:
            token = parse_qs(urlsplit(self.path).query).get("d", [""])[0]
            claims = download_link.read_token(token)
        if claims is None:
            return self._send_text(404, "링크가 만료되었거나 올바르지 않습니다. AI에게 문서를 다시 만들어 달라고 해 주세요.")
        try:
            filename, data = file_tools.render_download(claims)
        except tools.ToolError as exc:
            return self._send_text(400, f"문서를 만들 수 없습니다: {exc}")
        except Exception as exc:  # 경로·스택은 돌려주지 않는다
            return self._send_text(500, f"내부 오류({type(exc).__name__})")
        disposition = f"attachment; filename=\"document.hwpx\"; filename*=UTF-8''{quote(filename)}"
        self._send(200, data, "application/hwp+zip", {"Content-Disposition": disposition})

    def _read_chunked(self, limit: int) -> bytes | None:
        """Transfer-Encoding: chunked 본문을 읽는다(일부 앱은 Content-Length 없이 보낸다).
        limit를 넘으면 None, 형식이 틀리면 ValueError."""
        body = bytearray()
        while True:
            line = self.rfile.readline(1026)
            if not line.endswith(b"\n"):
                raise ValueError("bad chunk size line")
            size = int(line.split(b";", 1)[0].strip(), 16)
            if size < 0:
                raise ValueError("negative chunk size")
            if size == 0:
                for _ in range(64):                         # trailer 건너뛰기(줄 수 상한)
                    if self.rfile.readline(8194) in (b"\r\n", b"\n", b""):
                        break
                return bytes(body)
            if len(body) + size > limit:
                return None
            chunk = self.rfile.read(size)
            if len(chunk) != size:
                raise ValueError("truncated chunk")
            body += chunk
            self.rfile.readline(3)   # 청크 끝의 CRLF

    def _handle_rpc(self) -> None:
        self._body_read = True          # 본문은 여기서 읽는다(_send가 따로 읽어 버리지 않게)
        length_raw = self.headers.get("Content-Length")
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            try:
                raw = self._read_chunked(MAX_BODY_BYTES)
            except ValueError:
                return self._send(400, b'{"error":"bad chunked body"}')
            if raw is None:
                return self._send(413, b'{"error":"request too large"}')
        elif length_raw is None or not length_raw.isdigit():
            return self._send(411, b'{"error":"Content-Length required"}')
        elif int(length_raw) > MAX_BODY_BYTES:
            return self._send(413, b'{"error":"request too large"}')
        else:
            raw = self.rfile.read(int(length_raw))
        try:
            msg = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):   # UTF-8·JSON이 아닌 것, 4,300자리가 넘는 정수, 아주 깊이 겹친 JSON
            return self._send_json(400, _rpc_error(None, -32700, "Parse error"))
        if isinstance(msg, list):
            return self._send_json(400, _rpc_error(None, -32600, "Batch requests are not supported"))
        base = base_url(self.headers.get("Host"))
        if base is None:
            return self._send(400, b'{"error":"bad host"}')
        reply = handle_message(msg, {"base_url": base})
        if reply is None:
            return self._send(202)
        self._send_json(200, reply)

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_HEAD(self) -> None:  # noqa: N802
        # 일부 앱이 연결 전에 HEAD를 보낸다. GET과 같은 상태·헤더를 본문 없이 돌려준다.
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._dispatch("OPTIONS")
