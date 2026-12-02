"""Create only the isolated Gemini transcription chatflow; keep existing role agents unchanged."""
import argparse
from datetime import datetime, timezone
from pathlib import Path
import re

from dify_setup import ACC, BRIDGE_ENV, Console, ROOT, ensure_app


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dsl', type=Path, default=ROOT / 'dify-apps/voice/entryx-voice-transcribe.yml')
    parser.add_argument('--overwrite', action='store_true', help='Update the isolated transcription app only')
    args = parser.parse_args()
    if args.dsl.stem != 'entryx-voice-transcribe':
        raise SystemExit('Use the dedicated entryx-voice-transcribe DSL.')
    console = Console(ACC['DIFY_URL'], ACC['DIFY_EMAIL'], ACC['DIFY_PASSWORD'])
    apps = console.req('GET', '/apps', params={'page': 1, 'limit': 100})['data']
    existing = {app['name']: app['id'] for app in apps if app['mode'] == 'advanced-chat'}
    app_id, key = ensure_app(console, args.dsl, existing, args.overwrite)
    if not key:
        raise SystemExit('Dify did not return an app API key.')
    backup = ROOT / '.secrets/voice-setup'
    backup.mkdir(parents=True, exist_ok=True)
    text = BRIDGE_ENV.read_text(encoding='utf-8')
    path = backup / ('bridge.env.before-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S'))
    path.write_text(text, encoding='utf-8'); path.chmod(0o600)
    entry = 'DIFY_STT_KEY=' + key
    text = re.sub(r'^DIFY_STT_KEY=.*$', lambda _: entry, text, flags=re.M) if re.search(r'^DIFY_STT_KEY=', text, re.M) else text.rstrip() + '\n' + entry + '\n'
    BRIDGE_ENV.write_text(text, encoding='utf-8')
    print(f'Transcription app ready: {app_id}. DIFY_STT_KEY saved server-side; recreate bridge after deploying code.')


if __name__ == '__main__':
    main()
