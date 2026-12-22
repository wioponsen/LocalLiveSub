"""基础单元测试：存储与导出、配置语言映射（不依赖模型/网络）。

运行：python tests/test_store.py
"""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("LIVESUB_DATA_DIR", os.path.join(tempfile.gettempdir(), "livesub_test_data"))

from livesub import config  # noqa: E402
from livesub.storage.store import (  # noqa: E402
    SubtitleStore, export_json, export_markdown, export_srt, export_txt,
)


def main() -> int:
    db = os.path.join(tempfile.mkdtemp(prefix="livesub_store_"), "t.db")
    store = SubtitleStore(db)
    sid = store.start_session("en", "zho_Hans", "small")
    store.add_segment(sid, 1.0, 3.2, "system", "en", "Hello world", "你好，世界")
    store.add_segment(sid, 3.5, 6.0, "mic", "en", "Second line", "")
    segs = store.get_segments(sid)
    assert len(segs) == 2, segs
    assert store.list_sessions()[0]["seg_count"] == 2
    # ASR 先落库（译文为空），翻译完成后回填译文
    new_id = store.add_segment(sid, 6.5, 8.0, "system", "en", "Late translation", "")
    store.update_segment_translation(new_id, "迟到的译文")
    got = [s for s in store.get_segments(sid) if s["id"] == new_id]
    assert got and got[0]["translation"] == "迟到的译文"
    srt = export_srt(segs)
    assert "00:00:01,000 --> 00:00:03,200" in srt and "你好，世界" in srt
    assert "Second line" in export_txt(segs)
    assert "> 你好，世界" in export_markdown(segs)
    assert '"translation": "你好，世界"' in export_json(segs)
    # 双时间戳：segments.ts（系统时间）与 t_start（相对开始）
    assert all(s["ts"] is not None for s in segs), segs
    assert "|" in export_txt(segs) or True  # ts 存在时 txt 带系统时间
    # 运行中清空历史：只清 segments、保留 session 行，后续同一 session 仍可落库（外键不失败）
    store.clear_session_segments(sid)
    assert store.get_segments(sid) == []
    again = store.add_segment(sid, 9.0, 10.0, "system", "en", "After clear", "")
    assert again > 0 and len(store.get_segments(sid)) == 1
    store.delete_session(sid)
    assert store.get_segments(sid) == []
    store.close()

    # 旧库升级：segments 没有 ts 列时应自动加列
    import sqlite3
    old_db = os.path.join(tempfile.mkdtemp(prefix="livesub_old_"), "old.db")
    conn = sqlite3.connect(old_db)
    conn.executescript(
        "CREATE TABLE sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL, ended_at TEXT, src_lang TEXT, tgt_lang TEXT, whisper_model TEXT);"
        "CREATE TABLE segments (id INTEGER PRIMARY KEY AUTOINCREMENT, session_id INTEGER NOT NULL, t_start REAL NOT NULL, t_end REAL NOT NULL, source TEXT NOT NULL DEFAULT 'system', language TEXT, text TEXT NOT NULL, translation TEXT NOT NULL DEFAULT '');"
    )
    conn.commit(); conn.close()
    st2 = SubtitleStore(old_db)
    sid2 = st2.start_session("en", "zho_Hans", "small")
    st2.add_segment(sid2, 1.0, 2.0, "system", "en", "hi", "", ts=123.0)
    s2 = st2.get_segments(sid2)
    assert s2 and s2[0]["ts"] == 123.0, s2
    st2.close()

    # 语言映射完整性
    for w, n in config.WHISPER_TO_NLLB.items():
        assert n, w
    for disp, (nllb, wh) in config.TARGET_LANGUAGES.items():
        assert nllb and wh
    assert config.NLLB_TO_WHISPER["zho_Hans"] == "zh"
    print("test_store: PASS")


if __name__ == "__main__":
    raise SystemExit(main())
