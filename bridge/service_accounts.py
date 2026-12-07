"""Optional named service accounts. Passwords are salted PBKDF2 hashes on disk."""
import hashlib
import hmac
import json
import secrets
from pathlib import Path
from uuid import UUID


def password_hash(password):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 200_000).hex()
    return f'pbkdf2_sha256$200000${salt}${digest}'


def check_password(password, encoded):
    try:
        algorithm, rounds, salt, expected = encoded.split('$')
        if algorithm != 'pbkdf2_sha256' or int(rounds) != 200_000:
            return False
        digest = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), int(rounds)).hex()
        return hmac.compare_digest(digest, expected)
    except (ValueError, TypeError):
        return False


def load_accounts(path):
    if not path or not Path(path).exists():
        return {}
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    users = {}
    for user in data.get('users', []):
        login = user['login'].strip()
        if not login or any(c in login for c in '|\r\n') or login in users:
            raise ValueError('Некорректный или повторяющийся логин сервиса')
        if user.get('role') not in {'lead', 'technician'}:
            raise ValueError('Некорректная роль сервиса')
        profile_id = str(UUID(user['profile_id'])) if user['role'] == 'technician' else None
        encoded = user['password_hash']
        if not encoded.startswith('pbkdf2_sha256$200000$'):
            raise ValueError('Требуется хеш пароля сервиса')
        users[login] = {'encoded_password': encoded, 'name': user.get('name') or login,
                        'agents': [], 'service_role': user['role'], 'profile_id': profile_id}
    return users
