"""Integration checks with a real PostgreSQL database and synthetic vectors."""
import asyncio
import io
import zipfile
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, func

from app.api.deps import get_current_user, get_upload_project
from app.core import rag, llm
from app.core.config import settings
from app.main import app
from app.models.user import User
from app.models.project import Project
from app.models.snapshot import Snapshot


async def push(client, release, **files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)
    resp = await client.post("/snapshots", data={"release": release},
                             files={"file": ("snapshot.zip", buf.getvalue(), "application/zip")})
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


@pytest_asyncio.fixture
async def setup_index(test_db, monkeypatch):
    async with test_db() as db:
        user = User(email="auto@example.org", password_hash="x")
        db.add(user)
        await db.flush()
        project = Project(name="index", user_id=user.id)
        db.add(project)
        await db.commit()
    app.dependency_overrides[get_current_user] = lambda: user
    app.dependency_overrides[get_upload_project] = lambda: project
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake")
    embed = AsyncMock(side_effect=lambda texts, **kw: [[0.2]*768 for _ in texts])
    monkeypatch.setattr(rag, "embed_texts", embed)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client, project.id, embed


async def consent(client, pid, enabled=True):
    response = await client.put(f"/projects/{pid}/ai", json=dict(
        chat_model="gemini-3.5-flash-lite", embedding_model="gemini-embedding-2",
        auto_index=enabled))
    assert response.status_code == 200, response.text


@pytest.mark.asyncio
async def test_consent_reuse_and_snapshot_isolation(setup_index, test_db):
    client, pid, embed = setup_index
    url = f"/projects/{pid}/rag"
    first = await push(client, "one", **{"auth.md": "old", "same.md": "shared"})
    assert (await client.get(url + "/status")).json()["status"] == "skipped"
    assert (await client.get(url + "/search?q=auth")).json()["results"] == []
    embed.assert_not_awaited()
    await consent(client, pid)
    assert embed.await_count == 1
    second = await push(client, "two", **{"auth.md": "new", "same.md": "shared"})
    assert embed.await_args.args[0] == ["new"]
    assert embed.await_count == 2
    async with test_db() as db:
        assert await db.scalar(select(func.count()).select_from(rag.DocEmbedding)) == 3
        old = await rag.retrieve_relevant_docs(pid, "auth", db, snapshot_id=first)
        assert {x["content"] for x in old} == {"old", "shared"}
        assert not await rag.retrieve_relevant_docs(pid, "auth", db, snapshot_id="missing")
    current = (await client.get(url + "/search?q=auth")).json()["results"]
    assert {x["content"] for x in current} == {"new", "shared"}
    status = (await client.get(url + "/status")).json()
    assert status["snapshot_id"] == second and status["status"] == "ready"
    await consent(client, pid, False)
    embed.reset_mock()
    await push(client, "three", **{"auth.md": "private"})
    assert not (await client.get(url + "/search?q=test")).json()["results"]
    embed.assert_not_awaited()


@pytest.mark.asyncio
async def test_upload_survives_failure_and_retry(setup_index):
    client, pid, embed = setup_index
    await consent(client, pid)
    url = f"/projects/{pid}/rag"
    embed.side_effect = llm.ProviderError("private details")
    await push(client, "one", **{"README.md": "index me"})
    status = await client.get(url + "/status")
    assert status.json()["status"] == "failed" and "private details" not in status.text
    assert embed.await_count == 1
    embed.side_effect = None
    embed.return_value = [[0.5]*768]
    assert (await client.post(url + "/retry")).status_code == 202
    assert (await client.get(url + "/status")).json()["status"] == "ready"
    assert (await client.post(url + "/retry")).status_code == 409


@pytest.mark.asyncio
async def test_no_key_then_on_demand_and_no_docs(setup_index, test_db, monkeypatch):
    client, pid, embed = setup_index
    await consent(client, pid)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", None)
    sid = await push(client, "one", **{"README.md": "cold"})
    embed.assert_not_awaited()
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "fake")
    async with test_db() as db:
        assert await rag.retrieve_relevant_docs(pid, "cold", db, snapshot_id=sid)
    async with test_db() as db:
        assert (await db.get(Snapshot, sid)).index_status == "ready"
    embed.reset_mock()
    await push(client, "two", **{"app.py": "pass"})
    assert not (await client.get(f"/projects/{pid}/rag/search?q=cold")).json()["results"]
    embed.assert_not_awaited()



@pytest.mark.asyncio
async def test_chunk_boundary_reuse_and_pruning(setup_index, test_db):
    client, pid, embed = setup_index
    await consent(client, pid)
    text = "a" * 500 + "old"
    first = await push(client, "a", **{"a.md": text, "b.md": text})
    assert embed.await_args.args[0] == ["a"*500, "a"*80 + "old"]
    await push(client, "b", **{"a.md": text, "b.md": text})
    assert embed.await_count == 1
    await push(client, "c", **{"a.md": "a"*500 + "new"})
    assert embed.await_args.args[0] == ["a"*80 + "new"]
    await push(client, "d", **{"a.md": "a"*500 + "new"})
    await push(client, "e", **{"a.md": "a"*500 + "new"})
    assert embed.await_count == 2
    async with test_db() as db:
        assert await db.get(Snapshot, first) is None
        assert await db.scalar(select(func.count()).select_from(rag.DocEmbedding)) == 2
        assert await db.scalar(select(func.count()).select_from(rag.DocChunk)) == 6


@pytest.mark.asyncio
async def test_duplicate_job_and_revocation(setup_index, test_db):
    client, pid, embed = setup_index
    await consent(client, pid)
    started, release = asyncio.Event(), asyncio.Event()

    async def delay(texts, **kwargs):
        started.set()
        await release.wait()
        return [[0.1] * 768 for _ in texts]

    embed.side_effect = delay
    upload = asyncio.create_task(push(client, "a", **{f"{i}.md": str(i) for i in range(51)}))
    try:
        await asyncio.wait_for(started.wait(), 5)
        async with test_db() as db:
            snap = await rag.selected_snapshot(db, pid)
            assert snap.index_status == "indexing"
            assert not await rag.retrieve_relevant_docs(pid, "x", db, snapshot_id=snap.id)
        await consent(client, pid, False)
    finally:
        release.set()
        await upload
    embed.assert_awaited_once()
    async with test_db() as db:
        assert not await db.scalar(select(rag.DocChunk.id))


@pytest.mark.asyncio
async def test_transient_retry_and_restart_recovery(setup_index, test_db, monkeypatch):
    from app.core.index_jobs import recover_pending
    from datetime import datetime, timezone, timedelta

    client, pid, embed = setup_index
    await consent(client, pid)
    embed.side_effect = [llm.TransientEmbeddingError("busy"), [[0.1] * 768]]
    sid = await push(client, "a", **{"a.md": "one"})
    assert embed.await_count == 2
    async with test_db() as db:
        snap = await db.get(Snapshot, sid)
        snap.index_status = "indexing"
        snap.index_started = datetime.now(timezone.utc) - timedelta(hours=1)
        await db.commit()
        await recover_pending(db.bind)
        await db.refresh(snap)
        assert snap.index_status == "ready"
    assert embed.await_count == 2


@pytest.mark.asyncio
async def test_model_change_reindexes_retained_snapshots(setup_index, monkeypatch):
    client, pid, embed = setup_index
    monkeypatch.setattr(settings, "OPENAI_API_KEY", "fake")
    await consent(client, pid)
    first = await push(client, "one", **{"a.md": "shared"})
    await push(client, "two", **{"b.md": "shared", "c.md": "new"})
    embed.reset_mock()
    url = f"/projects/{pid}"
    models = dict(chat_model="gpt-4.1-mini", embedding_model="gemini-embedding-2")
    assert (await client.put(url + "/ai", json=models)).status_code == 200
    embed.assert_not_awaited()
    models["embedding_model"] = "text-embedding-3-small"
    assert (await client.put(url + "/ai", json=models)).status_code == 200
    embed.assert_awaited_once()
    assert sorted(embed.await_args.args[0]) == ["new", "shared"]
    old = await client.get(url + f"/rag/search?q=test&snapshot_id={first}")
    assert [hit["source_file"] for hit in old.json()["results"]] == ["a.md"]
    for route in ("search?q=test&", "status?"):
        assert (await client.get(url + f"/rag/{route}snapshot_id=missing")).status_code == 404
