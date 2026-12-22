"""核心管线：采集 → VAD 断句 → ASR（partial/final）→ 翻译 → 回调节点。

线程模型（每个来源独立组句，互不干扰）：
    capture threads ──▶ Segmenter thread ──▶ asr_q ──▶ ASR worker thread
                                                    └─▶ translate_q ──▶ Translate worker
回调直接调用 AppController 的 _on_* 方法（内部用 Qt signal emit，跨线程安全）。
"""
from __future__ import annotations

import logging
import queue
import re
import threading
import time
from dataclasses import dataclass, field

import numpy as np

from .. import config
from ..asr.whisper_engine import WhisperEngine
from ..audio.capture import FRAME_SAMPLES, SAMPLE_RATE, AudioSources
from ..audio.vad import SileroVad
from ..translate.nllb import NllbTranslator
from ..translate.opus_mt import OpusTranslator, opus_direction
from ..storage.store import EXPORTERS
from .download import DownloadCancelled
from .models import SubtitleSegment
from .recorder import AudioRecorder, new_session_dir

log = logging.getLogger(__name__)


def _rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x)) + 1e-12))


# ---- 候选长句的“完整句界”拆分 -----------------------------------------------
# 说明：这里做的是【音频级切分】。partial 识别返回句子/词级时间戳后，如果候选
# 长句里前面已经出现完整句子（句末标点 + 有实质内容 + 持续时间达标），就把
# 当前累积音频按句子结束时刻切开：
#   - 前缀音频（已确认的完整句子）作为 prefix final 发出，后续翻译/落库/界面
#     按普通 final 处理；
#   - 剩余音频（同一 utt 里还没说完的部分）通过 _Segmenter 的 split 事件接回
#     新候选，用新的 utt_id 继续接收新的音频帧并继续 partial/final。
# 这样最终识别只处理剩余音频，不需要“整段重识别后再从文本剥离前缀”，也就
# 不会因为最终识别改写前缀而出现重复/残缺。
_SENT_END_CHARS = ".!?。！？…；;"
_CLOSERS = "\"\'”’)]}》」』】"
_OPENERS = "\"\'“‘（(《「『【[{"


def _is_cjk(ch: str) -> bool:
    o = ord(ch)
    return (0x4E00 <= o <= 0x9FFF or 0x3400 <= o <= 0x4DBF
            or 0x3040 <= o <= 0x30FF or 0xAC00 <= o <= 0xD7AF)


def _is_cjk_dominant(text: str) -> bool:
    """文本是否以 CJK 字符为主（中文/日文/韩文）。"""
    alnum = [ch for ch in (text or "") if ch.isalnum()]
    if not alnum:
        return False
    return sum(1 for ch in alnum if _is_cjk(ch)) * 2 >= len(alnum)


def _join_segment_texts(texts: list[str]) -> str:
    """拼接 ASR 分段文本：CJK 之间不加空格（中文/日文通常无空格），其余加空格。"""
    out = ""
    for raw in texts:
        t = (raw or "").strip()
        if not t:
            continue
        if out and not (_is_cjk(out[-1]) or _is_cjk(t[0])):
            out += " "
        out += t
    return out


def _split_complete_sentences(text: str, min_chars: int = 8) -> list[str]:
    """把一段候选文本切成“已完整的句子前缀”（不含最后一个未完成的尾巴）列表。

    - 以句末标点（. ! ? 。 ！ ？ … ; ；）为句界，并允许紧跟右引号/右括号；
    - 句末标点后若还有未结束的文本，不把最后一段算进来（只有完整句）；
    - 太短（去标点后 < min_chars 个字母数字）视为语气词/残片，不切；
    - 小数点/版本号/省略号由标点后是否跟空白/结束、以及是否连续标点处理。
    """
    s = (text or "").strip()
    if not s:
        return []
    cuts: list[int] = []
    n = len(s)
    i = 0
    while i < n:
        ch = s[i]
        if ch in _SENT_END_CHARS:
            # 连续标点（... / !? / 。。 / …）整体当作一个句末
            j = i
            while j + 1 < n and s[j + 1] in _SENT_END_CHARS:
                j += 1
            k = j + 1
            # 紧跟的右引号/右括号
            while k < n and s[k] in _CLOSERS:
                k += 1
            # 句末之后必须是结尾、空白、CJK 字符（中文句子通常不加空格），或下一个
            # 句子的开头引号/括号。像 3.14 这种“标点后紧跟字母数字”的不算句界。
            if k >= n or s[k].isspace() or _is_cjk(s[k]) or s[k] in _OPENERS:
                cuts.append(k)
                i = k
                continue
            i = k
            continue
        i += 1
    out: list[str] = []
    start = 0
    for c in cuts:
        piece = s[start:c].strip()
        # 去掉标点后看实质内容长度：英文字符按 1、CJK 字符按 1（min_chars=8
        # 对英文约 1–2 个短词，对中文约 8 个汉字；太短的语气词不切）
        core = [x for x in piece if x.isalnum()]
        if len(core) >= min_chars:
            out.append(piece)
            start = c
    return out


def _sentence_boundaries(text: str, min_chars: int = 8) -> list[tuple[int, str]]:
    """返回文本中的“完整句边界”：[(句子结束处的字符下标, 该句文本), ...]。

    与 `_split_complete_sentences` 相同的句界规则，但保留下标，供上层计算
    “前缀到该边界为止”的全文/时长，并判断后面是否还有剩余（下一句已经开始）。
    """
    s = (text or "").strip()
    if not s:
        return []
    cuts: list[int] = []
    n = len(s)
    i = 0
    while i < n:
        ch = s[i]
        if ch in _SENT_END_CHARS:
            j = i
            while j + 1 < n and s[j + 1] in _SENT_END_CHARS:
                j += 1
            k = j + 1
            while k < n and s[k] in _CLOSERS:
                k += 1
            if k >= n or s[k].isspace() or _is_cjk(s[k]) or s[k] in _OPENERS:
                cuts.append(k)
                i = k
                continue
            i = k
            continue
        i += 1
    out: list[tuple[int, str]] = []
    start = 0
    for c in cuts:
        piece = s[start:c].strip()
        core = [x for x in piece if x.isalnum()]
        if len(core) >= min_chars:
            out.append((c, piece))
            start = c
    return out


def _alnum_len(text: str) -> int:
    """实质字符数（字母/数字/CJK），用于判断句子长短。"""
    return sum(1 for ch in (text or "") if ch.isalnum())


@dataclass
class _Utterance:
    """一个来源当前正在累积的语音段。"""

    seg_id: int
    source: str
    audio: list[np.ndarray] = field(default_factory=list)
    t_start: float = 0.0                 # 该段开始时的 mono 时间
    last_voice_t: float = 0.0            # 最后一次检测到语音的 mono 时间
    last_partial_t: float = 0.0          # 上次触发部分结果的时间
    last_partial_text: str = ""
    asr_lang: str | None = None

    def duration(self) -> float:
        return sum(a.size for a in self.audio) / SAMPLE_RATE

    def concat(self) -> np.ndarray:
        if not self.audio:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(self.audio)


class _SourceSeg:
    """单个来源的 VAD 状态机状态（每个来源独立，互不干扰）。"""

    def __init__(self) -> None:
        self.vad = SileroVad(threshold=0.5)
        self.speech_run = 0            # 连续语音帧数
        self.silence_run = 0           # 连续非语音帧数
        self.pending_head: list[np.ndarray] = []
        self.utt: _Utterance | None = None
        # 合并等待窗口：刚结束的语音段暂存在 held 里，等一小段时间看有没有后续语音
        self.held: "_Held | None" = None


class _Held:
    """合并等待窗口里暂存的语音段。"""

    __slots__ = ("seg_id", "t_start", "t_end", "audio", "idle_since")

    def __init__(self, seg_id: int, t_start: float, t_end: float, audio: np.ndarray, idle_since: float):
        self.seg_id = seg_id
        self.t_start = t_start
        self.t_end = t_end
        self.audio = audio
        self.idle_since = idle_since


class _Segmenter(threading.Thread):
    """消费音频帧，按来源维护 VAD 状态机，产出识别任务。

    任务格式 (kind, utt_seg_id, source, t_start, t_end, audio, is_final)

    长句合并（merge_gap_ms > 0）：VAD 在自然说话的换气/逗号停顿稍长于
    `vad_silence_ms` 时就会切句。被切下的语音段先暂存进“合并等待窗口”，
    若窗口内又能检测到语音，就把它和后续语音拼回同一段（同一个 seg_id）；
    窗口到期仍无后续语音，才把该段作为 final 发出。

    长句收尾（long_segment_grace_s > 0）：一句话连续说到该时长后，改用更短的
    `long_segment_silence_ms`（默认 300ms）判定句末——在接下来的自然短停顿处收尾，
    不必等到 max_segment_s 被硬切（硬切会截断单词/句子）。
    """

    def __init__(self, pipeline: "Pipeline", frame_q: "queue.Queue[tuple[str, np.ndarray]]") -> None:
        super().__init__(daemon=True, name="segmenter")
        self.p = pipeline
        self.frame_q = frame_q
        self._stop_evt = threading.Event()
        self.sources: dict[str, _SourceSeg] = {}
        self._seg_counter = 0
        # 来自 ASR worker 的“句界拆分”事件：每条为
        #   (source, utt_id, cut_samples, prefix_text, prefix_lang)
        # 因为 Segmenter 是唯一持有 VAD/音频帧状态的线程，拆分必须在它线程里做，
        # 避免和正在收帧的 utt 竞争。事件只由 ASR 线程写入。
        self._split_events: list[tuple[str, int, int, str, str]] = []
        self._split_lock = threading.Lock()

    def stop(self) -> None:
        self._stop_evt.set()

    def push_split(self, source: str, utt_id: int, cut_samples: int,
                   prefix_text: str = "", prefix_lang: str = "") -> None:
        """ASR worker 请求：把 source 的 utt_id 在当前候选里切掉前 cut_samples 个采样。"""
        if cut_samples <= 0:
            return
        with self._split_lock:
            # 同一 utt 只保留最新（更大）的切分请求
            self._split_events = [e for e in self._split_events if not (e[0] == source and e[1] == utt_id)]
            self._split_events.append((source, utt_id, int(cut_samples), prefix_text, prefix_lang))

    def _apply_splits(self, now: float) -> bool:
        """在 Segmenter 线程里处理挂起的切分事件。返回是否有事件被消费。

        同一 utt 若在消费前又触发了更靠后的切分（ASR worker 的 partial 快于
        本线程的轮询），只保留最新一条（切得最远、文本最新）；如果连续切了
        两次，第一刀切出的新 utt 不会再有事件（新 utt 还没被 ASR 识别过）。
        """
        with self._split_lock:
            if not self._split_events:
                return False
            events = self._split_events
            self._split_events = []
        last_for: dict[tuple[str, int], tuple] = {}
        for ev in events:
            last_for[(ev[0], ev[1])] = ev
        changed = False
        for ev in events:
            source, utt_id, cut_samples, prefix_text, prefix_lang = ev
            if last_for.get((source, utt_id)) is not ev:
                continue
            st = self.sources.get(source)
            if st is None or st.utt is None or st.utt.seg_id != utt_id:
                # utt 已经自然结束/被别的切分替换：忽略这个迟到请求。
                # 但前缀 final 已由 ASR worker 发出；若自然 final（整段音频）
                # 已在队列里，标记该 utt 需要剥离已确认前缀，避免重复字幕。
                self.p._on_split_not_applied(source, utt_id, prefix_text)
                continue
            utt = st.utt
            total = sum(a.size for a in utt.audio)
            if cut_samples <= 0 or cut_samples >= total:
                continue
            if st.held is not None:
                continue
            cut_t = utt.t_start + cut_samples / SAMPLE_RATE
            # 剩余音频清单（支持跨帧边界切割；样本数不丢不错位）
            remain: list[np.ndarray] = []
            left = int(cut_samples)
            for a in utt.audio:
                if left >= a.size:
                    left -= a.size
                    continue
                if left > 0:
                    remain.append(a[left:].copy())
                    left = 0
                else:
                    remain.append(a)
            if not remain:
                continue
            new_id = self._new_seg_id()
            new_utt = _Utterance(
                seg_id=new_id, source=source, t_start=cut_t,
                last_voice_t=utt.last_voice_t, last_partial_t=now,
                last_partial_text="", asr_lang=utt.asr_lang,
            )
            new_utt.audio = remain
            st.utt = new_utt
            st.silence_run = 0
            st.speech_run = 0
            st.pending_head = []
            self.p._on_utterance_split(source, utt_id, new_id, new_utt.t_start, now,
                                       new_utt.concat(), prefix_text, prefix_lang)
            # 立即触发新候选的第一次 partial：否则要等 partial_interval 才排队，
            # 加上识别耗时，候选会停住一段时间后突然整段冒出来（用户看到的“卡一下”）。
            # 剩余音频已完整保存在 new_utt.audio 里，这里直接入队；ASR worker 的
            # partial 队列只保留最新，不会重复积压。
            if new_utt.duration() >= 0.35:
                self.p._enqueue_asr("partial", new_id, source, new_utt.t_start,
                                    new_utt.t_start + new_utt.duration(),
                                    new_utt.concat(), False)
            changed = True
        return changed

    def _state(self, source: str) -> _SourceSeg:
        st = self.sources.get(source)
        if st is None:
            st = _SourceSeg()
            self.sources[source] = st
        return st

    def _new_seg_id(self) -> int:
        self._seg_counter += 1
        return self._seg_counter

    def reset(self) -> None:
        """停止/重新开始时复位计数器与状态，避免复用旧 utt id。"""
        self.sources.clear()
        self._seg_counter = 0
        with self._split_lock:
            self._split_events = []

    def run(self) -> None:
        hangover = 2                  # 语音开始前允许的少量非语音（防抖）

        while not self._stop_evt.is_set():
            # 每次迭代都重新取值：运行中调滑块可立即生效
            settings = self.p.settings
            silence_frames = max(1, int(settings.get("vad_silence_ms", 600)) // 30)
            max_frames = int(settings.get("max_segment_s", 25.0) * 1000 / 30)
            merge_ms = max(0, int(settings.get("merge_gap_ms", 0)))
            partial_interval = settings.get("partial_interval_ms", 900) / 1000.0
            grace_after_frames = int(float(settings.get("long_segment_grace_s", 12.0) or 0) * 1000 / 30)
            grace_silence_frames = max(1, int(settings.get("long_segment_silence_ms", 300) or 300) // 30)
            try:
                source, frame = self.frame_q.get(timeout=0.05)
            except queue.Empty:
                now = time.monotonic()
                self._apply_splits(now)
                self._expire_idle(now, merge_ms)
                self._tick_held(now, merge_ms)
                continue
            now = time.monotonic()
            self._apply_splits(now)
            st = self._state(source)
            is_speech = st.vad.is_speech(frame)

            if st.utt is None:
                if is_speech:
                    st.speech_run += 1
                    st.pending_head.append(frame)
                    # 合并窗口内又有语音：把暂存段接回来，继续同一段
                    if st.held is not None and merge_ms > 0 and st.speech_run >= 2:
                        h = st.held
                        st.held = None
                        st.utt = _Utterance(
                            seg_id=h.seg_id, source=source, t_start=h.t_start,
                            last_voice_t=now, last_partial_t=now,
                        )
                        st.utt.audio.append(h.audio)
                        # 补上停顿间隔的静音（保持时间轴一致），再接当前挂起帧
                        gap_s = max(0.0, now - h.t_end)
                        if gap_s > 0:
                            st.utt.audio.append(np.zeros(int(gap_s * SAMPLE_RATE), dtype=np.float32))
                        st.utt.audio.extend(st.pending_head)
                        st.pending_head = []
                        st.speech_run = 0
                        st.silence_run = 0
                        continue
                    if st.speech_run >= 2:
                        # 开始新语音段：把之前挂起的少量帧补到段首
                        st.utt = _Utterance(
                            seg_id=self._new_seg_id(), source=source, t_start=now,
                            last_voice_t=now, last_partial_t=now,
                        )
                        st.utt.audio.extend(st.pending_head)
                        st.pending_head = []
                        st.speech_run = 0
                        st.silence_run = 0
                else:
                    st.speech_run = 0
                    if st.pending_head:
                        # 防抖：只保留最近 hangover 帧
                        st.pending_head = st.pending_head[-hangover:]
                self._tick_held(now, merge_ms)
                continue

            # 已在语音段内
            st.utt.audio.append(frame)
            if is_speech:
                st.utt.last_voice_t = now
                st.silence_run = 0
            else:
                st.silence_run += 1

            # 超过最长单句：强制结束（发 final）
            total_frames = sum(a.size for a in st.utt.audio) // FRAME_SAMPLES
            if total_frames >= max_frames:
                self._finish(st, source, now)
                self._tick_held(now, merge_ms)
                continue

            # 静音足够长：句子结束 → 进入合并窗口（或直接 final）
            # 长句（已连续超过 long_segment_grace_s）改用更短的静音阈值，在自然短停顿处收尾
            need_silence = silence_frames
            if grace_after_frames > 0 and total_frames >= grace_after_frames:
                need_silence = min(silence_frames, grace_silence_frames)
            if st.silence_run >= need_silence:
                self._end_utterance(st, source, now, merge_ms)
                self._tick_held(now, merge_ms)
                continue

            # 部分结果
            if st.utt.duration() >= 0.5 and (now - st.utt.last_partial_t) >= partial_interval:
                st.utt.last_partial_t = now
                self.p._enqueue_asr("partial", st.utt.seg_id, source, st.utt.t_start,
                                    st.utt.t_start + st.utt.duration(),
                                    st.utt.concat(), False)

    # -- 语音段收尾 / 合并窗口 ------------------------------------------------
    def _expire_idle(self, now: float, merge_ms: int) -> None:
        """没有新音频帧（采集暂停/音频流尾部）时，把已经说完的语音段收尾。"""
        self._apply_splits(now)
        for source, st in list(self.sources.items()):
            utt = st.utt
            if utt is None:
                continue
            if utt.duration() >= 0.35 and (now - utt.last_voice_t) >= 0.6:
                self._end_utterance(st, source, now, merge_ms)

    def _end_utterance(self, st: _SourceSeg, source: str, now: float, merge_ms: int) -> None:
        """VAD 判定一句结束：有合并窗口则暂存，否则立即发 final。"""
        self._apply_splits(now)
        if st.utt is not None and st.utt.duration() >= 0.35:
            if merge_ms > 0:
                # 合并窗口从【最后一个语音帧】起算：静音已经走过 silence_frames 帧，
                # 这部分时间同样属于“句间停顿”，不能再重复计时。
                # 见 run() 里：_tick_held 用 idle_since=last_voice_t 计时。
                st.held = _Held(st.utt.seg_id, st.utt.t_start, now, st.utt.concat(), st.utt.last_voice_t)
            else:
                self.p._enqueue_asr("final", st.utt.seg_id, source, st.utt.t_start,
                                    st.utt.t_start + st.utt.duration(),
                                    st.utt.concat(), True)
        st.utt = None
        st.silence_run = 0
        st.speech_run = 0
        st.pending_head = []

    def _tick_held(self, now: float, merge_ms: int) -> None:
        """合并等待窗口到期：把暂存段作为 final 发出。"""
        if merge_ms <= 0:
            return
        for source, st in self.sources.items():
            h = st.held
            if h is None:
                continue
            if (now - h.idle_since) * 1000.0 >= merge_ms:
                if h.audio.size >= int(0.35 * SAMPLE_RATE):
                    # t_end 用最后一段实际语音的结束时刻
                    t_end = h.t_start + h.audio.size / SAMPLE_RATE
                    self.p._enqueue_asr("final", h.seg_id, source, h.t_start, t_end, h.audio, True)
                st.held = None

    def _finish(self, st: _SourceSeg, source: str, now: float) -> None:
        """立即把当前语音段作为 final 发出（最长单句强制结束）。"""
        self._apply_splits(now)
        if st.utt is not None and st.utt.duration() >= 0.35:
            self.p._enqueue_asr("final", st.utt.seg_id, source, st.utt.t_start,
                                st.utt.t_start + st.utt.duration(),
                                st.utt.concat(), True)
        st.utt = None
        st.silence_run = 0
        st.speech_run = 0
        st.pending_head = []


class Pipeline:
    """一次会话的完整后台处理管线。"""

    def __init__(self, settings: dict, store, callbacks) -> None:
        self.settings = dict(settings)
        self.store = store
        self.cb = callbacks
        # 注意命名：Pipeline 的线程属性 _threads 会被 Thread.join() 内部读取，
        # 因此这里不能用普通 list 叫 _threads（join 会遍历它并调用 item.join() 的
        # 内部 tstate lock 的 __call__）。用 _workers 保存后台线程。
        self._stop_evt = threading.Event()
        # 任务队列（配合 Condition）：final 优先，partial 只保留每个语音段最新一条
        self._jobs: list[tuple] = []                 # final 任务（FIFO）
        self._partial_jobs: dict[int, tuple] = {}     # utt_id -> 最新 partial 任务
        self._jobs_cv = threading.Condition()
        # 翻译任务：final 按 FIFO 排队（不丢）；partial 只保留每个语音段最新一条
        self._tr_finals: list[dict] = []
        self._tr_partials: dict[int, dict] = {}      # utt_id -> 最新 partial 翻译任务
        self._tr_cv = threading.Condition()
        self._tr_seq = 0                              # partial 任务版本号（后入队更大）
        self._tr_partial_seq: dict[int, int] = {}     # utt_id -> 已推送/入队的最新 partial 版本
        self._tr_emitted_seq: dict[int, int] = {}     # utt_id -> 已推给界面的 partial 译文版本
        self._workers: list[threading.Thread] = []
        self._sources = AudioSources()
        self._segmenter: _Segmenter | None = None
        self._whisper = WhisperEngine()
        self._translator = NllbTranslator()
        self._translator_engine_loaded: str | None = None
        self._running = False
        self._session_id = 0
        self._t0 = 0.0
        self._cancelled: set[int] = set()          # 已结束的 utt seg id（丢弃迟到的 partial）
        # 每个 utt 已确认（已发 prefix final）的前缀信息：utt_id -> (samples, text, lang)
        # ASR worker 收到下一版 partial 时据此去掉前缀，避免重复识别/重复显示前缀文本
        self._utt_prefix: dict[int, tuple[int, str, str]] = {}
        # 统计：被拆成 prefix final 的片段数（测试/诊断用）
        self._prefix_final_count = 0
        # 正在/已经由自然 final 结束的 utt（ASR worker 内维护）：防止最终识别
        # 排队后，迟到的 partial 再把前缀拆出来造成重复字幕
        self._finalising: set[int] = set()
        # 切分事件未落地（utt 已自然结束）但前缀 final 已发出：下一个该 utt 的
        # 自然 final 需要剥掉这段前缀（防止重复）后再展示/落库
        self._strip_final_prefix: dict[int, str] = {}
        self._session_lock = threading.Lock()
        self._translate_settings = self._lang_settings()
        # 翻译模型加载线程是否已启动（运行中打开翻译开关时按需启动，只启动一次）
        self._translator_started = False
        self._translator_failed = False
        self._translator_lock = threading.Lock()
        # ---- 录音记录 ----
        self._recorder: AudioRecorder | None = None
        self._record_dir = None                 # 当前/最近录音段目录（record/<时间戳>）
        self._record_offset = 0.0                # 录音开始时刻相对会话起点（_t0）的秒偏移
        self._record_end_offset: float | None = None  # 已结束录音段的结束偏移（用于迟到字幕补写）
        self._record_meta: dict = {}
        self._record_lock = threading.Lock()
        # ---- 模型下载任务（用于取消）----
        self._download_trackers: list = []       # 当前进行中的 DownloadProgressTracker
        self._download_lock = threading.Lock()
        self._download_cancelled = False         # 用户取消了下载（启动失败信息不要当成错误弹窗）
        self._download_stop_evt = threading.Event()  # 取消下载后发出的「同时停止本次开始流程」信号
        self._download_stop_active = False       # 本次下载取消是否还要顺带停止管线
        # ---- 启动阶段性约束 ----
        self._ready_evt = threading.Event()       # 启动完成（模型就绪 + 采集启动）才 set
        self._translator_ready_evt = threading.Event()
        self._need_translator = False            # 本次启动是否需要翻译模型（启动时 translation_enabled=True）
        self._translator_ready = False
        self._translator_load_error = ""

    @property
    def running(self) -> bool:
        return self._running

    @property
    def _translation_enabled(self) -> bool:
        # 实时读取：运行中切换「实时翻译」开关立即生效
        return bool(self.settings.get("translation_enabled", True))

    @property
    def _translation_engine(self) -> str:
        engine = str(self.settings.get("translation_engine", "nllb") or "nllb").lower()
        return engine if engine in config.TRANSLATION_ENGINES else "nllb"

    def _new_translator(self):
        if self._translation_engine == "opus":
            return OpusTranslator()
        return NllbTranslator()

    def _translator_needed(self) -> bool:
        """是否需要加载翻译模型：开启翻译，且不是「指定源语言 == 目标语言」（同语种无需模型）。"""
        if not self._translation_enabled:
            return False
        src_override = config.SOURCE_LANGUAGES.get(self.settings.get("source_lang", "自动检测"))
        tgt_code = config.TARGET_LANGUAGES.get(
            self.settings.get("target_lang", "中文（简体）"), ("zho_Hans", "zh")
        )[0]
        if src_override and config.WHISPER_TO_NLLB.get(src_override, "eng_Latn") == tgt_code:
            return False
        if self._translation_engine == "opus":
            if tgt_code not in ("zho_Hans", "zho_Hant", "eng_Latn"):
                return False
            if src_override:
                src_code = config.WHISPER_TO_NLLB.get(src_override, "eng_Latn")
                if opus_direction(src_code, tgt_code) is None:
                    return False
        return True

    def _ensure_translator_started(self) -> None:
        """按需启动翻译模型加载线程（启动时已开启翻译，或运行中打开翻译开关）。"""
        with self._translator_lock:
            if self._translator_started:
                return
            self._translator_started = True
        t = threading.Thread(target=self._init_translator, daemon=True, name="tr-init")
        t.start()
        self._workers.append(t)

    def _lang_settings(self) -> tuple[str | None, str, str]:
        src_disp = self.settings.get("source_lang", "自动检测")
        src = config.SOURCE_LANGUAGES.get(src_disp)
        tgt_disp = self.settings.get("target_lang", "中文（简体）")
        tgt_code, _ = config.TARGET_LANGUAGES.get(tgt_disp, ("zho_Hans", "zh"))
        return src, tgt_code, tgt_disp

    # ---- 生命周期 ---------------------------------------------------------
    def start(self) -> None:
        config.ensure_dirs()
        # 复位上一次停止时留下的状态，允许重复「开始/停止」
        self._stop_evt.clear()
        self._workers = []
        self._translator_started = False
        self._translator_failed = False
        self._translator = self._new_translator()
        self._translator_engine_loaded = self._translation_engine
        with self._tr_cv:
            self._tr_finals.clear()
            self._tr_partials.clear()
            self._tr_partial_seq.clear()
            self._tr_emitted_seq.clear()
            self._tr_seq = 0
        # 时间基准 _t0 在采集真正启动时设置（见 _init_and_run），这样字幕时间轴 =
        # 录音/音频时间轴（t=0 = 开始采集），模型加载耗时不会算进时间戳
        self._t0 = 0.0
        self._recorder = None
        self._record_dir = None
        self._record_offset = 0.0
        self._record_end_offset = None
        self._record_meta = {}
        self._session_id = 0
        self._download_cancelled = False
        self._download_stop_evt.clear()
        self._download_stop_active = False
        self._ready_evt.clear()
        self._translator_ready_evt.clear()
        self._translator_ready = False
        self._translator_load_error = ""
        self._cancelled.clear()
        self._utt_prefix.clear()
        self._finalising.clear()
        self._strip_final_prefix.clear()
        self._prefix_final_count = 0
        self._need_translator = self._translator_needed()
        with self._download_lock:
            self._download_trackers = []
        if self.store is not None:
            try:
                src, tgt_code, _ = self._lang_settings()
                self._session_id = self.store.start_session(
                    src or "auto", tgt_code, self.settings.get("whisper_model", "")
                )
            except Exception as exc:
                self._status(f"会话记录创建失败：{exc}")
        self._running = True

        # 后台初始化线程：加载 VAD/模型 + 启动采集
        init = threading.Thread(target=self._init_and_run, daemon=True, name="pipeline-init")
        init.start()
        self._workers.append(init)

    def _init_and_run(self) -> None:
        try:
            self._progress("正在加载 VAD…")
            try:
                v = SileroVad()
                if v.mode != "onnx":
                    reason = getattr(v, "init_error", None) or "未知原因"
                    self._warn(f"VAD 模型未启用，已降级为能量阈值检测（断句精度会下降）：{reason}")
            except Exception as exc:
                self._warn(f"VAD 初始化异常，已降级为能量阈值检测：{exc}")
            model_name = self.settings.get("whisper_model", "large-v3-turbo")
            device = self.settings.get("device", "auto")
            self._progress(f"正在加载语音识别模型 {model_name}…")
            tracker = self._new_tracker(model_name, config.WHISPER_MODELS.get(model_name, ""))
            try:
                self._whisper.load(model_name, device, progress_cb=self._progress,
                                   download_cb=self._download_progress, tracker=tracker)
            finally:
                self._drop_tracker(tracker)
            if self._stop_evt.is_set():
                return
            self._progress(f"语音识别就绪（{self._whisper.device}）")

            # 翻译模型：开启翻译时也需要在「开始」完成前就绪（不能先进入运行态再下载第二个模型）
            if self._translation_enabled and self._translation_engine == "opus" and not self._translator_needed():
                self._warn("OPUS-MT 仅支持中英互译，当前语言组合不适用：将跳过翻译并显示原文")
            if self._need_translator and self._translation_enabled:
                self._ensure_translator_started()
                self._progress("正在等待翻译模型就绪…")
                while not self._translator_ready_evt.wait(0.1):
                    if self._stop_evt.is_set():
                        return
                    if not self._translation_enabled:
                        break        # 等待期间用户关闭了实时翻译：不再等翻译模型
                    if not self._translator_needed():
                        break        # 等待期间改成同语种：不再需要翻译模型
                    if self._download_stop_evt.is_set() and self._download_cancelled:
                        raise DownloadCancelled("下载已中断")
                if self._stop_evt.is_set():
                    return
                if self._download_stop_evt.is_set() and self._download_cancelled:
                    raise DownloadCancelled("下载已中断")
                # 等待结束（就绪事件已置位）：若模型加载失败且翻译仍开启 → 启动失败
                if (self._translator_failed and not self._translator_ready
                        and self._translation_enabled and self._translator_needed()):
                    detail = f"：{self._translator_load_error}" if self._translator_load_error else ""
                    raise RuntimeError(
                        f"翻译模型加载失败{detail}（可在顶部关闭「实时翻译」后仅使用语音识别，或检查网络/磁盘后重试）"
                    )
            if self._stop_evt.is_set():
                return

            # 至少需要一路音频来源
            if not self._any_audio_enabled():
                raise RuntimeError("请至少打开一个音频来源（系统音源 / 麦克风音源）")

            self._progress("正在准备音频采集…")
            # 时间基准：从采集启动这一刻起算（字幕 t_start 与录音时间轴对齐）
            self._t0 = time.monotonic()
            self._start_sources()
            # 检查采集源是否报错（稍等片刻让采集线程启动）
            time.sleep(0.4)
            if self._stop_evt.is_set():
                return
            errs = self._sources.errors()
            live = self._sources.live_sources()
            if errs:
                # 采集失败不能静默进入“运行中”：无任何可用来源则直接失败
                if not live:
                    raise RuntimeError("音频采集启动失败：" + "；".join(errs))
                for e in errs:
                    self._error(f"部分音频来源不可用：{e}")
            if not live:
                raise RuntimeError("没有可用的音频采集源")

            self._segmenter = _Segmenter(self, self._sources.frame_q)
            self._segmenter.start()
            self._workers.append(self._segmenter)

            self._spawn_guarded(self._asr_worker, "asr-worker", "语音识别")
            # 翻译线程常驻（没有任务时空转）——运行中若打开翻译开关也能工作
            self._spawn_guarded(self._translate_worker, "translate-worker", "翻译")
            self._spawn_guarded(self._silence_monitor, "audio-monitor", "音频监测")

            if self._stop_evt.is_set():
                return
            self._running = True
            self._ready_evt.set()
            self._status("正在运行")
            self._notify(self.cb._on_started)
            self._notify(self.cb._on_session, self._session_id)
        except DownloadCancelled:
            self._download_cancelled = True
            self._download_stop_active = False
            self._progress("已中断模型下载")
            self._shutdown_download_waiters()
            # 若翻译模型加载线程已启动（在其下载被同一次取消打断），让翻译线程别再空等
            self._translator_failed = True
            self._translator_started = False
            # 走完整的停止收尾（关闭会话记录、复位界面、只通知一次 _on_stopped）；
            # 当前线程是 init worker，stop() 内部已跳过 join 自己
            self.stop()
        except Exception as exc:
            if self._stop_evt.is_set():
                return
            if self._download_cancelled:
                self._progress("已中断模型下载")
                self._notify(self.cb._on_stopped)
                return
            # 启动失败：清理已启动的东西（模型/采集/翻译线程），把错误说清楚，然后通知停止
            log.exception("启动失败")
            self._error(f"启动失败：{exc}")
            self._cleanup_failed_start()
            self._notify(self.cb._on_stopped)

    def _init_translator(self) -> None:
        if self._stop_evt.is_set():
            return
        try:
            device = self.settings.get("device", "auto")
            engine = self._translator_engine_loaded or self._translation_engine
            if engine == "opus":
                src_override = config.SOURCE_LANGUAGES.get(self.settings.get("source_lang", "自动检测"))
                tgt_code = config.TARGET_LANGUAGES.get(
                    self.settings.get("target_lang", "中文（简体）"), ("zho_Hans", "zh")
                )[0]
                if src_override:
                    src_code = config.WHISPER_TO_NLLB.get(src_override, "eng_Latn")
                    direction = opus_direction(src_code, tgt_code)
                    directions = [direction] if direction else list(config.OPUS_MT_REPOS.keys())
                else:
                    directions = list(config.OPUS_MT_REPOS.keys())
                repo0 = config.OPUS_MT_REPOS[directions[0]]
                tracker = self._new_tracker(f"opus-mt-{directions[0][0]}-{directions[0][1]}-ct2-int8", repo0)
                try:
                    self._translator.load(device, progress_cb=self._progress,
                                          download_cb=self._download_progress, tracker=tracker,
                                          directions=directions)
                finally:
                    self._drop_tracker(tracker)
            else:
                tracker = self._new_tracker("nllb-200-distilled-600M-ct2-int8", config.NLLB_REPO)
                try:
                    self._translator.load(device, progress_cb=self._progress,
                                          download_cb=self._download_progress, tracker=tracker)
                finally:
                    self._drop_tracker(tracker)
            self._translator_ready = True
            self._translator_ready_evt.set()
            self._progress(f"翻译模型就绪（{self._translator.device}）")
        except DownloadCancelled:
            self._translator_failed = True   # 让翻译线程别再空等模型加载
            self._translator_ready_evt.set()
            self._progress("已中断翻译模型下载")
            # 用户点 ✕ 中断下载：不只停下载，也停止本次「开始」流程
            self._stop_after_cancel()
        except Exception as exc:
            self._translator_failed = True
            self._translator_load_error = str(exc)
            self._translator_ready_evt.set()
            if self._download_cancelled:
                self._progress("已中断翻译模型下载")
                self._stop_after_cancel()
            else:
                log.exception("翻译模型加载失败")
                # 启动阶段：_init_and_run 正在等待翻译模型就绪，由它统一报「启动失败：翻译模型加载失败…」
                # 并完整清理/通知停止（避免重复弹两次错误框）；
                # 运行中手动打开翻译时加载失败：报错但继续用语音识别（不停止管线）
                if self._ready_evt.is_set():
                    self._error(f"翻译模型加载失败：{exc}")

    def _spawn_guarded(self, fn, name: str, label: str) -> None:
        """启动工作线程并兜底捕获异常，避免线程静默死掉后程序看似运行实则无字幕。"""
        def _target():
            try:
                fn()
            except Exception as exc:
                log.exception("%s线程异常退出", label)
                self._error(f"{label}线程异常退出：{exc}")
        t = threading.Thread(target=_target, daemon=True, name=name)
        t.start()
        self._workers.append(t)

    def _silence_monitor(self) -> None:
        """监测采集源是否长时间没有音频信号（例如选错输出设备/设备无声音），给出提示。"""
        silent_since: dict[str, float] = {}
        warned: set[str] = set()
        while not self._stop_evt.is_set():
            time.sleep(1.0)
            try:
                for k, src in list(self._sources.sources.items()):
                    if src.error:
                        continue
                    if getattr(src, "_thread", None) is not None and not src._thread.is_alive():
                        continue
                    lvl = float(getattr(src, "last_level", 0.0) or 0.0)
                    if lvl < 1e-4:
                        silent_since.setdefault(k, time.monotonic())
                        if k not in warned and time.monotonic() - silent_since[k] > 12.0 and getattr(src, "emitted", 0) > 0:
                            warned.add(k)
                            dev = getattr(src, "device", None) or ("系统默认输出" if k == "system" else "系统默认输入")
                            self._warn(f"{'系统音源' if k == 'system' else '麦克风音源'}（{dev}）已连接但没有声音信号——请确认声音确实输出到该设备，或在左侧重新选择设备")
                    else:
                        silent_since.pop(k, None)
                        warned.discard(k)
            except Exception:
                log.debug("silence monitor error", exc_info=True)

    def _any_audio_enabled(self) -> bool:
        if "audio_system_enabled" in self.settings or "audio_mic_enabled" in self.settings:
            return bool(self.settings.get("audio_system_enabled", False) or self.settings.get("audio_mic_enabled", False))
        return str(self.settings.get("audio_source", "system")) in ("system", "mic", "both")

    def _audio_kind(self) -> str:
        if "audio_system_enabled" in self.settings or "audio_mic_enabled" in self.settings:
            return config.audio_kind(self.settings)
        return str(self.settings.get("audio_source", "system"))

    def _start_sources(self) -> None:
        self._sources.start(
            self._audio_kind(),
            mic_device=self.settings.get("mic_device"),
            system_device=self.settings.get("system_device"),
        )

    def _cleanup_failed_start(self) -> None:
        """启动失败后的清理：停采集/收尾录音、释放模型、结束会话；调用方负责通知 stopped。"""
        try:
            self._stop_evt.set()
            self._ready_evt.set()
            self._translator_ready_evt.set()
            with self._tr_cv:
                self._tr_finals.clear()
                self._tr_partials.clear()
                self._tr_cv.notify_all()
            self._shutdown_download_waiters()
            self._sources.stop()
            if self._segmenter is not None:
                self._segmenter.stop()
            self._finalize_recording()
            self._whisper.release()
            self._translator.release()
            if self.store is not None:
                try:
                    self.store.end_session()
                except Exception:
                    pass
        except Exception:
            log.debug("cleanup after failed start", exc_info=True)
        finally:
            self._running = False

    def stop(self) -> None:
        if self._stop_evt.is_set():
            return
        self._stop_evt.set()
        self._ready_evt.set()          # 释放等待就绪的调用方
        self._translator_ready_evt.set()
        self.cancel_download()   # 停止时若仍在下载模型，一并打断
        self._shutdown_download_waiters()   # 释放正在等下载结束的初始化线程
        try:
            self._sources.stop()
        except Exception:
            pass
        if self._segmenter is not None:
            self._segmenter.stop()
        # 清掉未执行的 partial；已排队的 final 仍会处理完再退出（避免丢最后一句）
        self._drain_pending()
        # 注意：不在这里清空翻译任务，让翻译线程把已识别的句子翻完
        cur = threading.current_thread()
        for t in self._workers:
            if t is cur:
                continue
            try:
                t.join(timeout=6.0)
            except RuntimeError:
                pass
        # 仍可能残留未处理的任务（例如翻译线程已超时）——清空
        with self._tr_cv:
            self._tr_finals.clear()
            self._tr_partials.clear()
            self._tr_partial_seq.clear()
            self._tr_emitted_seq.clear()
            self._tr_cv.notify_all()
        self._whisper.release()
        self._translator.release()
        self._finalize_recording()          # 关闭 WAV + 写会话元信息/字幕导出（在 end_session 之前）
        if self.store is not None:
            try:
                self.store.end_session()
            except Exception:
                pass
        was_running = self._running
        self._running = False
        if was_running:
            self._status("已停止")
            self._notify(self.cb._on_stopped)

    def apply_settings(self, settings: dict) -> None:
        """运行中应用新设置：只动态调整可以热更新的项。"""
        old = self.settings
        self.settings = dict(settings)
        # 语言设置变更：后续任务立即用新设置
        self._translate_settings = self._lang_settings()
        # 音频来源/设备：运行中热切换采集源（不重启识别）；模型/设备仅启动时生效
        src_changed = (
            old.get("audio_source") != self.settings.get("audio_source")
            or old.get("audio_system_enabled") != self.settings.get("audio_system_enabled")
            or old.get("audio_mic_enabled") != self.settings.get("audio_mic_enabled")
            or old.get("system_device") != self.settings.get("system_device")
            or old.get("mic_device") != self.settings.get("mic_device")
        )
        if src_changed and self._running:
            self._reconfigure_audio()
        if old.get("whisper_model") != self.settings.get("whisper_model"):
            self._status("语音识别模型变更将在下次启动时生效")
        if old.get("device") != self.settings.get("device"):
            self._status("运行设备变更将在下次启动时生效")
        if old.get("translation_engine") != self.settings.get("translation_engine"):
            self._status("翻译引擎变更将在下次启动时生效")
        # 运行中打开翻译：按需加载翻译模型，后续句子立即开始翻译（不额外显示状态文字）；
        # 启动时是同语种（未加载翻译模型），运行中改成需要翻译的语言组合时按需加载
        if self._translation_enabled and (
            not old.get("translation_enabled", True)
            or (self._running and not self._translator_started and self._translator_needed())
        ):
            self._ensure_translator_started()

    def _reconfigure_audio(self) -> None:
        """运行中切换音频来源/设备：只替换采集线程，识别与翻译不中断。"""
        try:
            errs = self._sources.reconfigure(
                self._audio_kind(),
                mic_device=self.settings.get("mic_device"),
                system_device=self.settings.get("system_device"),
            )
            # 重新判断存活来源：开启的来源出错要明确提示（不要静默无识别）
            want = self._sources._wanted(self._audio_kind())
            alive = self._sources.live_sources()
            if not want:
                self._status("已关闭全部音频来源（不会产生新字幕）")
                return
            for e in errs:
                self._error(f"音频来源启动失败：{e}")
            if not alive:
                self._error("当前没有可用的音频来源：请检查设备选择或重新打开音频开关")
            elif len(alive) < len(want):
                self._warn(f"部分音频来源不可用，当前仅使用：{', '.join(alive)}")
            self._status("已切换音频来源")
        except Exception as exc:
            log.exception("切换音频来源失败")
            self._error(f"切换音频来源失败：{exc}")

    # ---- 录音记录（手动分段：开始录音 → 结束录音） ------------------------
    @property
    def is_recording(self) -> bool:
        return self._recorder is not None

    def start_recording(self) -> bool:
        """开始一段录音（需管线正在运行）。音频时间轴 t=0 = 此刻。"""
        if not self._running:
            self._status("请先点击「开始」，再开始录音")
            return False
        with self._record_lock:
            if self._recorder is not None:
                return True
            try:
                rec_dir = config.record_dir()
                rec_dir.mkdir(parents=True, exist_ok=True)
                now_mono = time.monotonic()
                offset = max(0.0, now_mono - self._t0)   # 相对会话起点（_t0）的秒偏移
                session_dir = new_session_dir(rec_dir, None)
                rec = AudioRecorder(rec_dir, session_dir, start_ts=time.time())
                rec._mono0 = now_mono                     # 录音时间轴 t=0 = 开始录音时刻
                self._recorder = rec
                self._record_dir = session_dir
                self._record_offset = offset
                self._record_end_offset = None
                self._record_meta = {
                    "session_id": self._session_id,
                    "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "offset_in_session_s": round(offset, 3),
                    "audio_source": self._audio_kind(),
                    "audio_system_enabled": bool(self.settings.get("audio_system_enabled", True)),
                    "audio_mic_enabled": bool(self.settings.get("audio_mic_enabled", False)),
                    "system_device": self.settings.get("system_device"),
                    "mic_device": self.settings.get("mic_device"),
                    "whisper_model": self.settings.get("whisper_model", ""),
                    "source_lang": self.settings.get("source_lang", ""),
                    "target_lang": self.settings.get("target_lang", ""),
                    "sample_rate": SAMPLE_RATE,
                    "channels": 1,
                    "sample_width": 2,
                    "bytes_per_second": SAMPLE_RATE * 2,
                }
                self._sources.set_recorder(lambda src, fr: rec.feed(src, fr))
                self._status(f"录音中：{session_dir}")
                return True
            except Exception as exc:
                self._recorder = None
                self._record_dir = None
                self._error(f"录音启动失败：{exc}")
                return False

    def stop_recording(self) -> bool:
        """结束当前录音段并保存：关闭 WAV、写 session.json 与字幕副本。

        保存的字幕副本里 t_start/t_end 偏移到以「开始录音」为 0（与音频对齐）；
        数据库 livesub.db 中的记录保持不变（系统时间 ts + 相对「开始」的偏移）。
        """
        with self._record_lock:
            rec = self._recorder
            if rec is None:
                return False
            self._recorder = None
            offset = self._record_offset
        end_offset = max(0.0, time.monotonic() - self._t0)
        self._record_end_offset = end_offset
        try:
            self._sources.set_recorder(None)
        except Exception:
            pass
        try:
            info = rec.stop()
        except Exception as exc:
            self._error(f"录音收尾失败：{exc}")
            return False
        session_dir = rec.session_dir
        try:
            self._write_record_meta(session_dir, info, offset, end_offset)
        except Exception as exc:
            log.warning("写录音会话信息失败：%s", exc)
            log.debug("record meta traceback", exc_info=True)
        files = ", ".join(info.get("files", [])) or "（无音频）"
        self._status(f"录音已保存（{info.get('seconds', 0):.1f}s）：{session_dir} [{files}]")
        return True

    def _finalize_recording(self) -> None:
        """管线停止时兜底收尾（若正在录音）。"""
        if self._recorder is not None:
            self.stop_recording()

    def _write_record_meta(self, session_dir, info: dict, start_off: float, end_off: float) -> None:
        import json
        from pathlib import Path

        session_dir = Path(session_dir)
        meta = dict(self._record_meta)
        meta.update({
            "ended_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "duration_s": info.get("seconds", 0.0),
            "files": info.get("files", []),
            "start_ts": info.get("start_ts"),
            "dropped_frames": info.get("dropped", 0),
            "timebase": "t=0 at 开始录音 (subtitles in this folder are shifted to match the audio)",
        })
        (session_dir / "session.json").write_text(
            json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        self._write_record_subtitles(session_dir, start_off, end_off)

    def _record_segments(self, start_off: float, end_off: float) -> list[dict]:
        """截取落在本次录音时间窗内的字幕，并把 t_start/t_end 偏移到录音起点（秒）。"""
        if self.store is None or not self._session_id:
            return []
        try:
            segs = self.store.get_segments(self._session_id)
        except Exception:
            return []
        out = []
        for s in segs:
            t0 = float(s.get("t_start") or 0.0)
            t1 = float(s.get("t_end") or t0)
            if t1 < start_off or t0 > end_off:
                continue
            d = dict(s)
            d["t_start"] = max(0.0, t0 - start_off)
            d["t_end"] = max(0.0, t1 - start_off)
            out.append(d)
        return out

    def _write_record_subtitles(self, session_dir, start_off: float, end_off: float) -> None:
        from pathlib import Path

        session_dir = Path(session_dir)
        segs = self._record_segments(start_off, end_off)
        if not segs:
            return
        for ext, (_, fn) in EXPORTERS.items():
            try:
                (session_dir / f"subtitles.{ext}").write_text(fn(segs), encoding="utf-8")
            except Exception:
                pass

    def record_session_dir(self) -> str | None:
        """当前（或最近一次）录音段目录。"""
        return str(self._record_dir) if self._record_dir else None

    def _refresh_record_subtitles(self) -> None:
        """录音中/录音结束后迟到字幕到达时，刷新最近录音段的字幕副本（偏移对齐开始录音）。

        录音结束后，随后才识别/翻译完成的句子只要时间落在该录音窗口内也会补写进去。
        """
        d = self._record_dir
        if d is None or self.store is None or not self._session_id:
            return
        try:
            if self._recorder is not None:
                end_off = max(0.0, time.monotonic() - self._t0)
            elif self._record_end_offset is not None:
                end_off = self._record_end_offset
            else:
                return
            self._write_record_subtitles(d, self._record_offset, end_off)
        except Exception:
            pass

    # ---- 回调辅助 ---------------------------------------------------------
    def _notify(self, fn, *args) -> None:
        try:
            fn(*args)
        except Exception:
            log.debug("callback error", exc_info=True)

    def _status(self, text: str) -> None:
        self._notify(self.cb._on_status, text)

    def _progress(self, text: str) -> None:
        self._notify(self.cb._on_progress, text)

    def _download_progress(self, info: dict) -> None:
        """模型下载进度 → UI（运行日志 + 进度条）。"""
        cb = getattr(self.cb, "_on_download_progress", None)
        if cb is not None:
            self._notify(cb, info)

    def _new_tracker(self, model: str, repo: str):
        """创建并登记一个 DownloadProgressTracker（供 UI 取消下载）。"""
        from .download import DownloadProgressTracker

        tracker = DownloadProgressTracker(model, repo, self._download_progress,
                                          endpoint=config.download_endpoints()[0])
        with self._download_lock:
            self._download_trackers.append(tracker)
        return tracker

    def _drop_tracker(self, tracker) -> None:
        with self._download_lock:
            try:
                self._download_trackers.remove(tracker)
            except ValueError:
                pass

    @property
    def is_downloading(self) -> bool:
        with self._download_lock:
            return bool(self._download_trackers)

    def cancel_download(self) -> bool:
        """用户点了下载进度条的 ✕：取消所有进行中的模型下载，并停止本次「开始」流程。"""
        with self._download_lock:
            trackers = list(self._download_trackers)
        if not trackers:
            return False
        self._download_cancelled = True
        self._set_stop_after_cancel()
        for t in trackers:
            try:
                t.cancel()
            except Exception:
                pass
        return True

    def _set_stop_after_cancel(self) -> None:
        """标记「取消下载后顺带停止开始流程」。"""
        self._download_stop_active = True
        self._shutdown_download_waiters()

    def _shutdown_download_waiters(self) -> None:
        """让所有在等下载结束的初始化线程立刻退出（stop / 取消下载时调用）。"""
        self._download_stop_evt.set()

    def _stop_after_cancel(self) -> None:
        """取消下载后，把正在进行的「开始」流程也停下来（由后台线程执行，不阻塞调用方）。"""
        if not self._download_stop_active:
            return
        self._download_stop_active = False
        if self._stop_evt.is_set():
            return
        t = threading.Thread(target=self._stop_async, daemon=True, name="stop-after-cancel")
        t.start()

    def _stop_async(self) -> None:
        """安全版 stop：避免在某个 worker 线程内 join 自己。"""
        try:
            self.stop()
        except Exception:
            pass

    def _error(self, text: str) -> None:
        self._notify(self.cb._on_error, text)

    def _warn(self, text: str) -> None:
        cb = getattr(self.cb, "_on_warn", None)
        if cb is not None:
            self._notify(cb, text)
        else:
            self._status(text)

    # ---- 入队 / 调度 ------------------------------------------------------
    def _enqueue_translate(self, task: dict) -> None:
        """翻译任务入队：final 全部排队；partial 每个语音段只保留最新一条（旧的丢弃）。"""
        with self._tr_cv:
            utt_id = int(task["utt_id"])
            if task.get("kind") == "final":
                self._tr_partials.pop(utt_id, None)   # 最终句已到：未翻的 partial 作废
                self._tr_finals.append(task)
            else:
                seq = int(task.get("seq", 0) or 0)
                if seq > int(self._tr_partial_seq.get(utt_id, 0)):
                    self._tr_partial_seq[utt_id] = seq
                # dict 保持插入顺序：先 pop 再写，让更新的 partial 排到末尾（最新）
                self._tr_partials.pop(utt_id, None)
                self._tr_partials[utt_id] = task
                if len(self._tr_partials) > 8:
                    oldest = next(iter(self._tr_partials))
                    self._tr_partials.pop(oldest, None)
            self._tr_cv.notify()

    def _next_translate_task(self) -> dict | None:
        """取下一个翻译任务：final 优先且按顺序；否则取最近入队的 partial。"""
        with self._tr_cv:
            while True:
                if self._tr_finals:
                    return self._tr_finals.pop(0)
                if self._tr_partials:
                    key = next(reversed(self._tr_partials))
                    return self._tr_partials.pop(key)
                if self._stop_evt.is_set():
                    return None
                self._tr_cv.wait(timeout=0.2)

    def _on_utterance_split(self, source: str, old_utt_id: int, new_utt_id: int,
                            t_start: float, now: float, audio: np.ndarray,
                            prefix_text: str, prefix_lang: str) -> None:
        """Segmenter 完成一次候选音频切分后回调（在 Segmenter 线程中调用）。

        - 旧 utt 的剩余音频已迁到 new_utt_id，清掉旧 utt 尚未执行的 partial
          （它对应切分前的整段音频）；新 utt 的第一次 partial 由 Segmenter
          按 partial_interval 自然触发；
        - 旧 utt 的 partial 翻译任务作废（前缀已作为 prefix final 单独翻译）。
        """
        _ = (source, t_start, now, audio, prefix_text, prefix_lang)
        with self._jobs_cv:
            self._partial_jobs.pop(old_utt_id, None)
            self._partial_jobs.pop(new_utt_id, None)
            self._jobs_cv.notify_all()
        with self._tr_cv:
            self._tr_partials.pop(old_utt_id, None)
            self._tr_cv.notify()

    def _on_split_not_applied(self, source: str, utt_id: int, prefix_text: str) -> None:
        """Segmenter 没能应用切分（utt 已经结束或进入合并等待）：前缀 final 已
        发出，但该 utt 的自然 final（整段音频、含前缀）可能已在排队/稍后发出
        （含 merge_gap_ms 的 held 情形）——记录前缀，等该 utt 的 final 到来时剥离，
        避免重复字幕。"""
        _ = source
        if not prefix_text:
            return
        with self._jobs_cv:
            self._strip_final_prefix[utt_id] = prefix_text
            if len(self._strip_final_prefix) > 64:
                # 只保留最近的（dict 插入顺序）；旧 utt 不会再有 final
                self._strip_final_prefix.pop(next(iter(self._strip_final_prefix)), None)

    def _enqueue_asr(self, kind: str, utt_id: int, source: str, t_start: float, t_end: float,
                     audio: np.ndarray, is_final: bool) -> None:
        job = (kind, utt_id, source, t_start, t_end, audio, is_final)
        with self._jobs_cv:
            if is_final:
                # 最终结果优先；同一语音段尚未执行的 partial 直接作废
                self._finalising.add(utt_id)
                self._partial_jobs.pop(utt_id, None)
                self._jobs.append(job)
                # 防止集合无限增长（长会话）：只保留最近的若干 id，旧 id 不再有任务
                if len(self._cancelled) > 4096:
                    for old in sorted(self._cancelled)[:1024]:
                        self._cancelled.discard(old)
                        self._finalising.discard(old)
                        self._utt_prefix.pop(old, None)
            else:
                if utt_id in self._cancelled:
                    return
                self._partial_jobs[utt_id] = job   # 只保留最新
                # 防止来源过多堆积
                if len(self._partial_jobs) > 8:
                    oldest = next(iter(self._partial_jobs))
                    self._partial_jobs.pop(oldest, None)
            self._jobs_cv.notify()

    def _next_job(self) -> tuple | None:
        """取下一个待处理任务：final 优先，其次最新的 partial。"""
        with self._jobs_cv:
            while True:
                if self._jobs:
                    return self._jobs.pop(0)
                if self._partial_jobs:
                    # 取最近加入的一个（dict 保持插入顺序，重插会移到末尾）
                    key = list(self._partial_jobs.keys())[-1]
                    return self._partial_jobs.pop(key)
                if self._stop_evt.is_set():
                    return None
                self._jobs_cv.wait(timeout=0.2)

    def _pending_count(self) -> int:
        with self._jobs_cv:
            return len(self._jobs) + len(self._partial_jobs)

    def _drain_pending(self) -> None:
        with self._jobs_cv:
            self._partial_jobs.clear()
            self._jobs_cv.notify_all()

    @staticmethod
    def _needs_translation(text: str, src_code: str, tgt_code: str) -> bool:
        """是否需要调用翻译模型。

        跳过「不必要」的翻译：空文本；源语言与目标语言相同（指定源语言与目标语言一致，
        或自动检测出的语言与目标语言一致）；纯符号/数字（没有可翻译的字母文字）。
        跳过时由 _apply_skipped_translation 把原文作为译文补齐，该显示的字幕不会少。
        """
        if not (text or "").strip():
            return False
        if src_code == tgt_code:
            return False
        if not any(ch.isalpha() for ch in text):
            # 纯数字/标点等：无可翻译的字母文字，跳过模型（原文照样显示）
            return False
        return True

    def _pair_supported(self, src_code: str, tgt_code: str) -> bool:
        """当前翻译后端是否支持该语向（OPUS-MT 仅中英互译；NLLB 支持所有映射语种）。"""
        engine = self._translator_engine_loaded or self._translation_engine
        if engine == "opus":
            return opus_direction(src_code, tgt_code) is not None
        return True

    def _apply_skipped_translation(self, seg: SubtitleSegment) -> None:
        """跳过翻译的任务：不调用 NLLB，直接把原文作为译文补齐界面/数据库/录音字幕。

        该显示的字幕一条不少：final 回填数据库并推 _on_final（译文=原文），
        partial 有译文才推 _on_partial。
        """
        seg.translation = seg.text
        if seg.is_final:
            if seg.seg_id and self.store is not None:
                try:
                    self.store.update_segment_translation(seg.seg_id, seg.translation)
                except Exception as exc:
                    log.warning("译文回填失败：%s", exc)
            if self._record_dir is not None:
                self._refresh_record_subtitles()
            self._notify(self.cb._on_final, seg)
        else:
            with self._jobs_cv:
                if (seg.extra or {}).get("utt_id") in self._cancelled:
                    return
            self._notify(self.cb._on_partial, seg)

    def _asr_worker(self) -> None:
        while True:
            job = self._next_job()
            if job is None:
                break
            kind, utt_id, source, t_start, t_end, audio, is_final = job
            pref_for_final = None
            if kind == "partial":
                with self._jobs_cv:
                    if utt_id in self._cancelled:
                        continue  # 该语音段已出最终结果，丢弃迟到的 partial
            if is_final:
                with self._jobs_cv:
                    self._cancelled.add(utt_id)
                    self._finalising.add(utt_id)
                    self._partial_jobs.pop(utt_id, None)
                    pref_for_final = self._utt_prefix.pop(utt_id, None)
            src_lang, tgt_code, tgt_disp = self._translate_settings
            try:
                res = self._whisper.transcribe(
                    audio,
                    language=src_lang,
                    beam_size=(int(self.settings.get("beam_size", 3)) if is_final else 1),
                )
            except Exception as exc:
                if is_final:
                    self._error(f"识别出错：{exc}")
                continue
            text = res.text.strip()
            if not text:
                continue
            # 纯标点/无意义片段过滤
            if not any(ch.isalnum() for ch in text):
                continue

            if is_final:
                with self._jobs_cv:
                    late_prefix = self._strip_final_prefix.pop(utt_id, None)
                dup_prefix = late_prefix
                if not dup_prefix and pref_for_final and int(pref_for_final[0] or 0) > 0:
                    dup_prefix = pref_for_final[1]
                if dup_prefix:
                    # 竞态兜底：前缀已作为 prefix final 发出，但 Segmenter 没来得及
                    # 把音频切开（例如说话恰好结束/合并等待）——最终识别拿到的是整段
                    # 音频。把已确认前缀从文本开头剥掉；若整段就是前缀（剥完为空），
                    # 这条 final 与已发的 prefix final 完全重复，直接丢弃。
                    stripped = self._strip_prefix_text(text, dup_prefix)
                    if stripped and any(ch.isalnum() for ch in stripped):
                        text = stripped
                    elif (text.strip().startswith(dup_prefix.strip())
                          or self._norm_text(text) == self._norm_text(dup_prefix)):
                        continue
            if kind == "partial" and not is_final:
                # 长句候选的句界拆分：前缀（完整句累计）达到目标长度且后面还有
                # 未说完的剩余句时，按音频时间切开，把前缀作为 prefix final 发出，
                # 剩余音频交给 Segmenter 成为新的候选 utt。若本次不满足条件，继续按
                # 原逻辑推送 partial（包含前缀）并保持候选。
                split = self._try_prefix_split(res, utt_id, source, t_start, t_end, audio,
                                               src_lang, tgt_code, tgt_disp)
                if split is not None:
                    continue
                # 已切过前缀但本次没再触发拆分：显示文本只保留剩余部分
                # （识别结果已回退到前缀之前的可能性很低，这里仅做前缀剥离的
                # 兜底，正常情况音频已切分，剩余识别不会带前缀）
                with self._jobs_cv:
                    pref = self._utt_prefix.get(utt_id)
                if pref and int(pref[0] or 0) > 0:
                    text = self._strip_prefix_text(text, pref[1])
                    if not text or not any(ch.isalnum() for ch in text):
                        continue

            seg = SubtitleSegment(
                text=text,
                language=res.language or (src_lang or ""),
                source=source,
                is_final=is_final,
                t_start=max(0.0, t_start - self._t0),
                t_end=max(0.0, t_end - self._t0),
                ts=time.time(),
                session_id=self._session_id,
                extra={"utt_id": utt_id},
            )

            if is_final:
                # ① 先落库（译文为空）并把【原文】立即推给界面，不等翻译
                if seg.t_end is None:
                    seg.t_end = seg.t_start
                if self.store is not None and self._session_id:
                    try:
                        seg.seg_id = self.store.add_segment(
                            self._session_id,
                            float(seg.t_start or 0.0),
                            float(seg.t_end or seg.t_start or 0.0),
                            seg.source,
                            seg.language,
                            seg.text,
                            "",
                            ts=seg.ts,
                        )
                    except Exception as exc:
                        log.warning("落库失败：%s", exc)
                if self._record_dir is not None:
                    self._refresh_record_subtitles()
                # 传副本：之后翻译线程还会改 seg.translation，不能在信号里共享同一个对象
                self._notify(self.cb._on_asr_final, SubtitleSegment(
                    text=seg.text, translation="", language=seg.language,
                    source=seg.source, is_final=True, seg_id=seg.seg_id,
                    t_start=seg.t_start, t_end=seg.t_end, ts=seg.ts,
                    session_id=seg.session_id, extra=dict(seg.extra),
                ))
                # ② 翻译在后台继续，翻译完成后再推一次带译文的 final
                if self._translation_enabled:
                    self._enqueue_translate({
                        "kind": kind, "utt_id": utt_id, "seg": seg,
                        "src_lang": res.language or (src_lang or "en"),
                        "tgt_code": tgt_code, "tgt_disp": tgt_disp,
                    })
            else:
                # 部分结果：立即把【原文】推给界面（传副本，避免翻译线程回填 translation 时
                # 把还没送到界面的原文快照改掉，导致界面看起来在等翻译）；
                # 翻译（若开启）由翻译线程另行推带译文的更新，界面把两者分行显示
                self._notify(self.cb._on_partial, SubtitleSegment(
                    text=seg.text, translation="", language=seg.language,
                    source=seg.source, is_final=False,
                    t_start=seg.t_start, t_end=seg.t_end, ts=seg.ts,
                    session_id=seg.session_id, extra=dict(seg.extra),
                ))
                if self._translation_enabled:
                    # 部分结果只看最新：同一语音段旧任务被新任务直接覆盖
                    with self._tr_cv:
                        self._tr_seq += 1
                        seq = self._tr_seq
                    self._enqueue_translate({
                        "kind": kind, "utt_id": utt_id, "seg": seg,
                        "src_lang": res.language or (src_lang or "en"),
                        "tgt_code": tgt_code, "tgt_disp": tgt_disp,
                        "seq": seq,
                    })

    # ---- 候选长句：句界拆分 -------------------------------------------------
    @staticmethod
    def _strip_prefix_text(text: str, prefix: str) -> str:
        """兜底：若剩余候选的识别文本仍带已 final 的前缀，按开头匹配剥掉。"""
        t = (text or "").strip()
        p = (prefix or "").strip()
        if not t or not p:
            return t
        if t.startswith(p):
            return t[len(p):].strip()
        # 宽松匹配：忽略空白/标点/大小写差异，按前缀的“字母数字块”依次匹配开头，
        # 匹配完再吃掉后面的空白/标点（只剥一次，失败原样返回，绝不截残）
        tokens = re.findall(r"[^\W_]+", p, flags=re.UNICODE)
        if tokens:
            pat = r"[\W_]*".join(re.escape(x) for x in tokens) + r"[\W_]*"
            m = re.match(pat, t, flags=re.IGNORECASE)
            if m:
                return t[m.end():].strip()
        return t

    def _try_prefix_split(self, res, utt_id: int, source: str, t_start: float, t_end: float,
                          audio: np.ndarray, src_lang, tgt_code: str, tgt_disp: str):
        """检测候选是否有“足够长的完整句前缀”可切，有则执行音频级切分。

        策略（v0.5.3 调整：整句、不过短也不过长）：
          1. 在当前 partial 文本里找所有完整句边界（句末标点 + 去标点后至少
             min_chars 个字母/数字）；边界后必须还有未说完的剩余文本（下一句
             已经开始）才考虑切（不切在半句处）。中文等 CJK 语音 Whisper 经常
             不输出句末标点（或只在末尾有标点），此时退化为用 ASR 分段边界
             （Whisper 通常在自然停顿/语义边界处分段）作为候选句界，按分段
             结束的音频时刻切分，仍受下面同样的目标长度/剩余/兜底约束。
          2. 只有当“前缀”（从当前候选起点到该边界的所有完整句）已经足够长——
             前缀音频时长 >= `sentence_split_target_s`（默认 5.0s）或前缀实质
             字符数 >= `sentence_split_target_chars`（默认 40）——才切；短句会
             继续累积，直到够长后在最后一个完整句边界处切开，所以每条 final
             都是完整句子、长度适中（不会因为一句 “Okay.” 就切出一条 1 秒字幕）。
          3. 若前缀超过 `sentence_split_max_s`（默认 12s）仍没有满足目标长度
             的边界，则在最新的、本身不太短的完整句边界处切（避免候选无限增长）。
          4. 达目标即切（不要求连续两次 partial 一致：Whisper partial 会改写已说
             过的词，严格比较会让切分一直无法触发）；另给出硬下限：前缀
             >= `min_prefix_s`（0.6s）、剩余 >= `min_remain_s`（0.25s），切点单调前进。
          5. `sentence_split_enabled=False` 时完全不切（旧行为）。
        """
        if not bool(self.settings.get("sentence_split_enabled", True)):
            return None
        segments = getattr(res, "segments", None) or []
        if not segments:
            return None
        settings = self.settings
        min_audio_s = float(settings.get("sentence_split_min_audio_s", 1.8) or 1.8)
        min_remain_s = float(settings.get("sentence_split_min_remain_s", 0.25) or 0.25)
        min_prefix_s = float(settings.get("sentence_split_min_prefix_s", 0.6) or 0.6)
        min_chars = int(settings.get("sentence_split_min_chars", 8) or 8)
        target_s = float(settings.get("sentence_split_target_s", 5.0) or 5.0)
        target_chars = int(settings.get("sentence_split_target_chars", 40) or 40)
        max_s = float(settings.get("sentence_split_max_s", 12.0) or 12.0)
        cooldown_s = float(settings.get("sentence_split_cooldown_s", 1.5) or 1.5)
        dur = float(audio.size) / SAMPLE_RATE
        if dur < min_audio_s:
            return None
        with self._jobs_cv:
            if utt_id in self._cancelled or utt_id in self._finalising:
                return None
            prev_samples, prev_text, prev_lang = self._utt_prefix.get(utt_id, (0, "", ""))
        have_s = float(t_end - t_start)
        remaining_s = have_s - prev_samples / SAMPLE_RATE
        if remaining_s < max(min_audio_s, cooldown_s):
            # 刚切过前缀的剩余候选不够长/冷却未过：先不急着再切
            return None
        # 把所有 segment 文本/词时间拼起来（时间相对当前 audio 起点 t_start）
        seg_texts: list[str] = []
        all_words: list[tuple[float, float, str]] = []
        for item in segments:
            if len(item) >= 4:
                sg_s, sg_e, sg_t, sg_w = item[0], item[1], item[2], item[3] or []
            else:
                sg_s, sg_e, sg_t, sg_w = item[0], item[1], item[2], []
            stxt = (sg_t or "").strip()
            if not stxt:
                continue
            seg_texts.append(stxt)
            for w in sg_w:
                try:
                    all_words.append((float(w[0]), float(w[1]), str(w[2] or "")))
                except Exception:
                    pass
        if not seg_texts:
            return None
        combined = _join_segment_texts(seg_texts)
        # 中文/日文等 CJK 语音：Whisper 经常不输出句末标点（或只在个别句尾有标点），
        # 只按标点找句界会完全找不到可切的位置（新特性对中文等于失效）。此时退化为
        # “ASR 分段边界”作为候选句界：Whisper 的 segment 通常在自然停顿/语义边界处
        # 断开（中文多为一小句一段），用每段结束处的音频时刻切分，同样能得到完整、
        # 长度适中的句子前缀。有标点句界时仍优先使用标点句界。
        bounds = _sentence_boundaries(combined, min_chars)
        # 有标点句界但全部在候选末尾（后面没有剩余文本）时，同样无法切分；中文语音常见
        # 整段只有最后一个句号（Whisper 往往不给中间句加标点），这时也要退化到分段边界。
        def _usable_punct_bounds(bs):
            return [(c, p) for c, p in bs if combined[c:].strip()]
        usable = _usable_punct_bounds(bounds)
        seg_cut_samples: list[tuple[int, str, float]] = []
        if not usable and _is_cjk_dominant(combined):
            # 逐段累积，得到每段结束处的字符下标与音频时间
            cjk_seg_bounds: list[tuple[int, str, float]] = []
            cur_len = 0
            acc_text = ""
            for item in segments:
                if len(item) >= 4:
                    sg_s, sg_e, sg_t, sg_w = item[0], item[1], item[2], item[3] or []
                else:
                    sg_s, sg_e, sg_t, sg_w = item[0], item[1], item[2], []
                stxt = (sg_t or "").strip()
                if not stxt:
                    continue
                if acc_text and not (_is_cjk(acc_text[-1]) or _is_cjk(stxt[0])):
                    acc_text += " "
                    cur_len += 1
                acc_text += stxt
                cur_len += len(stxt)
                # 段落结束的音频时刻：优先用该段最后一个词/句子的结束时间
                cut_abs = float(sg_e)
                if sg_w:
                    try:
                        cut_abs = max(cut_abs, max(float(w[1]) for w in sg_w))
                    except Exception:
                        pass
                piece = acc_text.strip()
                if _alnum_len(piece) >= min_chars:
                    cjk_seg_bounds.append((cur_len, piece, cut_abs))
            # 最后一个段落的结束就是候选末尾：后面没有剩余文本，不能作为切点
            if len(cjk_seg_bounds) >= 2:
                bounds = [(c, p) for c, p, _t in cjk_seg_bounds[:-1]]
                seg_cut_samples = cjk_seg_bounds[:-1]
            else:
                bounds = usable
        else:
            bounds = usable
        if not bounds:
            return None
        seg_start = float(segments[0][0])
        seg_end = float(segments[-1][1])
        # 候选起点之前的已确认前缀长度（字符）——用于判断“从当前候选起点开始的
        # 前缀是否足够长”；这里的 combined 仅包含当前候选（音频已切过前缀）。
        best_bound = None          # (end_idx, prefix_text, cut_rel_time)
        fallback_bound = None
        for bi, (end_idx, piece) in enumerate(bounds):
            # 该边界后必须有未说完的剩余文本（下一句已经开始）：不切在半句/刚结束处
            rest = combined[end_idx:].strip()
            if not rest:
                continue
            # 前缀文本 = 从候选开头到该边界的全部完整句；用整段前缀匹配词级时间戳
            prefix_text = combined[:end_idx].strip()
            if not prefix_text or not any(ch.isalnum() for ch in prefix_text):
                continue
            if seg_cut_samples:
                # 中文无标点退化路径：切点就是分段结束时刻（段边界，精确到词/段末）
                cut_rel = float(seg_cut_samples[bi][2])
            else:
                cut_rel = self._word_cut_time(combined, prefix_text, all_words, seg_start, seg_end)
            if cut_rel is None:
                continue
            if cut_rel < min_prefix_s or cut_rel > dur - min_remain_s:
                continue
            # 从当前候选起点算，到该边界的前缀时长与实质字数是否已达目标
            if cut_rel >= target_s or _alnum_len(prefix_text) >= target_chars:
                best_bound = (end_idx, prefix_text, cut_rel)
                fallback_bound = (end_idx, prefix_text, cut_rel)
            elif (fallback_bound is None
                  or cut_rel >= fallback_bound[2] + 0.01):
                # 仅作为“超长兜底”候选；要求本身不能太短（避免把 2 秒残句硬切出来）
                if (cut_rel >= max(min_prefix_s, target_s * 0.75)
                        or _alnum_len(prefix_text) >= max(min_chars, int(target_chars * 0.6))):
                    fallback_bound = (end_idx, prefix_text, cut_rel)
        if best_bound is None and fallback_bound is not None:
            # 超长兜底：候选累计超过 max_s 且已有“不太短”的完整句界，就在最新句界切
            if dur >= max_s:
                best_bound = fallback_bound
        if best_bound is None:
            # 还没到目标长度：本次不切、不剥文本（候选仍完整显示）
            return None
        end_idx, prefix_text, cut_rel = best_bound
        cut_samples = int(round(cut_rel * SAMPLE_RATE))
        if cut_samples <= 0 or cut_samples >= int(audio.size):
            return None
        if cut_samples <= prev_samples:
            return None
        prefix_text = prefix_text.strip()
        if not any(ch.isalnum() for ch in prefix_text):
            return None
        # 句界已“足够长”（达到目标时长或字数）且后面确实还有下一句 → 直接切。
        # 不再要求连续两次 partial 前缀完全一致（Whisper partial 对已说过内容的改写
        # 会让严格比较一直失败）；目标长度本身已能挡住过短碎片。
        # 执行拆分：用实际切出的样本数换算绝对音频时间（取整后和音频切点严格一致）
        seg_t_end = t_start + cut_samples / SAMPLE_RATE
        t_end_display = seg_t_end
        if self._segmenter is None:
            return None
        with self._jobs_cv:
            # 确认前缀：samples 非 0 表示这个 utt 已经被切过音频，后续兜底剥离
            # 文本时只认这种已确认前缀（未确认的候选前缀不能拿来剥文本）。
            self._utt_prefix[utt_id] = (cut_samples, prefix_text, res.language or (src_lang or ""))
            # 旧 utt 已截完前缀：迟到的旧 partial 一律作废（剩余音频用新 utt_id）
            self._cancelled.add(utt_id)
            self._partial_jobs.pop(utt_id, None)
        # 前缀音频（供 final 识别：用 ASR 返回的完整前缀文本，不必重识别；
        # 但翻译/落库需要统一的 final 流程，这里直接构造 final 结果）
        self._prefix_final_count += 1
        self._emit_final_from_text(
            prefix_text, res.language or (src_lang or ""), source,
            t_start, t_end_display, utt_id, src_lang, tgt_code, tgt_disp,
            extra_flag="prefix_final", audio_key=f"{self._session_id}:{utt_id}",
        )
        # 请求 Segmenter 把当前 utt 的剩余音频切成新 utt，继续接收后续帧
        self._segmenter.push_split(source, utt_id, cut_samples, prefix_text,
                                   res.language or (src_lang or ""))
        # 旧 utt 的 partial 任务作废（剩余会以新 utt_id 重新进入 partial）
        with self._tr_cv:
            self._tr_partials.pop(utt_id, None)
            self._tr_cv.notify()
        return True

    @staticmethod
    def _norm_text(s: str) -> str:
        """规范化用于比较（小写、去空白/标点）；仅用于前缀/词匹配，不用于展示。"""
        return "".join(ch.lower() for ch in (s or "") if ch.isalnum())

    @staticmethod
    def _word_cut_time(seg_text: str, sentence: str, words, seg_start: float,
                       seg_end: float) -> float | None:
        """在 segment 的词时间戳里定位 sentence 末尾对应的绝对段内时间。"""
        if not words:
            # 没有词级时间：按字符比例估算（保守，切在段末之前）
            if not seg_text:
                return None
            ratio = min(1.0, max(0.0, len(sentence) / max(1, len(seg_text))))
            return float(seg_start) + (float(seg_end) - float(seg_start)) * ratio
        # 累积词文本，找匹配 sentence 结束位置的词。按前缀匹配找第一个
        # 达到 target 长度的词；若词本身超出（例如 "today." 后又粘了下一个词）
        # 仍取该词结束时间（保守，界不会跳进下一句）。
        target = Pipeline._norm_text(sentence)
        if not target:
            return None
        acc = ""
        for ws, we, wt in words:
            acc += Pipeline._norm_text(wt)
            if len(acc) >= len(target):
                if acc[:len(target)] == target:
                    return float(we)
                # 累积文本与目标不一致（识别文本被改写/词表不同）：停止按词匹配
                break
        # 词级时间无法精确匹配（例如数字/标点被合并）：用字符比例保守估算，
        # 并限制在最后匹配到的词之后，避免把切点估计到已经说过的词之前。
        ratio = min(1.0, max(0.0, len(sentence) / max(1, len(seg_text))))
        return float(seg_start) + (float(seg_end) - float(seg_start)) * ratio

    def _emit_final_from_text(self, text: str, language: str, source: str,
                              t_start: float, t_end: float, utt_id: int,
                              src_lang, tgt_code: str, tgt_disp: str,
                              extra_flag: str | None = None,
                              audio_key: str | None = None) -> None:
        """用已识别好的文本发出一个 final（落库 + _on_asr_final + 翻译队列）。"""
        seg = SubtitleSegment(
            text=text,
            language=language or (src_lang or ""),
            source=source,
            is_final=True,
            t_start=max(0.0, t_start - self._t0),
            t_end=max(0.0, t_end - self._t0),
            ts=time.time(),
            session_id=self._session_id,
            extra={"utt_id": utt_id},
        )
        if extra_flag:
            seg.extra[extra_flag] = True
        if audio_key:
            seg.extra["audio_key"] = audio_key
        if seg.t_end is None:
            seg.t_end = seg.t_start
        if self.store is not None and self._session_id:
            try:
                seg.seg_id = self.store.add_segment(
                    self._session_id,
                    float(seg.t_start or 0.0),
                    float(seg.t_end or seg.t_start or 0.0),
                    seg.source,
                    seg.language,
                    seg.text,
                    "",
                    ts=seg.ts,
                )
            except Exception as exc:
                log.warning("落库失败：%s", exc)
        if self._record_dir is not None:
            self._refresh_record_subtitles()
        self._notify(self.cb._on_asr_final, SubtitleSegment(
            text=seg.text, translation="", language=seg.language,
            source=seg.source, is_final=True, seg_id=seg.seg_id,
            t_start=seg.t_start, t_end=seg.t_end, ts=seg.ts,
            session_id=seg.session_id, extra=dict(seg.extra),
        ))
        if self._translation_enabled:
            self._enqueue_translate({
                "kind": "final", "utt_id": utt_id, "seg": seg,
                "src_lang": language or (src_lang or "en"),
                "tgt_code": tgt_code, "tgt_disp": tgt_disp,
            })

    def _translate_worker(self) -> None:
        while True:
            task = self._next_translate_task()
            if task is None:
                break
            if self._stop_evt.is_set() and task.get("kind") != "final":
                continue
            if task.get("kind") == "partial":
                with self._jobs_cv:
                    if task.get("utt_id") in self._cancelled:
                        continue  # 最终结果已出，别再推旧的 partial
            seg: SubtitleSegment = task["seg"]
            if not self._translation_enabled:
                continue  # 翻译已被关闭，丢弃未处理任务（原文已显示）

            code = self._nllb_src(task["src_lang"])
            tgt_code = task["tgt_code"]
            if (not self._pair_supported(code, tgt_code)
                    or not self._needs_translation(seg.text, code, tgt_code)):
                if not self._translation_enabled:
                    continue
                if task.get("kind") == "partial":
                    utt_id = task.get("utt_id")
                    seq = int(task.get("seq", 0) or 0)
                    with self._jobs_cv:
                        if utt_id in self._cancelled:
                            continue
                    with self._tr_cv:
                        if utt_id is not None:
                            uid = int(utt_id)
                            if seq < int(self._tr_partial_seq.get(uid, 0)):
                                continue  # 已有更新一版 partial 入队，旧的不再推送
                            if seq < int(self._tr_emitted_seq.get(uid, 0)):
                                continue
                            self._tr_emitted_seq[uid] = seq
                self._apply_skipped_translation(seg)
                continue

            # 运行中刚打开翻译开关：模型可能还在加载，等它就绪再翻译
            waited = 0.0
            while (not self._translator.loaded and not self._stop_evt.is_set()
                   and not self._translator_failed
                   and self._translation_enabled and waited < 120.0):
                time.sleep(0.1)
                waited += 0.1
            if not self._translation_enabled:
                continue  # 翻译已被关闭，丢弃未处理任务（原文已显示）
            try:
                if self._translator.loaded:
                    out = self._translator.translate(seg.text, code, tgt_code)
                else:
                    out = ""
            except Exception as exc:
                log.warning("翻译异常：%s", exc)
                out = ""
            # 部分结果翻译慢：翻完发现该语音段已出 final（或已有更新的 partial 结果/译文
            # 推到界面）时，迟到的旧 partial 译文不再推给界面，避免字幕回跳 / 重复。
            if task.get("kind") == "partial":
                utt_id = task.get("utt_id")
                seq = int(task.get("seq", 0) or 0)
                with self._jobs_cv:
                    if utt_id in self._cancelled:
                        continue
                with self._tr_cv:
                    if utt_id is not None:
                        uid = int(utt_id)
                        if seq < int(self._tr_emitted_seq.get(uid, 0)):
                            continue   # 界面已有更新版本的 partial 译文
                        if seq < int(self._tr_partial_seq.get(uid, 0)):
                            continue   # 已有更新一版 partial 入队/推送
            seg.translation = out or ""
            if not self._translation_enabled:
                continue  # 翻译过程中被关闭：不把译文/带译文的 final 推给界面
            if seg.is_final:
                # 译文回填数据库，再把带译文的 final 推给界面
                if seg.seg_id and self.store is not None:
                    try:
                        self.store.update_segment_translation(seg.seg_id, seg.translation)
                    except Exception as exc:
                        log.warning("译文回填失败：%s", exc)
                if self._record_dir is not None:
                    self._refresh_record_subtitles()   # 译文更新后同步刷新 record 里的字幕副本
                self._notify(self.cb._on_final, seg)
            else:
                # 部分结果译文：仅在译文变化（或首次拿到译文）时再推一次
                if seg.translation:
                    utt_id = task.get("utt_id")
                    with self._jobs_cv:
                        if utt_id in self._cancelled:
                            continue  # 该语音段已出最终结果，丢弃迟到的部分译文
                    with self._tr_cv:
                        seq = int(task.get("seq", 0) or 0)
                        if utt_id is not None:
                            if seq < int(self._tr_emitted_seq.get(int(utt_id), 0)):
                                continue
                            self._tr_emitted_seq[int(utt_id)] = seq
                    self._notify(self.cb._on_partial, seg)

    def _nllb_src(self, whisper_lang: str) -> str:
        from ..translate.nllb import source_code_for

        src_override, _, _ = self._translate_settings
        # src_override 是 Whisper 语言码（如 "zh"），直接映射到 NLLB 语言码
        return source_code_for(src_override or whisper_lang or "en")
