from sqlalchemy import JSON, Boolean, ForeignKey, Integer, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class Run(Base):
    __tablename__ = 'analysis_runs'

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(140))
    dataset_id: Mapped[int] = mapped_column(ForeignKey('datasets.id'), index=True)
    created_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    created_at: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(16), index=True)
    settings: Mapped[dict] = mapped_column(JSON)
    result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text)

    # Versioned handoff support. ``version`` identifies the calculation currently
    # represented by ``result``; job_token prevents a slow old worker from
    # overwriting a newer requested calculation.
    root_id: Mapped[int | None] = mapped_column(ForeignKey('analysis_runs.id'), nullable=True, index=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey('analysis_runs.id'), nullable=True, index=True)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    dataset_revision: Mapped[int] = mapped_column(Integer, default=1, server_default='1')
    basis_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    scoped_variants: Mapped[list | None] = mapped_column(JSON, nullable=True)
    job_token: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    basis_complete: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text('true'))
    stale: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text('false'))
