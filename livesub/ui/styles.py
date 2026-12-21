"""LocalLiveSub 界面样式（Qt 样式表）。"""
from __future__ import annotations

# 墨蓝墨水深色主题：面板色 #14212B，纸面文字 #E8E4D9，青色信号色 #3FB6A8
PANEL_QSS = """
QWidget#root { background: #101A22; }
QWidget { color: #E6E2D6; font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; font-size: 13px; }

QLabel#title { font-size: 20px; font-weight: 700; color: #F2EFE6; letter-spacing: 0.5px; }
QLabel#title:hover { color: #3FB6A8; }
QLabel#subtitle { color: #7F94A0; font-size: 12px; }
QLabel#sectionLabel { color: #7F94A0; font-size: 11px; font-weight: 600; letter-spacing: 1px; }
QLabel#statusLabel { color: #9FB3BD; font-size: 12px; }
QLabel#statusLabel[state="error"] { color: #E4756A; }
QLabel#statusLabel[state="running"] { color: #3FB6A8; }
QLabel#progressLabel { color: #6F8792; font-size: 11px; }
QLabel#dataDirLabel { color: #8FA5AF; font-size: 12px; }
QLabel#versionLabel { color: #6F8792; font-size: 12px; padding: 0 2px; }

QFrame#section { background: #14212B; border: 1px solid #1F3543; border-radius: 10px; }
QFrame#divider { background: #1F3543; max-height: 1px; min-height: 1px; border: none; }

QComboBox, QLineEdit {
    background: #0D161C; border: 1px solid #24404F; border-radius: 6px;
    padding: 5px 10px; color: #E6E2D6; min-height: 22px;
}
QComboBox:hover, QLineEdit:hover { border-color: #356072; }
QComboBox:focus, QLineEdit:focus { border-color: #3FB6A8; }
QComboBox::drop-down { border: none; width: 22px; }
QComboBox::down-arrow {
    width: 0; height: 0; border-left: 4px solid transparent; border-right: 4px solid transparent;
    border-top: 5px solid #7F94A0; margin-right: 6px;
}
QSpinBox {
    background: #0D161C; border: 1px solid #24404F; border-radius: 6px;
    padding: 2px 6px; color: #E6E2D6; min-height: 22px;
    selection-background-color: #1F4E5A;
}
QSpinBox:hover { border-color: #356072; }
QSpinBox:focus { border-color: #3FB6A8; }
QSpinBox:disabled { color: #566A74; border-color: #1B2C37; background: #13202A; }
QComboBox QAbstractItemView {
    background: #14212B; color: #E6E2D6; border: 1px solid #2A4A5A;
    selection-background-color: #1F4E5A; selection-color: #F2EFE6; outline: none; padding: 4px;
}

QPushButton {
    background: #1B2F3C; border: 1px solid #2A4A5A; border-radius: 6px;
    padding: 6px 14px; color: #D9E2E6; min-height: 24px;
}
QPushButton:hover { background: #23404F; border-color: #3FB6A8; }
QPushButton:pressed { background: #14232D; }
QPushButton:disabled { color: #566A74; border-color: #1B2C37; background: #13202A; }

QPushButton#primary {
    background: #2E8F84; border: 1px solid #3FB6A8; color: #F4FBF9; font-weight: 600; padding: 8px 22px;
}
QPushButton#primary:hover { background: #37A398; }
QPushButton#primary[running="true"] { background: #8E3F3A; border-color: #C05A52; }
QPushButton#primary[running="true"]:hover { background: #A04842; }
QPushButton#ghost { background: transparent; border: 1px solid transparent; color: #8FA5AF; }
QPushButton#ghost:hover { color: #E6E2D6; background: #1B2F3C; }

QCheckBox { spacing: 8px; color: #C9D4D9; }
QCheckBox::indicator { width: 15px; height: 15px; border-radius: 4px; border: 1px solid #356072; background: #0D161C; }
QCheckBox::indicator:checked { background: #3FB6A8; border-color: #3FB6A8; }

QSlider::groove:horizontal { height: 4px; background: #1F3543; border-radius: 2px; }
QSlider::handle:horizontal { width: 14px; height: 14px; margin: -6px 0; border-radius: 7px; background: #3FB6A8; }
QSlider::sub-page:horizontal { background: #2E8F84; border-radius: 2px; }

QListWidget {
    background: #0D161C; border: 1px solid #1F3543; border-radius: 8px;
    padding: 4px; color: #E6E2D6; outline: none;
}
QListWidget::item { padding: 7px 8px; border-radius: 5px; margin: 1px 0; }
QListWidget::item:selected { background: #1C3B47; }
QListWidget::item:hover { background: #162B36; }

QProgressBar { background: #0D161C; border: none; border-radius: 3px; max-height: 6px; min-height: 6px; }
QProgressBar::chunk { background: #3FB6A8; border-radius: 3px; }

QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical { background: #2A4A5A; border-radius: 4px; min-height: 24px; }
QScrollBar::handle:vertical:hover { background: #3FB6A8; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
"""

# 悬浮字幕条
# 字幕条颜色预设：先放高对比度基础色（黑/白/红/蓝/绿/黄），再放音乐软件歌词风格的柔色
OVERLAY_TEXT_COLORS: list[tuple[str, str]] = [
    ("黑色", "#000000"),
    ("白色", "#FFFFFF"),
    ("红色", "#FF3B30"),
    ("蓝色", "#007AFF"),
    ("绿色", "#34C759"),
    ("黄色", "#FFD60A"),
    ("暖黄", "#FFD966"),
    ("琥珀橙", "#FFB74D"),
    ("天蓝", "#8AD7FF"),
    ("草绿", "#A8E06C"),
    ("浅紫", "#CDB4FF"),
    ("薄荷", "#7FFFD4"),
    ("柔粉", "#FFA6C9"),
]

OVERLAY_QSS = """
QWidget#overlayRoot { background: transparent; }
QLabel#ovSource { color: #A9BAC4; font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; }
QLabel#ovTranslation { color: #FFFFFF; font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; font-weight: 600; }
QLabel#ovPartial { color: #D8E6EC; font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; font-style: italic; font-weight: 700; }
QLabel#ovPartialTr { color: #FFFFFF; font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; font-weight: 700; }
QLabel#ovHint { color: #7F94A0; font-size: 11px; }
"""
