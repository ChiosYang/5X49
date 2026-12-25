import assert from "node:assert/strict";
import test from "node:test";
import { API } from "./api.ts";

test("API.mediaUrl does not double-encode pre-encoded /media/_roots/ backend URLs", () => {
  const backendUrl =
    "/media/_roots/67f049743ef3707f138cd3aa/%E6%AD%BB%E8%80%85%E7%94%B0%E5%9B%AD%E7%A5%AD%20%281974%29/%E6%AD%BB%E8%80%85%E7%94%B0%E5%9B%AD%E7%A5%AD%20%281974%29%201080p%20DTS-poster.jpg";
  const result = API.mediaUrl(backendUrl);

  assert.equal(
    result,
    "/api/media/_roots/67f049743ef3707f138cd3aa/%E6%AD%BB%E8%80%85%E7%94%B0%E5%9B%AD%E7%A5%AD%20(1974)/%E6%AD%BB%E8%80%85%E7%94%B0%E5%9B%AD%E7%A5%AD%20(1974)%201080p%20DTS-poster.jpg",
  );
  assert.doesNotMatch(result, /%25[0-9A-Fa-f]{2}/);
  assert.equal(
    decodeURIComponent(result),
    "/api/media/_roots/67f049743ef3707f138cd3aa/死者田园祭 (1974)/死者田园祭 (1974) 1080p DTS-poster.jpg",
  );
});

test("API.mediaUrl preserves literal escapes and prevents dot-segment traversal under /media/_roots/", () => {
  assert.equal(
    API.mediaUrl("/media/_roots/abc123/100%25%20Pure%20%231%3F/a%2520b%2Fc.jpg"),
    "/api/media/_roots/abc123/100%25%20Pure%20%231%3F/a%2520b%2Fc.jpg",
  );
  assert.equal(
    API.mediaUrl("/media/_roots/abc123/100% Pure/poster.jpg"),
    "/api/media/_roots/abc123/100%25%20Pure/poster.jpg",
  );
  const dotTraversal = API.mediaUrl("/media/_roots/abc123/%2e%2e/settings");
  assert.equal(dotTraversal, "/api/media/_roots/abc123/%252e%252e/settings");
  assert.equal(new URL(dotTraversal, "https://example.org").pathname, dotTraversal);
});

test("API.mediaUrl encodes raw legacy /media/ filenames literally without decoding percent sequences", () => {
  assert.equal(
    API.mediaUrl("/media/死者田园祭 (1974)/poster.jpg"),
    "/api/media/%E6%AD%BB%E8%80%85%E7%94%B0%E5%9B%AD%E7%A5%AD%20(1974)/poster.jpg",
  );
  assert.equal(
    API.mediaUrl("/media/A%20B.jpg"),
    "/api/media/A%2520B.jpg",
  );
  assert.equal(
    API.mediaUrl("/media/100%25.jpg"),
    "/api/media/100%2525.jpg",
  );
  assert.equal(
    API.mediaUrl("/media/A%2FB.jpg"),
    "/api/media/A%252FB.jpg",
  );
  const legacyDot = API.mediaUrl("/media/%2e%2e/settings");
  assert.equal(legacyDot, "/api/media/%252e%252e/settings");
  assert.equal(new URL(legacyDot, "https://example.org").pathname, legacyDot);
  assert.equal(
    API.mediaUrl("artwork-cache/poster-76886f50a8f5fd56307ebf73.jpg"),
    "/api/artwork-cache/poster-76886f50a8f5fd56307ebf73.jpg",
  );
});
