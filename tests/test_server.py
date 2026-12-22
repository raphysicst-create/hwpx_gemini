"""MCP HTTP 흐름: 도구 목록과 생성 → 내려받기 → validate PASS(로컬 포트).

검증: py -3 tests/test_server.py
"""

from helpers import SECRET, check, compose, finish, local_path, request, rpc, section_xml, start_server

import json  # noqa: E402
import tempfile  # noqa: E402
from http.client import HTTPException  # noqa: E402
from pathlib import Path  # noqa: E402

import validate as validate_mod  # noqa: E402
from mcp_server.protocol import base_url  # noqa: E402

from plan_samples import SCIENCE_FAIR  # noqa: E402

port = start_server()

status, reply = rpc(port, "initialize", {"protocolVersion": "2025-06-18"})
check("initialize", status == 200 and reply["result"]["serverInfo"]["name"] == "hwpx_gemini", str(reply))
status, reply = rpc(port, "tools/list")
names = [t["name"] for t in reply["result"]["tools"]]
check("tools/list: the seven tools", names == ["upload_link", "read_hwpx", "edit_hwpx", "create_hwpx", "compose_hwpx", "slots_hwpx", "check_hwpx"],
      str(names))
status, reply = rpc(port, "ping")
check("ping", status == 200 and reply["result"] == {})
status, reply = rpc(port, "tools/call", {"name": "unknown_hwpx", "arguments": {}})
check("unknown tool → -32602", reply.get("error", {}).get("code") == -32602, str(reply))


# 잘못된 요청에도 연결을 끊지 않고 JSON 오류로 답한다
def raw_rpc(text: str) -> tuple[int, dict]:
    try:
        status, _, data = request(port, "POST", f"/mcp/{SECRET}", text.encode(), {"Content-Type": "application/json"})
        return status, json.loads(data)
    except (OSError, HTTPException, ValueError) as exc:
        return 0, {"error": {"code": repr(exc)}}


CALL = '{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":%s,"arguments":%s}}'
for label, text, code in (("tool name is a list", CALL % ('["read_hwpx"]', "{}"), -32602),
                          ("tool name is an object", CALL % ('{"a":1}', "{}"), -32602),
                          ("tool name has half a character", CALL % ('"\\ud800"', "{}"), -32602),
                          ("method has half a character", '{"jsonrpc":"2.0","id":1,"method":"\\ud800"}', -32601),
                          ("5,000-digit id", '{"jsonrpc":"2.0","id":%s,"method":"ping"}' % ("9" * 5000), -32700),
                          ("5,000-digit argument", CALL % ('"create_hwpx"', '{"title":%s}' % ("9" * 5000)), -32700)):
    status, reply = raw_rpc(text)
    check(f"bad request is answered: {label}", reply.get("error", {}).get("code") == code, f"{status} {str(reply)[:200]}")
status, reply = raw_rpc('{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}')
check("id with half a character comes back as sent", status == 200 and reply.get("id") == "\ud800", str(reply)[:200])

# 링크 주소: 인증서를 받을 수 없는 내부 주소는 http, 인터넷 주소는 https
for host, scheme in (("localhost:8000", "http"), ("127.0.0.1:8000", "http"), ("192.168.0.12:8000", "http"), ("10.1.2.3", "http"),
                     ("172.20.10.4:8000", "http"), ("100.101.102.103:8000", "http"), ("MY-PC:8000", "http"), ("my-pc.local:8000", "http"),
                     ("example.com", "https"), ("192.168.0.12.example.com", "https"), ("local.example.com", "https"),
                     ("8.8.8.8", "https"), ("172.32.0.1", "https")):
    check(f"link scheme: {host} → {scheme}", base_url(host) == f"{scheme}://{host.lower()}", str(base_url(host)))

err, res = compose(port, SCIENCE_FAIR)
check("compose: ok", not err and res["download_url"].startswith(f"http://127.0.0.1:{port}/download?d="), str(res)[:300])
check("compose: blanks reported", not err and "[장소]" in res.get("blanks", []), str(res)[:300])
check("compose: filename from title", not err and res["filename"] == "한빛중 과학 탐구 발표대회 운영 계획(안).hwpx", str(res)[:200])
status, headers, data = request(port, "GET", local_path(res["download_url"]))
check("download: 200 hwpx", status == 200 and headers.get("content-type") == "application/hwp+zip" and data[:2] == b"PK",
      str(status))
check("download: attachment filename", "attachment" in headers.get("content-disposition", ""))
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "plan.hwpx"
    path.write_bytes(data)
    errors = validate_mod.validate(str(path))
check("download: validate PASS", errors == [], str(errors[:3]))
check("download: title in document", SCIENCE_FAIR["title"] in section_xml(data))
status, headers, body = request(port, "HEAD", local_path(res["download_url"]))
check("download: HEAD has no body", status == 200 and body == b"")

err, msg = compose(port, {"title": "t", "blocks": []})
check("compose: bad input is a tool error (not a crash)", err and "블록" in msg, str(msg)[:200])

status, _, body = request(port, "GET", "/")
check("home: 200 when configured", status == 200 and SECRET not in body.decode("utf-8"))

# Vercel rewrite 경로도 같은 처리기로 간다
status, reply = rpc(port, "tools/list", path=f"/api/mcp?r=mcp&k={SECRET}")
check("vercel rewrite path works", status == 200 and "result" in reply)

# Content-Length 없이 chunked로 보내는 앱
body = json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}).encode()
chunked = f"{len(body):x}\r\n".encode() + body + b"\r\n0\r\n\r\n"
status, _, data = request(port, "POST", f"/mcp/{SECRET}", chunked,
                          {"Content-Type": "application/json", "Transfer-Encoding": "chunked"})
check("chunked body", status == 200 and json.loads(data)["id"] == 7)

status, _, _ = request(port, "POST", f"/mcp/{SECRET}", json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode())
check("notification → 202", status == 202)
status, _, _ = request(port, "GET", f"/mcp/{SECRET}")
check("GET on mcp → 405", status == 405)

finish()
