"""Tests for UltimateMCuleWrapper.price_search_single/quote_request_single.

These previously referenced undefined local variables (`compounds`/`amounts`)
and raised a NameError before ever making a request; these tests lock in the
fixed request bodies.
"""
import json
from unittest.mock import MagicMock, patch

from pycule.core import UltimateMCuleWrapper


def _make_wrapper():
    return UltimateMCuleWrapper(authorisation_token="test-token")


@patch("pycule.core.requests.post")
def test_price_search_single_sends_flat_compound_list_with_global_amount(mock_post):
    wrapper = _make_wrapper()
    mock_post.return_value = MagicMock(status_code=201)

    wrapper.price_search_single(
        ["VKCCTPSYCYARFI-UHFFFAOYSA-N", "DVPXLZBGJCHMEO-UHFFFAOYSA-N"],
        amount=5,
        currency="EUR",
        individual=True,
    )

    sent_body = json.loads(mock_post.call_args.kwargs["data"])
    assert sent_body == {
        "compounds": ["VKCCTPSYCYARFI-UHFFFAOYSA-N", "DVPXLZBGJCHMEO-UHFFFAOYSA-N"],
        "amount": 5,
        "currency": "EUR",
        "individual": True,
    }


@patch("pycule.core.requests.post")
def test_quote_request_single_sends_flat_compound_list_with_global_amount(mock_post):
    wrapper = _make_wrapper()
    mock_post.return_value = MagicMock(status_code=201)

    wrapper.quote_request_single(
        ["VKCCTPSYCYARFI-UHFFFAOYSA-N", "DVPXLZBGJCHMEO-UHFFFAOYSA-N"],
        delivery_country="US",
        amount=2,
    )

    sent_body = json.loads(mock_post.call_args.kwargs["data"])
    assert sent_body["compounds"] == [
        "VKCCTPSYCYARFI-UHFFFAOYSA-N",
        "DVPXLZBGJCHMEO-UHFFFAOYSA-N",
    ]
    assert sent_body["amount"] == 2
    assert sent_body["delivery_country"] == "US"
