"""faster-whisper 封装：模型下载/加载、单段音频转写。"""
from __future__ import annotations

import logging
import os
import sys
import threading
from dataclasses import dataclass

import numpy as np

from .. import config

log = logging.getLogger(__name__)


@dataclass
class AsrResult:
    text: str
    language: str
    language_probability: float
    duration: float
    # 分段信息（相对本段音频起点，秒）：
    # [(start, end, text, [(word_start, word_end, word_text), ...]), ...]
    # 供实时管线在长句候选里定位“完整句子的句末音频时刻”，把已确认前缀
    # 做音频级切分后作为 final 发出；为空时上层退化为不拆分。
    segments: list[tuple[float, float, str, list[tuple[float, float, str]]]] | None = None


def _download_snapshot(repo: str, model_dir, tracker=None) -> None:
    """下载 HuggingFace 仓库到 model_dir（无控制台环境下也不写进度条）。

    - tracker: 可选 DownloadProgressTracker；用于捕获进度，也用于判断是否被用户取消。
    - 站点回退：先试官方站 https://huggingface.co，失败（网络不可达/超时等）再依次试
      config.mirror_endpoints()（huggingface_mirrors.txt 里的镜像，内置 hf-mirror.com）。
    - 取消：tracker.cancel() 后，tqdm 进度回调抛 DownloadCancelled 打断下载并向上传播。
    """
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    from huggingface_hub import snapshot_download

    from ..core.download import DownloadCancelled, run_abortable

    if tracker is None:
        try:
            from huggingface_hub.utils import disable_progress_bars

            disable_progress_bars()
        except Exception:
            pass

    endpoints = config.download_endpoints()
    last_err: Exception | None = None
    for idx, endpoint in enumerate(endpoints):
        if tracker is not None and tracker.is_cancelled:
            raise DownloadCancelled("下载已中断")
        if tracker is not None and (idx > 0 or tracker.endpoint != (endpoint or "").rstrip("/")):
            tracker.reset_for_endpoint(endpoint)  # 切换站点：进度归零，UI 显示镜像地址
        kwargs = {"local_dir": str(model_dir)}
        if endpoint != config.HF_DEFAULT_ENDPOINT:
            kwargs["endpoint"] = endpoint
        if tracker is not None:
            kwargs["tqdm_class"] = tracker.make_tqdm_class()

        def _call(kw=kwargs):
            # 不同 huggingface_hub 版本参数略有差异：local_dir_use_symlinks 在新版被忽略/告警，
            # 仅在不支持时回退。统一用 try 自适应。
            try:
                return snapshot_download(repo, local_dir_use_symlinks=False, **kw)
            except TypeError:
                return snapshot_download(repo, **kw)

        try:
            # 放到后台线程执行并轮询取消：点 ✕ 后即使底层卡在网络调用里也能立即返回
            run_abortable(_call, tracker)
            config.remember_working_endpoint(endpoint)   # 后续模型优先用这个可用站点
            return
        except DownloadCancelled:
            raise
        except Exception as exc:
            # 取消过程中抛出的底层异常（网络读写被打断）也按取消处理
            if tracker is not None and tracker.is_cancelled:
                raise DownloadCancelled("下载已中断") from exc
            last_err = exc
            if idx + 1 < len(endpoints):
                log.warning("从 %s 下载失败：%s；尝试下一个站点", endpoint, exc)
                continue
            raise
    if last_err is not None:
        raise last_err


def detect_device(preferred: str = "auto") -> tuple[str, str]:
    """返回 (device, compute_type)。GPU 不可用时回退 CPU。"""
    bad_cuda = os.environ.get("LIVESUB_FORCE_CPU") == "1"
    if preferred in ("auto", "cuda") and not bad_cuda:
        try:
            import ctranslate2

            if ctranslate2.get_cuda_device_count() > 0:
                return "cuda", "int8_float16"
        except Exception:
            pass
    return "cpu", "int8"


class WhisperEngine:
    """单实例 faster-whisper，线程安全（内部加锁串行）。"""

    def __init__(self) -> None:
        self._model = None
        self._lock = threading.Lock()
        self._model_name: str | None = None
        self._device = "cpu"
        self._compute_type = "int8"
        self.load_error: str | None = None

    @property
    def loaded(self) -> bool:
        return self._model is not None

    @property
    def device(self) -> str:
        return self._device

    @property
    def model_name(self) -> str | None:
        return self._model_name

    def load(self, model_name: str, preferred_device: str = "auto", progress_cb=None,
             download_cb=None, tracker=None) -> None:
        """加载（必要时下载）模型。模型已加载为同名则跳过。

        download_cb: 可选下载进度回调 fn(info: dict)，见 DownloadProgressTracker。
        tracker: 可选由调用方创建的 DownloadProgressTracker（用于取消下载）。
        """
        from ..core.download import DownloadCancelled

        with self._lock:
            if self._model is not None and self._model_name == model_name:
                return
            self.release()
            device, compute_type = detect_device(preferred_device)
            model_dir = config.MODELS_DIR / f"whisper-{model_name}"
            try:
                self._model = self._create_model(model_name, model_dir, device, compute_type,
                                                 progress_cb, download_cb, tracker)
                self._device, self._compute_type = device, compute_type
            except DownloadCancelled:
                raise   # 用户中断下载：不重试、不回退 CPU
            except Exception as exc:  # GPU 失败回退 CPU
                if device != "cpu":
                    log.warning("Whisper GPU 加载失败，回退 CPU: %s", exc)
                    if progress_cb:
                        progress_cb(f"GPU 加载失败，回退 CPU：{exc}")
                    self._model = self._create_model(model_name, model_dir, "cpu", "int8",
                                                     progress_cb, download_cb, tracker)
                    self._device, self._compute_type = "cpu", "int8"
                else:
                    self.load_error = f"模型加载失败：{exc}"
                    raise
            self._model_name = model_name
            self.load_error = None

    def _create_model(self, model_name, model_dir, device, compute_type, progress_cb,
                      download_cb=None, tracker=None):
        from faster_whisper import WhisperModel

        repo = config.WHISPER_MODELS.get(model_name)
        if repo is None:
            raise ValueError(f"未知的 Whisper 模型：{model_name}")
        # 统一存放：models/whisper-<name>/{model.bin, tokenizer.json, ...}
        # 用 model.bin 的大小判断下载是否完整（最小的 small 模型也有 ~480MB，
        # 残留的 0/1 字节占位文件不应被当作有效模型）。
        model_bin = model_dir / "model.bin"
        has_local = (
            model_bin.exists()
            and model_bin.stat().st_size > 50 * 1024 * 1024
            and (model_dir / "tokenizer.json").exists()
        )
        if not has_local:
            if progress_cb:
                progress_cb(f"首次使用需下载模型 {model_name}（约 0.5–3GB）…")
            if tracker is None and download_cb is not None:
                from ..core.download import DownloadProgressTracker

                tracker = DownloadProgressTracker(model_name, repo, download_cb,
                                                  endpoint=config.download_endpoints()[0])
            if tracker is not None:
                tracker._emit(force=True)  # 立即上报一次（0%，带模型名/网址）
            try:
                _download_snapshot(repo, model_dir, tracker=tracker)
            except Exception:
                if tracker is not None and tracker.is_cancelled:
                    tracker.mark_cancelled()
                raise
            else:
                if tracker is not None:
                    tracker.finish()
        source = str(model_dir)
        if progress_cb:
            progress_cb(f"正在加载语音识别模型 {model_name}（{device}/{compute_type}）…")
        model = WhisperModel(
            source,
            device=device,
            compute_type=compute_type,
            download_root=str(config.MODELS_DIR),
            local_files_only=True,
            cpu_threads=max(2, (os.cpu_count() or 4) // 2),
        )
        return model

    def release(self) -> None:
        self._model = None
        self._model_name = None
        try:
            import gc

            gc.collect()
            # 仅在环境里本就装了 torch 时顺手清理显存；默认不引入 torch 依赖
            # （faster-whisper / CTranslate2 推理不需要 torch，打包时可 exclude 掉几百 MB）。
            torch_mod = sys.modules.get("torch")
            if torch_mod is not None:
                try:
                    if torch_mod.cuda.is_available():
                        torch_mod.cuda.empty_cache()
                except Exception:
                    pass
        except Exception:
            pass

    def transcribe(
        self,
        audio: np.ndarray,
        language: str | None = None,
        beam_size: int = 1,
        vad_filter: bool = False,
    ) -> AsrResult:
        """转写一段 16k 单声道 float32 音频。"""
        if self._model is None:
            raise RuntimeError("Whisper 模型尚未加载")
        audio = np.ascontiguousarray(audio, dtype=np.float32)
        if audio.size == 0:
            return AsrResult("", language or "", 0.0, 0.0)
        def _run(word_ts: bool):
            return self._model.transcribe(
                audio,
                language=language,
                beam_size=beam_size,
                vad_filter=vad_filter,
                # 词级时间戳用于准确回溯句末在音频中的位置（为什么需要：
                # 候选长句里已经出现完整句子时，上层会把这段音频按句末时刻切成
                # 前缀 final 和剩余候选，避免 final 时整段重识别再剥离前缀）
                word_timestamps=word_ts,
                condition_on_previous_text=False,
                without_timestamps=False,
                temperature=0.0,
                no_speech_threshold=0.6,
                compression_ratio_threshold=2.4,
            )

        with self._lock:
            try:
                segments, info = _run(True)
            except TypeError:
                # 旧版 faster-whisper 可能不支持 word_timestamps 参数：退回无词级时间
                segments, info = _run(False)
            parts = []
            segs_out: list[tuple[float, float, str, list[tuple[float, float, str]]]] = []
            dur = float(audio.size / 16000.0)
            for seg in segments:
                t = (seg.text or "").strip()
                if not t:
                    continue
                st = self._clamp_ts(getattr(seg, "start", 0.0), 0.0, dur)
                en = self._clamp_ts(getattr(seg, "end", 0.0), st, dur)
                words: list[tuple[float, float, str]] = []
                for w in (getattr(seg, "words", None) or []):
                    wt = str(getattr(w, "word", "") or "").strip()
                    if not wt:
                        continue
                    ws = self._clamp_ts(getattr(w, "start", 0.0), st, dur)
                    we = self._clamp_ts(getattr(w, "end", 0.0), ws, dur)
                    words.append((ws, we, wt))
                parts.append(t)
                segs_out.append((st, en, t, words))
            text = " ".join(parts).strip()
            # 清理 whisper 常见的重复标点/空白
            text = " ".join(text.split())
            return AsrResult(
                text=text,
                language=getattr(info, "language", language) or (language or ""),
                language_probability=float(getattr(info, "language_probability", 0.0) or 0.0),
                duration=dur,
                segments=segs_out,
            )

    @staticmethod
    def _clamp_ts(value, lo: float, hi: float) -> float:
        try:
            v = float(value)
        except (TypeError, ValueError):
            v = lo
        if v != v:  # NaN
            v = lo
        return max(float(lo), min(float(hi), v))
