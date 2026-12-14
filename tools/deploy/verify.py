"""Production readiness check. Do not print credentials, cookies or business data."""
from pathlib import Path
import sys

import httpx
from dotenv import dotenv_values

values = dotenv_values(Path('/srv/entryx/bridge/.env'))
with httpx.Client(base_url='http://127.0.0.1:8787', timeout=12) as client:
    assert client.get('/health').json() == {'ok': True}
    login = client.post('/api/login', json={'login': values['APP_ADMIN_LOGIN'], 'password': values['APP_ADMIN_PASSWORD']})
    assert login.status_code == 200, 'Application login failed'
    for path in ('/api/agents', '/api/me?agent=manager', '/api/inbox?agent=manager', '/api/tracker'):
        response = client.get(path)
        assert response.status_code == 200, f'Application endpoint failed: {path}'
    response = client.get('/api/tracker').json()
    assert response.get('crm_url', '').startswith('https://'), 'Public CRM URL must use HTTPS'
    if values.get('SERVICE_API_URL'):
        service = client.get('/api/service/config?agent=service-lead')
        assert service.status_code == 200, 'Service API configuration failed'
        details = service.json()
        assert details.get('source') == 'entryx' and not details.get('read_only'), 'Native service API is not writable'
        listing = client.get('/api/service/requests?status=all&limit=1&agent=service-lead')
        assert listing.status_code == 200, 'Native service request read failed'
print('Application health, session and CRM reads: OK')
