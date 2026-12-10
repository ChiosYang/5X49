import os
import time
import unittest
from unittest.mock import patch

from sqlalchemy import event
from sqlmodel import Session, create_engine
from app.canonical_models import (ExploreFilmReadModel as Film, GraphEdgeReadModel as Edge,
    GraphNodeReadModel as Node, HiddenGenealogyRelation, LocalProfile, ProjectionState)
from app.services import graph_query, global_graph
from app.services.projections import PROJECTION_VERSIONS


def ident(kind, i):
    return f"{kind}_{i:032x}"


def fixture(count):
    engine = create_engine("sqlite://")
    for model in (ProjectionState, Film, Node, Edge, HiddenGenealogyRelation, LocalProfile):
        model.__table__.create(engine)
    with Session(engine) as s:
        for n in ("graph_nodes", "graph_edges", "explore_films"):
            s.add(ProjectionState(name=n, projection_version=PROJECTION_VERSIONS[n]))
        attrs = dict(source_hash="0"*64, projection_version="fixture")
        for i in range(count):
            f = ident("film", i)
            s.add(Node(entity_id=f, entity_type="film", display_label=f"Film {i}", owned=True, **attrs))
            s.add(Film(film_id=f, sort_title=f"Film {i}", watched=i==1, **attrs))
        for kind,i in (("concept",0),("person",0),("person",1)):
            s.add(Node(entity_id=ident(kind,i), entity_type=kind, display_label=kind, **attrs))
        def edge(i, j, kind, relation, tier="fact", status="accepted", method="user"):
            a,b=ident("film",i),ident(kind,j)
            eid=f"{i:05}-{kind}-{j}"
            payload=dict(source_scope="factual" if tier=="fact" else "inferred", review_status=status,
                         source_kinds=["nfo"] if tier=="fact" else ["analysis_run"], review_method=method,
                         assertion_id=eid, evidence_count=1)
            s.add(Edge(edge_id=eid, subject_entity_id=a, object_entity_id=b,
                       edge_kind="credit" if kind=="person" else "assertion", relation=relation,
                       priority=10, payload=payload, **attrs))
        for i in range(count-3):
            edge(i,0,"concept","HAS_GENRE")
        for i in (0,1):
            edge(i,0,"person","DIRECTED_BY")
        edge(count-2,1,"person","DIRECTED_BY")
        edge(0,2,"film","REMAKE_OF","reviewed")
        edge(0,3,"film","INFLUENCED_BY","proposal","proposed","none")
        edge(0,4,"film","REMAKE_OF","proposal","rejected")
        edge(0,5,"film","REMAKE_OF","reviewed","accepted","import_policy")
        edge(0,6,"film","REMAKE_OF","reviewed")
        s.add(LocalProfile(id="local",profile_key="local",display_name="Local"))
        s.add(HiddenGenealogyRelation(profile_id="local",film_id=ident("film",6),assertion_id="00000-film-6"))
        s.commit()
    return engine


class GlobalGraphTests(unittest.TestCase):
    def setUp(self):
        self.engine=fixture(16)
        self.addCleanup(self.engine.dispose)
        self.enterContext(patch.object(graph_query,"engine",self.engine))
        self.enterContext(patch.dict(os.environ,{"OPENROUTER_API_KEY":"offline-fixture"}))
        self.query=graph_query.graph_query_service

    def test_visibility_before_traversal_and_no_key(self):
        def endpoint_ids(mode):
            return {n["id"] for n in self.query.explore(ident("film",0),mode,[],1,64,96)["nodes"]}
        self.assertIn(ident("film",2),endpoint_ids("reviewed"))
        self.assertNotIn(ident("film",3),endpoint_ids("reviewed"))
        self.assertIn(ident("film",3),endpoint_ids("preview"))
        for i in (4,5,6):
            self.assertNotIn(ident("film",i),endpoint_ids("preview"))
            self.assertEqual([],self.query.paths(ident("film",i),ident("film",0),"preview",[],1,5)["paths"])
        with patch.dict(os.environ,{"OPENROUTER_API_KEY":""}):
            response=self.query.explore(ident("film",0),"preview",[],1,64,96)
            self.assertEqual("facts",response["source_mode"])
            self.assertTrue(all(e["tier"]=="fact" for e in response["edges"]))

    def test_reasons_limits_and_seed_types(self):
        a,b=ident("film",0),ident("film",1)
        for kind in ("concept","person"):
            self.assertEqual(2,len(self.query.explore(ident(kind,0),"facts",[],1,2,1)["nodes"]))
        self.assertIsNone(self.query.explore(ident("film",999),"facts",[],1,2,1))
        self.assertEqual("no_path",self.query.paths(a,b,"facts",[],1,3)["reason"])
        self.assertEqual("insufficient_graph_data",self.query.paths(a,ident("film",15),"facts",[],3,3)["reason"])
        with patch.object(global_graph,"STATE_LIMIT",1):
            self.assertEqual("truncated",self.query.paths(a,b,"facts",[],3,3)["reason"])
        result=self.query.explore(a,"facts",["HAS_GENRE"],2,3,2)
        self.assertTrue(result["truncated"])
        self.assertLessEqual(len(result["edges"]),2)
        self.assertEqual({e["relation"] for e in result["edges"]},{"HAS_GENRE"})

    def test_deterministic_simple_paths_and_hub_cost(self):
        args=(ident("film",0),ident("film",1),"facts",[],3,5)
        r=self.query.paths(*args)
        self.assertEqual(r,self.query.paths(*args))
        first,second=r["paths"][:2]
        self.assertEqual(first["nodes"][1]["entity_type"],"person")
        self.assertGreater(second["steps"][1]["factors"]["hub"],first["steps"][1]["factors"]["hub"])
        self.assertFalse(first["steps"][1]["forward"])
        self.assertEqual(-5,first["steps"][1]["factors"]["watched"])
        for p in r["paths"]:
            self.assertEqual(p["cost"],sum(s["cost"] for s in p["steps"]))
            self.assertEqual(len(p["nodes"]),len({n["id"] for n in p["nodes"]}))

    def test_scaled_hub_and_sql_budget(self):
        for count in (200,1000):
            engine=fixture(count)
            try:
                calls=[]
                event.listen(engine,"before_cursor_execute",lambda *a: calls.append(1))
                with patch.object(graph_query,"engine",engine):
                    start=time.perf_counter()
                    p=self.query.paths(ident("film",0),ident("film",1),"facts",[],3,3)
                    g=self.query.explore(ident("concept",0),"facts",[],2,32,48)
                    elapsed=time.perf_counter()-start
                    self.assertTrue(p["paths"]); self.assertTrue(g["truncated"])
                    self.assertTrue(p["paths"][1]["steps"][1]["factors"]["degree_capped"])
                    self.assertLess(len(calls),250); self.assertLess(elapsed,3)
                    for result in (g,p):
                        self.assertLessEqual(result["stats"]["expanded_nodes"],global_graph.EXPANSIONS)
                        self.assertLessEqual(result["stats"]["edge_rows_read"],global_graph.EXPANSIONS*50)
                    print(f"global graph {count} films: {len(calls)} SQL, {elapsed:.3f}s, "
                          f"expansions {p['stats']['expanded_nodes']} path / {g['stats']['expanded_nodes']} explore")
                    with patch.object(global_graph,"VM_TICKS",1):
                        restricted=self.query.explore(ident("concept",0),"facts",["FEATURES_ACTOR"],2,32,48)
                        if count==1000:
                            self.assertTrue(restricted["truncated"])
                    self.assertIsNotNone(self.query.explore(ident("film",1),"facts",[],1,32,48))
            finally:
                engine.dispose()

    def test_two_factual_hops_can_outrank_a_direct_unreviewed_suggestion(self):
        a,b=ident("film",0),ident("film",1)
        with Session(self.engine) as s:
            s.add(Edge(edge_id="direct-proposal",subject_entity_id=a,object_entity_id=b,
                edge_kind="assertion",relation="REMAKE_OF",priority=20,source_hash="0"*64,
                projection_version="fixture",payload={"source_scope":"inferred","review_status":"proposed",
                "assertion_id":"direct","source_kinds":["analysis_run"]}))
            s.commit()
        paths=self.query.paths(a,b,"preview",[],2,5)["paths"]
        self.assertEqual(len(paths[0]["steps"]),2)
        direct=next(p for p in paths if len(p["steps"])==1)
        self.assertGreater(direct["cost"],paths[0]["cost"])


class CanonicalGraphTests(unittest.TestCase):
    def test_reviewed_and_proposal_survive_offline_rebuild_with_evidence(self):
        import test_graph_query as base
        from app.services.projections import projection_coordinator
        fixture = base.GraphQueryTests()
        fixture.setUp()
        self.addCleanup(fixture.tearDown)
        with Session(fixture.engine) as session:
            theme=fixture._add_concept(session,kind="theme",name="Trust")
            fixture._add_assertion(session,theme,predicate="HAS_THEME",status="proposed",scope="inferred",
                                   origin_kind="analysis_run",with_evidence=True)
            session.commit()
        with patch.dict(os.environ,{"OPENROUTER_API_KEY":"fixture"}), patch(
                "socket.create_connection",side_effect=AssertionError("Offline rebuild")):
            def read(mode):
                return graph_query.graph_query_service.explore(fixture.film_id,mode,["HAS_THEME"],1,8,8)
            self.assertFalse(read("reviewed")["edges"])
            before=read("preview")
            self.assertEqual(1,before["edges"][0]["evidence_summary"]["stances"]["supports"])
            self.assertNotIn("origin_ref",str(before))
            with Session(fixture.engine) as s:
                self.assertEqual("passed",projection_coordinator.rebuild_all(s)["status"])
                s.commit()
                self.assertEqual("passed",projection_coordinator.verify_session(s)["status"])
            self.assertEqual(before,read("preview"))
