"""PostgreSQL-backed snapshot jobs. No request session or ORM object crosses tasks."""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import llm, rag
from app.models.project import Project
from app.models.snapshot import Snapshot

log = logging.getLogger(__name__)
LEASE = timedelta(minutes=10)
EMPTY = "No supported documents in this snapshot."
NO_KEY = "Configure the embedding provider key in AI settings."


def mark(snapshot, status, reason=None):
    snapshot.index_status = status
    snapshot.index_reason = reason
    snapshot.index_started = None


def enqueue(snapshot, project):
    mark(snapshot, "pending" if project.auto_index else "skipped")


async def queue_retained(db, project, tasks, *, missing_only=False):
    """Called with the project locked. Queue newest first and invalidate old claims."""
    snapshots = (await db.scalars(select(Snapshot).where(Snapshot.project_id == project.id)
                                 .order_by(Snapshot.created_at.desc()))).all()
    for snap in snapshots:
        if missing_only and snap.index_status not in ("skipped", "failed"):
            continue
        enqueue(snap, project)
        if project.auto_index:
            tasks.add_task(ensure_index, db.bind, project.id, snap.id)


async def claim(db, pid, sid):
    project = await db.get(Project, pid, with_for_update=True)
    if not project or not project.auto_index:
        return None
    snap = await rag.selected_snapshot(db, pid, sid)
    if not snap or snap.index_status == "failed" or snap.index_reason == EMPTY:
        return None
    if snap.index_status == "ready" and await db.scalar(select(rag.DocChunk.id).where(
        rag.DocChunk.snapshot_id == sid, rag.DocChunk.project_id == pid,
        rag.DocChunk.embedding_model == project.embedding_model
    ).limit(1)):
        return None
    now = datetime.now(timezone.utc)
    # Serialize cache fills per project, including across API workers.
    active = await db.scalar(select(Snapshot.id).where(
        Snapshot.project_id == pid, Snapshot.index_status == "indexing",
        Snapshot.index_started > now - LEASE).limit(1))
    if active:
        if active != sid:
            mark(snap, "pending")
            await db.commit()
        return None
    try:
        llm.credential(project, llm.provider_for(project.embedding_model, llm.EMBEDDING_MODELS))
    except llm.ProviderError:
        mark(snap, "skipped", NO_KEY)
        await db.commit()
        return None
    mark(snap, "indexing")
    snap.index_started = now
    await db.commit()
    return project, snap, now


async def still_owned(db, pid, sid, started, model):
    project = await db.get(Project, pid, with_for_update=True, populate_existing=True)
    snap = await db.get(Snapshot, sid, populate_existing=True)
    return (project and project.auto_index and project.embedding_model == model
            and snap and snap.project_id == pid and snap.index_started == started)


async def ensure_index(bind, pid, sid):
    """Persist independently. Bound retries, never fail the upload or repair."""
    started = None
    try:
        async with AsyncSession(bind, expire_on_commit=False) as db:
            job = await claim(db, pid, sid)
            if not job:
                return False
            project, snap, started = job
            model = project.embedding_model
            async with asyncio.timeout(LEASE.total_seconds() - 30):
                prepared = await rag.prepare_chunks(db, project, snap)
                if not await still_owned(db, pid, sid, started, model):
                    return False
                if not await rag.publish_chunks(db, project, snap, prepared):
                    enqueue(snap, project)
                    await db.commit()
                    return False
                if prepared[0]:
                    mark(snap, "ready")
                else:
                    mark(snap, "skipped", EMPTY)
                await db.commit()
                return bool(prepared[0])
    except Exception as exc:
        log.warning("Index job failed for snapshot %s (%s)", sid, type(exc).__name__)
        if started:
            try:
                async with AsyncSession(bind, expire_on_commit=False) as db:
                    if await still_owned(db, pid, sid, started, model):
                        snap = await db.get(Snapshot, sid)
                        mark(snap, "failed", "Check the archive, provider credentials and quota, then retry.")
                        await db.commit()
            except Exception as failure:
                log.error("Could not record index failure (%s)", type(failure).__name__)
        return False


async def recover_pending(bind):
    """Recover jobs interrupted by a process restart or a concurrent upload."""
    async with AsyncSession(bind) as db:
        rows = (await db.execute(select(Snapshot.project_id, Snapshot.id).join(Project)
            .where(Project.auto_index.is_(True), or_(
                Snapshot.index_status == "pending",
                and_(Snapshot.index_status == "indexing",
                     Snapshot.index_started <= datetime.now(timezone.utc) - LEASE)))
            .order_by(Snapshot.created_at).limit(100))).all()
    for pid, sid in rows:
        await ensure_index(bind, pid, sid)


async def run_recovery(bind):
    while True:
        try:
            await recover_pending(bind)
        except Exception as exc:
            log.error("Index recovery failed (%s)", type(exc).__name__)
        await asyncio.sleep(30)
