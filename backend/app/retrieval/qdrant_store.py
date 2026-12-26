from __future__ import annotations

import uuid
from datetime import date

from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchAny,
    MatchValue,
    PointStruct,
    VectorParams,
)

from backend.app.retrieval.bm25_index import IndexedClauseRecord
from backend.app.retrieval.embeddings import EXPECTED_EMBEDDING_DIM

_POINT_NS = uuid.UUID("7e5c3a8d-5541-4c9b-9c83-2d3f90b4f111")


def clause_point_id(clause_id: str) -> str:
    return str(uuid.uuid5(_POINT_NS, clause_id))


class QdrantPolicyStore:
    """Qdrant vector store wrapper for versioned policy clause collections."""

    def __init__(self, qdrant_url: str, *, timeout: float = 5.0) -> None:
        self._url = qdrant_url
        self._client = QdrantClient(url=qdrant_url, timeout=timeout)

    def recreate_and_upsert(
        self,
        collection_name: str,
        records: list[IndexedClauseRecord],
        vectors: list[list[float]],
        *,
        vector_dim: int = EXPECTED_EMBEDDING_DIM,
    ) -> int:
        if len(records) != len(vectors):
            raise ValueError("records and vectors must have the same length")
        if vectors and len(vectors[0]) != vector_dim:
            raise ValueError(f"Expected vector_dim={vector_dim}, got {len(vectors[0])}")

        if self._client.collection_exists(collection_name):
            self._client.delete_collection(collection_name)

        self._client.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(size=vector_dim, distance=Distance.COSINE),
        )
        if not records:
            return 0

        points = [
            PointStruct(
                id=clause_point_id(rec.clause_id),
                vector=vec,
                payload={
                    "clause_id": rec.clause_id,
                    "document_id": rec.document_id,
                    "category": rec.category,
                    "visibility": rec.visibility,
                    "effective_from": rec.effective_from,
                    "effective_to": rec.effective_to,
                },
            )
            for rec, vec in zip(records, vectors, strict=True)
        ]
        self._client.upsert(collection_name=collection_name, points=points, wait=True)
        return len(points)

    def search(
        self,
        collection_name: str,
        query_vector: list[float],
        *,
        allowed_visibilities: set[str],
        category: str | None = None,
        ref_date: date | None = None,
        top_k: int = 10,
    ) -> list[tuple[str, float]]:
        conditions: list[FieldCondition] = [
            FieldCondition(key="visibility", match=MatchAny(any=sorted(allowed_visibilities)))
        ]
        if category is not None:
            conditions.append(FieldCondition(key="category", match=MatchValue(value=category)))

        response = self._client.query_points(
            collection_name=collection_name,
            query=query_vector,
            query_filter=Filter(must=conditions),
            limit=top_k,
            with_payload=True,
        )

        results: list[tuple[str, float]] = []
        for point in response.points:
            payload = point.payload or {}
            clause_id = str(payload.get("clause_id", ""))
            if not clause_id:
                continue
            if ref_date is not None:
                eff_from_raw = payload.get("effective_from")
                eff_to_raw = payload.get("effective_to")
                if eff_from_raw and date.fromisoformat(str(eff_from_raw)) > ref_date:
                    continue
                if eff_to_raw and date.fromisoformat(str(eff_to_raw)) < ref_date:
                    continue
            results.append((clause_id, float(point.score)))
        return results

    def delete_collection(self, collection_name: str) -> None:
        if self._client.collection_exists(collection_name):
            self._client.delete_collection(collection_name)

    def close(self) -> None:
        self._client.close()
