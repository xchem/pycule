"""Tests for the supplier search (Enamine exact match) API/CLI."""
import pandas as pd
import pytest
import requests

from pycule.supplier_search import (
    SUPPLIER_COLUMNS,
    enamine_exact_search_products,
    main,
    search_dataframe,
    structure_keys,
    _enamine_results,
    _extract_product_record,
)


def _result(code, smiles, catalog, price=10.0):
    return {
        "product": {"code": code, "smile": smiles, "catalog": catalog, "leadTime": "P"},
        "prices": {
            "currency": "USD",
            "default": {
                "weight": {"amount": 1.0, "measure": "g", "leadTime": "LEAD_1_5"},
                "price": price,
            },
        },
    }


class FakeEnamine:
    """Returns canned products per catalogue, regardless of the query."""

    def __init__(self, products_by_catalogue):
        self.products_by_catalogue = products_by_catalogue
        self.calls = []

    def exactsearch(self, smiles, catalog, currency):
        self.calls.append((list(smiles), catalog))
        return {"response": {"results": self.products_by_catalogue.get(catalog, [])}}


STEREO = "C[C@@H](N)c1ccccc1"
OTHER_STEREO = "C[C@H](N)c1ccccc1"
FLAT = "CC(N)c1ccccc1"


def _df(rows):
    return pd.DataFrame(rows, columns=["SMILES", "score", "Racemate_OK"])


def test_nested_mass_price_uses_mg_default_not_cheaper_volume():
    result = _result("Z1", "CCO", "screening-compounds")
    result["prices"] = {
        "currency": "USD",
        "mg": {
            "default": {
                "price": 101.33,
                "weight": {"amount": 10.0, "measure": "mg"},
                "delivery": {"leadTime": "MASS_LEAD"},
            },
            "all": [{"price": 82.13, "weight": {"amount": 1, "measure": "mg"}}],
        },
        "ul": {
            "default": {"price": 49.38, "weight": {"amount": 10, "measure": "ul"}},
        },
    }

    record = _extract_product_record(result)
    assert record["cost"] == 101.33
    assert record["pack_size"] == "10 mg"
    assert record["cost_per_mg"] == pytest.approx(10.133)
    assert record["currency"] == "USD"
    assert record["lead_time"] == "MASS_LEAD"


@pytest.mark.parametrize("unit", ["g", "ul"])
def test_nested_gram_prices_supported_but_volume_only_is_not_used(unit):
    result = _result("Z1", "CCO", "real")
    result["prices"] = {
        "currency": "USD",
        unit: {"default": {"price": 25, "weight": {"amount": 1, "measure": unit}}},
    }
    record = _extract_product_record(result)
    if unit == "g":
        assert record["cost"] == 25
        assert record["pack_size"] == "1 g"
    else:
        assert record["cost"] is None
        assert record["pack_size"] is None


def test_favourite_mode_preserves_length_order_and_prefers_exact_across_catalogues():
    wrapper = FakeEnamine({
        "real": [
            _result("REAL-FLAT", FLAT, "real", price=1),
            _result("REAL-ETHANOL", "CCO", "real", price=50),
        ],
        "screening-compounds": [
            _result("SC-EXACT", STEREO, "screening-compounds", price=20),
            _result("SC-ETHANOL", "CCO", "screening-compounds", price=1),
        ],
    })
    df = _df([
        [STEREO, 1, "Y"], ["CCO", 2, "N"], ["CCC", 3, "Y"],
        [OTHER_STEREO, 4, "Y"], [OTHER_STEREO, 5, "N"], ["CCO", 6, "Y"],
    ])
    out = search_dataframe(
        df, wrapper, catalogues=["real", "screening-compounds"],
        only_favourite_catalogue=True,
    )
    assert len(out) == len(df)
    pd.testing.assert_frame_equal(out[df.columns], df)
    assert out.loc[0, "supplier_ID"] == "SC-EXACT"
    assert out.loc[0, "match_type"] == "exact"
    assert out.loc[1, "supplier_ID"] == "REAL-ETHANOL"
    assert pd.isna(out.loc[2, "supplier_ID"])
    assert out.loc[3, "supplier_ID"] == "REAL-FLAT"
    assert out.loc[3, "match_type"] == "flat"
    assert pd.isna(out.loc[4, "supplier_ID"])
    assert out.loc[5, "supplier_ID"] == "REAL-ETHANOL"

    reversed_out = search_dataframe(
        df, wrapper, catalogues=["screening-compounds", "real"],
        only_favourite_catalogue=True,
    )
    assert reversed_out.loc[1, "supplier_ID"] == "SC-ETHANOL"
    assert reversed_out.loc[0, "supplier_ID"] == "SC-EXACT"


def test_favourite_mode_selects_cheapest_equivalent_mass_pack():
    first = _result("FIRST", "CCO", "real", price=30)
    cheapest = _result("CHEAP", "CCO", "real", price=20)
    # 1000 mg and 1 g are comparable even though the labels differ.
    cheapest["prices"]["default"]["weight"] = {"amount": 1000, "measure": "mg"}
    wrapper = FakeEnamine({"real": [first, cheapest]})
    out = search_dataframe(
        _df([["CCO", 1, "Y"]]), wrapper, catalogues=["real"],
        only_favourite_catalogue=True,
    )
    assert out["supplier_ID"].tolist() == ["CHEAP"]
    assert out["cost"].tolist() == [20]
    assert out.loc[0, "cost_per_mg"] == pytest.approx(0.02)


def test_favourite_mode_compares_cost_per_mg_across_different_pack_sizes():
    small = _result("SMALL", "CCO", "real", price=10)
    small["prices"]["default"]["weight"] = {"amount": 10, "measure": "mg"}
    large = _result("LARGE", "CCO", "real", price=50)
    large["prices"]["default"]["weight"] = {"amount": 0.1, "measure": "g"}
    out = search_dataframe(
        _df([["CCO", 1, "Y"]]), FakeEnamine({"real": [small, large]}),
        catalogues=["real"], only_favourite_catalogue=True,
    )
    assert out["supplier_ID"].tolist() == ["LARGE"]
    assert out.loc[0, "cost"] == 50
    assert out.loc[0, "pack_size"] == "0.1 g"
    assert out.loc[0, "cost_per_mg"] == pytest.approx(0.5)


@pytest.mark.parametrize("amount,price", [
    (0, 10), (float("nan"), 10), (10, None), (10, -1), (10, float("inf")),
])
def test_unusable_price_or_mass_has_no_unit_cost(amount, price):
    result = _result("Z1", "CCO", "real", price=price)
    result["prices"]["default"]["weight"] = {"amount": amount, "measure": "mg"}
    assert _extract_product_record(result)["cost_per_mg"] is None


def test_zero_price_is_a_valid_unit_cost():
    result = _result("Z1", "CCO", "real", price=0)
    assert _extract_product_record(result)["cost_per_mg"] == 0


@pytest.mark.parametrize("mismatch", ["invalid_mass", "currency", "missing_price"])
def test_favourite_mode_warns_and_keeps_first_when_prices_incomparable(caplog, mismatch):
    first = _result("FIRST", "CCO", "real", price=30)
    second = _result("SECOND", "CCO", "real", price=10)
    if mismatch == "invalid_mass":
        second["prices"]["default"]["weight"]["amount"] = 0
    elif mismatch == "currency":
        second["prices"]["currency"] = "EUR"
    else:
        first["prices"]["default"]["price"] = None
    out = search_dataframe(
        _df([["CCO", 1, "Y"]]), FakeEnamine({"real": [first, second]}),
        catalogues=["real"], only_favourite_catalogue=True,
    )
    assert out["supplier_ID"].tolist() == ["FIRST"]
    assert "Cannot compare" in caplog.text


def test_favourite_mode_keeps_invalid_and_empty_inputs():
    df = _df([["not_a_smiles", 1, "Y"]])
    out = search_dataframe(df, FakeEnamine({}), only_favourite_catalogue=True)
    assert len(out) == 1
    assert pd.isna(out.loc[0, "supplier_ID"])
    assert out.loc[0, "match_type"] == "invalid_smiles"
    empty = search_dataframe(df.iloc[:0], FakeEnamine({}), only_favourite_catalogue=True)
    assert empty.empty
    assert list(empty.columns) == list(df.columns) + SUPPLIER_COLUMNS


def test_reported_enamine_collision_keeps_stereo_and_flat_queries_separate():
    flat = "Cc1nc(N2CC3(C2)OC(=O)NC32CCC2)c2c(-c3cccs3)csc2n1"
    stereo = "Cc1nc(N2C[C@]3(C2)OC(=O)N[C@@]32CCC2)c2c(-c3cccs3)csc2n1"

    class NormalizingEnamine(FakeEnamine):
        def exactsearch(self, smiles, catalog, currency):
            flat_keys = [structure_keys(s)[1] for s in smiles]
            if len(flat_keys) != len(set(flat_keys)):
                return {"response": {"success": False, "delayedResult": "Duplicate key"}}
            return super().exactsearch(smiles, catalog, currency)

    wrapper = NormalizingEnamine({"real": [_result("Z1", flat, "real")]})
    out = search_dataframe(
        _df([[stereo, 1.0, "Y"], [stereo, 2.0, "N"], [flat, 3.0, "Y"]]),
        wrapper,
        catalogues=["real"],
    )

    assert out["SMILES"].tolist() == [stereo, stereo, flat]
    assert out["score"].tolist() == [1.0, 2.0, 3.0]
    assert out.loc[0, "supplier_ID"] == "Z1"
    assert out.loc[0, "match_type"] == "flat"
    assert pd.isna(out.loc[1, "supplier_ID"])
    assert out.loc[2, "match_type"] == "exact"
    assert {s for queries, _ in wrapper.calls for s in queries} == {stereo, flat}


def test_query_groups_deduplicate_notation_but_retain_all_stereo_variants():
    wrapper = FakeEnamine({})
    enamine_exact_search_products(
        wrapper, [STEREO, OTHER_STEREO, FLAT, "CCO", "OCC", STEREO], "real"
    )

    queries = [s for group, _ in wrapper.calls for s in group]
    assert queries.count(STEREO) == 1
    assert OTHER_STEREO in queries
    assert FLAT in queries
    assert sum(structure_keys(s)[0] == "CCO" for s in queries) == 1
    assert len(wrapper.calls) == 3
    for group, _ in wrapper.calls:
        flat_keys = [structure_keys(s)[1] for s in group]
        assert len(flat_keys) == len(set(flat_keys))


def test_racemate_ok_prefers_exact_stereo_match():
    wrapper = FakeEnamine(
        {"building-blocks": [_result("EN-S", STEREO, "building-blocks"),
                             _result("EN-F", FLAT, "building-blocks")]}
    )
    out = search_dataframe(_df([[STEREO, 1.5, "Y"]]), wrapper)

    assert list(out.columns) == ["SMILES", "score", "Racemate_OK"] + SUPPLIER_COLUMNS
    assert out["supplier_ID"].tolist() == ["EN-S"]
    assert out["match_type"].tolist() == ["exact"]
    assert out.loc[0, "score"] == 1.5
    assert out.loc[0, "cost"] == 10.0
    assert out.loc[0, "pack_size"] == "1 g"
    assert out.loc[0, "lead_time"] == "LEAD_1_5"
    # The flat SMILES is also queried so a racemate can be found as a fallback.
    assert any(FLAT in queries for queries, _ in wrapper.calls)


def test_racemate_ok_falls_back_to_flat_match_but_n_does_not():
    wrapper = FakeEnamine(
        {"building-blocks": [_result("EN-F", FLAT, "building-blocks"),
                             _result("EN-O", OTHER_STEREO, "building-blocks")]}
    )
    out = search_dataframe(_df([[STEREO, 1.0, "Y"], [STEREO, 2.0, "N"]]), wrapper)

    racemate_rows = out[out["Racemate_OK"] == "Y"]
    assert sorted(racemate_rows["supplier_ID"]) == ["EN-F", "EN-O"]
    assert set(racemate_rows["match_type"]) == {"flat"}
    strict_rows = out[out["Racemate_OK"] == "N"]
    assert len(strict_rows) == 1
    assert strict_rows["supplier_ID"].isna().all()
    assert strict_rows["score"].tolist() == [2.0]


def test_multiple_catalogues_add_a_row_per_match_and_keep_unmatched_and_invalid_rows():
    wrapper = FakeEnamine(
        {
            "building-blocks": [_result("EN300-1", "OCC.Cl", "building-blocks")],
            "real": [_result("Z1", "CCO", "real", price=None)],
        }
    )
    out = search_dataframe(
        _df([["CCO", 1.0, "Y"], ["CCCC", 2.0, "Y"], ["not_a_smiles", 3.0, "N"]]),
        wrapper,
        catalogues=["building-blocks", "real"],
    )

    assert out["SMILES"].tolist() == ["CCO", "CCO", "CCCC", "not_a_smiles"]
    assert out["supplier_ID"].tolist()[:2] == ["EN300-1", "Z1"]
    assert out["catalogue_type"].tolist()[:2] == ["building-blocks", "real"]
    assert pd.isna(out.loc[2, "supplier_ID"])
    assert out.loc[3, "match_type"] == "invalid_smiles"
    assert [catalog for _, catalog in wrapper.calls] == ["building-blocks", "real"]


def test_failed_search_raises():
    class FailingEnamine:
        def exactsearch(self, smiles, catalog, currency):
            return {"response": {"success": False, "delayedResult": "boom"}}

    with pytest.raises(RuntimeError, match="Enamine search failed"):
        search_dataframe(_df([["CCO", 1.0, "Y"]]), FailingEnamine())


def test_http_error_reports_endpoint_status_and_response_body():
    response = requests.Response()
    response.status_code = 500
    response.url = "https://example.test/api/v2/delayed-results/by/uuid/test"
    response._content = b'{"message":"Search service unavailable"}'
    with pytest.raises(RuntimeError) as error:
        _enamine_results({"response": response})
    message = str(error.value)
    assert "500" in message
    assert response.url in message
    assert "Search service unavailable" in message


def test_cli_writes_excel_with_extra_columns(tmp_path, monkeypatch):
    input_path = tmp_path / "designs.xlsx"
    _df([["CCO", 1.0, "Y"]]).to_excel(input_path, index=False)
    fake = FakeEnamine({
        "real": [_result("Z1", "CCO", "real"), _result("Z2", "CCO", "real", price=5)]
    })
    monkeypatch.setenv("ENAMINE_PASSWORD", "secret")
    monkeypatch.setattr("pycule.supplier_search.EnamineWrapper", lambda **kwargs: fake)

    assert main([
        str(input_path), "--email", "a@b.c", "-c", "real", "--only-favourite-catalogue",
    ]) == 0

    out = pd.read_excel(tmp_path / "designs_enamine_exact.xlsx")
    assert out["supplier_ID"].tolist() == ["Z2"]
    assert out["score"].tolist() == [1.0]
