"""Gemini on Vertex AI, via the google-genai SDK, with a disk cache and token logging.

    llm = VertexLLM()                      # model from $SAPL_MODEL (default below)
    resp = llm.generate(system, prompt, condition="a")   # "a" = SAPL text, "b" = JSON AST
    resp.text, resp.prompt_tokens, resp.output_tokens, resp.cached

Environment (see TESTING.md): GOOGLE_CLOUD_PROJECT, GOOGLE_CLOUD_LOCATION=global,
GOOGLE_GENAI_USE_VERTEXAI=True, and optionally SAPL_MODEL.

Disk cache: responses are stored under .cache/llm/<sha256>.json, keyed by model, condition,
temperature, system prompt, user prompt and schema hash. A repeated question costs nothing and
gives the same answer, so a live demo can be recorded beforehand and replayed with --offline.

Token log: every call (cached or not) is appended to logs/llm_calls.jsonl.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .flat import flat_schema
from .diagnostics import Diagnostic, SaplError

DEFAULT_MODEL = "gemini-3.8-flash"
DEFAULT_TEMPERATURE = 0.2
CACHE_DIR = Path(".cache/llm")
LOG_PATH = Path("logs/llm_calls.jsonl")


class LLMError(SaplError):
    pass


@dataclass
class LLMResponse:
    text: str
    model: str
    condition: str
    prompt_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    total_tokens: int = 0
    cached: bool = False
    latency_s: float = 0.0
    key: str = ""


DEFAULT_TIMEOUT_S = float(os.environ.get("SAPL_TIMEOUT", "90"))
THINKING_LEVELS = ("minimal", "low", "medium", "high")


def gemini_schema() -> dict:
    """Response schema for condition (b): the flat node-table AST (sapl/flat.py).

    History, kept for the report: the nested Pydantic schema was rejected ("ref loops ...
    of required fields"); unrolling the recursion into levels was then either very slow
    (12 levels) or rejected as too complex (6 levels), because Gemini expands every $ref
    into one flat schema. The node table has no $ref and no recursion at all.
    """
    return flat_schema()


def _schema_hash() -> str:
    return hashlib.sha256(json.dumps(gemini_schema(), sort_keys=True).encode()).hexdigest()[:16]


_FENCE = re.compile(r"```[a-zA-Z0-9_-]*\s*\n(.*?)\n?```", re.S)


def extract_program(text: str) -> tuple[str, bool]:
    """Strip markdown fences the model may add anyway. Returns (program, was_fenced)."""
    m = _FENCE.search(text)
    if m:
        return m.group(1).strip() + "\n", True
    return text.strip() + "\n", False


class VertexLLM:
    def __init__(self, model: str | None = None, temperature: float = DEFAULT_TEMPERATURE,
                 cache_dir: str | Path = CACHE_DIR, log_path: str | Path = LOG_PATH,
                 offline: bool = False, use_cache: bool = True, client=None,
                 timeout_s: float | None = None, verbose: bool | None = None,
                 thinking: str | None = None):
        self.model = model or os.environ.get("SAPL_MODEL") or DEFAULT_MODEL
        self.temperature = temperature
        self.cache_dir, self.log_path = Path(cache_dir), Path(log_path)
        self.offline, self.use_cache = offline, use_cache
        self.timeout_s = timeout_s or DEFAULT_TIMEOUT_S
        # Gemini 3 "thinking" dominates latency. None = the model's default; "low"/"minimal"
        # are much faster. Part of the cache key, so different levels never share answers.
        thinking = thinking or os.environ.get("SAPL_THINKING") or None
        if thinking in ("default", ""):
            thinking = None
        if thinking is not None and thinking not in THINKING_LEVELS:
            raise ValueError(f"thinking must be one of {THINKING_LEVELS} or 'default'")
        self.thinking = thinking
        self.verbose = sys.stderr.isatty() if verbose is None else verbose
        self._client = client
        self._lock = threading.Lock()      # the benchmark calls generate() from several threads

    # ---- plumbing ------------------------------------------------------------------
    def client(self):
        with self._lock:
            return self._make_client()

    def _make_client(self):
        if self._client is None:
            try:
                from google import genai
            except ImportError as e:
                raise LLMError(Diagnostic("llm", "E_LLM_SETUP", "google-genai is not installed",
                                          hint="pip install -r requirements.txt")) from e
            if not os.environ.get("GOOGLE_CLOUD_PROJECT"):
                raise LLMError(Diagnostic(
                    "llm", "E_LLM_SETUP", "GOOGLE_CLOUD_PROJECT is not set",
                    hint="See TESTING.md > Milestone 3 > Step 0 (export the Vertex AI variables)."))
            from google.genai import types
            # kept on self: a temporary client gets closed early. Timeout is in milliseconds.
            # Retries: up to 3 attempts, only for HTTP 429/5xx (rate limits, server errors).
            self._client = genai.Client(http_options=types.HttpOptions(
                timeout=int(self.timeout_s * 1000),
                retry_options=types.HttpRetryOptions(attempts=3, http_status_codes=[429, 500, 502,
                                                                                   503, 504])))
        return self._client

    def cache_key(self, system: str, prompt: str, condition: str) -> str:
        blob = json.dumps({"model": self.model, "condition": condition,
                           "temperature": self.temperature, "system": system, "prompt": prompt,
                           "schema": _schema_hash() if condition == "b" else None,
                           **({"thinking": self.thinking} if self.thinking else {})},
                          sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    def _log(self, resp: LLMResponse) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        rec = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), **asdict(resp)}
        rec.pop("text")
        with self._lock, self.log_path.open("a") as f:
            f.write(json.dumps(rec) + "\n")

    # ---- main entry --------------------------------------------------------------------
    def generate(self, system: str, prompt: str, condition: str = "a") -> LLMResponse:
        key = self.cache_key(system, prompt, condition)
        path = self.cache_dir / f"{key}.json"
        if self.use_cache and path.exists():
            data = json.loads(path.read_text())
            resp = LLMResponse(**{**data, "cached": True})   # keeps the original latency
            self._log(resp)
            return resp
        if self.offline:
            raise LLMError(Diagnostic(
                "llm", "E_CACHE_MISS", "offline mode: this exact request is not in the cache",
                hint="Run the same command once without --offline (with Vertex AI set up) to "
                     "record it."))

        from google.genai import types
        cfg = dict(system_instruction=system, temperature=self.temperature)
        if condition == "b":
            cfg.update(response_mime_type="application/json", response_json_schema=gemini_schema())
        if self.thinking:
            cfg["thinking_config"] = types.ThinkingConfig(thinking_level=self.thinking.upper())
        if self.verbose:
            think = f", thinking {self.thinking}" if self.thinking else ""
            print(f"  waiting for {self.model} (condition {condition}{think}, timeout "
                  f"{self.timeout_s:.0f}s)... no input needed", file=sys.stderr, flush=True)
        start = time.time()
        try:
            raw = self.client().models.generate_content(
                model=self.model, contents=prompt, config=types.GenerateContentConfig(**cfg))
        except LLMError:
            raise
        except Exception as e:  # network, auth, quota, retired model...
            raise LLMError(_explain_api_error(e, self.model, self.timeout_s)) from None
        usage = getattr(raw, "usage_metadata", None)
        u = (lambda name: int(getattr(usage, name, 0) or 0)) if usage else (lambda name: 0)
        resp = LLMResponse(
            text=raw.text or "", model=self.model, condition=condition,
            prompt_tokens=u("prompt_token_count"), output_tokens=u("candidates_token_count"),
            thinking_tokens=u("thoughts_token_count"), total_tokens=u("total_token_count"),
            cached=False, latency_s=round(time.time() - start, 2), key=key)
        if self.use_cache:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".tmp{threading.get_ident()}")
            tmp.write_text(json.dumps(asdict(resp), indent=2))
            tmp.replace(path)                    # atomic: a crash never leaves half a file
        self._log(resp)
        return resp


def _explain_api_error(e: Exception, model: str, timeout_s: float = 0) -> Diagnostic:
    msg = str(e) or type(e).__name__
    hint = "Check your Vertex AI setup (TESTING.md, Milestone 3, Step 0)."
    if "timeout" in type(e).__name__.lower() or "timed out" in msg.lower() \
            or "deadline" in msg.lower():
        return Diagnostic("llm", "E_LLM_TIMEOUT", f"no answer from {model} within {timeout_s:.0f}s",
                          hint="Try again, or allow more time: `export SAPL_TIMEOUT=180`.")
    if "404" in msg or "NOT_FOUND" in msg:
        hint = (f"Model '{model}' is not available to this project (it may be retired). "
                "Set another one, e.g. `export SAPL_MODEL=gemini-3.5-flash-lite`, or pass --model.")
    elif "403" in msg or "PERMISSION_DENIED" in msg:
        hint = "Enable the Vertex AI API for the project and check IAM (role: Vertex AI User)."
    elif "credentials" in msg.lower():
        hint = "Run `gcloud auth application-default login`."
    elif "429" in msg or "RESOURCE_EXHAUSTED" in msg:
        hint = "Quota or rate limit reached; wait a minute and retry."
    elif "400" in msg and "thinking" in msg.lower():
        hint = "This model does not accept that thinking level: use --thinking default."
    elif "400" in msg and "schema" in msg.lower():
        hint = "Gemini rejected the JSON response schema (condition b). Report this message."
    return Diagnostic("llm", "E_LLM_CALL", msg[:400], hint=hint)


class FakeLLM:
    """Deterministic stand-in for tests and offline demos: returns canned replies in order."""

    def __init__(self, replies: list[str], model: str = "fake-model"):
        self.replies, self.model = list(replies), model
        self.calls: list[tuple[str, str, str]] = []

    def generate(self, system: str, prompt: str, condition: str = "a") -> LLMResponse:
        self.calls.append((system, prompt, condition))
        text = self.replies.pop(0) if self.replies else ""
        n = len(prompt.split())
        return LLMResponse(text=text, model=self.model, condition=condition,
                           prompt_tokens=n, output_tokens=len(text.split()),
                           total_tokens=n + len(text.split()))
