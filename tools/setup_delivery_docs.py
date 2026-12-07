"""Import/publish only the delivery document workflow and save its server-side key."""
import argparse
from pathlib import Path
from dotenv import set_key
from dify_setup import ACC, BRIDGE_ENV, Console, ROOT, ensure_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=BRIDGE_ENV)
    parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    console = Console(ACC["DIFY_URL"], ACC["DIFY_EMAIL"], ACC["DIFY_PASSWORD"])
    apps = console.req("GET", "/apps", params={"page": 1, "limit": 100})["data"]
    existing = {a["name"]: a["id"] for a in apps if a["mode"] == "workflow"}
    _, key = ensure_app(console, ROOT / "dify-apps/doc-delivery.yml", existing, args.overwrite)
    if not key:
        raise SystemExit("Dify did not return an app API key")
    args.env_file.parent.mkdir(parents=True, exist_ok=True)
    args.env_file.touch(exist_ok=True)
    set_key(str(args.env_file), "DIFY_KEY_DOC_DELIVERY", key)
    print("Delivery document workflow is ready; key saved server-side.")


if __name__ == "__main__":
    main()
