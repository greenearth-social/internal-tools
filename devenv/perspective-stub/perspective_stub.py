"""Local stand-in for the services that score posts (issues api#268, ingex#579).

It answers two: Google's Perspective API, and Dignity in Difference (DiD), which
takes over from it when Perspective shuts down at the end of 2026.

`your-feed` runs the `perspective` ranker, which calls Google's Perspective
API and hard-fails without a key. That made the flagship feed impossible to
run locally: `devctl feed your-feed` returned a 500. This stub answers the
one endpoint that ranker uses, so the feed runs end to end with no external
key and no network.

The api and ingest are pointed at it by `GE_PERSPECTIVE_HOST` and `GE_DID_HOST`.

Scores are deterministic, derived from a hash of the comment text, and are
*not* meaningful content analysis: a post's "toxicity" here is a stable
pseudo-random number, not a judgement. That is enough to exercise ranking,
weighting, and slate cutoffs. The two services score the same post differently,
as the real ones do. `devctl up --live did` (or `--live perspective`) scores
against the real API instead, and needs a real key.

Stdlib only; runs on a stock python image.
"""

import hashlib
import json
import struct
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

ANALYZE_PATH = "/v1alpha1/comments:analyze"
DID_SCORE_PATH = "/api/v1/score"

DID_DEFAULT_MODEL = "keepmesane-v1"
DID_ATTRIBUTES = (
    "toxicity",
    "identity_attack",
    "insult",
    "threat",
    "affinity_experimental",
    "compassion_experimental",
    "curiosity_experimental",
    "personal_story_experimental",
    "reasoning_experimental",
    "respect_experimental",
    "alienation_experimental",
    "fearmongering_experimental",
    "generalization_experimental",
    "moral_outrage_experimental",
    "scapegoating_experimental",
)
# What the research plan allows; the real service answers 413 above it.
DID_MAX_BATCH = 256


def attribute_score(text: str, attribute: str) -> float:
    """Deterministic pseudo-score in [0, 1] for (text, attribute).

    Keyed on both so one post gets a different value per attribute, and the
    same post scores identically across runs — a feed's order shouldn't
    change just because it was regenerated.
    """
    digest = hashlib.sha256(f"{attribute}\x00{text}".encode()).digest()
    (value,) = struct.unpack("<I", digest[:4])
    return value / 0xFFFFFFFF


def did_score(body: dict) -> tuple[int, dict]:
    """The (status, response) DiD gives a score request, as far as our clients
    use it: `texts`, `attributes` and `model`."""
    texts = body.get("texts")
    if not isinstance(texts, list) or not all(isinstance(text, str) for text in texts):
        return 422, {"detail": "texts must be a list of strings", "code": 422}
    if len(texts) > DID_MAX_BATCH:
        return 413, {"detail": f"at most {DID_MAX_BATCH} texts per request", "code": 413}
    attributes = body.get("attributes") or DID_ATTRIBUTES
    unknown = sorted(set(attributes) - set(DID_ATTRIBUTES))
    if unknown:
        return 400, {"detail": f"unknown attributes: {', '.join(unknown)}", "code": 400}
    return 200, {
        "scores": [{name: attribute_score(text, name) for name in attributes} for text in texts],
        "model": body.get("model") or DID_DEFAULT_MODEL,
    }


class Handler(BaseHTTPRequestHandler):
    # The api scores every candidate in a feed concurrently — a burst of ~100
    # requests — against a 1s per-request timeout. Two stdlib defaults make
    # that burst time out even though each response takes milliseconds:
    # HTTP/1.0 gives no keep-alive, so every score opens its own connection,
    # and the listen backlog below is only 5, so the rest queue past the
    # timeout. HTTP/1.1 is safe here because every response sends an accurate
    # Content-Length.
    protocol_version = "HTTP/1.1"

    def _send(self, status: int, body: dict) -> None:
        payload = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self) -> None:
        if urlparse(self.path).path == "/health":
            self._send(200, {"status": "ok", "stub": True})
        else:
            self._send(404, {"detail": "Not Found"})

    def do_POST(self) -> None:
        # Read before anything is answered: leaving a body unread on a
        # keep-alive connection makes the next request on it unparseable.
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        # Perspective takes the key as a query parameter, so the path carries
        # a query string; compare only the path portion.
        path = urlparse(self.path).path
        if path == ANALYZE_PATH:
            self._analyze(raw)
        elif path == DID_SCORE_PATH:
            self._did_score(raw)
        else:
            self._send(404, {"detail": f"Unknown endpoint {self.path}"})

    def _did_score(self, raw: bytes) -> None:
        # Any key will do, but a client that sends none would fail for real.
        if not self.headers.get("Authorization", "").startswith("Bearer "):
            self._send(401, {"detail": "missing API key", "code": 401})
            return
        try:
            body = json.loads(raw)
        except ValueError as e:
            self._send(422, {"detail": f"Bad request: {e}", "code": 422})
            return
        self._send(*did_score(body))

    def _analyze(self, raw: bytes) -> None:
        try:
            body = json.loads(raw)
            text = body["comment"]["text"]
            requested = body["requestedAttributes"]
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as e:
            self._send(400, {"error": {"message": f"Bad request: {e}"}})
            return

        self._send(
            200,
            {
                "attributeScores": {
                    name: {
                        "summaryScore": {
                            "value": attribute_score(text, name),
                            "type": "PROBABILITY",
                        }
                    }
                    for name in requested
                },
                "languages": ["en"],
                "detectedLanguages": ["en"],
            },
        )

    # Parameter is named `format` to match BaseHTTPRequestHandler's signature.
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Docker's healthcheck polls /health forever; logging every probe
        # buries the requests someone is actually trying to read.
        if self.path.startswith("/health"):
            return
        print(f"perspective-stub: {format % args}")


class Server(ThreadingHTTPServer):
    # See Handler.protocol_version: a feed scores its whole candidate set at
    # once, so the default backlog of 5 drops the rest of the burst.
    request_queue_size = 128
    daemon_threads = True


if __name__ == "__main__":
    server = Server(("0.0.0.0", 8000), Handler)
    print("perspective-stub listening on :8000")
    server.serve_forever()
