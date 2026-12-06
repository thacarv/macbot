from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sqlite3
from typing import Any
import numpy as np

import config


class MacBotDB:
    """Camada de persistencia SQLite (modo WAL) para o Hub dos robos da casa."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or config.DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        return conn

    def init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS studies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    area TEXT NOT NULL,
                    topic TEXT NOT NULL,
                    title TEXT NOT NULL,
                    spoken_text TEXT NOT NULL,
                    dossier_md TEXT NOT NULL,
                    sources_json TEXT NOT NULL DEFAULT '[]',
                    md_path TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'ready',
                    created_at TEXT NOT NULL,
                    presented_at TEXT
                );

                CREATE INDEX IF NOT EXISTS idx_studies_topic ON studies(topic);
                CREATE INDEX IF NOT EXISTS idx_studies_status ON studies(status);

                CREATE TABLE IF NOT EXISTS study_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    study_id INTEGER NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    section_path TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    embedding BLOB,
                    embedding_dim INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (study_id) REFERENCES studies(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_study_chunks_study ON study_chunks(study_id);

                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    study_id INTEGER,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (study_id) REFERENCES studies(id) ON DELETE SET NULL
                );

                CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS skill_progress (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    topic TEXT NOT NULL,
                    subskill TEXT NOT NULL,
                    level INTEGER NOT NULL DEFAULT 0,
                    checks_passed INTEGER NOT NULL DEFAULT 0,
                    misconceptions TEXT NOT NULL DEFAULT '',
                    study_id INTEGER,
                    last_reviewed_at TEXT,
                    updated_at TEXT NOT NULL,
                    UNIQUE(topic, subskill),
                    FOREIGN KEY (study_id) REFERENCES studies(id) ON DELETE SET NULL
                );

                CREATE INDEX IF NOT EXISTS idx_skill_progress_topic ON skill_progress(topic);
                """
            )
            # Migracao segura caso o banco macbot.db ja exista sem a coluna section_path
            cols = {
                str(r["name"])
                for r in conn.execute("PRAGMA table_info(study_chunks)").fetchall()
            }
            if "section_path" not in cols:
                conn.execute(
                    "ALTER TABLE study_chunks ADD COLUMN section_path TEXT NOT NULL DEFAULT ''"
                )

    # ------------------------------------------------------------------
    # Estudos Feynman (Caderno de Estudos)
    # ------------------------------------------------------------------
    def save_study(
        self,
        *,
        area: str,
        topic: str,
        title: str,
        spoken_text: str,
        dossier_md: str,
        sources: list[dict[str, str]],
        md_path: str,
        status: str = "ready",
    ) -> int:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO studies (
                    area, topic, title, spoken_text, dossier_md,
                    sources_json, md_path, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    area,
                    topic,
                    title,
                    spoken_text,
                    dossier_md,
                    json.dumps(sources, ensure_ascii=False),
                    md_path,
                    status,
                    now,
                ),
            )
            return int(cur.lastrowid)

    def mark_study_presented(self, study_id: int) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                "UPDATE studies SET status = 'presented', presented_at = ? WHERE id = ?",
                (now, study_id),
            )

    def _row_to_study(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        try:
            d["sources"] = json.loads(d.pop("sources_json", "[]"))
        except json.JSONDecodeError:
            d["sources"] = []
        return d

    def get_study(self, study_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM studies WHERE id = ?", (study_id,)).fetchone()
            return self._row_to_study(row)

    def get_latest_study(self, status: str | None = None) -> dict[str, Any] | None:
        with self._connect() as conn:
            if status:
                row = conn.execute(
                    "SELECT * FROM studies WHERE status = ? ORDER BY id DESC LIMIT 1",
                    (status,),
                ).fetchone()
            else:
                row = conn.execute("SELECT * FROM studies ORDER BY id DESC LIMIT 1").fetchone()
            return self._row_to_study(row)

    def list_studies(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, area, topic, title, status, md_path, created_at, presented_at
                FROM studies
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def list_seen_topics(self) -> list[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT DISTINCT topic FROM studies").fetchall()
            return [str(r["topic"]) for r in rows]

    def count_ready_studies(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS n FROM studies WHERE status = 'ready'").fetchone()
            return int(row["n"]) if row else 0

    def get_all_studies(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM studies ORDER BY id ASC").fetchall()
            return [self._row_to_study(r) for r in rows if r is not None]

    # ------------------------------------------------------------------
    # Chunks + Embeddings para RAG (Contextual Header Chunking)
    # ------------------------------------------------------------------
    def save_study_chunks(
        self,
        study_id: int,
        chunks: list[dict[str, str]],
        embeddings: list[np.ndarray | None],
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute("DELETE FROM study_chunks WHERE study_id = ?", (study_id,))
            for idx, (chunk_item, vec) in enumerate(zip(chunks, embeddings)):
                blob: bytes | None = None
                dim = 0
                if vec is not None and len(vec) > 0:
                    arr = np.asarray(vec, dtype=np.float32)
                    blob = arr.tobytes()
                    dim = int(arr.shape[0])
                conn.execute(
                    """
                    INSERT INTO study_chunks (
                        study_id, chunk_index, section_path, content,
                        embedding, embedding_dim, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        study_id,
                        idx,
                        chunk_item.get("section_path", ""),
                        chunk_item.get("content", ""),
                        blob,
                        dim,
                        now,
                    ),
                )

    def get_all_chunks(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT c.id, c.study_id, c.chunk_index, c.section_path, c.content,
                       c.embedding, c.embedding_dim,
                       s.area, s.topic, s.title, s.created_at
                FROM study_chunks c
                JOIN studies s ON s.id = c.study_id
                ORDER BY c.study_id DESC, c.chunk_index ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Historico persistente de conversas
    # ------------------------------------------------------------------
    def save_message(
        self,
        session_id: str,
        role: str,
        content: str,
        study_id: int | None = None,
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO messages (session_id, role, content, study_id, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (session_id, role, content, study_id, now),
            )

    def get_recent_messages(self, session_id: str, limit: int = 12) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT role, content, study_id, created_at
                FROM (
                    SELECT id, role, content, study_id, created_at
                    FROM messages
                    WHERE session_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                )
                ORDER BY id ASC
                """,
                (session_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Configuracoes persistentes do Hub / Robo
    # ------------------------------------------------------------------
    def get_setting(self, key: str, default: Any = None) -> Any:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            if row is None:
                return default
            try:
                return json.loads(str(row["value"]))
            except json.JSONDecodeError:
                return str(row["value"])

    def set_setting(self, key: str, value: Any) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        serialized = json.dumps(value, ensure_ascii=False)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, serialized, now),
            )

    def get_study_config(self) -> dict[str, Any]:
        default_areas = [
            "biologia",
            "fisica",
            "psicologia",
            "neurociencia",
            "computacao",
            "astronomia",
        ]
        scope = str(self.get_setting("study_scope", "focus_areas"))
        if scope not in ("focus_areas", "any_topic"):
            scope = "focus_areas"
        areas = self.get_setting("study_areas", default_areas)
        if not isinstance(areas, list) or not areas:
            areas = default_areas
        return {"scope": scope, "areas": [str(a) for a in areas]}

    def set_study_config(
        self,
        *,
        scope: str | None = None,
        areas: list[str] | None = None,
    ) -> dict[str, Any]:
        if scope in ("focus_areas", "any_topic"):
            self.set_setting("study_scope", scope)
        if areas is not None and len(areas) > 0:
            self.set_setting("study_areas", [str(a).strip().lower() for a in areas if str(a).strip()])
        return self.get_study_config()

    def get_voice_config(self) -> dict[str, Any] | None:
        val = self.get_setting("voice_config", None)
        return val if isinstance(val, dict) else None

    def set_voice_config(self, voice_cfg: dict[str, Any]) -> dict[str, Any]:
        self.set_setting("voice_config", voice_cfg)
        return voice_cfg

    # ------------------------------------------------------------------
    # Mapa de Maestria Socratico (niveis 0-5 + revisao espacada)
    # ------------------------------------------------------------------
    def upsert_skill_plan(
        self,
        topic: str,
        subskills: list[str],
        study_id: int | None = None,
    ) -> dict[str, Any]:
        now = datetime.now().isoformat(timespec="seconds")
        clean_topic = topic.strip()
        clean_subs = [s.strip() for s in subskills if isinstance(s, str) and s.strip()][:8]
        with self._connect() as conn:
            for sub in clean_subs:
                conn.execute(
                    """
                    INSERT INTO skill_progress (
                        topic, subskill, level, checks_passed, misconceptions,
                        study_id, last_reviewed_at, updated_at
                    )
                    VALUES (?, ?, 0, 0, '', ?, NULL, ?)
                    ON CONFLICT(topic, subskill) DO UPDATE SET
                        study_id = COALESCE(excluded.study_id, skill_progress.study_id),
                        updated_at = excluded.updated_at
                    """,
                    (clean_topic, sub, study_id, now),
                )
        maps = self.get_skill_maps(topic=clean_topic)
        return maps[0] if maps else {"topic": clean_topic, "overall_pct": 0, "subskills": []}

    def update_skill_level(
        self,
        topic: str,
        subskill: str,
        level: int,
        *,
        misconception: str | None = None,
        check_passed: bool = True,
        study_id: int | None = None,
    ) -> dict[str, Any]:
        now = datetime.now().isoformat(timespec="seconds")
        clean_topic = topic.strip()
        clean_sub = subskill.strip()
        clamped_level = max(0, min(5, int(level)))
        misc = (misconception or "").strip()

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id, level, checks_passed, misconceptions FROM skill_progress WHERE lower(topic) = lower(?) AND lower(subskill) = lower(?)",
                (clean_topic, clean_sub),
            ).fetchone()
            if existing:
                new_checks = int(existing["checks_passed"]) + (1 if check_passed else 0)
                new_misc = misc if misc else str(existing["misconceptions"] or "")
                conn.execute(
                    """
                    UPDATE skill_progress
                    SET level = ?, checks_passed = ?, misconceptions = ?,
                        last_reviewed_at = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (clamped_level, new_checks, new_misc, now, now, int(existing["id"])),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO skill_progress (
                        topic, subskill, level, checks_passed, misconceptions,
                        study_id, last_reviewed_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        clean_topic,
                        clean_sub,
                        clamped_level,
                        1 if check_passed else 0,
                        misc,
                        study_id,
                        now,
                        now,
                    ),
                )
        maps = self.get_skill_maps(topic=clean_topic)
        return maps[0] if maps else {"topic": clean_topic, "overall_pct": 0, "subskills": []}

    def get_skill_maps(self, topic: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if topic and topic.strip():
                rows = conn.execute(
                    """
                    SELECT * FROM skill_progress
                    WHERE lower(topic) = lower(?)
                    ORDER BY id ASC
                    """,
                    (topic.strip(),),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT * FROM skill_progress
                    ORDER BY updated_at DESC, id ASC
                    """
                ).fetchall()

        grouped: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            item = dict(r)
            grouped.setdefault(item["topic"], []).append(item)

        result: list[dict[str, Any]] = []
        for t_name, subs in grouped.items():
            total_possible = max(1, len(subs) * 5)
            earned = sum(int(s["level"]) for s in subs)
            overall_pct = int(round((earned / float(total_possible)) * 100))

            # Foco atual: primeira sub-habilidade ainda abaixo de 4/5
            incomplete = [s for s in subs if int(s["level"]) < 4]
            current_focus = incomplete[0]["subskill"] if incomplete else None

            # Revisao espacada: sub-habilidade com nivel >= 2 revisada ha mais tempo
            reviewable = [s for s in subs if int(s["level"]) >= 2]
            reviewable.sort(key=lambda s: str(s.get("last_reviewed_at") or ""))
            due_review = reviewable[0]["subskill"] if reviewable else None

            result.append(
                {
                    "topic": t_name,
                    "overall_pct": overall_pct,
                    "current_focus": current_focus,
                    "due_review": due_review,
                    "subskills": [
                        {
                            "subskill": s["subskill"],
                            "level": int(s["level"]),
                            "checks_passed": int(s["checks_passed"]),
                            "misconceptions": s["misconceptions"],
                            "last_reviewed_at": s["last_reviewed_at"],
                        }
                        for s in subs
                    ],
                }
            )
        return result


_db_singleton: MacBotDB | None = None


def get_db() -> MacBotDB:
    global _db_singleton
    if _db_singleton is None:
        _db_singleton = MacBotDB()
    return _db_singleton
