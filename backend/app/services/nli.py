"""Second opinion on "supported" verdicts, from a small local NLI model.

The costliest mistake of a verdict LLM is calling a wrong sentence "supported": nothing is
highlighted and the error goes unnoticed. A natural language inference model reads each
sentence of the evidence next to the claim and tells whether it entails or contradicts it.
It is used only to doubt a "supported" verdict, never to give one: on its own it also passes
some wrong claims (measured in eval/README.md).

The model (multilingual, MIT, about 340 MB) compares a Japanese claim with English evidence
directly. It is downloaded once from Hugging Face into `RERANKER_CACHE_DIR` and runs on the CPU.
Checks do not wait for that download: until it ends, verdicts stand without a second opinion.
The thresholds below belong to this model, so the model is not a setting.
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
from pathlib import Path
from typing import Protocol

import numpy as np

from app.config import Settings

log = logging.getLogger(__name__)

MODEL = "MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7"
REVISION = "b5113eb38ab63efdd7f280f8c144ea8b13f978ce"
# Order of the model's outputs (config.json id2label)
ENTAILMENT, CONTRADICTION = 0, 2

# Doubt the verdict when no evidence sentence clearly entails the claim and one contradicts it
MAX_ENTAILMENT = 0.5
MIN_CONTRADICTION = 0.7

_BATCH = 16
_MAX_TOKENS = 512
_RETRY_SECONDS = 60
# An ASCII period ends a sentence only before whitespace: "3.57%" stays in one piece
_SENTENCE_END_RE = re.compile(r"(?<=[。．！？])|(?<=[.!?])\s+")
_MIN_SENTENCE_CHARS = 8


class ContradictionChecker(Protocol):
    async def doubts(self, claim: str, passages: list[str]) -> bool:
        """Whether the passages seem to contradict the claim rather than support it."""
        ...


def evidence_sentences(passages: list[str]) -> list[str]:
    """Distinct sentences; line breaks from PDF layout are not sentence ends."""
    sentences = (
        s.strip() for p in passages for s in _SENTENCE_END_RE.split(re.sub(r"\s+", " ", p))
    )
    return list(dict.fromkeys(s for s in sentences if len(s) >= _MIN_SENTENCE_CHARS))


def is_doubtful(entailment: float, contradiction: float) -> bool:
    return entailment < MAX_ENTAILMENT and contradiction > MIN_CONTRADICTION


class NliChecker:
    def __init__(self, cache_dir: Path | None = None) -> None:
        self.cache_dir = cache_dir
        self.error: str | None = None  # why the model could not be loaded (for diagnostics)
        self.downloading = False
        self._failed_at = 0.0
        self._model = None
        self._load_lock = threading.Lock()

    def _file(self, name: str) -> str:
        from huggingface_hub import hf_hub_download

        def get(local_only: bool) -> str:
            return hf_hub_download(
                MODEL,
                name,
                revision=REVISION,
                cache_dir=self.cache_dir,
                local_files_only=local_only,
                token=False,  # public model: do not send the user's own Hugging Face login
            )

        try:
            return get(True)  # once downloaded, load without any connection
        except Exception:
            log.info("downloading %s of %s", name, MODEL)
            self.downloading = True  # until _load ends, so that it stays set between files
            return get(False)

    def _load(self):
        with self._load_lock:  # warm_up and the first check may both try to load
            if self._model is not None:
                return self._model
            if self.error and time.monotonic() - self._failed_at < _RETRY_SECONDS:
                raise RuntimeError(self.error)  # offline: do not make every claim wait
            try:
                import onnxruntime
                from tokenizers import Tokenizer

                tokenizer = Tokenizer.from_file(self._file("tokenizer.json"))
                tokenizer.enable_truncation(_MAX_TOKENS, strategy="only_first")
                tokenizer.enable_padding()
                session = onnxruntime.InferenceSession(
                    self._file("onnx/model_quantized.onnx"), providers=["CPUExecutionProvider"]
                )
            except Exception as e:
                self.error, self._failed_at = f"{type(e).__name__}: {e}", time.monotonic()
                raise
            finally:
                self.downloading = False
            self.error = None
            self._model = (tokenizer, session)
            log.info("NLI model loaded: %s", MODEL)
            return self._model

    def _scores(self, claim: str, passages: list[str]) -> tuple[float, float]:
        sentences = evidence_sentences(passages)
        if not sentences:
            return 0.0, 0.0
        tokenizer, session = self._load()
        wanted = {i.name for i in session.get_inputs()}
        logits = []
        # Similar lengths together: less padding to compute
        sentences.sort(key=len)
        for i in range(0, len(sentences), _BATCH):
            enc = tokenizer.encode_batch([(s, claim) for s in sentences[i : i + _BATCH]])
            inputs = {
                "input_ids": [e.ids for e in enc],
                "attention_mask": [e.attention_mask for e in enc],
                "token_type_ids": [e.type_ids for e in enc],
            }
            feed = {k: np.array(v, dtype=np.int64) for k, v in inputs.items() if k in wanted}
            logits.append(session.run(None, feed)[0])
        z = np.concatenate(logits)
        p = np.exp(z - z.max(axis=1, keepdims=True))
        p /= p.sum(axis=1, keepdims=True)
        return float(p[:, ENTAILMENT].max()), float(p[:, CONTRADICTION].max())

    async def scores(self, claim: str, passages: list[str]) -> tuple[float, float]:
        """Highest entailment and highest contradiction (0-1) over all evidence sentences."""
        return await asyncio.to_thread(self._scores, claim, passages)

    async def doubts(self, claim: str, passages: list[str]) -> bool:
        """Raises while the model is being downloaded; loading it from disk is waited for."""
        if self._model is None:
            await self._loaded_unless_downloading()
        return is_doubtful(*await self.scores(claim, passages))

    async def _loaded_unless_downloading(self) -> None:
        load: asyncio.Task[None] | None = None
        while not self.downloading:
            load = load or asyncio.create_task(self.warm_up())
            done, _ = await asyncio.wait({load}, timeout=0.1)
            if done:
                return load.result()
        if load:  # goes on in the background; its failure is kept in `error`
            load.add_done_callback(lambda t: t.cancelled() or t.exception())
        raise RuntimeError("the NLI model is still being downloaded")

    async def warm_up(self) -> None:
        await asyncio.to_thread(self._load)


def nli_needed(settings: Settings) -> bool:
    """Without an LLM there are no verdicts to doubt, so nothing is downloaded either."""
    return settings.nli_check and bool(settings.strict_llm_model or settings.light_llm_model)


def make_nli(settings: Settings) -> NliChecker | None:
    return NliChecker(settings.reranker_cache_dir) if nli_needed(settings) else None
