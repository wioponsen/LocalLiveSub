"""不依赖模型/网络的单元测试：音频下混、长句切分与拼接、配置与迁移。

运行：python tests/test_units.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("LIVESUB_DATA_DIR", os.path.join(tempfile.gettempdir(), "livesub_test_data"))

from livesub.audio.capture import downmix_interleaved  # noqa: E402
from livesub.translate.nllb import join_translations, split_long_text  # noqa: E402


def test_downmix() -> None:
    x = np.array([1.0, 3.0, 5.0, 7.0], dtype=np.float32)
    assert np.allclose(downmix_interleaved(x, 2), [2.0, 6.0])
    assert np.allclose(downmix_interleaved(x, 1), x)
    # 交织立体声下混后时长不翻倍（修复前会翻倍并把声音弄乱）
    mono = np.ones(16000 * 3, dtype=np.float32)
    inter = np.stack([mono, mono], axis=1).reshape(-1)
    assert downmix_interleaved(inter, 2).size == 16000 * 3


def test_split_long_text() -> None:
    long_en = (
        "Artificial intelligence is transforming the way we live and work every single "
        "day, and it is becoming increasingly important for everyone to understand how "
        "these systems operate."
    )
    segs = split_long_text(long_en)
    assert len(segs) == 2 and all(len(s) < 100 for s in segs), segs
    short = "Hello everyone, welcome to today's meeting."
    assert split_long_text(short) == [short]
    cn = (
        "非常感谢大家今天能够在百忙之中抽出时间来参加这次会议，我们会在今天下午之前"
        "把方案发到群里，请大家留意查收，如果有任何问题可以随时联系我们。"
    )
    assert len(split_long_text(cn)) >= 2
    assert join_translations(["人工智能正在改变", "我们每天生活的方式"], "zho_Hans") == (
        "人工智能正在改变我们每天生活的方式"
    )
    assert join_translations(["Hello.", "World."], "eng_Latn") == "Hello. World."


def test_config_paths() -> None:
    from livesub import config

    # 数据库与设置固定在程序目录（LIVESUB_DATA_DIR 可覆盖）；模型目录在 DATA_DIR/models 下
    assert config.DB_PATH == config.DATA_DIR / "livesub.db"
    assert config.SETTINGS_PATH == config.DATA_DIR / "settings.json"
    assert config.MODELS_DIR == config.DATA_DIR / "models"
    assert "merge_gap_ms" in config.DEFAULT_SETTINGS


def test_migrate_models_merge() -> None:
    """模型迁移必须递归合并：目标已有部分模型时，缺失的其余模型也要迁过去；
    且只遍历模型目录本身（模型目录外的其它数据不碰）。"""
    import pathlib
    from livesub import config

    root = pathlib.Path(tempfile.mkdtemp(prefix="livesub_mig_"))
    app = root / "app"                     # 模拟程序目录：里面除了 models 还有各种别的文件
    (app / "livesub").mkdir(parents=True)
    (app / "livesub" / "x.py").write_text("x")
    (app / "docs").mkdir()
    (app / "docs" / "a.md").write_text("doc")
    (app / "tmp").mkdir()
    (app / "tmp" / "junk.txt").write_text("junk")
    (app / "livesub.db").write_bytes(b"db")
    (app / "settings.json").write_text("{}", encoding="utf-8")

    src = app / "models"                   # 当前模型目录
    dst = root / "newplace" / "models"     # 目标模型目录
    (src / "whisper-x").mkdir(parents=True)
    (src / "whisper-x" / "model.bin").write_bytes(b"a" * 100)
    (src / "nllb").mkdir(parents=True)
    (src / "nllb" / "model.bin").write_bytes(b"b" * 300)
    (src / "CACHEDIR.TAG").write_text("x", encoding="utf-8")
    # 目标里已经有 whisper-x（旧版只迁移了它）
    (dst / "whisper-x").mkdir(parents=True)
    (dst / "whisper-x" / "model.bin").write_bytes(b"a" * 100)

    desc = config.describe_models_migration(src, dst)
    d = {name: size for name, size in desc}
    assert d.get("nllb") == 300, desc
    assert d.get("whisper-x") == 0, desc

    res = config.migrate_models(src, dst)
    assert "nllb/model.bin" in res["moved"], res
    assert "whisper-x/model.bin" in res["skipped"], res
    assert not res["failed"], res
    assert (dst / "nllb" / "model.bin").read_bytes() == b"b" * 300
    assert (dst / "whisper-x" / "model.bin").read_bytes() == b"a" * 100   # 不覆盖
    # 程序目录里的其它数据（docs / livesub / tmp / livesub.db / settings.json）纹丝未动
    assert (app / "docs" / "a.md").exists() and (app / "livesub" / "x.py").exists()
    assert (app / "tmp" / "junk.txt").exists() and (app / "livesub.db").exists()
    assert (app / "settings.json").exists()
    assert not (dst.parent / "docs").exists() and not (dst.parent / "livesub").exists()


def test_set_models_dir_pointer() -> None:
    from livesub import config

    old_app = config._APP_DIR
    saved = (config.DATA_DIR, config.MODELS_DIR, config.DB_PATH, config.SETTINGS_PATH)
    saved_env = os.environ.pop("LIVESUB_DATA_DIR", None)
    tmp = Path(tempfile.mkdtemp(prefix="livesub_ptr_"))
    new_dir = tmp / "my-models"
    new_dir.mkdir()
    try:
        config._APP_DIR = tmp
        config.DATA_DIR = tmp          # 默认 models = <DATA_DIR>/models = tmp/models
        config.set_models_dir(new_dir)
        loc = tmp / config.MODELS_LOCATION_FILE
        assert loc.exists() and loc.read_text(encoding="utf-8").strip() == str(new_dir.resolve())
        assert config.MODELS_DIR == new_dir.resolve()
        # 数据库/设置路径不随模型目录变
        assert config.DB_PATH == saved[2] and config.SETTINGS_PATH == saved[3]
        # 切回默认 models 位置：指针文件删除
        config.set_models_dir(tmp / "models")
        assert not loc.exists()
        assert config.MODELS_DIR == (tmp / "models").resolve()
    finally:
        config._APP_DIR = old_app
        config.DATA_DIR, config.MODELS_DIR, config.DB_PATH, config.SETTINGS_PATH = saved
        if saved_env is not None:
            os.environ["LIVESUB_DATA_DIR"] = saved_env


def test_audio_reconfigure():
    """AudioSources.reconfigure 运行中热切换：只增删/替换变化的来源，不重建帧队列。"""
    import queue
    import time

    from livesub.audio import capture

    created = []

    class FakeSrc(capture.FrameSource):
        def __init__(self, frame_q, kind, device=None, recorder=None):
            super().__init__(frame_q, recorder=recorder)
            self.kind = kind
            self.device = device

        def _run(self):
            while not self._stop.is_set():
                time.sleep(0.01)

    orig_sys, orig_mic, orig_sleep = capture.SystemAudioSource, capture.MicrophoneSource, capture.time.sleep
    capture.SystemAudioSource = lambda q, device=None, recorder=None: (created.append(("system", device)) or FakeSrc(q, "system", device, recorder=recorder))
    capture.MicrophoneSource = lambda q, device=None, recorder=None: (created.append(("mic", device)) or FakeSrc(q, "mic", device, recorder=recorder))
    capture.time.sleep = lambda x: None
    try:
        src = capture.AudioSources()
        q = src.frame_q
        src.start("system")
        assert list(src.sources) == ["system"] and created == [("system", None)]
        created.clear()
        assert src.reconfigure("both", "mic1") == []
        assert sorted(src.sources) == ["mic", "system"] and created == [("mic", "mic1")]
        assert src.frame_q is q, "热切换不应重建帧队列"
        created.clear()
        src.reconfigure("both", "mic1")          # 无变化：不新建
        assert created == []
        src.reconfigure("both", "mic2")          # 换麦克风：只替换 mic
        assert created == [("mic", "mic2")] and src.sources["mic"].device == "mic2"
        created.clear()
        src.reconfigure("system")                # 只留 system
        assert list(src.sources) == ["system"] and created == []
        src.stop()
        assert src.sources == {}
    finally:
        capture.SystemAudioSource, capture.MicrophoneSource, capture.time.sleep = orig_sys, orig_mic, orig_sleep


def test_sentence_prefix_split():
    """候选长句的完整句前缀拆分（音频级切分）：
    - 句界识别（中英标点、小数点/缩写/短句保护）；
    - 前缀（完整句累计）达到目标长度且之后还有未说完的剩余句时，按词级时间戳
      切前缀音频：前缀作为 prefix final（extra.prefix_final）发出，Segmenter 把
      剩余音频迁到新 utt_id 继续候选（最终识别不再整段重识别前缀）；
    - 关闭句界拆分时（sentence_split_enabled=False）退回旧行为（不拆）。"""
    import queue
    import time
    from livesub import config as cfg
    from livesub.asr.whisper_engine import AsrResult
    from livesub.core.pipeline import Pipeline, _Segmenter, _Utterance, _split_complete_sentences

    sp = _split_complete_sentences
    assert sp("Hello everyone, welcome to today's meeting.") == ["Hello everyone, welcome to today's meeting."]
    assert sp("Hello everyone, welcome to today's meeting. The weather is nice today.") == [
        "Hello everyone, welcome to today's meeting.", "The weather is nice today."]
    assert sp("Version 3.14 is out. We upgrade") == ["Version 3.14 is out."]
    assert sp("No punctuation and keeps going") == []
    assert sp("你好，欢迎参加今天的会议。今天天气不错") == ["你好，欢迎参加今天的会议。"]
    assert sp("Hi. Ok.") == []
    assert sp("A. B. C. is short") == []

    class _Col:
        def __init__(self):
            self.partials, self.asr, self.finals, self.errors = [], [], [], []
        def _on_partial(self, s): self.partials.append(s)
        def _on_asr_final(self, s): self.asr.append(s)
        def _on_final(self, s): self.finals.append(s)
        def _on_status(self, t): pass
        def _on_progress(self, t): pass
        def _on_error(self, t): self.errors.append(t)
        def _on_warn(self, t): pass
        def _on_level(self, v): pass
        def _on_started(self): pass
        def _on_stopped(self): pass
        def _on_session(self, s): pass
        def _on_download_progress(self, i): pass

    sa = 16000
    t1 = "Hello everyone, welcome to today's meeting."
    t2 = "The weather is really nice today."

    def _words(a, b, text):
        ws = text.split()
        step = (b - a) / len(ws)
        return [(a + i * step, a + (i + 1) * step, (" " + w if i else w)) for i, w in enumerate(ws)]

    def _mk(split_enabled=True):
        settings = dict(cfg.DEFAULT_SETTINGS)
        settings.update({"translation_enabled": False, "source_lang": "English",
                         "sentence_split_enabled": split_enabled})
        col = _Col()
        p = Pipeline(settings, None, col)
        p._translate_settings = (None, "zho_Hans", "中文（简体）")
        seg = _Segmenter(p, queue.Queue())
        seg._seg_counter = 1
        p._segmenter = seg
        return p, col, seg

    p, col, seg = _mk()
    # 用 3 句文本：t1 短（35 字符/2s，未达 5s/40 字符目标）→ 不切，等累计够长；
    # t1+t2 前缀够长且 t3 已开始（有剩余）→ 在 t2 句末（4.0s）切开，prefix 为 t1+t2
    t3 = "Let's go for a walk in the park after lunch."
    audio = np.zeros(7 * sa, dtype=np.float32)
    words3 = _words(0, 2.0, t1) + _words(2.0, 4.0, t2) + _words(4.0, 6.0, t3)
    text3 = t1 + " " + t2 + " " + t3
    res = AsrResult(text3, "en", 0.99, 7.0, segments=[(0.0, 6.0, text3, words3)])
    # 较短前缀（只有 t1 完成）未满足目标：不切
    r_short = AsrResult(t1 + " " + "The weather is", "en", 0.99, 7.0,
                        segments=[(0.0, 7.0, t1 + " The weather is",
                                   _words(0, 2.0, t1) + _words(2.0, 3.5, "The weather is"))])
    assert p._try_prefix_split(r_short, 10, "system", 0.0, 7.0, audio, None, "zho_Hans", "中文（简体）") is None
    assert p._prefix_final_count == 0 and not col.asr
    # 看到够长的前缀（t1+t2，t3 已有剩余）→ 立即切出 prefix final
    #（v0.5.3 起不再要求连续两次 partial 完全一致：Whisper partial 会改写词，
    # “足够长 + 完整句界 + 有剩余” 本身已能防止切出过短碎片）
    assert p._try_prefix_split(res, 10, "system", 0.0, 7.0, audio, None, "zho_Hans", "中文（简体）") is True
    assert p._prefix_final_count == 1 and len(col.asr) == 1
    a = col.asr[0]
    assert a.extra.get("prefix_final") is True and a.text == (t1 + " " + t2), (a.extra, a.text)
    assert abs((a.t_start or 0.0) - 0.0) < 1e-3 and abs((a.t_end or 0.0) - 4.0) < 1e-2, (a.t_start, a.t_end)
    assert 10 in p._cancelled
    # Segmenter 收到切分事件：剩余 3s 音频迁到新 utt，t_start 前进到切点 4.0
    st = seg._state("system")
    st.utt = _Utterance(seg_id=10, source="system", t_start=0.0, last_voice_t=7.0, audio=[audio])
    assert seg._apply_splits(time.monotonic())
    new_utt = st.utt
    assert new_utt.seg_id != 10
    assert abs(new_utt.t_start - 4.0) < 1e-3 and abs(new_utt.duration() - 3.0) < 1e-3, (
        new_utt.t_start, new_utt.duration())
    # 新 utt 还能继续切它的下一句（不同 utt id 不相互干扰）
    t2b = "The weather is really nice today and everyone wants to go outside."
    res2 = AsrResult(t2b + " Let's go", "en", 0.99, 4.0,
                     segments=[(0.0, 4.0, t2b + " Let's go",
                                _words(0, 2.0, t2b) + _words(2.0, 4.0, "Let's go"))])
    assert p._try_prefix_split(res2, new_utt.seg_id, "system", 4.0, 8.0, new_utt.concat(),
                               None, "zho_Hans", "中文（简体）") is True
    assert p._prefix_final_count == 2 and col.asr[-1].text == t2b
    assert abs((col.asr[-1].t_start or 0.0) - 4.0) < 1e-3 and abs((col.asr[-1].t_end or 0.0) - 6.0) < 1e-2

    # 关闭开关：不拆分（旧行为）
    p2, col2, seg2 = _mk(split_enabled=False)
    assert p2._try_prefix_split(res, 11, "system", 0.0, 6.0, audio, None, "zho_Hans", "中文（简体）") is None
    assert p2._try_prefix_split(res, 11, "system", 0.0, 6.0, audio, None, "zho_Hans", "中文（简体）") is None
    assert p2._prefix_final_count == 0 and not col2.asr

    # 剩余音频太短（离末尾 < 0.25s）：不切，留给自然 final
    short = np.zeros(int(2.1 * sa), dtype=np.float32)
    p3, col3, seg3 = _mk()
    res3 = AsrResult(t1, "en", 0.99, 2.1, segments=[(0.0, 2.0, t1, _words(0, 2.0, t1))])
    assert p3._try_prefix_split(res3, 12, "system", 0.0, 2.1, short, None, "zho_Hans", "中文（简体）") is None
    assert p3._try_prefix_split(res3, 12, "system", 0.0, 2.1, short, None, "zho_Hans", "中文（简体）") is None
    assert p3._prefix_final_count == 0

    # 自然 final 已排队（_finalising）后，迟到 partial 不得再拆前缀（防重复字幕）
    p4, col4, seg4 = _mk()
    p4._enqueue_asr("final", 13, "system", 0.0, 6.0, audio, True)
    assert p4._try_prefix_split(res, 13, "system", 0.0, 6.0, audio, None, "zho_Hans", "中文（简体）") is None
    assert p4._prefix_final_count == 0

    # 兜底剥离：已切前缀的 utt 若最终识别文本仍带前缀（例如音频未来得及切），剥掉前缀
    assert p4._strip_prefix_text("Hello everyone, welcome to today's meeting. Next part",
                                 t1) == "Next part"

    # ---- 中文：Whisper 常常不输出句末标点 → 退化为按 ASR 分段边界切（仍受目标长度/剩余约束）
    from livesub.core.pipeline import _is_cjk_dominant, _join_segment_texts
    assert _is_cjk_dominant("对我做了介绍 那么我想说的是呢")
    assert not _is_cjk_dominant("Hello everyone welcome")
    assert _join_segment_texts(["对我做了介绍", "那么我想说的是呢"]) == "对我做了介绍那么我想说的是呢"
    assert _join_segment_texts(["Hello.", "World."]) == "Hello. World."
    p5, col5, seg5 = _mk()
    p5.settings["source_lang"] = "中文"
    z1, z2, z3, z4 = "对我做了介绍", "那么我想说的是呢", "大家如果对我的研究感兴趣呢", "那我们就开始吧"
    zaudio = np.zeros(9 * sa, dtype=np.float32)
    zwords = []
    zsegs = []
    cursor = 0.0
    for txt, dur_s in ((z1, 1.3), (z2, 1.8), (z3, 2.0), (z4, 1.5)):
        ws = []
        step = dur_s / max(1, len(txt))
        for i, ch in enumerate(txt):
            ws.append((cursor + i * step, cursor + (i + 1) * step, ch))
        zsegs.append((cursor, cursor + dur_s, txt, ws))
        zwords.extend(ws)
        cursor += dur_s + 0.5
    zres = AsrResult("".join(x[2] for x in zsegs), "zh", 0.99, 9.0, segments=zsegs[:3])
    # 前两段前缀约 2.6s（<5s 目标）→ 不切（不等同于标点缺失时只在 max_s 硬切）
    assert p5._try_prefix_split(zres, 20, "system", 0.0, 6.0, zaudio, None,
                                "zho_Hans", "中文（简体）") is None
    assert p5._prefix_final_count == 0
    zsegs4 = zsegs[:4]
    zres4 = AsrResult("".join(x[2] for x in zsegs4), "zh", 0.99, 9.0, segments=zsegs4)
    assert p5._try_prefix_split(zres4, 20, "system", 0.0, 9.0, zaudio, None,
                                "zho_Hans", "中文（简体）") is True
    assert p5._prefix_final_count == 1 and len(col5.asr) == 1
    za = col5.asr[0]
    assert za.extra.get("prefix_final") is True
    assert za.text == z1 + z2 + z3, za.text
    assert abs((za.t_start or 0.0) - 0.0) < 1e-3 and abs((za.t_end or 0.0) - 6.1) < 0.05, (za.t_start, za.t_end)
    # 去标点后拼接不能丢字、不能插空格（中文显示/翻译都需要连续文本）
    assert " " not in za.text
    print("sentence_prefix_split: PASS")


def test_prefix_split_ui_out_of_order():
    """UI 回归（离屏 Qt）：跨线程信号乱序时，切分前缀 final 与普通 final 的译文回填不能丢。
    - 翻译结果（final 信号）先于原文（asr_final）到达：历史条目/悬浮字幕条/主预览要补上译文；
    - 前缀 final 回填历史后，当前候选的重复前缀要收掉；
    - 新 utt 的候选译文先于候选原文到达时，等原文到了再一起显示。"""
    import os
    from PySide6.QtWidgets import QApplication
    from livesub import config as cfg
    from livesub.core.bus import AppController
    from livesub.core.models import SubtitleSegment
    from livesub.storage.store import SubtitleStore
    from livesub.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(["test"])
    root = tempfile.mkdtemp(prefix="livesub_ui_ooo_")
    saved = (cfg.DATA_DIR, cfg.DB_PATH, cfg.SETTINGS_PATH)
    cfg.DATA_DIR = __import__("pathlib").Path(root)
    cfg.DB_PATH = cfg.DATA_DIR / "livesub.db"
    cfg.SETTINGS_PATH = cfg.DATA_DIR / "settings.json"
    try:
        cfg.ensure_dirs()
        cfg.save_settings(dict(cfg.DEFAULT_SETTINGS))
        store = SubtitleStore(str(cfg.DB_PATH))
        ctl = AppController(store=store)
        win = MainWindow(ctl, store)
        try:
            pf = SubtitleSegment(text="Hello everyone, welcome to today's meeting.", translation="",
                                 language="en", is_final=True, seg_id=1, t_start=0.4, t_end=3.5,
                                 ts=1000.0, extra={"utt_id": 1, "prefix_final": True, "audio_key": "1:1"})
            pft = SubtitleSegment(text=pf.text, translation="大家好，欢迎参加今天的会议。",
                                  language="en", is_final=True, seg_id=1, t_start=0.4, t_end=3.5,
                                  ts=1000.0, extra={"utt_id": 1, "prefix_final": True, "audio_key": "1:1"})
            # 译文比原文先到
            win._on_final(pft)
            win._on_asr_final(pf)
            assert win.history_list.count() == 1
            assert "大家好，欢迎参加今天的会议。" in win.history_list.item(0).text()
            assert win.overlay._hist[-1]["translation"] == "大家好，欢迎参加今天的会议。"
            assert win.preview_source.text() == pf.text
            assert win.preview_translation.text() == pft.translation
            # 普通 final 同样乱序：主预览与历史都不能卡在“翻译中…”
            f = SubtitleSegment(text="The weather is really nice today.", translation="",
                                language="en", is_final=True, seg_id=2, t_start=3.5, t_end=5.5,
                                ts=1001.0, extra={"utt_id": 2})
            ft = SubtitleSegment(text=f.text, translation="今天天气真的很好。", language="en",
                                 is_final=True, seg_id=2, t_start=3.5, t_end=5.5, ts=1001.0,
                                 extra={"utt_id": 2})
            win._on_final(ft)
            win._on_asr_final(f)
            assert win.preview_translation.text() == "今天天气真的很好。"
            assert "今天天气真的很好。" in win.history_list.item(1).text()
            assert win.overlay._hist[-1]["translation"] == "今天天气真的很好。"
            # 候选：新 utt 的译文副本先于原文 partial 到达时，原文快照也要同步更新
            win._on_partial(SubtitleSegment(text="Let's go for a walk", translation="",
                                            language="en", extra={"utt_id": 5}))
            win._on_partial(SubtitleSegment(text="Let's go for a walk", translation="我们走吧",
                                            language="en", extra={"utt_id": 6}))
            assert win.preview_partial.text() == "▸ Let's go for a walk"
            assert win.preview_partial_tr.text() == "▸ 我们走吧"
            assert win.overlay._partial_text == "Let's go for a walk"
            assert win.overlay._partial_tr == "我们走吧"
        finally:
            win.shutdown_hotkeys(); win._closing = True
            win.overlay.hide(); win.tray.hide()
            try: win._level_timer.stop()
            except Exception: pass
            win.close(); store.close()
    finally:
        cfg.DATA_DIR, cfg.DB_PATH, cfg.SETTINGS_PATH = saved
    app.processEvents()
    print("prefix_split_ui_out_of_order: PASS")


def test_ensure_stdio_none() -> None:
    """打包为无控制台（sys.stdout/stderr 为 None）时，ensure_stdio 兜底并可安全写流/建 tqdm。"""
    from livesub import config

    orig_out, orig_err, orig_in = sys.stdout, sys.stderr, sys.stdin
    try:
        sys.stdout = None
        sys.stderr = None
        config.ensure_stdio()
        assert sys.stdout is not None and sys.stderr is not None
        sys.stdout.write("x")
        sys.stderr.write("y")
        import tqdm

        bar = tqdm.tqdm(total=3)
        bar.update(1)
        bar.close()
    finally:
        sys.stdout, sys.stderr, sys.stdin = orig_out, orig_err, orig_in
    # 已有有效流时不应替换
    import io

    buf = io.StringIO()
    sys.stdout = buf
    try:
        config.ensure_stdio()
        assert sys.stdout is buf
    finally:
        sys.stdout = orig_out
    print("ensure_stdio_none: PASS")


def test_frozen_paths() -> None:
    """模拟 PyInstaller frozen：程序目录取值应为 exe 所在目录（onedir 的 dist/LocalLiveSub，而非 _internal）。"""
    import importlib

    from livesub import config

    tmp = Path(tempfile.mkdtemp(prefix="livesub_frozen_"))
    exe = tmp / "LocalLiveSub.exe"
    internal = tmp / "_internal"
    internal.mkdir(parents=True, exist_ok=True)
    orig_frozen = getattr(sys, "frozen", None)
    orig_exe = sys.executable
    orig_meipass = getattr(sys, "_MEIPASS", None)
    orig_override = os.environ.pop("LIVESUB_DATA_DIR", None)
    try:
        sys.frozen = True  # type: ignore[attr-defined]
        sys.executable = str(exe)
        sys._MEIPASS = str(internal)  # type: ignore[attr-defined]
        resolved = config._resolve_app_dir()
        assert resolved == tmp.resolve(), (resolved, tmp)
        # onefile 场景：_MEIPASS 在临时目录，程序目录仍为 exe 所在目录
        sys._MEIPASS = str(Path(tempfile.gettempdir()) / "meipass_xyz")
        assert config._resolve_app_dir() == tmp.resolve()
        # 源码运行（非 frozen）：仍为包上一级目录
        del sys.frozen
        assert config._resolve_app_dir() == config.app_dir()
    finally:
        if orig_frozen is not None:
            sys.frozen = orig_frozen
        elif hasattr(sys, "frozen"):
            del sys.frozen
        sys.executable = orig_exe
        if orig_meipass is not None:
            sys._MEIPASS = orig_meipass
        elif hasattr(sys, "_MEIPASS"):
            del sys._MEIPASS
        if orig_override is not None:
            os.environ["LIVESUB_DATA_DIR"] = orig_override
    print("frozen_paths: PASS")


def test_audio_toggle_settings_migration():
    """config：新开关设置 + 旧版 audio_source 迁移；audio_kind 计算。"""
    import json
    from livesub import config as cfg
    saved_data, saved_path = cfg.DATA_DIR, cfg.SETTINGS_PATH
    tmp = __import__("pathlib").Path(tempfile.mkdtemp())
    old_app = cfg._APP_DIR
    try:
        cfg._APP_DIR = tmp
        cfg.DATA_DIR = tmp
        cfg.SETTINGS_PATH = tmp / "settings.json"
        d = dict(cfg.DEFAULT_SETTINGS)
        assert d["audio_system_enabled"] is True and d["audio_mic_enabled"] is False
        # 旧版只有 audio_source=mic
        cfg.SETTINGS_PATH.write_text(json.dumps({"audio_source": "mic"}), encoding="utf-8")
        s = cfg.load_settings()
        assert s["audio_system_enabled"] is False and s["audio_mic_enabled"] is True
        assert cfg.audio_kind(s) == "mic"
        cfg.SETTINGS_PATH.write_text(json.dumps({"audio_source": "both"}), encoding="utf-8")
        s = cfg.load_settings()
        assert s["audio_system_enabled"] is True and s["audio_mic_enabled"] is True and cfg.audio_kind(s) == "both"
        # 新版两个开关都要保留
        cfg.SETTINGS_PATH.write_text(json.dumps({"audio_system_enabled": False, "audio_mic_enabled": False}), encoding="utf-8")
        s = cfg.load_settings()
        assert cfg.audio_kind(s) == "none"
    finally:
        cfg._APP_DIR = old_app
        cfg.DATA_DIR, cfg.SETTINGS_PATH = saved_data, saved_path
    print("audio_toggle_settings_migration: PASS")


def test_audio_device_lists():
    """设备枚举：list_output_devices / list_microphones 在无设备环境返回空列表不抛错；过滤口径正确。"""
    from livesub.audio import capture
    outs = capture.list_output_devices()
    ins = capture.list_microphones()
    assert isinstance(outs, list) and isinstance(ins, list)
    # fake sounddevice: only input-capable devices listed, deduped, WASAPI preferred
    import types
    fake = types.ModuleType("sounddevice")
    fake.query_devices = lambda: [
        {"name": "Speakers", "max_input_channels": 0, "hostapi": 0},
        {"name": "Mic A", "max_input_channels": 1, "hostapi": 1, "default_samplerate": 48000},
        {"name": "Mic A", "max_input_channels": 2, "hostapi": 0, "default_samplerate": 44100},
        {"name": "Mic B", "max_input_channels": 1, "hostapi": 0, "default_samplerate": 48000},
    ]
    fake.query_hostapis = lambda: [{"name": "Windows WASAPI"}, {"name": "MME"}]
    real_sd = sys.modules.get("sounddevice")
    sys.modules["sounddevice"] = fake
    try:
        got = capture.list_microphones()
        assert got == ["Mic A", "Mic B"], got
        devs = capture.list_microphone_devices()
        assert [d["name"] for d in devs] == ["Mic A", "Mic B"], devs
        assert all(d["hostapi"] == "Windows WASAPI" for d in devs), devs
        # key = 名称|hostapi；按 key 用索引打开，不依赖当前枚举位置
        key_a = devs[0]["key"]
        assert key_a == "Mic A|Windows WASAPI", key_a
        res = capture.resolve_mic_device(key_a)
        assert res is not None and res["index"] == 2 and res["input_device"] == 2, res
        # 旧设置只有名称：优先 WASAPI 同名设备
        res2 = capture.resolve_mic_device("Mic A")
        assert res2 is not None and res2["index"] == 2, res2
        # 设备不存在 -> None（报清晰错误）
        assert capture.resolve_mic_device("No Such Mic|Windows WASAPI") is None
        assert capture.resolve_mic_device(None) is None
        assert capture.mic_db_label(key_a) == "Mic A（Windows WASAPI）"
    finally:
        if real_sd is not None:
            sys.modules["sounddevice"] = real_sd
        else:
            sys.modules.pop("sounddevice", None)
    print("audio_device_lists: PASS")


def test_audio_switches_ui_and_system_device():
    """UI：系统音源/麦克风音源开关（默认开/关）+ 设备下拉 + 保存；AudioSources 支持 system_device。"""
    import queue as _q
    import time as _time

    from livesub.audio import capture

    created = []

    class FakeSrc(capture.FrameSource):
        def __init__(self, frame_q, kind, device=None, recorder=None):
            super().__init__(frame_q, recorder=recorder)
            self.kind = kind
            self.device = device

        def _run(self):
            while not self._stop.is_set():
                _time.sleep(0.01)

    orig_sys, orig_mic, orig_sleep = capture.SystemAudioSource, capture.MicrophoneSource, capture.time.sleep
    capture.SystemAudioSource = lambda q, device=None, recorder=None: (created.append(("system", device)) or FakeSrc(q, "system", device, recorder=recorder))
    capture.MicrophoneSource = lambda q, device=None, recorder=None: (created.append(("mic", device)) or FakeSrc(q, "mic", device, recorder=recorder))
    capture.time.sleep = lambda x: None
    try:
        src = capture.AudioSources()
        src.start("system", mic_device=None, system_device="Speakers")
        assert created == [("system", "Speakers")] and src.sources["system"].device == "Speakers"
        created.clear()
        # none: 关闭全部来源
        src.reconfigure("none")
        assert src.sources == {} and src.live_sources() == []
        src.reconfigure("both", mic_device="Mic A", system_device="Speakers")
        assert sorted(src.sources) == ["mic", "system"]
        created.clear()
        src.reconfigure("both", mic_device="Mic A", system_device="Headphones")
        assert created == [("system", "Headphones")]   # 只替换系统音源
        src.stop()
    finally:
        capture.SystemAudioSource, capture.MicrophoneSource, capture.time.sleep = orig_sys, orig_mic, orig_sleep
    print("audio_switches_ui_and_system_device: PASS")


def test_mic_same_name_multi_hostapi():
    """同名麦克风在多个 hostapi 下：按 key（名|WASAPI）枚举去重、按设备索引打开，不按名字打开。"""
    import types
    from livesub.audio import capture

    devs = [
        {"name": "Microphone (Logi USB Headset H340)", "max_input_channels": 2,
         "default_samplerate": 48000, "hostapi": 1},
        {"name": "Microphone (Logi USB Headset H340)", "max_input_channels": 2,
         "default_samplerate": 48000, "hostapi": 0},
    ]
    hostapis = [{"name": "Windows WASAPI"}, {"name": "MME"}]
    fake = types.ModuleType("sounddevice")
    fake.query_devices = lambda device=None, kind=None: (
        devs if device is None else devs[device] if isinstance(device, int) else devs[1]
    )
    fake.query_hostapis = lambda: hostapis
    real_sd = sys.modules.get("sounddevice")
    sys.modules["sounddevice"] = fake
    try:
        items = capture.list_microphone_devices()
        assert len(items) == 1, items
        assert items[0]["key"] == "Microphone (Logi USB Headset H340)|Windows WASAPI", items
        assert items[0]["index"] == 1
        res = capture.resolve_mic_device(items[0]["key"])
        assert res["input_device"] == 1, res
        # 旧设置里的纯设备名也能解析（优先 WASAPI，取索引而非名字）
        assert capture.resolve_mic_device("Microphone (Logi USB Headset H340)")["input_device"] == 1
        assert capture.mic_db_label(items[0]["key"]) == "Microphone (Logi USB Headset H340)（Windows WASAPI）"
    finally:
        if real_sd is not None:
            sys.modules["sounddevice"] = real_sd
        else:
            sys.modules.pop("sounddevice", None)
    print("mic_same_name_multi_hostapi: PASS")


def test_migrate_models_empty_source_switches_dir():
    """当前模型目录为空时，点「迁移模型…」仍可把模型目录设置为新位置（不迁移文件）。"""
    import pathlib
    from unittest import mock
    from PySide6.QtWidgets import QApplication, QMessageBox
    from livesub import config as cfg
    from livesub.storage.store import SubtitleStore

    app = QApplication.instance() or QApplication(["test"])
    root = pathlib.Path(tempfile.mkdtemp(prefix="livesub_migempty_"))
    app_dir = root / "app"
    app_dir.mkdir()
    src = app_dir / "models"
    src.mkdir()
    dst = root / "other" / "models"
    saved = (cfg._APP_DIR, cfg.DATA_DIR, cfg.DB_PATH, cfg.SETTINGS_PATH, cfg.MODELS_DIR)
    old_env = (os.environ.get("LIVESUB_DATA_DIR"), os.environ.get("LIVESUB_MODELS_DIR"))
    os.environ.pop("LIVESUB_MODELS_DIR", None)
    os.environ["LIVESUB_DATA_DIR"] = str(root / "data")
    try:
        cfg.DATA_DIR = root / "data"
        cfg.SETTINGS_PATH = cfg.DATA_DIR / "settings.json"
        cfg._APP_DIR = app_dir
        cfg.MODELS_DIR = src.resolve()
        store = SubtitleStore(os.path.join(str(root), "t.db"))
        ctl = __import__("livesub.core.bus", fromlist=["AppController"]).AppController(store=store)
        win = __import__("livesub.ui.main_window", fromlist=["MainWindow"]).MainWindow(ctl, store)
        try:
            # 确认框点「是」
            with mock.patch.object(QMessageBox, "exec", return_value=QMessageBox.Yes), \
                 mock.patch.object(QMessageBox, "information", return_value=QMessageBox.Ok):
                win._run_models_migration(src, dst, switch_to=dst)
            assert cfg.MODELS_DIR.resolve() == dst.resolve(), cfg.MODELS_DIR
            assert dst.is_dir()
            ptr = app_dir / cfg.MODELS_LOCATION_FILE
            assert ptr.exists() and ptr.read_text(encoding="utf-8").strip() == str(dst.resolve())
        finally:
            win.shutdown_hotkeys(); win._closing = True
            win.overlay.hide(); win.tray.hide(); win._level_timer.stop(); win.close()
            store.close()
    finally:
        cfg._APP_DIR, cfg.DATA_DIR, cfg.DB_PATH, cfg.SETTINGS_PATH, cfg.MODELS_DIR = saved
        for k, v in (("LIVESUB_DATA_DIR", old_env[0]), ("LIVESUB_MODELS_DIR", old_env[1])):
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    print("migrate_models_empty_source_switches_dir: PASS")


def test_minimize_to_tray_and_close_quits():
    """最小化（—）→ 隐藏到托盘继续运行；窗口关闭（✕）→ 停止引擎并退出（_quit_done）。"""
    import pathlib
    from PySide6.QtWidgets import QApplication, QSystemTrayIcon
    from livesub import config as cfg
    from livesub.core.bus import AppController
    from livesub.storage.store import SubtitleStore
    from livesub.ui.main_window import MainWindow

    app = QApplication.instance() or QApplication(["test"])
    root = pathlib.Path(tempfile.mkdtemp(prefix="livesub_minclose_"))
    saved = (cfg.DATA_DIR, cfg.SETTINGS_PATH)
    cfg.DATA_DIR = root
    cfg.SETTINGS_PATH = root / "settings.json"
    try:
        cfg.ensure_dirs()
        cfg.save_settings(dict(cfg.DEFAULT_SETTINGS))
        store = SubtitleStore(os.path.join(str(root), "t.db"))
        ctl = AppController(store=store)
        win = MainWindow(ctl, store)
        win.show(); app.processEvents()
        win.showMinimized(); app.processEvents(); app.processEvents()
        assert not win.isVisible() and not getattr(win, "_quit_done", False)
        win._on_tray_activated(QSystemTrayIcon.Trigger); app.processEvents()
        assert win.isVisible()
        win.close(); app.processEvents()
        assert getattr(win, "_quit_done", False) and win._closing
        store.close()
    finally:
        cfg.DATA_DIR, cfg.SETTINGS_PATH = saved
    print("minimize_to_tray_and_close_quits: PASS")


def test_slider_spin_sync_and_partial_interval():
    """滑块+数值框联动：拖动滑块更新数值框、编辑数值框更新滑块，并持久化；partial_interval_ms 可调。"""
    import pathlib
    from PySide6.QtWidgets import QApplication
    from livesub import config as cfg
    from livesub.core.bus import AppController
    from livesub.storage.store import SubtitleStore
    from livesub.ui.main_window import MainWindow, SliderSpin

    app = QApplication.instance() or QApplication(["test"])
    root = pathlib.Path(tempfile.mkdtemp(prefix="livesub_slider_"))
    saved = (cfg.DATA_DIR, cfg.SETTINGS_PATH)
    cfg.DATA_DIR = root
    cfg.SETTINGS_PATH = root / "settings.json"
    try:
        cfg.ensure_dirs()
        cfg.save_settings(dict(cfg.DEFAULT_SETTINGS))
        store = SubtitleStore(os.path.join(str(root), "t.db"))
        ctl = AppController(store=store)
        win = MainWindow(ctl, store)
        try:
            assert isinstance(win.partial_ctrl, SliderSpin)
            assert win.partial_ctrl.value() == 900
            win.partial_ctrl.slider.setValue(1500); app.processEvents()
            assert win.partial_ctrl.spin.value() == 1500 and ctl.settings["partial_interval_ms"] == 1500
            win.partial_ctrl.spin.setValue(1200); app.processEvents()
            assert win.partial_ctrl.slider.value() == 1200 and ctl.settings["partial_interval_ms"] == 1200
            win.silence_ctrl.spin.setValue(800); app.processEvents()
            assert win.silence_ctrl.slider.value() == 800 and ctl.settings["vad_silence_ms"] == 800
            win.merge_ctrl.spin.setValue(1200); app.processEvents()
            assert win.merge_ctrl.slider.value() == 1200 and ctl.settings["merge_gap_ms"] == 1200
            win.font_ctrl.spin.setValue(40); app.processEvents()
            assert ctl.settings["overlay_font_size"] == 40
            assert win.opacity_ctrl.slider.minimum() == 0, "背景不透明度最低应可到 0（纯透明）"
            win.opacity_ctrl.spin.setValue(0); app.processEvents()
            assert abs(ctl.settings["overlay_opacity"] - 0.0) < 1e-6
            win.opacity_ctrl.spin.setValue(50); app.processEvents()
            assert abs(ctl.settings["overlay_opacity"] - 0.5) < 1e-6
            assert win.text_opacity_ctrl.value() == 100
            win.text_opacity_ctrl.spin.setValue(70); app.processEvents()
            assert abs(ctl.settings["overlay_text_opacity"] - 0.7) < 1e-6
            assert abs(ctl.settings["overlay_opacity"] - 0.5) < 1e-6  # 背景不透明度不受影响
            win._apply_settings_to_ui(); app.processEvents()
            assert win.partial_ctrl.spin.value() == 1200 and win.partial_ctrl.slider.value() == 1200
            # 翻译引擎选择：默认 NLLB，切到 OPUS 持久化，关闭实时翻译时禁用
            assert win.engine_combo.currentData() == "nllb"
            win.engine_combo.setCurrentIndex(win.engine_combo.findData("opus")); app.processEvents()
            assert ctl.settings["translation_engine"] == "opus"
            win.translate_cb.setChecked(False); app.processEvents()
            assert not win.engine_combo.isEnabled()
            win.translate_cb.setChecked(True); app.processEvents()
            assert win.engine_combo.isEnabled()
            win.engine_combo.setCurrentIndex(win.engine_combo.findData("nllb")); app.processEvents()
            from livesub.ui.styles import OVERLAY_TEXT_COLORS
            colors = {h.upper() for _, h in OVERLAY_TEXT_COLORS}
            assert {"#000000", "#FFFFFF", "#FF3B30", "#007AFF", "#34C759"}.issubset(colors), colors
            assert all(h in win._src_color_btns and h in win._color_btns for _, h in OVERLAY_TEXT_COLORS)
        finally:
            win.shutdown_hotkeys(); win._closing = True
            win.overlay.hide(); win.tray.hide(); win._level_timer.stop(); win.close()
            store.close()
    finally:
        cfg.DATA_DIR, cfg.SETTINGS_PATH = saved
    print("slider_spin_sync_and_partial_interval: PASS")




def test_translate_optimization():
    """翻译侧优化回归（不依赖模型/网络）：
    - partial 翻译任务只保留每个语音段最新一条，final 完整句始终排队翻译；
    - 跳过不必要的翻译（同语种 / 纯数字符号）时不调用 NLLB，但字幕照常显示（原文作为译文）；
    - 指定源语言 == 目标语言时启动不加载翻译模型。
    """
    import threading
    import time

    from livesub import config
    from livesub.core.models import SubtitleSegment
    from livesub.core.pipeline import Pipeline
    from livesub.storage.store import SubtitleStore

    class _Col:
        def __init__(self):
            self.partials, self.asr, self.finals, self.errors = [], [], [], []
            self.status, self.started, self.stopped = [], False, False

        def _on_partial(self, s): self.partials.append(s)
        def _on_asr_final(self, s): self.asr.append(s)
        def _on_final(self, s): self.finals.append(s)
        def _on_status(self, t): self.status.append(t)
        def _on_progress(self, t): pass
        def _on_error(self, t): self.errors.append(t)
        def _on_warn(self, t): pass
        def _on_level(self, v): pass
        def _on_started(self): self.started = True
        def _on_stopped(self): self.stopped = True
        def _on_session(self, sid): pass
        def _on_download_progress(self, info): pass

    class _Trans:
        device = "cpu"
        loaded = True

        def __init__(self):
            self.calls = []
            self.load_called = False

        def load(self, *a, **k):
            self.load_called = True

        def release(self):
            self.loaded = False

        def translate(self, text, src, tgt):
            self.calls.append((text, src, tgt))
            return "译:" + text

    class _Src:
        def __init__(self):
            import threading
            self.error = None
            self.last_level = 0.1
            self.emitted = 0
            self._thread = threading.Thread(target=lambda: time.sleep(0.2), daemon=True)

        def start(self): self._thread.start()
        def stop(self): pass

    def _mk(settings):
        db = os.path.join(tempfile.mkdtemp(prefix="livesub_opt_"), "t.db")
        store = SubtitleStore(db)
        col = _Col()
        p = Pipeline(settings, store, col)
        return p, store, col

    base = dict(config.DEFAULT_SETTINGS)
    base.update({"whisper_model": "small", "device": "cpu", "translation_enabled": True,
                 "audio_system_enabled": True, "audio_mic_enabled": False})

    # 1) 同语种：_translator_needed False；_needs_translation 判断
    p, store, col = _mk(dict(base, source_lang="中文", target_lang="中文（简体）"))
    assert p._translator_needed() is False
    nt = Pipeline._needs_translation
    assert nt("hello", "eng_Latn", "zho_Hans") is True
    assert nt("你好", "zho_Hans", "zho_Hans") is False
    assert nt("2024 100%", "eng_Latn", "zho_Hans") is False
    assert nt("", "eng_Latn", "zho_Hans") is False

    # 2) 同语种启动不加载翻译模型（启动后可进入运行态）
    p._whisper.load = lambda *a, **k: None
    tr = _Trans()
    tr.loaded = False
    p._translator = tr
    p._sources.start = lambda *a, **k: p._sources.sources.update({"system": _Src()})
    p._sources.live_sources = lambda: ["system"]
    p._sources.errors = lambda: []
    p.start()
    t0 = time.time()
    while not col.started and not col.errors and time.time() - t0 < 5:
        time.sleep(0.05)
    assert col.started, (col.errors, col.status)
    assert tr.load_called is False
    p.stop()
    assert col.stopped
    assert tr.load_called is False, "同语种启动不应加载翻译模型"
    store.close()

    # 3) 翻译队列：partial 只保留最新；final 始终排队且作废未翻 partial
    p, store, col = _mk(dict(base, source_lang="English", target_lang="中文（简体）"))
    segs = [SubtitleSegment(text=f"partial v{i}", is_final=False, extra={"utt_id": 7}) for i in range(1, 5)]
    for i, sg in enumerate(segs, 1):
        p._enqueue_translate({"kind": "partial", "utt_id": 7, "seg": sg, "src_lang": "en",
                              "tgt_code": "zho_Hans", "tgt_disp": "中文（简体）", "seq": i})
    fin = SubtitleSegment(text="final complete sentence", is_final=True, extra={"utt_id": 7})
    p._enqueue_translate({"kind": "final", "utt_id": 7, "seg": fin, "src_lang": "en",
                          "tgt_code": "zho_Hans", "tgt_disp": "中文（简体）"})
    with p._tr_cv:
        assert 7 not in p._tr_partials
        assert len(p._tr_finals) == 1 and p._tr_finals[0]["seg"] is fin
        p._tr_finals.clear()

    # 4) 跳过同语种翻译：不调用 NLLB，原文作为译文，final 回填 DB 并推送
    p, store, col = _mk(dict(base, source_lang="自动检测", target_lang="中文（简体）"))
    p._running = True
    p._session_id = store.start_session("auto", "zho_Hans", "small")
    p._translator = _Trans()
    seg = SubtitleSegment(text="大家好，欢迎参加今天会议", language="zh", is_final=True,
                          t_start=0.0, t_end=1.0, ts=time.time(), session_id=p._session_id)
    seg.seg_id = store.add_segment(p._session_id, 0.0, 1.0, "system", "zh", seg.text, "", ts=seg.ts)
    p._enqueue_translate({"kind": "final", "utt_id": 1, "seg": seg, "src_lang": "zh",
                          "tgt_code": "zho_Hans", "tgt_disp": "中文（简体）"})
    th = threading.Thread(target=p._translate_worker, daemon=True)
    th.start()
    t0 = time.time()
    while not col.finals and time.time() - t0 < 3:
        time.sleep(0.05)
    p._stop_evt.set()
    with p._tr_cv:
        p._tr_cv.notify_all()
    th.join(timeout=2)
    assert p._translator.calls == []
    assert col.finals and col.finals[0].translation == seg.text
    rows = store.get_segments(p._session_id)
    assert rows[0]["text"] == seg.text and rows[0]["translation"] == seg.text
    store.close()

    # 5) 真实翻译路径：partial 只翻最新一版；迟到旧 partial 译文不推；final 完整句翻译并推送
    p, store, col = _mk(dict(base, source_lang="English", target_lang="中文（简体）"))
    p._running = True
    p._session_id = store.start_session("en", "zho_Hans", "small")
    p._translator = _Trans()
    p._enqueue_translate({"kind": "partial", "utt_id": 9, "seg": SubtitleSegment(text="latest partial", is_final=False, extra={"utt_id": 9}),
                          "src_lang": "en", "tgt_code": "zho_Hans", "tgt_disp": "中文（简体）", "seq": 10})
    fin2 = SubtitleSegment(text="final complete sentence", language="en", is_final=True,
                           t_start=0.0, t_end=2.0, ts=time.time(), session_id=p._session_id)
    fin2.seg_id = store.add_segment(p._session_id, 0.0, 2.0, "system", "en", fin2.text, "", ts=fin2.ts)
    p._enqueue_translate({"kind": "final", "utt_id": 9, "seg": fin2, "src_lang": "en",
                          "tgt_code": "zho_Hans", "tgt_disp": "中文（简体）"})
    th = threading.Thread(target=p._translate_worker, daemon=True)
    th.start()
    t0 = time.time()
    while not col.finals and time.time() - t0 < 3:
        time.sleep(0.05)
    p._stop_evt.set()
    with p._tr_cv:
        p._tr_cv.notify_all()
    th.join(timeout=2)
    assert [c[0] for c in p._translator.calls] == ["final complete sentence"], p._translator.calls
    assert col.finals and col.finals[0].translation == "译:final complete sentence"
    assert all(x.text != "latest partial" for x in col.partials)
    store.close()
    print("translate_optimization: PASS")




def test_translation_engine_opus():
    """翻译引擎（OPUS-MT 中英快速）配置与选择逻辑（不下载模型）。"""
    from livesub import config as cfg
    from livesub.core.pipeline import Pipeline
    from livesub.translate.opus_mt import opus_direction

    assert opus_direction("eng_Latn", "zho_Hans") == ("en", "zh")
    assert opus_direction("zho_Hans", "eng_Latn") == ("zh", "en")
    assert opus_direction("eng_Latn", "jpn_Jpan") is None
    assert opus_direction("zho_Hans", "zho_Hans") is None
    assert ("en", "zh") in cfg.OPUS_MT_REPOS and ("zh", "en") in cfg.OPUS_MT_REPOS
    assert "translation_engine" in cfg.DEFAULT_SETTINGS

    class _C:
        def _on_partial(self, s): pass
        def _on_asr_final(self, s): pass
        def _on_final(self, s): pass
        def _on_status(self, t): pass
        def _on_progress(self, t): pass
        def _on_error(self, t): pass
        def _on_warn(self, t): pass
        def _on_level(self, v): pass
        def _on_started(self): pass
        def _on_stopped(self): pass
        def _on_session(self, s): pass
        def _on_download_progress(self, i): pass

    base = dict(cfg.DEFAULT_SETTINGS)
    base.update({"translation_engine": "opus", "source_lang": "English", "target_lang": "中文（简体）"})
    p = Pipeline(base, None, _C())
    assert p._translation_engine == "opus"
    assert p._translator_needed() is True
    assert p._pair_supported("eng_Latn", "zho_Hans") is True
    assert p._pair_supported("eng_Latn", "jpn_Jpan") is False
    # 目标不是中/英：opus 不支持，不加载翻译模型（跳过翻译）
    s2 = dict(base, target_lang="日本語")
    assert Pipeline(s2, None, _C())._translator_needed() is False
    # 默认仍是 NLLB
    s3 = dict(base, translation_engine="nllb")
    p3 = Pipeline(s3, None, _C())
    assert p3._translation_engine == "nllb" and p3._translator_needed() is True
    print("translation_engine_opus: PASS")


def test_segmenter_long_segment_grace_cut():
    """长句收尾：连续说话超过 long_segment_grace_s 后，用更短的静音阈值在自然短停顿处收尾，
    而不是等到 max_segment_s 硬切。"""
    import queue
    import threading
    import time

    from livesub import config as cfg
    from livesub.core.pipeline import _Segmenter

    class _FakePipe:
        def __init__(self, settings):
            self.settings = settings
            self.jobs = []
            self.lock = threading.Lock()

        def _enqueue_asr(self, kind, utt_id, source, t_start, t_end, audio, is_final):
            with self.lock:
                self.jobs.append((kind, utt_id, source, t_start, t_end, audio, is_final))

    class _ScriptedVad:
        """帧 0..399 语音（12s），帧 400..411 静音（0.36s），之后语音。"""
        def __init__(self):
            self.n = 0

        def is_speech(self, frame):
            k = self.n
            self.n += 1
            return not (400 <= k < 412)

    def run_case(grace_s):
        settings = dict(cfg.DEFAULT_SETTINGS)
        settings.update({
            "vad_silence_ms": 600,
            "max_segment_s": 25.0,
            "merge_gap_ms": 0,
            "long_segment_grace_s": grace_s,
            "long_segment_silence_ms": 300,
            "partial_interval_ms": 900,
        })
        frame_q = queue.Queue()
        pipe = _FakePipe(settings)
        seg = _Segmenter(pipe, frame_q)
        seg._state("system").vad = _ScriptedVad()
        frame = np.zeros(480, dtype=np.float32)
        seg.start()
        try:
            for _ in range(400 + 12 + 20):
                frame_q.put(("system", frame))
            deadline = time.time() + 2.0
            while time.time() < deadline and not [j for j in pipe.jobs if j[0] == "final"]:
                time.sleep(0.02)
        finally:
            seg.stop()
            seg.join(timeout=2)
        return [j for j in pipe.jobs if j[0] == "final"]

    # 默认 long_segment_grace_s=12：12s 后的 0.36s 短停顿处收尾（≈12.3s），不等到 25s 硬切
    finals = run_case(12.0)
    assert finals, "expected a final at the short pause after 12s"
    dur = finals[0][5].size / 16000.0
    assert 11.8 <= dur <= 14.0, f"unexpected final audio duration {dur}"
    # 关闭长句收尾（grace=0）：0.36s 不够断句静音 600ms，不应在此处收尾
    # （队列处理完后 _expire_idle 会收尾，但音频长度应包含静音之后又说出的语音 > 12.8s）
    finals2 = run_case(0.0)
    assert all(j[5].size / 16000.0 > 12.8 for j in finals2), [
        j[5].size / 16000.0 for j in finals2]
    print("segmenter_long_segment_grace_cut: PASS")

if __name__ == "__main__":
    test_downmix()
    test_split_long_text()
    test_config_paths()
    test_migrate_models_merge()
    test_set_models_dir_pointer()
    test_audio_reconfigure()
    test_audio_toggle_settings_migration()
    test_audio_device_lists()
    test_audio_switches_ui_and_system_device()
    test_mic_same_name_multi_hostapi()
    test_migrate_models_empty_source_switches_dir()
    test_minimize_to_tray_and_close_quits()
    test_slider_spin_sync_and_partial_interval()
    test_translate_optimization()
    test_translation_engine_opus()
    test_segmenter_long_segment_grace_cut()
    test_sentence_prefix_split()
    test_prefix_split_ui_out_of_order()
    test_ensure_stdio_none()
    test_frozen_paths()
    print("test_units: PASS")
