"""OPUS-MT 中英快速翻译（CTranslate2 int8，Marian 架构，en<->zh）。

与 NLLB 不同，OPUS-MT 是中英双向两个独立小模型（约 80MB/个），只支持
英语<->中文；首次选择该后端时按需下载（与 NLLB 相同的镜像回退/进度/取消逻辑）。
分词用模型目录自带的 source.spm / target.spm（sentencepiece），不依赖 transformers。
"""
from __future__ import annotations

import json
import logging
import os
import threading
from collections import OrderedDict

from .. import config
from .nllb import join_translations, split_long_text

log = logging.getLogger(__name__)

# 两个方向需要的文件（CTranslate2 转换版仓库，~80MB/个）
_OPUS_FILES = (
    "model.bin",
    "config.json",
    "shared_vocabulary.json",
    "source.spm",
    "target.spm",
)
_OPUS_OPTIONAL_FILES = ("vocab.json",)

# NLLB 语言码 -> OPUS 方向代码
_NLLB_TO_OPUS = {
    "eng_Latn": "en",
    "zho_Hans": "zh",
    "zho_Hant": "zh",
    "zh": "zh",
    "en": "en",
}

# en->zh 多目标模型的目标语言前缀（简体中文）
_OPUS_TARGET_PREFIX = {
    ("en", "zh"): ">>cmn_Hans<<",
}


def opus_direction(src_code: str, tgt_code: str) -> tuple[str, str] | None:
    """把 NLLB 语言码映射为 OPUS 方向；不支持的组合返回 None。"""
    src = _NLLB_TO_OPUS.get((src_code or "").strip())
    tgt = _NLLB_TO_OPUS.get((tgt_code or "").strip())
    if not src or not tgt or src == tgt:
        return None
    if (src, tgt) not in config.OPUS_MT_REPOS:
        return None
    return src, tgt


def opus_model_dir(direction: tuple[str, str]):
    src, tgt = direction
    return config.MODELS_DIR / f"opus-mt-{src}-{tgt}-ct2"


def ensure_opus_model(direction: tuple[str, str], progress_cb=None, download_cb=None, tracker=None) -> str:
    """确保指定方向的 OPUS-MT 模型存在（缺文件时按站点回退下载），返回模型目录。"""
    src, tgt = direction
    repo = config.OPUS_MT_REPOS.get(direction)
    if not repo:
        raise ValueError(f"不支持的 OPUS-MT 翻译方向：{src}->{tgt}")
    model_dir = opus_model_dir(direction)
    model_bin = model_dir / "model.bin"
    complete = (
        model_bin.exists()
        and model_bin.stat().st_size > 50 * 1024 * 1024   # OPUS-MT int8 约 80MB
        and all((model_dir / f).exists() for f in ("source.spm", "target.spm", "config.json"))
    )
    if complete:
        return str(model_dir)
    model_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    from huggingface_hub import hf_hub_download

    from ..core.download import DownloadCancelled, DownloadProgressTracker

    model_name = f"opus-mt-{src}-{tgt}-ct2-int8"
    if tracker is None and download_cb is not None:
        tracker = DownloadProgressTracker(model_name, repo, download_cb,
                                          endpoint=config.download_endpoints()[0])
    if tracker is None:
        try:
            from huggingface_hub.utils import disable_progress_bars

            disable_progress_bars()
        except Exception:
            pass
    if progress_cb:
        progress_cb("首次使用需下载 OPUS-MT 翻译模型（约 80MB）…")

    def _pending_files() -> list[str]:
        return [f for f in _OPUS_FILES
                if not ((model_dir / f).exists()
                        and (f != "model.bin" or model_bin.stat().st_size > 50 * 1024 * 1024))]

    pending = _pending_files()
    if tracker is not None:
        tracker.set_file_total(len(pending))
        tracker._emit(force=True)

    endpoints = config.download_endpoints()
    last_err: Exception | None = None
    done = False
    try:
        for idx, endpoint in enumerate(endpoints):
            if tracker is not None and tracker.is_cancelled:
                raise DownloadCancelled("下载已中断")
            if idx > 0:
                pending = _pending_files()
                if not pending:
                    done = True
                    break
            if tracker is not None and (idx > 0 or tracker.endpoint != endpoint.rstrip("/")):
                tracker.reset_for_endpoint(endpoint)
                if idx > 0:
                    tracker.set_file_total(len(pending))
            ok = True
            for fname in pending:
                if tracker is not None and tracker.is_cancelled:
                    raise DownloadCancelled("下载已中断")
                try:
                    kwargs = {"local_dir": str(model_dir)}
                    if endpoint != config.HF_DEFAULT_ENDPOINT:
                        kwargs["endpoint"] = endpoint
                    if tracker is not None:
                        kwargs["tqdm_class"] = tracker.make_tqdm_class()

                    def _call(fn=fname, kw=kwargs):
                        return hf_hub_download(repo_id=repo, filename=fn, **kw)

                    from ..core.download import run_abortable

                    run_abortable(_call, tracker)
                except DownloadCancelled:
                    raise
                except Exception as exc:
                    if tracker is not None and tracker.is_cancelled:
                        raise DownloadCancelled("下载已中断") from exc
                    if fname in ("model.bin", "source.spm", "target.spm", "config.json"):
                        last_err = RuntimeError(f"OPUS-MT 模型下载失败（{fname}）：{exc}")
                        log.warning("从 %s 下载 OPUS-MT 模型失败：%s", endpoint, exc)
                        ok = False
                        break
                    log.debug("跳过可选文件 %s: %s", fname, exc)
                if tracker is not None:
                    tracker.note_file_done()
            if ok and not _pending_files():
                # 可选文件（vocab.json：部分仓库没有，缺失时按 shared_vocabulary 分词）
                for opt in _OPUS_OPTIONAL_FILES:
                    if (model_dir / opt).exists():
                        continue
                    try:
                        kwargs = {"local_dir": str(model_dir)}
                        if endpoint != config.HF_DEFAULT_ENDPOINT:
                            kwargs["endpoint"] = endpoint
                        if tracker is not None:
                            kwargs["tqdm_class"] = tracker.make_tqdm_class()
                        hf_hub_download(repo_id=repo, filename=opt, **kwargs)
                    except Exception:
                        pass
                done = True
                config.remember_working_endpoint(endpoint)
                break
            if not ok and idx + 1 < len(endpoints):
                continue
    except DownloadCancelled:
        if tracker is not None:
            tracker.mark_cancelled()
        raise
    if tracker is not None:
        tracker.finish()
    if not done and last_err is not None:
        raise last_err
    if not done:
        raise RuntimeError("OPUS-MT 模型下载未完成")
    return str(model_dir)


class OpusTranslator:
    """CTranslate2 OPUS-MT（en<->zh）翻译器。线程安全（内部加锁串行）。"""

    def __init__(self) -> None:
        self._models: dict[tuple[str, str], object] = {}
        self._sp: dict[tuple[str, str], tuple] = {}
        self._vocab: dict[tuple[str, str], set[str]] = {}
        self._lock = threading.Lock()
        self._cache: "OrderedDict[tuple[str, str, str], str]" = OrderedDict()
        self._cache_max = 512
        self._device = "cpu"
        self._loaded = False
        self.load_error: str | None = None

    @property
    def loaded(self) -> bool:
        return self._loaded

    @property
    def device(self) -> str:
        return self._device

    def load(self, preferred_device: str = "auto", progress_cb=None, download_cb=None,
             tracker=None, directions: list[tuple[str, str]] | None = None) -> None:
        """加载 en->zh / zh->en 模型（使用同一个设备）。"""
        with self._lock:
            if self._loaded:
                return
            dirs = directions or list(config.OPUS_MT_REPOS.keys())
            try:
                from ..asr.whisper_engine import detect_device

                device, _ = detect_device(preferred_device)
            except Exception:
                device = "cpu"
            import ctranslate2
            import sentencepiece as spm

            for direction in dirs:
                model_dir = ensure_opus_model(direction, progress_cb, download_cb, tracker=tracker)
                model = None
                if device == "cuda":
                    try:
                        model = ctranslate2.Translator(model_dir, device="cuda", compute_type="int8_float16")
                    except Exception as exc:
                        log.warning("OPUS-MT GPU 加载失败，回退 CPU: %s", exc)
                if model is None:
                    model = ctranslate2.Translator(model_dir, device="cpu", compute_type="int8")
                    if not self._device or device != "cuda":
                        self._device = "cpu"
                else:
                    self._device = "cuda"
                src_sp = spm.SentencePieceProcessor()
                src_sp.Load(os.path.join(model_dir, "source.spm"))
                tgt_sp = spm.SentencePieceProcessor()
                tgt_sp.Load(os.path.join(model_dir, "target.spm"))
                vocab = None
                vocab_path = os.path.join(model_dir, "vocab.json")
                if os.path.exists(vocab_path):
                    try:
                        with open(vocab_path, encoding="utf-8") as f:
                            vocab = set(json.load(f).keys())
                    except Exception:
                        vocab = None
                self._models[direction] = model
                self._sp[direction] = (src_sp, tgt_sp)
                self._vocab[direction] = vocab or set()
            self._loaded = True
            self.load_error = None

    def release(self) -> None:
        self._models.clear()
        self._sp.clear()
        self._vocab.clear()
        self._cache.clear()
        self._loaded = False

    def translate(self, text: str, src_lang: str = "eng_Latn", tgt_lang: str = "zho_Hans") -> str:
        """翻译一条文本；不支持的语向/失败返回空串。"""
        text = (text or "").strip()
        if not text:
            return ""
        direction = opus_direction(src_lang, tgt_lang)
        if direction is None:
            return ""
        if direction[0] == direction[1]:
            return text
        key = (text, direction[0], direction[1])
        with self._lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                return self._cache[key]
        try:
            out = self._translate_uncached(text, direction)
        except Exception as exc:
            log.warning("OPUS-MT 翻译失败：%s", exc)
            return ""
        with self._lock:
            self._cache[key] = out
            while len(self._cache) > self._cache_max:
                self._cache.popitem(last=False)
        return out

    def _translate_uncached(self, text: str, direction: tuple[str, str]) -> str:
        if not self._loaded or direction not in self._models:
            raise RuntimeError("OPUS-MT 翻译模型尚未加载")
        segments = split_long_text(text, None)
        outputs = [self._translate_one(seg, direction) for seg in segments]
        outputs = [o for o in outputs if o]
        if not outputs:
            return ""
        if len(outputs) == 1:
            return outputs[0]
        return join_translations(outputs, "zho_Hans" if direction[1] == "zh" else "eng_Latn")

    def _translate_one(self, text: str, direction: tuple[str, str]) -> str:
        src_sp, tgt_sp = self._sp[direction]
        pieces = src_sp.encode(text, out_type=str)
        vocab = self._vocab.get(direction)
        if vocab:
            pieces = [p if p in vocab else "<unk>" for p in pieces]
        prefix = _OPUS_TARGET_PREFIX.get(direction)
        tokens = ([prefix] if prefix else []) + pieces + ["</s>"]
        with self._lock:
            results = self._models[direction].translate_batch(
                [tokens],
                beam_size=2,
                max_decoding_length=int(min(512, max(32, len(pieces) * 2.5 + 16))),
                no_repeat_ngram_size=3,
                repetition_penalty=1.05,
            )
        hyp = results[0].hypotheses[0]
        hyp = [t for t in hyp if t not in ("</s>", "<pad>", "<unk>")]
        return tgt_sp.decode_pieces(hyp).strip()

    def translate_batch(self, texts: list[str], src_langs: list[str], tgt_lang: str = "zho_Hans") -> list[str]:
        return [self.translate(t, s, tgt_lang) for t, s in zip(texts, src_langs)]
