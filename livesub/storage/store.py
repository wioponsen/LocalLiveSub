"""订阅记录存储（SQLite）与导出。"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from .. import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    src_lang TEXT,
    tgt_lang TEXT,
    whisper_model TEXT
);
CREATE TABLE IF NOT EXISTS segments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    t_start REAL NOT NULL,
    t_end REAL NOT NULL,
    ts REAL,
    source TEXT NOT NULL DEFAULT 'system',
    language TEXT,
    text TEXT NOT NULL,
    translation TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_segments_session ON segments(session_id);
"""


def _iso(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts if ts is not None else time.time(), tz=timezone.utc).astimezone()
    return dt.isoformat(timespec="seconds")


class SubtitleStore:
    """线程安全的 SQLite 存储。"""

    def __init__(self, db_path: str | Path | None = None) -> None:
        self.db_path = Path(db_path) if db_path else config.DB_PATH
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)
        # 老库升级：segments 增加系统时间戳列 ts（Unix 秒）
        try:
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(segments)").fetchall()}
            if "ts" not in cols:
                self._conn.execute("ALTER TABLE segments ADD COLUMN ts REAL")
                self._conn.commit()
        except Exception:
            pass
        self._cur_session: int | None = None
        self._cur_start: float | None = None

    # ---- sessions ---------------------------------------------------------
    def start_session(self, src_lang: str, tgt_lang: str, whisper_model: str) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO sessions(started_at, src_lang, tgt_lang, whisper_model) VALUES (?,?,?,?)",
                (_iso(), src_lang, tgt_lang, whisper_model),
            )
            self._conn.commit()
            self._cur_session = int(cur.lastrowid)
            self._cur_start = time.monotonic()
            return self._cur_session

    def end_session(self) -> None:
        with self._lock:
            if self._cur_session is not None:
                self._conn.execute(
                    "UPDATE sessions SET ended_at=? WHERE id=?", (_iso(), self._cur_session)
                )
                self._conn.commit()
            self._cur_session = None
            self._cur_start = None

    @property
    def session_id(self) -> int | None:
        return self._cur_session

    def session_start_mono(self) -> float | None:
        return self._cur_start

    def list_sessions(self, limit: int = 50) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                """SELECT s.*, (SELECT COUNT(*) FROM segments g WHERE g.session_id = s.id) AS seg_count
                   FROM sessions s ORDER BY s.id DESC LIMIT ?""",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- segments ---------------------------------------------------------
    def add_segment(
        self,
        session_id: int,
        t_start: float,
        t_end: float,
        source: str,
        language: str,
        text: str,
        translation: str,
        ts: float | None = None,
    ) -> int:
        """ts 为系统时间（Unix 秒）；不传则用当前时间。"""
        if ts is None:
            ts = time.time()
        with self._lock:
            cur = self._conn.execute(
                """INSERT INTO segments(session_id, t_start, t_end, ts, source, language, text, translation)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (session_id, t_start, t_end, float(ts), source, language, text, translation),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def update_segment_translation(self, seg_id: int, translation: str) -> None:
        """ASR 先落库（translation 为空），翻译完成后回填译文。"""
        with self._lock:
            self._conn.execute(
                "UPDATE segments SET translation=? WHERE id=?", (translation or "", int(seg_id))
            )
            self._conn.commit()

    def get_segments(self, session_id: int | None = None) -> list[dict]:
        with self._lock:
            if session_id is None:
                sid = self._cur_session
                if sid is None:
                    return []
            else:
                sid = session_id
            rows = self._conn.execute(
                "SELECT * FROM segments WHERE session_id=? ORDER BY t_start, id", (sid,)
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_session(self, session_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM segments WHERE session_id=?", (session_id,))
            self._conn.execute("DELETE FROM sessions WHERE id=?", (session_id,))
            self._conn.commit()

    def clear_session_segments(self, session_id: int) -> None:
        """只清空该会话的字幕记录，保留会话行（运行中清空历史时用：
        Pipeline 仍持有一个有效 session_id，避免后续 add_segment 触发外键失败）。"""
        with self._lock:
            self._conn.execute("DELETE FROM segments WHERE session_id=?", (session_id,))
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 导出
# ---------------------------------------------------------------------------
def _fmt_srt_time(seconds: float) -> str:
    if seconds < 0:
        seconds = 0.0
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _fmt_clock(seconds: float) -> str:
    s = int(seconds)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def export_srt(segments: Iterable[dict]) -> str:
    blocks = []
    for i, seg in enumerate(segments, 1):
        start = seg.get("t_start", 0.0) or 0.0
        end = seg.get("t_end", start) or start
        if end <= start:
            end = start + 0.5
        lines = [str(i), f"{_fmt_srt_time(start)} --> {_fmt_srt_time(end)}"]
        if seg.get("text"):
            lines.append(seg["text"])
        if seg.get("translation") and seg["translation"] != seg.get("text"):
            lines.append(seg["translation"])
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) + ("\n" if blocks else "")


def _wall_clock(ts) -> str:
    """Unix 时间戳 → 本地 HH:MM:SS；无则空串。"""
    if not ts:
        return ""
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%H:%M:%S")
    except Exception:
        return ""


def _stamp(seg: dict) -> str:
    """双时间戳：系统时间 | 相对开始时间（无系统时间则只显示相对）。"""
    rel = _fmt_clock(seg.get("t_start", 0.0) or 0.0)
    wall = _wall_clock(seg.get("ts"))
    return f"{wall} | {rel}" if wall else rel


def export_txt(segments: Iterable[dict]) -> str:
    lines = []
    for seg in segments:
        stamp = _stamp(seg)
        lines.append(f"[{stamp}] {seg.get('text', '')}")
        if seg.get("translation"):
            lines.append(f"          {seg['translation']}")
    return "\n".join(lines) + ("\n" if lines else "")


def export_markdown(segments: Iterable[dict]) -> str:
    lines = ["# 字幕记录", ""]
    for seg in segments:
        stamp = _stamp(seg)
        lines.append(f"**[{stamp}]** {seg.get('text', '')}  ")
        if seg.get("translation"):
            lines.append(f"> {seg['translation']}")
        lines.append("")
    return "\n".join(lines)


def export_json(segments: Iterable[dict], session: dict | None = None) -> str:
    payload = {
        "session": session or {},
        "segments": list(segments),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2)


EXPORTERS = {
    "srt": ("SRT 字幕 (.srt)", export_srt),
    "txt": ("文本 (.txt)", export_txt),
    "md": ("Markdown (.md)", export_markdown),
    "json": ("JSON (.json)", export_json),
}
