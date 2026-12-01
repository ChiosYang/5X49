import json
import logging
import math
import os
import time
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote, urlsplit

import requests
import httpx
from dotenv import load_dotenv
from openai import APIConnectionError, APIError, OpenAI
from pydantic import Field, ValidationError

from app.contracts.analysis_persistence import normalize_evidence_uri
from app.contracts.analysis_v2 import (
    AnalysisV2Input,
    AnalysisV2Output,
    AnalysisEvidenceCandidate,
    GeneratedAnalysisV2Output,
    StrictContract,
)

load_dotenv(".env.local")

from app.services.settings import get_current_model, get_base_url

OPENROUTER_URL = "https://openrouter.ai/api/v1"
DEFAULT_FREE_ANALYSIS_MODEL = "particle-ai/particle-1:free"
LOW_REASONING_MODELS = {"baidu/ernie-5.5-flash-preview:free", "nvidia/nemotron-3.5-super-vl:free"}


def _free_analysis_model(selected: str) -> str:
    if not selected.endswith(":free") or selected == DEFAULT_FREE_ANALYSIS_MODEL:
        return DEFAULT_FREE_ANALYSIS_MODEL
    # A saved model can remain listed after its last provider stops serving it.
    model_id = quote(selected, safe="/:")
    try:
        response = requests.get(f"{OPENROUTER_URL}/models/{model_id}/endpoints", timeout=5)
        if response.status_code == 404:
            return DEFAULT_FREE_ANALYSIS_MODEL
        response.raise_for_status()
        endpoints = response.json()["data"]["endpoints"]
    except (requests.RequestException, ValueError, KeyError, TypeError):
        return selected
    return DEFAULT_FREE_ANALYSIS_MODEL if endpoints == [] else selected


ANALYSIS_PROMPT_VERSION = "genealogy-v2.v5"


class AnalysisProviderConfigurationError(RuntimeError):
    pass


@dataclass(frozen=True)
class AnalysisModelConfiguration:
    provider: str
    model: str
    reasoning_effort: Literal["low", "medium", "high", "max"] | None = None
    max_output_tokens: int | None = None
    base_url: str | None = None


def analysis_prompt_snapshot(configuration: AnalysisModelConfiguration) -> str:
    reasoning = configuration.reasoning_effort or "provider_default"
    maximum = configuration.max_output_tokens or "provider_default"
    return f"{ANALYSIS_PROMPT_VERSION}|reasoning={reasoning}|max={maximum}"


@dataclass(frozen=True)
class AnalysisGenerationResult:
    output: AnalysisV2Output
    input_tokens: int | None = None
    output_tokens: int | None = None
    estimated_cost: float | None = None
    currency: str | None = None
    generation_attempts: int = 1
    connection_retries: int = 0
    source_requests: int = 0


class _SourceSuggestion(StrictContract):
    assertion_index: int = Field(ge=0, lt=8)
    sources: list[AnalysisEvidenceCandidate] = Field(max_length=2)


class _SourceSuggestions(StrictContract):
    suggestions: list[_SourceSuggestion] = Field(max_length=8)


def _source_uri(source):
    try:
        return normalize_evidence_uri(str(source.source_uri))
    except (TypeError, ValueError):
        return None


def _source_followup(client, request, film, output, receipts):
    """Fill available citation slots on existing genealogy claims, without changing the claims."""
    missing = {}
    for i, a in enumerate(output.assertions):
        if a.predicate.value in {"REMAKE_OF", "ADAPTED_FROM", "INFLUENCED_BY"} and len(a.evidence_candidates) < 2:
            missing[i] = {
                "predicate": a.predicate.value, "direction": a.direction,
                "target": a.target.model_dump(mode="json", exclude_none=True),
                "rationale": a.rationale, "remaining_slots": 2 - len(a.evidence_candidates),
                "existing_titles": [e.source_title for e in a.evidence_candidates],
            }
    if not missing:
        return output, 0, 0
    prompt = (
        "You are verifying film bibliography. For each indexed claim, supply at most the stated "
        "number of additional real public sources that explicitly document this particular connection "
        "between the works. Prefer specific film institute or museum essays, filmmaker interviews, "
        "production histories and reliable catalog or reference articles. Use the actual article URL "
        "and an accurate short paraphrase of what it supports. Do not guess URLs, cite a generic "
        "homepage, or give a source for a different work with the same title. If you cannot identify "
        "such a source, omit the suggestion. Do not add or change claims. Return JSON only.\n"
        f"SUBJECT: {json.dumps([film.canonical_title, film.original_title, film.release_year], ensure_ascii=False)}\n"
        f"CLAIMS: {json.dumps(missing, ensure_ascii=False)}\n"
        f"SCHEMA: {json.dumps(_SourceSuggestions.model_json_schema(), ensure_ascii=False)}"
    )
    lookup = {**request, "messages": [{"role": "user", "content": prompt}]}
    try:
        response, reconnects = _request_completion(client, lookup, free_route=True)
    except APIError as exc:
        # The primary analysis remains usable. An unreceipted lookup must not
        # silently produce a "complete" token/cost record in strict evaluation.
        receipts.append(None)
        logging.getLogger(__name__).warning("Source request unavailable: %s", type(exc).__name__)
        return output, 1, 0
    receipts.append(getattr(response, "usage", None))
    choice = response.choices[0] if response.choices else None
    if (not choice or not choice.message.content or getattr(choice.message, "refusal", None)
            or getattr(choice, "finish_reason", None) in {"error", "content_filter"}):
        return output, 1, reconnects
    try:
        found = _SourceSuggestions.model_validate_json(choice.message.content)
    except ValidationError:
        return output, 1, reconnects
    assertions = list(output.assertions)
    for item in found.suggestions:
        if item.assertion_index not in missing:
            continue
        original = assertions[item.assertion_index]
        sources = list(original.evidence_candidates)
        seen = {_source_uri(source) for source in sources}
        for source in item.sources:
            uri = _source_uri(source)
            if len(sources) < 2 and uri and uri not in seen and source.stance in {"supports", "context"}:
                sources.append(source)
                seen.add(uri)
        assertions[item.assertion_index] = original.model_copy(update={"evidence_candidates": sources})
    return output.model_copy(update={"assertions": assertions}), 1, reconnects


def _request_completion(client, request, *, free_route):
    """Reconnect before dispatch only. Never replay an ambiguous write or response."""
    for retry in range(3):
        try:
            return client.chat.completions.create(**request), retry
        except APIConnectionError as exc:
            before_dispatch = isinstance(exc.__cause__, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
            if not free_route or not before_dispatch or retry == 2:
                raise
            time.sleep(0.5 * (2 ** retry))


class FilmHistorian:
    def __init__(self, *, client_factory=None):
        # Production keeps the dynamic client; isolated evaluation can pin a
        # provider endpoint without changing global settings.
        self._client_factory = client_factory

    def analysis_configuration(self) -> AnalysisModelConfiguration:
        base_url = get_base_url()
        host = urlsplit(base_url).hostname
        model = get_current_model()
        if host == "openrouter.ai":
            model = _free_analysis_model(model)
            low_reasoning = model in LOW_REASONING_MODELS
            output_limit = 6000 if low_reasoning else 3600
            if model == "nvidia/nemotron-3.5-super-vl:free":
                output_limit = 10000
            return AnalysisModelConfiguration(
                "openrouter", model, reasoning_effort="low" if low_reasoning else None,
                max_output_tokens=output_limit, base_url=base_url,
            )
        provider = "openai" if host == "api.openai.com" else "openai_compatible"
        return AnalysisModelConfiguration(provider, model, base_url=base_url)

    def analyze_v2(
        self,
        analysis_input: AnalysisV2Input,
        *,
        configuration: AnalysisModelConfiguration | None = None,
    ) -> AnalysisGenerationResult:
        configuration = configuration or self.analysis_configuration()
        if not os.getenv("OPENROUTER_API_KEY"):
            raise AnalysisProviderConfigurationError("Analysis provider is not configured")
        schema = GeneratedAnalysisV2Output.model_json_schema()
        prompt = (
            "You are a film historian. Return only one JSON object that validates against the "
            "provided Analysis V2 schema. Do not include hidden reasoning. Return no more than eight "
            "high-confidence assertion candidates; fewer is better than speculative coverage. Use "
            "concise, user-visible rationales. Omit qualifiers entirely: explanatory relationship "
            "labels, dates, and direction notes belong in the rationale, not qualifiers. Use "
            "direction=subject_to_target for influences on the subject film and "
            "direction=target_to_subject for later films influenced by the subject. Concept targets "
            "must always use subject_to_target. Prioritize documented direct remakes, adaptations "
            "and creative influences, including important successors. Use the most specific "
            "supported relationship: a remake is REMAKE_OF, not just a general influence. "
            "Use original title and year to disambiguate different films with the same name. "
            "For a distinctive movement, theme or style, explain what in this film supports it. "
            "The concept catalog is a vocabulary for expressing independently justified claims, "
            "not a list of traits of this film. Ignore near matches that do not describe the film. "
            "Reuse an exact concept by entity_id when available. Prefer tmdb.movie identifiers "
            "for film targets only when you are certain. "
            "When an external ID is supplied, its display_name and release_year must describe that "
            "same identity; never guess an ID. Otherwise use display_name and release_year so the "
            "reference can enter review. For a remake, adaptation or documented influence, give a "
            "specific, credible article that explicitly supports the connection and a second independent "
            "source when known. Never invent a citation or substitute a generic homepage. Include "
            "at most two Evidence candidates per assertion, using public HTTP(S) URLs.\n\n"
            f"INPUT:\n{analysis_input.model_dump_json()}\n\n"
            f"OUTPUT JSON SCHEMA:\n{json.dumps(schema, ensure_ascii=False, sort_keys=True)}"
        )
        request = {
            "model": configuration.model,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {"type": "json_object"},
        }
        free_route = configuration.provider == "openrouter" and configuration.model.endswith(":free")
        if free_route:
            request["extra_body"] = {
                "provider": {
                    "require_parameters": True,
                    "max_price": {"prompt": 0, "completion": 0, "request": 0},
                }
            }
        if configuration.reasoning_effort is not None:
            request["reasoning_effort"] = configuration.reasoning_effort
        if configuration.max_output_tokens is not None:
            request["max_tokens"] = configuration.max_output_tokens
        client_context = (nullcontext(self._client_factory()) if self._client_factory else OpenAI(
            api_key=os.environ["OPENROUTER_API_KEY"],
            base_url=configuration.base_url or get_base_url(),
            **({"max_retries": 0, "timeout": 180.0} if free_route else {}),
        ))
        receipts = []
        connection_retries = 0
        source_requests = 0
        # Only a completed, unusable output on an explicitly zero-priced route can retry.
        # Transport/authentication/limit errors propagate; no raw failed output is echoed.
        max_attempts = 3 if free_route else 1
        with client_context as client:
            for attempt in range(1, max_attempts + 1):
                response, reconnects = _request_completion(client, request, free_route=free_route)
                connection_retries += reconnects
                receipts.append(getattr(response, "usage", None))
                choice = response.choices[0] if response.choices else None
                if choice and (getattr(choice.message, "refusal", None)
                               or getattr(choice, "finish_reason", None) in {"content_filter", "error"}):
                    raise ValueError("Analysis provider did not return a usable completion")
                content = choice.message.content if choice else None
                try:
                    if not content:
                        raise ValueError("Analysis provider returned no content")
                    output = GeneratedAnalysisV2Output.model_validate_json(content)
                    if output.subject_film_id != analysis_input.film_id:
                        raise ValueError("Analysis subject does not match input")
                    break
                except ValueError as exc:
                    if attempt == max_attempts:
                        raise
                    problem = "empty or mismatched output"
                    if isinstance(exc, ValidationError):
                        problem = ", ".join(sorted({e["type"] for e in exc.errors(include_input=False)}))
                    correction = (
                        f"The previous response failed contract validation ({problem}). "
                        "Return a complete, concise JSON object with the exact input film_id, "
                        "a short helpful summary and only well-grounded relationships. "
                        "Check field types, lengths and allowed values before finishing."
                    )
                    request["messages"] = [{"role": "user", "content": prompt + "\n\n" + correction}]
            if free_route:
                output, source_requests, reconnects = _source_followup(client, request, analysis_input, output, receipts)
                connection_retries += reconnects

        def total_tokens(field):
            values = [getattr(usage, field, None) for usage in receipts]
            return sum(values) if all(type(v) is int and v >= 0 for v in values) else None

        try:
            costs = [float(getattr(usage, "cost", None)) for usage in receipts]
            estimated_cost = sum(costs) if all(math.isfinite(v) and v >= 0 for v in costs) else None
        except (ValueError, TypeError):
            estimated_cost = None
        return AnalysisGenerationResult(
            output=output,
            input_tokens=total_tokens("prompt_tokens"),
            output_tokens=total_tokens("completion_tokens"),
            estimated_cost=estimated_cost,
            currency="USD" if estimated_cost is not None else None,
            generation_attempts=attempt,
            connection_retries=connection_retries,
            source_requests=source_requests,
        )
