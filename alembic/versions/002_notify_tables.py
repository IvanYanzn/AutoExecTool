"""notification tables

Revision ID: 002
Revises: 001
Create Date: 2026-12-29

"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

from autoexectool.storage.models import (
    NotifyChannelRow,
    NotifyRecipientRow,
    NotifyRecordRow,
    NotifyRuleRow,
)

revision: str = "002"
down_revision: str | None = "001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_ROWS = (NotifyChannelRow, NotifyRecipientRow, NotifyRuleRow, NotifyRecordRow)


def upgrade() -> None:
    bind = op.get_bind()
    for row in _ROWS:
        row.__table__.create(bind=bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    for row in reversed(_ROWS):
        row.__table__.drop(bind=bind, checkfirst=True)
