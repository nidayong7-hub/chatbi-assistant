import assert from "node:assert/strict";
import { createRequire } from "node:module";
import path from "node:path";
import { it } from "node:test";
import { createElement as h } from "react";
import { renderToStaticMarkup as render } from "react-dom/server";

process.env.NEXT_PUBLIC_USE_MOCK = "false";
const require = createRequire(import.meta.url);
const dist = process.env.TEST_DIST_DIR;
const { describeEmbeddingReason, summarizeSyncOutcome } = require(
  path.join(dist, "embedding-sync.js")
);
const { SyncOutcomeBanner } = require(
  path.join(dist, "../components/semantic/sync-feedback-banner.js")
);
const { EmbeddingsIndexPanel } = require(
  path.join(dist, "../components/semantic/embeddings-panel.js")
);

it("treats HTTP 200 with zero updates as skipped_only and explains restricted metadata", () => {
  const outcome = summarizeSyncOutcome(
    {
      mode: "incremental",
      status: "ready",
      total_candidates: 10,
      embedded_count: 0,
      skipped_unchanged: 4,
      skipped_no_egress: 0,
      skipped_ineligible: 6,
      invalidated_count: 0,
      failed_count: 0,
      error_code: null,
      skip_reason_counts: { restricted_metadata: 6 },
    },
    {
      status: "invalidated",
      error_code: "RESTRICTED_METADATA",
      error_message: "RAW_SECRET_COL=12345",
    }
  );
  assert.equal(outcome.kind, "skipped_only");
  assert.equal(outcome.embeddedCount, 0);
  assert.equal(outcome.skippedTotal, 10);
  assert.equal(outcome.hasRestrictedSkip, true);
  assert.match(outcome.message, /未更新条目（全部跳过）/);
  assert.match(outcome.message, /更新 0，跳过 10/);
  assert.match(outcome.detailHint ?? "", /受限元数据跳过 6 条/);
  assert.match(outcome.targetHint ?? "", /当前条目仍已失效/);
  assert.doesNotMatch(JSON.stringify(outcome), /RAW_SECRET_COL|12345/);
});

it("stays compatible when backend omits skip_reason_counts", () => {
  const outcome = summarizeSyncOutcome(
    {
      mode: "incremental",
      status: "ready",
      total_candidates: 5,
      embedded_count: 0,
      skipped_unchanged: 2,
      skipped_no_egress: 1,
      skipped_ineligible: 2,
      failed_count: 0,
    },
    {
      status: "invalidated",
      error_code: "RESTRICTED_METADATA",
    }
  );
  assert.equal(outcome.kind, "skipped_only");
  assert.match(outcome.detailHint ?? "", /2 条因受限元数据/);
  assert.match(outcome.targetHint ?? "", /元数据含受限/);
});

it("distinguishes failed, partial_failed, and updated outcomes even on HTTP 200", () => {
  const failed = summarizeSyncOutcome({
    mode: "incremental",
    status: "failed",
    embedded_count: 0,
    skipped_unchanged: 1,
    failed_count: 2,
    error_code: "EMBEDDING_TIMEOUT",
    error_reason: "sensitive stack trace SELECT * FROM secret_tbl",
  });
  assert.equal(failed.kind, "failed");
  assert.match(failed.message, /增量同步失败/);
  assert.match(failed.detailHint ?? "", /请求超时/);
  assert.doesNotMatch(JSON.stringify(failed), /secret_tbl|stack trace/);

  const partial = summarizeSyncOutcome({
    mode: "incremental",
    status: "partial",
    embedded_count: 3,
    skipped_unchanged: 1,
    failed_count: 1,
    error_code: "EMBEDDING_HTTP_ERROR",
  });
  assert.equal(partial.kind, "partial_failed");
  assert.match(partial.message, /增量同步部分失败/);
  assert.match(partial.message, /更新 3/);
  assert.match(partial.message, /失败 1/);

  const updated = summarizeSyncOutcome({
    mode: "incremental",
    status: "ready",
    embedded_count: 2,
    skipped_unchanged: 3,
    failed_count: 0,
    error_code: null,
  });
  assert.equal(updated.kind, "updated");
  assert.match(updated.message, /增量同步成功：更新 2，跳过 3/);
});

it("never leaks raw exception text or unknown error codes", () => {
  const info = describeEmbeddingReason("WEIRD_TOKEN_LEAK=abc", "failed");
  assert.equal(info.category, "failure");
  assert.doesNotMatch(info.message, /WEIRD_TOKEN_LEAK|abc/);

  const restricted = describeEmbeddingReason("RESTRICTED_METADATA", "invalidated");
  assert.equal(restricted.category, "restricted");
  assert.equal(restricted.shortLabel, "受限元数据跳过");
});

it("renders SyncOutcomeBanner with distinct text and enforces canManage on EmbeddingsIndexPanel", () => {
  const skipped = summarizeSyncOutcome({
    mode: "incremental",
    status: "ready",
    embedded_count: 0,
    skipped_ineligible: 2,
    skip_reason_counts: { restricted_metadata: 2 },
  });
  const html = render(h(SyncOutcomeBanner, { outcome: skipped }));
  assert.match(html, /未更新条目（全部跳过）/);
  assert.match(html, /受限元数据跳过 2 条/);

  const denied = render(
    h(EmbeddingsIndexPanel, {
      domains: [{ id: "d1", code: "sales", name: "销售域" }],
      activeDomainCode: "sales",
      canViewDevTrace: false,
      canManage: false,
      toast: () => {},
    })
  );
  assert.match(denied, /无向量索引管理权限/);
  assert.match(denied, /governance:manage/);
  assert.doesNotMatch(denied, /增量同步<\/button>/);
});
