---
alert_id: did-scoring-failing
severity: warning
---

## DiD Scoring Failing

**Trigger:** On prod, for 5 minutes, either:

- more than 10% of posts sent for scoring over the last 30 minutes got no scores from Dignity in Difference (DiD), or
- megastream has switched DiD scoring off because the posts index does not map the score fields (`did.index_gate.ready_gauge` is 0).

**Meaning:** DiD's scores feed the `perspective` ranker. Ingest does not stop: posts are indexed without scores. In feeds that mix rankers, an unscored post gets the median score. For a user whose settings are 100% constructive, it is dropped. Feeds stay up, so this is not an emergency, but the unscored posts need a backfill afterwards.

**Investigate:**

1. Look for `DiD scoring failed` in the `megastream-ingest-prod` logs. The message includes DiD's response.
2. In Metrics Explorer, check which `custom.googleapis.com/ingex/did.*` metric is rising (namespace `prod`):

| Metric | Meaning |
|---|---|
| `did.circuit.open_gauge` at 1, `did.score.unavailable_count` | DiD stopped answering. Calls are paused and retried every 30 seconds. |
| `did.score.failed_count` | DiD answered with errors, or requests timed out. |
| `did.score.rate_limited_count` | The account's shared limit of 200 texts/s was exceeded. A backfill or load test may be using it. |
| `did.score.skipped_count`, `did.rate_limit.wait_ms` | Ingest hit its own share of the limit (150 texts/s), usually while catching up on a backlog. |
| `did.index_gate.ready_gauge` at 0 | The current posts index is missing the score fields. |

**Recover:**

- **DiD is down or slow:** nothing to restart. Scoring resumes by itself. If it lasts, contact DiD.
- **401 or 403 responses:** the key was rejected. Check the `did-api-key-prod` secret, then redeploy megastream.
- **Rate limited:** stop whatever else is using the key.
- **Index not mapped:** follow "Adding the fields to existing indices" in the [megastream README](https://github.com/greenearth-social/ingex/blob/main/ingest/cmd/megastream_ingest/README.md). Scoring starts again within a minute or so.

**Then fill the gap.** Run `backfill_did` from `ingex/ingest` over the time the posts were indexed. It needs `GE_ELASTICSEARCH_URL`, `GE_ELASTICSEARCH_API_KEY` and `GE_DID_API_KEY`. The first run is a trial that writes nothing:

```bash
go run ./cmd/backfill_did --since <start> --until <end> --dry-run --max-posts 100
go run ./cmd/backfill_did --since <start> --until <end>
```

Run `backfill_quality_index` afterwards, because the quality index keeps its own copy of the scores.

The alert looks back 30 minutes, so it can stay open for a while after scoring recovers.
