from typing import Optional

from pydantic import BaseModel, ConfigDict

from .beneficiary_list_summary import BeneficiaryListSummaryPayload


class BeneficiaryListSummaryHousehold(BaseModel):
    """Registry summary for a household list.

    The statistics rows (households, total_members, female_members, ...) are not
    declared fields: they are passed as extra keys so the list of rows can change
    without a schema change. Odoo shows every key as one row.
    """

    model_config = ConfigDict(extra="allow")

    entitlement_amount_q1: Optional[dict] = None
    entitlement_amount_q2: Optional[dict] = None
    entitlement_amount_q3: Optional[dict] = None


class BeneficiaryListSummaryHouseholdPayload(BeneficiaryListSummaryPayload):
    registry_summary: BeneficiaryListSummaryHousehold
