"""The studio's record store and the integrity rules every agent and person goes through."""
import datetime as dt
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from . import fetch, lint, textmatch
from .schema import (CLASS_RANK, DECISIONS, DOCS, GATES, KINDS, OPEN_LICENSES, PASSED, ROLES, SELF_AUDIT_SCORES,
                     VERDICTS, FC, RD, SA, US)

ROOT = Path(__file__).resolve().parent.parent
FOLDERS = ["00_PROJECT_BRIEF", "01_RESEARCH", "02_SOURCES/source_notes", "02_SOURCES/original_documents",
           "03_EVIDENCE", "04_CONNECTIONS", "05_TIMELINE", "06_STORY", "07_SCRIPT", "08_FACT_CHECK",
           "09_VISUAL_ASSETS/licenses", "10_CREDITS", "11_DELIVERY", "12_CHANGELOG"]
PROJECT_FIELDS = ("title", "topic", "central_question", "audience", "duration_minutes", "words_per_minute", "genre",
                  "time_period", "geographic_scope", "language", "narration_style", "visual_direction",
                  "research_depth", "publication_purpose")
DATA_TABLES = [k.table for k in KINDS.values()] + ["retrievals", "documents", "scripts", "sentences", "audits",
                                                   "gates", "changes", "log"]


class StudioError(Exception):
    """A rule was broken or a record was not found. The message says how to put it right."""


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def slugify(s):
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:60] or "project"


def _ddl():
    kinds = []
    for k in KINDS.values():
        cols = "".join(f', "{n}" {"INTEGER" if f.type in ("int", "bool") else "TEXT"}' for n, f in k.fields.items())
        kinds.append(f"""CREATE TABLE IF NOT EXISTS {k.table} (project TEXT NOT NULL REFERENCES projects(slug),
            id TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            approved INTEGER NOT NULL DEFAULT 1, withdrawn INTEGER NOT NULL DEFAULT 0{cols},
            PRIMARY KEY (project, id));""")
    return """
    CREATE TABLE IF NOT EXISTS projects (slug TEXT PRIMARY KEY, created_at TEXT NOT NULL,
        approved_angle TEXT, """ + ", ".join(f"{f} TEXT" for f in PROJECT_FIELDS) + """);
    CREATE TABLE IF NOT EXISTS retrievals (id INTEGER PRIMARY KEY, project TEXT NOT NULL, source_id TEXT NOT NULL,
        retrieved_at TEXT NOT NULL, method TEXT NOT NULL, actor TEXT NOT NULL, url TEXT, final_url TEXT,
        ok INTEGER NOT NULL, error TEXT, content_type TEXT, bytes INTEGER, sha256 TEXT, file TEXT,
        text TEXT, metadata TEXT);
    CREATE TABLE IF NOT EXISTS documents (project TEXT NOT NULL, key TEXT NOT NULL, version INTEGER NOT NULL,
        content TEXT NOT NULL, author TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (project, key, version));
    CREATE TABLE IF NOT EXISTS scripts (project TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL,
        note TEXT, author TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (project, version));
    CREATE TABLE IF NOT EXISTS sentences (project TEXT NOT NULL, version INTEGER NOT NULL, id TEXT NOT NULL,
        position INTEGER NOT NULL, section TEXT NOT NULL, text TEXT NOT NULL, claim_ids TEXT NOT NULL,
        PRIMARY KEY (project, version, id));
    CREATE TABLE IF NOT EXISTS audits (id INTEGER PRIMARY KEY, project TEXT NOT NULL, version INTEGER NOT NULL,
        sentence_id TEXT NOT NULL, verdict TEXT NOT NULL, passages TEXT NOT NULL, qualification TEXT,
        correction TEXT, notes TEXT, auditor TEXT NOT NULL, created_at TEXT NOT NULL,
        stale INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS gates (project TEXT NOT NULL, gate TEXT NOT NULL, status TEXT NOT NULL,
        decided_by TEXT, decided_at TEXT, notes TEXT, limitations TEXT, details TEXT, PRIMARY KEY (project, gate));
    CREATE TABLE IF NOT EXISTS changes (project TEXT NOT NULL, id TEXT NOT NULL, date TEXT NOT NULL,
        agent TEXT NOT NULL, kind TEXT NOT NULL, record_id TEXT NOT NULL, op TEXT NOT NULL, previous_value TEXT,
        new_value TEXT, reason TEXT, approval_status TEXT NOT NULL, decided_at TEXT, PRIMARY KEY (project, id));
    CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, project TEXT NOT NULL, at TEXT NOT NULL,
        actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT, detail TEXT);
    CREATE TRIGGER IF NOT EXISTS log_is_append_only BEFORE UPDATE ON log
        BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
    CREATE TRIGGER IF NOT EXISTS log_is_never_deleted BEFORE DELETE ON log
        BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END;
    """ + "\n".join(kinds)


SCHEMA_VERSION = 3      # raise it when the tables change, so that a hosted database picks the change up


class Studio:
    EXTRA_DDL = ""

    def __init__(self, db=None, projects_dir=None):
        self.db_path = str(db or os.environ.get("STUDIO_DB") or ROOT / "data" / "studio.db")
        self.projects_dir = Path(projects_dir or os.environ.get("STUDIO_PROJECTS") or ROOT / "PROJECTS")
        if self.db_path.startswith(("postgres://", "postgresql://")):
            from . import pg            # only the hosted site needs the driver
            self.con = pg.Connection(self.db_path)
            self.con.create(_ddl() + self.EXTRA_DDL, SCHEMA_VERSION)
            return
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.con = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA foreign_keys=ON")
        self.con.executescript("PRAGMA journal_mode=WAL;" + _ddl())

    def close(self):
        self.con.close()

    # ---------- plumbing

    @contextmanager
    def tx(self):
        """All or nothing. Nested use joins the outer transaction."""
        if self.con.in_transaction:
            yield
            return
        self.con.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.con.execute("COMMIT")
        except BaseException:
            self.con.execute("ROLLBACK")
            raise

    def q(self, sql, *a):
        return [dict(r) for r in self.con.execute(sql, a)]

    def one(self, sql, *a):
        r = self.con.execute(sql, a).fetchone()
        return dict(r) if r else None

    def log(self, p, actor, action, target=None, detail=None):
        self.con.execute("INSERT INTO log(project,at,actor,action,target,detail) VALUES(?,?,?,?,?,?)",
                         (p, now(), actor, action, target, json.dumps(detail, ensure_ascii=False) if detail else None))

    def _role(self, role):
        if role not in ROLES:
            raise StudioError(f"Unknown role '{role}'. Use one of: {', '.join(ROLES)}")

    def _kind(self, kind):
        if kind not in KINDS:
            raise StudioError(f"Unknown record type '{kind}'. Use one of: {', '.join(KINDS)}")
        return KINDS[kind]

    def _next_id(self, p, table, prefix):
        n = max([int(r["id"].rsplit("-", 1)[1]) for r in self.q(f"SELECT id FROM {table} WHERE project=?", p)] or [0])
        return f"{prefix}-{n + 1:03d}"

    @staticmethod
    def _decode(k, row):
        for n, f in k.fields.items():
            if f.type == "list":
                row[n] = json.loads(row[n]) if row[n] else []
            elif f.type == "bool":
                row[n] = bool(row[n])
        row["approved"], row["withdrawn"] = bool(row["approved"]), bool(row["withdrawn"])
        return row

    # ---------- projects

    def create_project(self, role="orchestrator", slug=None, **f):
        self._role(role)
        if role not in ("orchestrator", US):
            raise StudioError("Only the orchestrator or the user creates projects")
        if not (f.get("title") and f.get("topic")):
            raise StudioError("A project needs a title and a topic")
        bad = set(f) - set(PROJECT_FIELDS)
        if bad:
            raise StudioError(f"Unknown project fields: {', '.join(sorted(bad))}")
        defaults = {"audience": "General YouTube audience", "duration_minutes": "10", "words_per_minute": "150",
                    "genre": "Investigative documentary", "language": "English",
                    "narration_style": "Cinematic, investigative, explanatory and narrative-driven",
                    "research_depth": "Deep investigative research", "publication_purpose": "YouTube documentary"}
        f = {**defaults, **{k: str(v) for k, v in f.items() if v not in (None, "")}}
        self._numbers(f)
        slug = slugify(slug or f["title"])
        with self.tx():
            if self.one("SELECT 1 FROM projects WHERE slug=?", slug):
                raise StudioError(f"Project '{slug}' already exists")
            cols = ["slug", "created_at", *f]
            self.con.execute(f"INSERT INTO projects({','.join(cols)}) VALUES({','.join('?' * len(cols))})",
                             [slug, now(), *f.values()])
            for g in GATES:
                self.con.execute("INSERT INTO gates(project,gate,status) VALUES(?,?,'PENDING')", (slug, g))
            self.log(slug, role, "project.create", slug, f)
            if f.get("central_question"):
                self.add(slug, "question", {"question": f["central_question"], "priority": "CENTRAL"}, role)
        self.make_folders(slug)
        return self.project(slug)

    @staticmethod
    def _numbers(f):
        for k in ("duration_minutes", "words_per_minute"):
            if k in f:
                try:
                    ok = 0 < float(f[k]) < 10000
                except ValueError:
                    ok = False
                if not ok:
                    raise StudioError(f"{k} must be a positive number")

    def project(self, p):
        r = self.one("SELECT * FROM projects WHERE slug=?", p)
        if not r:
            raise StudioError(f"No project '{p}'. Run: python3 -m studio project list")
        r["stage"] = self.stage(p)
        return r

    def projects(self):
        return [self.project(r["slug"]) for r in self.q("SELECT slug FROM projects ORDER BY created_at")]

    def update_project(self, p, fields, role):
        self.project(p)
        if role not in ("orchestrator", US):
            raise StudioError("Only the orchestrator or the user edits the project brief")
        bad = set(fields) - set(PROJECT_FIELDS)
        if bad or not fields:
            raise StudioError(f"Unknown or missing project fields: {', '.join(sorted(bad))}")
        fields = {k: str(v) for k, v in fields.items()}
        if "title" in fields:  # the slug stays, so links and saved files keep working
            fields["title"] = " ".join(fields["title"].split())
            if not fields["title"]:
                raise StudioError("A film needs a title")
            if len(fields["title"]) > 200:
                raise StudioError("A title can have at most 200 characters")
        self._numbers(fields)
        with self.tx():
            self.con.execute(f"UPDATE projects SET {','.join(k + '=?' for k in fields)} WHERE slug=?",
                             [*fields.values(), p])
            self.log(p, role, "project.rename" if set(fields) == {"title"} else "project.update", p, fields)
        return self.project(p)

    # ---------- files. The hosted site keeps them in the database instead

    def make_folders(self, p):
        for d in FOLDERS:
            (self.projects_dir / p / d).mkdir(parents=True, exist_ok=True)

    def file_name(self, p, path):
        return str(self.projects_dir / p / path)

    def save_file(self, p, path, body):
        f = self.projects_dir / p / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(body)

    def read_file(self, p, path):
        return (self.projects_dir / p / path).read_bytes()

    # ---------- records

    def get(self, p, kind, id):
        k = self._kind(kind)
        r = self.one(f"SELECT * FROM {k.table} WHERE project=? AND id=?", p, id)
        if not r:
            raise StudioError(f"No {kind} {id} in project '{p}'")
        return self._decode(k, r)

    def list(self, p, kind, include_withdrawn=False):
        k = self._kind(kind)
        w = "" if include_withdrawn else " AND withdrawn=0"
        return [self._decode(k, r) for r in
                self.q(f"SELECT * FROM {k.table} WHERE project=?{w} ORDER BY length(id), id", p)]

    def _clean(self, p, kind, data, role, partial):
        k, out = KINDS[kind], {}
        for n, v in data.items():
            f = k.fields.get(n)
            if not f:
                raise StudioError(f"{kind} has no field '{n}'. Fields: "
                                  + ", ".join(x for x, y in k.fields.items() if not y.computed))
            if f.computed:
                raise StudioError(f"'{n}' is worked out by the system and cannot be set by hand")
            if f.only and role not in f.only and v != f.default:
                raise StudioError(f"Only {' or '.join(f.only)} may set '{n}'")
            if f.type == "list":
                v = [v] if isinstance(v, str) else (v or [])
                if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                    raise StudioError(f"'{n}' must be a list of strings")
            elif f.type == "bool":
                if not isinstance(v, bool):
                    raise StudioError(f"'{n}' must be true or false")
            elif v is not None:
                if not isinstance(v, (str, int, float)):
                    raise StudioError(f"'{n}' must be text")
                v = str(v).strip() or None
                if f.enum and v is not None and v not in f.enum:
                    raise StudioError(f"'{n}' must be one of {', '.join(f.enum)}; got '{v}'")
                if f.enum and v is None:
                    v = f.default
            if f.required and not v:
                raise StudioError(f"{kind} needs '{n}'")
            if f.ref and v:
                for x in v if f.type == "list" else [v]:
                    if self.get(p, f.ref, x)["withdrawn"]:
                        raise StudioError(f"{x} has been withdrawn and cannot be cited")
            out[n] = v
        if not partial:
            for n, f in k.fields.items():
                if f.required and n not in out:
                    raise StudioError(f"{kind} needs '{n}'")
                if n not in out:
                    out[n] = [] if f.type == "list" else f.default
        return out

    @staticmethod
    def _enc(v):
        return json.dumps(v, ensure_ascii=False) if isinstance(v, list) else int(v) if isinstance(v, bool) else v

    def _write(self, p, kind, id, fields):
        sets = ",".join(f'"{n}"=?' for n in fields)
        self.con.execute(f"UPDATE {KINDS[kind].table} SET {sets},updated_at=? WHERE project=? AND id=?",
                         [*map(self._enc, fields.values()), now(), p, id])

    def add(self, p, kind, data, role):
        """Create a record. A claim may carry its evidence: {"evidence": [{source_id, excerpt, ...}]}."""
        self._role(role)
        k = self._kind(kind)
        self.project(p)
        if role not in k.add:
            raise StudioError(f"The {role} may not add a {kind}")
        data = dict(data)
        evidence = data.pop("evidence", []) if kind == "claim" else []
        with self.tx():
            rec = self._clean(p, kind, data, role, partial=False)
            late = k.research and self.research_locked(p) and role != US
            if kind == "source":
                rec["canonical_url"] = fetch.canonical(rec.get("url"))
                if rec["canonical_url"]:
                    dup = self.one("SELECT id FROM sources WHERE project=? AND canonical_url=? AND withdrawn=0",
                                   p, rec["canonical_url"])
                    if dup:
                        raise StudioError(f"That URL is already registered as {dup['id']}")
            id = self._next_id(p, k.table, k.prefix)
            t, cols = now(), list(rec)
            names = ",".join(f'"{c}"' for c in cols)
            self.con.execute(
                f"INSERT INTO {k.table}(project,id,created_by,created_at,updated_at,approved,{names}) "
                f"VALUES({','.join('?' * (6 + len(cols)))})",
                [p, id, role, t, t, int(not late), *[self._enc(rec[c]) for c in cols]])
            for ev in evidence:
                self.add(p, "evidence", {**ev, "claim_id": id}, role)
            if kind == "evidence":
                self._match(p, id)
                if rec["stance"] == "CONTRADICTS":
                    self._stale(p, [rec["claim_id"]], role, f"{id} contradicts {rec['claim_id']}")
            self._check(p, kind, id)
            self.log(p, role, f"{kind}.add", id, data)
            if kind == "asset":
                self._reset(p, ["RIGHTS"], f"{id} was added")
            # Evidence for a claim that is itself waiting is decided together with that claim.
            if late and not (kind == "evidence" and not self.get(p, "claim", rec["claim_id"])["approved"]):
                self._change(p, role, kind, id, "ADD", None, data, "Added after research approval", "PENDING")
        return self.get(p, kind, id)

    def update(self, p, kind, id, fields, role, reason=None):
        """Edit a record. Approved research is not overwritten: the edit waits for the user."""
        self._role(role)
        k = self._kind(kind)
        if role not in k.update:
            raise StudioError(f"The {role} may not edit a {kind}")
        if kind == "evidence":
            raise StudioError("Evidence is never edited. Withdraw it with a reason and add a new record")
        with self.tx():
            old = self.get(p, kind, id)
            if old["withdrawn"]:
                raise StudioError(f"{id} has been withdrawn")
            new = {n: v for n, v in self._clean(p, kind, fields, role, partial=True).items() if v != old[n]}
            if not new:
                return old
            weaker = False
            if kind == "claim":
                if new.get("classification") in ("DISPUTED", "HYPOTHESIS", "UNKNOWN") and \
                        "verification_status" not in new and old["verification_status"] == "VERIFIED":
                    new["verification_status"] = "PARTIAL"      # an open question is not a verified one
                weaker = self._weakens(old, new)
                if role == FC and not weaker:
                    raise StudioError("The fact_checker may only weaken or qualify a claim, never strengthen it. "
                                      "Ask the research_director for new evidence")
                if not weaker and not (reason or "").strip():
                    raise StudioError("Rewording or strengthening a claim needs a reason")
            if kind == "source" and "url" in new:
                new["canonical_url"] = fetch.canonical(new["url"])
            if kind == "asset" and new.get("verification_status") == "USER_ACCEPTED_RISK" and role != US:
                raise StudioError("Only the user can accept a rights risk")
            if kind == "asset" and old["verification_status"] != "HOLD" and "verification_status" not in new and \
                    set(new) & {"license", "license_version", "license_evidence_url", "creator", "rights_owner",
                                "asset_url", "original_source_url", "commercial_use", "attribution_required",
                                "attribution_text", "nature", "modifications"}:
                new["verification_status"] = "HOLD"   # changed rights must be cleared again
            prev = {n: old[n] for n in new}
            locked = k.research and self.research_locked(p) and old["approved"]
            if locked and role != US and not weaker:
                c = self._change(p, role, kind, id, "UPDATE", prev, new, reason, "PENDING")
                self.log(p, role, "change.propose", c, {"record": id})
                return {**old, "pending_change": c,
                        "message": f"{id} is approved research. {c} is waiting for the user's decision"}
            self._apply(p, kind, id, new, role, reason)
            self._change(p, role, kind, id, "UPDATE", prev, new, reason, "APPLIED")
        return self.get(p, kind, id)

    def _apply(self, p, kind, id, new, role, reason):
        self._write(p, kind, id, new)
        self._check(p, kind, id)
        self.log(p, role, f"{kind}.update", id, {"set": new, "reason": reason})
        if kind == "claim":
            self._stale(p, [id], role, f"{id} changed")
        if kind == "asset":
            self._reset(p, ["RIGHTS"], f"{id} changed")

    @staticmethod
    def _weakens(old, new):
        """True when the edit only lowers certainty or adds limits."""
        if set(new) - {"classification", "verification_status", "limitations", "notes"}:
            return False
        if CLASS_RANK[new.get("classification", old["classification"])] > CLASS_RANK[old["classification"]]:
            return False
        order = {"REFUTED": 0, "UNVERIFIED": 1, "PARTIAL": 2, "VERIFIED": 3}
        if order[new.get("verification_status", old["verification_status"])] > order[old["verification_status"]]:
            return False
        return set(old["limitations"]) <= set(new.get("limitations", old["limitations"]))

    def withdraw(self, p, kind, id, role, reason):
        """Retire a record without deleting it."""
        self._role(role)
        k = self._kind(kind)
        if role not in k.add:
            raise StudioError(f"The {role} may not withdraw a {kind}")
        if not (reason or "").strip():
            raise StudioError("Withdrawing a record needs a reason")
        with self.tx():
            old = self.get(p, kind, id)
            if old["withdrawn"]:
                return old
            if k.research and self.research_locked(p) and old["approved"] and role != US:
                c = self._change(p, role, kind, id, "WITHDRAW", None, None, reason, "PENDING")
                return {**old, "pending_change": c, "message": f"{c} is waiting for the user's decision"}
            self._withdraw(p, kind, id, role, reason)
            self._change(p, role, kind, id, "WITHDRAW", None, None, reason, "APPLIED")
        return self.get(p, kind, id)

    def _withdraw(self, p, kind, id, role, reason, rejected=False):
        old = self.get(p, kind, id)
        users = self.cited_by(p, kind, id)
        if kind == "claim":      # its own evidence goes with it
            users = [u for u in users if not u.startswith("EVD-")]
        if rejected:             # the script check reports the sentences that still cite it
            users = [u for u in users if not u.startswith("SENT-")]
        if users:
            raise StudioError(f"{id} is still used by {', '.join(users)}. Update or withdraw those first")
        self.con.execute(f"UPDATE {KINDS[kind].table} SET withdrawn=1,updated_at=? WHERE project=? AND id=?",
                         (now(), p, id))
        if kind == "claim":
            self.con.execute("UPDATE evidence SET withdrawn=1 WHERE project=? AND claim_id=?", (p, id))
        if kind == "evidence":
            self._check(p, "claim", old["claim_id"])
            self._stale(p, [old["claim_id"]], role, f"{id} withdrawn")
        if kind == "asset":
            self._reset(p, ["RIGHTS"], f"{id} withdrawn")
        self.log(p, role, f"{kind}.withdraw", id, {"reason": reason})

    def cited_by(self, p, kind, id):
        out = []
        for name, k in KINDS.items():
            refs = [n for n, f in k.fields.items() if f.ref == kind]
            for r in self.list(p, name) if refs else []:
                if any(id in r[n] if isinstance(r[n], list) else id == r[n] for n in refs):
                    out.append(r["id"])
        if kind == "claim":
            out += [s["id"] for s in self.sentences(p) if id in s["claim_ids"]]
        return out

    # ---------- integrity rules

    def support(self, p, claim_id, stance="SUPPORTS"):
        """Evidence whose passage was found in the retrieved document (or that a person vouched for)."""
        rows = self.q("""SELECT e.*, c.approved AS claim_approved FROM evidence e
            JOIN claims c ON c.project=e.project AND c.id=e.claim_id
            WHERE e.project=? AND e.claim_id=? AND e.stance=? AND e.withdrawn=0
            AND e.match_status IN ('MATCHED','HUMAN_ATTESTED')""", p, claim_id, stance)
        # Support added late counts only once the user accepts it. Contradictions count at once.
        return [e for e in rows if e["approved"] or not e["claim_approved"] or stance == "CONTRADICTS"]

    def origins(self, p, claim_id):
        """Independent origins behind a claim. Sources that repeat one origin count once."""
        src = lambda id: self.one("SELECT id,origin_source_id,origin_note,duplicate_of FROM sources "
                                  "WHERE project=? AND id=?", p, id)
        roots = set()
        for e in self.support(p, claim_id):
            s, seen = src(e["source_id"]), set()
            while (up := s["origin_source_id"] or s["duplicate_of"]) and up not in seen:
                seen.add(up)
                s = src(up)
            roots.add("note:" + s["origin_note"].casefold() if s["origin_note"] else s["id"])
        return roots

    def _check(self, p, kind, id):
        r = self.get(p, kind, id)
        verified = lambda ids: all(self.get(p, "claim", c)["verification_status"] == "VERIFIED" for c in ids)

        def need(ok, msg):
            if not ok:
                raise StudioError(f"{id}: {msg}")

        if kind == "claim":
            strong = r["classification"] == "FACT" or r["verification_status"] == "VERIFIED"
            if strong and r["classification"] not in ("INFERENCE", "HYPOTHESIS", "UNKNOWN"):
                need(self.support(p, id), "a FACT or VERIFIED claim needs a supporting excerpt that was found in a "
                     "retrieved source. Fetch the source and quote it exactly, or classify it as REPORTED_CLAIM "
                     "or UNKNOWN")
            if r["classification"] in ("HYPOTHESIS", "UNKNOWN", "DISPUTED"):
                need(r["verification_status"] != "VERIFIED", f"a {r['classification']} cannot be VERIFIED")
            if r["classification"] == "FACT":
                need(r["verification_status"] != "REFUTED", "a refuted claim cannot stay a FACT")
                need(not self.support(p, id, "CONTRADICTS") or self._answered(p, id),
                     "there is contradicting evidence. Record a contradiction and resolve it, or classify the "
                     "claim as DISPUTED")
            if r["classification"] == "INFERENCE":
                need(r["basis_claim_ids"] and r["reasoning"] and r["limitations"],
                     "an INFERENCE needs basis_claim_ids, reasoning and at least one limitation")
                need(id not in r["basis_claim_ids"], "an inference cannot rest on itself")
                need(r["verification_status"] != "VERIFIED" or verified(r["basis_claim_ids"]),
                     "an inference is VERIFIED only when every claim it rests on is")
        elif kind == "evidence":
            if r["stance"] == "SUPPORTS":
                need(not textmatch.too_short(r["excerpt"]), f"the excerpt must quote at least "
                     f"{textmatch.MIN_CHARS} characters")
        elif kind == "question":
            if r["status"] == "ANSWERED":
                need(r["claim_ids"] and verified(r["claim_ids"]) and r["answer_summary"],
                     "ANSWERED needs an answer_summary and claim_ids that are all VERIFIED. "
                     "Otherwise use PARTIALLY_ANSWERED")
            if r["status"] in ("PARTIALLY_ANSWERED", "UNANSWERABLE"):
                need(r["notes"] or r["answer_summary"], f"{r['status']} needs notes on what is missing")
        elif kind == "contradiction":
            need(r["status"] == "OPEN" or r["resolution"], "say in 'resolution' how this was settled, or why it "
                 "cannot be")
        elif kind == "connection":
            if r["nature"] == "CAUSAL":
                need(r["mechanism"] and r["alternative_explanations"],
                     "a CAUSAL connection needs a mechanism and the alternative explanations considered. "
                     "Without them it is a CORRELATION")
            if r["confidence"] == "HIGH" or r["status"] == "SUPPORTED":
                need(verified(r["evidence_ids"]), "HIGH confidence or SUPPORTED needs every cited claim VERIFIED")
        elif kind == "event":
            self._check_date(r, need)
            if r["certainty"] == "VERIFIED":
                need(r["evidence_ids"] and verified(r["evidence_ids"]), "a VERIFIED event needs VERIFIED claims")
        elif kind == "hypothesis":
            if r["status"] == "SUPPORTED":
                need(r["supporting_evidence"] and r["alternative_explanations"] and r["disproof_attempt"],
                     "SUPPORTED needs supporting_evidence, alternative_explanations and a disproof_attempt")
        elif kind == "loop":
            if r["status"] != "OPEN":
                need(r["resolution"], "a finished loop needs a resolution, or a statement of what stays unknown")
            if r["expected_explanation"] and r["revelation"]:
                need(r["evidence_ids"], "a head fake needs evidence_ids for its revelation")
        elif kind == "asset":
            if r["nature"] in ("AI_GENERATED", "RECONSTRUCTION", "ILLUSTRATIVE"):
                need(r["on_screen_label"], f"{r['nature']} material needs an on_screen_label so viewers are not misled")
            if r["verification_status"] == "CLEARED":
                lic = r["license"]
                need(lic != "UNKNOWN", "unknown rights are never cleared")
                need(lic != "FAIR_USE_ASSESSMENT", "a fair-use assessment is a risk decision, not a clearance. "
                     "The user may set USER_ACCEPTED_RISK")
                need("_NC" not in lic and r["commercial_use"] == "YES", "commercial use must be confirmed as YES")
                need(lic != "CC_BY_ND" or not r["modifications"], "a no-derivatives licence does not allow "
                     "modifications")
                need(lic == "OWN_WORK" or (r["license_evidence_url"] and (r["asset_url"] or r["original_source_url"])),
                     "clearing needs the asset's URL and license_evidence_url (the page or file that states the "
                     "licence)")
                need(lic in ("PUBLIC_DOMAIN", "CC0") or "UNKNOWN" not in (r["creator"], r["rights_owner"]),
                     "creator and rights_owner must be known")
                need(r["attribution_required"] != "UNKNOWN", "say whether attribution is required")
                need(not lic.startswith("CC_BY") or r["attribution_required"] == "YES",
                     "this licence requires attribution")
                need(r["attribution_required"] != "YES" or r["attribution_text"], "attribution_text is missing")
            if r["verification_status"] == "USER_ACCEPTED_RISK":
                need(r["rights_notes"], "record the reasoning in rights_notes")

    def _answered(self, p, claim_id):
        c = [c for c in self.list(p, "contradiction") if claim_id in c["claim_ids"]]
        return bool(c) and all(x["status"] == "RESOLVED" for x in c)

    @staticmethod
    def _check_date(r, need):
        shape = {"EXACT": r"-?\d{4}-\d\d-\d\d", "MONTH": r"-?\d{4}-\d\d", "YEAR": r"-?\d{4}",
                 "APPROXIMATE": r"-?\d{4}(-\d\d){0,2}", "RANGE": r"-?\d{4}(-\d\d){0,2}"}
        if r["date_precision"] == "UNKNOWN":
            return need(not r["date"], "an UNKNOWN date must be left empty")
        need(re.fullmatch(shape[r["date_precision"]], r["date"] or ""),
             f"{r['date_precision']} needs a date like {'YYYY-MM-DD' if r['date_precision'] == 'EXACT' else 'YYYY-MM' if r['date_precision'] == 'MONTH' else 'YYYY'}. "
             "Do not add precision the evidence lacks")
        for d in filter(None, (r["date"], r["end_date"])):
            need(re.fullmatch(shape["RANGE"], d), "dates are YYYY, YYYY-MM or YYYY-MM-DD")
            m = d.lstrip("-").split("-")
            try:
                dt.date(max(1, int(m[0])), int(m[1]) if m[1:] else 1, int(m[2]) if m[2:] else 1)
            except ValueError:
                need(False, f"{d} is not a real date")
        need(r["date_precision"] != "RANGE" or r["end_date"], "a RANGE needs an end_date")
        need(not r["end_date"] or lint.date_key(r["end_date"], True) >= lint.date_key(r["date"]),
             "end_date is before date")

    def broken(self, p):
        """Records that no longer meet their own rules, for example after a claim they cite was downgraded."""
        out = []
        for kind in KINDS:
            for r in self.list(p, kind):
                try:
                    self._check(p, kind, r["id"])
                except StudioError as e:
                    out.append({"id": r["id"], "message": str(e)})
        return out

    # ---------- sources

    def _match(self, p, evidence_id):
        e = self.get(p, "evidence", evidence_id)
        r = self.document(p, e["source_id"])
        if not r or not r["text"]:
            st, page = "NO_TEXT", None
        else:
            ok, page = textmatch.find(e["excerpt"], r["text"])
            st = "MATCHED" if ok else "NOT_FOUND"
        f = {"match_status": st, "retrieval_id": r["id"] if r else None}
        if page and not e["page_or_timestamp"]:
            f["page_or_timestamp"] = f"p. {page}"
        self._write(p, "evidence", evidence_id, f)

    def document(self, p, source_id):
        """The latest successful copy of a source."""
        return self.one("SELECT * FROM retrievals WHERE project=? AND source_id=? AND ok=1 ORDER BY id DESC LIMIT 1",
                        p, source_id)

    def fetch_source(self, p, source_id, role, archive=False):
        self._role(role)
        if role not in (RD, FC, US):
            raise StudioError(f"The {role} does not retrieve sources")
        s = self.get(p, "source", source_id)
        if not s["url"]:
            raise StudioError(f"{source_id} has no URL. The user can import a file instead")
        try:
            got = fetch.download((fetch.ARCHIVE if archive else "") + s["url"])
        except fetch.FetchError as e:
            with self.tx():
                self.con.execute("INSERT INTO retrievals(project,source_id,retrieved_at,method,actor,url,ok,error) "
                                 "VALUES(?,?,?,?,?,?,0,?)",
                                 (p, source_id, now(), "ARCHIVE" if archive else "FETCH", role, s["url"], str(e)))
                f = {"link_status": "BROKEN"} if not archive else {}
                if not self.document(p, source_id):
                    f["access_status"] = "INACCESSIBLE"
                if f:
                    self._write(p, "source", source_id, f)
                self.log(p, role, "source.fetch_failed", source_id, {"error": str(e)})
            return {**self.get(p, "source", source_id), "error": str(e)}
        return self._store(p, source_id, role, "ARCHIVE" if archive else "FETCH", s["url"], got["final_url"],
                           got["body"], got["content_type"], got["final_url"])

    def import_source(self, p, source_id, file, role):
        """Attach a file the user supplies: a scan, a transcript, a paywalled article."""
        if role != US:
            raise StudioError("Only the user imports files, so that an agent's own notes never pass as a source")
        self.get(p, "source", source_id)
        f = Path(file)
        if not f.is_file():
            raise StudioError(f"No file at {file}")
        return self._store(p, source_id, role, "IMPORT", None, None, f.read_bytes(), "", f.name)

    def _store(self, p, source_id, role, method, url, final_url, body, ctype, name):
        kind, text, meta = fetch.extract(body, ctype, name)
        digest = fetch.sha256(body)
        ext = "." + kind if kind != "bin" else (Path(name.split("?")[0]).suffix or ".bin")[:8]
        file = f"02_SOURCES/original_documents/{source_id}_{digest[:12]}{re.sub(r'[^.a-zA-Z0-9]', '', ext)}"
        with self.tx():
            self.save_file(p, file, body)
            twin = self.one("""SELECT r.source_id FROM retrievals r JOIN sources s ON s.project=r.project AND
                s.id=r.source_id WHERE r.project=? AND r.sha256=? AND r.source_id<>? AND s.withdrawn=0
                AND s.duplicate_of IS NULL ORDER BY r.id LIMIT 1""", p, digest, source_id)
            self.con.execute("""INSERT INTO retrievals(project,source_id,retrieved_at,method,actor,url,final_url,ok,
                content_type,bytes,sha256,file,text,metadata) VALUES(?,?,?,?,?,?,?,1,?,?,?,?,?,?)""",
                             (p, source_id, now(), method, role, url, final_url, ctype or kind, len(body), digest,
                              file, text, json.dumps(meta)))
            f = {"access_status": "ACCESSIBLE" if len(text.strip()) >= 200 else "PARTIAL",
                 "duplicate_of": twin["source_id"] if twin else None}
            if method == "FETCH":
                f["link_status"] = "OK"
            self._write(p, "source", source_id, f)
            for e in self.list(p, "evidence"):       # late text can confirm earlier quotes, never undo them
                if e["source_id"] == source_id and e["match_status"] in ("NO_TEXT", "NOT_FOUND"):
                    self._match(p, e["id"])
            self.log(p, role, "source.retrieved", source_id, {"method": method, "sha256": digest, "bytes": len(body)})
        return {**self.get(p, "source", source_id), "file": self.file_name(p, file), "characters": len(text), "metadata": meta}

    def attest(self, p, evidence_id, role, reason):
        """The user vouches for a passage the machine cannot read, such as a photo or a scan."""
        if role != US:
            raise StudioError("Only the user can vouch for a passage")
        if not (reason or "").strip():
            raise StudioError("Say how you checked the passage")
        with self.tx():
            e = self.get(p, "evidence", evidence_id)
            self._write(p, "evidence", evidence_id, {"match_status": "HUMAN_ATTESTED"})
            self._change(p, role, "evidence", evidence_id, "UPDATE", {"match_status": e["match_status"]},
                         {"match_status": "HUMAN_ATTESTED"}, reason, "APPLIED")
            self.log(p, role, "evidence.attest", evidence_id, {"reason": reason})
        return self.get(p, "evidence", evidence_id)

    # ---------- changes to approved research

    def _change(self, p, role, kind, rid, op, prev, new, reason, status):
        id = self._next_id(p, "changes", "CHG")
        enc = lambda v: json.dumps(v, ensure_ascii=False) if v else None
        self.con.execute("INSERT INTO changes VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                         (p, id, now(), role, kind, rid, op, enc(prev), enc(new), reason, status, None))
        return id

    def changes(self, p, status=None):
        rows = self.q("SELECT * FROM changes WHERE project=? ORDER BY length(id), id", p)
        for r in rows:
            for f in ("previous_value", "new_value"):
                r[f] = json.loads(r[f]) if r[f] else None
        return [r for r in rows if not status or r["approval_status"] == status]

    def decide_change(self, p, id, approve, role, note=None):
        if role != US:
            raise StudioError("Only the user decides changes to approved research")
        with self.tx():
            c = next((c for c in self.changes(p) if c["id"] == id), None)
            if not c or c["approval_status"] != "PENDING":
                raise StudioError(f"{id} is not waiting for a decision")
            kind, rid = c["kind"], c["record_id"]
            if approve and c["op"] == "UPDATE":
                cur = self.get(p, kind, rid)
                if any(cur[n] != v for n, v in c["previous_value"].items()):
                    raise StudioError(f"{rid} has changed since {id} was proposed. Reject it and ask for a new one")
                self._apply(p, kind, rid, c["new_value"], US, f"{id}: {c['reason']}")
            elif approve and c["op"] == "WITHDRAW":
                self._withdraw(p, kind, rid, US, f"{id}: {c['reason']}")
            elif c["op"] == "ADD" and approve:
                self.con.execute(f"UPDATE {KINDS[kind].table} SET approved=1 WHERE project=? AND id=?", (p, rid))
                if kind == "claim":
                    self.con.execute("UPDATE evidence SET approved=1 WHERE project=? AND claim_id=?", (p, rid))
            elif c["op"] == "ADD":
                self._withdraw(p, kind, rid, US, f"{id} rejected", rejected=True)
            self.con.execute("UPDATE changes SET approval_status=?,decided_at=? WHERE project=? AND id=?",
                             ("APPROVED" if approve else "REJECTED", now(), p, id))
            self.log(p, role, "change.decide", id, {"approved": approve, "note": note})
        return next(c for c in self.changes(p) if c["id"] == id)

    # ---------- documents

    def put_doc(self, p, key, content, role):
        self._role(role)
        self.project(p)
        if key not in DOCS:
            raise StudioError(f"Unknown document '{key}'. Use one of: {', '.join(DOCS)}")
        if role not in DOCS[key][1] and role != US:
            raise StudioError(f"The {role} may not write {key}")
        if not content.strip():
            raise StudioError("The document is empty")
        missing = [i for i in self.cited_ids(content) if not self.exists(p, i)]
        if missing:
            raise StudioError(f"{key} cites records that do not exist: {', '.join(missing)}")
        with self.tx():
            v = (self.one("SELECT max(version) v FROM documents WHERE project=? AND key=?", p, key)["v"] or 0) + 1
            self.con.execute("INSERT INTO documents VALUES(?,?,?,?,?,?)", (p, key, v, content, role, now()))
            self.log(p, role, "doc.write", key, {"version": v})
        return {"key": key, "version": v}

    @staticmethod
    def cited_ids(text):
        px = "|".join(k.prefix for k in KINDS.values())
        return sorted(set(re.findall(rf"\b(?:{px})-\d{{3,}}\b", text)))

    def exists(self, p, id):
        for k in KINDS.values():
            if id.startswith(k.prefix + "-"):
                return bool(self.one(f"SELECT 1 FROM {k.table} WHERE project=? AND id=?", p, id))
        return False

    def doc(self, p, key):
        return self.one("SELECT * FROM documents WHERE project=? AND key=? ORDER BY version DESC LIMIT 1", p, key)

    # ---------- script

    def script(self, p, version=None):
        if version:
            return self.one("SELECT * FROM scripts WHERE project=? AND version=?", p, version)
        return self.one("SELECT * FROM scripts WHERE project=? ORDER BY version DESC LIMIT 1", p)

    def sentences(self, p, version=None):
        s = self.script(p, version)
        if not s:
            return []
        rows = self.q("SELECT * FROM sentences WHERE project=? AND version=? ORDER BY position", p, s["version"])
        aud = {a["sentence_id"]: a for a in
               self.q("SELECT * FROM audits WHERE project=? AND version=? AND stale=0 ORDER BY id", p, s["version"])}
        for r in rows:
            r["claim_ids"] = json.loads(r["claim_ids"])
            r["audit"] = aud.get(r["id"])
            if r["audit"]:
                r["audit"]["passages"] = json.loads(r["audit"]["passages"])
        return rows

    def put_script(self, p, body, role, note=None):
        """Save a new script version. Sentences keep their ID when unchanged; a section keeps its audits only
        when nothing in it changed."""
        self._role(role)
        if role not in (SA, US):
            raise StudioError(f"The {role} may not write the script")
        if not self.passed(p, "RESEARCH") or not self.passed(p, "ANGLE"):
            raise StudioError("Scriptwriting starts after the user approves the research and the narrative angle")
        parsed = lint.parse_script(body)
        if parsed["bad"]:
            raise StudioError(f"Unknown cue line: '{parsed['bad'][0]}'. Cues are '> key: value' with key one of "
                              + ", ".join(lint.CUES))
        if not parsed["sentences"]:
            raise StudioError("The script has no narration. Put each sentence on its own line under a '## Section'")
        for s in parsed["sentences"]:
            for c in s["claim_ids"]:
                if not self.exists(p, c):
                    raise StudioError(f"The script cites {c}, which does not exist")
                if self.get(p, "claim", c)["withdrawn"]:
                    raise StudioError(f"The script cites {c}, which has been withdrawn")
        for x in [l["loop_id"] for l in parsed["loops"]] + [m["value"] for m in parsed["marks"] if m["mark"] == "advances"]:
            if not self.exists(p, x):
                raise StudioError(f"The script refers to {x}, which does not exist")
        with self.tx():
            prev = self.script(p)
            if prev and prev["body"] == body:
                raise StudioError("Nothing changed since the last version")
            v = (prev["version"] if prev else 0) + 1
            old = self.sentences(p)
            self.con.execute("INSERT INTO scripts VALUES(?,?,?,?,?,?)", (p, v, body, note, role, now()))
            ids = {}
            for o in old:
                ids.setdefault((o["section"], o["text"], tuple(o["claim_ids"])), []).append(o)
            top = max([int(r["id"].split("-")[1]) for r in
                       self.q("SELECT DISTINCT id FROM sentences WHERE project=?", p)] or [0])
            shape = lambda rows: {sec: [(r["text"], tuple(r["claim_ids"])) for r in rows if r["section"] == sec]
                                  for sec in {r["section"] for r in rows}}
            before, after = shape(old), shape(parsed["sentences"])
            for n, s in enumerate(parsed["sentences"]):
                same = ids.get((s["section"], s["text"], tuple(s["claim_ids"])))
                o = same.pop(0) if same else None
                if o:
                    sid = o["id"]
                else:
                    top += 1
                    sid = f"SENT-{top:03d}"
                self.con.execute("INSERT INTO sentences VALUES(?,?,?,?,?,?,?)",
                                 (p, v, sid, n, s["section"], s["text"], json.dumps(s["claim_ids"])))
                if o and o["audit"] and before.get(s["section"]) == after[s["section"]]:
                    a = o["audit"]
                    self.con.execute("""INSERT INTO audits(project,version,sentence_id,verdict,passages,qualification,
                        correction,notes,auditor,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                                     (p, v, sid, a["verdict"], json.dumps(a["passages"]), a["qualification"],
                                      a["correction"], a["notes"], a["auditor"], a["created_at"]))
            self._reset(p, ["SELF_AUDIT", "FACT_CHECK"], f"script version {v}")
            self.log(p, role, "script.write", f"v{v}", {"note": note, "sentences": len(parsed["sentences"])})
        return {"version": v, "sentences": len(parsed["sentences"]), **self.length(p), "issues": self.lint(p)}

    def length(self, p):
        words = sum(len(s["text"].split()) for s in self.sentences(p))
        pr = self.one("SELECT words_per_minute w, duration_minutes d FROM projects WHERE slug=?", p)
        return {"words": words, "estimated_minutes": round(words / float(pr["w"]), 1),
                "target_minutes": float(pr["d"])}

    def lint(self, p):
        return lint.lint_script(self, p)

    # ---------- fact-check

    def audit(self, p, items, role):
        """Record a verdict per sentence. SUPPORTED must quote a passage that is in the source's text."""
        if role != FC:
            raise StudioError("Only the fact_checker audits sentences")
        if not self.passed(p, "SELF_AUDIT"):
            raise StudioError("The writer has not finished the self-audit (gate SELF_AUDIT)")
        sents = {s["id"]: s for s in self.sentences(p)}
        flags = {}
        for i in self.lint(p):
            flags.setdefault(i.get("sentence_id"), set()).add(i["code"])
        v = self.script(p)["version"]
        with self.tx():
            for it in items if isinstance(items, list) else [items]:
                sid, verdict = it.get("sentence_id"), it.get("verdict")
                s, fl = sents.get(sid), flags.get(sid, set())

                def need(ok, msg):
                    if not ok:
                        raise StudioError(f"{sid}: {msg}")
                need(s, "not in the current script")
                need(verdict in VERDICTS, f"verdict must be one of {', '.join(VERDICTS)}")
                bad = set(it) - {"sentence_id", "verdict", "passages", "qualification", "correction", "notes"}
                need(not bad, f"unknown fields {', '.join(sorted(bad))}")
                claims = [self.get(p, "claim", c) for c in s["claim_ids"]]
                passages = it.get("passages") or []
                for x in passages:
                    self.get(p, "source", x.get("source_id", ""))
                    d = self.document(p, x["source_id"])
                    ok, page = textmatch.find(x.get("passage", ""), d["text"] if d else "")
                    if not ok:
                        ok = any(e["match_status"] == "HUMAN_ATTESTED" and e["source_id"] == x["source_id"]
                                 and textmatch.find(x.get("passage", ""), e["excerpt"])[0]
                                 for c in s["claim_ids"] for e in self.support(p, c))
                    need(ok, f"that passage is not in the retrieved text of {x['source_id']}")
                    x["page"] = page
                if verdict == "SUPPORTED":
                    need(claims, "a SUPPORTED sentence must cite a claim. Send it back for a citation, or use "
                         "NOT_FACTUAL if it asserts nothing")
                    need(passages, "quote the passage you checked: passages=[{source_id, passage}]")
                    need("QUOTE_NOT_IN_SOURCE" not in fl, "it quotes words that are not in any retrieved source")
                    need("NEEDS_HEDGE" not in fl, "it states an unproven claim as fact. Use NEEDS_QUALIFICATION")
                    need(not any(c["verification_status"] == "REFUTED" for c in claims), "it cites a refuted claim")
                if verdict == "NOT_FACTUAL":
                    need(not claims, "a sentence that cites claims is factual")
                    need("LOOKS_FACTUAL" not in fl or it.get("notes"), "it contains a name, number or quote. "
                         "Explain in notes why it asserts nothing")
                if verdict == "NEEDS_QUALIFICATION":
                    need(it.get("qualification"), "state the qualification")
                if verdict in ("UNSUPPORTED", "INCORRECT", "DISPUTED"):
                    need(it.get("correction"), "give the exact correction")
                self.con.execute("UPDATE audits SET stale=1 WHERE project=? AND version=? AND sentence_id=?", (p, v, sid))
                self.con.execute("""INSERT INTO audits(project,version,sentence_id,verdict,passages,qualification,
                    correction,notes,auditor,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                                 (p, v, sid, verdict, json.dumps(passages, ensure_ascii=False),
                                  it.get("qualification"), it.get("correction"), it.get("notes"), role, now()))
                self.log(p, role, "audit", sid, {"verdict": verdict, "version": v})
            self._reset(p, ["FACT_CHECK"], "new verdicts")
        return self.audit_summary(p)

    def audit_summary(self, p):
        out = {v: 0 for v in VERDICTS} | {"PENDING": 0}
        for s in self.sentences(p):
            out[s["audit"]["verdict"] if s["audit"] else "PENDING"] += 1
        return out

    def _stale(self, p, claim_ids, role, why):
        """A claim moved under an audited script: those sentences must be checked again."""
        for c in self.list(p, "claim"):          # inferences that rest on it move too
            if set(c["basis_claim_ids"]) & set(claim_ids) and c["id"] not in claim_ids:
                claim_ids = [*claim_ids, c["id"]]
        s = self.script(p)
        hit = [x["id"] for x in self.sentences(p) if set(x["claim_ids"]) & set(claim_ids)]
        if not hit:
            return
        for sid in hit:
            self.con.execute("UPDATE audits SET stale=1 WHERE project=? AND version=? AND sentence_id=?",
                             (p, s["version"], sid))
        self._reset(p, ["FACT_CHECK"], why)

    # ---------- gates

    def gates(self, p):
        rows = {r["gate"]: r for r in self.q("SELECT * FROM gates WHERE project=?", p)}
        for r in rows.values():
            r["details"] = json.loads(r["details"]) if r["details"] else None
        return [rows[g] for g in GATES]

    def passed(self, p, gate):
        return self.one("SELECT status FROM gates WHERE project=? AND gate=?", p, gate)["status"] in PASSED

    def research_locked(self, p):
        return self.passed(p, "RESEARCH")

    def stage(self, p):
        return next((g["gate"] for g in self.gates(p) if g["status"] not in PASSED), "DELIVERED")

    def _reset(self, p, gates, why):
        """Reopen gates whose basis changed, and delivery with them."""
        for g in [*gates, "DELIVERY"]:
            if self.one("SELECT status FROM gates WHERE project=? AND gate=?", p, g)["status"] != "PENDING":
                self.con.execute("UPDATE gates SET status='PENDING',decided_by=NULL,decided_at=NULL,notes=?,"
                                 "limitations=NULL,details=NULL WHERE project=? AND gate=?", (f"Reopened: {why}", p, g))
                self.log(p, "system", "gate.reopened", g, {"because": why})

    def blockers(self, p, gate):
        from . import coverage
        return coverage.blockers(self, p, gate)

    def decide_gate(self, p, gate, decision, role, notes=None, limitations=None, angle=None, scores=None):
        self._role(role)
        self.project(p)
        if gate not in GATES:
            raise StudioError(f"Unknown gate '{gate}'. Gates: {', '.join(GATES)}")
        if decision not in DECISIONS:
            raise StudioError(f"The decision must be one of {', '.join(DECISIONS)}")
        if role != GATES[gate]:
            raise StudioError(f"Gate {gate} is decided by the {GATES[gate]}, not the {role}")
        details = None
        with self.tx():
            if decision == "REJECTED":
                if not (notes or "").strip():
                    raise StudioError("A rejection needs notes on what to fix")
                if gate == "FACT_CHECK":
                    self._reset(p, ["SELF_AUDIT"], "fact-check rejected")
                elif gate in ("RESEARCH", "ANGLE"):
                    self._reset(p, list(GATES)[list(GATES).index(gate) + 1:], f"{gate} rejected")
                else:
                    self._reset(p, [], f"{gate} rejected")
            else:
                order = list(GATES)
                for g in order[:order.index(gate)]:
                    if not self.passed(p, g):
                        raise StudioError(f"Gate {g} comes first")
                b = self.blockers(p, gate)
                if gate == "ANGLE":
                    if not angle:
                        raise StudioError("Name the approved angle, for example --angle ANG-001")
                    if self.get(p, "angle", angle)["withdrawn"]:
                        raise StudioError(f"{angle} has been withdrawn")
                    details = {"angle": angle}
                    if self.passed(p, "SELF_AUDIT") and self.project(p)["approved_angle"] != angle:
                        self._reset(p, ["SELF_AUDIT", "FACT_CHECK"], "the narrative angle changed")
                if gate == "SELF_AUDIT":
                    details = {"scores": self._scores(scores)}
                if b["hard"]:
                    raise StudioError(f"Gate {gate} is blocked:\n- " + "\n- ".join(b["hard"]))
                if b["soft"] and not (limitations or "").strip():
                    raise StudioError(f"Gate {gate} has open limitations. Accept them in writing with --limitations, "
                                      "or fix them first:\n- " + "\n- ".join(b["soft"]))
                if gate == "FACT_CHECK" and decision == "APPROVED" and self.audit_summary(p)["NEEDS_QUALIFICATION"]:
                    raise StudioError("Some sentences need qualification. Use APPROVED_WITH_QUALIFICATIONS or REJECTED")
                if gate == "ANGLE":
                    self.con.execute("UPDATE projects SET approved_angle=? WHERE slug=?", (angle, p))
                if b["soft"]:
                    details = {**(details or {}), "accepted_issues": b["soft"]}
            self.con.execute("""UPDATE gates SET status=?,decided_by=?,decided_at=?,notes=?,limitations=?,details=?
                WHERE project=? AND gate=?""", (decision, role, now(), notes, limitations,
                                               json.dumps(details, ensure_ascii=False) if details else None, p, gate))
            self.log(p, role, "gate.decide", gate, {"decision": decision, "notes": notes, "limitations": limitations,
                                                    "details": details})
        return next(g for g in self.gates(p) if g["gate"] == gate)

    @staticmethod
    def _scores(scores):
        scores = scores or {}
        for k in SELF_AUDIT_SCORES:
            v = scores.get(k)
            if not isinstance(v, dict) or not isinstance(v.get("score"), int) or not 1 <= v["score"] <= 10 \
                    or not v.get("evidence"):
                raise StudioError("The self-audit needs, for each of " + ", ".join(SELF_AUDIT_SCORES)
                                  + ', an entry like {"score": 1-10, "evidence": "where in the script"}')
        return {k: scores[k] for k in SELF_AUDIT_SCORES}

    # ---------- backup

    def bundle(self, p):
        return {"format": "documentary-studio/2", "project": self.one("SELECT * FROM projects WHERE slug=?", p),
                "tables": {t: self.q(f"SELECT * FROM {t} WHERE project=?", p) for t in DATA_TABLES}}

    def restore(self, bundle, role=US):
        """Rebuild a project from its bundle. Refuses to overwrite one that exists."""
        if role != US:
            raise StudioError("Only the user restores a project")
        if bundle.get("format") != "documentary-studio/2":
            raise StudioError("This is not a project bundle")
        pr = bundle["project"]
        if pr["slug"] != slugify(pr["slug"]):
            raise StudioError("The bundle has an invalid project name")
        with self.tx():
            if self.one("SELECT 1 FROM projects WHERE slug=?", pr["slug"]):
                raise StudioError(f"Project '{pr['slug']}' already exists here")
            for t, rows in [("projects", [pr]), *bundle["tables"].items()]:
                if t != "projects" and t not in DATA_TABLES:
                    raise StudioError(f"The bundle has an unknown table '{t}'")
                known = {c[0] for c in self.con.execute(f"SELECT * FROM {t} LIMIT 0").description}
                for r in rows:
                    if set(r) - known or r.get("project", pr["slug"]) != pr["slug"]:
                        raise StudioError(f"The bundle has an invalid row in '{t}'")
                    r = {k: v for k, v in r.items() if not (k == "id" and isinstance(v, int) and t != "retrievals")}
                    if t == "retrievals":            # keep evidence pointing at the right copy
                        old = r.pop("id")
                    cur = self.con.execute(
                        f"INSERT INTO {t}({','.join(chr(34) + c + chr(34) for c in r)}) "
                        f"VALUES({','.join('?' * len(r))})" + (" RETURNING id" if t == "retrievals" else ""),
                        list(r.values()))
                    if t == "retrievals":
                        self.con.execute("UPDATE evidence SET retrieval_id=? WHERE project=? AND retrieval_id=?",
                                         (-cur.fetchone()["id"], pr["slug"], old))
            self.con.execute("UPDATE evidence SET retrieval_id=-retrieval_id WHERE project=? AND retrieval_id<0",
                             (pr["slug"],))
            self.log(pr["slug"], role, "project.restore", pr["slug"])
        return self.project(pr["slug"])
