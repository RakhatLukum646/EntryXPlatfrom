"""Import/publish only the service assistant and save its app key server-side."""
import argparse
from pathlib import Path

from dotenv import set_key
from dify_setup import ACC, BRIDGE_ENV, Console, ROOT, ensure_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path, default=BRIDGE_ENV)
    parser.add_argument('--overwrite', action='store_true', help='Update the isolated service assistant only')
    args = parser.parse_args()
    console = Console(ACC['DIFY_URL'], ACC['DIFY_EMAIL'], ACC['DIFY_PASSWORD'])
    apps = console.req('GET', '/apps', params={'page': 1, 'limit': 100})['data']
    existing = {a['name']: a['id'] for a in apps if a['mode'] == 'advanced-chat'}
    app_id, key = ensure_app(console, ROOT / 'dify-apps/service/entryx-service-assistant.yml', existing, args.overwrite)
    if not key:
        raise SystemExit('Dify did not return an app API key')
    args.env_file.parent.mkdir(parents=True, exist_ok=True)
    args.env_file.touch(exist_ok=True)
    set_key(str(args.env_file), 'DIFY_SERVICE_KEY', key)
    print(f'Service assistant ready: {app_id}. App key saved to {args.env_file}; existing role agents unchanged.')


if __name__ == '__main__':
    main()
