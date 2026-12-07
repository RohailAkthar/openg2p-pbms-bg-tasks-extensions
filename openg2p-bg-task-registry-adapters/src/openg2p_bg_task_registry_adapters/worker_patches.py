"""
Nigeria fixes for the upstream OpenG2P bg-task worker, applied from this adapters package because the worker
package itself cannot be edited for now.

Target: openg2p_bg_task_celery_workers.tasks.beneficiary_list_worker.construct_disbursement_sql_query (v3.1.0)

Upstream bugs fixed:
  1. Registrant IDs of the approved enrolment list are read batch by batch (one BeneficiaryListDetails row per
     `batch_size`, default 2000) but the loop REASSIGNS instead of extending, so only the LAST batch reached the
     disbursement list. Everyone in the earlier batches was silently dropped.
  2. With no approved enrolment list the loop iterated over None and crashed with an unclear TypeError.
  3. An empty registrant list made construct_priority_query() skip its IN (...) filter, i.e. the disbursement
     would include everyone matching the priority rules, bypassing enrolment.
  4. The "latest approved enrolment list" was picked without checking that its generation finished; a list that
     was still processing or had failed (0 registrants) could be used. Now only lists whose
     eligibility_process_status is 'complete' are considered.

Target: openg2p_bg_task_celery_workers.tasks.disbursement_worker (v3.1.0, still present on develop)

Upstream bug fixed:
  5. disbursement_worker looks up the cycle mnemonic with
     G2PDisbursementCycle.id == disbursement_batch.disbursement_cycle_id, but disbursement_batch stores the
     cycle id as VARCHAR ('16') while g2p_disbursement_cycle.id is INTEGER. Postgres rejects
     "integer = character varying", so EVERY disbursement batch failed before reaching the G2P Bridge.
     The worker module's G2PDisbursementCycle global is replaced by a proxy whose `id` is cast to VARCHAR;
     every other attribute is the real model's.

Unchanged on purpose: when the disbursement cycle has NO priority rules the worker still falls back to the
program's eligibility rules (upstream behaviour).

How it is applied: the worker imports this package at the top of beneficiary_list_worker.py, i.e. before that
module has defined its functions, so the replacement is installed from Celery's worker start-up signals (by then
every task module is loaded). The worker resolves the function from its module globals at call time, so the
replacement is used for every task. In images without Celery / the worker package (API, producers) this module
does nothing.
"""

import json
import logging

_logger = logging.getLogger(__name__)

_TARGET_MODULE = "openg2p_bg_task_celery_workers.tasks.beneficiary_list_worker"
_TARGET_FUNCTION = "construct_disbursement_sql_query"
_PATCH_MARKER = "_nsipa_patched"


def _nsipa_construct_disbursement_sql_query(pbms_session, bg_task_session, beneficiary_list):
    import importlib

    worker = importlib.import_module(_TARGET_MODULE)
    select = worker.select
    G2PBeneficiaryList = worker.G2PBeneficiaryList
    G2PPriorityRuleDefinition = worker.G2PPriorityRuleDefinition
    BeneficiaryListDetails = worker.BeneficiaryListDetails
    ListStageEnum = worker.ListStageEnum
    ListWorkflowStatusEnum = worker.ListWorkflowStatusEnum
    StatusEnum = worker.StatusEnum

    # Priority rules of this disbursement cycle. Without any, keep the upstream fallback (eligibility rules).
    sql_queries = (
        pbms_session.execute(
            select(G2PPriorityRuleDefinition.sql_query).where(
                G2PPriorityRuleDefinition.disbursement_cycle_id == beneficiary_list.disbursement_cycle_id
            )
        )
        .scalars()
        .all()
    )
    if not sql_queries:
        return worker.construct_enrollment_sql_query(pbms_session, beneficiary_list)

    # Latest APPROVED FINAL ENROLMENT list of the program whose generation has COMPLETED (fix 4).
    latest = (
        pbms_session.query(G2PBeneficiaryList.beneficiary_list_id)
        .filter(
            G2PBeneficiaryList.program_id == beneficiary_list.program_id,
            G2PBeneficiaryList.list_stage == ListStageEnum.ENROLLMENT.value,
            G2PBeneficiaryList.list_workflow_status == ListWorkflowStatusEnum.APPROVED_FINAL_ENROLMENT.value,
            G2PBeneficiaryList.eligibility_process_status == StatusEnum.complete.value,
        )
        .order_by(G2PBeneficiaryList.creation_date.desc())
        .first()
    )
    if not latest:
        # Fix 2: clear error instead of TypeError. The worker records it in eligibility_latest_error_code.
        raise Exception(
            "No approved enrolment list with completed generation found for program id %s; "
            "cannot build the disbursement list." % beneficiary_list.program_id
        )
    enrolment_list_id = latest[0]

    registrant_details_rows = (
        bg_task_session.execute(
            select(BeneficiaryListDetails.registrant_details).where(
                BeneficiaryListDetails.beneficiary_list_id == enrolment_list_id
            )
        )
        .scalars()
        .all()
    )

    # Fix 1: collect the registrants of EVERY batch row (upstream kept only the last one).
    registrant_ids = []
    for registrant_details in registrant_details_rows:
        if not registrant_details:
            continue
        if isinstance(registrant_details, str):
            registrant_details = json.loads(registrant_details)
        registrant_ids.extend(registrant["registrant_id"] for registrant in registrant_details)

    if not registrant_ids:
        # Fix 3: never fall through to an unfiltered priority query.
        raise Exception(
            "Approved enrolment list %s has no registrants; refusing to build an unfiltered disbursement list."
            % enrolment_list_id
        )

    _logger.info(
        "NSIPA patch: disbursement list %s uses %s registrants from %s batch row(s) of enrolment list %s",
        beneficiary_list.id,
        len(registrant_ids),
        len(registrant_details_rows),
        enrolment_list_id,
    )
    return worker.construct_priority_query(sql_queries, registrant_ids)


_DISBURSEMENT_MODULE = "openg2p_bg_task_celery_workers.tasks.disbursement_worker"


class _CycleIdAsStringProxy:
    """Stands in for G2PDisbursementCycle in disbursement_worker: `id` compares as VARCHAR (fix 5)."""

    def __init__(self, model):
        from sqlalchemy import String, cast

        self._model = model
        self.id = cast(model.id, String)

    def __getattr__(self, name):
        return getattr(self._model, name)


def _apply_disbursement_cycle_patch():
    try:
        import importlib

        worker = importlib.import_module(_DISBURSEMENT_MODULE)
    except ImportError:
        return False
    except Exception:  # noqa: BLE001
        _logger.exception("NSIPA patch: could not import %s", _DISBURSEMENT_MODULE)
        return False

    current = getattr(worker, "G2PDisbursementCycle", None)
    if current is None:
        _logger.error("NSIPA patch NOT applied: %s.G2PDisbursementCycle not found", _DISBURSEMENT_MODULE)
        return False
    if isinstance(current, _CycleIdAsStringProxy):
        return True
    worker.G2PDisbursementCycle = _CycleIdAsStringProxy(current)
    _logger.warning("NSIPA patch applied: %s.G2PDisbursementCycle.id cast to VARCHAR", _DISBURSEMENT_MODULE)
    return True


def apply_worker_patches(**_kwargs):
    """Install the replacements into the worker modules. Idempotent; never raises."""
    _apply_disbursement_cycle_patch()
    try:
        import importlib

        worker = importlib.import_module(_TARGET_MODULE)
    except ImportError:
        return False  # not running inside the bg-task worker image
    except Exception:  # noqa: BLE001 - must never stop the worker from starting
        _logger.exception("NSIPA patch: could not import %s", _TARGET_MODULE)
        return False

    current = getattr(worker, _TARGET_FUNCTION, None)
    if current is None:
        _logger.error(
            "NSIPA patch NOT applied: %s.%s not found (worker version changed?)", _TARGET_MODULE, _TARGET_FUNCTION
        )
        return False
    if getattr(current, _PATCH_MARKER, False):
        return True
    setattr(_nsipa_construct_disbursement_sql_query, _PATCH_MARKER, True)
    setattr(worker, _TARGET_FUNCTION, _nsipa_construct_disbursement_sql_query)
    _logger.warning("NSIPA patch applied: %s.%s", _TARGET_MODULE, _TARGET_FUNCTION)
    return True


def register():
    """Hook the patch into Celery worker start-up. Module-level receivers (Celery keeps weak references)."""
    try:
        from celery.signals import worker_init, worker_process_init, worker_ready
    except ImportError:
        return
    worker_init.connect(apply_worker_patches, weak=False)  # main process, after task modules are loaded
    worker_process_init.connect(apply_worker_patches, weak=False)  # each prefork child
    worker_ready.connect(apply_worker_patches, weak=False)  # solo / threads pools
