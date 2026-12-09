"""Authenticated server-to-server transport. Browser-supplied identity is never trusted."""
import base64
import hashlib
import hmac
import json
import sqlite3
import time
from contextlib import contextmanager, closing
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

MAX_BODY = 32 * 1024 * 1024

@contextmanager
def database(path, timeout=20):
    # sqlite's own context manager commits but does not close the connection.
    with closing(sqlite3.connect(path, timeout=timeout)) as db:
        with db:
            yield db

class Actor(BaseModel):
    model_config = ConfigDict(extra='forbid')
    login: str = Field(min_length=1, max_length=160)
    name: str = Field(min_length=1, max_length=240)
    role: Literal['lead','technician']
    profile_id: UUID | None = None
    display_name: str = Field(default='', max_length=240)
    is_admin: bool = False
    active_role: str | None = Field(default=None, max_length=160)

    @model_validator(mode='after')
    def profile_required(self):
        if self.role == 'technician' and not self.profile_id:
            raise ValueError('A technician needs a profile')
        return self

def checked_secret(secret):
    if len(secret.encode()) < 32:
        raise ValueError('SERVICE_API_SECRET must contain at least 32 bytes')
    return secret

def target_of(request):
    path = request.scope.get('raw_path', request.url.path.encode()).decode('ascii')
    query = request.scope.get('query_string', b'').decode('ascii')
    return path + ('?'+query if query else '')

def digest(secret, method, target, body, stamp, nonce, actor):
    value='\n'.join(['entryx-service-v1',str(stamp),nonce,method.upper(),target,hashlib.sha256(body).hexdigest(),actor])
    return hmac.new(secret.encode(),value.encode(),hashlib.sha256).hexdigest()

def sign(secret, method, target, body=b'', actor=None, *, stamp=None, nonce=None):
    checked_secret(secret)
    stamp = str(int(time.time()) if stamp is None else stamp)
    nonce = str(uuid4()) if nonce is None else nonce
    encoded = base64.urlsafe_b64encode(json.dumps(actor,ensure_ascii=False,separators=(',',':')).encode()).decode() if actor is not None else ''
    return {'x-entryx-time':stamp,'x-entryx-id':nonce,'x-entryx-actor':encoded,
            'x-entryx-signature':digest(secret,method,target,body,stamp,nonce,encoded)}

class Verifier:
    def __init__(self, secret, path):
        self.secret=checked_secret(secret)
        self.path=Path(path);self.path.parent.mkdir(parents=True,exist_ok=True)
        with database(self.path) as db:
            db.execute('CREATE TABLE IF NOT EXISTS service_nonces(id TEXT PRIMARY KEY,expires INTEGER NOT NULL)')

    def verify(self, method, target, body, headers):
        try:
            stamp=headers['x-entryx-time'];nonce=headers['x-entryx-id'];encoded=headers.get('x-entryx-actor','')
            if abs(time.time()-int(stamp)) > 60 or len(encoded)>4096:
                raise ValueError()
            UUID(nonce)
            expected=digest(self.secret,method,target,body,stamp,nonce,encoded)
            if not hmac.compare_digest(expected,headers['x-entryx-signature']):raise ValueError()
            actor=Actor.model_validate(json.loads(base64.urlsafe_b64decode(encoded))) if encoded else None
        except (KeyError,ValueError,TypeError):
            raise HTTPException(401,'Invalid service authentication') from None
        try:
            with database(self.path,timeout=10) as db:
                db.execute('DELETE FROM service_nonces WHERE expires<?',[int(time.time())])
                db.execute('INSERT INTO service_nonces VALUES(?,?)',[nonce,int(time.time())+120])
        except sqlite3.IntegrityError:
            raise HTTPException(401,'Service request already used') from None
        return actor
