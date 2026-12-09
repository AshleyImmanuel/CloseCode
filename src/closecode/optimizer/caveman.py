"""Caveman-style deterministic prompt and memory compression preserving code, paths, and errors verbatim."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

_CODE_FENCE_RE = re.compile(r"(```[\s\S]*?```)")
_INLINE_CODE_RE = re.compile(r"(`[^`\n]+`)")

_FILLER_PHRASES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:in order to)\b", re.IGNORECASE), "to"),
    (re.compile(r"\b(?:please make sure to|please note that|keep in mind that|it is important to)\b", re.IGNORECASE), ""),
    (re.compile(r"\b(?:you should|you can|we need to|we should)\b", re.IGNORECASE), ""),
    (re.compile(r"\b(?:currently|essentially|basically|actually|simply|just)\b", re.IGNORECASE), ""),
    (re.compile(r"\b(?:the following|as follows)\b", re.IGNORECASE), ""),
)

_ARTICLE_RE = re.compile(r"(?<![A-Za-z0-9_./\\-])\b(?:a|an|the)\s+", re.IGNORECASE)
_PATH_OR_URL_RE = re.compile(r"^(?:https?://|[A-Za-z]:\\|/|\.{1,2}/)")


def estimate_tokens(text: str) -> int:
    """Fast heuristic token estimate (~4 chars/token) without external tokenizer calls."""
    if not text:
        return 0
    return max(1, math.ceil(len(text) / 4))


@dataclass(slots=True)
class CompressionStats:
    """Result and token savings of compressing a prompt or memory payload."""

    compressed: str
    original_chars: int
    compressed_chars: int
    est_original_tokens: int
    est_compressed_tokens: int
    saved_tokens: int


def _compress_prose_segment(segment: str) -> str:
    """Compress plain prose while leaving paths, URLs, and negations intact."""
    out_lines: list[str] = []
    for raw_line in segment.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        # Keep error/traceback/path lines untouched
        if (
            stripped.startswith(("Error", "Traceback", "File ", "FAILED", "AssertionError"))
            or _PATH_OR_URL_RE.match(stripped)
        ):
            out_lines.append(stripped)
            continue

        line = stripped
        for pattern, repl in _FILLER_PHRASES:
            line = pattern.sub(repl, line)
        # Drop articles only outside paths/URLs and never touch negations (no/not/never/only)
        tokens = line.split()
        rebuilt: list[str] = []
        for idx, tok in enumerate(tokens):
            lower = tok.lower()
            if lower in ("a", "an", "the") and idx + 1 < len(tokens):
                nxt = tokens[idx + 1]
                if not _PATH_OR_URL_RE.match(nxt):
                    continue
            rebuilt.append(tok)
        line = " ".join(rebuilt)
        line = re.sub(r"\s+([,.;:!?])", r"\1", line)
        line = re.sub(r"\s{2,}", " ", line).strip()
        if line:
            out_lines.append(line)
    return "\n".join(out_lines)


def caveman_compress(text: str) -> CompressionStats:
    """Compress prompt/memory text while keeping fenced code and inline backticks verbatim."""
    if not text:
        return CompressionStats("", 0, 0, 0, 0, 0)

    parts = _CODE_FENCE_RE.split(text)
    compressed_parts: list[str] = []
    for part in parts:
        if part.startswith("```") and part.endswith("```"):
            compressed_parts.append(part)
            continue
        # Protect inline backtick spans before compressing prose
        inline_spans: list[str] = []

        def _stash(match: re.Match[str]) -> str:
            inline_spans.append(match.group(1))
            return f"__CC_CODE_{len(inline_spans) - 1}__"

        stashed = _INLINE_CODE_RE.sub(_stash, part)
        comp = _compress_prose_segment(stashed)
        for idx, original in enumerate(inline_spans):
            comp = comp.replace(f"__CC_CODE_{idx}__", original)
        if comp:
            compressed_parts.append(comp)

    final_text = "\n".join(compressed_parts).strip()
    orig_tok = estimate_tokens(text)
    comp_tok = estimate_tokens(final_text)
    return CompressionStats(
        compressed=final_text,
        original_chars=len(text),
        compressed_chars=len(final_text),
        est_original_tokens=orig_tok,
        est_compressed_tokens=comp_tok,
        saved_tokens=max(0, orig_tok - comp_tok),
    )
