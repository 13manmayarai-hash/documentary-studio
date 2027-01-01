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

The same studio can run on your own domain, with sign-in. The films, their evidence and your approvals live on the site. The agents work in one of two ways: in your own Claude account, which counts towards your Claude plan, or started from the site with a Claude API key, which is billed separately. It needs a Vercel project and a Postgres database.

1. In Vercel, import this repository as a new project. It is recognised as a Flask app.
2. In the project's **Storage** tab, create a Postgres database (Neon, for example) and connect it. Choose the same region as the project's functions (Washington, D.C. unless you changed it), or the site will be slow. This fills in the database settings for you. The tables are made on the first visit.
3. In **Settings > Environment Variables**, add these for Production, then deploy again:

| Name | Value |
|---|---|
| `ANTHROPIC_API_KEY` | Optional. A key from the Claude Console, only to start agents from the site itself |
| `SETUP_CODE` | Any 12 or more characters of your own. It creates the owner's account, and resets its password later |
| `PUBLIC_URL` | The site's address, such as `https://studio.example.com`. Only needed with an API key |

4. In **Settings > Domains**, add your domain and create the DNS record Vercel shows.
5. Open the site and create the owner's account with the setup code. Invite other people from **People**.

### The public pages

The site has a home page, prices, a starting guide, a privacy policy and terms at `/home`, `/pricing`, `/start-here`, `/privacy` and `/terms`. Until they are finished only the owner can open them, and a visitor to `/` gets the sign-in page. A yellow bar on each page lists what is missing. The privacy policy and terms open as soon as `web/details.py` is complete, and nobody can sign up before that. The rest also needs Script Check, and approved prices (`PROPOSED = False` in `web/plans.py`). Have a lawyer read the privacy policy and terms first.

### Use your Claude plan

1. In Claude, open **Settings > Connectors** and add a custom connector named Documentary Studio, with the address `https://your-site/mcp`. In Claude Code you can run `claude mcp add --transport http documentary-studio https://your-site/mcp`, then `/mcp` to sign in.
2. Press **Connect**, sign in to the studio and allow it.
3. In a conversation with web search on, say "Use Documentary Studio to make a film about ...". Approve each stage on the site, then tell Claude to continue.

The work counts towards your plan's usage limits, and no API key is needed. The writer and the fact-checker should not share a conversation: Claude Code starts a separate agent for the check, and elsewhere Claude asks you to open a new conversation. The site cannot see whether that happened. **Connect Claude** on the site also disconnects it.

### Let customers sign up and pay

All of this is off until you switch it on. Without it, only people you invite can join. **Account and plan** in the site's menu shows you what is on.

| Name | Value |
|---|---|
| `MAIL_URL` | Your email provider's SMTP address: `smtps://user:password@host:465`, or `smtp://` with port 587. Percent-encode special characters in the password |
| `MAIL_FROM` | The sender, such as `Documentary Studio <hello@example.com>`. Set up SPF and DKIM for its domain with your provider |
| `SIGNUPS` | `open` lets strangers create an account. It needs working email |
| `STRIPE_SECRET_KEY` | From Stripe. A key that starts with `sk_test_` gives test payments |
| `STRIPE_WEBHOOK_SECRET` | From the webhook you add in Stripe for `https://your-site/stripe/webhook` |
| `PAYMENTS` | `live` allows a live key. Also set `PROPOSED = False` in `web/plans.py` once the prices are decided |

The webhook needs these events: `checkout.session.completed`, `checkout.session.async_payment_succeeded`, `customer.subscription.created`, `customer.subscription.updated`, `customer.subscription.deleted`, `charge.refunded` and `charge.dispute.created`.

- **Plans** are in `web/plans.py`: names, prices, films, script checks and storage. Nothing has to be created in Stripe.
- **Customers** work in their own Claude account. They can never start an agent on your API key.
- **Refunds** are made in Stripe. A full refund of a single check takes the check back.
- **Leaving.** Customers can delete a film or their whole account. It takes the files and the history with it, stops the subscription first, and cannot be undone.
- **Before you charge anyone:** Vercel's Hobby plan is for non-commercial use, Supabase's free plan has no backups and stores 500 MB in total, and sales tax is not worked out for you.

### Start agents from the site

With `ANTHROPIC_API_KEY` set, the site has a Start button and the agents run without you. Optional: `STUDIO_MODEL` and `STUDIO_EFFORT` change the Claude model and how hard it works.

What to know before you use it:

- **Cost with an API key.** Every film has a spending limit, $25 unless you change it. The agents pause when they reach it, though the last step can go slightly over. Films made by people you invite are paid by your key, and only you can set a limit above $25.
- **Where things run.** With an API key, the agents run on Anthropic's hosted agent service, which is in beta. It charges for the time an agent works as well as for tokens and searches, and keeps each run's history in your Claude account until you delete it. The films are in your database.
- **What the agents can reach.** Web search, and one film. Each run gets its own key, which fixes the film and the role and stops working when the run ends. Agents started from the site have no shell and no files. In your own Claude they also have whatever else that conversation can use.
- **What the owner can see.** The owner can open the films of people they invited, but not those of customers who signed up themselves. Other people see only their own. Whoever runs the database can technically read all of it.
- **Files** can be up to 40 MB each.

To try it on your own computer, install `requirements.txt`, set `DATABASE_URL` and `SETUP_CODE`, and run `python3 app.py`. Claude Code on the same computer can connect to it. Agents started with an API key need a public address, so they start only on a deployed site.

## How a film moves through the studio

| Gate | Decided by | Will not open until |
|---|---|---|
| Research | You | The central question was investigated, contradictions are settled or explained, and the brief and timeline exist |
| Angle | You | You choose one |
| Writer self-audit | Story Architect | An outline exists, loops are resolved, plants are paid off, and quotations are in the sources |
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

Run the tests with `python3 -m pytest -q`. To test the hosted site as well, install `requirements.txt` and set `STUDIO_TEST_PG` to a Postgres database that may be emptied. The same rules then run on both databases. GitHub runs the tests both ways on every pull request.
