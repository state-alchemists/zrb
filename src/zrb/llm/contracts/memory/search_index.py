"""Language-agnostic tokenization, guarded 4-grams and inverted index for memory search.

Search stays 100% pure Python over Markdown files — no SQLite, no embeddings,
no English-only stopword table. Corpus IDF naturally downweights frequent words
in any language, identifier splitting lets queries match `camelCase`,
`snake_case` and `kebab-case` names, and character 4-grams are restricted to
tokens of at least five characters (plus CJK bigrams) so short words such as
`api`, `db` and `all` never match inside `capital`, `redbrick` or `Alloy`.

An in-memory inverted index is keyed by store directory and version so repeated
queries touch only candidate posting lists, and subject-only callers (such as
the per-prompt recall hook) never tokenize or score evidence bodies.
"""

from __future__ import annotations

import math
import re
import threading
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from zrb.llm.contracts.memory.model import Fact

_MIN_TOKEN_CHARS = 2
_MIN_NGRAM_TOKEN_CHARS = 5
_NGRAM_SIZE = 4
_MIN_CJK_RUN = 2
MIN_NGRAM_RATIO = 0.35

_BM25_K1 = 1.2
_BM25_B = 0.5
_MIN_IDF = 0.35

_COMPOUND_RE = re.compile(r"[^\W_]+(?:[-/_][^\W_]+)*", re.UNICODE)
_CJK_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]{2,}")
_ASCII_RUN_RE = re.compile(r"[A-Za-z0-9]+")
_CUE_TOKEN_RE = re.compile(r"[^\s,;!?()\[\]\"'`]+", re.UNICODE)
_CUE_TRAIL_TRIM = ".,;:!?()[]\"'`"
_CUE_LEAD_TRIM = ",;:!?()[]\"'`"
_CUE_SPLIT_RE = re.compile(r"[=@|&<>${}]")
_DOTFILE_RE = re.compile(r"^\.\w", re.UNICODE)
_MAX_PATH_SPAN = 5
_MAX_PATH_PARTS = 32


def tokenize(text: str) -> list[str]:
    """Lowercase Unicode tokens, splitting camelCase/snake_case/kebab-case
    while preserving compound identifiers."""
    if not text:
        return []
    tokens: list[str] = []
    for raw in _COMPOUND_RE.findall(text):
        _append_compound_tokens(raw, tokens)
    return tokens


def distinct_tokens(text: str) -> list[str]:
    """Distinct query tokens of *text* in order of first appearance.

    Prefers tokens of length >= 2 (or CJK runs) so single-letter words do not
    dilute multi-word queries, falling back to single-character tokens when
    *text* contains no longer token (e.g., searching for ``x``).
    """
    tokens = tokenize(text)
    longer = [
        tok for tok in tokens if len(tok) >= _MIN_TOKEN_CHARS or _CJK_RE.fullmatch(tok)
    ]
    return list(dict.fromkeys(longer or tokens))


def extract_ngrams(tokens: Iterable[str]) -> set[str]:
    """Guarded character 4-grams (tokens >= 5 chars) and CJK bigrams (>= 2 chars).

    Short words stay exact-token only so `api`, `db` and `all` cannot match
    inside longer words like `capital`, `redbrick` or `Alloy`. CJK runs inside
    mixed tokens (e.g. ``ポート5432``) still emit bigrams so Japanese/Chinese
    sentences containing digits or Latin words stay searchable.
    """
    grams: set[str] = set()
    for token in tokens:
        cjk_runs = _CJK_RE.findall(token)
        if cjk_runs:
            for run in cjk_runs:
                for idx in range(len(run) - _MIN_CJK_RUN + 1):
                    grams.add(run[idx : idx + _MIN_CJK_RUN])
        elif (
            len(token) >= _MIN_NGRAM_TOKEN_CHARS
            and "-" not in token
            and "/" not in token
            and "_" not in token
        ):
            for idx in range(len(token) - _NGRAM_SIZE + 1):
                grams.add(token[idx : idx + _NGRAM_SIZE])
    return grams


def is_cjk_bigram(gram: str) -> bool:
    """Whether *gram* is a 2-character CJK bigram."""
    return len(gram) == _MIN_CJK_RUN and _CJK_RE.fullmatch(gram) is not None


def min_ngram_overlap(grams: set[str]) -> int:
    """Minimum overlapping grams required to count as a fuzzy match.

    Latin 4-grams require at least 2 overlapping grams to reject weak suffix
    coincidences. A 2-character CJK word produces exactly 1 CJK bigram, so a
    single-bigram CJK set allows an overlap of 1.
    """
    if len(grams) == 1 and is_cjk_bigram(next(iter(grams))):
        return 1
    return 2


def extract_cue_candidates(text: str) -> set[str]:
    """Normalized exact identifiers and path segments from *text*."""
    candidates: set[str] = set()
    for raw in _CUE_TOKEN_RE.findall(text):
        _add_cue_token(raw, candidates)
    candidates.update(distinct_tokens(text))
    return candidates


def bm25_tf(tf: int, doc_len: int, avg_len: float) -> float:
    """BM25 term-frequency saturation with field-length normalization."""
    norm_len = doc_len / max(avg_len, 1.0)
    return (tf * (_BM25_K1 + 1.0)) / (
        tf + _BM25_K1 * (1.0 - _BM25_B + _BM25_B * norm_len)
    )


def corpus_idf(doc_count: int, df: int) -> float:
    """BM25+ inverse document frequency, floored so tiny stores stay rankable."""
    return max(math.log(1.0 + (doc_count - df + 0.5) / (df + 0.5)), _MIN_IDF)


@dataclass(frozen=True)
class IndexedFact:
    """One tokenized fact inside `FactIndex`."""

    fact: Fact
    id_tf: Counter[str]
    claim_tf: Counter[str]
    cue_tf: Counter[str]
    tag_tf: Counter[str]
    claim_len: int
    cue_len: int
    tag_len: int
    body_tf: Counter[str] | None = None
    body_len: int = 0
    subject_word_ngrams: tuple[frozenset[str], ...] = ()


class FactIndex:
    """Inverted index over a snapshot of facts, with optional body postings."""

    def __init__(self, facts: Sequence[Fact], include_bodies: bool) -> None:
        self.docs: list[IndexedFact] = []
        self.id_exact: dict[str, int] = {}
        self.cue_exact: dict[str, list[int]] = defaultdict(list)
        self.subject_postings: dict[str, list[int]] = defaultdict(list)
        self.body_postings: dict[str, list[int]] = defaultdict(list)
        self.ngram_postings: dict[str, list[int]] = defaultdict(list)
        self.df: Counter[str] = Counter()
        self.has_bodies = include_bodies

        totals = [0, 0, 0, 0]  # claim, cue, tag, body lengths
        for idx, fact in enumerate(facts):
            doc = self._index_one(idx, fact, include_bodies, totals)
            self.docs.append(doc)

        count = max(len(self.docs), 1)
        self.doc_count = len(self.docs)
        self.avg_claim_len = max(totals[0] / count, 1.0)
        self.avg_cue_len = max(totals[1] / count, 1.0)
        self.avg_tag_len = max(totals[2] / count, 1.0)
        self.avg_body_len = max(totals[3] / count, 40.0)

    def _index_one(
        self,
        idx: int,
        fact: Fact,
        include_bodies: bool,
        totals: list[int],
    ) -> IndexedFact:
        id_toks = tokenize(fact.id)
        claim_toks = tokenize(fact.claim)
        cue_toks = tokenize(" ".join(fact.cues))
        tag_toks = tokenize(" ".join(fact.tags))

        id_tf = Counter(id_toks)
        claim_tf = Counter(claim_toks)
        cue_tf = Counter(cue_toks)
        tag_tf = Counter(tag_toks)

        claim_len = max(len(claim_toks), 1)
        cue_len = max(len(cue_toks), 1)
        tag_len = max(len(tag_toks), 1)
        totals[0] += claim_len
        totals[1] += cue_len
        totals[2] += tag_len

        body_tf: Counter[str] | None = None
        body_len = 0
        if include_bodies and fact.body:
            body_toks = tokenize(fact.body)
            body_tf = Counter(body_toks)
            body_len = len(body_toks)
            totals[3] += body_len
            for tok in body_tf:
                self.body_postings[tok].append(idx)

        self.id_exact[fact.id.lower()] = idx
        for cue in fact.cues:
            self.cue_exact[cue.lower()].append(idx)

        subject_unique = set(id_tf) | set(claim_tf) | set(cue_tf) | set(tag_tf)
        for tok in subject_unique:
            self.subject_postings[tok].append(idx)
        doc_unique = subject_unique | (set(body_tf) if body_tf else set())
        for tok in doc_unique:
            self.df[tok] += 1

        ngram_sources = list(subject_unique) + [c.lower() for c in fact.cues]
        word_ngrams: list[frozenset[str]] = []
        seen_grams: set[str] = set()
        for source in dict.fromkeys(ngram_sources):
            grams = extract_ngrams((source,))
            if not grams:
                continue
            word_ngrams.append(frozenset(grams))
            seen_grams.update(grams)
        for gram in seen_grams:
            self.ngram_postings[gram].append(idx)

        return IndexedFact(
            fact=fact,
            id_tf=id_tf,
            claim_tf=claim_tf,
            cue_tf=cue_tf,
            tag_tf=tag_tf,
            claim_len=claim_len,
            cue_len=cue_len,
            tag_len=tag_len,
            body_tf=body_tf,
            body_len=body_len,
            subject_word_ngrams=tuple(word_ngrams),
        )

    def candidate_indices(
        self,
        q_tokens: Sequence[str],
        q_cues: set[str],
        q_ngrams: set[str],
        *,
        include_body: bool,
    ) -> tuple[set[int], dict[int, float]]:
        """Collect candidate doc indices and best per-token 4-gram overlap score."""
        candidates: set[int] = set()
        for cand in q_cues:
            if cand in self.id_exact:
                candidates.add(self.id_exact[cand])
            for idx in self.cue_exact.get(cand, ()):
                candidates.add(idx)
        for tok in q_tokens:
            candidates.update(self.subject_postings.get(tok, ()))
            if include_body and self.has_bodies:
                candidates.update(self.body_postings.get(tok, ()))
        ngram_scores = self._score_token_ngrams(q_tokens) if q_ngrams else {}
        candidates.update(ngram_scores)
        return candidates, ngram_scores

    def _score_token_ngrams(self, q_tokens: Sequence[str]) -> dict[int, float]:
        """Per-token, per-word guarded 4-gram/CJK-bigram overlap.

        Scores against the best single subject word per doc (preventing
        cross-word 4-gram pooling) and skips tokens that already matched the
        doc's subject verbatim so bounded fuzzy overlap never outscores exact
        short-term matches.
        """
        scores: dict[int, float] = {}
        for tok in q_tokens:
            self._score_one_token_ngrams(tok, scores)
        return scores

    def _score_one_token_ngrams(self, tok: str, scores: dict[int, float]) -> None:
        tok_grams = extract_ngrams((tok,))
        if not tok_grams:
            return
        exact_docs = set(self.subject_postings.get(tok, ()))
        counts: Counter[int] = Counter()
        for gram in tok_grams:
            for idx in self.ngram_postings.get(gram, ()):
                if idx not in exact_docs:
                    counts[idx] += 1
        required = min_ngram_overlap(tok_grams)
        tok_len = len(tok_grams)
        for idx, pooled in counts.items():
            if pooled < required:
                continue
            best = best_word_ngram_overlap(
                tok_grams, self.docs[idx].subject_word_ngrams
            )
            ratio = best / tok_len
            if best >= required and ratio >= MIN_NGRAM_RATIO:
                scores[idx] = scores.get(idx, 0.0) + ratio


class FactIndexCache:
    """Generation-keyed cache of `FactIndex` instances for the active store."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._directory = ""
        self._entries: dict[tuple[bool, bool], tuple[int, FactIndex]] = {}

    def get(
        self,
        directory: str,
        version: int,
        facts: Sequence[Fact],
        *,
        include_retired: bool,
        include_bodies: bool,
    ) -> FactIndex:
        key = (include_retired, include_bodies)
        with self._lock:
            if self._directory != directory:
                self._directory = directory
                self._entries = {}
            cached = self._entries.get(key)
            if cached is not None and cached[0] == version:
                return cached[1]
            if not include_bodies:
                superset = self._entries.get((include_retired, True))
                if superset is not None and superset[0] == version:
                    return superset[1]
        built = FactIndex(facts, include_bodies=include_bodies)
        with self._lock:
            if self._directory == directory:
                self._entries[key] = (version, built)
        return built


def _append_compound_tokens(raw: str, out: list[str]) -> None:
    lowered = raw.lower()
    if lowered:
        out.append(lowered)
    if _CJK_RE.search(raw):
        for run in _ASCII_RUN_RE.findall(raw):
            run_low = run.lower()
            if run_low and run_low != lowered:
                out.append(run_low)
    if "-" in raw or "_" in raw or "/" in raw:
        for part in re.split(r"[-_/]+", raw):
            if not part:
                continue
            part_low = part.lower()
            if part_low and part_low != lowered:
                out.append(part_low)
            _append_camel_parts(part, out)
    else:
        _append_camel_parts(raw, out)


def best_word_ngram_overlap(
    tok_grams: set[str], word_ngrams: Sequence[frozenset[str]]
) -> int:
    """Largest n-gram intersection between *tok_grams* and any single word's n-grams."""
    return max((len(tok_grams & grams) for grams in word_ngrams), default=0)


def guarded_ngram_ratio(token: str, word_ngrams: Sequence[frozenset[str]]) -> float:
    """Share of *token*'s 4-grams found in one word, or 0.0 when below the guards."""
    tok_grams = extract_ngrams((token,))
    if not tok_grams:
        return 0.0
    overlap = best_word_ngram_overlap(tok_grams, word_ngrams)
    ratio = overlap / len(tok_grams)
    if overlap >= min_ngram_overlap(tok_grams) and ratio >= MIN_NGRAM_RATIO:
        return ratio
    return 0.0


def _append_camel_parts(raw: str, out: list[str]) -> None:
    if not (any(ch.isupper() for ch in raw) and any(ch.islower() for ch in raw)):
        return
    raw_low = raw.lower()
    for piece in _split_camel_pieces(raw):
        low = piece.lower()
        if len(low) >= _MIN_TOKEN_CHARS and low != raw_low:
            out.append(low)


def _split_camel_pieces(raw: str) -> list[str]:
    """Split *raw* on Unicode case transitions and letter/digit boundaries."""
    pieces: list[str] = []
    start = 0
    length = len(raw)
    for idx in range(1, length):
        prev = raw[idx - 1]
        curr = raw[idx]
        nxt = raw[idx + 1] if idx + 1 < length else ""
        if (
            (prev.islower() and curr.isupper())
            or (prev.isupper() and curr.isupper() and nxt.islower())
            or (prev.isdigit() != curr.isdigit())
        ):
            pieces.append(raw[start:idx])
            start = idx
    pieces.append(raw[start:])
    return pieces


def _add_cue_token(raw: str, out: set[str]) -> None:
    _add_cue_piece(raw, out)
    parts = _CUE_SPLIT_RE.split(raw) if _CUE_SPLIT_RE.search(raw) else [raw]
    for part in parts:
        _add_cue_piece(part, out)
        if ":" in part:
            for sub in part.split(":"):
                _add_cue_piece(sub, out)


def _add_cue_piece(raw: str, out: set[str]) -> None:
    cleaned = _clean_cue_piece(raw)
    if not cleaned:
        return
    if len(cleaned) >= _MIN_TOKEN_CHARS or cleaned.isalnum():
        out.add(cleaned)
    if "/" in cleaned:
        _add_path_segments(cleaned, out)


def _clean_cue_piece(raw: str) -> str:
    cleaned = raw.rstrip(_CUE_TRAIL_TRIM).lstrip(_CUE_LEAD_TRIM).lower()
    if not cleaned:
        return ""
    if cleaned.startswith(".") and not _DOTFILE_RE.match(cleaned):
        cleaned = cleaned.lstrip(".")
    return cleaned


def _add_path_segments(cleaned: str, out: set[str]) -> None:
    parts = [part for part in cleaned.split("/") if part and part != "."]
    if not parts:
        return
    if len(parts) > _MAX_PATH_PARTS:
        parts = parts[-_MAX_PATH_PARTS:]
    for part in parts:
        if len(part) >= _MIN_TOKEN_CHARS or part.isalnum():
            out.add(part)
    count = len(parts)
    for start in range(count):
        if start < count - 1:
            out.add("/".join(parts[start:]))
        max_end = min(count, start + _MAX_PATH_SPAN)
        for end in range(start + 2, max_end + 1):
            out.add("/".join(parts[start:end]))
