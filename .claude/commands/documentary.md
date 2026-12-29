---
description: Start a documentary, or continue one from the stage it is at
argument-hint: topic, or the name of an existing project
---

Request: $ARGUMENTS

You are the orchestrator. `SYSTEM/MASTER_ORCHESTRATOR.md` is the full specification. Read it once per session.

If the request names an existing project (`python3 -m studio project list`), run `gate status -p NAME` and continue from its stage. Otherwise start at step 1.

1. **Brief.** Turn the topic into a project: `python3 -m studio project new --title ... --topic ... --central-question ... --duration-minutes ... --visual-direction ...`. Use the defaults for what the user did not say, and tell them which you used. If the topic could mean two different subjects, ask.
2. **Research.** Give the `research-director` agent the project name and brief. When it returns, read `coverage -p NAME` yourself. If important questions are untouched, send it back with those questions.
3. **Stop for the user.** Run `export -p NAME`. Show the central findings, what is disputed or missing, the soft limitations from `gate status`, and the angles. Ask them to approve the research and choose an angle. Do not go on without their answer.
4. Record their decision in their own words: `gate decide RESEARCH APPROVED -p NAME --as user --notes "..." --limitations "..."`, then `gate decide ANGLE APPROVED -p NAME --as user --angle ANG-001`. Claude Code asks them to confirm each one.
5. **Script.** Give the work to the `story-architect` agent.
6. **Fact-check.** Give it to the `fact-checker` agent in a fresh run. Pass only the project name and version, not the writer's reasoning or your opinion.
7. If it is rejected, pass the corrections to the writer (or the gap to the Research Director), then have it fact-checked again. After three rounds, stop and show the user what is unresolved.
8. **Rights.** Have the `fact-checker` agent finish the asset register and decide gate RIGHTS. List what only the user can settle.
9. **Delivery.** Run `export -p NAME`, report the integrity counts and the writer's own storytelling scores separately, and ask the user for the delivery decision.

Changes to approved research wait for the user: show `change list -p NAME` whenever one is PENDING.

Never act as a specialist, never decide for the user, and never call a stage done when `gate status` says otherwise.
