from sqlalchemy import Connection

from app.canonical_models import AchievementAward, AchievementPreference
from app.migrations.runner import Migration


def upgrade(connection: Connection) -> None:
    AchievementPreference.__table__.create(connection, checkfirst=True)
    AchievementAward.__table__.create(connection, checkfirst=True)


MIGRATION = Migration(version=15, name="cinephile_achievements",
                      checksum_material="v15:profile-achievements.v1", upgrade=upgrade)
