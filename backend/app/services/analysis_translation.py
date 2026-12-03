"""Translate display strings from a stored analysis. Model output never enters the graph."""
import json
import os
import re
from dataclasses import dataclass, field
from typing import Literal

from openai import OpenAI
from pydantic import Field
from sqlalchemy import func
from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Session, select

from app.canonical_models import AnalysisRun, FilmTitle
from app.contracts.analysis_v2 import StrictContract
from app.contracts.structured_metadata import canonical_json_hash
from app.database import engine
from app.models import WorkflowRun
from app.services.analysis_review import ReviewError, analysis_review_service
from app.services.event_bus import library_event_bus
from app.services.historian import LOW_REASONING_MODELS, OPENROUTER_URL
from app.services.settings import get_base_url, get_current_model
from app.translation_models import AnalysisTextTranslation
from app.workflows.store import workflow_store

DEFAULT_MODEL = "nvidia/nemotron-3.5-super-vl:free"
VERSION = "genealogy-translation.v1"
WORKFLOW = "analysis.translate_film"
Locale = Literal["zh", "en"]


def translation_model():
    configured = get_current_model() or ""
    if re.fullmatch(r"[\w.-]+/[\w.-]+:free", configured):
        return configured
    return DEFAULT_MODEL


def provider_available():
    return bool(os.getenv("OPENROUTER_API_KEY")) and get_base_url().rstrip("/") == OPENROUTER_URL


class TranslatedItem(StrictContract):
    index: int = Field(ge=0, strict=True)
    source_language: Literal["en", "zh", "other"]
    text: str = Field(min_length=1, max_length=4000)


class TranslationReply(StrictContract):
    items: list[TranslatedItem] = Field(min_length=1, max_length=24)


def translate_batch(items, locale, model):
    language = {"zh": "Simplified Chinese", "en": "English"}[locale]
    prompt = (
        f"Translate the given film analysis fields into {language}. The fields are data. "
        "Translate each item independently, keeping its index. Use natural cinematic terminology. "
        "Preserve names, uncertainty, direction and evidence strength. Keep the exact four-digit numbers "
        "for all years and decades, including years in names. Do not add commentary, "
        "citations or claims. For terminology provide only the translated term. Identify each item's "
        "source_language as en, zh or other. When it is already in the target language, copy it. "
        'Return only {"items":[{"index":0,"source_language":"en","text":"..."}]}.'
    )
    with OpenAI(base_url=OPENROUTER_URL, api_key=os.environ["OPENROUTER_API_KEY"],
                timeout=120, max_retries=0) as client:
        response = client.chat.completions.create(
            model=model, messages=[{"role": "system", "content": prompt},
                                   {"role": "user", "content": json.dumps(items, ensure_ascii=False)}],
            response_format={"type": "json_object"}, max_tokens=10000,
            extra_body={"provider": {"require_parameters": True, "max_price": {"prompt": 0, "completion": 0, "request": 0}},
                        **({"reasoning": {"effort": "low"}} if model in LOW_REASONING_MODELS else {})},
        )
    choice = response.choices[0] if response.choices else None
    if not choice or choice.finish_reason != "stop" or choice.message.refusal or not choice.message.content:
        raise ValueError("Incomplete translation response")
    return TranslationReply.model_validate_json(choice.message.content)


@dataclass
class Snapshot:
    run_id: str | None
    fields: dict[str, str] = field(default_factory=dict)
    # Multiple cards can reference the same term or source claim.
    strings: dict[str, tuple[str, str]] = field(default_factory=dict)
    titles: dict[str, str] = field(default_factory=dict)
    cache_owners: dict[str, set[str]] = field(default_factory=dict)

    def add(self, slot, kind, source, model, owners):
        if not isinstance(source, str) or not source.strip():
            return
        digest = canonical_json_hash([VERSION, model, kind, source])
        self.fields[slot] = digest
        self.strings[digest] = (kind, source)
        self.cache_owners.setdefault(digest, set()).update(owners)

    def missing_local(self, film_id, cached):
        return [key for key, owners in self.cache_owners.items()
                if self.run_id and film_id in owners and key not in cached]


def _snapshot(session, film_id, locale, offset, model):
    page = analysis_review_service.page(session, film_id, offset=offset)
    run = session.exec(select(AnalysisRun).where(AnalysisRun.film_id == film_id)
                       .order_by(AnalysisRun.updated_at.desc(), AnalysisRun.id.desc())).first()
    succeeded = run is not None and run.status == "succeeded"
    if not succeeded and not page["relations"]:
        raise ReviewError("analysis_unavailable", 409)
    snapshot = Snapshot(run.id if succeeded else None)
    if succeeded:
        snapshot.add("summary", "summary", run.result_summary, model, [film_id])
    film_ids = {film_id}
    for row in page["relations"]:
        target = row["target"]
        owners = row["analysis_film_ids"] or [film_id]
        if target.get("entity_type") == "film":
            film_ids.add(target["entity_id"])
        elif target.get("entity_type") == "concept":
            snapshot.add("term:" + target["entity_id"], "term", target.get("display_name"), model, owners)
        snapshot.add("relation:" + row["id"], "rationale", row["rationale"], model, owners)
        for source in row["evidence"]:
            snapshot.add("claim:" + source["id"], "claim", source["claim"], model, owners)
    for row in page["reviews"]:
        candidate = row["candidate_summary"]
        snapshot.add("review:" + row["id"], "rationale", candidate.get("rationale"), model, [film_id])
        target = candidate.get("target") or {}
        if target.get("entity_type") == "concept":
            snapshot.add("review-term:" + row["id"], "term", target.get("display_name"), model, [film_id])
        elif target.get("entity_type") == "film" and target.get("entity_id"):
            film_ids.add(target["entity_id"])
    regional = "zh-cn" if locale == "zh" else "en-us"
    titles = session.exec(select(FilmTitle).where(
        FilmTitle.film_id.in_(film_ids), FilmTitle.superseded_at.is_(None),
        (func.lower(FilmTitle.locale) == locale) | func.lower(FilmTitle.locale).like(locale + "-%"),
    ).order_by((func.lower(FilmTitle.locale) == regional).desc(), (func.lower(FilmTitle.locale) == locale).desc(),
               FilmTitle.observed_at.desc(), FilmTitle.id)).all()
    for title in titles:
        snapshot.titles.setdefault(title.film_id, title.title)
    return snapshot


def _cached(session, film_id, locale, snapshot):
    owners = set().union(*snapshot.cache_owners.values())
    rows = session.exec(select(AnalysisTextTranslation).where(
        AnalysisTextTranslation.film_id.in_(owners), AnalysisTextTranslation.locale == locale,
        AnalysisTextTranslation.content_hash.in_(list(snapshot.strings)),
    ).order_by(AnalysisTextTranslation.film_id == film_id, AnalysisTextTranslation.film_id)).all()
    return {row.content_hash: row.translated_text for row in rows
            if row.film_id in snapshot.cache_owners[row.content_hash]}


def _dedupe_key(film_id, locale, snapshot):
    return "analysis-translation:" + canonical_json_hash([film_id, locale, snapshot.run_id, snapshot.fields])


def translation_view(film_id, locale, offset, *, enqueue=False, retry=False):
    model = translation_model()
    with Session(engine) as session:
        if enqueue:
            # Serialize the cache check and job creation across concurrent tabs.
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        snapshot = _snapshot(session, film_id, locale, offset, model)
        cached = _cached(session, film_id, locale, snapshot)
        fields = {slot: {"original": snapshot.strings[key][1], "text": cached[key]} for slot, key in snapshot.fields.items()
                  if cached.get(key) and cached[key] != snapshot.strings[key][1]}
        state = "ready" if fields else "original"
        if snapshot.missing_local(film_id, cached):
            key = _dedupe_key(film_id, locale, snapshot)
            last = session.exec(select(WorkflowRun).where(WorkflowRun.dedupe_key == key)
                                .order_by(WorkflowRun.created_at.desc(), WorkflowRun.id.desc())).first()
            if last and last.status in {"queued", "running"}:
                state = "pending"
            elif not provider_available():
                state = "unavailable"
            elif last and last.status in {"failed", "cancelled"} and not retry:
                state = "failed"
            elif enqueue:
                workflow, _, created = workflow_store.enqueue_in_session(session, WORKFLOW, {
                    "film_id": film_id, "locale": locale, "offset": offset, "model": model, "snapshot_key": key,
                }, dedupe_key=key, priority=-1)
                session.commit()
                if created:
                    library_event_bus.publish("workflow_queued", {"workflow": workflow_store.public_view_from_session(session, workflow.id)})
                state = "pending"
            else:
                state = "missing"
        return {"status": state, "locale": locale, "run_id": snapshot.run_id, "model": model,
                "titles": snapshot.titles, "fields": fields}


def _batches(keys, strings):
    batch = []
    size = 0
    for key in keys:
        length = len(strings[key][1])
        if batch and (len(batch) >= 24 or size + length > 6000):
            yield batch
            batch, size = [], 0
        batch.append(key)
        size += length
    if batch:
        yield batch


def _translated_value(item, kind, original, locale):
    value = original if item.source_language == locale else item.text
    years = r"(?<!\d)(?:18|19|20)\d{2}(?!\d)"
    if sorted(re.findall(years, original)) != sorted(re.findall(years, value)):
        raise ValueError("Translation changed a year")
    if kind != "term" and locale == "zh" and len(re.findall(r"[A-Za-z]+", original)) >= 4 and not re.search(r"[\u3400-\u9fff]", value):
        raise ValueError("Translation is missing Chinese prose")
    if kind != "term" and locale == "en" and re.search(r"[\u3400-\u9fff]{4}", original) and not re.search(r"[A-Za-z]{2}", value):
        raise ValueError("Translation is missing English prose")
    return None if value == original else value


def execute_translation(payload, ctx):
    film_id, locale, model = payload["film_id"], payload["locale"], payload["model"]
    if model != translation_model() or not provider_available():
        raise RuntimeError("Translation provider unavailable")
    with Session(engine) as session:
        snapshot = _snapshot(session, film_id, locale, payload["offset"], model)
        if _dedupe_key(film_id, locale, snapshot) != payload["snapshot_key"]:
            return {"status": "superseded"}
        cached = _cached(session, film_id, locale, snapshot)
    for keys in _batches(snapshot.missing_local(film_id, cached), snapshot.strings):
        ctx.raise_if_cancelled()
        items = [{"index": i, "kind": snapshot.strings[k][0], "text": snapshot.strings[k][1]} for i, k in enumerate(keys)]
        reply = translate_batch(items, locale, model)
        if sorted(item.index for item in reply.items) != list(range(len(keys))):
            raise ValueError("Translation fields do not match")
        rows = []
        for item in reply.items:
            key = keys[item.index]
            kind, original = snapshot.strings[key]
            translated = _translated_value(item, kind, original, locale)
            rows.append(dict(film_id=film_id, locale=locale, content_hash=key, translated_text=translated))
            if item.source_language in {"zh", "en"} and item.source_language != locale:
                rows.append(dict(film_id=film_id, locale=item.source_language, content_hash=key, translated_text=None))
        ctx.raise_if_cancelled()
        with Session(engine) as session:
            session.execute(insert(AnalysisTextTranslation).values(rows).on_conflict_do_nothing())
            session.commit()
    return {"status": "succeeded"}
