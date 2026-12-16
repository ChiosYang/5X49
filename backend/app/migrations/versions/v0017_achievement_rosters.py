"""Freeze curated membership at enrolment without mutating any V1 or V2.0 entry."""
from app.canonical_models import AchievementRoster
from app.migrations.runner import Migration


def upgrade(connection):
    AchievementRoster.__table__.create(connection, checkfirst=True)


MIGRATION = Migration(version=17, name="achievement_rosters",
                      checksum_material="v17:achievement-rosters.v1", upgrade=upgrade)
