from sqlalchemy import Connection

from app.canonical_models import HiddenGenealogyRelation
from app.migrations.runner import Migration


def upgrade(connection: Connection) -> None:
    HiddenGenealogyRelation.__table__.create(connection, checkfirst=True)


MIGRATION = Migration(version=14, name="genealogy_visibility",
                      checksum_material="v14:profile-film-hidden-assertions.v1", upgrade=upgrade)
