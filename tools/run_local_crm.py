"""Run the Entryx UI against an existing local Twenty and bridge data directory."""

import argparse
import os
import sys
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from dotenv import dotenv_values

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "bridge", type=Path, help="Local installation with .env and data/"
    )
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    home = args.bridge.resolve()
    data = home / "data"
    settings = dotenv_values(home / ".env")
    if urlparse(settings.get("TWENTY_URL") or "").hostname not in (
        "127.0.0.1",
        "localhost",
    ):
        parser.error("Expected local Twenty")
    if not (data / "bridge.db").is_file():
        parser.error("Existing local bridge database required")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "bridge"))
    os.environ.update({k: v for k, v in settings.items() if v is not None})
    os.environ.update(
        BRIDGE_DB=str(data / "bridge.db"),
        FILES_DIR=str(data / "files"),
        POLL_SECONDS="0",
        PUBLIC_URL=f"http://127.0.0.1:{args.port}",
    )
    local_key = dotenv_values(Path.home() / "pto" / ".env").get("SPECFLOW_API_KEY")
    if local_key:
        os.environ.update(
            SPECFLOW_API_KEY=local_key,
            SPECFLOW_BASE_URL="http://127.0.0.1:18003",
            CRM_LOCAL_COMPARE="1",
        )
    import time
    import httpx

    for attempt in range(90):
        try:
            response = httpx.get(
                settings["TWENTY_URL"] + "/rest/opportunities?limit=1",
                headers={"Authorization": "Bearer " + settings["TWENTY_API_KEY"]},
                timeout=4,
                trust_env=False,
            )
            if response.status_code in (401, 403):
                parser.error("Local Twenty API credentials rejected")
            if response.is_success:
                break
        except httpx.HTTPError:
            pass
        time.sleep(2)
    else:
        parser.error("Local Twenty not ready")
    os.environ["INSTALL_ENABLED"] = "1"
    uvicorn.run(
        "app:app", host="127.0.0.1", port=args.port, lifespan="off", access_log=False
    )
