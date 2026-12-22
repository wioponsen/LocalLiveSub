"""应用入口：python run.py"""
from __future__ import annotations

import logging
import os
import sys

# 让 python run.py 在任意工作目录下都能找到 livesub 包
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# 打包为无控制台程序（PyInstaller console=False）时 sys.stdout/sys.stderr 为 None，
# 第三方库（huggingface_hub/tqdm 下载进度等）写流会抛 AttributeError；
# 必须在使用它们之前用 devnull 兜底，并把进度条关掉（无控制台也看不到）。
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")


def _ensure_stdio() -> None:
    """无控制台打包下为 sys.stdout/stderr/stdin 提供 os.devnull 兜底。"""
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        from livesub.config import ensure_stdio

        ensure_stdio()
    except Exception:
        for name in ("stdout", "stderr"):
            if getattr(sys, name) is None:
                try:
                    setattr(sys, name, open(os.devnull, "w", encoding="utf-8", errors="replace"))
                except Exception:
                    import io

                    setattr(sys, name, io.StringIO())
        if sys.stdin is None:
            try:
                sys.stdin = open(os.devnull, "r", encoding="utf-8", errors="replace")
            except Exception:
                import io

                sys.stdin = io.StringIO()


_ensure_stdio()


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    from PySide6.QtWidgets import QApplication
    from PySide6.QtCore import Qt

    from livesub import config
    from livesub.core.bus import AppController
    from livesub.storage.store import SubtitleStore
    from livesub.ui.main_window import MainWindow, _app_icon

    config.ensure_dirs()

    # Windows 任务栏分组/图标：使用独立的 AppUserModelID，避免任务栏显示 Python 解释器图标
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LocalLiveSub.Desktop.0.6")
        except Exception:
            pass

    app = QApplication(sys.argv)
    app.setApplicationName("LocalLiveSub")
    app.setApplicationDisplayName("LocalLiveSub")
    app.setWindowIcon(_app_icon())
    app.setQuitOnLastWindowClosed(False)

    store = SubtitleStore()
    controller = AppController(store=store)
    # 启动时若上次字幕条是可见的，恢复显示
    window = MainWindow(controller, store)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
