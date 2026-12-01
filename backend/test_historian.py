import os
import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
import httpx
from openai import APIConnectionError

from app.contracts.analysis_v2 import AnalysisV2Input, AnalysisV2Output
from app.services.historian import DEFAULT_FREE_ANALYSIS_MODEL, OPENROUTER_URL, FilmHistorian


class FreeGenealogyTests(unittest.TestCase):
    def setUp(self):
        self.client = Mock()
        self.historian = FilmHistorian(client_factory=lambda: self.client)
        self.sample = AnalysisV2Input(film_id="film_" + "1" * 32, canonical_title="Fixture")
        output = AnalysisV2Output(subject_film_id=self.sample.film_id, summary="Fixture summary")
        self.client.chat.completions.create.return_value = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=output.model_dump_json()))],
            usage=SimpleNamespace(prompt_tokens=100, completion_tokens=30, cost=0),
        )

    def configuration(self, selected, base_url=OPENROUTER_URL):
        with (
            patch("app.services.historian.get_base_url", return_value=base_url),
            patch("app.services.historian.get_current_model", return_value=selected),
        ):
            return self.historian.analysis_configuration()

    def test_retired_free_selection_uses_named_free_default(self):
        with patch("app.services.historian.requests.get") as fetch:
            fetch.return_value.json.return_value = {"data": {"endpoints": []}}
            config = self.configuration("fixture/retired:free")
            fetch.assert_called_once_with(OPENROUTER_URL + "/models/fixture/retired:free/endpoints", timeout=5)
            fetch.return_value.status_code = 404
            self.assertEqual(self.configuration("fixture/missing:free").model, DEFAULT_FREE_ANALYSIS_MODEL)
        self.assertEqual(config.model, DEFAULT_FREE_ANALYSIS_MODEL)

    def test_paid_or_router_selection_uses_named_free_default_without_lookup(self):
        with patch("app.services.historian.requests.get") as fetch:
            for selected in ("fixture/paid", "openrouter/free", DEFAULT_FREE_ANALYSIS_MODEL):
                self.assertEqual(self.configuration(selected).model, DEFAULT_FREE_ANALYSIS_MODEL)
            fetch.assert_not_called()

    def test_active_selection_is_pinned_and_request_has_zero_price_limits(self):
        selected = "fixture/selected:free"
        with patch("app.services.historian.requests.get") as fetch:
            fetch.return_value.json.return_value = {"data": {"endpoints": [{"tag": "fixture"}]}}
            config = self.configuration(selected)
        with patch.dict(os.environ, OPENROUTER_API_KEY="fixture"):
            result = self.historian.analyze_v2(self.sample, configuration=config)
        request = self.client.chat.completions.create.call_args.kwargs
        self.assertEqual(request["model"], selected)
        self.assertEqual(request["max_tokens"], config.max_output_tokens)
        self.assertEqual(request["extra_body"]["provider"]["max_price"],
                         {"prompt": 0, "completion": 0, "request": 0})
        self.assertTrue(request["extra_body"]["provider"]["require_parameters"])
        self.assertEqual(result.estimated_cost, 0)

    def test_catalog_outage_preserves_explicit_free_selection(self):
        with patch("app.services.historian.requests.get", side_effect=requests.Timeout()):
            self.assertEqual(self.configuration("fixture/selected:free").model, "fixture/selected:free")

    def test_source_followup_is_bound_to_existing_claims_and_receipts(self):
        create = self.client.chat.completions.create
        source = {"source_title": "Source", "source_uri": "https://example.com/film", "claim": "Fixture"}
        primary = {"subject_film_id": self.sample.film_id, "summary": "Summary", "assertions": [
            {"predicate": "REMAKE_OF", "rationale": "Adaptation history", "target": {
                "entity_type": "film", "display_name": "Earlier", "release_year": 1950}},
            {"predicate": "HAS_THEME", "rationale": "Theme", "target": {"entity_type": "concept", "display_name": "Theme"}},
        ]}
        def response(data):
            return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(data)))],
                                   usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, cost=0))
        create.side_effect = [response(primary), response({"suggestions": [
            {"assertion_index":0,"sources":[source, source]}, {"assertion_index":1,"sources":[source]},
        ]})]
        with patch.dict(os.environ, OPENROUTER_API_KEY="fixture"):
            result = self.historian.analyze_v2(self.sample, configuration=self.configuration(DEFAULT_FREE_ANALYSIS_MODEL))
        self.assertEqual((result.source_requests, result.generation_attempts, result.input_tokens), (1,1,20))
        self.assertEqual([len(a.evidence_candidates) for a in result.output.assertions], [1,0])
        self.assertEqual([a.predicate.value for a in result.output.assertions], ["REMAKE_OF","HAS_THEME"])
        self.assertEqual(create.call_args.kwargs["extra_body"]["provider"]["max_price"]["request"], 0)
        create.side_effect = [response(primary), APIConnectionError(request=httpx.Request("POST","https://fixture.example"))]
        with patch.dict(os.environ, OPENROUTER_API_KEY="fixture"):
            partial = self.historian.analyze_v2(self.sample, configuration=self.configuration(DEFAULT_FREE_ANALYSIS_MODEL))
        self.assertEqual(partial.output.summary, "Summary")
        self.assertIsNone(partial.input_tokens)
        self.assertIsNone(partial.estimated_cost)

    def test_reconnects_before_dispatch_and_accounts_for_real_completions(self):
        create = self.client.chat.completions.create
        good = create.return_value
        request = httpx.Request("POST", "https://fixture.example/v1")
        error = APIConnectionError(request=request)
        error.__cause__ = httpx.ConnectError("synthetic connect failure", request=request)
        create.side_effect = [error, good]
        with patch("app.services.historian.time.sleep"), patch.dict(os.environ, OPENROUTER_API_KEY="fixture"):
            result = self.historian.analyze_v2(self.sample, configuration=self.configuration(DEFAULT_FREE_ANALYSIS_MODEL))
        self.assertEqual((result.generation_attempts, result.connection_retries, result.input_tokens), (1, 1, 100))
        for cause, route, attempts in ((httpx.ReadTimeout, DEFAULT_FREE_ANALYSIS_MODEL, 1),
                                       (httpx.ConnectTimeout, DEFAULT_FREE_ANALYSIS_MODEL, 3),
                                       (httpx.ConnectError, "custom", 1)):
            error.__cause__ = cause("synthetic", request=request)
            create.reset_mock()
            create.side_effect = error
            base = OPENROUTER_URL if route.endswith(":free") else "https://custom.example/v1"
            with (patch("app.services.historian.time.sleep"), patch.dict(os.environ, OPENROUTER_API_KEY="fixture"),
                  self.assertRaises(APIConnectionError)):
                self.historian.analyze_v2(self.sample, configuration=self.configuration(route, base))
            self.assertEqual(create.call_count, attempts)

    def test_reasoning_models_leave_room_for_structured_output(self):
        with patch("app.services.historian.requests.get") as fetch:
            fetch.return_value.json.return_value = {"data": {"endpoints": [{"tag": "fixture"}]}}
            for model, limit in (("baidu/ernie-5.5-flash-preview:free", 6000),
                                 ("nvidia/nemotron-3.5-super-vl:free", 10000)):
                config = self.configuration(model)
                self.assertEqual((config.model, config.reasoning_effort, config.max_output_tokens),
                                 (model, "low", limit))

    def test_free_format_repair_accounts_for_all_responses(self):
        create = self.client.chat.completions.create
        good = create.return_value
        bad = SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="{}"))], usage=good.usage)
        create.side_effect = [bad, SimpleNamespace(choices=[], usage=good.usage), good]
        with patch.dict(os.environ, OPENROUTER_API_KEY="fixture"):
            result = self.historian.analyze_v2(self.sample, configuration=self.configuration(DEFAULT_FREE_ANALYSIS_MODEL))
        self.assertEqual((result.input_tokens, result.output_tokens, result.estimated_cost), (300, 90, 0))
        self.assertEqual(result.generation_attempts, 3)
        self.assertTrue(all(c.kwargs["model"] == DEFAULT_FREE_ANALYSIS_MODEL for c in create.call_args_list))

    def test_invalid_outputs_stop_at_limit_and_never_retry_other_routes_or_refusals(self):
        create = self.client.chat.completions.create
        for route, reason, limit in ((DEFAULT_FREE_ANALYSIS_MODEL, "stop", 3),
                                     (DEFAULT_FREE_ANALYSIS_MODEL, "content_filter", 1),
                                     ("custom", "stop", 1)):
            create.reset_mock()
            create.return_value.choices = [SimpleNamespace(message=SimpleNamespace(content=None),
                                                           finish_reason=reason)]
            base = OPENROUTER_URL if route.endswith(":free") else "https://custom.example/v1"
            with patch.dict(os.environ, OPENROUTER_API_KEY="fixture"), self.assertRaises(ValueError):
                self.historian.analyze_v2(self.sample, configuration=self.configuration(route, base))
            self.assertEqual(create.call_count, limit)

    def test_compatible_provider_keeps_its_model_and_request_format(self):
        with patch("app.services.historian.requests.get") as fetch:
            config = self.configuration("fixture/custom", "https://models.example/v1")
            fetch.assert_not_called()
        with patch.dict(os.environ, OPENROUTER_API_KEY="fixture"):
            self.historian.analyze_v2(self.sample, configuration=config)
        request = self.client.chat.completions.create.call_args.kwargs
        self.assertEqual(request["model"], "fixture/custom")
        self.assertNotIn("extra_body", request)
