from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

import jieba
from rank_bm25 import BM25Okapi

jieba.setLogLevel(20)  # suppress verbose jieba startup logs

_PUNCT_RE = re.compile(r"[\s,，。！？、：；“”\"'()（）【】\[\]—\-]+")


def tokenize_zh(text: str) -> list[str]:
    raw_tokens = jieba.lcut_for_search(text.lower())
    return [tok.strip() for tok in raw_tokens if tok.strip() and not _PUNCT_RE.fullmatch(tok)]


@dataclass(frozen=True)
class IndexedClauseRecord:
    clause_id: str
    document_id: str
    document_code: str
    document_title: str
    category: str
    clause_no: str
    heading: str
    content: str
    visibility: str
    effective_from: str
    effective_to: str | None


class BM25PolicyIndex:
    """Persistent jieba + BM25Okapi index over policy clauses."""

    def __init__(self, records: list[IndexedClauseRecord]) -> None:
        self._records = list(records)
        self._corpus_tokens: list[list[str]] = [
            tokenize_zh(f"{r.document_title} {r.heading} {r.content}") for r in self._records
        ]
        self._bm25: BM25Okapi | None = (
            BM25Okapi(self._corpus_tokens) if self._corpus_tokens else None
        )

    @property
    def clause_count(self) -> int:
        return len(self._records)

    def save(self, path: Path) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "version": 1,
            "clause_count": len(self._records),
            "records": [asdict(r) for r in self._records],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path

    @classmethod
    def load(cls, path: Path) -> BM25PolicyIndex:
        raw = json.loads(path.read_text(encoding="utf-8"))
        records = [IndexedClauseRecord(**item) for item in raw.get("records", [])]
        return cls(records)

    def search(
        self,
        query: str,
        *,
        allowed_visibilities: set[str],
        category: str | None = None,
        ref_date: date | None = None,
        top_k: int = 10,
    ) -> list[tuple[str, float]]:
        if self._bm25 is None or not self._records:
            return []
        q_tokens = tokenize_zh(query)
        if not q_tokens:
            return []

        scores = self._bm25.get_scores(q_tokens)
        ranked: list[tuple[str, float]] = []
        for rec, score in zip(self._records, scores, strict=True):
            if float(score) <= 0.0:
                continue
            if rec.visibility not in allowed_visibilities:
                continue
            if category is not None and rec.category != category:
                continue
            if ref_date is not None:
                eff_from = date.fromisoformat(rec.effective_from)
                eff_to = date.fromisoformat(rec.effective_to) if rec.effective_to else None
                if eff_from > ref_date or (eff_to is not None and eff_to < ref_date):
                    continue
            ranked.append((rec.clause_id, float(score)))

        ranked.sort(key=lambda item: (-item[1], item[0]))
        return ranked[:top_k]
