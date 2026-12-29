# Investigative Documentary Studio

Three Claude Code agents research, write and fact-check a documentary. A database holds the evidence, and the program refuses to let an unsupported claim through.

## Start

You need Python 3.10 or later and Claude Code. There is nothing to install except `pdftotext` (package `poppler-utils`, or `poppler` in Homebrew) if you want PDF sources read.

Open this folder in Claude Code, accept the trust prompt, and run:

```
/documentary The collapse of the Tacoma Narrows Bridge, 10 minutes
```

Research stops and waits for you before anything is written. To use the visual interface, run this and open the link it prints:

```bash
python3 -m studio serve
```

Research needs open web access. In a Claude Code cloud session with a limited network, most archives and news sites are blocked: choose an environment with full network access, or run it on your own computer.

## How a film moves through the studio

| Gate | Decided by | Will not open until |
|---|---|---|
| Research | You | The central question was investigated, contradictions are settled or explained, and the brief and timeline exist |
| Angle | You | You choose one |
| Writer self-audit | Story Architect | An outline exists, loops are resolved, and quotations are in the sources |
| Fact-check | Fact-Checker | Every sentence has a verdict and none is unsupported, incorrect or disputed |
| Media rights | Fact-Checker | Every asset in use is cleared, or you accepted its risk |
| Delivery | You | All of the above |

Where the evidence is thin but nothing is broken, you can approve by writing down which limitations you accept.

## What the program enforces

- A source counts as inspected only after the studio has retrieved the document, or you have imported the file. The original is kept with its date and checksum.
- A claim can be a FACT only if its quoted passage is found in that document.
- Reprints and wire copies count as one origin, not as corroboration.
- Agents cannot overwrite approved research. Their edits wait for you.
- If a claim changes later, the sentences that use it go back to the fact-checker and delivery reopens.
- Unknown rights are never cleared.

## What it cannot do

- It proves that a quote is in the source. Whether the quote means what the claim says is the Fact-Checker's judgement, and yours.
- It cannot read scans without a text layer, photographs, audio or video. Import a transcript, or vouch for the passage yourself.
- Its script checks (names without a claim, missing hedges, numbers not in the evidence) are pattern matching. They miss things and sometimes flag harmless lines.
- The role guard stops mistakes and shortcuts. It is not a security barrier against a program determined to get round it.
- Rights records are documentation, not legal advice.

## Files

- `PROJECTS/<name>/`: the numbered folders from the specification, written by `python3 -m studio export -p <name>`, plus `11_DELIVERY/dashboard_snapshot.html`, a read-only dashboard you can send to someone.
- `data/studio.db`: the working database. It is not in git. To rebuild a project elsewhere, run `python3 -m studio restore PROJECTS/<name>/project_bundle.json --as user`.
- `SYSTEM/`: your specification. `.claude/agents/`: the agents, each with that text and its working commands.

Run the tests with `python3 -m pytest -q`.
