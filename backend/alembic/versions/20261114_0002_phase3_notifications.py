"""phase3_notifications

Revision ID: 20261114_0002
Revises: 20261114_0001
Create Date: 2026-11-14 21:00:00.000000

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.engine.reflection import Inspector

# revision identifiers, used by Alembic.
revision: str = '20261114_0002'
down_revision: Union[str, None] = '20261114_0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    inspector = Inspector.from_engine(conn)
    existing_tables = inspector.get_table_names()

    # 1. Create notifications table if not exists
    if 'notifications' not in existing_tables:
        op.create_table(
            'notifications',
            sa.Column('id', sa.Integer(), autoincrement=True, nullable=False),
            sa.Column('user_id', sa.String(length=32), nullable=False),
            sa.Column('title', sa.String(length=128), nullable=False),
            sa.Column('message', sa.String(length=512), nullable=False),
            sa.Column('notification_type', sa.String(length=32), server_default='INFO', nullable=False),
            sa.Column('category', sa.String(length=32), server_default='CLINICAL', nullable=False),
            sa.Column('patient_id', sa.String(length=32), nullable=True),
            sa.Column('room_id', sa.String(length=32), nullable=True),
            sa.Column('link', sa.String(length=128), nullable=True),
            sa.Column('is_read', sa.Boolean(), server_default='0', nullable=False),
            sa.Column('is_simulated', sa.Boolean(), server_default='0', nullable=False),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.Column('read_at', sa.DateTime(), nullable=True),
            sa.ForeignKeyConstraint(['user_id'], ['users.id'], ondelete='CASCADE'),
            sa.PrimaryKeyConstraint('id')
        )
        op.create_index('ix_notifications_user_id', 'notifications', ['user_id'], unique=False)
        op.create_index('ix_notifications_category', 'notifications', ['category'], unique=False)
        op.create_index('ix_notifications_patient_id', 'notifications', ['patient_id'], unique=False)
        op.create_index('ix_notifications_is_read', 'notifications', ['is_read'], unique=False)
        op.create_index('ix_notifications_is_simulated', 'notifications', ['is_simulated'], unique=False)
        op.create_index('ix_notifications_created_at', 'notifications', ['created_at'], unique=False)

    # 2. Add category column to activity_logs if not present, and backfill
    activity_cols = [c['name'] for c in inspector.get_columns('activity_logs')]
    if 'category' not in activity_cols:
        with op.batch_alter_table('activity_logs', schema=None) as batch_op:
            batch_op.add_column(sa.Column('category', sa.String(length=32), server_default='OTHER', nullable=False))
            batch_op.create_index('ix_activity_logs_category', ['category'], unique=False)

        # Backfill existing records with explicit mapping and 'OTHER' fallback
        op.execute(
            """
            UPDATE activity_logs SET category = CASE
                WHEN event_type IN ('QUEUE_PUSH', 'QUEUE_POP', 'PRIORITY_AGED') THEN 'QUEUE'
                WHEN event_type = 'PATIENT_UPDATED' THEN 'CLINICAL'
                WHEN event_type IN ('ROOM_ASSIGNED', 'TREATMENT_COMPLETE') THEN 'ROOMS'
                WHEN event_type LIKE 'SIMULATION_%' THEN 'SIMULATION'
                WHEN event_type IN ('USER_REGISTERED', 'USER_SESSIONS_REVOKED') THEN 'SECURITY'
                WHEN event_type LIKE 'USER_%' OR event_type = 'SETTINGS_UPDATED' THEN 'ADMIN'
                ELSE 'OTHER'
            END
            """
        )


def downgrade() -> None:
    conn = op.get_bind()
    inspector = Inspector.from_engine(conn)
    existing_tables = inspector.get_table_names()

    # 1. Remove category from activity_logs
    if 'activity_logs' in existing_tables:
        activity_cols = [c['name'] for c in inspector.get_columns('activity_logs')]
        if 'category' in activity_cols:
            with op.batch_alter_table('activity_logs', schema=None) as batch_op:
                batch_op.drop_index('ix_activity_logs_category')
                batch_op.drop_column('category')

    # 2. Drop notifications table
    if 'notifications' in existing_tables:
        op.drop_table('notifications')
