"""Protocol details of the MCP endpoint that need no database: tool titles and hints, structured results, version."""
import json

from studio import __version__
from studio.schema import FC, RD, SA
from web import checks, link, tools


def every_tool():
    seen = {}
    for role in (RD, SA, FC):
        for t in tools.catalogue({"role": role}):
            seen[t["name"]] = t
    for t in link.catalogue() + checks.catalogue():
        seen[t["name"]] = t
    return seen


def test_every_tool_has_a_title_and_hints():
    for name, t in every_tool().items():
        a = t["annotations"]
        assert t["title"] and a["title"] == t["title"], name
        assert set(a) >= {"readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"}, name
        assert not (a["readOnlyHint"] and a["destructiveHint"]), name


def test_a_tool_that_changes_work_never_claims_to_only_read():
    # a client skips confirmation for read-only tools, so a wrong hint here would let changes through unasked
    t = every_tool()
    for name in link.WRITES + ("create_film", "begin_work", "finish_work", "record_findings", "create_script_check"):
        assert t[name]["annotations"]["readOnlyHint"] is False, name
    for name in ("withdraw_record", "decide_gate"):
        assert t[name]["annotations"]["destructiveHint"] is True, name
    assert t["fetch_source"]["annotations"]["openWorldHint"] is True


def test_a_new_tool_without_hints_fails_loudly():
    import pytest
    with pytest.raises(KeyError):
        tools.annotate({"name": "made_up_tool", "description": "", "inputSchema": tools.obj()})


def call(text, bad=False):
    msg = {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "x", "arguments": {}}}
    return tools.handle(msg, lambda: [], lambda n, a: (text, bad))["result"]


def test_an_object_result_also_comes_as_data():
    out = call(json.dumps({"gate": "RESEARCH", "hard": []}))
    assert out["structuredContent"] == {"gate": "RESEARCH", "hard": []}
    assert json.loads(out["content"][0]["text"]) == out["structuredContent"]      # the text stays for older clients


def test_plain_text_lists_and_refusals_carry_no_data():
    assert "structuredContent" not in call("Saved.")
    assert "structuredContent" not in call(json.dumps([1, 2]))
    assert "structuredContent" not in call(json.dumps({"a": 1}), bad=True)


def test_the_server_reports_the_package_version():
    msg = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}
    info = tools.handle(msg, lambda: [], lambda n, a: ("", False))["result"]
    assert info["serverInfo"]["version"] == __version__ and info["protocolVersion"] == "2025-06-18"
