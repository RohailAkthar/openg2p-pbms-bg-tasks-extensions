from typing import Optional

from .registry import G2PRegistryPayload


class G2PRegisterHouseholdPayload(G2PRegistryPayload):
    functional_record_id: Optional[str] = None
    link_foundational_id: Optional[str] = None
    household_head_name: Optional[str] = None
    headship_type: Optional[str] = None
    size_total: Optional[int] = None
    region: Optional[str] = None
    district: Optional[str] = None
    ward: Optional[str] = None
    contact_number: Optional[str] = None
    family_monthly_income: Optional[float] = None
    pregnant_member_present: Optional[bool] = None
    # NSR intake form fields shown in the PBMS beneficiary table
    community: Optional[str] = None
    hhaddress: Optional[str] = None
    survey_sponsor: Optional[str] = None
    enumerator: Optional[str] = None
    # Entitlement per benefit code id for this list (disbursement lists), e.g. {"7": 25000}
    entitlement: Optional[dict] = None
    # Household geo-coordinates (NSR latitude/longitude, else the first two numbers of `gps`), for the PBMS
    # Analytics state map, rounded to 2 decimals (~1.1 km). Not shown in the beneficiary table.
    latitude: Optional[float] = None
    longitude: Optional[float] = None


