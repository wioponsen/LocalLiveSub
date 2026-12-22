"""主控制面板窗口。"""
from __future__ import annotations

import logging
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QSize, Signal, QUrl, QEvent
from PySide6.QtGui import (
    QAction, QIcon, QPainter, QColor, QFont, QPixmap, QDesktopServices, QKeySequence,
)
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton,
    QComboBox, QCheckBox, QSlider, QListWidget, QListWidgetItem, QFrame, QFileDialog,
    QMessageBox, QSizePolicy, QApplication, QSystemTrayIcon, QMenu, QProgressBar,
    QDialog, QDialogButtonBox, QTextBrowser, QKeySequenceEdit, QSpinBox,
)

from .. import config
from ..audio.capture import list_microphone_devices, list_output_devices
from ..core.bus import AppController
from ..core.hotkeys import ACTION_IDS, ACTIONS, RECOMMENDED_HOTKEYS, HotkeyManager, normalize_hotkey
from ..core.models import SubtitleSegment, strip_display_prefix
from ..storage.store import EXPORTERS, SubtitleStore
from .overlay import OverlayBar
from .styles import PANEL_QSS, OVERLAY_TEXT_COLORS

log = logging.getLogger(__name__)


def _fmt_clock(seconds: float) -> str:
    s = max(0, int(seconds))
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _fmt_wall(ts: float | None) -> str:
    """系统时间（本地时区）HH:MM:SS。"""
    if not ts:
        return ""
    return time.strftime("%H:%M:%S", time.localtime(float(ts)))


def _fmt_size(n: float) -> str:
    """把字节数格式化为人类可读大小。"""
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} TB"


def _app_icon() -> QIcon:
    """应用图标：优先使用 assets/icon.ico（多尺寸，Windows 任务栏/托盘/标题栏清晰），
    找不到资源时退回用代码画的同款图标（深底 + 两行字幕横线：原文 + 青色译文）。"""
    for icon_path in (
        Path(__file__).resolve().parent.parent / "assets" / "icon.ico",
        Path(config.app_dir()) / "assets" / "icon.ico",
    ):
        if icon_path.exists():
            icon = QIcon(str(icon_path))
            if not icon.isNull():
                return icon
    pm = QPixmap(64, 64)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setBrush(QColor("#14212B"))
    p.setPen(QColor("#2E8F84"))
    p.drawRoundedRect(2, 2, 60, 60, 14, 14)
    p.setPen(Qt.NoPen)
    p.setBrush(QColor("#3FB6A8"))
    p.drawRoundedRect(12, 38, 40, 7, 3, 3)
    p.setBrush(QColor("#E6E2D6"))
    p.drawRoundedRect(16, 24, 32, 6, 3, 3)
    p.end()
    return QIcon(pm)


class ToggleSwitch(QWidget):
    """简洁的滑动开关（用于「显示字幕条」等布尔设置）。"""

    toggled = Signal(bool)

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._checked = bool(checked)
        self.setFixedSize(40, 22)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, checked: bool) -> None:
        """程序设置状态（不发信号）；用户点击才发 toggled。"""
        checked = bool(checked)
        if checked != self._checked:
            self._checked = checked
            self.update()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self.rect().contains(event.position().toPoint()):
            self._checked = not self._checked
            self.update()
            self.toggled.emit(self._checked)
            event.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() in (Qt.Key_Space, Qt.Key_Return, Qt.Key_Enter):
            self._checked = not self._checked
            self.update()
            self.toggled.emit(self._checked)
            event.accept()
            return
        super().keyPressEvent(event)

    def paintEvent(self, event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = self.rect()
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#3FB6A8") if self._checked else QColor("#1F3543"))
        p.drawRoundedRect(r.adjusted(0, 2, 0, -2), 9, 9)
        d = r.height() - 8
        x = r.width() - d - 4 if self._checked else 4
        p.setBrush(QColor("#F2EFE6"))
        p.drawEllipse(x, 4, d, d)
        p.end()


class AboutDialog(QDialog):
    """关于 LocalLiveSub：软件名称/版本、致谢（开源库）、作者信息（均可点击链接）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("关于 LocalLiveSub")
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setStyleSheet(PANEL_QSS + """
            QDialog { background: #101A22; }
            QLabel#aboutTitle { color: #F2EFE6; font-size: 22px; font-weight: 700; }
            QLabel#aboutVersion { color: #7F94A0; font-size: 13px; }
            QLabel#aboutSection { color: #7F94A0; font-size: 11px; font-weight: 600; letter-spacing: 1px; }
            QLabel#aboutBody { color: #C9D4D9; font-size: 13px; }
            QLabel#aboutLink { color: #3FB6A8; font-size: 13px; }
            QLabel#aboutCredit { color: #C9D4D9; font-size: 12px; }
        """)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(10)

        head = QHBoxLayout()
        head.setSpacing(10)
        icon_lbl = QLabel()
        icon_lbl.setPixmap(_app_icon().pixmap(40, 40))
        icon_lbl.setFixedSize(40, 40)
        head.addWidget(icon_lbl)
        name = QLabel("LocalLiveSub"); name.setObjectName("aboutTitle")
        ver = QLabel(f"v{config.APP_VERSION}"); ver.setObjectName("aboutVersion")
        head.addWidget(name)
        head.addWidget(ver, 0, Qt.AlignBottom)
        head.addStretch(1)
        lay.addLayout(head)

        desc = QLabel(config.APP_DESCRIPTION)
        desc.setObjectName("aboutBody")
        desc.setWordWrap(True)
        lay.addWidget(desc)

        def _section(text: str) -> QLabel:
            lbl = QLabel(text)
            lbl.setObjectName("aboutSection")
            return lbl

        # ---- 致谢（开源库）----
        lay.addWidget(_section("致谢 · 使用的开源库"))
        credits = QLabel(
            "<br>".join(
                f"<b>{name}</b> — {usage}" for name, usage in config.OPEN_SOURCE_CREDITS
            )
        )
        credits.setObjectName("aboutCredit")
        credits.setWordWrap(True)
        credits.setTextFormat(Qt.RichText)
        lay.addWidget(credits)

        # ---- 作者信息 ----
        lay.addWidget(_section("作者"))
        author = QLabel(
            f"作者：{config.AUTHOR_NAME}<br>"
            f'邮件：<a href="mailto:{config.AUTHOR_EMAIL}" style="color:#3FB6A8">{config.AUTHOR_EMAIL}</a><br>'
            f'主页：<a href="{config.AUTHOR_HOMEPAGE}" style="color:#3FB6A8">{config.AUTHOR_HOMEPAGE}</a>'
        )
        author.setObjectName("aboutBody")
        author.setTextFormat(Qt.RichText)
        author.setOpenExternalLinks(True)
        author.setTextInteractionFlags(Qt.TextBrowserInteraction)
        author.setWordWrap(True)
        lay.addWidget(author)

        lay.addStretch(1)
        btns = QDialogButtonBox(QDialogButtonBox.Close)
        btns.button(QDialogButtonBox.Close).setText("关闭")
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)


class HotkeyDialog(QDialog):
    """快捷键设置：为 4 个功能设置全局快捷键（默认全部未设置）。

    每个功能一行：名称 | 快捷键输入框（点击后按下组合键） | 清除。
    确定时做格式校验与重复检查；冲突/非法时留在对话框内提示并聚焦对应输入框。
    """

    def __init__(self, values: dict[str, str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("快捷键设置")
        self.setModal(True)
        self.setMinimumWidth(500)
        self.setStyleSheet(PANEL_QSS + """
            QDialog { background: #101A22; }
            QLabel#hkTitle { color: #F2EFE6; font-size: 17px; font-weight: 700; }
            QLabel#hkHint { color: #7F94A0; font-size: 12px; }
            QLabel#hkName { color: #C9D4D9; font-size: 13px; }
            QLabel#hkError { color: #E4756A; font-size: 12px; }
            QKeySequenceEdit {
                background: #0D161C; border: 1px solid #24404F; border-radius: 6px;
                padding: 4px 8px; color: #E6E2D6; min-height: 24px; min-width: 190px;
            }
            QKeySequenceEdit:hover { border-color: #356072; }
            QKeySequenceEdit:focus { border-color: #3FB6A8; }
        """)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 18)
        lay.setSpacing(10)

        title = QLabel("快捷键设置")
        title.setObjectName("hkTitle")
        lay.addWidget(title)
        hint = QLabel(
            "点击输入框后按下想要的组合键（如 Ctrl+Alt+S、F9），需包含修饰键或功能键。\n"
            "留空表示不设置；快捷键在 LocalLiveSub 位于后台时同样生效。"
        )
        hint.setObjectName("hkHint")
        hint.setWordWrap(True)
        lay.addWidget(hint)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(0, 1)
        self._edits: dict[str, QKeySequenceEdit] = {}
        self._clear_btns: dict[str, QPushButton] = {}
        for row, (action_id, _setting_key, label_text) in enumerate(ACTIONS):
            name = QLabel(label_text)
            name.setObjectName("hkName")
            grid.addWidget(name, row, 0)

            edit = QKeySequenceEdit()
            edit.setMaximumSequenceLength(1)
            edit.setClearButtonEnabled(True)
            edit.setKeySequence(QKeySequence(normalize_hotkey(values.get(action_id, ""))))
            edit.setToolTip("点击后按下组合键；按 Backspace/Delete 可清空")
            edit.keySequenceChanged.connect(lambda _seq, aid=action_id: self._on_edit_changed(aid))
            self._edits[action_id] = edit
            grid.addWidget(edit, row, 1)

            btn = QPushButton("清除")
            btn.setObjectName("ghost")
            btn.clicked.connect(lambda _=False, aid=action_id: self._clear_action(aid))
            self._clear_btns[action_id] = btn
            grid.addWidget(btn, row, 2)
        lay.addLayout(grid)

        self._error_label = QLabel("")
        self._error_label.setObjectName("hkError")
        self._error_label.setWordWrap(True)
        lay.addWidget(self._error_label)

        # 「推荐快捷键」：一键把推荐组合填入 4 个输入框（仍可再手动改）
        rec_row = QHBoxLayout()
        rec_row.setSpacing(10)
        self.recommend_btn = QPushButton("推荐快捷键")
        self.recommend_btn.setToolTip(
            "一键填充推荐组合：开始/停止 Ctrl+Alt+S、开始录音/结束录音 Ctrl+Alt+R、"
            "实时翻译 Ctrl+Alt+T、显示/隐藏字幕条 Ctrl+Alt+O"
        )
        self.recommend_btn.clicked.connect(self._fill_recommended)
        rec_row.addWidget(self.recommend_btn)
        self._recommend_hint = QLabel(
            " / ".join(
                f"{name.split(' / ')[0]} {RECOMMENDED_HOTKEYS.get(aid, '')}"
                for aid, _, name in ACTIONS
                if RECOMMENDED_HOTKEYS.get(aid)
            )
        )
        self._recommend_hint.setObjectName("hkHint")
        self._recommend_hint.setWordWrap(True)
        rec_row.addWidget(self._recommend_hint, 1)
        lay.addLayout(rec_row)

        lay.addStretch(1)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Ok).setText("确定")
        btns.button(QDialogButtonBox.Cancel).setText("取消")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    # ---- 内部 ---------------------------------------------------------------
    def _on_edit_changed(self, action_id: str) -> None:
        """输入框内容变化时清掉旧错误提示。"""
        if self._error_label.text():
            self._error_label.setText("")

    def _clear_action(self, action_id: str) -> None:
        self._edits[action_id].clear()
        self._error_label.setText("")

    def _fill_recommended(self) -> None:
        """把推荐快捷键组合填入各输入框（覆盖当前值；仍可再手动修改或清除）。"""
        for action_id, seq in RECOMMENDED_HOTKEYS.items():
            if action_id in self._edits:
                self._edits[action_id].setKeySequence(QKeySequence(seq))
        self._error_label.setText("")

    def values(self) -> dict[str, str]:
        """返回 {action_id: 规范化快捷键}（未设置为 ""）。"""
        return {
            aid: normalize_hotkey(self._edits[aid].keySequence().toString(QKeySequence.PortableText))
            for aid in ACTION_IDS
        }

    def validate(self) -> str | None:
        """校验当前输入；合法返回 None，否则返回错误信息。"""
        from ..core.hotkeys import is_hotkey_valid

        vals = self.values()
        names = {aid: name for aid, _, name in ACTIONS}
        seen: dict[str, str] = {}
        for aid in ACTION_IDS:
            text = vals[aid]
            if not text:
                continue
            if not is_hotkey_valid(text):
                return f"「{names[aid]}」的快捷键需要包含修饰键（Ctrl/Alt/Shift/Win）或功能键（F1–F24）"
            if text in seen:
                return f"「{names[aid]}」与「{names[seen[text]]}」使用了相同的快捷键：{text}"
            seen[text] = aid
        return None

    def accept(self) -> None:  # noqa: D401
        err = self.validate()
        if err:
            self._error_label.setText(err)
            return
        super().accept()



class SliderSpin(QWidget):
    """滑块 + 右侧数值框（固定搭配）：拖动滑块更新数值框，编辑数值框同步滑块。"""

    valueChanged = Signal(int)

    def __init__(self, minimum: int, maximum: int, step: int = 1, suffix: str = "",
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.slider = QSlider(Qt.Horizontal)
        self.slider.setRange(minimum, maximum)
        self.slider.setSingleStep(step)
        self.spin = QSpinBox()
        self.spin.setRange(minimum, maximum)
        self.spin.setSingleStep(step)
        if suffix:
            self.spin.setSuffix(suffix)
        self.spin.setFixedWidth(72)
        self.spin.setAlignment(Qt.AlignRight)
        self.spin.setButtonSymbols(QSpinBox.NoButtons)
        lay.addWidget(self.slider, 1)
        lay.addWidget(self.spin, 0)
        self._syncing = False
        self.slider.valueChanged.connect(self._on_slider)
        self.spin.valueChanged.connect(self._on_spin)

    def _on_slider(self, v: int) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            self.spin.setValue(int(v))
        finally:
            self._syncing = False
        self.valueChanged.emit(int(v))

    def _on_spin(self, v: int) -> None:
        if self._syncing:
            return
        self._syncing = True
        try:
            self.slider.setValue(int(v))
        finally:
            self._syncing = False
        self.valueChanged.emit(int(v))

    def value(self) -> int:
        return int(self.spin.value())

    def setValue(self, v: int) -> None:
        self._syncing = True
        try:
            self.slider.setValue(int(v))
            self.spin.setValue(int(v))
        finally:
            self._syncing = False

    def setToolTip(self, text: str) -> None:  # noqa: N802
        self.slider.setToolTip(text)
        self.spin.setToolTip(text)

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        super().setEnabled(enabled)
        self.slider.setEnabled(enabled)
        self.spin.setEnabled(enabled)

    def blockSignals(self, b: bool) -> bool:  # noqa: N802
        self.slider.blockSignals(b)
        self.spin.blockSignals(b)
        return super().blockSignals(b)

class MainWindow(QMainWindow):
    def __init__(self, controller: AppController, store: SubtitleStore) -> None:
        super().__init__()
        self.ctl = controller
        self.store = store
        self.overlay = OverlayBar(self.ctl.settings)
        self._session_id: int = 0
        self._partial_utt: int | None = None
        self._final_count = 0
        # 翻译结果先于原文到达（Qt 跨线程信号顺序不保证）时暂存译文，追加历史时回填
        self._pending_tr: dict = {}
        self._pending_preview_tr: dict = {}
        # 当前主预览显示的 final 的 key（prefix final 用 audio_key，普通 final 用 seg_id），
        # 用于 _on_final 精确回填（同一文本重复出现也不会错配）
        self._preview_final_key = None
        self._closing = False

        self.setWindowTitle("LocalLiveSub · 本地 AI 实时字幕")
        self.setWindowIcon(_app_icon())

        self._build_ui()
        # 初始尺寸按布局的 sizeHint 计算，避免内容被压缩重叠（字号/DPI 不同配置下也适用）
        hint = self.sizeHint()
        self.setMinimumSize(max(980, hint.width()), hint.height())
        self.resize(max(1120, hint.width()), max(780, hint.height() + 20))
        self._build_tray()
        self._wire_signals()
        self.overlay.closed.connect(self._on_overlay_closed)
        self.overlay.settings_changed.connect(self._on_overlay_settings_changed)

        self._apply_settings_to_ui()
        self._apply_run_lock(False)
        self._refresh_overlay()
        self._set_status("就绪", "idle")
        self._log("LocalLiveSub 已就绪", "info")
        self._init_hotkeys()

        # 电平表刷新定时器
        self._level_timer = QTimer(self)
        self._level_timer.timeout.connect(self._tick_level)
        self._level_timer.start(80)

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        self.setStyleSheet(PANEL_QSS)

        outer = QVBoxLayout(root)
        outer.setContentsMargins(24, 20, 24, 20)
        outer.setSpacing(14)

        # ---- header ----
        header = QHBoxLayout()
        header.setSpacing(12)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_row = QHBoxLayout()
        title_row.setSpacing(6)
        title = QLabel("LocalLiveSub")
        title.setObjectName("title")
        title.setCursor(Qt.PointingHandCursor)
        title.setToolTip("点击查看关于 LocalLiveSub")
        title.mouseReleaseEvent = self._on_version_clicked  # type: ignore[method-assign]
        self.title_label = title
        self.version_label = QLabel(f"v{config.APP_VERSION}")
        self.version_label.setObjectName("versionLabel")
        self.version_label.setToolTip(f"LocalLiveSub v{config.APP_VERSION}")
        title_row.addWidget(title)
        title_row.addWidget(self.version_label, 0, Qt.AlignBottom)
        title_row.addStretch(1)
        subtitle = QLabel("本地 AI 实时字幕 · 实时翻译")
        subtitle.setObjectName("subtitle")
        title_col.addLayout(title_row)
        title_col.addWidget(subtitle)
        header.addLayout(title_col)
        header.addStretch(1)

        # 快捷键设置（位于开始行中部，靠近开始/翻译等运行控制）
        self.hotkey_btn = QPushButton("快捷键设置")
        self.hotkey_btn.setToolTip("设置全局快捷键：开始/停止、开始录音/结束录音、显示字幕条、实时翻译")
        self.hotkey_btn.clicked.connect(self._on_hotkey_settings)
        header.addWidget(self.hotkey_btn)

        # 语音转文字（ASR）始终开启（不可取消），实时翻译可切换（运行中也立即生效）
        self.asr_cb = QCheckBox("语音转文字（ASR）")
        self.asr_cb.setChecked(True)
        self.asr_cb.setEnabled(False)
        self.asr_cb.setToolTip("语音转文字始终开启，是识别和翻译的基础，不可关闭。")
        self.translate_cb = QCheckBox("实时翻译")
        self.translate_cb.setToolTip("实时翻译开关：关闭后只显示识别原文；运行中切换立即生效（打开时自动加载翻译模型）。")
        header.addWidget(self.asr_cb)
        header.addWidget(self.translate_cb)
        self.status_label = QLabel("就绪")
        self.status_label.setObjectName("statusLabel")
        header.addWidget(self.status_label)
        self.start_btn = QPushButton("开始")
        self.start_btn.setObjectName("primary")
        self.start_btn.setMinimumWidth(120)
        header.addWidget(self.start_btn)
        outer.addLayout(header)

        # ---- body: 左设置 / 右字幕 ----
        body = QHBoxLayout()
        body.setSpacing(14)
        outer.addLayout(body, 1)

        # 左栏
        left = QVBoxLayout()
        left.setSpacing(12)
        left.setContentsMargins(0, 0, 0, 0)
        body.addLayout(left, 0)

        left.addWidget(self._build_source_card())
        left.addWidget(self._build_lang_card())
        left.addWidget(self._build_overlay_card())
        left.addWidget(self._build_log_card())

        # 右栏
        right = QVBoxLayout()
        right.setSpacing(12)
        right.setContentsMargins(0, 0, 0, 0)
        body.addLayout(right, 1)

        right.addWidget(self._build_preview_card(), 0)
        right.addWidget(self._build_history_card(), 1)

        # ---- 模型目录栏（迁移只涉及模型；数据库/设置固定在程序目录）----
        data_row = QHBoxLayout()
        data_row.setSpacing(10)
        self.data_dir_label = QLabel("")
        self.data_dir_label.setObjectName("dataDirLabel")
        self.data_dir_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.data_dir_label.setToolTip(
            "模型文件保存在这个目录（可迁移）。\n"
            "livesub.db 和 settings.json 固定保存在程序目录，不参与迁移。"
        )
        data_row.addWidget(self.data_dir_label, 1)
        self.open_dir_btn = QPushButton("打开目录")
        self.open_dir_btn.setObjectName("ghost")
        self.open_dir_btn.clicked.connect(self._on_open_models_dir)
        data_row.addWidget(self.open_dir_btn)
        self.legacy_btn = QPushButton("从旧版目录迁移…")
        self.legacy_btn.clicked.connect(self._on_migrate_legacy)
        data_row.addWidget(self.legacy_btn)
        self.migrate_btn = QPushButton("迁移模型…")
        self.migrate_btn.setToolTip("把模型目录（只含模型）迁移到新的位置")
        self.migrate_btn.clicked.connect(self._on_migrate_models)
        data_row.addWidget(self.migrate_btn)
        outer.addLayout(data_row)
        self.app_dir_label = QLabel("")
        self.app_dir_label.setObjectName("dataDirLabel")
        self.app_dir_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.app_dir_label.setToolTip("数据库 livesub.db 和设置 settings.json 固定保存在程序目录")
        outer.addWidget(self.app_dir_label)
        self._refresh_data_dir_label()
        self._update_legacy_button()

    def _refresh_data_dir_label(self) -> None:
        try:
            self.data_dir_label.setText(f"模型目录：{config.MODELS_DIR}")
            self.app_dir_label.setText(
                f"程序目录：{config.app_dir()} "
            )
        except Exception:
            pass

    def _card(self, title: str, title_extra: QWidget | None = None) -> tuple[QFrame, QVBoxLayout]:
        frame = QFrame()
        frame.setObjectName("section")
        lay = QVBoxLayout(frame)
        lay.setContentsMargins(16, 12, 16, 14)
        lay.setSpacing(10)
        lbl = QLabel(title)
        lbl.setObjectName("sectionLabel")
        if title_extra is None:
            lay.addWidget(lbl)
        else:
            row = QHBoxLayout()
            row.setSpacing(8)
            row.addWidget(lbl)
            row.addStretch(1)
            row.addWidget(title_extra)
            lay.addLayout(row)
        return frame, lay

    def _build_source_card(self) -> QFrame:
        title_extra = QWidget()
        trow = QHBoxLayout(title_extra)
        trow.setContentsMargins(0, 0, 0, 0)
        trow.setSpacing(6)
        refresh_lbl = QLabel("刷新设备")
        refresh_lbl.setStyleSheet("color: #7F94A0; font-size: 11px;")
        self.refresh_devices_btn = QPushButton("↻")
        self.refresh_devices_btn.setObjectName("ghost")
        self.refresh_devices_btn.setToolTip("重新枚举系统的音频输入/输出设备")
        self.refresh_devices_btn.setFixedSize(24, 22)
        self.refresh_devices_btn.clicked.connect(self._on_refresh_devices)
        trow.addWidget(refresh_lbl)
        trow.addWidget(self.refresh_devices_btn)
        card, lay = self._card("音频与模型", title_extra=title_extra)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.setColumnMinimumWidth(0, 132)   # 标签列留足宽度，避免文字被挤压
        grid.setColumnStretch(1, 1)

        row = 0
        # 系统音源：标签 + 开关 + 输出设备下拉（只列系统声音输出设备）
        sys_row = QHBoxLayout()
        sys_row.setSpacing(6)
        self.system_switch = ToggleSwitch(True)
        self.system_switch.setToolTip("系统音源开关：采集电脑正在播放的声音（如视频/会议/网课）。运行中切换立即生效。")
        sys_row.addWidget(self.system_switch)
        self.system_combo = QComboBox()
        self.system_combo.setToolTip("选择要采集的系统声音输出设备（默认跟随系统当前输出）")
        self.system_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        sys_row.addWidget(self.system_combo, 1)
        grid.addWidget(QLabel("系统音源"), row, 0)
        grid.addLayout(sys_row, row, 1)
        row += 1

        mic_row = QHBoxLayout()
        mic_row.setSpacing(6)
        self.mic_switch = ToggleSwitch(False)
        self.mic_switch.setToolTip("麦克风音源开关：采集麦克风输入（自己/现场说话）。运行中切换立即生效。")
        mic_row.addWidget(self.mic_switch)
        self.mic_combo = QComboBox()
        self.mic_combo.setToolTip("选择麦克风输入设备（默认跟随系统当前输入）")
        self.mic_combo.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        mic_row.addWidget(self.mic_combo, 1)
        grid.addWidget(QLabel("麦克风音源"), row, 0)
        grid.addLayout(mic_row, row, 1)
        row += 1

        grid.addWidget(QLabel("语音识别模型"), row, 0)
        self.model_combo = QComboBox()
        for name in config.WHISPER_MODELS:
            self.model_combo.addItem(name, name)
        grid.addWidget(self.model_combo, row, 1)
        row += 1

        grid.addWidget(QLabel("运行设备"), row, 0)
        self.device_combo = QComboBox()
        self.device_combo.addItem("自动（优先 GPU）", "auto")
        self.device_combo.addItem("CPU", "cpu")
        grid.addWidget(self.device_combo, row, 1)
        row += 1

        grid.addWidget(QLabel("断句静音 (ms)"), row, 0)
        self.silence_ctrl = SliderSpin(300, 2000, 50, " ms")
        self.silence_ctrl.setToolTip(
            "VAD 静音容忍：连续静音超过这个时长就判为「句子结束」。\n"
            "调小出句更快，调大更不容易把一句话切断。"
        )
        self.silence_slider = self.silence_ctrl
        grid.addWidget(self.silence_ctrl, row, 1)
        row += 1

        grid.addWidget(QLabel("句子合并窗口 (ms)"), row, 0)
        self.merge_ctrl = SliderSpin(0, 3000, 100, " ms")
        self.merge_ctrl.setToolTip(
            "说话中换气/逗号处的短暂停顿，只要不超过这个窗口就并成同一句；\n"
            "0 = 不合并（停顿达到「断句静音」即断句）。\n"
            "一句话总被切成几段时，把它调大（例如 1000–1500ms）。"
        )
        self.merge_slider = self.merge_ctrl
        grid.addWidget(self.merge_ctrl, row, 1)
        row += 1

        grid.addWidget(QLabel("半句刷新 (ms)"), row, 0)
        self.partial_ctrl = SliderSpin(300, 3000, 100, " ms")
        self.partial_ctrl.setToolTip(
            "说话过程中「正在说的半句」重新识别并刷新的间隔；\n"
            "调小预览更新更勤但更吃 CPU/GPU，调大更省资源但半句刷新更慢。\n"
            "不影响句子结束后的最终结果（由「断句静音」决定）。"
        )
        self.partial_slider = self.partial_ctrl
        grid.addWidget(self.partial_ctrl, row, 1)
        row += 1

        lay.addLayout(grid)
        self._reload_devices()
        self._on_source_changed()
        return card

    def _build_lang_card(self) -> QFrame:
        card, lay = self._card("语言")
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.setColumnMinimumWidth(0, 132)
        grid.setColumnStretch(1, 1)

        grid.addWidget(QLabel("源语言"), 0, 0)
        self.src_combo = QComboBox()
        for name in config.SOURCE_LANGUAGES:
            self.src_combo.addItem(name)
        grid.addWidget(self.src_combo, 0, 1)

        grid.addWidget(QLabel("翻译为"), 1, 0)
        self.tgt_combo = QComboBox()
        for name in config.TARGET_LANGUAGES:
            self.tgt_combo.addItem(name)
        grid.addWidget(self.tgt_combo, 1, 1)

        grid.addWidget(QLabel("翻译引擎"), 2, 0)
        self.engine_combo = QComboBox()
        for key, label in config.TRANSLATION_ENGINES.items():
            self.engine_combo.addItem(label, key)
        self.engine_combo.setToolTip(
            "翻译后端：NLLB-200 支持多语种；OPUS-MT 仅中英互译（模型小、CPU 更快）"
        )
        grid.addWidget(self.engine_combo, 2, 1)
        lay.addLayout(grid)
        return card

    def _build_overlay_card(self) -> QFrame:
        title_extra = QWidget()
        tr = QHBoxLayout(title_extra)
        tr.setContentsMargins(0, 0, 0, 0)
        tr.setSpacing(6)
        self._overlay_switch_label = QLabel("显示字幕条")
        self._overlay_switch_label.setStyleSheet("color: #8FA5AF; font-size: 12px;")
        self.overlay_switch = ToggleSwitch(False)
        self.overlay_switch.setToolTip("显示/隐藏桌面悬浮字幕条")
        self.overlay_switch.toggled.connect(self._on_toggle_overlay)
        tr.addWidget(self._overlay_switch_label)
        tr.addWidget(self.overlay_switch)
        card, lay = self._card("悬浮字幕条", title_extra=title_extra)
        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)

        grid.addWidget(QLabel("字号"), 0, 0)
        self.font_ctrl = SliderSpin(14, 72, 1, " px")
        self.font_ctrl.setToolTip("悬浮字幕条字号（解锁后滚轮也能调）")
        self.font_slider = self.font_ctrl
        grid.addWidget(self.font_ctrl, 0, 1)

        grid.addWidget(QLabel("背景不透明度"), 1, 0)
        self.opacity_ctrl = SliderSpin(0, 100, 1, " %")
        self.opacity_ctrl.setToolTip("字幕条背景（底色面板）的不透明度；调到 0 为纯透明背景（只显示文字）")
        self.opacity_slider = self.opacity_ctrl
        grid.addWidget(self.opacity_ctrl, 1, 1)

        grid.addWidget(QLabel("文字不透明度"), 2, 0)
        self.text_opacity_ctrl = SliderSpin(20, 100, 1, " %")
        self.text_opacity_ctrl.setToolTip("原文与译文文字的不透明度；默认 100%（清晰可读），可单独调淡文字")
        self.text_opacity_slider = self.text_opacity_ctrl
        grid.addWidget(self.text_opacity_ctrl, 2, 1)

        grid.addWidget(QLabel("原文颜色"), 3, 0)
        src_row = QHBoxLayout()
        src_row.setSpacing(6)
        self._src_color_btns: dict[str, QPushButton] = {}
        for name, hex_color in OVERLAY_TEXT_COLORS:
            self._src_color_btns[hex_color] = self._make_color_btn(
                name, hex_color, self._on_src_color_picked, src_row)
        src_row.addStretch(1)
        grid.addLayout(src_row, 3, 1)

        grid.addWidget(QLabel("译文颜色"), 4, 0)
        tr_row = QHBoxLayout()
        tr_row.setSpacing(6)
        self._color_btns: dict[str, QPushButton] = {}
        for name, hex_color in OVERLAY_TEXT_COLORS:
            self._color_btns[hex_color] = self._make_color_btn(
                name, hex_color, self._on_tr_color_picked, tr_row)
        tr_row.addStretch(1)
        grid.addLayout(tr_row, 4, 1)
        lay.addLayout(grid)

        self.lock_overlay_cb = QCheckBox("锁定字幕条 ")
        self.lock_overlay_cb.setToolTip("锁定后字幕条鼠标点击穿透，不会挡住下面的窗口；取消勾选可拖动字幕条位置，并在字幕条顶部显示字号/颜色/锁定操作栏。")
        self.show_source_cb = QCheckBox("字幕条显示原文")
        lay.addWidget(self.lock_overlay_cb)
        lay.addWidget(self.show_source_cb)
        return card

    def _make_color_btn(self, name: str, hex_color: str, slot, row: QHBoxLayout) -> QPushButton:
        size = 20
        btn = QPushButton()
        btn.setCheckable(True)
        btn.setFixedSize(size, size)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setToolTip(name)
        btn.setStyleSheet(
            f"QPushButton {{ background: {hex_color}; border: 2px solid #1F3543; border-radius: {size // 2}px; padding: 0; min-width: 0; }}"
            f"QPushButton:hover {{ border-color: #E6E2D6; }}"
            f"QPushButton:checked {{ border: 3px solid #3FB6A8; }}"
        )
        btn.clicked.connect(lambda _=False, c=hex_color: slot(c))
        row.addWidget(btn)
        return btn

    def _build_preview_card(self) -> QFrame:
        card, lay = self._card("实时字幕")
        self.preview_source = QLabel("")
        self.preview_source.setObjectName("previewSource")
        self.preview_source.setWordWrap(True)
        self.preview_translation = QLabel("点击「开始」后，字幕会显示在这里")
        self.preview_translation.setObjectName("previewTranslation")
        self.preview_translation.setWordWrap(True)
        self.preview_translation.setMinimumHeight(72)
        self.preview_partial = QLabel("")
        self.preview_partial.setObjectName("previewPartial")
        self.preview_partial.setWordWrap(True)
        self.preview_partial.setStyleSheet("color: #3FB6A8; font-style: italic; font-size: 15px; font-weight: 700;")
        # 当前句的翻译候选（与原文 partial 分开一行，不阻塞原文显示）
        self.preview_partial_tr = QLabel("")
        self.preview_partial_tr.setObjectName("previewPartialTr")
        self.preview_partial_tr.setWordWrap(True)
        self.preview_partial_tr.setStyleSheet("color: #8FE3D6; font-style: italic; font-size: 15px; font-weight: 700;")
        lay.addWidget(self.preview_source)
        lay.addWidget(self.preview_translation)
        lay.addWidget(self.preview_partial)
        lay.addWidget(self.preview_partial_tr)
        self.preview_source.setStyleSheet("color: #8FA5AF; font-size: 14px;")
        self.preview_translation.setStyleSheet("color: #F2EFE6; font-size: 18px; font-weight: 600;")
        return card

    def _build_log_card(self) -> QFrame:
        card, lay = self._card("运行日志")
        self.log_view = QTextBrowser()
        self.log_view.setObjectName("logView")
        self.log_view.setOpenExternalLinks(False)
        self.log_view.setReadOnly(True)
        self.log_view.document().setMaximumBlockCount(500)
        self.log_view.setFixedHeight(72)
        self.log_view.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.log_view.setStyleSheet(
            "QTextBrowser#logView { background: #0D161C; border: 1px solid #1F3543; border-radius: 8px;"
            " color: #9FB3BD; font-family: Consolas, 'Microsoft YaHei UI', monospace; font-size: 11px; padding: 4px 6px; }"
        )
        lay.addWidget(self.log_view, 1)
        # ---- 模型下载进度区（默认隐藏；首次下载模型时显示模型名/网址/进度条）----
        self.download_box = QWidget()
        self.download_box.setObjectName("downloadBox")
        dl = QVBoxLayout(self.download_box)
        dl.setContentsMargins(0, 6, 0, 0)
        dl.setSpacing(3)
        self.download_title = QLabel("")
        self.download_title.setObjectName("downloadTitle")
        self.download_title.setWordWrap(True)
        self.download_title.setTextFormat(Qt.RichText)
        self.download_title.setOpenExternalLinks(True)
        self.download_title.setTextInteractionFlags(Qt.TextBrowserInteraction)
        self.download_title.setStyleSheet("color: #C9D4D9; font-size: 11px;")
        # 进度条 + 右侧「✕」中断按钮（同一行）
        bar_row = QHBoxLayout()
        bar_row.setContentsMargins(0, 0, 0, 0)
        bar_row.setSpacing(6)
        self.download_bar = QProgressBar()
        self.download_bar.setRange(0, 1000)
        self.download_bar.setValue(0)
        self.download_bar.setTextVisible(False)
        self.download_bar.setFixedHeight(8)
        self.download_bar.setStyleSheet(
            "QProgressBar { background: #0D161C; border: 1px solid #1F3543; border-radius: 4px; }"
            "QProgressBar::chunk { background: #3FB6A8; border-radius: 3px; }"
        )
        bar_row.addWidget(self.download_bar, 1)
        self.download_cancel_btn = QPushButton("✕")
        self.download_cancel_btn.setObjectName("ghost")
        self.download_cancel_btn.setToolTip("中断模型下载")
        self.download_cancel_btn.setFixedSize(22, 22)
        self.download_cancel_btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; color: #8FA5AF; font-size: 13px; padding: 0; }"
            "QPushButton:hover { color: #E4756A; }"
            "QPushButton:disabled { color: #3A4C56; }"
        )
        self.download_cancel_btn.clicked.connect(self._on_cancel_download)
        bar_row.addWidget(self.download_cancel_btn)
        self.download_detail = QLabel("")
        self.download_detail.setStyleSheet("color: #7F94A0; font-size: 11px;")
        dl.addWidget(self.download_title)
        dl.addLayout(bar_row)
        dl.addWidget(self.download_detail)
        self.download_box.setVisible(False)
        lay.addWidget(self.download_box)
        return card

    # ------------------------------------------------------------ download progress
    @staticmethod
    def _fmt_bytes(n: float) -> str:
        n = float(n or 0)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if n < 1024 or unit == "TB":
                return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
            n /= 1024.0
        return f"{n:.1f} TB"

    def _on_download_progress(self, info: dict) -> None:
        """模型下载进度：更新下载进度条 + 日志（开始/完成各一条，节流输出百分比）。"""
        if not hasattr(self, "download_box"):
            return
        try:
            model = str(info.get("model", ""))
            url = str(info.get("url", ""))
            mirror = str(info.get("mirror", "") or "")
            done = int(info.get("done", 0) or 0)
            total = int(info.get("total", 0) or 0)
            files_done = int(info.get("files_done", 0) or 0)
            files_total = int(info.get("files_total", 0) or 0)
            fname = str(info.get("file", "") or "")
            finished = bool(info.get("finished", False))
            cancelled = bool(info.get("cancelled", False))
        except Exception:
            return

        if cancelled:
            self.download_title.setText("已中断模型下载")
            self.download_detail.setText("")
            self.download_bar.setRange(0, 1000)
            self.download_bar.setValue(0)
            self.download_cancel_btn.setEnabled(False)
            self._dl_generation = getattr(self, "_dl_generation", 0) + 1
            gen = self._dl_generation
            self._log(f"已中断模型 {model} 下载", "warn")
            self._last_dl_bucket = None
            QTimer.singleShot(2500, lambda g=gen: self._hide_download_box(g))
            return

        self.download_cancel_btn.setEnabled(True)

        if finished:
            self.download_bar.setValue(1000)
            self.download_detail.setText("下载完成")
            self._log(f"模型 {model} 下载完成", "ok")
            self._dl_generation = getattr(self, "_dl_generation", 0) + 1
            gen = self._dl_generation
            QTimer.singleShot(2500, lambda g=gen: self._hide_download_box(g))
            self._last_dl_bucket = None
            return

        # 有新的下载进度进来：作废之前排队的「完成后延迟隐藏」
        self._dl_generation = getattr(self, "_dl_generation", 0) + 1

        if total > 0:
            pct = max(0, min(100, int(done * 100 / total)))
            self.download_bar.setRange(0, 1000)
            self.download_bar.setValue(int(pct * 10))
            size_txt = f"{self._fmt_bytes(done)} / {self._fmt_bytes(total)}"
        else:
            pct = -1
            self.download_bar.setRange(0, 0)  # 未知总量：忙碌动画
            size_txt = self._fmt_bytes(done)
        file_txt = f" · {fname}" if fname else ""
        files_txt = f" · 文件 {files_done}/{files_total}" if files_total > 0 else ""
        mirror_txt = f"（镜像 {mirror}）" if mirror else ""
        self.download_title.setText(
            f"正在下载模型 <b>{model}</b>{mirror_txt} — <a href=\"{url}\" style=\"color:#3FB6A8\">{url}</a>"
        )
        if pct >= 0:
            self.download_detail.setText(f"{size_txt}{file_txt}{files_txt}（{pct}%）")
        else:
            self.download_detail.setText(f"{size_txt}{file_txt}{files_txt}")
        self.download_box.setVisible(True)

        # 日志节流：只在每 10% 变化（或首次）时写一条，避免刷屏
        bucket = (pct // 10) if pct >= 0 else None
        state = (model, bucket, files_done, mirror)
        if state != getattr(self, "_last_dl_bucket", None):
            self._last_dl_bucket = state
            via = f"（镜像 {mirror}）" if mirror else ""
            if pct >= 0:
                self._log(f"正在下载模型 {model}{via}（{pct}%，{size_txt}）", "info")
            else:
                self._log(f"正在下载模型 {model}{via}（{size_txt}）", "info")

    def _on_cancel_download(self) -> None:
        """点击下载进度条右侧的 ✕：中断当前模型下载。"""
        try:
            ok = self.ctl.cancel_download()
        except Exception:
            ok = False
        if ok:
            self.download_cancel_btn.setEnabled(False)
            self.download_detail.setText("正在中断…")
            self._log("正在中断模型下载…", "info")
        else:
            self._log("当前没有进行中的模型下载", "info")

    def _hide_download_box(self, generation: int | None = None) -> None:
        """下载完成后延迟隐藏进度区；若期间又开始了新的下载（generation 变了）则不隐藏。"""
        if not hasattr(self, "download_box"):
            return
        if generation is not None and generation != getattr(self, "_dl_generation", 0):
            return
        self.download_box.setVisible(False)

    def _log(self, text: str, level: str = "info") -> None:
        """向界面左下角的运行日志输出一条（自动带时间）。"""
        if not hasattr(self, "log_view"):
            return
        stamp = time.strftime("%H:%M:%S")
        prefix = {"error": "错误", "warn": "警告", "ok": "完成"}.get(level, "信息")
        color = {"error": "#E4756A", "warn": "#E0B05C", "ok": "#3FB6A8"}.get(level, "#9FB3BD")
        try:
            self.log_view.append(
                f'<span style="color:#5D7480">[{stamp}]</span> '
                f'<span style="color:{color}">[{prefix}] {text}</span>'
            )
            sb = self.log_view.verticalScrollBar()
            sb.setValue(sb.maximum())
        except Exception:
            pass

    def _build_history_card(self) -> QFrame:
        card, lay = self._card("字幕记录")
        self.history_list = QListWidget()
        self.history_list.setAlternatingRowColors(False)
        lay.addWidget(self.history_list, 1)

        row = QHBoxLayout()
        self.count_label = QLabel("0 条")
        self.count_label.setObjectName("subtitle")
        row.addWidget(self.count_label)
        row.addStretch(1)
        self.record_btn = QPushButton("开始录音")
        self.record_btn.setToolTip(
            "开始/结束录音：录音按来源保存为 16k 单声道 WAV 到程序目录 record/ 下（带当前时间戳的目录），"
            "结束时把本段录音对应的字幕副本（时间偏移对齐开始录音）一并保存。"
        )
        self.record_btn.clicked.connect(self._on_toggle_recording)
        row.addWidget(self.record_btn)
        self.mix_btn = QPushButton("混音…")
        self.mix_btn.setToolTip("把某次录音中按来源分开的 WAV（system/mic）合并成一个单声道混音文件")
        self.mix_btn.clicked.connect(self._on_mix_recordings)
        row.addWidget(self.mix_btn)
        self.open_record_btn = QPushButton("录音目录")
        self.open_record_btn.setObjectName("ghost")
        self.open_record_btn.setToolTip("打开录音保存目录（程序目录 record/）")
        self.open_record_btn.clicked.connect(self._on_open_record_dir)
        row.addWidget(self.open_record_btn)
        self.export_btn = QPushButton("导出字幕")
        self.export_btn.setEnabled(False)
        self.export_btn.clicked.connect(self._on_export)
        row.addWidget(self.export_btn)
        clear_btn = QPushButton("清空当前记录")
        clear_btn.setObjectName("ghost")
        clear_btn.clicked.connect(self._on_clear_history)
        row.addWidget(clear_btn)
        lay.addLayout(row)
        return card

    def _build_tray(self) -> None:
        self.tray = QSystemTrayIcon(_app_icon(), self)
        self.tray.setToolTip("LocalLiveSub · 本地 AI 实时字幕")
        menu = QMenu()
        act_show = menu.addAction("显示控制面板")
        act_show.triggered.connect(self._show_window)
        self._tray_act_overlay = menu.addAction("显示/隐藏字幕条")
        self._tray_act_overlay.triggered.connect(self._toggle_overlay_from_tray)
        self._tray_act_translate = menu.addAction("实时翻译")
        self._tray_act_translate.triggered.connect(self._toggle_translate_action)
        menu.addSeparator()
        self._tray_act_start = menu.addAction("开始 / 停止")
        self._tray_act_start.triggered.connect(self._on_start_stop)
        self._tray_act_record = menu.addAction("开始录音 / 结束录音")
        self._tray_act_record.triggered.connect(self._on_toggle_recording)
        menu.addSeparator()
        self._tray_act_hotkeys = menu.addAction("快捷键设置")
        self._tray_act_hotkeys.triggered.connect(self._on_hotkey_settings)
        menu.addSeparator()
        act_quit = menu.addAction("退出")
        act_quit.triggered.connect(self._quit)
        self._tray_menu = menu
        # 托盘右键菜单跟随主面板深色样式（否则 Windows 默认浅色菜单上文字发灰）
        menu.setStyleSheet(PANEL_QSS + """
            QMenu { background: #14212B; color: #E6E2D6; border: 1px solid #2A4A5A; padding: 4px; }
            QMenu::item { padding: 6px 24px 6px 14px; border-radius: 5px; }
            QMenu::item:selected { background: #1C3B47; color: #F2EFE6; }
            QMenu::separator { height: 1px; background: #1F3543; margin: 4px 8px; }
            QMenu::item:disabled { color: #566A74; }
        """)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._on_tray_activated)
        self.tray.show()
        self._refresh_tray_menu()

    def _refresh_tray_menu(self) -> None:
        """刷新托盘菜单里各条目显示的快捷键组合（未设置则不显示）。

        用 QAction.setShortcut + setShortcutVisibleInContextMenu(True) 让 Qt 在
        菜单右侧按平台习惯绘制快捷键列（如 `Ctrl+Alt+S`），而不是拼进标题文本。
        """
        if not hasattr(self, "_tray_menu"):
            return
        values = self._hotkey_values()
        pairs = [
            ("_tray_act_start", "toggle_run"),
            ("_tray_act_record", "toggle_record"),
            ("_tray_act_translate", "toggle_translate"),
            ("_tray_act_overlay", "toggle_overlay"),
        ]
        for attr, action_id in pairs:
            act = getattr(self, attr, None)
            if act is None:
                continue
            seq = values.get(action_id, "")
            act.setShortcut(QKeySequence(seq) if seq else QKeySequence())
            act.setShortcutVisibleInContextMenu(True)

    # ------------------------------------------------------------ signals
    def _wire_signals(self) -> None:
        self.ctl.partial.connect(self._on_partial)
        self.ctl.asr_final.connect(self._on_asr_final)
        self.ctl.final.connect(self._on_final)
        # 顶部状态只反映「开始/停止」生命周期；管线状态/进度/错误写到左下角日志
        self.ctl.status.connect(self._on_pipeline_status)
        self.ctl.progress.connect(self._on_progress)
        self.ctl.download_progress.connect(self._on_download_progress)
        self.ctl.error.connect(self._on_error)
        self.ctl.started.connect(self._on_started)
        self.ctl.stopped.connect(self._on_stopped)
        self.ctl.session_changed.connect(self._on_session)

        self.start_btn.clicked.connect(self._on_start_stop)
        self.ctl.warning.connect(self._on_warning)
        self.system_switch.toggled.connect(self._on_audio_switch_toggled)
        self.mic_switch.toggled.connect(self._on_audio_switch_toggled)
        self.system_combo.currentIndexChanged.connect(self._save_ui_settings)
        self.mic_combo.currentIndexChanged.connect(self._save_ui_settings)
        self.model_combo.currentIndexChanged.connect(self._save_ui_settings)
        self.device_combo.currentIndexChanged.connect(self._save_ui_settings)
        self.src_combo.currentIndexChanged.connect(self._save_ui_settings)
        self.tgt_combo.currentIndexChanged.connect(self._save_ui_settings)
        self.engine_combo.currentIndexChanged.connect(self._save_ui_settings)
        self.silence_ctrl.valueChanged.connect(self._save_ui_settings)
        self.merge_ctrl.valueChanged.connect(self._save_ui_settings)
        self.partial_ctrl.valueChanged.connect(self._save_ui_settings)
        self.font_ctrl.valueChanged.connect(self._save_ui_settings)
        self.opacity_ctrl.valueChanged.connect(self._save_ui_settings)
        self.text_opacity_ctrl.valueChanged.connect(self._save_ui_settings)
        self.lock_overlay_cb.toggled.connect(self._on_lock_overlay_toggled)
        self.show_source_cb.toggled.connect(self._save_ui_settings)
        self.translate_cb.toggled.connect(self._on_translate_cb_toggled)

    # ------------------------------------------------------------ settings
    def _apply_settings_to_ui(self) -> None:
        s = self.ctl.settings
        widgets = [self.system_switch, self.mic_switch, self.system_combo, self.mic_combo, self.model_combo, self.device_combo,
                   self.src_combo, self.tgt_combo, self.engine_combo, self.silence_ctrl, self.merge_ctrl, self.partial_ctrl,
                   self.font_ctrl, self.opacity_ctrl, self.text_opacity_ctrl, self.lock_overlay_cb, self.show_source_cb,
                   self.asr_cb, self.translate_cb]
        for w in widgets:
            w.blockSignals(True)
        try:
            kind = str(s.get("audio_source", "system"))
            sys_on = bool(s.get("audio_system_enabled", kind in ("system", "both")))
            mic_on = bool(s.get("audio_mic_enabled", kind in ("mic", "both")))
            self.system_switch.setChecked(sys_on)
            self.mic_switch.setChecked(mic_on)
            self._select_combo_data(self.system_combo, s.get("system_device"))
            self._select_combo_data(self.mic_combo, s.get("mic_device"))
            idx = self.model_combo.findData(s.get("whisper_model"))
            self.model_combo.setCurrentIndex(max(0, idx))
            idx = self.device_combo.findData(s.get("device", "auto"))
            self.device_combo.setCurrentIndex(max(0, idx))
            idx = self.src_combo.findText(s.get("source_lang", "自动检测"))
            self.src_combo.setCurrentIndex(max(0, idx))
            idx = self.tgt_combo.findText(s.get("target_lang", "中文（简体）"))
            self.tgt_combo.setCurrentIndex(max(0, idx))
            idx = self.engine_combo.findData(str(s.get("translation_engine", "nllb") or "nllb").lower())
            self.engine_combo.setCurrentIndex(max(0, idx))
            self.silence_ctrl.setValue(int(s.get("vad_silence_ms", 600)))
            self.merge_ctrl.setValue(int(s.get("merge_gap_ms", 0)))
            self.partial_ctrl.setValue(int(s.get("partial_interval_ms", 900)))
            self.font_ctrl.setValue(int(s.get("overlay_font_size", 26)))
            self.opacity_ctrl.setValue(int(float(s.get("overlay_opacity", 0.72)) * 100))
            self.text_opacity_ctrl.setValue(int(float(s.get("overlay_text_opacity", 1.0)) * 100))
            self._sync_color_buttons(self._src_color_btns, str(s.get("overlay_source_color", "#A9BAC4")), "#A9BAC4")
            self._sync_color_buttons(self._color_btns, str(s.get("overlay_text_color", "#FFFFFF")), "#FFFFFF")
            self.lock_overlay_cb.setChecked(bool(s.get("overlay_locked", True)))
            self.show_source_cb.setChecked(bool(s.get("overlay_show_source", True)))
            self.asr_cb.setChecked(True)
            self.asr_cb.setEnabled(False)
            self.translate_cb.setChecked(bool(s.get("translation_enabled", True)))
        finally:
            for w in widgets:
                w.blockSignals(False)
        self._on_source_changed()
        self._on_translate_cb_toggled(self.translate_cb.isChecked())

    def _collect_ui_settings(self) -> dict:
        return {
            "audio_system_enabled": self.system_switch.isChecked(),
            "audio_mic_enabled": self.mic_switch.isChecked(),
            "audio_source": self._audio_kind_from_ui(),
            "system_device": self.system_combo.currentData(),
            "mic_device": self.mic_combo.currentData(),
            "whisper_model": self.model_combo.currentData(),
            "device": self.device_combo.currentData(),
            "source_lang": self.src_combo.currentText(),
            "target_lang": self.tgt_combo.currentText(),
            "translation_engine": self.engine_combo.currentData() or "nllb",
            "vad_silence_ms": self.silence_ctrl.value(),
            "merge_gap_ms": self.merge_ctrl.value(),
            "partial_interval_ms": self.partial_ctrl.value(),
            "overlay_font_size": self.font_ctrl.value(),
            "overlay_opacity": self.opacity_ctrl.value() / 100.0,
            "overlay_text_opacity": self.text_opacity_ctrl.value() / 100.0,
            "overlay_source_color": self._selected_color(self._src_color_btns, "#A9BAC4"),
            "overlay_text_color": self._selected_color(self._color_btns, "#FFFFFF"),
            "overlay_width_ratio": float(self.ctl.settings.get("overlay_width_ratio", 0.86)),
            "overlay_show_source": self.show_source_cb.isChecked(),
            "overlay_locked": bool(self.ctl.settings.get("overlay_locked", True)),
            "overlay_pos_x": self.ctl.settings.get("overlay_pos_x"),
            "overlay_pos_y": self.ctl.settings.get("overlay_pos_y"),
            "translation_enabled": self.translate_cb.isChecked(),
        }

    def _save_ui_settings(self) -> None:
        updates = self._collect_ui_settings()
        self.ctl.update_settings(**updates)
        self.overlay.apply_settings(dict(self.ctl.settings))

    @staticmethod
    def _selected_color(btns: dict[str, QPushButton], default: str) -> str:
        for hex_color, btn in btns.items():
            if btn.isChecked():
                return hex_color
        return default

    @staticmethod
    def _sync_color_buttons(btns: dict[str, QPushButton], color: str, default: str) -> None:
        """同步颜色按钮的选中态（没有匹配预设时选中默认色）。"""
        target = QColor(color)
        hex_color = target.name().upper() if target.isValid() else default.upper()
        # 非预设颜色（如默认原文灰 #A9BAC4）不选中任何圆点，避免误以为已是某个预设色
        for h, btn in btns.items():
            btn.blockSignals(True)
            btn.setChecked(h.upper() == hex_color)
            btn.blockSignals(False)

    def _on_lock_overlay_toggled(self, checked: bool) -> None:
        # 勾选=锁定（点击穿透）；取消勾选=解锁（可拖动、显示顶部操作栏）
        self.ctl.update_settings(overlay_locked=bool(checked))
        self.overlay.apply_settings(dict(self.ctl.settings))
        if not checked:
            self.overlay.show()

    def _on_src_color_picked(self, hex_color: str) -> None:
        self._sync_color_buttons(self._src_color_btns, hex_color, "#A9BAC4")
        self._save_ui_settings()

    def _on_tr_color_picked(self, hex_color: str) -> None:
        self._sync_color_buttons(self._color_btns, hex_color, "#FFFFFF")
        self._save_ui_settings()

    def _on_overlay_settings_changed(self, changes: dict) -> None:
        """字幕条顶部操作栏改设置时的回调：同步到控件与持久化设置。"""
        self._apply_settings_to_ui()
        self._save_ui_settings()

    def _select_combo_data(self, combo: QComboBox, value) -> None:
        """按设备 key 选中下拉项；保存的设备当前不可用（不在列表里）时回到第 0 项（系统默认设备），
        不把不可用设备列出来。"""
        idx = combo.findData(value)
        if idx < 0:
            idx = 0
        combo.setCurrentIndex(idx)

    def _audio_kind_from_ui(self) -> str:
        s = self.system_switch.isChecked()
        m = self.mic_switch.isChecked()
        if s and m:
            return "both"
        if s:
            return "system"
        if m:
            return "mic"
        return "none"

    def _reload_devices(self) -> None:
        """实时枚举系统音频设备：系统音源只列输出（loopback）设备，麦克风音源只列输入设备。"""
        cur_sys = self.system_combo.currentData()
        cur_mic = self.mic_combo.currentData()
        self.system_combo.blockSignals(True)
        self.system_combo.clear()
        self.system_combo.addItem("系统默认输出（跟随系统）", None)
        for name in list_output_devices():
            self.system_combo.addItem(name, name)
        self.system_combo.blockSignals(False)
        self.mic_combo.blockSignals(True)
        self.mic_combo.clear()
        self.mic_combo.addItem("系统默认输入（跟随系统）", None)
        for dev in list_microphone_devices():
            label = dev["name"]
            if dev.get("hostapi") and "WASAPI" not in str(dev.get("hostapi")).upper():
                label = f"{label}（{dev['hostapi']}）"
            self.mic_combo.addItem(label, dev["key"])
        self.mic_combo.blockSignals(False)
        self._select_combo_data(self.system_combo, cur_sys)
        self._select_combo_data(self.mic_combo, cur_mic)

    def _on_refresh_devices(self) -> None:
        self._reload_devices()
        self._log("已重新枚举音频设备", "info")

    def _on_audio_switch_toggled(self, _checked: bool) -> None:
        self._on_source_changed()
        self._save_ui_settings()

    def _on_source_changed(self) -> None:
        sys_on = self.system_switch.isChecked()
        mic_on = self.mic_switch.isChecked()
        self.system_combo.setEnabled(sys_on)
        self.mic_combo.setEnabled(mic_on)
        self.system_switch.setToolTip(
            "系统音源开关：采集电脑正在播放的声音（如视频/会议/网课）。运行中切换立即生效。"
        )
        self.mic_switch.setToolTip(
            "麦克风音源开关：采集麦克风输入（自己/现场说话）。运行中切换立即生效。"
        )

    def _apply_run_lock(self, running: bool) -> None:
        """运行中锁定「下次启动才生效」的设置项（识别模型/运行设备）；音频开关/设备可热切换。"""
        for w in (self.model_combo, self.device_combo, self.engine_combo):
            w.setEnabled(not running)
            w.setToolTip(
                "运行中无法修改，停止后可调整（重启后生效）" if running else ""
            )
        if hasattr(self, "translate_cb"):
            self.engine_combo.setEnabled(bool(self.translate_cb.isChecked()) and not running)
        if not running:
            self.engine_combo.setToolTip("翻译后端：NLLB-200 支持多语种；OPUS-MT 仅中英互译（模型小、CPU 更快）")
        self.system_switch.setEnabled(True)
        self.mic_switch.setEnabled(True)
        self.system_combo.setToolTip("运行中切换立即生效（只替换采集源，不重启识别）")
        self.mic_combo.setToolTip("运行中切换立即生效（只替换采集源，不重启识别）")
        self._on_source_changed()

    def _on_translate_cb_toggled(self, checked: bool) -> None:
        if hasattr(self, "tgt_combo"):
            self.tgt_combo.setEnabled(bool(checked))
        if hasattr(self, "engine_combo"):
            self.engine_combo.setEnabled(bool(checked) and not self.ctl.running)
        self._save_ui_settings()

    # ------------------------------------------------------------ about
    def _on_version_clicked(self, event) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            self._show_about()
            event.accept()

    def _show_about(self) -> None:
        dlg = AboutDialog(self)
        dlg.exec()

    # ------------------------------------------------------------ hotkeys
    def _init_hotkeys(self) -> None:
        """创建全局快捷键管理器、绑定动作回调，并按设置注册已有热键。"""
        self.hotkeys = HotkeyManager(self)
        self.hotkeys.add_callback("toggle_run", self._on_start_stop)
        self.hotkeys.add_callback("toggle_record", self._on_toggle_recording)
        self.hotkeys.add_callback("toggle_overlay", self._toggle_overlay_hotkey)
        self.hotkeys.add_callback("toggle_translate", self._toggle_translate_hotkey)
        self._apply_hotkeys(log_ok=True)

    def _hotkey_values(self) -> dict[str, str]:
        """从设置读取 {action_id: 快捷键字符串}。"""
        return {
            action_id: normalize_hotkey(self.ctl.settings.get(setting_key, ""))
            for action_id, setting_key, _ in ACTIONS
        }

    def _apply_hotkeys(self, *, log_ok: bool = False) -> dict[str, str]:
        """重新注册全部热键；返回失败项。"""
        mapping = self._hotkey_values()
        errors = self.hotkeys.apply(mapping)
        self._refresh_tray_menu()
        names = {aid: name for aid, _, name in ACTIONS}
        for aid, err in errors.items():
            self._log(f"快捷键「{names.get(aid, aid)}」注册失败：{err}", "warn")
        if log_ok:
            active = self.hotkeys.active()
            if active:
                parts = [f"{names[aid]} = {seq}" for aid, seq in active.items()]
                self._log("已注册快捷键：" + "；".join(parts), "ok")
            elif not errors:
                self._log("未设置快捷键（可在「快捷键设置」中配置）", "info")
        return errors

    def _on_hotkey_settings(self) -> None:
        dlg = HotkeyDialog(self._hotkey_values(), self)
        if dlg.exec() != QDialog.Accepted:
            return
        self._save_hotkeys(dlg.values())

    def _save_hotkeys(self, values: dict[str, str]) -> None:
        updates = {
            setting_key: normalize_hotkey(values.get(action_id, ""))
            for action_id, setting_key, _ in ACTIONS
        }
        self.ctl.update_settings(**updates)
        errors = self._apply_hotkeys(log_ok=False)
        names = {aid: name for aid, _, name in ACTIONS}
        if errors:
            active = self.hotkeys.active()
            parts = [f"{names[aid]} = {seq}" for aid, seq in active.items()]
            summary = "；".join(parts) if parts else "无"
            failed = "；".join(f"{names.get(aid, aid)}（{err}）" for aid, err in errors.items())
            QMessageBox.warning(
                self, "快捷键设置",
                f"部分快捷键未能生效：\n{failed}\n\n当前生效：{summary}",
            )
        else:
            active = self.hotkeys.active()
            if active:
                parts = [f"{names[aid]} = {seq}" for aid, seq in active.items()]
                self._log("快捷键已更新：" + "；".join(parts), "ok")
            else:
                self._log("快捷键已清空", "info")

    def _toggle_overlay_hotkey(self) -> None:
        """快捷键：显示/隐藏字幕条。"""
        self._toggle_overlay_from_tray()
        state = "已显示" if bool(self.ctl.settings.get("overlay_visible", False)) else "已隐藏"
        self._log(f"快捷键切换字幕条：{state}", "info")

    def _toggle_translate_hotkey(self) -> None:
        """快捷键：实时翻译开关（切换复选框，触发保存与运行中即时生效）。"""
        self.translate_cb.setChecked(not self.translate_cb.isChecked())
        state = "已开启" if self.translate_cb.isChecked() else "已关闭"
        self._log(f"快捷键切换实时翻译：{state}", "info")

    def _toggle_translate_action(self) -> None:
        """托盘菜单：实时翻译开关。"""
        self._toggle_translate_hotkey()

    # ------------------------------------------------------------ actions
    def _on_start_stop(self) -> None:
        if self.ctl.running:
            self.start_btn.setEnabled(False)
            self._set_status("正在停止…", "idle")
            QTimer.singleShot(0, self._do_stop)
        else:
            self._save_ui_settings()
            self._set_status("正在启动…", "idle")
            self.start_btn.setEnabled(False)
            QTimer.singleShot(0, self._do_start)

    def _do_start(self) -> None:
        if not (self.system_switch.isChecked() or self.mic_switch.isChecked()):
            self._log("请至少打开一个音频来源（系统音源 / 麦克风音源）后再开始", "warn")
            self._set_status("就绪", "idle")
            self.start_btn.setEnabled(True)
            self._apply_run_lock(False)
            QMessageBox.warning(self, "LocalLiveSub", "请至少打开一个音频来源（系统音源 / 麦克风音源）后再点击「开始」。")
            return
        self._apply_run_lock(True)
        self.history_list.clear()
        self._final_count = 0
        self.count_label.setText("0 条")
        self.preview_source.setText("")
        self.preview_translation.setText("")
        self.preview_partial.setText("")
        self.preview_partial_tr.setText("")
        self._partial_utt = None
        self._pending_tr.clear()
        self._pending_preview_tr.clear()
        self._preview_final_key = None
        self.ctl.start(store=self.store)

    def _do_stop(self) -> None:
        self.ctl.stop()

    def _on_started(self) -> None:
        self._pending_error_status = False
        self._log("已开始", "ok")
        self._apply_run_lock(True)
        self.start_btn.setEnabled(True)
        self.start_btn.setText("停止")
        self.start_btn.setProperty("running", True)
        self.start_btn.style().unpolish(self.start_btn)
        self.start_btn.style().polish(self.start_btn)
        self._set_status("正在运行", "running")
        self.export_btn.setEnabled(True)

    def _on_stopped(self) -> None:
        self._log("已停止", "info")
        if hasattr(self, "record_btn"):
            self.record_btn.setText("开始录音")
        self._apply_run_lock(False)
        self.start_btn.setEnabled(True)
        self.start_btn.setText("开始")
        self.start_btn.setProperty("running", False)
        self.start_btn.style().unpolish(self.start_btn)
        self.start_btn.style().polish(self.start_btn)
        if getattr(self, "_pending_error_status", False):
            self._pending_error_status = False
            self._set_status("启动失败（见日志）", "error")
        else:
            self._set_status("已停止", "idle")

    def _on_session(self, sid: int) -> None:
        self._session_id = sid

    def _on_pipeline_status(self, text: str) -> None:
        """管线状态（正在运行/已停止/变更提示等）→ 左下角日志；顶部状态由开始/停止按钮控制。"""
        self._log(text, "info")

    def _on_progress(self, text: str) -> None:
        self._log(text, "info")

    def _on_warning(self, text: str) -> None:
        """警告只写日志（不弹窗打断）。"""
        self._log(text, "warn")

    def _on_error(self, text: str) -> None:
        """错误：写日志 + 顶部状态标红 + 弹窗提示（窗口不可见时用托盘气泡，避免弹窗跑到后台）。"""
        self._log(text, "error")
        if not self.ctl.running:
            self._pending_error_status = True
            self._set_status("启动失败（见日志）", "error")
        else:
            self._set_status("出错（见日志）", "error")
        if self.isVisible():
            QMessageBox.warning(self, "LocalLiveSub", text)
        else:
            try:
                self.tray.showMessage("LocalLiveSub 出错", text, QSystemTrayIcon.Warning, 6000)
            except Exception:
                pass

    def _set_status(self, text: str, state: str) -> None:
        self.status_label.setText(text)
        self.status_label.setProperty("state", state)
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    # ------------------------------------------------------------ subtitles
    def _on_partial(self, seg: SubtitleSegment) -> None:
        """流式更新：原文即时显示；译文候选另起一行（不覆盖原文，也不等它）。"""
        utt = (seg.extra or {}).get("utt_id")
        new_utt = utt is not None and utt != self._partial_utt
        if new_utt:
            self._partial_utt = utt
            self.preview_partial_tr.setText("")
        if seg.translation:
            cur_src = self.preview_partial.text()
            cur_raw = cur_src[2:] if cur_src.startswith("▸ ") else cur_src
            if seg.text and (not cur_raw or (seg.text.startswith(cur_raw) and seg.text != cur_raw)):
                # 译文副本带原文快照：候选原文还停在更旧的版本时同步到较新版本，
                # 但不把已经显示的新候选原文回退成旧快照
                self.preview_partial.setText(f"▸ {seg.text}")
            self.preview_partial_tr.setText(f"▸ {seg.translation}")
        else:
            self.preview_partial.setText(f"▸ {seg.text}")
        self.overlay.push_partial(seg)

    @staticmethod
    def _seg_key(seg: SubtitleSegment):
        """历史条目的稳定 key：prefix final 用 audio_key，普通 final 用 seg_id。"""
        akey = (seg.extra or {}).get("audio_key")
        return akey if akey else (seg.seg_id or None)

    def _on_asr_final(self, seg: SubtitleSegment) -> None:
        """ASR 完成：原文先上屏，不等翻译。"""
        if (seg.extra or {}).get("prefix_final"):
            # 长句候选的完整句前缀：已确认的完整句也要在主预览/悬浮条上更新（否则用户
            # 看到切出来的句子没有上屏）；当前候选（剩余部分）继续流式更新，不清空。
            # 若当前候选里还带着已 final 的前缀，立即把前缀从候选显示里收掉。
            cur = self.preview_partial.text()
            raw = cur[2:] if cur.startswith("▸ ") else cur
            remain = strip_display_prefix(raw, seg.text)
            if remain != raw.strip():
                # 清掉旧候选译文（它包含已 final 的前缀），等剩余部分的新译文
                self.preview_partial_tr.setText("")
                if remain:
                    self.preview_partial.setText(f"▸ {remain}")
                else:
                    self.preview_partial.setText("")
                    self._partial_utt = None
            self._preview_final_key = self._seg_key(seg)
            self.preview_source.setText(seg.text)
            if self.ctl.settings.get("translation_enabled", True):
                key = self._preview_final_key
                pre = self._pending_preview_tr.pop(key, None) if key is not None else None
                self.preview_translation.setText(pre or "翻译中…")
            else:
                self.preview_translation.setText("")
            self.overlay.push_prefix_final(seg)
            self._append_history(seg)
            return
        self._preview_final_key = self._seg_key(seg)
        self.preview_source.setText(seg.text)
        if self.ctl.settings.get("translation_enabled", True):
            key = self._preview_final_key
            pre = self._pending_preview_tr.pop(key, None) if key is not None else None
            self.preview_translation.setText(pre or "翻译中…")
        else:
            self.preview_translation.setText("")
        self.preview_partial.setText("")
        self.preview_partial_tr.setText("")
        self._partial_utt = None
        self.overlay.push_final(seg)
        self._append_history(seg)

    def _on_final(self, seg: SubtitleSegment) -> None:
        """翻译完成：补齐当前预览与历史里对应的译文。"""
        key = self._seg_key(seg)
        if key is not None:
            matched_preview = self._preview_final_key == key
        else:
            matched_preview = self.preview_source.text() == seg.text
        if matched_preview:
            if not self.ctl.settings.get("translation_enabled", True):
                self.preview_translation.setText("")
            else:
                self.preview_translation.setText(seg.translation or "（翻译不可用）")
        elif seg.translation:
            # 译文比原文先到（不同线程信号顺序不保证）：暂存，等 asr_final 上屏时直接用
            if key is not None:
                self._pending_preview_tr[key] = seg.translation
                if len(self._pending_preview_tr) > 32:
                    self._pending_preview_tr.pop(next(iter(self._pending_preview_tr)), None)
        self.overlay.update_final(seg)
        if not self._update_history_translation(seg) and seg.translation:
            # 这条字幕的原文 asr_final 尚未到达（跨线程信号乱序）：先记下译文
            if key is not None:
                self._pending_tr[key] = seg.translation
                if len(self._pending_tr) > 64:
                    self._pending_tr.pop(next(iter(self._pending_tr)), None)

    @staticmethod
    def _history_stamp(seg: SubtitleSegment) -> str:
        """双时间戳：系统时间 (HH:MM:SS) + 相对开始时间 (mm:ss)。"""
        wall = _fmt_wall(seg.ts)
        rel = _fmt_clock(seg.t_start or 0.0)
        return f"{wall} | {rel}" if wall else rel

    def _history_text(self, stamp: str, seg: SubtitleSegment) -> str:
        tag = "麦克风" if seg.source == "mic" else "系统"
        text = f"[{stamp}] {seg.text}\n    → {seg.translation}" if seg.translation else f"[{stamp}] {seg.text}"
        return f"{text}    · {tag}"

    def _append_history(self, seg: SubtitleSegment) -> None:
        self._final_count += 1
        stamp = self._history_stamp(seg)
        key = self._seg_key(seg)
        pending = self._pending_tr.pop(key, None) if key is not None else None
        if pending and not seg.translation:
            seg = SubtitleSegment(
                text=seg.text, translation=pending, language=seg.language,
                source=seg.source, is_final=seg.is_final, seg_id=seg.seg_id,
                t_start=seg.t_start, t_end=seg.t_end, ts=seg.ts,
                session_id=seg.session_id, extra=dict(seg.extra),
            )
        item = QListWidgetItem(self._history_text(stamp, seg))
        d = seg.as_dict()
        akey = (seg.extra or {}).get("audio_key")
        if akey:
            d["audio_key"] = akey
        item.setData(Qt.UserRole, d)
        item.setData(Qt.UserRole + 1, stamp)
        self.history_list.addItem(item)
        self.history_list.scrollToBottom()
        self.count_label.setText(f"{self._final_count} 条")
        self.export_btn.setEnabled(True)

    def _update_history_translation(self, seg: SubtitleSegment) -> bool:
        """翻译到后，按 seg_id / audio_key 找到历史条目补译文。返回是否找到条目。"""
        key = seg.seg_id
        akey = (seg.extra or {}).get("audio_key")
        if not key and not akey:
            return False
        for i in range(self.history_list.count() - 1, -1, -1):
            item = self.history_list.item(i)
            data = item.data(Qt.UserRole) or {}
            if (key and data.get("id") == key) or (akey and data.get("audio_key") == akey):
                stamp = item.data(Qt.UserRole + 1) or self._history_stamp(seg)
                item.setText(self._history_text(stamp, seg))
                d = item.data(Qt.UserRole) or {}
                d["translation"] = seg.translation
                item.setData(Qt.UserRole, d)
                return True
        return False

    def _on_clear_history(self) -> None:
        self.history_list.clear()
        self._pending_tr.clear()
        self._final_count = 0
        self.count_label.setText("0 条")
        if self._session_id:
            try:
                if self.ctl.running:
                    # 运行中：只清空当前会话的字幕记录，保留会话行。Pipeline 仍持有这个
                    # session_id 并在继续落库；若直接删会话，后续 add_segment 会触发
                    # FOREIGN KEY constraint failed 而丢字幕。
                    self.store.clear_session_segments(self._session_id)
                else:
                    self.store.delete_session(self._session_id)
                    # 会话记录被清掉后重新建一条空会话，后续导出/落库仍可用
                    self._session_id = self.store.start_session(
                        self.src_combo.currentText(), self.tgt_combo.currentText(), self.model_combo.currentData()
                    )
            except Exception:
                pass

    def _on_export(self) -> None:
        segments = self.store.get_segments(self._session_id) if self._session_id else []
        if not segments:
            # 回退：从界面列表收集
            segments = [
                self.history_list.item(i).data(Qt.UserRole)
                for i in range(self.history_list.count())
            ]
        if not segments:
            self._log("没有字幕记录可导出", "warn")
            QMessageBox.information(self, "导出字幕", "当前没有字幕记录可导出。")
            return
        types = []
        for ext, (label, _) in EXPORTERS.items():
            types.append(f"{label} (*.{ext})")
        default_dir = Path.home() / "Documents"
        if not default_dir.exists():
            default_dir = Path.home()
        default_name = f"livesub-{time.strftime('%Y%m%d-%H%M%S')}.srt"
        path, selected = QFileDialog.getSaveFileName(
            self, "导出字幕", str(default_dir / default_name),
            ";;".join(types),
        )
        if not path:
            return
        ext = Path(path).suffix.lower().lstrip(".")
        if ext not in EXPORTERS:
            ext = "srt"
            path = path + ".srt"
        try:
            _, fn = EXPORTERS[ext]
            content = fn(segments)
            Path(path).write_text(content, encoding="utf-8")
            self._log(f"已导出：{path}", "ok")
        except Exception as exc:
            self._log(f"导出失败：{exc}", "error")
            QMessageBox.warning(self, "导出字幕", f"导出失败：{exc}")

    # ------------------------------------------------------------ recording
    def _on_toggle_recording(self) -> None:
        """开始录音 / 结束录音。结束时会自动保存音频与对齐后的字幕副本。

        由快捷键触发时窗口可能最小化在托盘，因此先尝试激活窗口再弹出提示框。
        """
        if not self.ctl.running:
            self._log("请先点击「开始」再开始录音", "warn")
            self._show_window()
            QMessageBox.information(self, "录音", "请先点击「开始」启动识别，再点击「开始录音」。")
            return
        if self.ctl.recording:
            ok = self.ctl.stop_recording()
            self.record_btn.setText("开始录音")
            if ok:
                d = self.ctl.record_session_dir()
                self._log(f"录音已保存：{d}", "ok")
        else:
            ok = self.ctl.start_recording()
            if ok:
                self.record_btn.setText("结束录音")
                self._log(f"开始录音：{self.ctl.record_session_dir()}", "info")
            else:
                self.record_btn.setText("开始录音")

    def _on_open_record_dir(self) -> None:
        try:
            path = config.record_dir()
            path.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except Exception as exc:
            self._log(f"打开录音目录失败：{exc}", "error")
            QMessageBox.warning(self, "录音目录", f"无法打开录音目录：{exc}")

    def _on_mix_recordings(self) -> None:
        """选择一个录音会话目录，把其中按来源分开的 WAV 混音成 audio_mix.wav。"""
        base = config.record_dir()
        base.mkdir(parents=True, exist_ok=True)
        chosen = QFileDialog.getExistingDirectory(
            self, "选择要混音的录音会话目录（record 下的子目录）", str(base)
        )
        if not chosen:
            return
        d = Path(chosen)
        wavs = sorted(p for p in d.glob("audio_*.wav") if p.name != "audio_mix.wav")
        if len(wavs) < 1:
            self._log("该目录里没有可混音的 audio_*.wav", "warn")
            QMessageBox.information(self, "混音", "该目录里没有可混音的 WAV 录音文件（audio_*.wav）。")
            return
        if len(wavs) == 1:
            self._log("只有一个来源的录音，无需混音", "warn")
            QMessageBox.information(self, "混音", "该目录只有一路录音，无需混音。")
            return
        try:
            from ..core.recorder import merge_to_mono

            dst = merge_to_mono(wavs, d / "audio_mix.wav")
            self._log(f"已生成混音文件：{dst}", "ok")
            QMessageBox.information(
                self, "混音",
                f"已生成单声道混音文件：\n{dst}\n\n来源：{', '.join(p.name for p in wavs)}",
            )
        except Exception as exc:
            self._log(f"混音失败：{exc}", "error")
            QMessageBox.warning(self, "混音", f"混音失败：\n{exc}")

    # ------------------------------------------------------------ models dir
    def _on_open_models_dir(self) -> None:
        try:
            path = config.MODELS_DIR
            path.mkdir(parents=True, exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
        except Exception as exc:
            QMessageBox.warning(self, "打开目录", f"无法打开模型目录：{exc}")

    def _on_migrate_models(self) -> None:
        """把模型目录迁移到新位置：选一个目录，模型放到它下面的 models/（默认程序目录）。"""
        src = config.MODELS_DIR
        default_target = str(config.app_dir())   # 默认定位到程序目录
        chosen = QFileDialog.getExistingDirectory(
            self, "选择新的模型存放位置（模型将放在所选目录下的 models 文件夹）", default_target
        )
        if not chosen:
            return
        chosen_p = Path(chosen).resolve()
        # 如果用户直接选了名为 models 的目录就沿用它；否则放到 <所选目录>/models
        dst = chosen_p if chosen_p.name.lower() == "models" else chosen_p / "models"
        try:
            if dst == src.resolve():
                QMessageBox.information(self, "迁移模型", "目标位置就是当前模型目录，无需迁移。")
                return
        except OSError:
            pass
        self._run_models_migration(src, dst, switch_to=dst)

    def _on_migrate_legacy(self) -> None:
        """把旧版本的模型目录（%LOCALAPPDATA%\\LocalLiveSub\\models）合并迁移到当前模型目录。"""
        legacy = config.legacy_models_dir()
        if legacy is None:
            QMessageBox.information(self, "迁移旧版模型", "没有发现旧版本的模型目录。")
            return
        self._run_models_migration(legacy, config.MODELS_DIR, switch_to=None)

    def _run_models_migration(self, src: Path, dst: Path, switch_to: Path | None) -> None:
        """只迁移模型目录：src（模型目录）→ dst（模型目录）。

        switch_to 非空时迁移成功后把模型目录指针切到 switch_to。
        数据库 livesub.db 与 settings.json 固定留在程序目录，不参与迁移。
        """
        entries = config.describe_models_migration(src, dst)
        total = sum(sz for _, sz in entries)
        if not entries or total <= 0:
            # 当前模型目录没有可迁移的模型文件（空/不存在/目标已有）：仍允许把模型目录切换到新位置
            if switch_to is not None and switch_to.resolve() != config.MODELS_DIR.resolve():
                msg = QMessageBox(self)
                msg.setWindowTitle("迁移模型")
                msg.setIcon(QMessageBox.Question)
                msg.setText("当前模型目录没有可迁移的模型文件。")
                msg.setInformativeText(
                    f"当前模型目录：{src}\n新模型目录：{dst}\n\n"
                    "是否把模型目录设置为新的位置？（不会迁移任何文件）"
                )
                msg.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
                msg.button(QMessageBox.Yes).setText("设为新模型目录")
                msg.button(QMessageBox.Cancel).setText("取消")
                if msg.exec() != QMessageBox.Yes:
                    return
                try:
                    dst.mkdir(parents=True, exist_ok=True)
                except Exception:
                    pass
                config.set_models_dir(switch_to)
                self._refresh_data_dir_label()
                self._update_legacy_button()
                self._log(f"模型目录已设置为：{config.MODELS_DIR}", "ok")
                QMessageBox.information(
                    self, "迁移模型",
                    f"模型目录已设置为新位置：\n{config.MODELS_DIR}\n\n"
                    "（当前目录没有模型文件，未迁移任何文件；下次启动仍会使用这个位置。）",
                )
                return
            QMessageBox.information(
                self, "迁移模型",
                f"没有可迁移的模型。\n源模型目录：{src}\n目标模型目录：{dst}"
                + ("\n（目标里已有相同的模型文件，未覆盖）" if entries else ""),
            )
            return

        lines = [f"<b>源模型目录：</b>{src}", f"<b>目标模型目录：</b>{dst}", "",
                 f"将迁移 {len(entries)} 项，共 {_fmt_size(total)}：", ""]
        for name, sz in entries:
            lines.append(f"• {name} — {_fmt_size(sz)}")
        lines += ["", "只会迁移模型文件；livesub.db 和 settings.json 仍留在程序目录。",
                  "目标里已有的同名文件不会覆盖，目录会递归合并。"]
        msg = QMessageBox(self)
        msg.setWindowTitle("确认迁移模型")
        msg.setIcon(QMessageBox.Question)
        msg.setTextFormat(Qt.RichText)
        msg.setText("<br>".join(lines[:2]))
        msg.setInformativeText("<br>".join(lines[2:]))
        msg.setStandardButtons(QMessageBox.Yes | QMessageBox.Cancel)
        msg.button(QMessageBox.Yes).setText("开始迁移")
        msg.button(QMessageBox.Cancel).setText("取消")
        if msg.exec() != QMessageBox.Yes:
            return

        # 模型文件被运行中的管线占用（Windows 上无法移动），迁移前先停止
        was_running = self.ctl.running
        if was_running:
            self._log("正在停止以迁移模型…", "info")
            self.ctl.stop()
            QApplication.processEvents()

        import threading

        result_holder: dict = {}

        def _worker():
            try:
                result_holder["result"] = config.migrate_models(
                    src, dst, progress_cb=lambda t: self._on_progress(str(t))
                )
            except Exception as exc:
                result_holder["error"] = str(exc)

        th = threading.Thread(target=_worker, daemon=True, name="models-migrate")
        self.migrate_btn.setEnabled(False)
        self.legacy_btn.setEnabled(False)
        self._log("正在迁移模型…", "info")
        QApplication.processEvents()
        th.start()
        while th.is_alive():
            QApplication.processEvents()
            time.sleep(0.05)

        self.migrate_btn.setEnabled(True)
        self.legacy_btn.setEnabled(True)

        if "error" in result_holder:
            QMessageBox.warning(self, "迁移模型", f"迁移失败：\n{result_holder['error']}")
            self._log("迁移失败", "error")
            return

        res = result_holder.get("result", {})
        moved = res.get("moved", [])
        skipped = res.get("skipped", [])
        failed = res.get("failed", {})

        if not moved:
            detail = "\n".join(f"{k}: {v}" for k, v in failed.items())
            QMessageBox.warning(
                self, "迁移模型",
                "没有文件被迁移。"
                + ("\n目标里已有相同文件（未覆盖）。" if skipped else "")
                + (f"\n{detail}" if detail else ""),
            )
            self._log("未迁移任何模型", "error")
            return

        if switch_to is not None and switch_to.resolve() != config.MODELS_DIR.resolve():
            config.set_models_dir(switch_to)
            self._refresh_data_dir_label()

        top = sorted({m.split("/")[0] for m in moved})
        parts = [f"已迁移 {len(moved)} 个模型文件到：\n{dst}\n（{', '.join(top[:8])}{' …' if len(top) > 8 else ''}）"]
        if skipped:
            parts.append(f"\n跳过（目标已存在）：{len(skipped)} 个文件")
        if failed:
            parts.append("\n失败：\n" + "\n".join(f"{k}: {v}" for k, v in failed.items()))
        if switch_to is not None:
            parts.append("\n模型目录已切换到新位置，下次启动仍会使用它。")
        if was_running:
            parts.append("\n（音频已在迁移前停止，需要重新点「开始」。）")
        QMessageBox.information(self, "迁移模型", "".join(parts))
        self._update_legacy_button()
        self._log(f"模型迁移完成，模型目录：{config.MODELS_DIR}", "ok")

    def _update_legacy_button(self) -> None:
        legacy = config.legacy_models_dir()
        if hasattr(self, "legacy_btn"):
            self.legacy_btn.setVisible(legacy is not None)
            if legacy is not None:
                self.legacy_btn.setToolTip(
                    f"发现旧版本模型目录：{legacy}\n点击把里面的模型合并迁移到当前模型目录"
                )

    # ------------------------------------------------------------ overlay
    def _refresh_overlay(self) -> None:
        visible = bool(self.ctl.settings.get("overlay_visible", False))
        self.overlay_switch.setChecked(visible)
        if visible:
            self.overlay.show()
        else:
            self.overlay.hide()

    def _on_toggle_overlay(self, checked: bool) -> None:
        self.ctl.update_settings(overlay_visible=checked)
        if checked:
            self.overlay.show()
        else:
            self.overlay.hide()

    def _on_overlay_closed(self) -> None:
        """字幕条自己隐藏（✕ / Esc）时同步主界面状态。"""
        self.ctl.update_settings(overlay_visible=False)
        self.overlay_switch.setChecked(False)

    def _toggle_overlay_from_tray(self) -> None:
        visible = not bool(self.ctl.settings.get("overlay_visible", False))
        self.ctl.update_settings(overlay_visible=visible)
        self.overlay_switch.setChecked(visible)
        if visible:
            self.overlay.show()
        else:
            self.overlay.hide()

    # ------------------------------------------------------------ misc
    def _tick_level(self) -> None:
        # 只刷新启动按钮的启用状态（后台线程停止后恢复）
        if not self.ctl.running and self.start_btn.text() == "停止":
            return
        self.overlay.update()

    def _show_window(self) -> None:
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _on_tray_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.Trigger:
            self._show_window()

    def _quit(self) -> None:
        if getattr(self, "_quit_done", False):
            return
        self._quit_done = True
        self._closing = True
        try:
            self._level_timer.stop()
        except Exception:
            pass
        try:
            if hasattr(self, "hotkeys"):
                self.hotkeys.shutdown()
        except Exception:
            pass
        try:
            self.ctl.stop()
        except Exception:
            pass
        try:
            self.overlay.hide()
            self.tray.hide()
        except Exception:
            pass
        try:
            self.store.close()
        except Exception:
            pass
        QApplication.quit()

    def shutdown_hotkeys(self) -> None:
        """注销全部全局快捷键（退出/测试清理用）。"""
        if hasattr(self, "hotkeys"):
            self.hotkeys.shutdown()

    def changeEvent(self, event) -> None:  # noqa: N802
        """最小化（标题栏最小化按钮/任务栏）→ 隐藏窗口到系统托盘。"""
        if (event.type() == QEvent.Type.WindowStateChange and not self._closing
                and self.isMinimized()):
            QTimer.singleShot(0, self._minimize_to_tray)
        super().changeEvent(event)

    def _minimize_to_tray(self) -> None:
        if self._closing:
            return
        try:
            self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        except Exception:
            pass
        self.hide()
        try:
            self.tray.showMessage(
                "LocalLiveSub", "已最小化到系统托盘，点击图标可重新打开。",
                QSystemTrayIcon.Information, 2000,
            )
        except Exception:
            pass

    def closeEvent(self, event) -> None:  # noqa: N802
        """点击窗口关闭按钮（✕）→ 停止引擎并正常退出程序。"""
        if self._closing:
            event.accept()
            return
        event.accept()
        self._quit()
