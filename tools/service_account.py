"""Create/update a named service account; run locally or on the hosting machine."""
import argparse
import getpass
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'bridge'))
from service_accounts import password_hash, load_accounts

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--file', type=Path, required=True)
parser.add_argument('--login', required=True)
parser.add_argument('--name', required=True)
parser.add_argument('--role', choices=['lead', 'technician'], required=True)
parser.add_argument('--profile-id', help='UUID исполнителя profiles DoorApp (обязателен сервиснику)')
args = parser.parse_args()
password = getpass.getpass('Пароль нового аккаунта (не отображается): ')
if len(password) < 8 or password != getpass.getpass('Повторите пароль: '):
    raise SystemExit('Пароли должны совпадать и содержать минимум 8 символов')
data = json.loads(args.file.read_text(encoding='utf-8-sig')) if args.file.exists() else {'users': []}
record = {'login': args.login, 'name': args.name, 'role': args.role, 'profile_id': args.profile_id,
          'password_hash': password_hash(password)}
data['users'] = [r for r in data['users'] if r['login'] != args.login] + [record]
args.file.parent.mkdir(parents=True, exist_ok=True)
temporary = args.file.with_suffix('.tmp')
try:
    fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    load_accounts(temporary)  # Validate roles, IDs and duplicates before replacing the live file.
    os.replace(temporary, args.file)
finally:
    if temporary.exists():
        temporary.unlink()
print('Аккаунт сохранён. Перезапустите bridge для применения.')
