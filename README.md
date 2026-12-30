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

## Run it as a website

The same studio can run on your own domain, with sign-in. You type a topic, and the agents work from there. It needs a Vercel project, a Postgres database and a Claude API key.

1. In Vercel, import this repository as a new project. It is recognised as a Flask app.
2. In the project's **Storage** tab, create a Postgres database (Neon, for example) and connect it. Choose the same region as the project's functions (Washington, D.C. unless you changed it), or the site will be slow. This fills in the database settings for you. The tables are made on the first visit.
3. In **Settings > Environment Variables**, add these for Production, then deploy again:

| Name | Value |
|---|---|
| `ANTHROPIC_API_KEY` | A key from the Claude Console. Without it the site works, but the agents do not start |
| `SETUP_CODE` | Any 12 or more characters of your own. It creates the owner's account, and resets its password later |
| `PUBLIC_URL` | The site's address, such as `https://studio.example.com`. The agents use it to reach the site |

4. In **Settings > Domains**, add your domain and create the DNS record Vercel shows.
5. Open the site and create the owner's account with the setup code. Invite other people from **People**.

Optional: `STUDIO_MODEL` and `STUDIO_EFFORT` change the Claude model and how hard it works.

What to know before you use it:

- **Cost.** Every film has a spending limit, $25 unless you change it. The agents pause when they reach it, though the last step can go slightly over. Films made by people you invite are paid by your key, and only you can set a limit above $25.
- **Where things run.** The agents run on Anthropic's hosted agent service, which is in beta. It charges for the time an agent works as well as for tokens and searches, and keeps each run's history in your Claude account until you delete it. The films are in your database.
- **What the agents can reach.** Web search, and one film. Each run gets its own key, which fixes the film and the role and stops working when the run ends. The agents have no shell and no files.
- **What the owner can see.** The owner can open every film on the site. Other people see only their own.
- **Files** can be up to 40 MB each.

To try it on your own computer, install `requirements.txt`, set `DATABASE_URL` and `SETUP_CODE`, and run `python3 app.py`. The agents need a public address, so they start only on a deployed site.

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

- `web/` and `app.py`: the hosted site. It adds accounts, storage and the agent runner around the same rules.

Run the tests with `python3 -m pytest -q`. To test the hosted site as well, install `requirements.txt` and set `STUDIO_TEST_PG` to a Postgres database that may be emptied. The same rules then run on both databases.
