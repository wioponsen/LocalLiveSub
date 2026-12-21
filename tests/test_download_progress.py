"""模型下载进度展示回归测试（离屏 Qt）：

1) DownloadProgressTracker：tqdm 进度条 → 结构化 info（done/total/文件数/模型名/网址）；
2) 旧版无 console 环境（sys.stdout/stderr=None）下自定义 tqdm_class 也能工作；
3) MainWindow._on_download_progress：进度区显示（模型名/网址/进度条）、日志节流、完成后隐藏。
"""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
_TMP = tempfile.mkdtemp(prefix="livesub_dl_test_")
os.environ.setdefault("LIVESUB_DATA_DIR", _TMP)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication  # noqa: E402

from livesub import config  # noqa: E402
from livesub.core.download import DownloadProgressTracker  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv[:1])


def test_tracker() -> None:
    events: list[dict] = []
    tr = DownloadProgressTracker("large-v3-turbo", "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
                                 events.append, min_interval=0.0)
    tr._emit(force=True)
    assert events[0]["model"] == "large-v3-turbo"
    assert events[0]["url"] == "https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo"
    assert events[0]["done"] == 0 and events[0]["finished"] is False
    tr._on_bar(1, "Downloading bytes", 100, 1000, "B")
    tr._on_bar(1, "Downloading bytes", 500, 1000, "B")
    assert events[-1]["done"] == 500 and events[-1]["total"] == 1000
    tr._on_bar(2, "Fetching 6 files", 2, 6, "it")
    assert events[-1]["files_done"] == 2 and events[-1]["files_total"] == 6
    tr._on_bar(3, "model.bin", 800, 1600, "B")
    assert events[-1]["file"] == "model.bin" and events[-1]["done"] == 800
    tr.finish()
    assert events[-1]["finished"] is True and events[-1]["done"] == events[-1]["total"]

    # tqdm_class：可直接交给 snapshot_download / hf_hub_download 用
    import tqdm

    cls = tr.make_tqdm_class()
    bar = cls(total=100, desc="model.bin", file=None)  # 即便传入 None 也强制写 devnull
    bar.update(40)
    bar.close()
    assert events[-1]["done"] == 40 and events[-1]["total"] == 100
    print("1 tracker + tqdm_class: PASS")


def test_none_stdio_tqdm() -> None:
    """模拟 console=False（stdout/stderr=None）：自建 tqdm_class 仍能正常工作不抛错。"""
    orig = (sys.stdout, sys.stderr)
    try:
        sys.stdout = None
        sys.stderr = None
        events: list[dict] = []
        tr = DownloadProgressTracker("m", "r/x", events.append, min_interval=0.0)
        cls = tr.make_tqdm_class()
        with cls(total=10, desc="f.bin") as bar:
            bar.update(5)
        assert events and events[-1]["done"] == 5
    finally:
        sys.stdout, sys.stderr = orig
    print("2 None stdio tqdm_class: PASS")


def test_ui() -> None:
    from livesub.core.bus import AppController
    from livesub.storage.store import SubtitleStore
    from livesub.ui.main_window import MainWindow

    config.ensure_dirs()
    config.save_settings(dict(config.DEFAULT_SETTINGS))
    store = SubtitleStore(os.path.join(_TMP, "t.db"))
    ctl = AppController(store=store)
    win = MainWindow(ctl, store)
    try:
        assert not win.download_box.isVisible()
        ctl.download_progress.emit({
            "model": "large-v3-turbo", "repo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
            "url": "https://huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo",
            "file": "model.bin", "done": 300 * 1024 * 1024, "total": 1617884929,
            "files_done": 1, "files_total": 6, "finished": False,
        })
        app.processEvents()
        assert win.download_bar.value() == 190
        assert "large-v3-turbo" in win.download_title.text()
        assert "huggingface.co/mobiuslabsgmbh/faster-whisper-large-v3-turbo" in win.download_title.text()
        detail = win.download_detail.text()
        assert "model.bin" in detail and "19%" in detail and "1/6" in detail, detail
        log_lines = win.log_view.toPlainText().splitlines()
        assert any("正在下载模型 large-v3-turbo（19%" in l for l in log_lines), log_lines[-3:]
        # 节流：同一 10% 桶内再次上报不新增日志
        n_before = len(log_lines)
        ctl.download_progress.emit({
            "model": "large-v3-turbo", "done": 300 * 1024 * 1024 + 1024, "total": 1617884929,
            "files_done": 1, "files_total": 6, "finished": False,
        })
        app.processEvents()
        assert len(win.log_view.toPlainText().splitlines()) == n_before
        # 进入下一个 10% 桶时新增一条
        ctl.download_progress.emit({
            "model": "large-v3-turbo", "done": 360 * 1024 * 1024, "total": 1617884929,
            "files_done": 1, "files_total": 6, "finished": False,
        })
        app.processEvents()
        assert len(win.log_view.toPlainText().splitlines()) == n_before + 1
        # 完成
        ctl.download_progress.emit({
            "model": "large-v3-turbo", "done": 1617884929, "total": 1617884929, "finished": True,
        })
        app.processEvents()
        assert win.download_detail.text() == "下载完成" and win.download_bar.value() == 1000
        assert any("模型 large-v3-turbo 下载完成" in l for l in win.log_view.toPlainText().splitlines())
        # 未知总量：忙碌状态（range 0,0）
        ctl.download_progress.emit({"model": "nllb", "done": 1024, "total": 0, "finished": False})
        app.processEvents()
        assert win.download_bar.maximum() == 0
        print("3 UI progress box + log: PASS")
    finally:
        win.shutdown_hotkeys()
        win._closing = True
        win.overlay.hide()
        win.tray.hide()
        win._level_timer.stop()
        win.close()
        store.close()


def test_cancel() -> None:
    """cancelled 标志 + tqdm 回调抛 DownloadCancelled。"""
    from livesub.core.download import DownloadCancelled

    events: list[dict] = []
    tr = DownloadProgressTracker("m", "r/x", events.append, min_interval=0.0)
    cls = tr.make_tqdm_class()
    bar = cls(total=100, desc="model.bin")
    bar.update(10)
    assert not tr.is_cancelled
    tr.cancel()
    assert tr.is_cancelled
    try:
        bar.update(20)
        raise AssertionError("cancel 后 update 应抛 DownloadCancelled")
    except DownloadCancelled:
        pass
    tr.mark_cancelled()
    assert events[-1]["cancelled"] is True and events[-1]["finished"] is False
    print("4 cancel: PASS")


def test_mirrors() -> None:
    """huggingface_mirrors.txt：内置 hf-mirror.com；用户可追加；过滤注释/非法行/去重。"""
    from livesub import config

    p = config.mirrors_file()
    if p.exists():
        p.unlink()
    eps = config.mirror_endpoints()
    assert eps == ["https://hf-mirror.com"], eps
    assert config.download_endpoints()[0] == config.HF_DEFAULT_ENDPOINT
    assert "https://hf-mirror.com" in config.download_endpoints()
    # 生成模板文件
    config.ensure_mirrors_file()
    text = p.read_text(encoding="utf-8")
    assert "https://hf-mirror.com" in text and text.startswith("#")
    # 用户追加镜像（含注释/非法/重复/尾斜杠）
    p.write_text(
        text + "https://mirror.example.com/\n# 注释\nnot-a-url\nhttps://hf-mirror.com\n",
        encoding="utf-8",
    )
    eps = config.mirror_endpoints()
    assert eps == ["https://hf-mirror.com", "https://mirror.example.com"], eps
    # 只写注释时回退内置镜像
    p.write_text("# 只有注释\n", encoding="utf-8")
    assert config.mirror_endpoints() == ["https://hf-mirror.com"]
    print("5 mirrors config: PASS")


def test_ui_cancel_button() -> None:
    """UI：进度区有 ✕ 中断按钮；点击 → 调用 ctl.cancel_download；cancelled 事件复位。"""
    from livesub.core.bus import AppController
    from livesub.storage.store import SubtitleStore
    from livesub.ui.main_window import MainWindow

    config.ensure_dirs()
    config.save_settings(dict(config.DEFAULT_SETTINGS))
    store = SubtitleStore(os.path.join(_TMP, "t2.db"))
    ctl = AppController(store=store)
    win = MainWindow(ctl, store)
    try:
        assert win.download_cancel_btn.text() == "✕"
        win.show()
        app.processEvents()
        win._on_download_progress({"model": "m", "url": "u", "done": 10, "total": 100, "finished": False})
        app.processEvents()
        assert win.download_box.isVisible() and win.download_cancel_btn.isEnabled()
        called = []
        orig = ctl.cancel_download
        ctl.cancel_download = lambda: (called.append(1) or True)  # type: ignore[method-assign]
        win.download_cancel_btn.click()
        app.processEvents()
        assert called == [1]
        assert not win.download_cancel_btn.isEnabled()
        assert "中断" in win.download_detail.text() or "中断" in win.download_title.text()
        # cancelled 事件：标题显示已中断，日志记录
        win._on_download_progress({"model": "m", "cancelled": True})
        app.processEvents()
        assert "已中断" in win.download_title.text()
        assert any("已中断模型 m 下载" in l for l in win.log_view.toPlainText().splitlines())
        # 新的进度会重新启用按钮
        win._on_download_progress({"model": "m", "done": 1, "total": 100, "finished": False})
        app.processEvents()
        assert win.download_cancel_btn.isEnabled()
        # 镜像显示
        win._on_download_progress({"model": "m", "done": 1, "total": 100, "mirror": "https://hf-mirror.com",
                                   "url": "https://hf-mirror.com/r/x", "finished": False})
        app.processEvents()
        assert "镜像 https://hf-mirror.com" in win.download_title.text()
        ctl.cancel_download = orig  # type: ignore[method-assign]
        print("6 UI cancel + mirror label: PASS")
    finally:
        win.shutdown_hotkeys()
        win._closing = True
        win.overlay.hide()
        win.tray.hide()
        win._level_timer.stop()
        win.close()
        store.close()


def test_mirror_fallback_offline() -> None:
    """模拟官方站失败：_download_snapshot 应回退到镜像（endpoint 参数），并把镜像地址上报。"""
    from livesub.asr.whisper_engine import _download_snapshot

    from livesub import config as cfg

    p = cfg.mirrors_file()
    p.write_text("https://hf-mirror.com\n", encoding="utf-8")
    # 用假的 snapshot_download 代替真实网络：官方站（无 endpoint）抛错，镜像成功
    fake_snapshot = type(sys)("huggingface_hub")
    calls: list = []

    def snapshot_download(repo, **kwargs):
        calls.append(kwargs.get("endpoint"))
        if kwargs.get("endpoint") is None:
            raise OSError("simulated official blocked")
        return "ok"

    fake_snapshot.snapshot_download = snapshot_download  # type: ignore[attr-defined]
    real_mod = sys.modules.get("huggingface_hub")
    sys.modules["huggingface_hub"] = fake_snapshot  # type: ignore[assignment]
    try:
        events: list[dict] = []
        tr = DownloadProgressTracker("m", "org/repo", events.append, min_interval=0.0)
        tmp = tempfile.mkdtemp(prefix="livesub_fake_dl_")
        _download_snapshot("org/repo", tmp, tracker=tr)
        assert calls == [None, "https://hf-mirror.com"], calls
        assert any(e.get("mirror") == "https://hf-mirror.com" for e in events), events[-3:]
        assert events[-1]["url"] == "https://hf-mirror.com/org/repo"
    finally:
        if real_mod is not None:
            sys.modules["huggingface_hub"] = real_mod
        else:
            sys.modules.pop("huggingface_hub", None)
    print("7 mirror fallback (offline simulate): PASS")


def test_cancel_snapshot_offline() -> None:
    """模拟下载过程中取消：tqdm 回调一旦发现 cancel 即抛 DownloadCancelled，_download_snapshot 向上传播。"""
    from livesub.asr.whisper_engine import _download_snapshot

    from livesub import config as cfg

    cfg.mirrors_file().write_text("https://hf-mirror.com\n", encoding="utf-8")
    fake_mod = type(sys)("huggingface_hub")

    def snapshot_download(repo, **kwargs):
        tqdm_cls = kwargs["tqdm_class"]
        bar = tqdm_cls(total=100, desc="model.bin")
        bar.update(10)
        tr.cancel()               # 用户点了 ✕
        bar.update(20)            # 下一次刷新时抛 DownloadCancelled
        return "should not reach"

    fake_mod.snapshot_download = snapshot_download  # type: ignore[attr-defined]
    real_mod = sys.modules.get("huggingface_hub")
    sys.modules["huggingface_hub"] = fake_mod  # type: ignore[assignment]
    try:
        tr = DownloadProgressTracker("m", "org/repo", min_interval=0.0)
        try:
            _download_snapshot("org/repo", tempfile.mkdtemp(), tracker=tr)
            raise AssertionError("expected DownloadCancelled")
        except hk_dl_cancel():
            pass
    finally:
        if real_mod is not None:
            sys.modules["huggingface_hub"] = real_mod
        else:
            sys.modules.pop("huggingface_hub", None)
    print("8 cancel during download (offline simulate): PASS")


def hk_dl_cancel():
    from livesub.core.download import DownloadCancelled

    return DownloadCancelled


def test_run_abortable_immediate() -> None:
    """run_abortable：底层 fn 卡住（sleep 30s）时，cancel 后调用方立即返回（<1s）。"""
    import threading as _th
    import time as _time

    from livesub.core.download import DownloadCancelled, run_abortable

    tr = DownloadProgressTracker("m", "r", lambda i: None, min_interval=0.0)
    _th.Timer(0.3, tr.cancel).start()
    t0 = _time.time()
    try:
        run_abortable(lambda: _time.sleep(30), tr)
        raise AssertionError("expected DownloadCancelled")
    except DownloadCancelled:
        pass
    assert _time.time() - t0 < 1.5, _time.time() - t0
    # 正常返回也工作
    assert run_abortable(lambda: 42, DownloadProgressTracker("m", "r")) == 42
    # 异常原样向上抛
    try:
        run_abortable(lambda: (_ for _ in ()).throw(ValueError("boom")), DownloadProgressTracker("m", "r"))
        raise AssertionError("expected ValueError")
    except ValueError:
        pass
    print("9 run_abortable immediate cancel: PASS")


def test_whisper_load_uses_caller_tracker() -> None:
    """WhisperEngine.load 必须使用调用方传入的 tracker（不能被覆盖），取消后不回退镜像重下。"""
    import threading as _th
    import time as _time

    from livesub.asr.whisper_engine import WhisperEngine
    from livesub.core.download import DownloadCancelled

    cfg = config
    cfg.reset_preferred_endpoint()
    cfg.mirrors_file().write_text("https://hf-mirror.com\n", encoding="utf-8")
    snap_calls: list = []

    def fake_snapshot(repo, **kwargs):
        snap_calls.append(kwargs.get("endpoint"))
        tqdm_cls = kwargs.get("tqdm_class")
        if tqdm_cls is not None:
            bar = tqdm_cls(total=100, desc="model.bin")
            bar.update(1)
            t0 = _time.time()
            while _time.time() - t0 < 10:
                try:
                    bar.update(1)
                except DownloadCancelled:
                    raise
                _time.sleep(0.05)
        raise OSError("fake timeout")

    fake_hf = type(sys)("huggingface_hub")
    fake_hf.snapshot_download = fake_snapshot  # type: ignore[attr-defined]
    fake_fw = type(sys)("faster_whisper")

    class _WM:
        def __init__(self, *a, **k):
            raise AssertionError("should not load model")

    fake_fw.WhisperModel = _WM  # type: ignore[attr-defined]
    real_hf, real_fw = sys.modules.get("huggingface_hub"), sys.modules.get("faster_whisper")
    sys.modules["huggingface_hub"] = fake_hf  # type: ignore[assignment]
    sys.modules["faster_whisper"] = fake_fw  # type: ignore[assignment]
    try:
        eng = WhisperEngine()
        events: list[dict] = []
        tr = DownloadProgressTracker("large-v3-turbo", "org/repo", events.append, min_interval=0.0,
                                     endpoint=cfg.HF_DEFAULT_ENDPOINT)
        _th.Timer(0.3, tr.cancel).start()
        t0 = _time.time()
        try:
            eng.load("large-v3-turbo", "cpu", download_cb=events.append, tracker=tr)
            raise AssertionError("expected DownloadCancelled")
        except DownloadCancelled:
            pass
        assert _time.time() - t0 < 3.0
        assert snap_calls == [None], snap_calls   # 不得回退镜像重新下载
        assert events[-1]["cancelled"] is True
    finally:
        if real_hf is not None:
            sys.modules["huggingface_hub"] = real_hf
        else:
            sys.modules.pop("huggingface_hub", None)
        if real_fw is not None:
            sys.modules["faster_whisper"] = real_fw
        else:
            sys.modules.pop("faster_whisper", None)
    print("10 whisper load cancel (caller tracker) + no mirror retry: PASS")


def test_pipeline_cancel_stops_start_flow() -> None:
    """点 ✕ 取消下载：不仅停下载，也停止整个「开始」流程（running=False，回调 _on_stopped）。"""
    import time as _time

    from livesub.core.download import DownloadCancelled
    from livesub.core.pipeline import Pipeline
    from livesub.storage.store import SubtitleStore

    cfg = config
    cfg.ensure_dirs()
    cfg.reset_preferred_endpoint()
    cfg.mirrors_file().write_text("https://hf-mirror.com\n", encoding="utf-8")
    snap_calls: list = []

    def fake_snapshot(repo, **kwargs):
        snap_calls.append(kwargs.get("endpoint"))
        tqdm_cls = kwargs.get("tqdm_class")
        if tqdm_cls is not None:
            bar = tqdm_cls(total=100, desc="model.bin")
            bar.update(1)
            t0 = _time.time()
            while _time.time() - t0 < 15:
                try:
                    bar.update(1)
                except DownloadCancelled:
                    raise
                _time.sleep(0.05)
        raise OSError("fake timeout")

    fake_hf = type(sys)("huggingface_hub")
    fake_hf.snapshot_download = fake_snapshot  # type: ignore[attr-defined]
    real_hf = sys.modules.get("huggingface_hub")
    sys.modules["huggingface_hub"] = fake_hf  # type: ignore[assignment]

    class _Col:
        def __init__(self):
            self.stopped = False
            self.errors = []
            self.progress = []
            self.dl = []

        def _on_partial(self, s): pass
        def _on_asr_final(self, s): pass
        def _on_final(self, s): pass
        def _on_status(self, t): pass
        def _on_progress(self, t): self.progress.append(t)
        def _on_error(self, t): self.errors.append(t)
        def _on_level(self, v): pass
        def _on_started(self): pass
        def _on_stopped(self): self.stopped = True
        def _on_session(self, sid): pass
        def _on_download_progress(self, info): self.dl.append(info)

    try:
        store = SubtitleStore(os.path.join(_TMP, "cancel_start.db"))
        settings = dict(cfg.DEFAULT_SETTINGS)
        settings.update({"whisper_model": "large-v3-turbo", "device": "cpu", "translation_enabled": False})
        col = _Col()
        pipe = Pipeline(settings, store, col)
        src_started: list = []
        pipe._sources.start = lambda *a, **k: src_started.append(1)  # type: ignore[assignment]
        pipe.start()
        t0 = _time.time()
        while not snap_calls and _time.time() - t0 < 5:
            _time.sleep(0.05)
        assert snap_calls and pipe.is_downloading
        _time.sleep(0.15)
        assert pipe.cancel_download() is True
        t0 = _time.time()
        while not col.stopped and _time.time() - t0 < 5:
            _time.sleep(0.05)
        assert col.stopped and not pipe.running
        assert snap_calls == [None], snap_calls     # 取消后不回退镜像重下
        assert not src_started, "cancel should stop before audio capture starts"
        assert not col.errors, col.errors
        assert "已中断模型下载" in col.progress
        assert any(e.get("cancelled") for e in col.dl)
        store.close()
    finally:
        if real_hf is not None:
            sys.modules["huggingface_hub"] = real_hf
        else:
            sys.modules.pop("huggingface_hub", None)
    print("11 pipeline cancel stops start flow: PASS")




def test_start_waits_for_all_models() -> None:
    """启动：翻译模型未就绪（在下载/加载）时不进入运行态；全部就绪后才回调 _on_started；
    翻译模型加载失败时启动失败并有明确错误。"""
    import threading as _th
    import time as _time

    from livesub.core.pipeline import Pipeline
    from livesub.storage.store import SubtitleStore

    cfg = config
    cfg.ensure_dirs()
    cfg.save_settings(dict(cfg.DEFAULT_SETTINGS))

    class _Col:
        def __init__(self):
            self.events = []

        def _on_partial(self, s): pass
        def _on_asr_final(self, s): pass
        def _on_final(self, s): pass
        def _on_status(self, t): self.events.append(("status", t))
        def _on_progress(self, t): self.events.append(("progress", t))
        def _on_error(self, t): self.events.append(("error", t))
        def _on_warn(self, t): self.events.append(("warn", t))
        def _on_level(self, v): pass
        def _on_started(self): self.events.append(("started", _time.time()))
        def _on_stopped(self): self.events.append(("stopped", _time.time()))
        def _on_session(self, sid): pass
        def _on_download_progress(self, info): pass

    class _Src:
        def __init__(self):
            import threading
            self.error = None
            self.last_level = 0.0
            self.emitted = 0
            self._thread = threading.Thread(target=lambda: _time.sleep(0.3), daemon=True)

        def start(self):
            self._thread.start()

        def stop(self):
            pass

    class _SlowTrans:
        device = "cpu"
        loaded = False

        def load(self, *a, **k):
            _time.sleep(1.2)
            self.loaded = True

        def release(self):
            self.loaded = False

    class _BadTrans:
        device = "cpu"
        loaded = False

        def load(self, *a, **k):
            raise RuntimeError("boom in translator")

        def release(self):
            pass

    def _mk(trans, settings):
        store = SubtitleStore(os.path.join(_TMP, f"wait_{_time.time_ns()}.db"))
        col = _Col()
        p = Pipeline(settings, store, col)
        p._whisper.load = lambda *a, **k: None
        # start() 会按设置重新实例化翻译器，这里让工厂保留测试注入的假翻译器
        p._new_translator = lambda: trans
        p._sources.start = lambda *a, **k: p._sources.sources.update({"system": _Src()})
        p._sources.live_sources = lambda: ["system"]
        p._sources.errors = lambda: []
        return p, store, col

    base = dict(cfg.DEFAULT_SETTINGS)
    base.update({"whisper_model": "small", "device": "cpu", "translation_enabled": True,
                 "audio_system_enabled": True, "audio_mic_enabled": False})

    # 1) 翻译模型加载慢：started 必须等它完成
    p, st, col = _mk(_SlowTrans(), dict(base))
    t0 = _time.time()
    p.start()
    deadline = t0 + 6
    while not any(e[0] == "started" for e in col.events) and _time.time() < deadline:
        _time.sleep(0.05)
    started_at = next((e[1] for e in col.events if e[0] == "started"), None)
    assert started_at is not None, col.events
    assert started_at - t0 >= 1.1, started_at - t0
    names = [e[0] for e in col.events]
    i_audio = next((i for i, e in enumerate(col.events) if e[0] == "progress" and "音频采集" in e[1]), None)
    i_started = names.index("started")
    assert i_audio is not None and i_audio < i_started, (i_audio, i_started)
    p.stop()
    st.close()

    # 2) 翻译模型加载失败：不进入运行态，错误明确，通知 stopped
    p, st, col = _mk(_BadTrans(), dict(base))
    p.start()
    deadline = _time.time() + 5
    while not any(e[0] == "stopped" for e in col.events) and _time.time() < deadline:
        _time.sleep(0.05)
    names = [e[0] for e in col.events]
    errs = [e[1] for e in col.events if e[0] == "error"]
    assert "started" not in names and "stopped" in names, col.events
    assert any("翻译模型加载失败" in e for e in errs), errs
    assert not p.running
    st.close()

    # 3) 两个音频开关都关闭：启动失败，提示至少打开一个音频来源
    p, st, col = _mk(_SlowTrans(), dict(base, audio_system_enabled=False, audio_mic_enabled=False))
    p.start()
    deadline = _time.time() + 5
    while not any(e[0] == "stopped" for e in col.events) and _time.time() < deadline:
        _time.sleep(0.05)
    names = [e[0] for e in col.events]
    errs = [e[1] for e in col.events if e[0] == "error"]
    assert "started" not in names and "stopped" in names, col.events
    assert any("至少打开一个音频来源" in e for e in errs), errs
    st.close()
    print("12 startup waits all models + clear errors: PASS")


def test_preferred_endpoint_after_mirror_success() -> None:
    """官方站失败、镜像成功后：后续下载把该镜像作为第一候选，不再先卡官方站；
    若该镜像后来不可用，要回退到官方站/其它镜像。"""
    from livesub.asr.whisper_engine import _download_snapshot
    from livesub import config as cfg

    cfg.reset_preferred_endpoint()
    p = cfg.mirrors_file()
    p.write_text("https://hf-mirror.com\nhttps://mirror2.example.com\n", encoding="utf-8")
    # 默认顺序：官方站在第一位
    assert cfg.download_endpoints()[0] == cfg.HF_DEFAULT_ENDPOINT

    calls: list = []
    state = {"official_ok": False, "mirror_ok": True, "mirror2_ok": False}

    def snapshot_download(repo, **kwargs):
        ep = kwargs.get("endpoint") or cfg.HF_DEFAULT_ENDPOINT
        calls.append(ep)
        if ep == cfg.HF_DEFAULT_ENDPOINT and not state["official_ok"]:
            raise OSError("official blocked")
        if ep == "https://hf-mirror.com" and not state["mirror_ok"]:
            raise OSError("mirror blocked")
        if ep == "https://mirror2.example.com" and not state["mirror2_ok"]:
            raise OSError("mirror2 blocked")
        return "ok"

    fake_mod = type(sys)("huggingface_hub")
    fake_mod.snapshot_download = snapshot_download  # type: ignore[attr-defined]
    real_mod = sys.modules.get("huggingface_hub")
    sys.modules["huggingface_hub"] = fake_mod  # type: ignore[assignment]
    try:
        tr = DownloadProgressTracker("m", "org/repo", lambda i: None, min_interval=0.0,
                                     endpoint=cfg.download_endpoints()[0])
        _download_snapshot("org/repo", tempfile.mkdtemp(), tracker=tr)
        assert calls == [cfg.HF_DEFAULT_ENDPOINT, "https://hf-mirror.com"], calls
        assert cfg.preferred_endpoint() == "https://hf-mirror.com"
        # 后续下载（第二个模型）：第一候选就是已成功的镜像
        eps = cfg.download_endpoints()
        assert eps[0] == "https://hf-mirror.com", eps
        assert cfg.HF_DEFAULT_ENDPOINT in eps and "https://mirror2.example.com" in eps
        calls.clear()
        tr2 = DownloadProgressTracker("m2", "org/repo", lambda i: None, min_interval=0.0,
                                      endpoint=eps[0])
        _download_snapshot("org/repo", tempfile.mkdtemp(), tracker=tr2)
        assert calls == ["https://hf-mirror.com"], calls   # 不再先打官方站

        # 镜像后来不可用：回退到官方站（官方已恢复）成功，并记住官方站
        state["mirror_ok"] = False
        state["official_ok"] = True
        calls.clear()
        tr3 = DownloadProgressTracker("m3", "org/repo", lambda i: None, min_interval=0.0,
                                      endpoint=cfg.download_endpoints()[0])
        _download_snapshot("org/repo", tempfile.mkdtemp(), tracker=tr3)
        assert calls == ["https://hf-mirror.com", cfg.HF_DEFAULT_ENDPOINT], calls
        assert cfg.preferred_endpoint() == cfg.HF_DEFAULT_ENDPOINT
    finally:
        cfg.reset_preferred_endpoint()
        if real_mod is not None:
            sys.modules["huggingface_hub"] = real_mod
        else:
            sys.modules.pop("huggingface_hub", None)
    print("13 preferred endpoint remembered + fallback: PASS")


def main() -> int:
    test_tracker()
    test_none_stdio_tqdm()
    test_ui()
    test_cancel()
    test_mirrors()
    test_ui_cancel_button()
    test_mirror_fallback_offline()
    test_cancel_snapshot_offline()
    test_run_abortable_immediate()
    test_whisper_load_uses_caller_tracker()
    test_pipeline_cancel_stops_start_flow()
    test_start_waits_for_all_models()
    test_preferred_endpoint_after_mirror_success()
    print("test_download_progress: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
