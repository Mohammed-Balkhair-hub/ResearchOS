"""Thread-safe SQLite persistence + GraphML export.

SQLite is the single source of truth (papers, citation edges, clusters, matrix rows, chat,
cost meter, LLM response cache). GraphML is a derived export written after every run so the
graph can be opened in Gephi / Cytoscape desktop / NetworkX.

Papers are global and deduplicated through an alias table (DOI, arXiv ID, OpenAlex ID,
Semantic Scholar ID, normalised title), so the same paper found by three APIs — or shared by
two workspaces — is stored, downloaded, parsed and paid for once.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

import networkx as nx

from . import config
from .schemas import PaperRecord, normalize_title

SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (
    id TEXT PRIMARY KEY, name TEXT NOT NULL, query TEXT NOT NULL, description TEXT DEFAULT '',
    config TEXT DEFAULT '{}', queries TEXT DEFAULT '[]', delta TEXT,
    created_at TEXT, updated_at TEXT, last_run_at TEXT
);
CREATE TABLE IF NOT EXISTS papers (
    id TEXT PRIMARY KEY, title TEXT, abstract TEXT DEFAULT '', tldr TEXT DEFAULT '',
    year INTEGER, pub_date TEXT DEFAULT '', venue TEXT DEFAULT '', authors TEXT DEFAULT '[]',
    doi TEXT DEFAULT '', arxiv_id TEXT DEFAULT '', openalex_id TEXT DEFAULT '', s2_id TEXT DEFAULT '',
    url TEXT DEFAULT '', pdf_url TEXT DEFAULT '', citation_count INTEGER DEFAULT 0,
    counts_by_year TEXT DEFAULT '{}', fields TEXT DEFAULT '[]', is_retracted INTEGER DEFAULT 0,
    refs TEXT DEFAULT '[]', pdf_status TEXT DEFAULT 'none', md_path TEXT DEFAULT '', updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_papers_openalex ON papers(openalex_id);
CREATE TABLE IF NOT EXISTS paper_aliases (alias TEXT PRIMARY KEY, paper_id TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_alias_paper ON paper_aliases(paper_id);
CREATE TABLE IF NOT EXISTS workspace_papers (
    workspace_id TEXT NOT NULL, paper_id TEXT NOT NULL, role TEXT DEFAULT 'neighbor',
    relevance REAL, relevance_reason TEXT DEFAULT '', score REAL DEFAULT 0, pagerank REAL DEFAULT 0,
    cluster INTEGER, is_new INTEGER DEFAULT 0, added_run TEXT, added_reason TEXT DEFAULT '',
    starred INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0, note TEXT DEFAULT '', added_at TEXT,
    PRIMARY KEY (workspace_id, paper_id)
);
CREATE TABLE IF NOT EXISTS workspace_seen (
    workspace_id TEXT NOT NULL, paper_id TEXT NOT NULL, relevance REAL, seen_at TEXT,
    PRIMARY KEY (workspace_id, paper_id)
);
CREATE TABLE IF NOT EXISTS edges (
    workspace_id TEXT NOT NULL, src TEXT NOT NULL, dst TEXT NOT NULL,
    is_new INTEGER DEFAULT 0, added_run TEXT,
    contexts TEXT DEFAULT '[]', context_source TEXT DEFAULT '',
    stance TEXT, confidence REAL, evidence TEXT DEFAULT '', rationale TEXT DEFAULT '', audited_at TEXT,
    PRIMARY KEY (workspace_id, src, dst)
);
CREATE TABLE IF NOT EXISTS clusters (
    workspace_id TEXT NOT NULL, cluster_id INTEGER NOT NULL, label TEXT DEFAULT '', summary TEXT DEFAULT '',
    color_index INTEGER DEFAULT 0, members TEXT DEFAULT '[]', labeled_members TEXT DEFAULT '[]',
    PRIMARY KEY (workspace_id, cluster_id)
);
CREATE TABLE IF NOT EXISTS matrix_rows (
    workspace_id TEXT NOT NULL, paper_id TEXT NOT NULL, data TEXT NOT NULL, source TEXT, model TEXT,
    extracted_at TEXT, PRIMARY KEY (workspace_id, paper_id)
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY, workspace_id TEXT, kind TEXT, status TEXT, started_at TEXT, finished_at TEXT,
    stats TEXT DEFAULT '{}', error TEXT
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, workspace_id TEXT, run_id TEXT, provider TEXT, model TEXT,
    tier TEXT, purpose TEXT, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, priced INTEGER DEFAULT 1,
    cached INTEGER DEFAULT 0, latency_ms INTEGER
);
CREATE INDEX IF NOT EXISTS idx_calls_ws ON llm_calls(workspace_id);
CREATE INDEX IF NOT EXISTS idx_calls_run ON llm_calls(run_id);
CREATE TABLE IF NOT EXISTS llm_cache (key TEXT PRIMARY KEY, response TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS studies (
    id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL, title TEXT, gap TEXT DEFAULT '', subproblem TEXT,
    data TEXT DEFAULT '{}', overview_note TEXT DEFAULT '', created_at TEXT, updated_at TEXT
);
CREATE TABLE IF NOT EXISTS study_papers (
    study_id TEXT NOT NULL, paper_id TEXT NOT NULL, position INTEGER DEFAULT 0, stage TEXT DEFAULT 'core',
    depth TEXT DEFAULT 'read', why TEXT DEFAULT '', look_for TEXT DEFAULT '', status TEXT DEFAULT 'todo',
    note TEXT DEFAULT '', added_by TEXT DEFAULT 'plan', added_at TEXT,
    PRIMARY KEY (study_id, paper_id)
);
-- What the reader has done with a paper: one record per paper, shared by every study and workspace that holds it.
CREATE TABLE IF NOT EXISTS reading (paper_id TEXT PRIMARY KEY, status TEXT DEFAULT 'todo', note TEXT DEFAULT '', updated_at TEXT);
CREATE TABLE IF NOT EXISTS annotations (
    id TEXT PRIMARY KEY, paper_id TEXT NOT NULL, page INTEGER NOT NULL, kind TEXT NOT NULL, source TEXT DEFAULT 'user',
    step INTEGER DEFAULT 0, label TEXT DEFAULT '', color TEXT DEFAULT '', data TEXT DEFAULT '{}', quote TEXT DEFAULT '',
    note TEXT DEFAULT '', created_at TEXT, updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_annotations_paper ON annotations(paper_id, page);
CREATE TABLE IF NOT EXISTS reading_guides (paper_id TEXT PRIMARY KEY, data TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS zotero_links (
    library TEXT NOT NULL, kind TEXT NOT NULL, local_id TEXT NOT NULL, zotero_key TEXT NOT NULL, version INTEGER DEFAULT 0,
    data TEXT DEFAULT '{}', updated_at TEXT, PRIMARY KEY (library, kind, local_id)
);
CREATE TABLE IF NOT EXISTS subproblems (id TEXT PRIMARY KEY, workspace_id TEXT, data TEXT, position INTEGER DEFAULT 0, created_at TEXT);
CREATE TABLE IF NOT EXISTS critiques (id TEXT PRIMARY KEY, workspace_id TEXT, data TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS ideas (id TEXT PRIMARY KEY, workspace_id TEXT, data TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS frontier_briefs (workspace_id TEXT PRIMARY KEY, data TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS chat_messages (
    id TEXT PRIMARY KEY, workspace_id TEXT, role TEXT, content TEXT, sources TEXT DEFAULT '[]', scope TEXT, created_at TEXT,
    study_id TEXT
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, workspace_id TEXT, ts TEXT, level TEXT, stage TEXT, message TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_ws ON events(workspace_id, id);
"""

_JSON_PAPER_FIELDS = ("authors", "counts_by_year", "fields", "refs")
_WP_FIELDS = {"role", "relevance", "relevance_reason", "score", "pagerank", "cluster", "is_new", "starred", "hidden", "note", "added_reason"}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_id(prefix: str = "") -> str:
    return prefix + uuid.uuid4().hex[:12]


class Database:
    def __init__(self, path: Path | str | None = None) -> None:
        self.path = str(path or config.db_path())
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._depth = 0
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute("PRAGMA busy_timeout=5000")
            self._conn.executescript(SCHEMA)
            self._migrate()
            try:
                self._conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS chunks USING fts5("
                    "paper_id UNINDEXED, idx UNINDEXED, section, text, tokenize='porter unicode61')"
                )
                self.fts = True
            except sqlite3.OperationalError:
                # SQLite built without FTS5: fall back to a plain table scored in Python.
                self._conn.execute("CREATE TABLE IF NOT EXISTS chunks (paper_id TEXT, idx INTEGER, section TEXT, text TEXT)")
                self._conn.execute("CREATE INDEX IF NOT EXISTS idx_chunks_paper ON chunks(paper_id)")
                self.fts = False

    def _migrate(self) -> None:
        """Bring a library created by an earlier version up to date. Additive only."""
        columns = {row[1] for row in self._conn.execute("PRAGMA table_info(chat_messages)")}
        if "study_id" not in columns:
            self._conn.execute("ALTER TABLE chat_messages ADD COLUMN study_id TEXT")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_chat_thread ON chat_messages(workspace_id, study_id)")
        if "step" not in {row[1] for row in self._conn.execute("PRAGMA table_info(reading)")}:
            self._conn.execute("ALTER TABLE reading ADD COLUMN step INTEGER DEFAULT 0")
        if int(self._conn.execute("PRAGMA user_version").fetchone()[0]) < 1:
            self._reading_from_studies()
            self._conn.execute("PRAGMA user_version = 1")

    def _reading_from_studies(self) -> None:
        """Reading status and notes used to be kept per study, so a paper on two plans could be read in
        one and untouched in the other. They are now one record per paper. Fold what the studies hold
        into it: the furthest status counts, and notes written in different studies are joined, each
        under the name of the study it came from. The old columns are left as they were."""
        rows = self._conn.execute(
            """SELECT sp.paper_id, sp.status, sp.note, s.title FROM study_papers sp JOIN studies s ON s.id = sp.study_id
               WHERE sp.status != 'todo' OR COALESCE(sp.note, '') != '' ORDER BY sp.added_at""").fetchall()
        rank = {"todo": 0, "reading": 1, "done": 2}
        folded: dict[str, dict] = {}
        for r in rows:
            item = folded.setdefault(r["paper_id"], {"status": "todo", "notes": []})
            if rank.get(r["status"], 0) > rank[item["status"]]:
                item["status"] = r["status"]
            note = (r["note"] or "").strip()
            if note and all(note != n for _, n in item["notes"]):
                item["notes"].append((r["title"] or "a study", note))
        for pid, item in folded.items():
            notes = item["notes"]
            text = notes[0][1] if len(notes) == 1 else "\n\n---\n\n".join(f"*From the study “{title}”*\n\n{note}" for title, note in notes)
            self._conn.execute("INSERT OR IGNORE INTO reading (paper_id, status, note, updated_at) VALUES (?,?,?,?)", (pid, item["status"], text, now_iso()))

    # ── primitives ────────────────────────────────────────────────────────

    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, tuple(params))

    def query(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchall()

    def one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(sql, tuple(params)).fetchone()

    @contextmanager
    def tx(self) -> Iterator[None]:
        """Re-entrant transaction; the lock is held for its whole duration."""
        with self._lock:
            outer = self._depth == 0
            if outer:
                self._conn.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield
            except BaseException:
                self._depth -= 1
                if outer:
                    self._conn.execute("ROLLBACK")
                raise
            else:
                self._depth -= 1
                if outer:
                    self._conn.execute("COMMIT")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ── workspaces ────────────────────────────────────────────────────────

    def create_workspace(self, name: str, query: str, description: str, cfg: dict) -> str:
        wid = new_id("w")
        ts = now_iso()
        self.execute(
            "INSERT INTO workspaces (id, name, query, description, config, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
            (wid, name, query, description, json.dumps(cfg), ts, ts),
        )
        return wid

    def get_workspace(self, wid: str) -> dict | None:
        row = self.one("SELECT * FROM workspaces WHERE id=?", (wid,))
        if not row:
            return None
        ws = dict(row)
        ws["config"] = json.loads(ws["config"] or "{}")
        ws["queries"] = json.loads(ws["queries"] or "[]")
        ws["delta"] = json.loads(ws["delta"]) if ws["delta"] else None
        return ws

    def list_workspaces(self) -> list[dict]:
        rows = self.query(
            """SELECT w.*,
                 (SELECT COUNT(*) FROM workspace_papers wp WHERE wp.workspace_id=w.id AND wp.hidden=0) AS paper_count,
                 (SELECT COUNT(*) FROM workspace_papers wp WHERE wp.workspace_id=w.id AND wp.hidden=0 AND wp.is_new=1) AS new_count,
                 (SELECT COALESCE(SUM(cost_usd),0) FROM llm_calls c WHERE c.workspace_id=w.id) AS total_cost_usd
               FROM workspaces w ORDER BY w.updated_at DESC"""
        )
        return [dict(r) for r in rows]

    def update_workspace(self, wid: str, **fields: Any) -> None:
        if not fields:
            return
        cols, vals = [], []
        for key, value in fields.items():
            if key in ("config", "queries", "delta") and value is not None and not isinstance(value, str):
                value = json.dumps(value)
            cols.append(f"{key}=?")
            vals.append(value)
        cols.append("updated_at=?")
        vals.append(now_iso())
        self.execute(f"UPDATE workspaces SET {', '.join(cols)} WHERE id=?", (*vals, wid))

    def touch_workspace(self, wid: str) -> None:
        """Bump updated_at so clients know graph-level data (stars, stances, PDFs) changed."""
        self.execute("UPDATE workspaces SET updated_at=? WHERE id=?", (now_iso(), wid))

    def delete_workspace(self, wid: str) -> None:
        with self.tx():
            self.execute("DELETE FROM study_papers WHERE study_id IN (SELECT id FROM studies WHERE workspace_id=?)", (wid,))
            for table in ("workspace_papers", "workspace_seen", "subproblems", "studies", "edges", "clusters", "matrix_rows", "runs", "critiques", "ideas", "frontier_briefs", "chat_messages", "events"):
                self.execute(f"DELETE FROM {table} WHERE workspace_id=?", (wid,))
            # Keep llm_calls for the global cost history, but detach them from the workspace list.
            self.execute("DELETE FROM workspaces WHERE id=?", (wid,))
        graph = config.graphs_dir() / f"{wid}.graphml"
        graph.unlink(missing_ok=True)

    def workspace_stats(self, wid: str) -> dict:
        def count(sql: str) -> int:
            return int(self.one(sql, (wid,))[0])

        return {
            "edges": count("SELECT COUNT(*) FROM edges WHERE workspace_id=?"),
            "clusters": count("SELECT COUNT(*) FROM clusters WHERE workspace_id=?"),
            "pdfs_parsed": count(
                "SELECT COUNT(*) FROM workspace_papers wp JOIN papers p ON p.id=wp.paper_id "
                "WHERE wp.workspace_id=? AND wp.hidden=0 AND p.pdf_status='parsed'"
            ),
            "matrix_rows": count("SELECT COUNT(*) FROM matrix_rows WHERE workspace_id=?"),
            "audited_edges": count("SELECT COUNT(*) FROM edges WHERE workspace_id=? AND stance IS NOT NULL"),
            "studies": count("SELECT COUNT(*) FROM studies WHERE workspace_id=?"),
        }

    # ── papers ────────────────────────────────────────────────────────────

    @staticmethod
    def _paper_dict(row: sqlite3.Row) -> dict:
        d = dict(row)
        for key in _JSON_PAPER_FIELDS:
            if key in d:
                d[key] = json.loads(d[key] or ("{}" if key == "counts_by_year" else "[]"))
        if "counts_by_year" in d:
            d["counts_by_year"] = {int(k): v for k, v in d["counts_by_year"].items()}
        if "is_retracted" in d:
            d["is_retracted"] = bool(d["is_retracted"])
        return d

    @staticmethod
    def to_record(paper: dict) -> PaperRecord:
        return PaperRecord(**{k: paper.get(k) for k in PaperRecord.model_fields if k in paper and paper.get(k) is not None})

    def upsert_paper(self, rec: PaperRecord) -> str:
        """Insert or merge a paper, returning its stable ID."""
        aliases = rec.aliases() or [f"t:{normalize_title(rec.title)}|{rec.year or ''}"]
        with self.tx():
            marks = ",".join("?" * len(aliases))
            found = [r["paper_id"] for r in self.query(f"SELECT DISTINCT paper_id FROM paper_aliases WHERE alias IN ({marks})", aliases)]
            if not found:
                pid = "p" + hashlib.sha1(aliases[0].encode()).hexdigest()[:12]
                self.execute(
                    """INSERT OR IGNORE INTO papers (id, title, abstract, tldr, year, pub_date, venue, authors, doi, arxiv_id,
                           openalex_id, s2_id, url, pdf_url, citation_count, counts_by_year, fields, is_retracted, refs, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        pid, rec.title, rec.abstract, rec.tldr, rec.year, rec.pub_date, rec.venue, json.dumps(rec.authors),
                        rec.doi, rec.arxiv_id, rec.openalex_id, rec.s2_id, rec.url, rec.pdf_url, rec.citation_count,
                        json.dumps(rec.counts_by_year), json.dumps(rec.fields), int(rec.is_retracted), json.dumps(rec.refs), now_iso(),
                    ),
                )
            else:
                pid = found[0]
                for other in found[1:]:
                    self._merge_papers(pid, other)
                old = self._paper_dict(self.one("SELECT * FROM papers WHERE id=?", (pid,)))
                merged = {
                    "title": old["title"] or rec.title,
                    "abstract": rec.abstract if len(rec.abstract) > len(old["abstract"] or "") else old["abstract"],
                    "tldr": old["tldr"] or rec.tldr,
                    "year": old["year"] or rec.year,
                    "pub_date": old["pub_date"] or rec.pub_date,
                    "venue": old["venue"] or rec.venue,
                    "authors": json.dumps(old["authors"] if len(old["authors"]) >= len(rec.authors) else rec.authors),
                    "doi": old["doi"] or rec.doi,
                    "arxiv_id": old["arxiv_id"] or rec.arxiv_id,
                    "openalex_id": old["openalex_id"] or rec.openalex_id,
                    "s2_id": old["s2_id"] or rec.s2_id,
                    "url": old["url"] or rec.url,
                    "pdf_url": old["pdf_url"] or rec.pdf_url,
                    "citation_count": max(old["citation_count"] or 0, rec.citation_count),
                    "counts_by_year": json.dumps(rec.counts_by_year or old["counts_by_year"]),
                    "fields": json.dumps(old["fields"] or rec.fields),
                    "is_retracted": int(old["is_retracted"] or rec.is_retracted),
                    "refs": json.dumps(rec.refs or old["refs"]),
                    "updated_at": now_iso(),
                }
                sets = ", ".join(f"{k}=?" for k in merged)
                self.execute(f"UPDATE papers SET {sets} WHERE id=?", (*merged.values(), pid))
            self._conn.executemany("INSERT OR REPLACE INTO paper_aliases (alias, paper_id) VALUES (?,?)", [(a, pid) for a in aliases])
        return pid

    def _merge_papers(self, keep: str, drop: str) -> None:
        """Two stored papers turned out to be the same work; fold `drop` into `keep`."""
        if keep == drop:
            return
        self.execute("UPDATE paper_aliases SET paper_id=? WHERE paper_id=?", (keep, drop))
        self.execute("UPDATE OR IGNORE workspace_papers SET paper_id=? WHERE paper_id=?", (keep, drop))
        self.execute("DELETE FROM workspace_papers WHERE paper_id=?", (drop,))
        self.execute("UPDATE OR IGNORE edges SET src=? WHERE src=?", (keep, drop))
        self.execute("UPDATE OR IGNORE edges SET dst=? WHERE dst=?", (keep, drop))
        self.execute("DELETE FROM edges WHERE src=? OR dst=? OR src=dst", (drop, drop))
        self.execute("UPDATE OR IGNORE study_papers SET paper_id=? WHERE paper_id=?", (keep, drop))
        self.execute("DELETE FROM study_papers WHERE paper_id=?", (drop,))
        # The reader's record follows the work: the further status, and both notes if both were written on.
        mine, theirs = self.reading(keep), self.reading(drop)
        if theirs["status"] != "todo" or theirs["note"] or theirs["step"]:
            rank = {"todo": 0, "reading": 1, "done": 2}
            notes = [n for n in dict.fromkeys((mine["note"].strip(), theirs["note"].strip())) if n]
            self.set_reading(keep, status=max((mine["status"], theirs["status"]), key=lambda v: rank.get(v, 0)), note="\n\n---\n\n".join(notes),
                             step=max(mine["step"], theirs["step"]))
        self.execute("DELETE FROM reading WHERE paper_id=?", (drop,))
        self.execute("UPDATE annotations SET paper_id=? WHERE paper_id=?", (keep, drop))
        self.execute("UPDATE chat_messages SET study_id=? WHERE study_id=?", (f"paper:{keep}", f"paper:{drop}"))
        self.execute("UPDATE OR IGNORE zotero_links SET local_id=? WHERE local_id=? AND kind IN ('item','note','attachment')", (keep, drop))
        self.execute("DELETE FROM zotero_links WHERE local_id=? AND kind IN ('item','note','attachment')", (drop,))
        self.execute("UPDATE OR IGNORE reading_guides SET paper_id=? WHERE paper_id=?", (keep, drop))
        self.execute("DELETE FROM reading_guides WHERE paper_id=?", (drop,))
        self.execute("UPDATE OR IGNORE matrix_rows SET paper_id=? WHERE paper_id=?", (keep, drop))
        self.execute("DELETE FROM matrix_rows WHERE paper_id=?", (drop,))
        if not self.one("SELECT 1 FROM chunks WHERE paper_id=? LIMIT 1", (keep,)):
            self.execute("UPDATE chunks SET paper_id=? WHERE paper_id=?", (keep, drop))
            dropped = self.one("SELECT pdf_status, md_path FROM papers WHERE id=?", (drop,))
            if dropped and dropped["pdf_status"] == "parsed":
                self.execute("UPDATE papers SET pdf_status='parsed', md_path=? WHERE id=?", (dropped["md_path"], keep))
        else:
            self.execute("DELETE FROM chunks WHERE paper_id=?", (drop,))
        self.execute("DELETE FROM papers WHERE id=?", (drop,))

    def find_paper(self, alias: str) -> str | None:
        row = self.one("SELECT paper_id FROM paper_aliases WHERE alias=?", (alias,))
        return row["paper_id"] if row else None

    def get_paper(self, pid: str) -> dict | None:
        row = self.one("SELECT * FROM papers WHERE id=?", (pid,))
        return self._paper_dict(row) if row else None

    def paper_by_title(self, title: str) -> dict | None:
        row = self.one("SELECT * FROM papers WHERE title=? LIMIT 1", (title,))
        return self._paper_dict(row) if row else None

    def set_paper(self, pid: str, **fields: Any) -> None:
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        self.execute(f"UPDATE papers SET {sets} WHERE id=?", (*fields.values(), pid))

    # ── workspace membership ──────────────────────────────────────────────

    def add_to_workspace(self, wid: str, pid: str, role: str, run_id: str, is_new: bool, reason: str = "") -> bool:
        """Returns True when the paper was not in the workspace before."""
        cur = self.execute(
            "INSERT OR IGNORE INTO workspace_papers (workspace_id, paper_id, role, is_new, added_run, added_reason, added_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (wid, pid, role, int(is_new), run_id, reason, now_iso()),
        )
        if cur.rowcount == 0 and role in ("seed", "manual"):
            # Promote an existing neighbour; never demote.
            self.execute(
                "UPDATE workspace_papers SET role=? WHERE workspace_id=? AND paper_id=? AND role='neighbor'", (role, wid, pid)
            )
        return cur.rowcount > 0

    def set_wp(self, wid: str, pid: str, **fields: Any) -> None:
        fields = {k: v for k, v in fields.items() if k in _WP_FIELDS}
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        self.execute(f"UPDATE workspace_papers SET {sets} WHERE workspace_id=? AND paper_id=?", (*fields.values(), wid, pid))

    def workspace_papers(self, wid: str, include_hidden: bool = False) -> list[dict]:
        hidden = "" if include_hidden else "AND wp.hidden=0"
        rows = self.query(
            f"""SELECT p.*, wp.role, wp.relevance, wp.relevance_reason, wp.score, wp.pagerank, wp.cluster, wp.is_new,
                       wp.added_run, wp.added_reason, wp.starred, wp.hidden, wp.note
                FROM workspace_papers wp JOIN papers p ON p.id = wp.paper_id
                WHERE wp.workspace_id=? {hidden}""",
            (wid,),
        )
        return [self._paper_dict(r) for r in rows]

    def workspace_paper(self, wid: str, pid: str) -> dict | None:
        row = self.one(
            """SELECT p.*, wp.role, wp.relevance, wp.relevance_reason, wp.score, wp.pagerank, wp.cluster, wp.is_new,
                      wp.added_run, wp.added_reason, wp.starred, wp.hidden, wp.note
               FROM workspace_papers wp JOIN papers p ON p.id = wp.paper_id
               WHERE wp.workspace_id=? AND wp.paper_id=?""",
            (wid, pid),
        )
        return self._paper_dict(row) if row else None

    def mark_seen(self, wid: str, items: list[tuple[str, float | None]]) -> None:
        """Remember papers that were already triaged for this workspace (kept or rejected), so an
        incremental update never pays to judge the same abstract twice."""
        with self.tx():
            self._conn.executemany(
                "INSERT OR REPLACE INTO workspace_seen (workspace_id, paper_id, relevance, seen_at) VALUES (?,?,?,?)",
                [(wid, pid, rel, now_iso()) for pid, rel in items],
            )

    def seen_ids(self, wid: str) -> set[str]:
        return {r["paper_id"] for r in self.query("SELECT paper_id FROM workspace_seen WHERE workspace_id=?", (wid,))}

    def clear_new_flags(self, wid: str) -> None:
        self.execute("UPDATE workspace_papers SET is_new=0 WHERE workspace_id=?", (wid,))
        self.execute("UPDATE edges SET is_new=0 WHERE workspace_id=?", (wid,))

    # ── edges ─────────────────────────────────────────────────────────────

    def add_edge(self, wid: str, src: str, dst: str, run_id: str, is_new: bool) -> bool:
        if src == dst:
            return False
        cur = self.execute(
            "INSERT OR IGNORE INTO edges (workspace_id, src, dst, is_new, added_run) VALUES (?,?,?,?,?)",
            (wid, src, dst, int(is_new), run_id),
        )
        return cur.rowcount > 0

    def edges(self, wid: str) -> list[dict]:
        rows = self.query("SELECT * FROM edges WHERE workspace_id=?", (wid,))
        out = []
        for r in rows:
            d = dict(r)
            d["contexts"] = json.loads(d["contexts"] or "[]")
            out.append(d)
        return out

    def set_edge(self, wid: str, src: str, dst: str, **fields: Any) -> None:
        if "contexts" in fields and not isinstance(fields["contexts"], str):
            fields["contexts"] = json.dumps(fields["contexts"])
        sets = ", ".join(f"{k}=?" for k in fields)
        self.execute(f"UPDATE edges SET {sets} WHERE workspace_id=? AND src=? AND dst=?", (*fields.values(), wid, src, dst))

    def prune_edges(self, wid: str) -> None:
        """Drop edges whose endpoints left the workspace."""
        self.execute(
            """DELETE FROM edges WHERE workspace_id=? AND (
                 src NOT IN (SELECT paper_id FROM workspace_papers WHERE workspace_id=?) OR
                 dst NOT IN (SELECT paper_id FROM workspace_papers WHERE workspace_id=?))""",
            (wid, wid, wid),
        )

    # ── clusters ──────────────────────────────────────────────────────────

    def clusters(self, wid: str) -> list[dict]:
        rows = self.query("SELECT * FROM clusters WHERE workspace_id=? ORDER BY cluster_id", (wid,))
        out = []
        for r in rows:
            d = dict(r)
            d["members"] = json.loads(d["members"] or "[]")
            d["labeled_members"] = json.loads(d["labeled_members"] or "[]")
            out.append(d)
        return out

    def replace_clusters(self, wid: str, clusters: list[dict]) -> None:
        with self.tx():
            self.execute("DELETE FROM clusters WHERE workspace_id=?", (wid,))
            for c in clusters:
                self.execute(
                    "INSERT INTO clusters (workspace_id, cluster_id, label, summary, color_index, members, labeled_members) VALUES (?,?,?,?,?,?,?)",
                    (wid, c["cluster_id"], c.get("label", ""), c.get("summary", ""), c.get("color_index", 0),
                     json.dumps(c.get("members", [])), json.dumps(c.get("labeled_members", []))),
                )

    # ── matrix ────────────────────────────────────────────────────────────

    def matrix_rows(self, wid: str) -> dict[str, dict]:
        rows = self.query("SELECT * FROM matrix_rows WHERE workspace_id=?", (wid,))
        return {r["paper_id"]: {**json.loads(r["data"]), "source": r["source"], "model": r["model"], "extracted_at": r["extracted_at"]} for r in rows}

    def save_matrix_row(self, wid: str, pid: str, data: dict, source: str, model: str) -> None:
        self.execute(
            "INSERT OR REPLACE INTO matrix_rows (workspace_id, paper_id, data, source, model, extracted_at) VALUES (?,?,?,?,?,?)",
            (wid, pid, json.dumps(data), source, model, now_iso()),
        )

    def edit_matrix_row(self, wid: str, pid: str, patch: dict) -> dict:
        """Apply a hand edit (creating the row if needed) and mark it edited, so that later
        extraction runs leave the user's wording alone."""
        with self.tx():
            row = self.one("SELECT data, source, model FROM matrix_rows WHERE workspace_id=? AND paper_id=?", (wid, pid))
            data = json.loads(row["data"]) if row else {}
            custom = {**(data.get("custom") or {}), **(patch.pop("custom", None) or {})}
            data.update(patch)
            data["custom"] = custom
            data["edited"] = True
            self.execute(
                "INSERT OR REPLACE INTO matrix_rows (workspace_id, paper_id, data, source, model, extracted_at) VALUES (?,?,?,?,?,?)",
                (wid, pid, json.dumps(data), row["source"] if row else "manual", row["model"] if row else "", now_iso()),
            )
        return self.matrix_rows(wid)[pid]

    # ── full-text chunks ──────────────────────────────────────────────────

    def replace_chunks(self, pid: str, chunks: list[tuple[str, str]]) -> None:
        """chunks: (section, text) in document order."""
        with self.tx():
            self.execute("DELETE FROM chunks WHERE paper_id=?", (pid,))
            self._conn.executemany(
                "INSERT INTO chunks (paper_id, idx, section, text) VALUES (?,?,?,?)",
                [(pid, i, section, text) for i, (section, text) in enumerate(chunks)],
            )

    def paper_chunks(self, pid: str) -> list[dict]:
        return [dict(r) for r in self.query("SELECT paper_id, idx, section, text FROM chunks WHERE paper_id=? ORDER BY CAST(idx AS INTEGER)", (pid,))]

    def has_chunks(self, pid: str) -> bool:
        return self.one("SELECT 1 FROM chunks WHERE paper_id=? LIMIT 1", (pid,)) is not None

    def search_chunks(self, paper_ids: list[str], query: str, k: int = 12, per_paper: int = 3) -> list[dict]:
        """BM25 retrieval restricted to a set of papers, capped per paper for source diversity."""
        terms = [t for t in re.findall(r"[A-Za-z0-9][A-Za-z0-9\-]{1,}", query.lower()) if t not in _STOPWORDS]
        if not paper_ids or not terms:
            return []
        marks = ",".join("?" * len(paper_ids))
        if self.fts:
            match = " OR ".join(f'"{t}"' for t in dict.fromkeys(terms))
            rows = self.query(
                f"SELECT paper_id, idx, section, text, bm25(chunks) AS rank FROM chunks "
                f"WHERE chunks MATCH ? AND paper_id IN ({marks}) ORDER BY rank LIMIT ?",
                (match, *paper_ids, k * 6),
            )
            scored = [dict(r) for r in rows]
        else:
            rows = self.query(f"SELECT paper_id, idx, section, text FROM chunks WHERE paper_id IN ({marks})", paper_ids)
            scored = []
            for r in rows:
                text = r["text"].lower()
                hits = sum(text.count(t) for t in set(terms))
                if hits:
                    scored.append({**dict(r), "rank": -hits / (1 + len(text) / 2000)})
            scored.sort(key=lambda d: d["rank"])
        out: list[dict] = []
        taken: dict[str, int] = {}
        for row in scored:
            if taken.get(row["paper_id"], 0) >= per_paper:
                continue
            taken[row["paper_id"]] = taken.get(row["paper_id"], 0) + 1
            out.append(row)
            if len(out) >= k:
                break
        return out

    # ── runs, cost meter, LLM cache ───────────────────────────────────────

    def start_run(self, wid: str, kind: str) -> str:
        rid = new_id("r")
        self.execute("INSERT INTO runs (id, workspace_id, kind, status, started_at) VALUES (?,?,?,?,?)", (rid, wid, kind, "running", now_iso()))
        return rid

    def finish_run(self, rid: str, status: str, stats: dict | None = None, error: str | None = None) -> None:
        self.execute(
            "UPDATE runs SET status=?, finished_at=?, stats=?, error=? WHERE id=?",
            (status, now_iso(), json.dumps(stats or {}), error, rid),
        )

    def log_call(self, *, workspace_id: str | None, run_id: str | None, provider: str, model: str, tier: str, purpose: str,
                 input_tokens: int, output_tokens: int, cost_usd: float, priced: bool, cached: bool, latency_ms: int) -> None:
        self.execute(
            "INSERT INTO llm_calls (ts, workspace_id, run_id, provider, model, tier, purpose, input_tokens, output_tokens, cost_usd, priced, cached, latency_ms) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (now_iso(), workspace_id, run_id, provider, model, tier, purpose, input_tokens, output_tokens, cost_usd, int(priced), int(cached), latency_ms),
        )

    def cache_get(self, key: str) -> str | None:
        row = self.one("SELECT response FROM llm_cache WHERE key=?", (key,))
        return row["response"] if row else None

    def cache_put(self, key: str, response: str) -> None:
        self.execute("INSERT OR REPLACE INTO llm_cache (key, response, created_at) VALUES (?,?,?)", (key, response, now_iso()))

    def run_cost(self, run_id: str) -> dict:
        row = self.one(
            "SELECT COALESCE(SUM(cost_usd),0) AS cost, COUNT(*) AS calls, COALESCE(SUM(cached),0) AS cached FROM llm_calls WHERE run_id=?",
            (run_id,),
        )
        return {"cost_usd": float(row["cost"]), "llm_calls": int(row["calls"]), "cached_calls": int(row["cached"])}

    def workspace_cost(self, wid: str) -> float:
        return float(self.one("SELECT COALESCE(SUM(cost_usd),0) FROM llm_calls WHERE workspace_id=?", (wid,))[0])

    def cost_summary(self, wid: str) -> dict:
        def buckets(column: str) -> list[dict]:
            rows = self.query(
                f"""SELECT {column} AS key, COUNT(*) AS calls, COALESCE(SUM(cached),0) AS cached_calls,
                           COALESCE(SUM(input_tokens),0) AS input_tokens, COALESCE(SUM(output_tokens),0) AS output_tokens,
                           COALESCE(SUM(cost_usd),0) AS cost_usd
                    FROM llm_calls WHERE workspace_id=? GROUP BY {column} ORDER BY cost_usd DESC, calls DESC""",
                (wid,),
            )
            return [dict(r) for r in rows]

        total = self.one(
            """SELECT COUNT(*) AS calls, COALESCE(SUM(cached),0) AS cached_calls, COALESCE(SUM(input_tokens),0) AS input_tokens,
                      COALESCE(SUM(output_tokens),0) AS output_tokens, COALESCE(SUM(cost_usd),0) AS total_usd
               FROM llm_calls WHERE workspace_id=?""",
            (wid,),
        )
        recent = self.query(
            "SELECT ts, model, tier, purpose, input_tokens, output_tokens, cost_usd, cached FROM llm_calls WHERE workspace_id=? ORDER BY id DESC LIMIT 60",
            (wid,),
        )
        return {
            **dict(total),
            "by_tier": buckets("tier"),
            "by_purpose": buckets("purpose"),
            "by_model": buckets("model"),
            "recent": [{**dict(r), "cached": bool(r["cached"])} for r in recent],
        }

    # ── gaps, critiques, chat ─────────────────────────────────────────────

    def replace_subproblems(self, wid: str, subproblems: list[dict]) -> None:
        with self.tx():
            self.execute("DELETE FROM subproblems WHERE workspace_id=?", (wid,))
            for i, sub in enumerate(subproblems):
                self.execute(
                    "INSERT INTO subproblems (id, workspace_id, data, position, created_at) VALUES (?,?,?,?,?)",
                    (sub["id"], wid, json.dumps(sub), i, now_iso()),
                )

    def save_subproblem(self, wid: str, sub: dict) -> None:
        self.execute("UPDATE subproblems SET data=? WHERE workspace_id=? AND id=?", (json.dumps(sub), wid, sub["id"]))

    def subproblems(self, wid: str) -> list[dict]:
        rows = self.query("SELECT data FROM subproblems WHERE workspace_id=? ORDER BY position", (wid,))
        return [json.loads(r["data"]) for r in rows]

    def subproblems_updated_at(self, wid: str) -> str | None:
        row = self.one("SELECT MAX(created_at) FROM subproblems WHERE workspace_id=?", (wid,))
        return row[0] if row else None

    # ── studies ───────────────────────────────────────────────────────────

    def create_study(self, wid: str, title: str, gap: str, subproblem: dict | None) -> str:
        sid = new_id("t")
        ts = now_iso()
        self.execute(
            "INSERT INTO studies (id, workspace_id, title, gap, subproblem, data, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (sid, wid, title, gap, json.dumps(subproblem) if subproblem else None, "{}", ts, ts),
        )
        return sid

    @staticmethod
    def _study_dict(row: sqlite3.Row) -> dict:
        d = dict(row)
        d["subproblem"] = json.loads(d["subproblem"]) if d.get("subproblem") else None
        d["data"] = json.loads(d.get("data") or "{}")
        return d

    def get_study(self, wid: str, sid: str) -> dict | None:
        row = self.one("SELECT * FROM studies WHERE workspace_id=? AND id=?", (wid, sid))
        return self._study_dict(row) if row else None

    def list_studies(self, wid: str) -> list[dict]:
        rows = self.query(
            """SELECT s.*, (SELECT COUNT(*) FROM study_papers sp WHERE sp.study_id=s.id) AS paper_count,
                      (SELECT COUNT(*) FROM study_papers sp JOIN reading r ON r.paper_id = sp.paper_id
                        WHERE sp.study_id=s.id AND r.status='done') AS done_count
               FROM studies s WHERE s.workspace_id=? ORDER BY s.updated_at DESC""",
            (wid,),
        )
        return [self._study_dict(r) for r in rows]

    def update_study(self, sid: str, touch: bool = True, **fields: Any) -> None:
        """`touch=False` leaves `updated_at` alone: a background check is not the reader working on the study."""
        cols, vals = [], []
        for key, value in fields.items():
            if key in ("data", "subproblem") and value is not None and not isinstance(value, str):
                value = json.dumps(value)
            cols.append(f"{key}=?")
            vals.append(value)
        if touch:
            cols.append("updated_at=?")
            vals.append(now_iso())
        self.execute(f"UPDATE studies SET {', '.join(cols)} WHERE id=?", (*vals, sid))

    def delete_study(self, wid: str, sid: str) -> None:
        with self.tx():
            self.execute("DELETE FROM study_papers WHERE study_id=?", (sid,))
            self.execute("DELETE FROM chat_messages WHERE workspace_id=? AND study_id=?", (wid, sid))
            self.execute("DELETE FROM studies WHERE workspace_id=? AND id=?", (wid, sid))
            # The collection stays in Zotero: it is the reader's library. Only the link to it goes.
            self.execute("DELETE FROM zotero_links WHERE local_id=? AND kind IN ('collection','synthesis')", (sid,))

    def study_papers(self, sid: str) -> list[dict]:
        rows = self.query(
            """SELECT p.*, sp.position, sp.stage, sp.depth, sp.why, sp.look_for, COALESCE(r.status, 'todo') AS read_status,
                      COALESCE(r.note, '') AS study_note, sp.added_by
               FROM study_papers sp JOIN papers p ON p.id = sp.paper_id LEFT JOIN reading r ON r.paper_id = sp.paper_id
               WHERE sp.study_id=? ORDER BY sp.position, sp.added_at""",
            (sid,),
        )
        return [self._paper_dict(r) for r in rows]

    def set_study_plan(self, sid: str, items: list[dict]) -> None:
        """Install a (re)generated plan without losing the reader's work: papers the reader added by
        hand stay, and a dropped paper is only removed if the reader has not touched it. Reading
        status and notes belong to the paper, not to the plan, so a paper that comes onto a plan
        already read in another study arrives marked as read, with its notes."""
        with self.tx():
            existing = {r["paper_id"]: dict(r) for r in self.query("SELECT * FROM study_papers WHERE study_id=?", (sid,))}
            planned = {item["paper_id"] for item in items}
            for pid, row in existing.items():
                record = self.reading(pid)
                untouched = record["status"] == "todo" and not record["note"].strip()
                if pid not in planned and row["added_by"] == "plan" and untouched:
                    self.execute("DELETE FROM study_papers WHERE study_id=? AND paper_id=?", (sid, pid))
            for position, item in enumerate(items):
                if item["paper_id"] in existing:
                    self.execute(
                        "UPDATE study_papers SET position=?, stage=?, depth=?, why=?, look_for=? WHERE study_id=? AND paper_id=?",
                        (position, item["stage"], item["depth"], item["why"], item["look_for"], sid, item["paper_id"]),
                    )
                else:
                    self.execute(
                        "INSERT INTO study_papers (study_id, paper_id, position, stage, depth, why, look_for, added_by, added_at) VALUES (?,?,?,?,?,?,?,?,?)",
                        (sid, item["paper_id"], position, item["stage"], item["depth"], item["why"], item["look_for"], "plan", now_iso()),
                    )
            self.execute("UPDATE studies SET updated_at=? WHERE id=?", (now_iso(), sid))

    def add_study_paper(self, sid: str, pid: str, stage: str = "context", why: str = "") -> bool:
        position = int(self.one("SELECT COALESCE(MAX(position), -1) + 1 FROM study_papers WHERE study_id=?", (sid,))[0])
        cur = self.execute(
            "INSERT OR IGNORE INTO study_papers (study_id, paper_id, position, stage, depth, why, added_by, added_at) VALUES (?,?,?,?,?,?,?,?)",
            (sid, pid, position, stage, "read", why, "user", now_iso()),
        )
        self.execute("UPDATE studies SET updated_at=? WHERE id=?", (now_iso(), sid))
        return cur.rowcount > 0

    def set_study_paper(self, sid: str, pid: str, **fields: Any) -> None:
        """A paper's place on one plan (stage, depth, why) is the study's; whether it has been read and
        what was noted on it is the reader's record of the paper, and changes for every study that holds it."""
        allowed = {k: v for k, v in fields.items() if k in ("stage", "depth", "why", "look_for", "position")}
        if allowed:
            sets = ", ".join(f"{k}=?" for k in allowed)
            self.execute(f"UPDATE study_papers SET {sets} WHERE study_id=? AND paper_id=?", (*allowed.values(), sid, pid))
        if "status" in fields or "note" in fields:
            self.set_reading(pid, status=fields.get("status"), note=fields.get("note"))
        if allowed or "status" in fields or "note" in fields:
            self.execute("UPDATE studies SET updated_at=? WHERE id=?", (now_iso(), sid))

    # ── the reader's record of a paper ────────────────────────────────────

    def reading(self, pid: str) -> dict:
        row = self.one("SELECT status, note, step, updated_at FROM reading WHERE paper_id=?", (pid,))
        if not row:
            return {"status": "todo", "note": "", "step": 0, "updated_at": None}
        return {"status": row["status"] or "todo", "note": row["note"] or "", "step": int(row["step"] or 0), "updated_at": row["updated_at"]}

    def set_reading(self, pid: str, status: str | None = None, note: str | None = None, step: int | None = None) -> None:
        """`step` is the reading pass the reader has finished (0 to 3)."""
        current = self.reading(pid)
        self.execute(
            "INSERT OR REPLACE INTO reading (paper_id, status, note, step, updated_at) VALUES (?,?,?,?,?)",
            (pid, status if status is not None else current["status"], note if note is not None else current["note"],
             step if step is not None else current["step"], now_iso()),
        )

    # ── marks on a paper's PDF ────────────────────────────────────────────
    # Like the reading record, these belong to the paper: every study and workspace that holds it sees them.

    @staticmethod
    def _annotation(row: sqlite3.Row) -> dict:
        return {"id": row["id"], "paper_id": row["paper_id"], "page": row["page"], "kind": row["kind"], "source": row["source"] or "user",
                "step": int(row["step"] or 0), "label": row["label"] or "", "color": row["color"] or "", "data": json.loads(row["data"] or "{}"),
                "quote": row["quote"] or "", "note": row["note"] or "", "created_at": row["created_at"], "updated_at": row["updated_at"]}

    def annotations(self, pid: str, source: str | None = None) -> list[dict]:
        rows = self.query("SELECT * FROM annotations WHERE paper_id=? AND (? IS NULL OR source=?) ORDER BY page, rowid", (pid, source, source))
        return [self._annotation(r) for r in rows]

    def get_annotation(self, pid: str, aid: str) -> dict | None:
        row = self.one("SELECT * FROM annotations WHERE paper_id=? AND id=?", (pid, aid))
        return self._annotation(row) if row else None

    def add_annotations(self, pid: str, items: list[dict]) -> list[dict]:
        ts = now_iso()
        ids = []
        with self.tx():
            for item in items:
                aid = item.get("id") or new_id("a")
                ids.append(aid)
                self.execute(
                    """INSERT OR REPLACE INTO annotations (id, paper_id, page, kind, source, step, label, color, data, quote, note, created_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (aid, pid, int(item["page"]), item["kind"], item.get("source") or "user", int(item.get("step") or 0), item.get("label") or "",
                     item.get("color") or "", json.dumps(item.get("data") or {}), item.get("quote") or "", item.get("note") or "", ts, ts),
                )
        return [a for a in (self.get_annotation(pid, aid) for aid in ids) if a]

    def update_annotation(self, pid: str, aid: str, **fields: Any) -> dict | None:
        allowed = {k: v for k, v in fields.items() if k in ("color", "note", "data", "page") and v is not None}
        if "data" in allowed:
            allowed["data"] = json.dumps(allowed["data"])
        if allowed:
            sets = ", ".join(f"{k}=?" for k in allowed)
            self.execute(f"UPDATE annotations SET {sets}, updated_at=? WHERE paper_id=? AND id=?", (*allowed.values(), now_iso(), pid, aid))
        return self.get_annotation(pid, aid)

    def delete_annotations(self, pid: str, ids: list[str] | None = None, source: str | None = None) -> int:
        if ids is not None:
            if not ids:
                return 0
            marks = ",".join("?" * len(ids))
            return self.execute(f"DELETE FROM annotations WHERE paper_id=? AND id IN ({marks})", (pid, *ids)).rowcount
        return self.execute("DELETE FROM annotations WHERE paper_id=? AND (? IS NULL OR source=?)", (pid, source, source)).rowcount

    def replace_annotations(self, pid: str, source: str, items: list[dict]) -> None:
        """Put the marks that came from one place (the guide, Zotero) in place of the ones it gave before."""
        with self.tx():
            self.delete_annotations(pid, source=source)
            self.add_annotations(pid, [{**item, "source": source} for item in items])

    # ── what a study, a paper and its files are called in the reader's Zotero library ──
    # `library` is the Zotero account, so the links made with one account are not used with another.
    # kinds: collection, synthesis (by study id); item, note, attachment (by paper id).

    def zotero_link(self, library: str, kind: str, local_id: str) -> dict | None:
        row = self.one("SELECT * FROM zotero_links WHERE library=? AND kind=? AND local_id=?", (library, kind, local_id))
        return {"key": row["zotero_key"], "version": int(row["version"] or 0), "data": json.loads(row["data"] or "{}"),
                "updated_at": row["updated_at"]} if row else None

    def set_zotero_link(self, library: str, kind: str, local_id: str, key: str, version: int = 0, data: dict | None = None) -> None:
        self.execute(
            "INSERT OR REPLACE INTO zotero_links (library, kind, local_id, zotero_key, version, data, updated_at) VALUES (?,?,?,?,?,?,?)",
            (library, kind, local_id, key, int(version or 0), json.dumps(data or {}), now_iso()),
        )

    def drop_zotero_link(self, library: str, kind: str, local_id: str) -> None:
        self.execute("DELETE FROM zotero_links WHERE library=? AND kind=? AND local_id=?", (library, kind, local_id))

    def reading_guide(self, pid: str) -> dict | None:
        row = self.one("SELECT data FROM reading_guides WHERE paper_id=?", (pid,))
        return json.loads(row["data"]) if row else None

    def save_reading_guide(self, pid: str, guide: dict) -> None:
        self.execute("INSERT OR REPLACE INTO reading_guides (paper_id, data, created_at) VALUES (?,?,?)", (pid, json.dumps(guide), now_iso()))

    def studies_holding(self, pid: str) -> list[dict]:
        """Every study, in any workspace, whose reading plan has this paper."""
        rows = self.query(
            """SELECT s.id AS study_id, s.title, s.workspace_id, w.name AS workspace_name
               FROM study_papers sp JOIN studies s ON s.id = sp.study_id JOIN workspaces w ON w.id = s.workspace_id
               WHERE sp.paper_id=? ORDER BY s.updated_at DESC""", (pid,))
        return [dict(r) for r in rows]

    def remove_study_paper(self, sid: str, pid: str) -> None:
        self.execute("DELETE FROM study_papers WHERE study_id=? AND paper_id=?", (sid, pid))
        self.execute("UPDATE studies SET updated_at=? WHERE id=?", (now_iso(), sid))

    def save_critique(self, wid: str, critique: dict) -> None:
        self.execute(
            "INSERT OR REPLACE INTO critiques (id, workspace_id, data, created_at) VALUES (?,?,?,?)",
            (critique["id"], wid, json.dumps(critique), critique.get("created_at") or now_iso()),
        )

    def critiques(self, wid: str) -> list[dict]:
        rows = self.query("SELECT data FROM critiques WHERE workspace_id=? ORDER BY created_at DESC, rowid DESC", (wid,))
        return [json.loads(r["data"]) for r in rows]

    def delete_critique(self, wid: str, cid: str) -> None:
        self.execute("DELETE FROM critiques WHERE workspace_id=? AND id=?", (wid, cid))

    # Ideas are stored as they were proposed: one batch per request, with the gap it was made for.
    def save_idea_batch(self, wid: str, batch: dict) -> None:
        self.execute(
            "INSERT OR REPLACE INTO ideas (id, workspace_id, data, created_at) VALUES (?,?,?,?)",
            (batch["id"], wid, json.dumps(batch), batch.get("created_at") or now_iso()),
        )

    def idea_batches(self, wid: str) -> list[dict]:
        rows = self.query("SELECT data FROM ideas WHERE workspace_id=? ORDER BY created_at DESC, rowid DESC", (wid,))
        return [json.loads(r["data"]) for r in rows]

    def idea_batch(self, wid: str, bid: str) -> dict | None:
        row = self.one("SELECT data FROM ideas WHERE workspace_id=? AND id=?", (wid, bid))
        return json.loads(row[0]) if row else None

    def delete_idea_batch(self, wid: str, bid: str) -> None:
        self.execute("DELETE FROM ideas WHERE workspace_id=? AND id=?", (wid, bid))

    def save_frontier_brief(self, wid: str, brief: dict | None) -> None:
        if brief is None:
            self.execute("DELETE FROM frontier_briefs WHERE workspace_id=?", (wid,))
        else:
            self.execute("INSERT OR REPLACE INTO frontier_briefs (workspace_id, data, updated_at) VALUES (?,?,?)", (wid, json.dumps(brief), now_iso()))

    def frontier_brief(self, wid: str) -> dict | None:
        row = self.one("SELECT data FROM frontier_briefs WHERE workspace_id=?", (wid,))
        return json.loads(row[0]) if row else None

    def add_chat_message(self, wid: str, role: str, content: str, sources: list[dict], scope: dict | None,
                         study_id: str | None = None) -> dict:
        msg = {"id": new_id("m"), "role": role, "content": content, "sources": sources, "scope": scope, "created_at": now_iso()}
        self.execute(
            "INSERT INTO chat_messages (id, workspace_id, role, content, sources, scope, created_at, study_id) VALUES (?,?,?,?,?,?,?,?)",
            (msg["id"], wid, role, content, json.dumps(sources), json.dumps(scope) if scope else None, msg["created_at"], study_id),
        )
        return msg

    def chat_messages(self, wid: str, study_id: str | None = None) -> list[dict]:
        """One thread per study, plus the workspace-wide thread (study_id None)."""
        rows = self.query("SELECT * FROM chat_messages WHERE workspace_id=? AND study_id IS ? ORDER BY rowid", (wid, study_id))
        return [
            {"id": r["id"], "role": r["role"], "content": r["content"], "sources": json.loads(r["sources"] or "[]"),
             "scope": json.loads(r["scope"]) if r["scope"] else None, "created_at": r["created_at"]}
            for r in rows
        ]

    def clear_chat(self, wid: str, study_id: str | None = None) -> None:
        self.execute("DELETE FROM chat_messages WHERE workspace_id=? AND study_id IS ?", (wid, study_id))

    # ── event log ─────────────────────────────────────────────────────────

    def add_event(self, wid: str, level: str, stage: str, message: str) -> dict:
        ts = now_iso()
        cur = self.execute("INSERT INTO events (workspace_id, ts, level, stage, message) VALUES (?,?,?,?,?)", (wid, ts, level, stage, message))
        if cur.lastrowid and cur.lastrowid % 500 == 0:
            self.execute(
                "DELETE FROM events WHERE workspace_id=? AND id < (SELECT MIN(id) FROM (SELECT id FROM events WHERE workspace_id=? ORDER BY id DESC LIMIT 1500))",
                (wid, wid),
            )
        return {"type": "log", "ts": ts, "level": level, "stage": stage, "message": message}

    def events(self, wid: str, limit: int = 300) -> list[dict]:
        rows = self.query("SELECT ts, level, stage, message FROM events WHERE workspace_id=? ORDER BY id DESC LIMIT ?", (wid, limit))
        return [{"type": "log", **dict(r)} for r in reversed(rows)]

    # ── GraphML ───────────────────────────────────────────────────────────

    def build_graph(self, wid: str) -> nx.DiGraph:
        """Directed citation graph of the visible workspace: edge u → v means u cites v."""
        g = nx.DiGraph()
        for p in self.workspace_papers(wid):
            g.add_node(p["id"], **p)
        for e in self.edges(wid):
            if e["src"] in g and e["dst"] in g:
                g.add_edge(e["src"], e["dst"], **e)
        return g

    def export_graphml(self, wid: str) -> Path:
        g = nx.DiGraph()
        labels = {c["cluster_id"]: c["label"] for c in self.clusters(wid)}
        for p in self.workspace_papers(wid):
            g.add_node(
                p["id"],
                title=p["title"] or "",
                authors="; ".join(p["authors"]),
                year=int(p["year"] or 0),
                venue=p["venue"] or "",
                doi=p["doi"] or "",
                arxiv_id=p["arxiv_id"] or "",
                url=p["url"] or "",
                citation_count=int(p["citation_count"] or 0),
                pagerank=float(p["pagerank"] or 0.0),
                relevance=float(p["relevance"] if p["relevance"] is not None else -1.0),
                cluster=int(p["cluster"] if p["cluster"] is not None else -1),
                cluster_label=labels.get(p["cluster"], ""),
                role=p["role"] or "",
            )
        for e in self.edges(wid):
            if e["src"] in g and e["dst"] in g:
                g.add_edge(e["src"], e["dst"], stance=e["stance"] or "", confidence=float(e["confidence"] or 0.0), evidence=e["evidence"] or "")
        path = config.graphs_dir() / f"{wid}.graphml"
        nx.write_graphml(g, path)
        return path


_STOPWORDS = frozenset(
    "a an and are as at be been but by can could did do does for from had has have how if in into is it its may might "
    "more most not of on or our should so such than that the their them then there these they this those to was we were "
    "what when where which who why will with would you your about across between each over under using use used via paper "
    "papers study work".split()
)
