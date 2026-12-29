#!/usr/bin/env python3
"""Claude Code hook: each agent acts only as itself, and the user's decisions always ask the user.

This stops mistakes and shortcuts. It is not a security boundary against a program that sets out to evade it.
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
AGENTS = {"research-director": "research_director", "story-architect": "story_architect",
          "fact-checker": "fact_checker"}


def judge(event):
    """Return (decision, reason), or None to leave the call to the normal permission rules."""
    agent, tool, inp = AGENTS.get(event.get("agent_type")), event.get("tool_name"), event.get("tool_input") or {}
    if tool in ("Write", "Edit", "NotebookEdit"):
        path = Path(event.get("cwd") or ROOT, inp.get("file_path") or inp.get("notebook_path") or "").resolve()
        if path.is_relative_to(ROOT / "data"):
            return "deny", "The database is changed only through 'python3 -m studio'."
        if agent:
            rel = path.relative_to(ROOT / "PROJECTS").parts if path.is_relative_to(ROOT / "PROJECTS") else ()
            if len(rel) < 3 or rel[1] != "_work":
                return "deny", "Write working files only under PROJECTS/<project>/_work/."
        return None
    if tool != "Bash":
        return None
    cmd = inp.get("command") or ""
    if re.search(r"studio\.db|\bsqlite3\b|\b(from|import)\s+studio\b|X-Studio-Token", cmd):
        return "deny", "Go through 'python3 -m studio', so that the rules and the audit log apply."
    if not re.search(r"-m\s*[\"']?studio\b", cmd):
        return None
    roles = {r.strip("\"'") for r in re.findall(r"--as(?:\s+|=)([^\s;&|<>()]+)", cmd)}
    if agent:
        if roles - {agent}:
            return "deny", f"You act only as {agent}. Report back if another role is needed."
        return None
    if roles - {"orchestrator", "user"}:
        return "deny", ("The main session does not act for a specialist. Give the work to the research-director, "
                        "story-architect or fact-checker agent.")
    if "user" in roles:
        return "ask", "This records YOUR decision in the documentary studio. Allow it only if it is what you decided."
    return None


def main():
    try:
        out = judge(json.load(sys.stdin))
    except Exception as e:
        out = "ask", f"The studio guard could not check this call ({e})."
    if out:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": out[0],
                                                 "permissionDecisionReason": out[1]}}))


if __name__ == "__main__":
    main()
