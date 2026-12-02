"""Search supplier catalogues for the SMILES listed in a table (Excel/CSV) of designs.

Currently supports Enamine exact SMILES search. Each input row is kept (with all of its
original columns) and supplier columns are appended at the end. An input row that matches
several products (e.g. across several catalogues) is repeated once per match; rows with no
match are kept with empty supplier columns. ``only_favourite_catalogue=True`` instead
returns one row per input, preferring catalogue order and default-pack cost per mg.

Stereo handling is driven by the ``Racemate_OK`` column (Y/N):

* ``N``: only products whose structure (including stereo) exactly matches the input SMILES.
* ``Y``: exact (stereo) matches are preferred; if there are none, any product with the same
  flat (stereo-stripped) structure is returned instead (e.g. the racemate or a single
  stereoisomer).

Enamine's search results do not say which query SMILES they matched, so results are mapped
back to the input rows by comparing RDKit canonical SMILES (largest fragment, so supplier
salt forms still match the parent query).
"""
import argparse
import getpass
import logging
import math
import os
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import pandas as pd
import requests
from rdkit import Chem, rdBase
from rdkit.Chem.MolStandardize import rdMolStandardize

from .core import ENAMINE_DEFAULT_BATCH_SIZE, EnamineWrapper

LOGGER = logging.getLogger("pycule:supplier_search")

ENAMINE_CATALOGUES = (
    "building-blocks",
    "screening-compounds",
    "made-building-blocks",
    "real",
    "bioactive-compounds",
)

SUPPLIER_COLUMNS = [
    "supplier_ID",
    "supplier_SMILES",
    "match_type",
    "currency",
    "cost",
    "pack_size",
    "catalogue_type",
    "lead_time",
    "cost_per_mg",
]

MATCH_EXACT = "exact"
MATCH_FLAT = "flat"
MATCH_INVALID = "invalid_smiles"

_largest_fragment = rdMolStandardize.LargestFragmentChooser()


def _mol(smiles) -> Optional[Chem.Mol]:
    if not isinstance(smiles, str) or not smiles.strip():
        return None
    _block_rdkit_logs = rdBase.BlockLogs()  # noqa: F841 - silences RDKit while alive
    mol = Chem.MolFromSmiles(smiles.strip())
    if mol is None:
        return None
    return _largest_fragment.choose(mol)


def structure_keys(smiles) -> Optional[Tuple[str, str]]:
    """
    Return the (stereo, flat) canonical SMILES keys used for matching, or None if the
    SMILES cannot be parsed.
    """
    mol = _mol(smiles)
    if mol is None:
        return None
    return (
        Chem.MolToSmiles(mol, isomericSmiles=True),
        Chem.MolToSmiles(mol, isomericSmiles=False),
    )


def _racemate_ok(value) -> bool:
    if isinstance(value, str) and value.strip().upper() in ("Y", "YES", "TRUE"):
        return True
    if isinstance(value, bool):
        return value
    return False


def _extract_product_record(result: dict) -> dict:
    """Flatten an Enamine search result into the supplier output columns."""
    product = result.get("product") or {}
    prices = result.get("prices") or {}
    candidates = [
        prices.get("default") or {},
        (prices.get("mg") or {}).get("default") or {},
        (prices.get("g") or {}).get("default") or {},
    ]
    default = next(
        (
            pack for pack in candidates
            if (pack.get("weight") or {}).get("measure") in ("mg", "g")
        ),
        {},
    )
    weight = default.get("weight") or {}
    delivery = default.get("delivery") or {}
    pack_size = None
    if weight.get("amount") is not None:
        pack_size = "{:g} {}".format(weight["amount"], weight.get("measure", "")).strip()
    return {
        "supplier_ID": product.get("code"),
        "supplier_SMILES": product.get("smile"),
        "currency": prices.get("currency"),
        "cost": default.get("price"),
        "pack_size": pack_size,
        "cost_per_mg": _cost_per_mg(default.get("price"), weight),
        "catalogue_type": product.get("catalog"),
        "lead_time": (
            delivery.get("leadTime") or weight.get("leadTime") or product.get("leadTime")
        ),
    }


def _mass_in_mg(weight: dict) -> Optional[float]:
    amount = weight.get("amount")
    if (
        isinstance(amount, bool)
        or not isinstance(amount, (int, float))
        or not math.isfinite(amount)
        or amount <= 0
    ):
        return None
    if weight.get("measure") == "mg":
        return float(amount)
    if weight.get("measure") == "g":
        return float(amount) * 1000
    return None


def _cost_per_mg(cost: Optional[float], weight: dict) -> Optional[float]:
    mass = _mass_in_mg(weight)
    if (
        mass is None
        or not math.isfinite(mass)
        or isinstance(cost, bool)
        or not isinstance(cost, (int, float))
        or not math.isfinite(cost)
        or cost < 0
    ):
        return None
    unit_cost = cost / mass
    return unit_cost if math.isfinite(unit_cost) else None


def _choose_cheapest_comparable(matches: List[dict]) -> dict:
    first = matches[0]
    if len(matches) == 1:
        return first
    for record in matches:
        if (
            not first["currency"]
            or record["currency"] != first["currency"]
            or record["cost_per_mg"] is None
        ):
            LOGGER.warning(
                "Cannot compare cost per mg for %s in '%s': missing/invalid prices "
                "or mass amounts, or differing currencies; keeping first supplier result %s",
                first["supplier_SMILES"],
                first["catalogue_type"],
                first["supplier_ID"],
            )
            return first
    return min(matches, key=lambda record: record["cost_per_mg"])


def _enamine_results(response: dict) -> List[dict]:
    payload = response.get("response")
    if isinstance(payload, dict) and isinstance(payload.get("results"), list):
        return payload["results"]
    if isinstance(payload, requests.Response):
        raise RuntimeError(
            "Enamine search failed: HTTP {} at {}. Response body: {}".format(
                payload.status_code, payload.url, payload.text[:2000]
            )
        )
    raise RuntimeError("Enamine search failed: {!r}".format(payload))


def enamine_exact_search_products(
    wrapper: EnamineWrapper,
    smiles: Iterable[str],
    catalogue: str,
    currency: str = "USD",
) -> List[dict]:
    """
    Run an Enamine exact SMILES search and return flattened product records, each with
    its RDKit ``stereo_key`` and ``flat_key`` attached (records with unparseable supplier
    SMILES are dropped). Queries with the same flat structure are sent in separate
    calls because Enamine may normalize them to a duplicate key within one request.
    """
    by_flat: Dict[str, List[str]] = {}
    seen_stereo = set()
    for query in smiles:
        keys = structure_keys(query)
        if keys is None:
            raise ValueError("Cannot search invalid SMILES {!r}".format(query))
        stereo_key, flat_key = keys
        if stereo_key in seen_stereo:
            continue
        seen_stereo.add(stereo_key)
        by_flat.setdefault(flat_key, []).append(query)
    if not by_flat:
        return []

    # Each group has at most one query for a given flat structure. The wrapper
    # still splits each group according to its configured batch_size.
    group_count = max(len(variants) for variants in by_flat.values())
    LOGGER.info(
        "Searching %d SMILES in Enamine '%s' across %d non-colliding query groups",
        len(seen_stereo),
        catalogue,
        group_count,
    )
    results: List[dict] = []
    for index in range(group_count):
        queries = [
            variants[index] for variants in by_flat.values() if index < len(variants)
        ]
        LOGGER.info(
            "Enamine '%s': query group %d/%d (%d SMILES)",
            catalogue,
            index + 1,
            group_count,
            len(queries),
        )
        results.extend(
            _enamine_results(
                wrapper.exactsearch(queries, catalog=catalogue, currency=currency)
            )
        )
    records = []
    for result in results:
        record = _extract_product_record(result)
        keys = structure_keys(record["supplier_SMILES"])
        if keys is None:
            LOGGER.warning(
                "Skipping Enamine product %s with unparseable SMILES %r",
                record["supplier_ID"],
                record["supplier_SMILES"],
            )
            continue
        record["stereo_key"], record["flat_key"] = keys
        records.append(record)
    return records


def search_dataframe(
    df: pd.DataFrame,
    wrapper: EnamineWrapper,
    catalogues: Sequence[str] = ("building-blocks",),
    smiles_column: str = "SMILES",
    racemate_column: str = "Racemate_OK",
    currency: str = "USD",
    only_favourite_catalogue: bool = False,
) -> pd.DataFrame:
    """
    Search Enamine (exact match) for every SMILES in ``df`` across ``catalogues``.

    Args:
        df (pd.DataFrame): input designs. All columns are retained.
        wrapper (EnamineWrapper): authenticated Enamine API wrapper.
        catalogues (Sequence[str]): Enamine catalogues in descending preference order.
        smiles_column (str): column holding the query SMILES.
        racemate_column (str): column holding Y/N; Y allows a flat (stereo-stripped)
            match when there is no exact stereo match.
        currency (str): "USD" or "EUR".
        only_favourite_catalogue (bool): return exactly one row per input row. Prefer
            exact stereo matches across all catalogues, then the first matching
            catalogue, then the lowest default-pack cost per mg in the same currency. If prices
            cannot be compared, keep the first result with a warning.
    Returns:
        pd.DataFrame: input columns followed by SUPPLIER_COLUMNS, one row per match
        (or a single row with empty supplier columns when nothing matched).
    """
    if isinstance(catalogues, str):
        catalogues = [catalogues]
    catalogues = list(dict.fromkeys(catalogues))
    catalogue_rank = {catalogue: index for index, catalogue in enumerate(catalogues)}
    unknown = [c for c in catalogues if c not in ENAMINE_CATALOGUES]
    if unknown:
        raise ValueError(
            "Unknown Enamine catalogue(s) {}; choose from {}".format(
                unknown, list(ENAMINE_CATALOGUES)
            )
        )
    for column in (smiles_column, racemate_column):
        if column not in df.columns:
            raise ValueError("Input is missing the required column {!r}".format(column))
    clashes = [c for c in SUPPLIER_COLUMNS if c in df.columns]
    if clashes:
        raise ValueError(
            "Input already has supplier output column(s) {}; rename them first".format(
                clashes
            )
        )

    row_keys = [structure_keys(smiles) for smiles in df[smiles_column]]
    racemate_flags = [_racemate_ok(value) for value in df[racemate_column]]

    # Query with the SMILES as given, plus the flat SMILES where a racemate is acceptable
    # so that a racemic/other-stereo product can still be found as a fallback.
    queries: List[str] = []
    for smiles, keys, racemate_ok in zip(df[smiles_column], row_keys, racemate_flags):
        if keys is None:
            continue
        queries.append(smiles.strip())
        if racemate_ok and keys[1] != keys[0]:
            queries.append(keys[1])

    by_stereo: Dict[str, List[dict]] = {}
    by_flat: Dict[str, List[dict]] = {}
    for catalogue in catalogues:
        for record in enamine_exact_search_products(wrapper, queries, catalogue, currency):
            by_stereo.setdefault(record["stereo_key"], []).append(record)
            by_flat.setdefault(record["flat_key"], []).append(record)

    input_columns = list(df.columns)
    rows = []
    for (_, row), keys, racemate_ok in zip(df.iterrows(), row_keys, racemate_flags):
        base = row.to_dict()
        if keys is None:
            LOGGER.warning("Could not parse SMILES %r", row[smiles_column])
            rows.append({**base, "match_type": MATCH_INVALID})
            continue
        match_type, matches = MATCH_EXACT, by_stereo.get(keys[0], [])
        if not matches and racemate_ok:
            match_type, matches = MATCH_FLAT, by_flat.get(keys[1], [])
        seen = set()
        unique_matches = []
        for record in sorted(
            matches,
            key=lambda item: catalogue_rank.get(item["catalogue_type"], len(catalogues)),
        ):
            identity = (record["catalogue_type"], record["supplier_ID"])
            if identity in seen:
                continue
            seen.add(identity)
            unique_matches.append(record)
        if only_favourite_catalogue and unique_matches:
            favourite = unique_matches[0]["catalogue_type"]
            unique_matches = [
                _choose_cheapest_comparable([
                    record for record in unique_matches
                    if record["catalogue_type"] == favourite
                ])
            ]
        for record in unique_matches:
            supplier = {c: record.get(c) for c in SUPPLIER_COLUMNS}
            supplier["match_type"] = match_type
            rows.append({**base, **supplier})
        if not seen:
            rows.append(base)
    return pd.DataFrame(rows, columns=input_columns + SUPPLIER_COLUMNS)


def read_table(path: str, sheet_name=0) -> pd.DataFrame:
    """Read an Excel (.xlsx/.xls) or CSV file."""
    suffix = Path(path).suffix.lower()
    if suffix in (".xlsx", ".xlsm", ".xls"):
        return pd.read_excel(path, sheet_name=sheet_name)
    if suffix == ".csv":
        return pd.read_csv(path)
    raise ValueError("Unsupported input file type {!r} (use .xlsx or .csv)".format(suffix))


def write_table(df: pd.DataFrame, path: str) -> None:
    """Write an Excel (.xlsx) or CSV file, chosen by the file extension."""
    suffix = Path(path).suffix.lower()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    if suffix == ".xlsx":
        df.to_excel(path, index=False)
    elif suffix == ".csv":
        df.to_csv(path, index=False)
    else:
        raise ValueError(
            "Unsupported output file type {!r} (use .xlsx or .csv)".format(suffix)
        )


def search_file(
    input_path: str,
    output_path: str,
    wrapper: EnamineWrapper,
    catalogues: Sequence[str] = ("building-blocks",),
    smiles_column: str = "SMILES",
    racemate_column: str = "Racemate_OK",
    currency: str = "USD",
    sheet_name=0,
    only_favourite_catalogue: bool = False,
) -> pd.DataFrame:
    """Read, search and write a table; optionally return one preferred match per input row."""
    df = read_table(input_path, sheet_name=sheet_name)
    result = search_dataframe(
        df,
        wrapper,
        catalogues=catalogues,
        smiles_column=smiles_column,
        racemate_column=racemate_column,
        currency=currency,
        only_favourite_catalogue=only_favourite_catalogue,
    )
    write_table(result, output_path)
    return result


def _default_output_path(input_path: str) -> str:
    path = Path(input_path)
    return str(path.with_name("{}_enamine_exact.xlsx".format(path.stem)))


def _parse_args(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="pycule-search",
        description=(
            "Search Enamine catalogues (exact SMILES match) for the SMILES in an "
            "Excel/CSV file. Credentials are read from ENAMINE_EMAIL / ENAMINE_PASSWORD "
            "(the password is prompted for if not set)."
        ),
    )
    parser.add_argument("input", help="Input .xlsx or .csv file")
    parser.add_argument(
        "-o",
        "--output",
        help="Output .xlsx or .csv file (default: <input>_enamine_exact.xlsx)",
    )
    parser.add_argument(
        "-c",
        "--catalogue",
        dest="catalogues",
        nargs="+",
        default=["building-blocks"],
        choices=ENAMINE_CATALOGUES,
        help="Enamine catalogue(s) in preference order (default: building-blocks)",
    )
    parser.add_argument(
        "--only-favourite-catalogue",
        action="store_true",
        help=(
            "Return one row per input: prefer exact matches, then catalogue order, "
            "then lowest default-pack cost per mg (same currency)"
        ),
    )
    parser.add_argument("--smiles-column", default="SMILES")
    parser.add_argument("--racemate-column", default="Racemate_OK")
    parser.add_argument("--sheet", default=0, help="Excel sheet name or index")
    parser.add_argument("--currency", default="USD", choices=("USD", "EUR"))
    parser.add_argument(
        "--batch-size",
        type=int,
        default=ENAMINE_DEFAULT_BATCH_SIZE,
        help="SMILES per Enamine request (default: %(default)s)",
    )
    parser.add_argument("--email", default=os.getenv("ENAMINE_EMAIL"))
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)
    if isinstance(args.sheet, str) and args.sheet.isdigit():
        args.sheet = int(args.sheet)
    if not args.email:
        parser.error("Enamine email required (--email or ENAMINE_EMAIL)")
    return args


def main(argv: Optional[Sequence[str]] = None) -> int:
    """Command line entry point."""
    args = _parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    password = os.getenv("ENAMINE_PASSWORD") or getpass.getpass("Enamine password: ")
    wrapper = EnamineWrapper(
        email=args.email, password=password, batch_size=args.batch_size
    )
    output = args.output or _default_output_path(args.input)
    result = search_file(
        args.input,
        output,
        wrapper,
        catalogues=args.catalogues,
        smiles_column=args.smiles_column,
        racemate_column=args.racemate_column,
        currency=args.currency,
        sheet_name=args.sheet,
        only_favourite_catalogue=args.only_favourite_catalogue,
    )
    matched = result["supplier_ID"].notna().sum()
    print("Wrote {} rows ({} supplier matches) to {}".format(len(result), matched, output))
    return 0


if __name__ == "__main__":
    sys.exit(main())
