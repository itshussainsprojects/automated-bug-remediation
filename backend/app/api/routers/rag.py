from __future__ import annotations

from fastapi import BackgroundTasks, APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_db, get_current_user
from app.models.user import User
from app.models.project import Project
from app.core.index_jobs import enqueue, ensure_index
from app.schemas.rag import RagStatusOut, RagSearchOut
from app.core.llm import ProviderError
from app.core.rag import selected_snapshot, get_rag_status, retrieve_relevant_docs

router = APIRouter(prefix="/projects", tags=["rag"])


async def _get_owned_project(project_id: int, user: User, db: AsyncSession) -> Project:
    res = await db.execute(select(Project).where(Project.id == project_id, Project.user_id == user.id))
    project = res.scalar_one_or_none()
    if not project:
        raise HTTPException(status_code=404, detail="Project not found")
    return project


@router.post("/{project_id}/rag/retry", status_code=status.HTTP_202_ACCEPTED)
async def retry_index(project_id: int, background: BackgroundTasks,
                      snapshot_id: str | None = None,
                      db: AsyncSession = Depends(get_db),
                      current_user: User = Depends(get_current_user)):
    project = await _get_owned_project(project_id, current_user, db)
    await db.refresh(project, with_for_update=True)
    snapshot = await selected_snapshot(db, project_id, snapshot_id)
    if not snapshot:
        raise HTTPException(404, "Snapshot not found")
    if not project.auto_index or snapshot.index_status != "failed":
        raise HTTPException(409, "Retry requires an enabled project and a failed index.")
    enqueue(snapshot, project)
    sid = snapshot.id
    await db.commit()
    background.add_task(ensure_index, db.bind, project_id, sid)
    return {"snapshot_id": sid, "status": "pending"}


@router.get("/{project_id}/rag/status", response_model=RagStatusOut)
async def rag_index_status(
    project_id: int,
    snapshot_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await _get_owned_project(project_id, current_user, db)
    result = await get_rag_status(project_id, db, snapshot_id)
    if snapshot_id is not None and not result["snapshot_id"]:
        raise HTTPException(404, "Snapshot not found")
    return result


@router.get("/{project_id}/rag/search", response_model=RagSearchOut)
async def search_project_docs(
    project_id: int,
    q: str = Query(..., min_length=1, description="Semantic search query"),
    k: int = Query(5, ge=1, le=20, description="Number of results to return"),
    snapshot_id: str | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await _get_owned_project(project_id, current_user, db)
    if snapshot_id is not None and not await selected_snapshot(db, project_id, snapshot_id):
        raise HTTPException(404, "Snapshot not found")
    if not q.strip():
        raise HTTPException(status_code=422, detail="Query parameter 'q' cannot be empty")

    try:
        results = await retrieve_relevant_docs(project_id, q.strip(), db, top_k=k, snapshot_id=snapshot_id)
    except ProviderError as exc:
        raise HTTPException(status_code=503, detail=str(exc))

    return RagSearchOut(query=q.strip(), results=results)
