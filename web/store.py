"""The studio on PostgreSQL. Files live in the database, because a hosted function has no lasting disk."""
import os

from studio import check
from studio.core import DATA_TABLES, Studio, StudioError

DB_VARS = ("DATABASE_URL_UNPOOLED", "POSTGRES_URL_NON_POOLING", "DATABASE_URL", "POSTGRES_URL")


def database_url():
    return next((os.environ[v] for v in DB_VARS if os.environ.get(v)), None)


class WebStudio(Studio):
    EXTRA_DDL = """
    CREATE TABLE IF NOT EXISTS files (project TEXT NOT NULL, path TEXT NOT NULL, body BYTEA NOT NULL,
        PRIMARY KEY (project, path));
    CREATE TABLE IF NOT EXISTS parts (upload TEXT NOT NULL, part INTEGER NOT NULL, body BYTEA NOT NULL,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (upload, part));
    CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, password TEXT,
        is_admin INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
    ALTER TABLE users ADD COLUMN IF NOT EXISTS origin TEXT NOT NULL DEFAULT 'invited';
    ALTER TABLE users ADD COLUMN IF NOT EXISTS terms_at TIMESTAMPTZ;
    CREATE TABLE IF NOT EXISTS logins (token TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        expires TIMESTAMPTZ NOT NULL);
    CREATE TABLE IF NOT EXISTS links (token TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        expires TIMESTAMPTZ NOT NULL);
    CREATE TABLE IF NOT EXISTS attempts (who TEXT NOT NULL, at TIMESTAMPTZ NOT NULL DEFAULT now());
    CREATE INDEX IF NOT EXISTS attempts_who ON attempts(who, at);
    CREATE TABLE IF NOT EXISTS films (project TEXT PRIMARY KEY REFERENCES projects(slug), user_id TEXT NOT NULL,
        limit_cents INTEGER NOT NULL);
    CREATE INDEX IF NOT EXISTS films_user ON films(user_id);
    CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY, project TEXT NOT NULL, role TEXT NOT NULL,
        task TEXT NOT NULL, auto INTEGER NOT NULL, status TEXT NOT NULL, token TEXT NOT NULL UNIQUE, session_id TEXT,
        started_at TEXT NOT NULL, ended_at TEXT, cents INTEGER NOT NULL DEFAULT 0, settled INTEGER NOT NULL DEFAULT 0,
        synced_at TIMESTAMPTZ, report TEXT, note TEXT);
    ALTER TABLE runs ADD COLUMN IF NOT EXISTS linked INTEGER NOT NULL DEFAULT 0;
    CREATE TABLE IF NOT EXISTS oauth (token TEXT PRIMARY KEY, kind TEXT NOT NULL, user_id TEXT NOT NULL REFERENCES users(id)
        ON DELETE CASCADE, client TEXT NOT NULL, data TEXT, expires TIMESTAMPTZ NOT NULL);
    CREATE TABLE IF NOT EXISTS billing (user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
        customer TEXT NOT NULL UNIQUE, subscription TEXT, status TEXT, period_start TIMESTAMPTZ, period_end TIMESTAMPTZ,
        ends INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS credits (id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        n INTEGER NOT NULL, payment TEXT, at TIMESTAMPTZ NOT NULL DEFAULT now());
    CREATE INDEX IF NOT EXISTS credits_user ON credits(user_id);
    CREATE TABLE IF NOT EXISTS uses (user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, ref TEXT NOT NULL,
        source TEXT NOT NULL, at TIMESTAMPTZ NOT NULL DEFAULT now(), PRIMARY KEY (user_id, ref));
    CREATE UNIQUE INDEX IF NOT EXISTS one_active_run ON runs(project) WHERE status IN ('STARTING','RUNNING','PAUSED');
    CREATE INDEX IF NOT EXISTS retrievals_source ON retrievals(project, source_id);
    CREATE INDEX IF NOT EXISTS log_project ON log(project, id);
    """ + check.DDL

    def __init__(self, url=None):
        url = url or database_url()
        if not url:
            raise StudioError("No database is connected")
        super().__init__(url)

    def make_folders(self, p):
        pass

    def file_name(self, p, path):
        return path

    def save_file(self, p, path, body):
        from . import plans
        if f := self.one("SELECT user_id FROM films WHERE project=?", p):
            plans.room(self, f["user_id"], len(body))
        self.con.execute("INSERT INTO files VALUES(?,?,?) ON CONFLICT (project,path) DO UPDATE SET body=excluded.body",
                         (p, path, body))

    def read_file(self, p, path):
        r = self.one("SELECT body FROM files WHERE project=? AND path=?", p, path)
        if not r:
            raise StudioError("There is no saved copy of that file")
        return bytes(r["body"])

    # ---------- reading a whole project
    # The coverage and script checks ask thousands of small questions. Over a network that is slow, so they run on
    # a copy of the project in memory. The copy is read through this connection, so it includes uncommitted changes.

    def mirror(self, p):
        m = _Mirror(":memory:", os.devnull)
        m.origin = self
        with m.tx():
            for t in ("projects", *DATA_TABLES):
                for r in self.q(f"SELECT * FROM {t} WHERE {'slug' if t == 'projects' else 'project'}=?", p):
                    m.con.execute(f"INSERT INTO {t}({','.join(chr(34) + c + chr(34) for c in r)}) "
                                  f"VALUES({','.join('?' * len(r))})", list(r.values()))
        return m

    def lint(self, p):
        return self.mirror(p).lint(p)

    def blockers(self, p, gate):
        return self.mirror(p).blockers(p, gate)


class _Mirror(Studio):
    def read_file(self, p, path):
        return self.origin.read_file(p, path)
