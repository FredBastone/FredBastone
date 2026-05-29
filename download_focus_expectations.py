"""
Download BCB Focus Survey monthly expectations.

Finds the indicator with the earliest start date and longest *continuous*
sample covering all horizons 1 through 6 months ahead, then saves the
filtered data to a CSV.

Usage:
    python download_focus_expectations.py
    python download_focus_expectations.py --indicator IPCA   # skip auto-detect
    python download_focus_expectations.py --list             # list indicators only
"""

import argparse
import sys
import time
from datetime import datetime, date

import requests
import pandas as pd

BASE_URL = "https://olinda.bcb.gov.br/olinda/servico/Expectativas/versao/v1/odata/"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "Chrome/120.0 Safari/537.36"
    )
}
HORIZONS = set(range(1, 7))  # 1–6 months ahead


# ---------------------------------------------------------------------------
# API helpers
# ---------------------------------------------------------------------------

def _get(endpoint: str, params: dict) -> list[dict]:
    """Fetch all OData pages from an endpoint, handling pagination."""
    params = {**params, "$format": "json", "$top": 10000}
    rows: list[dict] = []
    url = BASE_URL + endpoint
    while url:
        r = requests.get(url, params=params, headers=HEADERS, timeout=60)
        r.raise_for_status()
        body = r.json()
        rows.extend(body.get("value", []))
        url = body.get("@odata.nextLink")
        params = {}
        time.sleep(0.15)
    return rows


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def _parse_ref_date(dr: str) -> date | None:
    """DataReferencia comes as 'MM/YYYY' (monthly) or 'YYYY' (annual)."""
    if "/" in dr:
        return datetime.strptime(dr, "%m/%Y").date()
    return None  # annual indicator – skip


def _horizon(survey_date: date, ref_date: date) -> int:
    """Months between survey month start and reference month start."""
    sd = survey_date.replace(day=1)
    rd = ref_date.replace(day=1)
    return (rd.year - sd.year) * 12 + (rd.month - sd.month)


# ---------------------------------------------------------------------------
# Core logic
# ---------------------------------------------------------------------------

def list_indicators() -> list[str]:
    print("Querying available indicators…")
    rows = _get("ExpectativaMercadoMensais", {"$select": "Indicador", "$top": 100000})
    inds = sorted({r["Indicador"] for r in rows})
    print(f"  {len(inds)} indicators found.")
    return inds


def fetch_indicator(indicator: str) -> pd.DataFrame:
    """Download all monthly expectations rows for one indicator."""
    rows = _get(
        "ExpectativaMercadoMensais",
        {
            "$filter": f"Indicador eq '{indicator}'",
            "$select": (
                "Indicador,Data,DataReferencia,"
                "Media,Mediana,DesvioPadrao,Minimo,Maximo,numeroRespondentes"
            ),
            "$orderby": "Data asc",
        },
    )
    if not rows:
        return pd.DataFrame()

    df = pd.DataFrame(rows)
    df["Data"] = pd.to_datetime(df["Data"])

    ref_dates = df["DataReferencia"].apply(_parse_ref_date)
    df = df[ref_dates.notna()].copy()
    ref_dates = ref_dates[ref_dates.notna()]

    df["h"] = [
        _horizon(sd.date(), rd)
        for sd, rd in zip(df["Data"], ref_dates)
    ]
    return df


def _longest_continuous_run(df: pd.DataFrame) -> dict:
    """
    Find the longest consecutive streak of survey dates where ALL six
    horizons (1–6 months) are present.

    Returns dict: start, end, n_weeks.
    """
    sub = df[df["h"].between(1, 6)].copy()
    if sub.empty:
        return {"start": None, "end": None, "n_weeks": 0}

    # For each survey date, check if all 6 horizons are present
    full_coverage = (
        sub.groupby("Data")["h"]
        .apply(lambda x: HORIZONS.issubset(set(x)))
        .reset_index(name="full")
        .sort_values("Data")
    )

    best_start = best_end = None
    best_len = run_len = 0
    run_start = None

    for _, row in full_coverage.iterrows():
        if row["full"]:
            if run_start is None:
                run_start = row["Data"]
            run_len += 1
            if run_len > best_len:
                best_len = run_len
                best_start = run_start
                best_end = row["Data"]
        else:
            run_start = None
            run_len = 0

    return {"start": best_start, "end": best_end, "n_weeks": best_len}


def find_best_indicator(indicators: list[str]) -> tuple[str, dict, pd.DataFrame]:
    """Evaluate every indicator and return (name, meta, DataFrame) for the best."""
    best_name = None
    best_meta = {"n_weeks": 0}
    best_df: pd.DataFrame = pd.DataFrame()

    for ind in indicators:
        print(f"  Evaluating '{ind}'…", end=" ", flush=True)
        df = fetch_indicator(ind)
        if df.empty:
            print("no data")
            continue
        meta = _longest_continuous_run(df)
        start = meta["start"].date() if meta["start"] else "—"
        end = meta["end"].date() if meta["end"] else "—"
        print(f"{meta['n_weeks']} weeks  [{start} → {end}]")
        if meta["n_weeks"] > best_meta["n_weeks"]:
            best_name, best_meta, best_df = ind, meta, df

    return best_name, best_meta, best_df


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--indicator", help="Use a specific indicator instead of auto-detecting")
    parser.add_argument("--list", action="store_true", help="List indicators and exit")
    args = parser.parse_args()

    # --- list-only mode ---
    if args.list:
        for ind in list_indicators():
            print(f"  {ind}")
        return

    # --- fetch a single named indicator ---
    if args.indicator:
        print(f"Fetching indicator: {args.indicator}")
        df = fetch_indicator(args.indicator)
        if df.empty:
            sys.exit(f"No data for indicator '{args.indicator}'.")
        meta = _longest_continuous_run(df)
        best_name, best_meta, best_df = args.indicator, meta, df
    else:
        # --- auto-detect best indicator ---
        indicators = list_indicators()
        print(f"\nScanning {len(indicators)} indicators for longest 1–6m sample…\n")
        best_name, best_meta, best_df = find_best_indicator(indicators)
        if best_name is None:
            sys.exit("No usable data found across any indicator.")

    # --- report ---
    start = best_meta["start"].date() if hasattr(best_meta["start"], "date") else best_meta["start"]
    end = best_meta["end"].date() if hasattr(best_meta["end"], "date") else best_meta["end"]
    print(
        f"\n{'='*60}"
        f"\nBest indicator : {best_name}"
        f"\nContinuous window : {start} → {end}"
        f"\nSurvey dates (all h=1–6 present) : {best_meta['n_weeks']}"
        f"\n{'='*60}"
    )

    # --- filter and save ---
    mask = (
        best_df["h"].between(1, 6)
        & (best_df["Data"] >= best_meta["start"])
        & (best_df["Data"] <= best_meta["end"])
    )
    out = best_df[mask].sort_values(["Data", "h"]).reset_index(drop=True)

    slug = best_name.replace("/", "_").replace(" ", "_")
    out_path = f"focus_{slug}_1m_6m.csv"
    out.to_csv(out_path, index=False)
    print(f"Saved {len(out):,} rows → {out_path}")


if __name__ == "__main__":
    main()
