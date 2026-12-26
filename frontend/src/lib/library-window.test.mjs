import test from "node:test";
import assert from "node:assert/strict";
import { filmWindow, indexLabel } from "./library-window.ts";

test("a jump in a large grid mounts only complete rows near the viewport", () => {
  for (const columns of [1, 2, 3, 4]) {
    const total = 10001, pitch = 283, height = 920;
    const extent = Math.ceil(total / columns) * pitch;
    for (let y = -380; y < extent - height; y += 1741) {
      const {start,end,before,after,minHeight} = filmWindow(total,40,columns,pitch,y,height,48);
      assert.equal(minHeight, extent - 48);
      assert.equal(start % columns, 0);
      assert.ok(end === total || end % columns === 0);
      assert.ok(end - start <= 160);
      assert.ok(before <= Math.max(0, y));
      assert.ok(extent - after >= y + height);
      assert.equal(before + Math.ceil((end-start)/columns)*pitch + after, extent);
    }
  }
});

test("a three-column final row and a shrinking filtered set remain reachable", () => {
  assert.equal(filmWindow(41,40,3,300,3200,900,48).end,41);
  assert.deepEqual(filmWindow(3,40,4,300,8000,900,48),{start:0,end:3,before:0,after:0,minHeight:252});
});

test("a narrow grid gets enough lead time in both directions, with a bounded window on jumps", () => {
  const at = row => filmWindow(500, 40, 1, 300, row * 300, 840, 48);
  assert.equal(at(0).end, 40);
  assert.equal(at(26).end, 80);
  assert.equal(at(51).start, 0);
  assert.equal(at(54).start, 40);
  assert.deepEqual([at(493).start, at(493).end], [480, 500]);
});

test("index follows the backend's duration fallback, title and primary addition month", () => {
  const film = {title:"  电影",runtime_minutes:123,primary_item:{added_at:"2025-11-02",video:{duration_seconds:5460}}};
  assert.equal(indexLabel(film,"title"),"电");
  assert.equal(indexLabel({...film,title:"ａｂ"},"title"),"A");
  assert.equal(indexLabel(film,"added"),"2025-11");
  assert.equal(indexLabel(film,"duration"),"91′");
  film.primary_item.video.duration_seconds = 0;
  assert.equal(indexLabel(film,"duration"),"123′");
  assert.equal(indexLabel({...film,runtime_minutes:null},"duration"),"—");
});
