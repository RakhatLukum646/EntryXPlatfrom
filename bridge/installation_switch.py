"""Only the standalone installation workflow. Supply steps 2.1 remain live."""
import os
ENABLED = os.getenv("INSTALL_ENABLED") == "1"


def service_snapshot(deals):
    if ENABLED:
        return deals
    return [{k: v for k, v in deal.items() if k != "serviceHandoverDate"} for deal in deals]
