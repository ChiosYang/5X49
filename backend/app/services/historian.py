import json
import os
from dataclasses import dataclass
from typing import Literal
from urllib.parse import quote, urlsplit

import requests
from dotenv import load_dotenv
from openai import OpenAI

from app.contracts.analysis_v2 import (
    AnalysisV2Input,
    AnalysisV2Output,
    GeneratedAnalysisV2Output,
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


ANALYSIS_PROMPT_VERSION = "genealogy-v2.v3"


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
            return AnalysisModelConfiguration(
                "openrouter", model, reasoning_effort="low" if low_reasoning else None,
                max_output_tokens=6000 if low_reasoning else 3600, base_url=base_url,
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
            "must always use subject_to_target. Reuse an available_concepts entry by entity_id when "
            "it is semantically appropriate; only use a name-only Concept when none of the supplied "
            "options fit. Prefer tmdb.movie identifiers for film targets only when you are certain. "
            "When an external ID is supplied, its display_name and release_year must describe that "
            "same identity; never guess an ID. Otherwise use display_name and release_year so the "
            "reference can enter review. Include at most two Evidence candidates per assertion, and "
            "only use public HTTP(S) URLs that you are confident exist.\n\n"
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
        if self._client_factory is None:
            with OpenAI(
                api_key=os.environ["OPENROUTER_API_KEY"],
                base_url=configuration.base_url or get_base_url(),
                **({"max_retries": 0, "timeout": 90.0} if free_route else {}),
            ) as client:
                response = client.chat.completions.create(**request)
        else:
            response = self._client_factory().chat.completions.create(**request)
        raw_content = response.choices[0].message.content
        if not raw_content:
            raise ValueError("Analysis provider returned an empty response")
        output = GeneratedAnalysisV2Output.model_validate_json(raw_content)
        usage = getattr(response, "usage", None)
        input_tokens = getattr(usage, "prompt_tokens", None)
        output_tokens = getattr(usage, "completion_tokens", None)
        raw_cost = getattr(usage, "cost", None)
        try:
            estimated_cost = float(raw_cost) if raw_cost is not None else None
        except (TypeError, ValueError):
            estimated_cost = None
        if estimated_cost is not None and estimated_cost < 0:
            estimated_cost = None
        return AnalysisGenerationResult(
            output=output,
            input_tokens=input_tokens if isinstance(input_tokens, int) and input_tokens >= 0 else None,
            output_tokens=output_tokens if isinstance(output_tokens, int) and output_tokens >= 0 else None,
            estimated_cost=estimated_cost,
            currency="USD" if estimated_cost is not None else None,
        )
