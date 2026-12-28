from __future__ import annotations

from typing import List, Optional
from pydantic import BaseModel


class RagStatusOut(BaseModel):
    enabled: bool
    status: str
    reason: Optional[str] = None
    indexed_chunks: int
    indexed_files: int
    snapshot_id: Optional[str] = None


class RagSearchHitOut(BaseModel):
    id: str
    source_file: str
    chunk_index: int
    content: str
    score: float


class RagSearchOut(BaseModel):
    query: str
    results: List[RagSearchHitOut]
