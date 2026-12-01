"""Tests for the Enamine v2 API wrapper (auth, batching, delayed results, 429 retries)."""
import json
from unittest.mock import patch

import requests

from pycule.core import EnamineWrapper


class FakeResponse:
    """Minimal stand-in for requests.models.Response used across these tests."""

    def __init__(self, status_code, json_data=None, cookies=None, headers=None, text=""):
        self.status_code = status_code
        self._json_data = json_data if json_data is not None else {}
        self.cookies = cookies or {}
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._json_data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError("{} error".format(self.status_code))


def _sign_in_response(token="token-1", refresh_token="refresh-1"):
    return FakeResponse(
        200,
        json_data={"refreshToken": refresh_token},
        cookies={"ENAMINESTOREAUTH": token},
    )


def _make_wrapper(batch_size=2000):
    return EnamineWrapper(email="user@example.com", password="secret", batch_size=batch_size)


@patch("pycule.core.requests.request")
@patch("pycule.core.requests.post")
def test_compoundidsearch_batches_and_merges_results(mock_post, mock_request):
    wrapper = _make_wrapper(batch_size=2)
    mock_post.return_value = _sign_in_response()

    def fake_request(method, url, **kwargs):
        compounds = kwargs["json"]["compounds"]
        codes = [compounds] if isinstance(compounds, str) else compounds
        return FakeResponse(
            200,
            json_data={"results": [{"product": {"code": code}} for code in codes]},
        )

    mock_request.side_effect = fake_request

    result = wrapper.compoundidsearch(["EN300-1", "EN300-2", "EN300-3"])

    # batch_size=2 with 3 items -> 2 chunks -> 2 POST calls, merged into one result list.
    assert mock_request.call_count == 2
    assert mock_post.call_count == 1  # single lazy sign-in, reused across both chunks
    codes = [item["product"]["code"] for item in result["response"]["results"]]
    assert codes == ["EN300-1", "EN300-2", "EN300-3"]


@patch("pycule.core.requests.request")
@patch("pycule.core.requests.post")
def test_expired_token_triggers_refresh_and_retry(mock_post, mock_request):
    wrapper = _make_wrapper()
    mock_post.side_effect = [
        _sign_in_response(token="token-1", refresh_token="refresh-1"),
        _sign_in_response(token="token-2", refresh_token="refresh-2"),
    ]
    mock_request.side_effect = [
        FakeResponse(401, text="expired"),
        FakeResponse(200, json_data={"results": [{"product": {"code": "EN300-1"}}]}),
    ]

    result = wrapper.compoundidsearch("EN300-1")

    assert mock_post.call_count == 2  # sign-in, then refresh after the 401
    assert wrapper._auth_token == "token-2"
    assert result["response"]["results"][0]["product"]["code"] == "EN300-1"


@patch("pycule.core.time.sleep", return_value=None)
@patch("pycule.core.requests.request")
@patch("pycule.core.requests.post")
def test_rate_limit_429_is_retried_with_backoff(mock_post, mock_request, mock_sleep):
    wrapper = _make_wrapper()
    mock_post.return_value = _sign_in_response()
    mock_request.side_effect = [
        FakeResponse(429, headers={"Retry-After": "0"}),
        FakeResponse(429),
        FakeResponse(200, json_data={"results": [{"product": {"code": "EN300-1"}}]}),
    ]

    result = wrapper.compoundidsearch("EN300-1")

    assert mock_request.call_count == 3
    assert mock_sleep.call_count == 2
    assert result["response"]["results"][0]["product"]["code"] == "EN300-1"


@patch("pycule.core.time.sleep", return_value=None)
@patch("pycule.core.requests.request")
@patch("pycule.core.requests.post")
def test_exactsearch_polls_delayed_result_to_completion(mock_post, mock_request, mock_sleep):
    wrapper = _make_wrapper()
    mock_post.return_value = _sign_in_response()

    delayed_result_payload = json.dumps(
        {"results": [{"product": {"code": "EN300-1", "smile": "CC(N)=O"}}]}
    )
    mock_request.side_effect = [
        FakeResponse(200, json_data={"delayedResultUuid": "uuid-1"}),  # initial POST
        FakeResponse(400, text="DelayedResult uuid-1 is not completed yet!"),  # first poll
        FakeResponse(
            200,
            json_data={"success": True, "delayedResult": delayed_result_payload},
        ),  # second poll
    ]

    result = wrapper.exactsearch("CC(N)=O")

    assert mock_request.call_count == 3
    assert mock_sleep.call_count == 1
    assert result["response"]["results"][0]["product"]["code"] == "EN300-1"


@patch("pycule.core.requests.request")
@patch("pycule.core.requests.post")
def test_exactsearch_reports_failed_delayed_result(mock_post, mock_request):
    wrapper = _make_wrapper()
    mock_post.return_value = _sign_in_response()
    mock_request.side_effect = [
        FakeResponse(200, json_data={"delayedResultUuid": "uuid-1"}),
        FakeResponse(
            200,
            json_data={"success": False, "delayedResult": '{"message": "bad smiles"}'},
        ),
    ]

    result = wrapper.exactsearch("not-a-smiles")

    assert result["response"]["success"] is False
