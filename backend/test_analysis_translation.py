import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import MagicMock, Mock, patch

from sqlmodel import Session, select

import test_analysis_runtime as fixtures
from app.canonical_models import AnalysisRun, FilmTitle
from app.models import Job, WorkflowRun
from app.services import analysis_translation as tr
from app.services.analysis import AnalysisService
from app.translation_models import AnalysisTextTranslation


class TranslationTests(unittest.TestCase):
    _add_film = staticmethod(fixtures.AnalysisRuntimeTests._add_film)
    tearDown = fixtures.AnalysisRuntimeTests.tearDown

    def setUp(self):
        fixtures.AnalysisRuntimeTests.setUp(self)
        self.enterContext(patch.object(tr, "engine", self.engine))
        self.enterContext(patch.object(tr, "translation_model", return_value=tr.DEFAULT_MODEL))
        self.available = self.enterContext(patch.object(tr, "provider_available", return_value=True))
        output = fixtures.AnalysisRuntimeTests._output()
        candidate = output.assertions[0].evidence_candidates[0]
        receipt = fixtures.VerifiedEvidenceCandidate("a000:e000", candidate, str(candidate.source_uri),
                                                   "c" * 64, "2026-12-02T00:00:00+00:00")
        AnalysisService(database_engine=self.engine, historian=fixtures._Historian(output), tmdb=fixtures._Tmdb(),
                        evidence=fixtures._Evidence(fixtures.EvidenceBatchResult((receipt,), ()))).analyze_film(fixtures.SUBJECT_ID)

    def view(self, locale="zh", enqueue=False, retry=False):
        return tr.translation_view(fixtures.SUBJECT_ID, locale, 0, enqueue=enqueue, retry=retry)

    def job(self):
        with Session(self.engine) as session:
            return session.exec(select(Job).where(Job.type == tr.WORKFLOW).order_by(Job.created_at.desc())).first()

    def test_unanalyzed_endpoint_reuses_only_contributing_cached_text_without_a_job(self):
        def mirror():
            return tr.translation_view(fixtures.ANCESTOR_ID, "zh", 0, enqueue=True)

        rationale = fixtures.AnalysisRuntimeTests._output().assertions[0].rationale
        with Session(self.engine) as session:
            session.add(AnalysisTextTranslation(film_id=fixtures.DESCENDANT_ID, locale="zh",
                        content_hash=tr.canonical_json_hash([tr.VERSION, tr.DEFAULT_MODEL, "rationale", rationale]),
                        translated_text="另一部电影的译文"))
            session.commit()
        self.assertEqual(mirror()["status"], "original")
        self.assertIsNone(self.job())
        self.view(enqueue=True)
        job = self.job()

        def translate(items, locale, model):
            return tr.TranslationReply(items=[tr.TranslatedItem(index=i["index"], source_language="en",
                                                               text="共享译文" + str(i["index"])) for i in items])
        with patch.object(tr, "translate_batch", side_effect=translate) as provider:
            tr.execute_translation(job.payload, Mock())
            self.available.return_value = False
            origin, opposite = self.view(), mirror()
        self.assertIsNone(opposite["run_id"])
        self.assertEqual(opposite["status"], "ready")
        self.assertEqual({key.split(":")[0] for key in opposite["fields"]}, {"relation", "claim"})
        for slot, value in opposite["fields"].items():
            self.assertEqual(origin["fields"][slot], value)
        provider.assert_called_once()
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(Job)).all()), 1)
            self.assertIsNone(session.exec(select(AnalysisRun).where(AnalysisRun.film_id == fixtures.ANCESTOR_ID)).first())

    def test_dedupe_cache_privacy_original_and_content_invalidation(self):
        self.assertEqual(self.view()["status"], "missing")
        self.assertIsNone(self.job())
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(list(pool.map(lambda _: self.view(enqueue=True)["status"], range(2))), ["pending", "pending"])
        with Session(self.engine) as session:
            self.assertEqual(len(session.exec(select(Job)).all()), 1)
        job = self.job()
        calls = []

        def translate(items, locale, model):
            calls.append(items)
            return tr.TranslationReply(items=[tr.TranslatedItem(index=i["index"], source_language="en",
                                                               text="电影译文" + str(i["index"])) for i in reversed(items)])

        with patch.object(tr, "translate_batch", side_effect=translate):
            tr.execute_translation(job.payload, Mock())
            self.assertEqual(self.view()["status"], "ready")
            self.assertTrue(self.view()["fields"]["summary"]["text"].startswith("电影译文"))
            self.available.return_value = False
            self.assertEqual(self.view(enqueue=True)["status"], "ready")
            self.assertEqual(self.view("en", enqueue=True)["status"], "original")
            self.available.return_value = True
            with Session(self.engine) as session:
                run = session.exec(select(AnalysisRun)).one()
                run.result_summary = "A changed public film summary."
                session.add(run)
                session.commit()
            self.assertEqual(self.view()["status"], "missing")
            self.view(enqueue=True)
            tr.execute_translation(self.job().payload, Mock())
        self.assertEqual(len(calls), 2)
        self.assertEqual([i["text"] for i in calls[1]], ["A changed public film summary."])
        sent = json.dumps(calls)
        for private in ("PRIVATE", "private note", "subject.mkv", "example.com", "Public source", fixtures.SUBJECT_ID):
            self.assertNotIn(private, sent)
        self.assertIn("A public source identifies the influence.", sent)
        self.assertNotIn("summary.", json.dumps(job.payload))

    def test_failure_does_not_poison_cache_and_requires_explicit_retry(self):
        self.available.return_value = False
        self.assertEqual(self.view(enqueue=True)["status"], "unavailable")
        self.assertIsNone(self.job())
        self.available.return_value = True
        self.view(enqueue=True)
        job = self.job()
        with patch.object(tr, "translate_batch", return_value=tr.TranslationReply(items=[
                tr.TranslatedItem(index=0, source_language="en", text="不完整")])):
            with self.assertRaisesRegex(ValueError, "fields"):
                tr.execute_translation(job.payload, Mock())
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(AnalysisTextTranslation)).all(), [])
            run = session.get(WorkflowRun, job.workflow_run_id)
            run.status = "failed"
            session.add(run)
            session.commit()
        self.assertEqual(self.view(enqueue=True)["status"], "failed")
        self.assertEqual(self.view(enqueue=True, retry=True)["status"], "pending")

    def test_chinese_source_translates_into_english_without_replacing_the_original(self):
        original = "这部电影以颜色区分叙事。"
        with Session(self.engine) as session:
            run = session.exec(select(AnalysisRun)).one()
            run.result_summary = original
            session.add(run)
            session.commit()
        self.view("en", enqueue=True)

        def translate(items, locale, model):
            return tr.TranslationReply(items=[
                tr.TranslatedItem(index=item["index"], source_language="zh", text="Color distinguishes the narratives.")
                if item["text"] == original else
                tr.TranslatedItem(index=item["index"], source_language="en", text=item["text"])
                for item in items
            ])

        with patch.object(tr, "translate_batch", side_effect=translate):
            tr.execute_translation(self.job().payload, Mock())
        self.assertEqual(self.view("en")["fields"], {
            "summary": {"original": original, "text": "Color distinguishes the narratives."},
        })
        with Session(self.engine) as session:
            self.assertEqual(session.exec(select(AnalysisRun.result_summary)).one(), original)

    def test_regional_titles_and_year_validation(self):
        with Session(self.engine) as session:
            for locale, name in (("und", "Unknown language"), ("zh-CN", "本地片名"), ("en-US", "Regional title")):
                session.add(FilmTitle(id="title_" + locale, film_id=fixtures.SUBJECT_ID, locale=locale,
                                      title_type="localized", title=name, normalized_title=name.lower(),
                                      origin_kind="curated", origin_ref="fixture", observed_at="2026-12-02"))
            session.commit()
        self.assertEqual(self.view()["titles"][fixtures.SUBJECT_ID], "本地片名")
        self.assertEqual(self.view("en")["titles"][fixtures.SUBJECT_ID], "Regional title")
        wrong_year = tr.TranslatedItem(index=0, source_language="en", text="2003年的电影")
        with self.assertRaisesRegex(ValueError, "year"):
            tr._translated_value(wrong_year, "summary", "A film released in 2002", "zh")
        unchanged = tr.TranslatedItem(index=0, source_language="en", text="A film released in 2002")
        with self.assertRaisesRegex(ValueError, "Chinese"):
            tr._translated_value(unchanged, "summary", unchanged.text, "zh")
        self.assertIsNone(tr._translated_value(unchanged, "summary", unchanged.text, "en"))


class TranslationProviderTests(unittest.TestCase):
    def test_named_free_route_limits_and_output_contract(self):
        client = MagicMock()
        choice = Mock(finish_reason="stop")
        choice.message.refusal = None
        choice.message.content = '{"items":[{"index":0,"source_language":"zh","text":"A film."}]}'
        client.chat.completions.create.return_value.choices = [choice]
        with patch.dict("os.environ", {"OPENROUTER_API_KEY": "fixture"}), patch.object(tr, "OpenAI") as factory:
            factory.return_value.__enter__.return_value = client
            output = tr.translate_batch([{"index": 0, "kind": "summary", "text": "一部电影。"}], "en", tr.DEFAULT_MODEL)
        self.assertEqual(output.items[0].text, "A film.")
        self.assertEqual(factory.call_args.kwargs["base_url"], tr.OPENROUTER_URL)
        request = client.chat.completions.create.call_args.kwargs
        self.assertEqual(request["model"], tr.DEFAULT_MODEL)
        self.assertEqual(request["extra_body"]["provider"]["max_price"], {"prompt": 0, "completion": 0, "request": 0})
        with patch.object(tr, "get_current_model", return_value="paid/provider"):
            self.assertEqual(tr.translation_model(), tr.DEFAULT_MODEL)
        with patch.object(tr, "get_current_model", return_value="example/selected:free"):
            self.assertEqual(tr.translation_model(), "example/selected:free")
