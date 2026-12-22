"""全局配置：路径、默认设置、语言代码映射、模型清单。"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

from . import __version__ as _pkg_version

APP_NAME = "LocalLiveSub"
MODELS_LOCATION_FILE = "models_location.txt"   # 程序目录下记录“模型目录在哪”的小文件（选填）


def ensure_stdio() -> None:
    """无控制台打包（PyInstaller console=False）下 sys.stdout/sys.stderr 为 None。

    第三方库（tqdm / huggingface_hub 进度条、faster-whisper 等）会直接
    ``sys.stderr.write(...)`` 或检查 ``isatty()``，遇到 None 就抛
    ``'NoneType' object has no attribute 'write'``（首次下载模型时必现）。
    这里用 ``os.devnull`` 兜底，保留原对象若有效（源码有控制台运行/测试时不动）。
    """
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is None:
            try:
                stream = open(os.devnull, "w", encoding="utf-8", errors="replace")
            except Exception:
                import io

                stream = io.StringIO()
            setattr(sys, name, stream)
    if sys.stdin is None:
        try:
            sys.stdin = open(os.devnull, "r", encoding="utf-8", errors="replace")
        except Exception:
            import io

            sys.stdin = io.StringIO()


def is_frozen() -> bool:
    """是否运行在 PyInstaller 等打包产物中。"""
    return bool(getattr(sys, "frozen", False))


def _resolve_app_dir() -> Path:
    """程序目录。

    - 源码运行：livesub/ 包的上一级（项目根目录）。
    - 打包运行（sys.frozen）：exe 所在目录（PyInstaller --onedir 时是 dist/LocalLiveSub，
      代码/resources 在 _internal 里；--onefile 时是 exe 临时解包目录的上一级）。
      这样 livesub.db / settings.json / record / models 与 exe 放在同一层，用户容易找到。
    """
    if is_frozen():
        exe = Path(sys.executable).resolve()
        # onefile：解包目录是临时目录 sys._MEIPASS，目录本身不是用户可见位置；
        # onedir：sys._MEIPASS 为 <exe目录>/_internal，exe 的父目录才是用户目录。
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass is not None:
            try:
                if Path(meipass).resolve().parent == exe.parent:
                    return exe.parent
            except Exception:
                pass
            # onefile 情况（_MEIPASS 在 %TEMP% 下）：仍用 exe 所在目录，与 onedir 一致
        return exe.parent
    return Path(__file__).resolve().parent.parent


# 程序所在目录（源码: livesub/ 的上一级；打包: exe 所在目录）
_APP_DIR = _resolve_app_dir()


def _data_dir() -> Path:
    """程序目录（数据库 livesub.db 与设置 settings.json 固定保存在这里）。

    可用环境变量 LIVESUB_DATA_DIR 覆盖（测试 / 便携用）。
    """
    override = os.environ.get("LIVESUB_DATA_DIR")
    if override:
        return Path(override)
    return _APP_DIR


def app_dir() -> Path:
    """程序目录：livesub.db 和 settings.json 固定放在这里。"""
    return _APP_DIR


# 数据库与设置固定放程序目录；只有模型目录允许被迁移到别处。
DATA_DIR = _data_dir()
DB_PATH = DATA_DIR / "livesub.db"
SETTINGS_PATH = DATA_DIR / "settings.json"


def _models_dir() -> Path:
    """模型目录。

    解析顺序：
      1. 环境变量 LIVESUB_MODELS_DIR（测试 / 便携 / 命令行强制指定）
      2. 程序目录下 models_location.txt 指向的路径（界面里“迁移模型…”后写入）
      3. 默认：<数据目录>/models（即程序目录的 models/）
    """
    override = os.environ.get("LIVESUB_MODELS_DIR")
    if override:
        return Path(override)
    if not os.environ.get("LIVESUB_DATA_DIR"):
        try:
            loc = _APP_DIR / MODELS_LOCATION_FILE
            if loc.exists():
                custom = loc.read_text(encoding="utf-8").strip()
                if custom and Path(custom).is_dir():
                    return Path(custom)
        except Exception:
            pass
    return DATA_DIR / "models"


MODELS_DIR = _models_dir()


def set_models_dir(new_dir: str | Path) -> Path:
    """把模型目录指向 new_dir（写程序目录下的 models_location.txt）。

    调用前应已完成模型迁移（migrate_models）。返回新路径。
    """
    global MODELS_DIR
    target = Path(new_dir).resolve()
    default = (DATA_DIR / "models").resolve()
    loc = _APP_DIR / MODELS_LOCATION_FILE
    try:
        _APP_DIR.mkdir(parents=True, exist_ok=True)
        if target == default:
            if loc.exists():
                loc.unlink()      # 默认位置：不需要指针文件
        else:
            loc.write_text(str(target), encoding="utf-8")
    except Exception:
        pass
    MODELS_DIR = target
    return target


def legacy_models_dir() -> Path | None:
    """旧版本的模型目录（%LOCALAPPDATA%\\LiveSub\\models 或 %LOCALAPPDATA%\\LocalLiveSub\\models，
    仅当存在且有内容时返回）。旧名 LiveSub 的目录也兼容检测。"""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    for name in (APP_NAME, "LiveSub"):
        legacy = Path(base) / name / "models"
        try:
            if legacy.resolve() == MODELS_DIR.resolve():
                continue
            if legacy.is_dir() and any(legacy.iterdir()):
                return legacy
        except OSError:
            continue
    return None


def _missing_files_size(s: Path, d: Path) -> int:
    """递归统计 s 下“目标 d 里还没有”的文件总字节数。"""
    total = 0
    try:
        entries = list(s.iterdir())
    except Exception:
        return 0
    for entry in entries:
        if entry.name in ("CACHEDIR.TAG",) or entry.name.endswith(("-wal", "-shm", "-journal")):
            continue
        target = d / entry.name
        try:
            if entry.is_dir():
                if target.exists() and target.is_dir():
                    total += _missing_files_size(entry, target)
                elif not target.exists():
                    total += sum(f.stat().st_size for f in entry.rglob("*") if f.is_file())
            elif not target.exists():
                total += entry.stat().st_size
        except Exception:
            continue
    return total


def describe_models_migration(src: Path, dst: Path) -> list[tuple[str, int]]:
    """列出模型目录里待迁移的条目：[(名称, 字节数)]，用于界面确认提示。

    只遍历模型目录本身；递归统计真正会被迁移的文件（目标里已存在的不计）。
    """
    out: list[tuple[str, int]] = []
    if not src or not src.exists() or not src.is_dir():
        return out
    try:
        if src.resolve() == dst.resolve():
            return out
    except OSError:
        return out
    for entry in sorted(src.iterdir(), key=lambda e: (e.is_file(), e.name)):
        if entry.name in ("CACHEDIR.TAG",) or entry.name.endswith(("-wal", "-shm", "-journal")):
            continue
        try:
            target = dst / entry.name
            if entry.is_dir():
                size = _missing_files_size(entry, target) if target.exists() else sum(
                    f.stat().st_size for f in entry.rglob("*") if f.is_file()
                )
            else:
                size = 0 if target.exists() else entry.stat().st_size
            out.append((entry.name, size))
        except Exception:
            out.append((entry.name, 0))
    return out


def migrate_models(src: str | Path, dst: str | Path, progress_cb=None, move: bool = True) -> dict:
    """把模型目录 src 的内容迁移到 dst（只处理 models 目录，不碰数据库/设置等其它数据）。

    - move=True 用移动（省磁盘）；跨盘时 shutil.move 会自动退化为 复制+删除。
    - 目录冲突时**递归合并**：目标目录已存在也继续把里面缺少的文件迁过去
      （这样“只迁移了一部分模型”不会再发生）；文件冲突则跳过、不覆盖。
    - 返回 {"moved": [...], "skipped": [...], "failed": {相对路径: err}}。
    - progress_cb(text) 用于向界面报告进度。
    """
    src_p = Path(src)
    dst_p = Path(dst)
    result: dict = {"moved": [], "skipped": [], "failed": {}}
    try:
        if not src_p.exists():
            result["failed"][str(src_p)] = "源模型目录不存在"
            return result
        if src_p.resolve() == dst_p.resolve():
            return result
        dst_p.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        result["failed"][str(src_p)] = str(exc)
        return result

    def _skip_name(name: str) -> bool:
        return name in ("CACHEDIR.TAG",) or name.endswith(("-wal", "-shm", "-journal"))

    def _walk(src_dir: Path, dst_dir: Path, prefix: str = "") -> None:
        try:
            entries = sorted(src_dir.iterdir(), key=lambda e: (e.is_file(), e.name))
        except Exception as exc:
            result["failed"][prefix or str(src_dir)] = str(exc)
            return
        for entry in entries:
            if _skip_name(entry.name):
                continue
            rel = f"{prefix}{entry.name}"
            target = dst_dir / entry.name
            try:
                if entry.is_dir():
                    if target.exists() and not target.is_dir():
                        result["skipped"].append(rel)
                        continue
                    target.mkdir(parents=True, exist_ok=True)
                    _walk(entry, target, rel + "/")
                    if move:
                        try:
                            if not any(entry.iterdir()):
                                entry.rmdir()
                        except OSError:
                            pass
                    continue
                if target.exists():
                    result["skipped"].append(rel)
                    continue
                if progress_cb:
                    progress_cb(f"正在迁移：{rel}")
                if move:
                    shutil.move(str(entry), str(target))
                else:
                    shutil.copy2(str(entry), str(target))
                result["moved"].append(rel)
            except Exception as exc:
                result["failed"][rel] = str(exc)
                if progress_cb:
                    progress_cb(f"迁移 {rel} 失败：{exc}")

    _walk(src_p, dst_p)
    return result


# ---------------------------------------------------------------------------
# 模型清单
# ---------------------------------------------------------------------------
WHISPER_MODELS = {
    "large-v3-turbo": "mobiuslabsgmbh/faster-whisper-large-v3-turbo",
    "medium": "Systran/faster-whisper-medium",
    "small": "Systran/faster-whisper-small",
}
NLLB_REPO = "JustFrederik/nllb-200-distilled-600M-ct2-int8"
# 翻译后端：nllb = NLLB-200 多语种；opus = OPUS-MT 中英快速模式（仅 en<->zh）
TRANSLATION_ENGINES = {
    "nllb": "NLLB-200（多语种）",
    "opus": "OPUS-MT（中英快速）",
}
OPUS_MT_REPOS = {
    ("en", "zh"): "Zoowr/opus-mt-en-zh-ct2-int8",
    ("zh", "en"): "jiangzhuo9357/opus-mt-zh-en-ct2",
}
# 兼容别名（默认用 en->zh 仓库）
OPUS_MT_REPO = OPUS_MT_REPOS[("en", "zh")]

# ---------------------------------------------------------------------------
# 语言
# ---------------------------------------------------------------------------
# Whisper 语言代码 -> NLLB-200 语言代码
WHISPER_TO_NLLB = {
    "en": "eng_Latn",
    "zh": "zho_Hans",
    "ja": "jpn_Jpan",
    "ko": "kor_Hang",
    "fr": "fra_Latn",
    "de": "deu_Latn",
    "es": "spa_Latn",
    "ru": "rus_Cyrl",
    "pt": "por_Latn",
    "it": "ita_Latn",
    "ar": "arb_Arab",
    "hi": "hin_Deva",
    "th": "tha_Thai",
    "vi": "vie_Latn",
    "id": "ind_Latn",
    "ms": "zsm_Latn",
    "tr": "tur_Latn",
    "nl": "nld_Latn",
    "pl": "pol_Latn",
    "uk": "ukr_Cyrl",
    "cs": "ces_Latn",
    "sv": "swe_Latn",
    "da": "dan_Latn",
    "fi": "fin_Latn",
    "no": "nob_Latn",
    "el": "ell_Grek",
    "he": "heb_Hebr",
    "fa": "pes_Arab",
}

# 目标语言下拉：显示名 -> (NLLB 代码, 对应 Whisper 代码)
TARGET_LANGUAGES = {
    "中文（简体）": ("zho_Hans", "zh"),
    "中文（繁体）": ("zho_Hant", "zh"),
    "English": ("eng_Latn", "en"),
    "日本語": ("jpn_Jpan", "ja"),
    "한국어": ("kor_Hang", "ko"),
    "Français": ("fra_Latn", "fr"),
    "Deutsch": ("deu_Latn", "de"),
    "Español": ("spa_Latn", "es"),
    "Русский": ("rus_Cyrl", "ru"),
}

# 源语言下拉：显示名 -> Whisper 代码；None 表示自动检测
SOURCE_LANGUAGES: dict[str, str | None] = {
    "自动检测": None,
    "English": "en",
    "中文": "zh",
    "日本語": "ja",
    "한국어": "ko",
    "Français": "fr",
    "Deutsch": "de",
    "Español": "es",
    "Русский": "ru",
}

# 能映射到 NLLB 的源语言（自动检测到列表外的语言时，用兜底策略处理）
NLLB_TO_WHISPER = {v: k for k, v in WHISPER_TO_NLLB.items()}

# ---------------------------------------------------------------------------
# 默认设置
# ---------------------------------------------------------------------------
DEFAULT_SETTINGS: dict = {
    "audio_source": "system",        # 兼容旧版：根据音频开关推导（system | mic | both | none）
    "audio_system_enabled": True,    # 系统音源开关（采集系统输出声音）
    "audio_mic_enabled": False,      # 麦克风音源开关（采集麦克风输入）
    "system_device": None,           # 系统音源设备（loopback 输出设备名；None=跟随系统默认输出）
    "mic_device": None,              # 麦克风设备名（None=系统默认输入）
    "translation_enabled": True,     # 实时翻译开关（关闭后仅显示识别原文；运行中可切换）
    "translation_engine": "nllb",    # 翻译后端：nllb（NLLB-200 多语种）| opus（OPUS-MT 中英快速）
    "whisper_model": "large-v3-turbo",
    "source_lang": "自动检测",
    "target_lang": "中文（简体）",
    "vad_silence_ms": 600,           # VAD 静音容忍：连续静音超过它判为“句子结束”
    "merge_gap_ms": 0,               # 句子合并窗口：句末停顿在它之内又说话就并成同一句（0=不合并）
    "partial_interval_ms": 900,      # 部分结果刷新间隔
    "max_segment_s": 25.0,           # 最长单句（超过则强制切句）
    "long_segment_grace_s": 12.0,    # 长句收尾：说话超过该时长后改用更短的静音阈值（0=关闭）
    "long_segment_silence_ms": 300,  # 长句收尾静音阈值：长句在自然短停顿处收尾，替代到 max_segment_s 硬切
    # 候选长句的完整句前缀拆分（音频级切分：已确认的前缀先发 final，剩余音频继续候选）
    "sentence_split_enabled": True,       # 是否启用候选长句的句界拆分（关闭=旧行为：整段等 VAD 收尾）
    "sentence_split_min_audio_s": 1.8,    # 候选累计音频至少这么长才考虑拆分
    "sentence_split_min_prefix_s": 0.6,   # 硬下限：前缀音频至少这么长（避免切出碎片）
    "sentence_split_min_remain_s": 0.25,  # 句末之后至少还要有这么多剩余音频才切
    "sentence_split_min_chars": 8,        # 单句完整句去标点后至少多少个字母/数字（太短的语气词不单独成句）
    "sentence_split_target_s": 5.0,       # 前缀（完整句累计）达到该时长即可在最新句界切开（整句、长度适中）
    "sentence_split_target_chars": 40,    # 或前缀实质字符数达到该值即可切开（中文按字、英文按字母数字）
    "sentence_split_max_s": 12.0,         # 超过该时长且已有句界则强制在最新句界切（兜底）
    "sentence_split_cooldown_s": 1.5,     # 每次拆分后，剩余候选至少再积累这么长音频才允许再拆
    "device": "auto",                # auto | cuda | cpu
    "beam_size": 3,                  # 最终结果 beam
    "overlay_font_size": 26,
    "overlay_opacity": 0.72,           # 字幕条背景不透明度
    "overlay_text_opacity": 1.0,       # 字幕条文字不透明度（默认 100%，保证可读性）
    "overlay_lines": 2,              # 字幕条显示最近几行（不含当前部分结果）
    "overlay_show_source": True,     # 字幕条是否显示原文
    "overlay_locked": True,          # 字幕条锁定（锁定=点击穿透、不可拖动；解锁后可拖动位置）
    "overlay_visible": False,
    "overlay_text_color": "#FFFFFF", # 译文文字颜色（参考音乐软件歌词配色）
    "overlay_source_color": "#A9BAC4",  # 原文文字颜色
    "overlay_width_ratio": 0.86,     # 字幕条宽度占屏幕可用宽度的比例（尽量不换行）
    "overlay_pos_x": None,           # 用户拖动后的左上角 x（None=底部居中）
    "overlay_pos_y": None,           # 用户拖动后的左上角 y
    "show_timestamp": False,
    "record_dir": "",                # 录音保存目录（空 = 默认 <程序目录>/record）
    # 全局快捷键（QKeySequence 便携格式字符串，如 "Ctrl+Alt+S"；空 = 未设置）
    "hotkey_toggle_run": "",         # 开始 / 停止
    "hotkey_toggle_record": "",      # 开始录音 / 结束录音
    "hotkey_toggle_overlay": "",     # 显示 / 隐藏字幕条
    "hotkey_toggle_translate": "",   # 实时翻译开关
}


def record_dir() -> Path:
    """录音/字幕记录保存目录：设置 record_dir 优先，否则 <数据目录>/record（即程序目录下 record/）。"""
    try:
        settings = load_settings()
        custom = str(settings.get("record_dir") or "").strip()
        if custom:
            return Path(custom)
    except Exception:
        pass
    return DATA_DIR / "record"


# ---- HuggingFace 镜像配置 ---------------------------------------------------
HF_DEFAULT_ENDPOINT = "https://huggingface.co"
HF_BUILTIN_MIRROR = "https://hf-mirror.com"
# 镜像配置文件（程序目录下；用户可追加镜像地址，一行一个，# 开头为注释）
MIRRORS_FILE_NAME = "huggingface_mirrors.txt"

def mirrors_file() -> Path:
    """镜像配置文件路径（程序目录下）。"""
    return DATA_DIR / MIRRORS_FILE_NAME


def ensure_mirrors_file() -> Path:
    """确保镜像配置文件存在：不存在时生成带内置镜像的模板（不覆盖用户已有内容）。"""
    p = mirrors_file()
    try:
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            lines = [
                "# HuggingFace 镜像网站配置（一行一个，按顺序尝试；# 开头为注释）",
                "# 官方站 https://huggingface.co 无法访问时，会自动尝试下面的镜像下载模型。",
                "# 下载时程序先试官方站，失败再依次尝试这里列出的镜像。",
                "# 用户可自行在文件末尾追加镜像，例如： https://mirror.example.com",
                f"{HF_BUILTIN_MIRROR}",
                "",
            ]
            p.write_text("\n".join(lines), encoding="utf-8")
    except Exception:
        pass
    return p


def mirror_endpoints() -> list[str]:
    """读取镜像列表（不含官方站）。

    顺序：配置文件里列出的（若文件不存在则用内置镜像），去重、去尾斜杠；
    只有以 http:// 或 https:// 开头的行才有效。
    """
    out: list[str] = []
    p = mirrors_file()
    try:
        text = p.read_text(encoding="utf-8") if p.exists() else HF_BUILTIN_MIRROR
    except Exception:
        text = HF_BUILTIN_MIRROR
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        if not (s.startswith("http://") or s.startswith("https://")):
            continue
        s = s.rstrip("/")
        if s == HF_DEFAULT_ENDPOINT or s in out:
            continue
        out.append(s)
    if not out:
        out.append(HF_BUILTIN_MIRROR)
    return out


# 运行时记住「最近一次成功下载使用的站点」：一旦官方站失败并镜像成功，后续下载
# （例如第二个模型/NLLB）优先直接用该镜像，不再每个模型都先卡官方站等超时。
# 放在模块级而不用 settings.json：进程内有效，重启后重新从官方站开始探测。
_PREFERRED_ENDPOINT: str | None = None


def preferred_endpoint() -> str | None:
    """当前优先使用的站点（None 表示还没探测过，按官方站优先）。"""
    return _PREFERRED_ENDPOINT


def remember_working_endpoint(endpoint: str | None) -> None:
    """记录最近一次成功下载使用的站点（官方站/镜像）。"""
    global _PREFERRED_ENDPOINT
    if endpoint:
        _PREFERRED_ENDPOINT = str(endpoint).rstrip("/")


def reset_preferred_endpoint() -> None:
    """清除记住的站点（测试/重新探测用）。"""
    global _PREFERRED_ENDPOINT
    _PREFERRED_ENDPOINT = None


def download_endpoints() -> list[str]:
    """下载模型的站点尝试顺序。

    - 若之前已有站点成功下载（preferred），把它放第一位；其余站点（官方站 + 镜像列表）
      按「镜像列表中该站点之后/之前的顺序」补齐，保证该站点失败时还能回退到其它站点。
    - 否则默认：官方站在前（None 表示默认），随后是镜像列表。
    """
    mirrors = mirror_endpoints()
    all_eps = [HF_DEFAULT_ENDPOINT] + mirrors
    pref = _PREFERRED_ENDPOINT
    if pref and pref in all_eps:
        return [pref] + [e for e in all_eps if e != pref]
    if pref:
        # 记住的镜像已从配置文件删掉：仍优先试一次，再按原顺序回退
        return [pref] + all_eps
    return all_eps


# ---- 软件元信息（关于页面 / 版本号）--------------------------------------
APP_VERSION = _pkg_version
APP_DESCRIPTION = "LocalLiveSub — 本地 AI 实时字幕 / 实时翻译桌面应用：音频采集 → VAD 断句 → Whisper 语音识别 → NLLB / OPUS-MT 翻译 → 悬浮字幕条 / 字幕记录导出，全程离线。"
AUTHOR_NAME = "wioponsen"
AUTHOR_EMAIL = "wioponsen@gmail.com"
AUTHOR_HOMEPAGE = "https://github.com/wioponsen/LocalLiveSub"
# 致谢：使用的开源项目（名称, 用途/许可说明）
OPEN_SOURCE_CREDITS: list[tuple[str, str]] = [
    ("faster-whisper / CTranslate2", "语音识别与翻译推理引擎（MIT）"),
    ("OpenAI Whisper（large-v3-turbo 等模型）", "语音识别模型（MIT）"),
    ("NLLB-200（Meta AI）", "多语翻译模型（CC-BY-NC 4.0）"),
    ("OPUS-MT（Helsinki-NLP）", "中英快速翻译模型（Apache-2.0）"),
    ("Silero VAD", "语音活动检测（MIT）"),
    ("ONNX Runtime", "VAD 推理运行时（MIT）"),
    ("PySide6 / Qt for Python", "桌面界面（LGPL-3.0）"),
    ("PyAudioWPatch", "WASAPI loopback 系统声音采集（MIT）"),
    ("python-sounddevice", "麦克风采集（MIT）"),
    ("SentencePiece", "NLLB / OPUS-MT 分词（Apache-2.0）"),
    ("Hugging Face Hub", "模型下载（Apache-2.0）"),
    ("NumPy", "数值计算（BSD-3-Clause）"),
    ("SQLite", "字幕记录存储（Public Domain）"),
]


def ensure_dirs() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    ensure_mirrors_file()


def load_settings() -> dict:
    """读取设置，缺失项用默认值补齐（兼容旧版 audio_source 设置）。"""
    settings = dict(DEFAULT_SETTINGS)
    try:
        if SETTINGS_PATH.exists():
            stored = json.loads(SETTINGS_PATH.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                settings.update({k: v for k, v in stored.items() if k in DEFAULT_SETTINGS})
                # 旧版设置只有 audio_source（system/mic/both），没有两个开关：
                # 老用户如果选过 mic / both，要保留其选择，不能直接落到默认（仅系统音源）
                if "audio_system_enabled" not in stored and "audio_mic_enabled" not in stored:
                    legacy = str(stored.get("audio_source") or "system")
                    settings["audio_system_enabled"] = legacy in ("system", "both")
                    settings["audio_mic_enabled"] = legacy in ("mic", "both")
                # 旧版默认最长单句 20s（只有硬切）；升级到新默认 25s + 长句收尾。
                # 只有用户没主动改过（仍是旧默认 20.0）且还没有新键时才迁移，保留自定义值。
                if (float(stored.get("max_segment_s", 20.0) or 20.0) == 20.0
                        and "long_segment_grace_s" not in stored
                        and "long_segment_silence_ms" not in stored):
                    settings["max_segment_s"] = 25.0
    except Exception:
        pass
    return settings


def audio_kind(settings: dict | None = None) -> str:
    """根据两个音频开关计算采集类型：system | mic | both | none。"""
    s = settings if settings is not None else load_settings()
    sys_on = bool(s.get("audio_system_enabled", False))
    mic_on = bool(s.get("audio_mic_enabled", False))
    if sys_on and mic_on:
        return "both"
    if sys_on:
        return "system"
    if mic_on:
        return "mic"
    return "none"


def save_settings(settings: dict) -> None:
    ensure_dirs()
    filtered = {k: v for k, v in settings.items() if k in DEFAULT_SETTINGS}
    try:
        SETTINGS_PATH.write_text(
            json.dumps(filtered, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        pass
