from openg2p_bg_task_models.models import BeneficiaryListSummary
from sqlalchemy import JSON, Float, Integer
from sqlalchemy.orm import mapped_column


class BeneficiaryListSummaryHousehold(BeneficiaryListSummary):
    __tablename__ = "beneficiary_list_summary_household"

    # Household Size Distribution
    household_size_mean = mapped_column(Float, nullable=True, default=0)
    household_size_q1 = mapped_column(Float, nullable=True, default=0)
    household_size_q2 = mapped_column(Float, nullable=True, default=0)
    household_size_q3 = mapped_column(Float, nullable=True, default=0)

    # Overcrowding Index (not captured by the intake form; kept so the existing table still matches)
    overcrowding_mean = mapped_column(Float, nullable=True, default=0)

    # Intake-form summary: ordered "row name -> text" pairs shown on the Statistics tab.
    # NOTE: existing databases need  ALTER TABLE beneficiary_list_summary_household
    #       ADD COLUMN IF NOT EXISTS intake_summary JSON;
    intake_summary = mapped_column(JSON, nullable=True)

    # Entitlement Distribution
    entitlement_amount_q1 = mapped_column(JSON, nullable=True)
    entitlement_amount_q2 = mapped_column(JSON, nullable=True)
    entitlement_amount_q3 = mapped_column(JSON, nullable=True)
