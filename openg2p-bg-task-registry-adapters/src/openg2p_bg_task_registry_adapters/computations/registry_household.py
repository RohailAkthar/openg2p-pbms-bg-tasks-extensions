import json
import math
import re
from typing import List, Optional, Tuple


import numpy as np
from fastapi_cache.decorator import cache
from openg2p_bg_task_models.models import BeneficiaryListDetails
from openg2p_bg_task_models.schemas import (
    BeneficiarySearchResponsePayload,
    RegistrantDetails,
)
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.future import select
from sqlalchemy.orm import Session

from ..cache import beneficiary_count_key_builder
from .household_intake_summary import build_intake_summary
from ..interface import RegistryInterface
from ..models import (
    BeneficiaryListSummaryHousehold as BeneficiaryListSummaryHouseholdModel,
    G2PRegisterHousehold,
)
from ..schema import (
    BeneficiaryListSummary,
    BeneficiaryListSummaryHousehold,
    BeneficiaryListSummaryHouseholdPayload,
    G2PRegisterHouseholdPayload,
)

# NSR intake form choice list PROGRAM_SPONSOR (nsr_household_intake.xlsx): stored code -> label.
_SURVEY_SPONSOR_LABELS = {
    "UNICEF": "UNICEF",
    "GIZ": "GIZ",
    "NG_CARES": "NG CARES",
    "STATE_SPONSORED": "State sponsored",
    "AFDB": "AfDB",
    "WORLD_FOOD_PROGRAMME": "World food programme",
    "OTHERS": "Others",
}


def _survey_sponsor_label(sponsor, other_sponsor):
    """Readable survey sponsor; for "Others" show the name typed in the form when there is one."""
    code = (str(sponsor).strip() if sponsor is not None else "") or None
    other = (str(other_sponsor).strip() if other_sponsor is not None else "") or None
    if not code:
        return other
    if code.upper() == "OTHERS" and other:
        return other
    return _SURVEY_SPONSOR_LABELS.get(code.upper(), code)


# Household geo-coordinates, read as the NSR's own Analytics map reads them (nsr-extension analytics/service.py):
# the latitude/longitude columns when both are filled, else the first two numbers of `gps` (ODK's
# "lat lon alt accuracy", or the intake form's "lat, lng"). Rounded to 2 decimals (~1.1 km grid).
_GPS_POINT = re.compile(r"^\s*(-?\d+(?:\.\d+)?)[\s,]+(-?\d+(?:\.\d+)?)")
_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


def _household_point(h) -> Tuple[Optional[float], Optional[float]]:
    lat = str(h.get("latitude") or "").strip()
    lng = str(h.get("longitude") or "").strip()
    if not (lat and lng):
        match = _GPS_POINT.match(str(h.get("gps") or ""))
        lat, lng = match.groups() if match else ("", "")
    if _NUMBER.match(lat) and _NUMBER.match(lng):
        # Rounded to ~1.1 km, as the NSR's own map does: this response also reaches the browser (beneficiary list).
        return round(float(lat), 2), round(float(lng), 2)
    return None, None


# Total entitlement per benefit code for one list: sum of registrant_details[].entitlement[benefit_code_id].
# registrant_details is a JSON array per batch row (tolerates a JSON-encoded string too).
_ENTITLEMENT_TOTALS_SQL = text(
    f"""
    WITH d AS (
        SELECT CASE
                   WHEN jsonb_typeof(registrant_details::jsonb) = 'string'
                   THEN (registrant_details::jsonb #>> '{{}}')::jsonb
                   ELSE registrant_details::jsonb
               END AS arr
        FROM {BeneficiaryListDetails.__tablename__}
        WHERE beneficiary_list_id = :beneficiary_list_id
    )
    SELECT e.key AS benefit_code_id, SUM(e.value::numeric) AS total
    FROM d
    CROSS JOIN LATERAL jsonb_array_elements(
        CASE WHEN jsonb_typeof(d.arr) = 'array' THEN d.arr ELSE '[]'::jsonb END
    ) AS r(reg)
    CROSS JOIN LATERAL jsonb_each_text(
        CASE WHEN jsonb_typeof(r.reg -> 'entitlement') = 'object' THEN r.reg -> 'entitlement' ELSE '{{}}'::jsonb END
    ) AS e(key, value)
    WHERE e.value ~ '^-?[0-9]+(\\.[0-9]+)?$'
    GROUP BY e.key
    """
)


class RegistryHousehold(RegistryInterface):
    """Fetches household registry data and computes summary statistics for Nigeria NSR"""

    # ===================
    # Summary API Methods
    # ===================
    @staticmethod
    def _registry_summary(household_summary, total_entitlement_amount=None) -> BeneficiaryListSummaryHousehold:
        """Rows computed from the intake form, plus the entitlement amounts."""
        rows = dict(household_summary.intake_summary or {})
        return BeneficiaryListSummaryHousehold(
            **rows,
            entitlement_amount_q1=household_summary.entitlement_amount_q1,
            entitlement_amount_q2=household_summary.entitlement_amount_q2,
            entitlement_amount_q3=household_summary.entitlement_amount_q3,
            total_entitlement_amount=total_entitlement_amount or None,
        )

    @staticmethod
    def _has_entitlements(household_summary) -> bool:
        return bool(
            household_summary.entitlement_amount_q1
            or household_summary.entitlement_amount_q2
            or household_summary.entitlement_amount_q3
        )

    @staticmethod
    def _totals_from_rows(rows) -> dict:
        totals = {}
        for benefit_code_id, total in rows:
            if total is None:
                continue
            value = float(total)
            totals[str(benefit_code_id)] = int(value) if value.is_integer() else round(value, 2)
        return totals

    async def get_summary(
        self,
        beneficiary_list_id: str,
        bg_task_session: AsyncSession,
        formated: bool = False,
    ) -> BeneficiaryListSummaryHouseholdPayload:
        summary_result = await bg_task_session.execute(
            select(BeneficiaryListSummaryHouseholdModel).where(
                BeneficiaryListSummaryHouseholdModel.beneficiary_list_id
                == beneficiary_list_id
            )
        )
        household_summary = summary_result.scalars().first()

        if not household_summary:
            return BeneficiaryListSummaryHouseholdPayload(
                beneficiary_list_summary=BeneficiaryListSummary(
                    id="",
                    program_id=0,
                    program_mnemonic="",
                    target_registry="household",
                    beneficiary_list_id=beneficiary_list_id,
                    number_of_registrants=0,
                ),
                registry_summary=BeneficiaryListSummaryHousehold(),
            )

        total_entitlement_amount = None
        if self._has_entitlements(household_summary):
            totals_result = await bg_task_session.execute(
                _ENTITLEMENT_TOTALS_SQL, {"beneficiary_list_id": beneficiary_list_id}
            )
            total_entitlement_amount = self._totals_from_rows(totals_result.all())

        return BeneficiaryListSummaryHouseholdPayload(
            beneficiary_list_summary=BeneficiaryListSummary(
                id=household_summary.id,
                program_id=household_summary.program_id,
                program_mnemonic=household_summary.program_mnemonic,
                target_registry=household_summary.target_registry,
                beneficiary_list_id=household_summary.beneficiary_list_id,
                number_of_registrants=household_summary.number_of_registrants,
                date_created=household_summary.date_created,
                total_disbursement_quantity=household_summary.total_disbursement_quantity,
                average_entitlement_per_registrant=household_summary.average_entitlement_per_person,
            ),
            registry_summary=self._registry_summary(household_summary, total_entitlement_amount),
        )

    def get_summary_sync(
        self, beneficiary_list_id: str, bg_task_session: Session
    ) -> BeneficiaryListSummaryHouseholdPayload:
        household_summary = (
            bg_task_session.query(BeneficiaryListSummaryHouseholdModel)
            .filter_by(beneficiary_list_id=beneficiary_list_id)
            .first()
        )

        if not household_summary:
            return BeneficiaryListSummaryHouseholdPayload(
                beneficiary_list_summary=BeneficiaryListSummary(
                    id="",
                    program_id=0,
                    program_mnemonic="",
                    target_registry="household",
                    beneficiary_list_id=beneficiary_list_id,
                    number_of_registrants=0,
                ),
                registry_summary=BeneficiaryListSummaryHousehold(),
            )

        total_entitlement_amount = None
        if self._has_entitlements(household_summary):
            total_entitlement_amount = self._totals_from_rows(
                bg_task_session.execute(
                    _ENTITLEMENT_TOTALS_SQL, {"beneficiary_list_id": beneficiary_list_id}
                ).all()
            )

        return BeneficiaryListSummaryHouseholdPayload(
            beneficiary_list_summary=BeneficiaryListSummary(
                id=household_summary.id,
                program_id=household_summary.program_id,
                program_mnemonic=household_summary.program_mnemonic,
                target_registry=household_summary.target_registry,
                beneficiary_list_id=household_summary.beneficiary_list_id,
                number_of_registrants=household_summary.number_of_registrants,
                date_created=household_summary.date_created,
                total_disbursement_quantity=household_summary.total_disbursement_quantity,
                average_entitlement_per_registrant=household_summary.average_entitlement_per_person,
            ),
            registry_summary=self._registry_summary(household_summary, total_entitlement_amount),
        )

    # ==============================
    # Beneficiary Search API Methods
    # ==============================
    async def search_beneficiaries(
        self,
        bg_task_session: AsyncSession,
        sr_session: AsyncSession,
        beneficiary_list_id: str,
        target_registry: str,
        search_query,
        page: int = 1,
        page_size: int = 10,
        order_by: str = "internal_record_id asc",
    ) -> Tuple[BeneficiarySearchResponsePayload, int]:
        registrant_details_result = await bg_task_session.execute(
            select(BeneficiaryListDetails.registrant_details).where(
                BeneficiaryListDetails.beneficiary_list_id == beneficiary_list_id
            )
        )
        registrant_details_rows = registrant_details_result.scalars().all()
        registrant_ids = []
        entitlement_by_registrant = {}
        for details_batch in registrant_details_rows:
            if isinstance(details_batch, str):
                details_batch = json.loads(details_batch)
            if details_batch:
                for registrant in details_batch:
                    registrant_ids.append(registrant["registrant_id"])
                    if registrant.get("entitlement"):
                        entitlement_by_registrant[str(registrant["registrant_id"])] = registrant["entitlement"]

        if not registrant_ids:
            return BeneficiarySearchResponsePayload(beneficiary_count=0, beneficiaries=[]), 0

        (
            household_search_query,
            household_search_params,
        ) = self.construct_beneficiary_search_sql_query(
            registrant_ids,
            "household",
            search_query,
            order_by,
            page_size,
            page,
        )
        search_results = (
            (await sr_session.execute(household_search_query, household_search_params))
            .mappings()
            .all()
        )

        total_count: int = await self._get_total_beneficiary_count(
            sr_session, beneficiary_list_id, registrant_ids, search_query
        )

        beneficiaries = []
        if search_results:
            for h in search_results:
                # 1. Location details (Region, District, Ward)
                geo_json = h.get("geo_code_hierarchy_json")
                region = None
                district = None
                ward = h.get("geo_lowest_level_value_id") or None

                if geo_json:
                    try:
                        geo_data = json.loads(geo_json) if isinstance(geo_json, str) else geo_json
                        if isinstance(geo_data, dict):
                            region = geo_data.get("region") or geo_data.get("state") or geo_data.get("admin_level_1") or geo_data.get("level_1")
                            district = geo_data.get("district") or geo_data.get("lga") or geo_data.get("admin_level_2") or geo_data.get("level_2")
                            ward = geo_data.get("ward") or geo_data.get("admin_level_3") or geo_data.get("level_3") or ward
                    except Exception:
                        pass

                if not region:
                    region = h.get("address_line_1")
                if not district:
                    district = h.get("lga_administrative_code")

                # 2. Contact Phone Number (stored in mobile_phone_type or address_line_2 in NSR)
                contact_number = h.get("mobile_phone_type") or h.get("address_line_2") or h.get("phone_number")

                # 3. Total Family Monthly Income (stored in postal_code in NSR seed)
                raw_income = h.get("postal_code") or h.get("family_monthly_income")
                monthly_income = None
                if raw_income:
                    try:
                        monthly_income = float(str(raw_income).replace(",", "").strip())
                    except (ValueError, TypeError):
                        monthly_income = None

                # 4. Pregnant Member Present (stored in elderly_member_present flag in NSR seed)
                has_pregnant = bool(h.get("elderly_member_present"))

                latitude, longitude = _household_point(h)

                beneficiaries.append(
                    G2PRegisterHouseholdPayload(
                        internal_record_id=h.get("internal_record_id"),
                        functional_record_id=h.get("functional_record_id"),
                        link_foundational_id=h.get("link_foundational_id"),
                        household_head_name=h.get("household_head_name"),
                        headship_type=h.get("headship_type"),
                        size_total=h.get("size_total"),
                        region=region,
                        district=district,
                        ward=ward,
                        contact_number=contact_number,
                        family_monthly_income=monthly_income,
                        pregnant_member_present=has_pregnant,
                        community=h.get("community"),
                        hhaddress=h.get("hhaddress"),
                        survey_sponsor=_survey_sponsor_label(h.get("sponsor"), h.get("other_sponsor")),
                        enumerator=h.get("enumerator") or h.get("created_by"),
                        entitlement=entitlement_by_registrant.get(str(h.get("internal_record_id"))) or None,
                        latitude=latitude,
                        longitude=longitude,
                    )
                )

        response_payload = BeneficiarySearchResponsePayload(
            beneficiary_count=len(beneficiaries),
            beneficiaries=beneficiaries,
        )

        return response_payload, total_count

    @cache(expire=120, key_builder=beneficiary_count_key_builder)
    async def _get_total_beneficiary_count(
        self,
        sr_session: AsyncSession,
        beneficiary_list_id: str,
        registrant_ids: List[str],
        search_query: str,
    ) -> int:
        (
            count_query,
            count_params,
        ) = self.construct_beneficiary_search_count_sql_query(
            registrant_ids, "household", search_query
        )
        total_count = (
            await sr_session.execute(count_query, count_params)
        ).scalar_one()

        return total_count

    # =================================
    # Eligibility Celery Worker Methods
    # =================================
    def compute_eligibility_statistics(
        self,
        beneficiary_list_details: List[BeneficiaryListDetails],
        base_summary,
        sr_session: Session,
        bg_task_session: Session,
    ):
        household_summary = BeneficiaryListSummaryHouseholdModel(
            program_id=base_summary.program_id,
            program_mnemonic=base_summary.program_mnemonic,
            target_registry=base_summary.target_registry,
            beneficiary_list_id=base_summary.beneficiary_list_id,
            number_of_registrants=base_summary.number_of_registrants,
            date_created=base_summary.date_created,
        )

        registrant_ids = []
        for b_detail in beneficiary_list_details:
            registrant_ids.extend(
                r["registrant_id"] for r in (b_detail.registrant_details or [])
            )

        rows, sizes = build_intake_summary(sr_session, registrant_ids)
        household_summary.intake_summary = rows

        # Keep the numeric size columns filled too (member count per household).
        if sizes:
            arr = np.array(sizes)
            household_summary.household_size_mean = round(float(np.mean(arr)), 2)
            household_summary.household_size_q1 = round(float(np.percentile(arr, 25)), 2)
            household_summary.household_size_q2 = round(float(np.percentile(arr, 50)), 2)
            household_summary.household_size_q3 = round(float(np.percentile(arr, 75)), 2)

        bg_task_session.add(household_summary)

    def get_registrants_by_ids(
        self, registrant_ids: List, sr_session: Session
    ) -> List[G2PRegisterHousehold]:
        households = sr_session.query(G2PRegisterHousehold).filter(
            G2PRegisterHousehold.internal_record_id.in_(registrant_ids)
        )
        return list(households.yield_per(500))

    # =================================
    # Entitlement Celery Worker Methods
    # =================================
    def get_is_registant_entitled(
        self, registrant_id: str, sql_query: str, sr_session: Session
    ) -> bool:
        query_with_id = self.construct_get_is_registrant_entitled_sql_query(
            registrant_id, "household", sql_query
        )
        result = sr_session.execute(query_with_id).fetchone()
        return result is not None

    def get_entitlement_multiplier(
        self, multiplier: str, registrant_id: str, sr_session: Session
    ) -> int:
        if not multiplier or multiplier == "none":
            return 1

        sql_query = self.construct_multiplier_sql_query(multiplier, target_registry="household")
        params = {"registrant_id": registrant_id}
        result = sr_session.execute(sql_query, params).fetchone()
        return int(result[0]) if result and result[0] is not None else 1

    def compute_entitlement_statistics(
        self, beneficiary_list_id: str, bg_task_session: Session, sr_session: Session
    ):
        beneficiary_list_details = (
            bg_task_session.query(BeneficiaryListDetails)
            .filter_by(beneficiary_list_id=beneficiary_list_id)
            .all()
        )

        entitlements: dict[int, list[float]] = {}
        for detail in beneficiary_list_details:
            for reg in (detail.registrant_details or []):
                entitlement_dict = reg.get("entitlement", {})
                for b_id, val in entitlement_dict.items():
                    entitlements.setdefault(b_id, []).append(val)

        q1_dict = {}
        q2_dict = {}
        q3_dict = {}
        total_dict = {}
        average_dict = {}
        for b_id, values in entitlements.items():
            if values:
                arr = np.array(values)
                total_dict[b_id] = float(np.sum(arr))
                average_dict[b_id] = round(float(np.mean(arr)), 2)
                q1_dict[b_id] = round(float(np.percentile(arr, 25)), 2)
                q2_dict[b_id] = round(float(np.percentile(arr, 50)), 2)
                q3_dict[b_id] = round(float(np.percentile(arr, 75)), 2)

        bg_task_session.execute(
            update(BeneficiaryListSummaryHouseholdModel)
            .where(
                BeneficiaryListSummaryHouseholdModel.beneficiary_list_id
                == beneficiary_list_id
            )
            .values(
                total_disbursement_quantity=total_dict,
                average_entitlement_per_person=average_dict,
                entitlement_amount_q1=q1_dict,
                entitlement_amount_q2=q2_dict,
                entitlement_amount_q3=q3_dict,
            )
        )
