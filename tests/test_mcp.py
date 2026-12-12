"""MCP over Streamable HTTP, spoken as raw JSON-RPC (what any MCP client sends)."""
import base64
import io
import json

from PIL import Image


def rpc(server, method, params=None, id_=1):
    status, body = server.post("/mcp", {"jsonrpc": "2.0", "id": id_, "method": method, **({"params": params} if params else {})})
    assert status == 200
    return body


def test_handshake_and_tool_list(server):
    init = rpc(server, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                      "clientInfo": {"name": "test", "version": "0"}})
    assert init["result"]["protocolVersion"] == "2025-06-18"
    assert init["result"]["serverInfo"]["name"] == "printgui"
    status, body = server.post("/mcp", {"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert status == 202 and body is None
    names = [t["name"] for t in rpc(server, "tools/list")["result"]["tools"]]
    assert names == ["print_receipt", "preview_receipt", "printer_status", "cut_paper", "list_jobs",
                     "list_friends", "send_to_friend"]


def test_unknown_protocol_version_gets_the_latest(server):
    init = rpc(server, "initialize", {"protocolVersion": "1999-01-01"})
    assert init["result"]["protocolVersion"] == "2025-06-18"


def test_preview_returns_an_image_and_prints_nothing(server, printer):
    res = rpc(server, "tools/call", {"name": "preview_receipt", "arguments": {
        "blocks": [{"type": "heading", "text": "Hello"}, {"type": "qr", "data": "x"}]}})["result"]
    img = next(c for c in res["content"] if c["type"] == "image")
    assert img["mimeType"] == "image/png" and not res["isError"]
    assert Image.open(io.BytesIO(base64.b64decode(img["data"]))).width == 576
    assert printer.jobs == []


def test_print_and_list_jobs(server, printer):
    res = rpc(server, "tools/call", {"name": "print_receipt", "arguments": {
        "source": "mcp-test", "blocks": [{"type": "text", "text": "from MCP"}]}})["result"]
    job = json.loads(res["content"][0]["text"])
    assert not res["isError"] and job["status"] == "done" and job["source"] == "mcp-test"
    printer.wait(1)
    jobs = json.loads(rpc(server, "tools/call", {"name": "list_jobs", "arguments": {"limit": 1}})["result"]["content"][0]["text"])
    assert jobs["jobs"][0]["id"] == job["id"]


def test_bad_arguments_come_back_as_a_tool_error(server, printer):
    res = rpc(server, "tools/call", {"name": "print_receipt", "arguments": {"blocks": [{"type": "text", "text": "x", "size": 999}]}})["result"]
    assert res["isError"] and "999 is out of range" in res["content"][0]["text"]
    assert printer.jobs == []


def test_unknown_method(server):
    assert rpc(server, "nope")["error"]["code"] == -32601
