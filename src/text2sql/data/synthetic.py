"""SYNTHETIC test data generator - FOR AUTOMATED TESTS ONLY.

Every value produced here is invented. States, districts and markets use
obviously fictional names ("Synthetic State A", "Alphadist", "Rivertown") so
synthetic rows can never be mistaken for real Agmarknet observations.

The generator reproduces the *shape* of the real raw CSVs and deliberately
plants the data-quality issues found while profiling them:
market renames (X -> X APMC -> 'APMC X '), commodity-code spelling variants,
exact and conflicting duplicates, zero prices, Min/Modal/Max violations and
extra whitespace.
"""
from __future__ import annotations

import datetime as dt
import random

import pandas as pd

SYNTHETIC_LABEL = "SYNTHETIC - generated for tests, not real Agmarknet data"

COMMODITIES = [  # (code, spellings, varieties, base price)
    (23, ["Onion"], ["Red", "Other"], 1500),
    (78, ["Tomato"], ["Local", "Other"], 1200),
    (8, ["Black Gram (Urd Beans)(Whole)", "Black Gram(Urd Beans)(Whole)"], ["Other"], 7000),
    (4, ["Maize"], ["Other"], 2000),
]

# (state, district, raw market name, first date, last date)
MARKETS = [
    ("Synthetic State A", "Alphadist", "Rivertown", "2025-01-01", "2025-11-04"),
    ("Synthetic State A", "Alphadist", "Rivertown APMC", "2025-11-01", "2026-09-02"),
    ("Synthetic State A", "Alphadist", "APMC Rivertown ", "2026-08-01", "2026-10-31"),
    ("Synthetic State A", "Alphadist", "Rivertown(East)", "2025-01-01", "2026-10-31"),
    ("Synthetic State A", "Alphadist", "Hillgate", "2025-01-01", "2026-10-31"),
    ("Synthetic State B", "Betadist", "Lakeside", "2025-01-01", "2025-11-03"),
    ("Synthetic State B", "Betadist", "Lakeside APMC", "2025-11-01", "2026-10-31"),
    ("Synthetic State B", "Betadist", "Seaview Farmers Producer Co Ltd", "2025-01-01", "2025-12-31"),
    ("Synthetic State B", "Betadist", "Seaview Farmers Producer Company, Betadist", "2026-01-01", "2026-10-31"),
]
GRADES = ["FAQ", "Local", "Non-FAQ"]
REPORT_DAYS = (1, 10, 20)


def generate_raw(seed: int = 42) -> pd.DataFrame:
    """Raw-format rows (all strings, DD/MM/YYYY dates) with planted issues."""
    rng = random.Random(seed)
    rows = []
    for state, district, market, start, end in MARKETS:
        d0, d1 = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
        day = d0
        while day <= d1:
            if day.day in REPORT_DAYS:
                for code, names, varieties, base in COMMODITIES:
                    name = names[(day.month + len(market)) % len(names)]
                    variety = varieties[day.day % len(varieties)]
                    grade = GRADES[(day.month + code) % len(GRADES)]
                    modal = base + 40 * day.month + (300 if day.year == 2026 else 0) + rng.randint(-50, 50)
                    rows.append({
                        "Arrival_Date": day.strftime("%d/%m/%Y"), "Commodity": name, "Commodity_Code": str(code),
                        "District": district, "Grade": grade, "Market": market,
                        "Max_Price": str(modal + 200), "Min_Price": str(modal - 200), "Modal_Price": str(modal),
                        "State": state, "Variety": variety,
                    })
            day += dt.timedelta(days=1)
    df = pd.DataFrame(rows)

    # Planted issues -------------------------------------------------------
    extra = []
    first = df.iloc[0].to_dict()
    extra.append(dict(first))                                   # exact duplicate
    conflict = dict(df.iloc[1].to_dict())
    conflict["Modal_Price"] = str(int(conflict["Modal_Price"]) + 10)  # conflicting duplicate
    extra.append(conflict)
    zero = dict(df.iloc[2].to_dict())
    zero.update({"Arrival_Date": "15/06/2025", "Min_Price": "0", "Max_Price": "0"})  # non-positive
    extra.append(zero)
    bad_order = dict(df.iloc[3].to_dict())
    bad_order.update({"Arrival_Date": "16/06/2025", "Min_Price": "9000", "Modal_Price": "100", "Max_Price": "9500"})
    extra.append(bad_order)
    spaced = dict(df.iloc[4].to_dict())
    spaced.update({"Arrival_Date": "17/06/2025", "Commodity": "  Onion ", "Commodity_Code": "23",
                   "Variety": " Red  ", "District": "Alphadist ", "Market": "Hillgate"})
    extra.append(spaced)
    df = pd.concat([df, pd.DataFrame(extra)], ignore_index=True)
    return df


def write_synthetic_csvs(directory, seed: int = 42) -> list:
    """Write one SYNTHETIC_<district>.csv per district (mirrors the real one-file-per-district layout)."""
    from pathlib import Path

    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    raw = generate_raw(seed)
    paths = []
    for district, part in raw.groupby(raw["District"].str.strip()):
        path = directory / f"SYNTHETIC_{district.lower()}.csv"
        part.to_csv(path, index=False)
        paths.append(path)
    return paths
