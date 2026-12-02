from sqlalchemy import CheckConstraint
from sqlmodel import Field, SQLModel


class AnalysisTextTranslation(SQLModel, table=True):
    __tablename__ = "analysis_text_translation"
    __table_args__ = (CheckConstraint("locale IN ('en','zh')"),)

    film_id: str = Field(foreign_key="film.id", ondelete="CASCADE", primary_key=True)
    locale: str = Field(primary_key=True)
    content_hash: str = Field(primary_key=True)
    # A null translation records that the source is already in this language.
    translated_text: str | None = None
