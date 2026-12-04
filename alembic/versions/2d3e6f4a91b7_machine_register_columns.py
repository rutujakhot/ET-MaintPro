"""add columns from the machine register workbook

Revision ID: 2d3e6f4a91b7
Revises: 9b1bfe0cbd44
Create Date: 2026-12-04
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "2d3e6f4a91b7"
down_revision: Union[str, None] = "9b1bfe0cbd44"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("machines", sa.Column("sr_no", sa.Integer(), nullable=True))
    op.add_column("machines", sa.Column("year_of_commissioning", sa.String(length=32), nullable=True))
    op.add_column("machines", sa.Column("location", sa.String(length=160), nullable=True))
    op.add_column("machines", sa.Column("ranking", sa.String(length=16), nullable=True))


def downgrade() -> None:
    op.drop_column("machines", "ranking")
    op.drop_column("machines", "location")
    op.drop_column("machines", "year_of_commissioning")
    op.drop_column("machines", "sr_no")
