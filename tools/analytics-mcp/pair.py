"""Run separately, never from MCP. No credentials in Claude settings."""
import argparse
import getpass
import os
from datetime import datetime, timezone
from pathlib import Path

import httpx
import win32crypt

ROOT = 'https://85.202.192.44:9443'
HOME = Path(os.environ['LOCALAPPDATA'])/'Entryx'/'analytics-mcp'


def protect(token):
    HOME.mkdir(parents=True,exist_ok=True)
    target=HOME/'reader.dpapi'
    tmp=target.with_suffix('.tmp')
    tmp.write_bytes(win32crypt.CryptProtectData(token.encode('ascii'),'Entryx Analytics',None,None,None,1))
    tmp.replace(target)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--revoke',action='store_true')
    args=parser.parse_args()
    with httpx.Client(base_url=ROOT,trust_env=False,timeout=30) as client:
        client.post('/api/login',json={'login':input('Логин администратора: '),
                                      'password':getpass.getpass('Пароль: ')}).raise_for_status()
        try:
            if args.revoke:
                client.delete('/api/analytics-reader/key').raise_for_status()
                (HOME/'reader.dpapi').unlink(missing_ok=True)
                return
            key=client.post('/api/analytics-reader/key').raise_for_status().json()
            protect(key['token'])
            print('Доступ до',datetime.fromtimestamp(key['expires'],timezone.utc).date())
        finally:
            client.post('/api/logout')


if __name__=='__main__':
    main()
