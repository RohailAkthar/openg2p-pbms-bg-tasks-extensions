"""Summary of a household beneficiary list, built from the NSR intake form.

Only questions the intake form always requires, or requires once an earlier
answer makes them apply, are used, so every figure is complete for forms
submitted on the current form version:

* always required: household consent and GPS, member surname, first name,
  relationship to head and sex;
* required when applicable: the quantity of an owned asset, shock details when
  there was a shock, NIN details when the member has a valid NIN, bank details
  when an account number is given, school details when enrolled.

Returns ordered "row name -> text" pairs. Odoo shows each pair as one row of
the Statistics tab, turning the row name into a title (households_with_car ->
"Households With Car"). Values are text so averages keep their decimals.
"""

from typing import Dict, List, Sequence, Tuple

import numpy as np
from sqlalchemy import text
from sqlalchemy.orm import Session

HOUSEHOLDS = "g2p_register_households"
INDIVIDUALS = "g2p_register_individuals"

# (row name, yes/no column, quantity column, plural label)
ASSETS: Sequence[Tuple[str, str, str, str]] = (
    ("television", "television", "television_num", "televisions"),
    ("radio", "radio", "radio_num", "radios"),
    ("mobile_phone", "mobilephone", "mobilephone_num", "mobile phones"),
    ("refrigerator", "refrigerator", "refrigerator_num", "refrigerators"),
    ("bicycle", "bicycle", "bicycle_num", "bicycles"),
    ("motorcycle", "motocycle", "motocycle_num", "motorcycles"),
    ("car", "car", "car_num", "cars"),
    ("farmland", "farmland", "farmland_num", "plots"),
)

_IDS = "CAST(:ids AS text[])"


def _pct(count: int, total: int) -> str:
    if not total:
        return str(count)
    return f"{count} ({round(100 * count / total)}%)"


def _label(value: str) -> str:
    return str(value).replace("_", " ").strip().title()


def _num(value) -> str:
    return f"{value:g}"


def build_intake_summary(
    sr_session: Session, registrant_ids: List[str]
) -> Tuple[Dict[str, str], List[float]]:
    """Return (rows, household_sizes). ``rows`` keeps its order."""
    rows: Dict[str, str] = {}
    ids = [str(i) for i in registrant_ids if i]
    if not ids:
        rows["households"] = "0"
        return rows, []
    params = {"ids": ids}

    # ---- Households: size from the member records ------------------------
    sizes = [
        int(n)
        for (n,) in sr_session.execute(
            text(
                f"""
                SELECT count(i.internal_record_id)
                FROM {HOUSEHOLDS} h
                LEFT JOIN {INDIVIDUALS} i
                  ON i.link_internal_record_id = h.internal_record_id
                 AND i.record_status = 'ACTIVE'
                WHERE h.internal_record_id = ANY({_IDS}) AND h.record_status = 'ACTIVE'
                GROUP BY h.internal_record_id
                """
            ),
            params,
        )
    ]
    households = len(sizes)
    rows["households"] = str(households)
    rows["total_members"] = str(sum(sizes))
    if sizes:
        arr = np.array(sizes)
        rows["average_household_size"] = _num(round(float(np.mean(arr)), 1))
        rows["household_size_q1"] = _num(float(np.percentile(arr, 25, method="midpoint")))
        rows["household_size_q2"] = _num(float(np.percentile(arr, 50, method="midpoint")))
        rows["household_size_q3"] = _num(float(np.percentile(arr, 75, method="midpoint")))
        rows["smallest_household"] = str(int(arr.min()))
        rows["largest_household"] = str(int(arr.max()))

    # ---- Members ---------------------------------------------------------
    members = sr_session.execute(
        text(
            f"""
            SELECT count(*) AS members,
                   count(*) FILTER (WHERE UPPER(sex) = 'FEMALE') AS female,
                   count(*) FILTER (WHERE UPPER(sex) = 'MALE') AS male,
                   count(*) FILTER (WHERE UPPER(validnin) = 'YES') AS nin,
                   count(*) FILTER (
                       WHERE COALESCE(NULLIF(accountno, ''), NULLIF(account_number, '')) IS NOT NULL
                   ) AS bank,
                   count(*) FILTER (WHERE UPPER(currentlyenrolledinschl) = 'YES') AS school
            FROM {INDIVIDUALS}
            WHERE link_internal_record_id = ANY({_IDS}) AND record_status = 'ACTIVE'
            """
        ),
        params,
    ).mappings().one()
    total = int(members["members"] or 0)
    rows["female_members"] = _pct(int(members["female"] or 0), total)
    rows["male_members"] = _pct(int(members["male"] or 0), total)

    relationships = sr_session.execute(
        text(
            f"""
            SELECT COALESCE(NULLIF(TRIM(relationship), ''), 'Not stated') AS rel, count(*) AS n
            FROM {INDIVIDUALS}
            WHERE link_internal_record_id = ANY({_IDS}) AND record_status = 'ACTIVE'
            GROUP BY 1 ORDER BY 2 DESC, 1
            """
        ),
        params,
    ).all()
    if relationships:
        rows["relationship_to_head"] = ", ".join(f"{_label(r)} {n}" for r, n in relationships)

    rows["members_with_valid_nin"] = _pct(int(members["nin"] or 0), total)
    rows["members_with_bank_account"] = _pct(int(members["bank"] or 0), total)
    rows["members_in_school"] = _pct(int(members["school"] or 0), total)

    # ---- Household assets, shocks, insurance -----------------------------
    asset_sql = ", ".join(
        f"count(*) FILTER (WHERE UPPER({col}) = 'YES') AS has_{key}, "
        f"COALESCE(SUM({qty}) FILTER (WHERE UPPER({col}) = 'YES'), 0) AS qty_{key}"
        for key, col, qty, _ in ASSETS
    )
    hh = sr_session.execute(
        text(
            f"""
            SELECT {asset_sql},
                   count(*) FILTER (WHERE UPPER(anyshocks) = 'YES') AS shocks,
                   count(*) FILTER (WHERE UPPER(health_insurance) = 'YES') AS insurance
            FROM {HOUSEHOLDS}
            WHERE internal_record_id = ANY({_IDS}) AND record_status = 'ACTIVE'
            """
        ),
        params,
    ).mappings().one()
    for key, _col, _qty, plural in ASSETS:
        rows[f"households_with_{key}"] = (
            f"{_pct(int(hh[f'has_{key}'] or 0), households)}, {int(hh[f'qty_{key}'] or 0)} {plural} in total"
        )
    rows["households_with_shocks"] = _pct(int(hh["shocks"] or 0), households)
    rows["households_with_health_insurance"] = _pct(int(hh["insurance"] or 0), households)

    return rows, [float(s) for s in sizes]
