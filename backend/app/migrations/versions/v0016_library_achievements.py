"""Add personal, collection-driven definitions without changing any classic award."""
from app.canonical_models import LibraryAchievement, LibraryAchievementState
from app.migrations.runner import Migration


def upgrade(connection):
    LibraryAchievement.__table__.create(connection, checkfirst=True)
    LibraryAchievementState.__table__.create(connection, checkfirst=True)


MIGRATION = Migration(version=16, name="library_achievements",
                      checksum_material="v16:library-achievements.v1", upgrade=upgrade)
