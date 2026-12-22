"""悬浮字幕条回归测试（离屏 Qt）：

- 拖动不透明度不应移动字幕条；
- 锁定（默认）时点击穿透、拖不动，且不显示操作栏；
- 解锁后可拖动（位置写入设置）、显示顶部操作栏（字号/颜色/锁定/关闭）；
- 原文颜色与译文颜色分开设置，互不影响；
- 字幕内容变长时以底边为锚点向上生长，不透明度/颜色变化不移动位置。
"""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("LIVESUB_DATA_DIR", os.path.join(tempfile.gettempdir(), "livesub_test_data"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QPointF  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from livesub.core.models import SubtitleSegment  # noqa: E402
from livesub.ui.overlay import OverlayBar  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv[:1])

BASE = {
    "overlay_font_size": 26, "overlay_opacity": 0.72, "overlay_text_opacity": 1.0, "overlay_lines": 2,
    "overlay_show_source": True, "overlay_locked": True,
    "overlay_source_color": "#A9BAC4", "overlay_text_color": "#FFFFFF",
    "overlay_width_ratio": 0.86, "overlay_pos_x": None, "overlay_pos_y": None,
}


def _mouse(kind, x, y, local=None, widget=None):
    # local 应为相对 widget 左上角的坐标：传入 widget 时自动换算（否则用 x,y 原值）
    if widget is not None:
        g = widget.geometry()
        lp = QPointF(float(x - g.x()), float(y - g.y()))
    else:
        lp = QPointF(*(local if local else (x, y)))
    return QMouseEvent(kind, lp, QPointF(float(x), float(y)), Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)


def main() -> int:
    # ---- 1. 不透明度不影响位置 ----
    o = OverlayBar(dict(BASE))
    o.show(); app.processEvents()
    o.push_final(SubtitleSegment(text="Hello world", translation="你好世界", language="en",
                                 source="system", is_final=True, seg_id=1))
    app.processEvents()
    g0 = o.geometry().getRect()
    for op in (0.95, 0.4, 0.2, 0.72):
        o.apply_settings({**o.settings, "overlay_opacity": op})
        app.processEvents()
        assert o.geometry().getRect() == g0, (op, o.geometry().getRect(), g0)
    # 文字不透明度独立于背景：背景保持原值，文字颜色 alpha 跟随 overlay_text_opacity
    o.apply_settings({**o.settings, "overlay_opacity": 0.5, "overlay_text_opacity": 0.6})
    app.processEvents()
    css = o.styleSheet()
    assert "rgba(10, 16, 21, 127)" in o._panel.styleSheet(), o._panel.styleSheet()
    assert "rgba(255, 255, 255, 0.600)" in css, css
    # 原文行颜色/字号现在写在行 QLabel 自己的样式里（按语言自适应字号；
    # 只有 1 条历史时显示在最后一行）
    src_lbl = next(l for l, _ in o._lined if l.text() == "Hello world")
    src_css = src_lbl.styleSheet()
    assert "rgba(169, 186, 196, 0.600)" in src_css, src_css
    assert src_lbl.font().pixelSize() == o._src_font_size(26, "en")
    assert o.geometry().getRect() == g0
    # 背景可调到 0（纯透明背景），文字仍保留
    o.apply_settings({**o.settings, "overlay_opacity": 0.0, "overlay_text_opacity": 1.0})
    app.processEvents()
    assert "rgba(10, 16, 21, 0)" in o._panel.styleSheet(), o._panel.styleSheet()
    assert "rgba(255, 255, 255, 1.000)" in o.styleSheet(), o.styleSheet()
    assert o.geometry().getRect() == g0
    o.apply_settings({**o.settings, "overlay_text_opacity": 1.0, "overlay_opacity": 0.72})
    app.processEvents()
    print("1 opacity (background/text separate) does not move: PASS")

    # ---- 2. 内容变长底边固定 ----
    bottom0 = g0[1] + g0[3]
    o.push_final(SubtitleSegment(text="The weather is really nice today, let us go for a walk.",
                                 translation="今天天气真的很好，我们出去散步吧。", language="en",
                                 source="system", is_final=True, seg_id=2))
    app.processEvents()
    g1 = o.geometry().getRect()
    assert g1[1] + g1[3] == bottom0 and g1[3] > g0[3], (g1, bottom0)
    print("2 bottom anchored growth: PASS")

    # ---- 3. 锁定状态：拖不动、无操作栏 ----
    assert o._locked and not o._toolbar.isVisible()
    before = o.geometry().getRect()
    o.mousePressEvent(_mouse(QMouseEvent.MouseButtonPress, before[0] + 10, before[1] + 10, widget=o))
    o.mouseMoveEvent(_mouse(QMouseEvent.MouseMove, before[0] + 110, before[1] + 110, widget=o))
    o.mouseReleaseEvent(_mouse(QMouseEvent.MouseButtonRelease, 0, 0, widget=o))
    app.processEvents()
    assert o.geometry().getRect() == before
    assert o.settings.get("overlay_pos_x") is None
    print("3 locked = no drag, no toolbar: PASS")

    # ---- 4. 解锁：工具栏可见，可拖动并保存位置 ----
    o.apply_settings({**o.settings, "overlay_locked": False})
    app.processEvents()
    assert not o._locked and o._toolbar.isVisible()
    assert o.isVisible()
    g2 = o.geometry().getRect()
    o.mousePressEvent(_mouse(QMouseEvent.MouseButtonPress, g2[0] + 30, g2[1] + g2[3] - 12, widget=o))
    o.mouseMoveEvent(_mouse(QMouseEvent.MouseMove, g2[0] + 80, g2[1] + g2[3] - 50, widget=o))
    o.mouseReleaseEvent(_mouse(QMouseEvent.MouseButtonRelease, 0, 0, widget=o))
    app.processEvents()
    assert o.geometry().getRect() != g2
    assert o.settings.get("overlay_pos_x") == int(o.x())
    assert o.settings.get("overlay_pos_y") == int(o.y())
    print("4 unlock = drag + toolbar + save pos: PASS")

    # ---- 5. 工具栏：字号 / 颜色 / 锁定 ----
    changes = []
    o.settings_changed.connect(changes.append)
    f0 = o.settings["overlay_font_size"]
    o._step_font(2)
    assert o.settings["overlay_font_size"] == f0 + 2
    o._pick_color("overlay_source_color", "#FFD966")
    o._pick_color("overlay_text_color", "#8AD7FF")
    assert o.settings["overlay_source_color"] == "#FFD966"
    assert o.settings["overlay_text_color"] == "#8AD7FF"
    qss = o.styleSheet()
    # 译文颜色在窗口样式表；原文颜色在各行 QLabel 自己的样式表里（按语言自适应字号）
    assert "rgba(138, 215, 255," in qss, qss
    src_qss = " ".join(l.styleSheet() for l, _ in o._lined)
    assert "rgba(255, 217, 102," in src_qss, src_qss
    g3 = o.geometry().getRect()
    o.apply_settings({**o.settings, "overlay_source_color": "#A8E06C"})
    app.processEvents()
    assert o.geometry().getRect() == g3, "color change must not move overlay"
    o._lock()
    assert o._locked and not o._toolbar.isVisible()
    print("5 toolbar actions: PASS")

    # ---- 6. 流式 partial：原文立即显示，译文单独一行 ----
    o.apply_settings({**o.settings, "overlay_locked": True})
    app.processEvents()
    o.clear()
    o.push_partial(SubtitleSegment(text="hello there", translation="", language="en",
                                   source="system", is_final=False, extra={"utt_id": 7}))
    app.processEvents()
    assert o._partial_label.text() == "hello there" and o._partial_label.isVisible()
    assert not o._partial_tr_label.isVisible(), "translation candidate should wait on its own line"
    assert o._partial_label.text() != ""
    o.push_partial(SubtitleSegment(text="hello there", translation="你好", language="en",
                                   source="system", is_final=False, extra={"utt_id": 7}))
    app.processEvents()
    assert o._partial_label.text() == "hello there"
    assert o._partial_tr_label.text() == "你好" and o._partial_tr_label.isVisible()
    # 候选译文与上一句译文同字号，且加粗 + 投影更醒目
    o.push_final(SubtitleSegment(text="previous", translation="上一句", language="en",
                                 source="system", is_final=True, seg_id=98, extra={"utt_id": 6}))
    app.processEvents()
    prev_tr = next(l for _, l in o._lined if l.text() == "上一句")
    o.push_partial(SubtitleSegment(text="hello there", translation="你好", language="en",
                                   source="system", is_final=False, extra={"utt_id": 7}))
    app.processEvents()
    assert o._partial_tr_label.font().pixelSize() == prev_tr.font().pixelSize(), (
        o._partial_tr_label.font().pixelSize(), prev_tr.font().pixelSize())
    assert o._partial_tr_label.font().bold(), "candidate translation should be bold"
    assert o._partial_tr_label.graphicsEffect() is not None, "candidate translation should have shadow"
    assert o._partial_label.graphicsEffect() is not None, "candidate source should have shadow"
    # 新句子清掉上一句译文候选
    o.push_partial(SubtitleSegment(text="next line", translation="", language="en",
                                   source="system", is_final=False, extra={"utt_id": 8}))
    app.processEvents()
    assert o._partial_label.text() == "next line" and not o._partial_tr_label.isVisible()
    # final 清空两行
    o.push_final(SubtitleSegment(text="next line", translation="", language="en",
                                 source="system", is_final=True, seg_id=99, extra={"utt_id": 8}))
    app.processEvents()
    assert not o._partial_label.isVisible() and not o._partial_tr_label.isVisible()
    print("6 partial source/translation split: PASS")

    # ---- 7. 原文开关热生效（历史行已有数据时切换） ----
    o.apply_settings({**o.settings, "overlay_show_source": True})
    app.processEvents()
    o.clear()
    o.push_final(SubtitleSegment(text="hello", translation="你好", language="en",
                                 source="system", is_final=True, seg_id=101))
    app.processEvents()
    assert o._lined[-1][0].isVisible() and o._lined[-1][0].text() == "hello"
    o.apply_settings({**o.settings, "overlay_show_source": False})
    app.processEvents()
    assert not o._lined[-1][0].isVisible() and o._lined[-1][1].text() == "你好"
    o.apply_settings({**o.settings, "overlay_show_source": True})
    app.processEvents()
    assert o._lined[-1][0].isVisible() and o._lined[-1][0].text() == "hello"
    print("7 show_source hot toggle: PASS")

    o.close()
    # ---- 8. 英文字号比中文适当放大（按语言自适应） ----
    en_fs = o._src_font_size(26, "en")
    zh_fs = o._src_font_size(26, "zh")
    assert en_fs > zh_fs, (en_fs, zh_fs)
    assert o._partial_font_size(26, "en") > o._partial_font_size(26, "zh")
    o2 = OverlayBar(dict(BASE))
    o2.show(); app.processEvents()
    o2.push_final(SubtitleSegment(text="Hello world", translation="你好世界", language="en",
                                  source="system", is_final=True, seg_id=11))
    o2.push_final(SubtitleSegment(text="中文句子", translation="English", language="zh",
                                  source="system", is_final=True, seg_id=12))
    app.processEvents()
    src_labels = [l for l, _ in o2._lined if l.text()]
    en_lbl = next(l for l in src_labels if l.text() == "Hello world")
    zh_lbl = next(l for l in src_labels if l.text() == "中文句子")
    assert en_lbl.font().pixelSize() > zh_lbl.font().pixelSize(), (en_lbl.font().pixelSize(), zh_lbl.font().pixelSize())
    o2.hide()
    print("8 English font size boost: PASS")
    # ---- 9. prefix final（长句候选已确认的完整句前缀）：只追加历史，不清当前候选 ----
    o.clear()
    o.push_partial(SubtitleSegment(text="Hello everyone, welcome to today's meeting. The weather is",
                                   translation="", language="en", source="system",
                                   is_final=False, extra={"utt_id": 7}))
    o.push_partial(SubtitleSegment(text="Hello everyone, welcome to today's meeting. The weather is",
                                   translation="大家好，欢迎参加今天的会议。天气", language="en",
                                   source="system", is_final=False, extra={"utt_id": 7}))
    app.processEvents()
    o.push_prefix_final(SubtitleSegment(text="Hello everyone, welcome to today's meeting.",
                                        translation="", language="en", source="system",
                                        is_final=True, seg_id=201,
                                        extra={"utt_id": 7, "prefix_final": True, "audio_key": "1:7"}))
    app.processEvents()
    # 候选里刚确认的前缀立即收掉（只显示剩余部分），前缀已进入历史
    assert o._partial_label.text() == "The weather is", repr(o._partial_label.text())
    assert not o._partial_tr_label.isVisible(), "旧候选译文含前缀，等剩余部分的新译文"
    assert any(h["source"] == "Hello everyone, welcome to today's meeting." for h in o._hist)
    # 翻译回来时用 audio_key 对上（即使副本没有 seg_id）
    o.update_final(SubtitleSegment(text="Hello everyone, welcome to today's meeting.",
                                   translation="大家好，欢迎参加今天的会议。", language="en",
                                   source="system", is_final=True, seg_id=0,
                                   extra={"utt_id": 7, "prefix_final": True, "audio_key": "1:7"}))
    app.processEvents()
    h = next(h for h in o._hist if h["source"] == "Hello everyone, welcome to today's meeting.")
    assert h["translation"] == "大家好，欢迎参加今天的会议。", h
    assert o._partial_label.text() == "The weather is"
    # 新的剩余候选 partial 正常更新（新 utt id）
    o.push_partial(SubtitleSegment(text="The weather is really nice",
                                   translation="", language="en", source="system",
                                   is_final=False, extra={"utt_id": 8}))
    app.processEvents()
    assert o._partial_label.text() == "The weather is really nice"
    print("9 prefix final keeps partial candidate: PASS")

    o.close()
    print("test_overlay: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
