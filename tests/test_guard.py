import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
HOOK = ROOT / ".claude/hooks/guard.py"


def run(tool, agent=None, **inp):
    e = {"tool_name": tool, "tool_input": inp, "cwd": str(ROOT)} | ({"agent_type": agent} if agent else {})
    out = subprocess.run([sys.executable, HOOK], input=json.dumps(e), capture_output=True, text=True, check=True).stdout
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else None


@pytest.mark.parametrize("agent,cmd,want", [
    ("research-director", "python3 -m studio add claim -p x --as research_director --file f", None),
    ("research-director", "python3 -m studio gate decide RESEARCH APPROVED -p x --as user", "deny"),
    ("story-architect", "python3 -m studio list claim -p x && python3 -m studio audit -p x --as=fact_checker", "deny"),
    ("story-architect", 'R=user; python3 -m studio change approve CHG-001 --as "$R"', "deny"),
    ("research-director", "python3 -m studio fetch SRC-001 --as research_director; python3 -m studio list claim", None),
    ("research-director", "(python3 -m studio fetch SRC-001 --as research_director)&& ls", None),
    ("research-director", "python3 -m studio fetch A --as research_director; python3 -m studio x --as user;", "deny"),
    ("fact-checker", "python3 -c 'from studio.core import Studio'", "deny"),
    ("fact-checker", "sqlite3 data/studio.db 'delete from claims'", "deny"),
    (None, "python3 -m studio gate decide RESEARCH APPROVED -p x --as user", "ask"),
    (None, "python3 -m studio add claim -p x --as research_director --json {}", "deny"),
    (None, "python3 -m studio export -p x", None),
    (None, "ls -la", None),
])
def test_commands(agent, cmd, want):
    assert run("Bash", agent, command=cmd) == want


@pytest.mark.parametrize("agent,path,want", [
    ("story-architect", "PROJECTS/x/_work/script.md", None),
    ("story-architect", "PROJECTS/x/07_SCRIPT/final_script.md", "deny"),
    ("story-architect", "PROJECTS/x/_work/../08_FACT_CHECK/a.json", "deny"),
    ("research-director", "studio/core.py", "deny"),
    (None, "data/studio.db", "deny"),
    (None, "studio/core.py", None),
])
def test_files(agent, path, want):
    assert run("Write", agent, file_path=path) == want
