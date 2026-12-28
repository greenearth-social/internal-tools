import http.client
import json
import threading

import perspective_stub as stub
import pytest

ATTRIBUTES = ["TOXICITY", "REASONING_EXPERIMENTAL", "INSULT"]


class TestAttributeScore:
    def test_score_is_in_the_probability_range(self):
        # The api reads these as Perspective summaryScore values, which are
        # probabilities; anything outside [0, 1] would skew the weighted sum.
        for attribute in ATTRIBUTES:
            score = stub.attribute_score("some post text", attribute)
            assert 0.0 <= score <= 1.0

    def test_same_text_and_attribute_score_identically(self):
        # A feed's order shouldn't change just because it was regenerated.
        first = stub.attribute_score("hello world", "TOXICITY")
        second = stub.attribute_score("hello world", "TOXICITY")
        assert first == second

    def test_different_attributes_of_one_post_differ(self):
        # Keyed on both text and attribute, so a post isn't uniformly "bad".
        scores = {a: stub.attribute_score("hello world", a) for a in ATTRIBUTES}
        assert len(set(scores.values())) == len(ATTRIBUTES)

    def test_different_texts_differ(self):
        assert stub.attribute_score("alpha", "TOXICITY") != stub.attribute_score("beta", "TOXICITY")

    def test_empty_text_is_handled(self):
        assert 0.0 <= stub.attribute_score("", "TOXICITY") <= 1.0

    def test_unicode_text_is_handled(self):
        # Real fixture content is full of non-ASCII; hashing must not raise.
        assert 0.0 <= stub.attribute_score("ぺぐふわ 😌💕", "TOXICITY") <= 1.0


class TestRequestLogging:
    """Docker polls /health forever; those probes must not bury real traffic."""

    @staticmethod
    def _log(path: str, capsys) -> str:
        handler = stub.Handler.__new__(stub.Handler)
        handler.path = path
        stub.Handler.log_message(handler, '"%s" %s -', "GET " + path, "200")
        return capsys.readouterr().out

    def test_health_probes_are_not_logged(self, capsys):
        assert self._log("/health", capsys) == ""

    def test_real_requests_are_still_logged(self, capsys):
        out = self._log("/some/endpoint", capsys)
        assert "perspective-stub" in out
        assert "/some/endpoint" in out


class TestDidScore:
    def test_scores_every_text_in_order(self):
        status, response = stub.did_score({"texts": ["a", "b"], "model": "keepmesane-v1"})
        assert status == 200
        assert response["model"] == "keepmesane-v1"
        assert [row["toxicity"] for row in response["scores"]] == [
            stub.attribute_score("a", "toxicity"),
            stub.attribute_score("b", "toxicity"),
        ]
        assert set(response["scores"][0]) == set(stub.DID_ATTRIBUTES)

    def test_returns_only_the_attributes_asked_for(self):
        _, response = stub.did_score({"texts": ["a"], "attributes": ["insult"]})
        assert set(response["scores"][0]) == {"insult"}

    def test_differs_from_perspective(self):
        # So it is visible which service a stored score came from.
        assert stub.attribute_score("a", "toxicity") != stub.attribute_score("a", "TOXICITY")

    @pytest.mark.parametrize(
        ("body", "status"),
        [
            ({}, 422),
            ({"texts": "a"}, 422),
            ({"texts": ["a"], "attributes": ["profanity"]}, 400),
            ({"texts": ["a"] * (stub.DID_MAX_BATCH + 1)}, 413),
        ],
    )
    def test_refuses_what_the_service_refuses(self, body, status):
        assert stub.did_score(body)[0] == status


@pytest.fixture
def connection():
    server = stub.Server(("127.0.0.1", 0), stub.Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    client = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    yield client
    client.close()
    server.shutdown()
    server.server_close()


def test_both_services_answer_on_one_connection(connection):
    """Including after refusals, which must not leave a body unread."""

    def post(path, body, **headers):
        connection.request("POST", path, json.dumps(body), headers)
        response = connection.getresponse()
        return response.status, json.loads(response.read())

    did = {"texts": ["hello"]}
    assert post(stub.DID_SCORE_PATH, did)[0] == 401
    assert post("/nowhere", did)[0] == 404
    status, response = post(stub.DID_SCORE_PATH, did, Authorization="Bearer key")
    assert status == 200 and len(response["scores"]) == 1
    status, response = post(
        f"{stub.ANALYZE_PATH}?key=k",
        {"comment": {"text": "hello"}, "requestedAttributes": {"TOXICITY": {}}},
    )
    assert status == 200 and "TOXICITY" in response["attributeScores"]
