import assert from "node:assert/strict";
import test from "node:test";
import {graphQuery,positions,sourceFallback} from "./global-graph.ts";
test("reviewed genealogy without active provenance never claims metadata provenance",()=>{
  assert.equal(sourceFallback("reviewed"),"noActiveSource");
  assert.equal(sourceFallback("fact"),"structured");
});
test("graph links preserve mode, filter and depth as separate encoded parameters",()=>{
  const params=new URLSearchParams(graphQuery("facts","HAS_GENRE",{seed_id:"film_a",hops:"2"}));
  assert.deepEqual(Object.fromEntries(params),{seed_id:"film_a",hops:"2",source_mode:"facts",relation:"HAS_GENRE"});
  assert.equal(new URLSearchParams(graphQuery("preview","",{})).has("relation"),false);
});
test("refocusing a projected node moves it to the center",()=>{
  const nodes=["film","person","concept"].map(id=>({id}));
  assert.deepEqual(positions(nodes,"person").get("person"),{x:330,y:200});
  assert.notDeepEqual(positions(nodes,"person").get("film"),{x:330,y:200});
});
