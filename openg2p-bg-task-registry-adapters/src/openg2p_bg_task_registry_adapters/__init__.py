__version__ = "3.1.0"

# Nigeria fixes for the upstream bg-task worker (see worker_patches.py). No-op outside the worker image.
try:
    from .worker_patches import register as _nsipa_register_worker_patches

    _nsipa_register_worker_patches()
except Exception:  # noqa: BLE001 - never break importing the adapters
    pass
