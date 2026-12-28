"""Custom document extraction, chunking and project-scoped pgvector retrieval."""
from __future__ import annotations

import asyncio
import hashlib
import os
import zipfile
from pathlib import PurePosixPath
from typing import List, Tuple

from app.core.llm import EMBEDDING_DIM as EMBEDDING_DIM, ProviderError, TransientEmbeddingError, embed_texts
from sqlalchemy import delete, func, select, exists
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Project
from app.models.doc_chunk import DocChunk, DocEmbedding
from app.models.snapshot import Snapshot

DOC_EXTENSIONS = {".md", ".txt", ".rst"}
DOC_FILENAMES = {"package.json", "pyproject.toml", "requirements.txt", "README"}
SKIP_DIRS = {"node_modules", ".git", "dist", "build", "__pycache__", ".venv", "venv"}
MAX_DOC_FILE_BYTES = 200 * 1024  # 200 KB per doc file


def extract_doc_files(archive_path: str) -> List[Tuple[str, str]]:
    """
    Document Loader: Safely extracts documentation and manifest files from
    a snapshot zip archive. Returns [(relative_path, content), ...].
    """
    if not archive_path or not os.path.exists(archive_path):
        return []

    docs: List[Tuple[str, str]] = []
    try:
        with zipfile.ZipFile(archive_path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                p = PurePosixPath(info.filename)
                if p.is_absolute() or ".." in p.parts:
                    continue
                if any(part in SKIP_DIRS for part in p.parts[:-1]):
                    continue
                if info.file_size > MAX_DOC_FILE_BYTES or info.file_size == 0:
                    continue

                if p.suffix.lower() in DOC_EXTENSIONS or p.name in DOC_FILENAMES:
                    with zf.open(info) as f:
                        text = f.read().decode("utf-8", errors="replace").strip()
                    if text:
                        docs.append((str(p), text))
    except (zipfile.BadZipFile, OSError, RuntimeError):
        raise ProviderError("Could not read snapshot documents.") from None

    return docs


def split_text(text: str, chunk_size: int = 500, overlap: int = 80) -> List[str]:
    """
    Text Splitter: Splits text into overlapping character chunks.
    """
    if not text:
        return []
    if chunk_size <= overlap:
        raise ValueError("chunk_size must be greater than overlap")

    chunks: List[str] = []
    start = 0
    while start < len(text):
        end = start + chunk_size
        chunk = text[start:end].strip()
        if chunk:
            chunks.append(chunk)
        if end >= len(text):
            break
        start += chunk_size - overlap
    return chunks


# Change the namespace when the splitter or provider input format changes.
CACHE_FORMAT = f"v1:500:80:{EMBEDDING_DIM}:"


def digest(text: str) -> str:
    return hashlib.sha256((CACHE_FORMAT + text).encode()).hexdigest()


async def selected_snapshot(db, project_id, snapshot_id=None):
    stmt = select(Snapshot).where(Snapshot.project_id == project_id)
    if snapshot_id is not None:
        stmt = stmt.where(Snapshot.id == snapshot_id)
    return await db.scalar(stmt.order_by(Snapshot.created_at.desc(), Snapshot.id.desc()).limit(1))


async def clean_cache(db, project_id):
    await db.execute(delete(DocEmbedding).where(
        DocEmbedding.project_id == project_id,
        ~exists().where(DocChunk.embedding_id == DocEmbedding.id),
    ).execution_options(synchronize_session=False))


async def prepare_chunks(db, project, snapshot):
    """Reuse an unchanged file's chunk boundaries and batch only missing vectors."""
    if not snapshot.archive_path or not os.path.isfile(snapshot.archive_path):
        raise ProviderError("Snapshot archive unavailable.")
    docs = await asyncio.to_thread(extract_doc_files, snapshot.archive_path)
    allowed = {item["path"] for item in snapshot.tree or []}
    sources = {name: text for name, text in docs if name in allowed}
    reusable = {}
    hashes = {name: digest(text) for name, text in sources.items()}
    previous = await db.execute(select(DocChunk.file_hash, DocChunk.content)
        .where(DocChunk.project_id == project.id, DocChunk.file_hash.in_(set(hashes.values())))
        .ext(distinct_on(DocChunk.file_hash, DocChunk.chunk_index))
        .order_by(DocChunk.file_hash, DocChunk.chunk_index))
    for file_hash, content in previous:
        reusable.setdefault(file_hash, []).append(content)

    chunks = []
    unique = {}
    for name, text in sources.items():
        file_hash = hashes[name]
        for idx, part in enumerate(reusable.get(file_hash) or split_text(text)):
            key = digest(part)
            unique[key] = part
            chunks.append((name, file_hash, idx, key))
    existing = dict((await db.execute(select(DocEmbedding.content_hash, DocEmbedding.id).where(
        DocEmbedding.project_id == project.id,
        DocEmbedding.embedding_model == project.embedding_model,
    ))).all())
    await db.commit()  # Release the connection during external requests.
    missing = [key for key in unique if key not in existing]
    vectors = {}
    for offset in range(0, len(missing), 50):
        batch = missing[offset:offset + 50]
        for attempt in range(3):
            # A user may disable indexing or switch providers during a batch or backoff.
            active = await db.scalar(select(Snapshot.id).join(Project).where(
                Snapshot.id == snapshot.id, Snapshot.project_id == project.id,
                Snapshot.index_started == snapshot.index_started,
                Project.auto_index.is_(True), Project.embedding_model == project.embedding_model))
            await db.commit()
            if not active:
                raise ProviderError("Index job superseded.")
            try:
                values = await embed_texts([unique[key] for key in batch], project=project,
                                           task_type="RETRIEVAL_DOCUMENT")
                break
            except TransientEmbeddingError:
                if attempt == 2:
                    raise
                await asyncio.sleep(2 ** (attempt + 1))
        vectors.update(zip(batch, values, strict=True))
    return chunks, unique, vectors


async def publish_chunks(db, project, snapshot, prepared):
    """Called under the project lock after checking consent, model and job identity."""
    chunks, texts, vectors = prepared
    ids = dict((await db.execute(select(DocEmbedding.content_hash, DocEmbedding.id).where(
        DocEmbedding.project_id == project.id, DocEmbedding.embedding_model == project.embedding_model
    ))).all())
    # Retention can prune a previously cached vector while the provider is busy.
    if texts.keys() - (ids.keys() | vectors.keys()):
        return False
    new = {key: DocEmbedding(project_id=project.id, embedding_model=project.embedding_model,
                             content_hash=key, vector=vector)
           for key, vector in vectors.items() if key not in ids}
    db.add_all(new.values())
    await db.flush()
    ids.update({key: entry.id for key, entry in new.items()})
    await db.execute(delete(DocChunk).where(DocChunk.snapshot_id == snapshot.id,
                                            DocChunk.project_id == project.id))
    db.add_all([DocChunk(project_id=project.id, snapshot_id=snapshot.id, source_file=name,
                         file_hash=file_hash, chunk_index=i, content=texts[key],
                         embedding_id=ids[key], embedding_model=project.embedding_model)
                for name, file_hash, i, key in chunks])
    await db.flush()
    await clean_cache(db, project.id)
    return True


async def get_rag_status(project_id: int, db: AsyncSession, snapshot_id: str | None = None) -> dict:
    project = await db.get(Project, project_id)
    snap = await selected_snapshot(db, project_id, snapshot_id)
    result = dict(enabled=project.auto_index, indexed_chunks=0, indexed_files=0,
                  snapshot_id=snap.id if snap else None, status="skipped", reason=None)
    if not project.auto_index:
        result["reason"] = "Enable automatic indexing in AI settings."
    elif snap:
        result.update(status=snap.index_status, reason=snap.index_reason)
        if snap.index_status == "ready":
            count, files = (await db.execute(select(
                func.count(DocChunk.id), func.count(func.distinct(DocChunk.source_file))
            ).where(DocChunk.project_id == project_id, DocChunk.snapshot_id == snap.id,
                    DocChunk.embedding_model == project.embedding_model))).one()
            result.update(indexed_chunks=count, indexed_files=files)
    return result


async def retrieve_relevant_docs(project_id: int, query: str, db: AsyncSession,
                                 top_k: int = 5, snapshot_id: str | None = None) -> list[dict]:
    from app.core.index_jobs import ensure_index

    if not query or not query.strip():
        return []
    project = await db.get(Project, project_id)
    if not project or not project.auto_index:
        return []
    snapshot = await selected_snapshot(db, project_id, snapshot_id)
    if not snapshot:
        return []
    filters = (DocChunk.project_id == project_id, DocChunk.snapshot_id == snapshot.id,
               DocChunk.embedding_model == project.embedding_model)
    if not await db.scalar(select(DocChunk.id).where(*filters).limit(1)):
        if not await ensure_index(db.bind, project_id, snapshot.id):
            return []
        if not await db.scalar(select(DocChunk.id).where(*filters).limit(1)):
            return []
    vectors = await embed_texts([query.strip()], project=project, task_type="RETRIEVAL_QUERY")
    distance = DocEmbedding.vector.cosine_distance(vectors[0]).label("distance")
    rows = await db.execute(select(DocChunk, distance).join(DocChunk.embedding)
                            .where(*filters, DocEmbedding.project_id == project_id,
                                   DocEmbedding.embedding_model == project.embedding_model)
                            .order_by(distance, DocChunk.id).limit(top_k))
    return [dict(id=chunk.id, source_file=chunk.source_file, chunk_index=chunk.chunk_index,
                 content=chunk.content, score=round(1.0 - float(dist), 4)) for chunk, dist in rows]
