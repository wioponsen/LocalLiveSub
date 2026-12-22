"""悬浮字幕条：无边框、置顶、半透明；锁定=点击穿透，解锁=可拖动并显示顶部操作栏。"""
from __future__ import annotations

from PySide6.QtCore import Qt, QPoint, Signal
from PySide6.QtGui import QColor, QGuiApplication
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QFrame, QPushButton, QSizeGrip,
    QGraphicsDropShadowEffect,
)

from .styles import OVERLAY_QSS, OVERLAY_TEXT_COLORS
from ..core.models import SubtitleSegment, strip_display_prefix


class OverlayBar(QWidget):
    """桌面悬浮字幕条。

    - 锁定（默认）：鼠标点击穿透，不可拖动，不显示操作栏。
    - 解锁：可拖动位置（位置自动保存）；顶部显示操作栏（字号、原文/译文颜色、
      锁定、关闭）。滚轮也可调字号。
    - 显示：最近 N 条已完成（原文 + 译文）+ 当前部分结果。
    """

    closed = Signal()
    settings_changed = Signal(dict)   # 字幕条内部操作产生的设置变更

    def __init__(self, settings: dict, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self._hist: list[dict] = []   # 最近完成的条目：{"id","source","translation"}
        # 翻译结果可能比原文先到（不同线程 emit 的 Qt 队列顺序不保证）：
        # 暂存按 key 的待回填译文，push_final/push_prefix_final 时再应用
        self._pending_tr: dict = {}
        self._partial_text = ""        # 当前句（流式）原文
        self._partial_tr = ""          # 当前句（流式）译文
        self._partial_lang = ""        # 当前句语言（用于按语言调整原文字号）
        self._partial_utt: int | None = None
        self._drag_offset: QPoint | None = None
        self._locked = bool(settings.get("overlay_locked", True))
        self._src_rgba = "rgba(169, 186, 196, 1.000)"
        self._build_ui()
        self._apply_flags()
        self._apply_style()
        self._restore_place()

    # ---- UI ---------------------------------------------------------------
    def _build_ui(self) -> None:
        self.setWindowTitle("LocalLiveSub 字幕条")
        self.setObjectName("overlayRoot")
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)

        self._panel = QFrame(self)
        self._panel.setObjectName("panel")
        outer.addWidget(self._panel, 1)

        self._panel_layout = QVBoxLayout(self._panel)
        self._panel_layout.setContentsMargins(28, 14, 28, 14)
        self._panel_layout.setSpacing(2)

        self._toolbar = self._build_toolbar()
        self._panel_layout.addWidget(self._toolbar)

        self._status_hint = QLabel("等待语音…", self._panel)
        self._status_hint.setObjectName("ovHint")
        self._status_hint.setAlignment(Qt.AlignCenter)

        self._lined: list[tuple[QLabel, QLabel]] = []   # (source label, translation label)
        self._partial_label = QLabel(self._panel)
        self._partial_label.setObjectName("ovPartial")
        self._partial_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._partial_label.setWordWrap(True)
        self._partial_label.hide()
        # 当前句的译文候选行（与原文行分开，互不等待）
        self._partial_tr_label = QLabel(self._panel)
        self._partial_tr_label.setObjectName("ovPartialTr")
        self._partial_tr_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self._partial_tr_label.setWordWrap(True)
        self._partial_tr_label.hide()
        # 候选（半句）行加投影：在任意字幕颜色/透明背景下都更醒目
        for _lbl in (self._partial_label, self._partial_tr_label):
            _shadow = QGraphicsDropShadowEffect(_lbl)
            _shadow.setBlurRadius(6.0)
            _shadow.setOffset(0.0, 2.0)
            _shadow.setColor(QColor(0, 0, 0, 210))
            _lbl.setGraphicsEffect(_shadow)

        self._panel_layout.addWidget(self._status_hint)
        self._rebuild_lines()

    def _build_toolbar(self) -> QWidget:
        bar = QWidget(self._panel)
        bar.setObjectName("ovToolbar")
        lay = QHBoxLayout(bar)
        lay.setContentsMargins(2, 0, 2, 0)
        lay.setSpacing(6)

        self._src_color_btns: dict[str, QPushButton] = {}
        self._tr_color_btns: dict[str, QPushButton] = {}
        self._add_color_row(lay, "原文", self._src_color_btns, "overlay_source_color", 15)
        lay.addSpacing(6)
        self._add_color_row(lay, "译文", self._tr_color_btns, "overlay_text_color", 17)
        lay.addStretch(1)

        def _btn(text: str, tip: str) -> QPushButton:
            b = QPushButton(text)
            b.setObjectName("ovToolBtn")
            b.setToolTip(tip)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            return b

        self._font_down_btn = _btn("A−", "缩小字号")
        self._font_up_btn = _btn("A+", "放大字号")
        self._font_down_btn.clicked.connect(lambda: self._step_font(-2))
        self._font_up_btn.clicked.connect(lambda: self._step_font(+2))
        lay.addWidget(self._font_down_btn)
        lay.addWidget(self._font_up_btn)

        self._lock_btn = _btn("锁定", "锁定后字幕条点击穿透、不可拖动")
        self._lock_btn.clicked.connect(self._lock)
        lay.addWidget(self._lock_btn)

        close_btn = _btn("✕", "隐藏字幕条")
        close_btn.clicked.connect(self._close)
        lay.addWidget(close_btn)
        return bar

    def _add_color_row(self, parent_layout: QHBoxLayout, label: str,
                       store: dict[str, QPushButton], setting_key: str, d: int) -> None:
        lbl = QLabel(label, self._panel)
        lbl.setObjectName("ovToolLabel")
        parent_layout.addWidget(lbl)
        for name, hex_color in OVERLAY_TEXT_COLORS:
            b = QPushButton()
            b.setCheckable(True)
            b.setFixedSize(d, d)
            b.setCursor(Qt.PointingHandCursor)
            b.setFocusPolicy(Qt.NoFocus)
            b.setToolTip(name)
            b.setStyleSheet(
                f"QPushButton {{ background: {hex_color}; border: 1px solid #0B141A; border-radius: {d // 2}px; padding: 0; min-width: 0; }}"
                f"QPushButton:hover {{ border: 2px solid #E6E2D6; }}"
                f"QPushButton:checked {{ border: 2px solid #3FB6A8; }}"
            )
            b.clicked.connect(lambda _=False, k=setting_key, c=hex_color: self._pick_color(k, c))
            store[hex_color] = b
            parent_layout.addWidget(b)

    def _rebuild_lines(self) -> None:
        # 清掉旧行
        for src_l, tr_l in self._lined:
            src_l.deleteLater()
            tr_l.deleteLater()
        self._lined.clear()
        self._panel_layout.removeWidget(self._partial_label)
        self._panel_layout.removeWidget(self._partial_tr_label)

        n = max(1, int(self.settings.get("overlay_lines", 2)))
        for _ in range(n):
            src_l = QLabel(self._panel)
            src_l.setObjectName("ovSource")
            src_l.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            src_l.setWordWrap(True)
            tr_l = QLabel(self._panel)
            tr_l.setObjectName("ovTranslation")
            tr_l.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            tr_l.setWordWrap(True)
            self._lined.append((src_l, tr_l))
            self._panel_layout.addWidget(src_l)
            self._panel_layout.addWidget(tr_l)
        self._panel_layout.addWidget(self._partial_label)
        self._panel_layout.addWidget(self._partial_tr_label)
        self._render()

    # ---- 样式 / 宽度 / 位置 -------------------------------------------------
    @staticmethod
    def _valid_color(raw, fallback: str) -> str:
        c = QColor(str(raw or fallback).strip())
        return c.name().upper() if c.isValid() else fallback.upper()

    @staticmethod
    def _rgba(hex_color: str, opacity: float) -> str:
        """把 #RRGGBB 按文字不透明度转成 rgba(...) 字符串。"""
        c = QColor(hex_color)
        a = max(0.15, min(1.0, float(opacity)))
        return f"rgba({c.red()}, {c.green()}, {c.blue()}, {a:.3f})"

    CLOSE_LANG_SCALE = 1.22   # 原文/partial 等较小行：英拉字符 x-height 小，按比例放大
    SOURCE_SCALE = 0.58       # 原文行相对主字号基础比例
    PARTIAL_SCALE = 0.66      # 半句原文行相对主字号基础比例

    @staticmethod
    def _is_cjk_lang(lang: str) -> bool:
        return str(lang or "").lower() in ("zh", "ja", "ko", "yue", "wuu")

    @classmethod
    def _src_font_size(cls, base: int, lang: str = "") -> int:
        """原文行字号：CJK 保持原比例；英文/拉丁文字 x-height 小，适当放大。"""
        fs = max(12, int(base * cls.SOURCE_SCALE))
        if lang and not cls._is_cjk_lang(lang):
            fs = max(12, int(round(fs * cls.CLOSE_LANG_SCALE)))
        return fs

    @classmethod
    def _partial_font_size(cls, base: int, lang: str = "") -> int:
        fs = max(13, int(base * cls.PARTIAL_SCALE))
        if lang and not cls._is_cjk_lang(lang):
            fs = max(13, int(round(fs * cls.CLOSE_LANG_SCALE)))
        return fs

    def _apply_style(self) -> None:
        size = int(self.settings.get("overlay_font_size", 26))
        opacity = float(self.settings.get("overlay_opacity", 0.72))
        # 背景不透明度允许 0（纯透明背景，只显示文字）
        alpha = int(max(0.0, min(1.0, opacity)) * 255)
        text_opacity = float(self.settings.get("overlay_text_opacity", 1.0))
        src_color = self._valid_color(self.settings.get("overlay_source_color", "#A9BAC4"), "#A9BAC4")
        tr_color = self._valid_color(self.settings.get("overlay_text_color", "#FFFFFF"), "#FFFFFF")
        src_rgba = self._rgba(src_color, text_opacity)
        tr_rgba = self._rgba(tr_color, text_opacity)
        self._src_rgba = src_rgba
        # 记住更新前的底边位置：只改样式（如不透明度）时绝不能移动字幕位置
        anchor_bottom = self.y() + self.height() if self.isVisible() and self.height() > 0 else None
        anchor_center_x = self.x() + self.width() // 2 if self.isVisible() and self.width() > 0 else None
        self._panel.setStyleSheet(
            f"""
            QFrame#panel {{ background: rgba(10, 16, 21, {alpha}); border-radius: 14px; }}
            QLabel#ovToolLabel {{ color: #8FA5AF; font-size: 11px; }}
            QPushButton#ovToolBtn {{
                background: #1B2F3C; border: 1px solid #2A4757; border-radius: 5px;
                color: #C9D4D9; font-size: 11px; padding: 2px 8px; min-width: 0;
            }}
            QPushButton#ovToolBtn:hover {{ background: #23404F; border-color: #3FB6A8; color: #F2EFE6; }}
            QPushButton#ovToolBtn:pressed {{ background: #14232D; }}
            """
        )
        self.setStyleSheet(OVERLAY_QSS + f"""
            QLabel#ovTranslation {{ font-size: {size}px; color: {tr_rgba}; }}
            QLabel#ovPartialTr {{ font-size: {size}px; font-weight: 700; color: {tr_rgba}; }}
        """)
        # 候选译文行：与上一句译文同字号，加粗更醒目
        _f = self._partial_tr_label.font()
        _f.setPixelSize(size)
        _f.setBold(True)
        self._partial_tr_label.setFont(_f)
        # 原文/半句按语言自适应字号：中文等 CJK 用原比例，英文/拉丁文字 x-height 小适当放大
        self._style_src_label(self._partial_label, self._partial_lang, src_rgba, is_partial=True)
        self._sync_toolbar()
        # 字形变化后高度会变：先复位固定高度，再按宽度重算（底边锚定 → 向上生长）
        self._reset_label_heights()
        self._apply_geometry(anchor_bottom=anchor_bottom, anchor_center_x=anchor_center_x)

    def _sync_toolbar(self) -> None:
        locked = self._locked
        self._toolbar.setVisible(not locked)
        self._panel_layout.setContentsMargins(*( (20, 10, 20, 10) if locked else (20, 8, 20, 12) ))
        for store, key, default in (
            (self._src_color_btns, "overlay_source_color", "#A9BAC4"),
            (self._tr_color_btns, "overlay_text_color", "#FFFFFF"),
        ):
            cur = self._valid_color(self.settings.get(key, default), default)
            for hex_color, btn in store.items():
                btn.blockSignals(True)
                btn.setChecked(hex_color.upper() == cur)
                btn.blockSignals(False)

    def _style_src_label(self, lbl: QLabel, lang: str, src_rgba: str, is_partial: bool = False) -> None:
        size = int(self.settings.get("overlay_font_size", 26))
        fs = self._partial_font_size(size, lang) if is_partial else self._src_font_size(size, lang)
        # 对象 QSS（由 OVERLAY_QSS 按 objectName 设置）优先级高于父级样式表；
        # 这里用 setFont 设置字号（同时覆盖父级 QSS 的 font-size），颜色仍由 OBJECT QSS 负责，
        # 但为了按文字不透明度上色，颜色写在 setStyleSheet 并保留 family/font-weight。
        f = lbl.font()
        f.setPixelSize(int(fs))
        f.setBold(bool(is_partial))   # 候选原文加粗，更醒目
        lbl.setFont(f)
        lbl.setStyleSheet(f"color: {src_rgba};")

    def _reset_label_heights(self) -> None:
        for src_l, tr_l in self._lined:
            for lbl in (src_l, tr_l):
                lbl.setMinimumHeight(0)
                lbl.setMaximumHeight(16777215)
        self._partial_label.setMinimumHeight(0)
        self._partial_label.setMaximumHeight(16777215)
        self._partial_tr_label.setMinimumHeight(0)
        self._partial_tr_label.setMaximumHeight(16777215)

    def _screen_width(self) -> int:
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            return max(320, screen.availableGeometry().width())
        return 1920

    def _target_width(self) -> int:
        """字幕条目标宽度：屏幕可用宽度的 overlay_width_ratio（默认 86%），尽量让一句话不换行。"""
        ratio = float(self.settings.get("overlay_width_ratio", 0.86))
        ratio = max(0.4, min(1.0, ratio))
        return max(640, int(self._screen_width() * ratio))

    def _inner_width(self, w: int | None = None) -> int:
        w = self.width() if w is None else w
        m = self._panel_layout.contentsMargins()
        return max(50, w - m.left() - m.right())

    def _sync_label_heights(self, w: int | None = None) -> None:
        """按当前宽度显式设定各 QLabel 高度。

        QLabel(wordWrap) 的 height-for-width 在顶层窗口里和 QVBoxLayout 叠加时，
        文本变长会被反复放大（高度一路涨到几百像素）。显式按 heightForWidth 固定高度
        可以避免，同时仍然只在超出宽度时才换行。
        """
        inner = self._inner_width(w)
        for src_l, tr_l in self._lined:
            for lbl in (src_l, tr_l):
                lbl.setAlignment(Qt.AlignLeft | Qt.AlignVCenter if lbl.isVisible() and lbl.text() else Qt.AlignCenter)
                if lbl.isVisible() and lbl.text():
                    lbl.setFixedHeight(max(1, lbl.heightForWidth(inner)))
                else:
                    lbl.setMinimumHeight(0)
                    lbl.setMaximumHeight(16777215)
        for lbl in (self._partial_label, self._partial_tr_label):
            if lbl.isVisible() and lbl.text():
                lbl.setFixedHeight(max(1, lbl.heightForWidth(inner)))
            else:
                lbl.setMinimumHeight(0)
                lbl.setMaximumHeight(16777215)

    def _apply_size_hint_min(self) -> None:
        # 用布局的最小建议尺寸而不是完整 sizeHint（解锁后工具栏一行可能比屏幕还宽，
        # 若把 sizeHint 设为最小尺寸会把窗口撑出屏幕、触发 clamp 导致位置水平漂移）
        hint = self.minimumSizeHint()
        sw = self._screen_width()
        if hint.width() > sw:
            hint.setWidth(sw)
        self.setMinimumSize(hint)

    def _apply_geometry(self, anchor_bottom: int | None = None,
                        anchor_center_x: int | None = None) -> None:
        """按目标宽度与内容高度调整几何尺寸。

        - 默认（无锚点）：保持当前左上角，只改尺寸（不透明度等纯样式变更不该移动字幕）；
        - anchor_bottom / anchor_center_x：由调用方指定的底边与水平中心（如高度增长时向上生长）。
        """
        w = max(self._target_width(), self.minimumSizeHint().width())
        self.setMinimumWidth(w)
        self.setMaximumWidth(16777215)
        self._sync_label_heights(w)
        m = self._panel_layout.contentsMargins()
        h_old, w_old = self.height(), self.width()
        hint_h = max(self.sizeHint().height(), self._panel_layout.sizeHint().height() + m.top() + m.bottom())
        h = int(hint_h) if hint_h > 0 else h_old
        if anchor_bottom is None and anchor_center_x is None:
            x, y = self.x(), self.y()
            if w_old <= 0 or not self.isVisible():
                self.resize(w, h)
            else:
                self.setGeometry(x, y, w, h)
        else:
            cx = anchor_center_x if anchor_center_x is not None else self.x() + w_old // 2
            bottom = anchor_bottom if anchor_bottom is not None else self.y() + h_old
            self.setGeometry(cx - w // 2, bottom - h, w, h)
        self._clamp_to_screen()

    def _clamp_to_screen(self) -> None:
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        x = min(max(self.x(), geo.left()), max(geo.left(), geo.right() - self.width()))
        y = min(max(self.y(), geo.top()), max(geo.top(), geo.bottom() - self.height()))
        if x != self.x() or y != self.y():
            self.move(x, y)

    def _restore_place(self) -> None:
        """恢复位置：有保存的拖动位置就用它，否则底部居中。"""
        screen = QGuiApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        w = self.width()
        px = self.settings.get("overlay_pos_x")
        py = self.settings.get("overlay_pos_y")
        if px is not None and py is not None:
            x, y = int(px), int(py)
        else:
            x = geo.x() + (geo.width() - w) // 2
            y = geo.y() + geo.height() - self.height() - 96
        self.move(x, y)
        self._clamp_to_screen()

    def _apply_flags(self) -> None:
        flags = Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint | Qt.Tool
        if self._locked:
            flags |= Qt.WindowTransparentForInput
        visible = self.isVisible()
        geo = self.geometry() if visible else None
        self.setWindowFlags(flags)
        # setWindowFlags 会隐藏窗口并清零状态；重新显示前先保证尺寸由布局控制
        self._apply_size_hint_min()
        if self._locked:
            if hasattr(self, "_grip"):
                self._grip.hide()
        else:
            if not hasattr(self, "_grip"):
                self._grip = QSizeGrip(self._panel)
                self._grip.setStyleSheet("background: transparent; width: 14px; height: 14px;")
                self._panel_layout.addWidget(self._grip, 0, Qt.AlignBottom | Qt.AlignRight)
            self._grip.show()
        if visible:
            self.show()
            if geo is not None:
                # 恢复 setWindowFlags/show 之前的几何（宽度由随后的 _apply_geometry 按目标宽度修正）
                self.setGeometry(geo)

    # ---- 工具栏动作 ---------------------------------------------------------
    def _step_font(self, delta: int) -> None:
        size = int(self.settings.get("overlay_font_size", 26))
        size = max(12, min(72, size + delta))
        self._emit_settings({"overlay_font_size": size})

    def _pick_color(self, key: str, hex_color: str) -> None:
        self._emit_settings({key: hex_color})

    def _lock(self) -> None:
        self._emit_settings({"overlay_locked": True})

    def _close(self) -> None:
        self.hide()
        self.closed.emit()

    def _emit_settings(self, changes: dict) -> None:
        self.settings.update(changes)
        self.apply_settings(dict(self.settings))
        self.settings_changed.emit(dict(changes))

    # ---- 数据更新 ---------------------------------------------------------
    def apply_settings(self, settings: dict) -> None:
        need_rebuild = settings.get("overlay_lines") != self.settings.get("overlay_lines")
        old_locked = self._locked
        self.settings.update(settings)
        self._locked = bool(settings.get("overlay_locked", True))
        self._apply_flags()
        if self._locked != old_locked:
            self._sync_toolbar()
        if not self._locked:
            # 解锁后重新校验位置，避免窗口标志切换后丢失可见状态
            self._clamp_to_screen()
            self.show()
        self._apply_style()
        if need_rebuild:
            self._rebuild_lines()
        self._render()

    def push_partial(self, seg: SubtitleSegment) -> None:
        """流式更新：原文立即显示，译文单独一行、到了再补（不阻塞原文）。

        pipeline 会先后推两类 partial：translation="" 的原文更新，和带 translation 的译文更新。
        以 utt_id 区分句子：新句子开始时清掉上一句的译文候选。
        """
        utt = (seg.extra or {}).get("utt_id")
        new_utt = utt is not None and utt != self._partial_utt
        if new_utt:
            self._partial_utt = utt
            self._partial_tr = ""
        if seg.translation:
            cur = (self._partial_text or "").strip()
            if seg.text and (not cur or (seg.text.startswith(cur) and seg.text != cur)):
                # 译文副本带原文快照：只在当前候选原文更旧时同步（不回退新原文）
                self._partial_text = seg.text
                if seg.language:
                    self._partial_lang = seg.language
            if seg.translation == self._partial_tr:
                return
            self._partial_tr = seg.translation
        else:
            src = seg.text or ""
            lang = seg.language or ""
            if src == self._partial_text and lang == self._partial_lang:
                return
            self._partial_text = src
            self._partial_lang = lang
        self._render()

    def _clear_partial(self) -> None:
        self._partial_text = ""
        self._partial_tr = ""
        self._partial_lang = ""
        self._partial_utt = None

    @staticmethod
    def _final_key(seg: SubtitleSegment):
        """历史条目 id：prefix final 用稳定的 audio_key（翻译回来的副本即使没有
        seg_id 也能对上原文条目）。"""
        return (seg.extra or {}).get("audio_key") or seg.seg_id or id(seg)

    def _append_hist(self, seg: SubtitleSegment) -> None:
        key = self._final_key(seg)
        pending = self._pending_tr.pop(key, None)
        tr = seg.translation or (pending or "")
        for h in self._hist:
            if h.get("id") == key:
                h["source"] = seg.text or ""
                if tr:
                    h["translation"] = tr
                h["language"] = seg.language or ""
                return
        # 原文始终保存，「是否显示原文」在渲染时决定 → 运行中切换即时生效
        self._hist.append({"id": key, "source": seg.text or "",
                           "translation": tr,
                           "language": seg.language or ""})
        n = max(1, int(self.settings.get("overlay_lines", 2)))
        self._hist = self._hist[-n:]

    def push_final(self, seg: SubtitleSegment) -> None:
        """ASR 完成（原文先到）：加入历史并显示原文；译文后续可能为空。"""
        self._clear_partial()
        self._append_hist(seg)
        self._render()

    def push_prefix_final(self, seg: SubtitleSegment) -> None:
        """长句候选里已确认的完整句前缀：只追加历史，不清空当前候选。

        当前候选（原文/译文两行）属于同一段语音的剩余部分，会继续流式更新；
        若候选里还带着刚确认的前缀，立即把这段前缀从候选显示里收掉（避免
        同一句同时出现在历史和候选里）。
        """
        self._append_hist(seg)
        if self._partial_text:
            remain = strip_display_prefix(self._partial_text, seg.text)
            if remain != self._partial_text.strip():
                self._partial_text = remain
                self._partial_tr = ""   # 旧译文包含前缀，等剩余部分的新译文
                if not remain:
                    self._partial_lang = ""
                    self._partial_utt = None
        self._render()

    def update_final(self, seg: SubtitleSegment) -> None:
        """翻译完成（译文后到）：找到对应条目补上译文。"""
        key = self._final_key(seg)
        for h in self._hist:
            if h.get("id") == key:
                h["translation"] = seg.translation or ""
                self._pending_tr.pop(key, None)
                self._render()
                return
        # 条目还没创建（翻译结果比原文先到）：先记下来，push_final 时会回填
        if seg.translation:
            self._pending_tr[key] = seg.translation
            if len(self._pending_tr) > 64:
                self._pending_tr.pop(next(iter(self._pending_tr)), None)

    def clear(self) -> None:
        self._hist.clear()
        self._pending_tr.clear()
        self._clear_partial()
        self._render()

    def _render(self) -> None:
        n = len(self._lined)
        hist = self._hist[-n:] if n else []
        # 历史不足时空白行隐藏
        for i, (src_l, tr_l) in enumerate(self._lined):
            idx = i - (n - len(hist))
            if 0 <= idx < len(hist):
                h = hist[idx]
                src, tr = h.get("source", ""), h.get("translation", "")
                if not self.settings.get("overlay_show_source", True):
                    src = ""
                src_l.setText(src)
                src_l.setVisible(bool(src))
                self._style_src_label(src_l, h.get("language", ""), self._src_rgba)
                tr_l.setText(tr)
                tr_l.setVisible(bool(tr))
            else:
                src_l.setText("")
                src_l.setVisible(False)
                self._style_src_label(src_l, "", self._src_rgba)
                tr_l.setText("")
                tr_l.setVisible(False)
        has_history = bool(hist)
        self._status_hint.setVisible(not has_history and not self._partial_text and not self._partial_tr)
        self._partial_label.setText(self._partial_text)
        self._partial_label.setVisible(bool(self._partial_text))
        self._style_src_label(self._partial_label, self._partial_lang, self._src_rgba, is_partial=True)
        self._partial_tr_label.setText(self._partial_tr)
        self._partial_tr_label.setVisible(bool(self._partial_tr))
        # 处于隐藏状态的行先复位高度约束（否则旧固定高度会残留）
        self._reset_label_heights()
        anchor_bottom = self.y() + self.height() if self.isVisible() and self.height() > 0 else None
        anchor_cx = self.x() + self.width() // 2 if self.isVisible() and self.width() > 0 else None
        self._apply_geometry(anchor_bottom=anchor_bottom, anchor_center_x=anchor_cx)
        self.update()

    # ---- 交互（仅解锁模式可用）-------------------------------------------
    def mousePressEvent(self, event) -> None:  # noqa: N802
        if self._locked:
            return
        if event.button() == Qt.LeftButton:
            # 点工具栏/控件时不要触发拖动
            child = self.childAt(event.position().toPoint())
            while child is not None and child is not self._panel:
                if isinstance(child, (QPushButton, QSizeGrip)) or child is self._toolbar:
                    return
                child = child.parentWidget()
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # noqa: N802
        if self._locked or self._drag_offset is None:
            return
        if event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802
        if self._drag_offset is not None:
            self._drag_offset = None
            self._clamp_to_screen()
            self._emit_settings({
                "overlay_pos_x": int(self.x()),
                "overlay_pos_y": int(self.y()),
            })
            event.accept()

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self._locked:
            return
        delta = event.angleDelta().y()
        if delta:
            self._step_font(2 if delta > 0 else -2)
            event.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape and not self._locked:
            self.hide()
            self.closed.emit()
            event.accept()
            return
        super().keyPressEvent(event)
