"""Test helpers shared by the fixture tests."""

import datetime as dt
import json

import fixture_set as fs


def _posts(count, start=dt.datetime(2026, 7, 22, 10, 0, tzinfo=dt.UTC)):
    out = []
    for i in range(count):
        created = start + dt.timedelta(seconds=i)
        uri = f"at://did:plc:author0000000000000000/app.bsky.feed.post/3post{i:08d}"
        out.append(
            {
                "at_uri": uri,
                "did": "did:plc:author0000000000000000",
                "created_at": created,
                "raw_post": fs.build_raw_post(
                    uri, "did:plc:author0000000000000000", "x", created, None
                ),
                "inferences": json.dumps({"text_embeddings": {fs.EMBED_MODEL: "abc"}}),
            }
        )
    return out
