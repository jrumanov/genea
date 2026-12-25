import asyncio
import json

import pytest

pytest.importorskip("mcp")

from mcp.server.mcpserver.exceptions import ToolError as McpToolError  # noqa: E402

from genea.analysis import store  # noqa: E402
from genea.analysis.models import Proposal  # noqa: E402
from genea.mcp_server import build_server  # noqa: E402
from genea.tool_runner import TRUNCATION_MARKER  # noqa: E402
from genea.tools.models import SourceRef  # noqa: E402


def _call(server, tool, arguments):
    return asyncio.run(server.call_tool(tool, arguments)).content[0].text


def test_claude_analyzes_reads_and_withdraws(actx, analysis_kb):
    server = build_server(actx)
    text = _call(server, "analyze", {"scope": "branch", "target_id": "tree.ged#@I3@", "direction": "ancestors"})
    assert TRUNCATION_MARKER not in text
    out = json.loads(text)
    name = out["name"]
    assert name == "tree-branch-I3-ancestors-4" and len(out["findings"]) <= 10
    analysis = store.load(analysis_kb, name)
    analysis.proposals.append(Proposal(id="p-1", author="claude", operation="add_note", payload={"text": "x"},
                                       sources=[SourceRef(file="docs/zapis.txt")], rationale="r", created="now"))
    store.save(analysis_kb, analysis)
    _call(server, "add_analysis_note", {"name": name, "text": "Register checked."})
    page = json.loads(_call(server, "read_analysis", {"name": name, "severity": "info"}))
    assert all(f["severity"] == "info" for f in page["findings"])
    assert json.loads(_call(server, "withdraw", {"name": name, "proposal_id": "p-1"}))["status"] == "withdrawn"


@pytest.mark.parametrize("name", ["..", "../x", r"..\x", "a/b", ""], ids=["dots", "up", "backslash", "slash", "empty"])
def test_names_cannot_leave_the_analyses_folder(actx, name):
    with pytest.raises(McpToolError, match="Invalid analysis name"):
        _call(build_server(actx), "read_analysis", {"name": name})


def test_mcp_has_no_apply_tool(actx):
    names = {t.name for t in asyncio.run(build_server(actx).list_tools())}
    assert not {n for n in names if "apply" in n or "undo" in n}
    assert {"analyze", "read_analysis", "withdraw"} <= names and not names & {"propose", "build_iteration"}
