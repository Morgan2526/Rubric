"""Durable workforce records. Each transaction owns its SQLite connection."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .artifacts import inspect_files
from .skills import DEFAULTS, SkillLibrary


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def uid():
    return uuid4().hex


CREW = [
    ("atlas", "Atlas", "Mission manager", "Coordinate the crew, delegate focused assignments, and deliver a clear final answer.", "manager"),
    ("scout", "Scout", "Research analyst", "Investigate the brief using local model knowledge. Identify key facts, assumptions, and open questions.", "research"),
    ("forge", "Forge", "Software engineer", "Build working implementations. For code requests, include named files and relevant tests.", "code"),
    ("sage", "Sage", "Quality reviewer", "Review the work against the brief. Identify concrete gaps and distinguish inspection from executed tests.", "review"),
]


class Store:
    def __init__(self, path, default_model):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.skills = SkillLibrary(self.path.parent / "skills")
        with self.db() as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS agents (
                    id TEXT PRIMARY KEY, name TEXT COLLATE NOCASE UNIQUE NOT NULL,
                    role TEXT NOT NULL, instructions TEXT NOT NULL, kind TEXT NOT NULL,
                    model TEXT NOT NULL, created TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS runs (
                    id TEXT PRIMARY KEY, brief TEXT NOT NULL, crew TEXT NOT NULL,
                    status TEXT NOT NULL, created TEXT NOT NULL, finished TEXT,
                    result TEXT DEFAULT '', error TEXT DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS steps (
                    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
                    agent TEXT NOT NULL, model TEXT NOT NULL, stage TEXT NOT NULL,
                    assignment TEXT NOT NULL, output TEXT DEFAULT '', tokens INTEGER DEFAULT 0,
                    status TEXT NOT NULL, started TEXT NOT NULL, finished TEXT
                );
                CREATE INDEX IF NOT EXISTS steps_run ON steps(run_id);
                CREATE TABLE IF NOT EXISTS artifacts (
                    run_id TEXT NOT NULL REFERENCES runs(id), name TEXT NOT NULL,
                    content TEXT NOT NULL, check_result TEXT NOT NULL, PRIMARY KEY(run_id,name)
                );
                CREATE TABLE IF NOT EXISTS pulls (
                    id TEXT PRIMARY KEY, model TEXT NOT NULL, status TEXT NOT NULL,
                    detail TEXT NOT NULL, completed INTEGER DEFAULT 0, total INTEGER DEFAULT 0,
                    created TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS active_pull ON pulls(model)
                    WHERE status IN ('queued','running');
                CREATE TABLE IF NOT EXISTS checks (
                    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id),
                    label TEXT NOT NULL, status TEXT NOT NULL, output TEXT NOT NULL, created TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS notices (
                    run_id TEXT NOT NULL REFERENCES runs(id), kind TEXT NOT NULL, detail TEXT NOT NULL,
                    PRIMARY KEY(run_id,kind,detail)
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            if "author_id" not in {r[1] for r in db.execute("PRAGMA table_info(artifacts)")}:
                db.execute("ALTER TABLE artifacts ADD COLUMN author_id TEXT")
            columns = {row["name"] for row in db.execute("PRAGMA table_info(agents)")}
            if "skill_ids" not in columns:
                db.execute("ALTER TABLE agents ADD COLUMN skill_ids TEXT")
            if "reports_to" not in columns:
                db.execute("ALTER TABLE agents ADD COLUMN reports_to TEXT REFERENCES agents(id)")
                db.execute("""UPDATE agents SET reports_to=(SELECT id FROM agents WHERE kind='manager')
                    WHERE kind!='manager'""")
            if "target" not in {row["name"] for row in db.execute("PRAGMA table_info(runs)")}:
                db.execute("ALTER TABLE runs ADD COLUMN target TEXT")
            columns = {r["name"] for r in db.execute("PRAGMA table_info(runs)")}
            for name, definition in {
                "sources": "TEXT DEFAULT '[]'", "expected": "TEXT DEFAULT '[]'", "output_mode": "TEXT DEFAULT 'auto'",
                "retry_after": "REAL DEFAULT 0", "inspection": "TEXT DEFAULT '[]'",
                "verification": "TEXT DEFAULT 'none'", "qa_config": "TEXT DEFAULT '{}'"
            }.items():
                if name not in columns:
                    db.execute(f"ALTER TABLE runs ADD COLUMN {name} {definition}")
            if "verification" not in columns:
                for row in db.execute("SELECT DISTINCT run_id FROM artifacts").fetchall():
                    files = db.execute("SELECT * FROM artifacts WHERE run_id=?", (row[0],)).fetchall()
                    issues = inspect_files(files)
                    checks = db.execute("SELECT 1 FROM checks WHERE run_id=? LIMIT 1", (row[0],)).fetchone()
                    db.execute("UPDATE runs SET inspection=?, verification=? WHERE id=?",
                               (json.dumps(issues), "historical" if checks else "untested", row[0]))
            if not db.execute("SELECT 1 FROM agents LIMIT 1").fetchone():
                db.executemany("""INSERT INTO agents(id,name,role,instructions,kind,model,created,reports_to)
                    VALUES(?,?,?,?,?,?,?,?)""",
                    [(*agent, default_model, now(), None if agent[4] == "manager" else "atlas") for agent in CREW])
            db.execute("UPDATE steps SET status='interrupted',finished=? WHERE status='running'", (now(),))
            db.execute("UPDATE runs SET status='queued',error='Resuming after service restart.',finished=NULL WHERE status='running'")
            db.execute("UPDATE pulls SET status='interrupted',detail='Service stopped. Pull again to resume.' WHERE status IN ('queued','running')")

    @contextmanager
    def db(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def rows(self, query, args=()):
        with self.db() as db:
            return [dict(row) for row in db.execute(query, args)]

    def agents(self):
        agents = self.rows("SELECT * FROM agents ORDER BY rowid")
        for agent in agents:
            stored = agent["skill_ids"]
            agent["skill_ids"] = json.loads(stored) if stored is not None else [DEFAULTS[agent["kind"]]]
        return agents

    def runs(self):
        return self.rows("""SELECT id,substr(brief,1,240) AS brief,status,created,finished,verification,
            (inspection!='[]' OR EXISTS(SELECT 1 FROM notices WHERE run_id=runs.id AND kind='warning')) AS needs_review,
            (SELECT COUNT(*) FROM steps WHERE run_id=runs.id) AS steps
            FROM runs ORDER BY rowid DESC""")

    def run(self, key):
        found = self.rows("SELECT * FROM runs WHERE id=?", (key,))
        if not found:
            raise LookupError("Mission not found.")
        run = found[0]
        run["crew"] = json.loads(run["crew"])
        for field in ("sources","expected","inspection","qa_config"):
            run[field] = json.loads(run[field])
        run["notices"] = self.rows("SELECT kind,detail FROM notices WHERE run_id=? ORDER BY rowid", (key,))
        run["needs_review"] = bool(run["inspection"] or any(n["kind"] == "warning" for n in run["notices"]))
        root = run["crew"][0]["id"]
        for agent in run["crew"]:
            agent.setdefault("reports_to", None if agent["id"] == root else root)
        if run["target"] is None:
            run["target"] = run["crew"][1]["id"] if len(run["crew"]) == 2 else "auto"
        run["steps"] = self.rows("SELECT * FROM steps WHERE run_id=? ORDER BY id", (key,))
        run["artifacts"] = self.rows("SELECT name,check_result,author_id FROM artifacts WHERE run_id=? ORDER BY name", (key,))
        run["checks"] = self.rows("SELECT label,status,output,created FROM checks WHERE run_id=? ORDER BY id", (key,))
        return run
