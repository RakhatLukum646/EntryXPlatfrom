"""Private filesystem objects addressed by bucket/key; keys never become OS paths."""
import hashlib
import re
from pathlib import Path
from urllib.parse import unquote
from fastapi import HTTPException

class PrivateFiles:
    def __init__(self, root):
        self.root=Path(root).resolve()
        self.root.mkdir(parents=True,exist_ok=True)

    def path(self,bucket,key):
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,100}',bucket) or not key or len(key)>4096 or '\x00' in key:
            raise HTTPException(422,'Некорректный адрес файла')
        digest=hashlib.sha256((bucket+'\x00'+key).encode('utf-8')).hexdigest()
        path=self.root/'objects'/digest[:2]/digest
        if not path.resolve().is_relative_to(self.root):raise HTTPException(422,'Некорректный путь файла')
        return path

    def storage(self,method,path,*,body=None,content=None,headers=None):
        if method=='POST' and path.startswith('object/request-media/'):
            target=self.path('request-media',unquote(path.removeprefix('object/request-media/')))
            target.parent.mkdir(parents=True,exist_ok=True)
            try:
                with target.open('xb') as stream:stream.write(content or b'')
            except FileExistsError:raise HTTPException(409,'Файл уже существует') from None
            return {'saved':True}
        if method=='DELETE' and path=='object/request-media':
            for key in (body or {}).get('prefixes',[]):self.path('request-media',key).unlink(missing_ok=True)
            return {}
        raise HTTPException(422,'Файл открывается через карточку заявки')
