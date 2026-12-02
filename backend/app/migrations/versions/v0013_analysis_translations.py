from sqlalchemy import Connection

from app.migrations.runner import Migration
from app.translation_models import AnalysisTextTranslation


def upgrade(connection: Connection) -> None:
    AnalysisTextTranslation.__table__.create(connection, checkfirst=True)


MIGRATION = Migration(version=13, name="analysis_text_translations",
                      checksum_material="v13:film-locale-content-translation-cache.v1", upgrade=upgrade)
