"""Add opt-in milestone progression table without mutating frozen personal goals."""
from app.canonical_models import LibraryAchievementMilestone
from app.migrations.runner import Migration


def upgrade(connection):
    LibraryAchievementMilestone.__table__.create(connection, checkfirst=True)


MIGRATION = Migration(version=18, name="achievement_milestones",
                      checksum_material="v18:achievement-milestones.v1", upgrade=upgrade)
