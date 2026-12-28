"""Keep snapshot membership separate from reusable project embeddings."""
from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector

revision = "014_snapshot_index"
down_revision = "013_key_scope"
branch_labels = depends_on = None


def upgrade():
    op.add_column("projects", sa.Column("auto_index", sa.Boolean, nullable=False, server_default="false"))
    op.add_column("snapshots", sa.Column("index_status", sa.String(16), nullable=False, server_default="skipped"))
    op.add_column("snapshots", sa.Column("index_reason", sa.String(120)))
    op.add_column("snapshots", sa.Column("index_started", sa.DateTime(timezone=True)))
    op.create_table(
        "doc_embeddings",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("project_id", sa.Integer, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("embedding_model", sa.String(100), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("vector", Vector(768), nullable=False),
        sa.UniqueConstraint("project_id", "embedding_model", "content_hash"),
    )
    op.add_column("doc_chunks", sa.Column("file_hash", sa.String(64)))
    op.add_column("doc_chunks", sa.Column("embedding_id", sa.Integer, sa.ForeignKey("doc_embeddings.id")))
    # Existing chunks use the original splitter and provider format. The original
    # file bytes cannot be reconstructed from overlapping, stripped chunks.
    op.execute("""
        INSERT INTO doc_embeddings (project_id, embedding_model, content_hash, vector)
        SELECT project_id, embedding_model,
               encode(sha256(convert_to('v1:500:80:768:' || content, 'UTF8')), 'hex'), embedding
        FROM doc_chunks ON CONFLICT DO NOTHING
    """)
    op.execute("""
        UPDATE doc_chunks c SET embedding_id = e.id FROM doc_embeddings e
        WHERE e.project_id = c.project_id AND e.embedding_model = c.embedding_model
          AND e.content_hash = encode(sha256(convert_to('v1:500:80:768:' || c.content, 'UTF8')), 'hex')
    """)
    op.alter_column("doc_chunks", "embedding_id", nullable=False)
    op.create_index("ix_doc_chunks_embedding_id", "doc_chunks", ["embedding_id"])
    op.drop_column("doc_chunks", "embedding")
    op.execute("""
        UPDATE snapshots s SET index_status = 'ready'
        WHERE EXISTS (SELECT 1 FROM doc_chunks c WHERE c.snapshot_id = s.id)
    """)


def downgrade():
    op.add_column("doc_chunks", sa.Column("embedding", Vector(768)))
    op.execute("UPDATE doc_chunks c SET embedding = e.vector FROM doc_embeddings e WHERE c.embedding_id = e.id")
    op.alter_column("doc_chunks", "embedding", nullable=False)
    op.drop_column("doc_chunks", "embedding_id")
    op.drop_column("doc_chunks", "file_hash")
    op.drop_table("doc_embeddings")
    for column in ("index_started", "index_reason", "index_status"):
        op.drop_column("snapshots", column)
    op.drop_column("projects", "auto_index")
