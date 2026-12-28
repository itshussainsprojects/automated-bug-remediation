import uuid
from datetime import datetime, timezone
from sqlalchemy import UniqueConstraint, Column, Integer, String, Text, DateTime, ForeignKey
from sqlalchemy.orm import relationship
from pgvector.sqlalchemy import Vector
from app.db.session import Base


class DocEmbedding(Base):
    __tablename__ = "doc_embeddings"
    __table_args__ = (UniqueConstraint("project_id", "embedding_model", "content_hash"),)

    id = Column(Integer, primary_key=True)
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False)
    embedding_model = Column(String(100), nullable=False)
    content_hash = Column(String(64), nullable=False)
    vector = Column(Vector(768), nullable=False)


class DocChunk(Base):
    __tablename__ = "doc_chunks"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(Integer, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True)
    snapshot_id = Column(String(36), ForeignKey("snapshots.id", ondelete="CASCADE"), nullable=False, index=True)
    source_file = Column(String(500), nullable=False)
    chunk_index = Column(Integer, nullable=False)
    content = Column(Text, nullable=False)
    embedding_model = Column(String(100), nullable=False, default="gemini-embedding-2")
    file_hash = Column(String(64))
    embedding_id = Column(Integer, ForeignKey("doc_embeddings.id"), nullable=False, index=True)
    embedding = relationship("DocEmbedding")
    created_at = Column(DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))

    project = relationship("Project", back_populates="doc_chunks")
