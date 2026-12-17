"""Platform BFF for the isolated service API; no service data is written in the bridge."""
import json
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit
import httpx
from fastapi import HTTPException, Request
from fastapi.responses import FileResponse, Response
from service_access import identity, require_lead
from service_transport import Actor, MAX_BODY, checked_secret, sign

log=logging.getLogger('entryx.service.gateway')
ASSETS={'/service':'service.html','/service/business':'service-business.html','/service/report':'service-report.html',
        **{'/'+n:n for n in ['service-chat.js','service-ui.js','service-request-ui.js','service-refresh.js','service-workflow-ui.js','service.css','service-business.css','service-business.js']}}
CORE_FIELDS=('id','name','serviceHandoverDate','objectAddress','factory','brigadeName','customerContractNumber')

class RemoteBusiness:
    def __init__(self, gateway, crm):self.gateway,self.crm=gateway,crm
    def sync_core(self,deals):
        try:return self.gateway.internal('POST','/internal/core',{'items':[{k:d.get(k) for k in CORE_FIELDS} for d in deals]})['created']
        except HTTPException:
            log.warning('Service API unavailable: Core handover will retry on the next sync')
            return 0
    def alerts(self):
        try:return self.gateway.internal('GET','/internal/alerts')['items']
        except HTTPException:
            log.warning('Service API unavailable: service alerts cannot be loaded')
            return []

class ServiceGateway:
    configured=True
    def __init__(self,url,secret,transport=None,crm=None):
        parsed=urlsplit(url)
        if parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.username or parsed.query or parsed.fragment or parsed.path not in {'','/'}:
            raise ValueError('SERVICE_API_URL must be an HTTP(S) origin')
        self.url=url.rstrip('/');self.secret=checked_secret(secret);self.transport=transport
        self.business=RemoteBusiness(self,crm)
    def internal(self,method,path,body=None):
        content=json.dumps(body,ensure_ascii=False,separators=(',',':')).encode() if body is not None else b''
        request=httpx.Request(method,self.url+path,content=content,headers={'Content-Type':'application/json'})
        request.headers.update(sign(self.secret,method,request.url.raw_path.decode('ascii'),content))
        try:
            with httpx.Client(timeout=3,trust_env=False,transport=self.transport) as http:response=http.send(request)
            response.raise_for_status();return response.json()
        except (httpx.HTTPError,ValueError):
            raise HTTPException(503,'Сервис заявок временно недоступен') from None
    def call(self,method,table,*,params=None,body=None):
        if method!='GET' or table!='profiles':raise ValueError('Only the role catalog is exposed to Core')
        return self.internal('GET','/internal/profiles')['items']

    def report_data(self):
        """Read the existing lead endpoints for an already authorized admin report."""
        actor=Actor(login='entryx-report',name='EntryX',role='lead',is_admin=True,
                    active_role='service-lead').model_dump(mode='json')
        result=[]
        try:
            with httpx.Client(timeout=30,trust_env=False,transport=self.transport) as http:
                for path in ('/api/service/business/analytics', '/api/service/business/objects'):
                    request=httpx.Request('GET',self.url+path)
                    request.headers.update(sign(self.secret,'GET',path,b'',actor))
                    response=http.send(request)
                    response.raise_for_status()
                    result.append(response.json())
        except (httpx.HTTPError,ValueError):
            raise HTTPException(503,'Сервисная аналитика временно недоступна') from None
        return {'report':result[0], 'objects':result[1]['items']}

    async def forward(self,request,person):
        if len(request.headers.get('content-length','')) > 20:
            raise HTTPException(413,'Запрос слишком большой')
        chunks=[];size=0
        async for chunk in request.stream():
            size+=len(chunk)
            if size>MAX_BODY:raise HTTPException(413,'Запрос слишком большой')
            chunks.append(chunk)
        body=b''.join(chunks)
        actor=Actor(**person,is_admin=getattr(request.state,'agents',[]) is None,
                    active_role=getattr(request.state,'active_role',None)).model_dump(mode='json')
        target=request.scope.get('raw_path',request.url.path.encode()).decode('ascii')
        query=request.scope.get('query_string',b'').decode('ascii')
        if query:target+='?'+query
        headers={k:v for k,v in request.headers.items() if k.lower() in {'content-type','accept','range'}}
        outgoing=httpx.Request(request.method,self.url+target,headers=headers,content=body)
        outgoing.headers.update(sign(self.secret,request.method,outgoing.url.raw_path.decode('ascii'),body,actor))
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(120,connect=5),trust_env=False,follow_redirects=False,transport=self.transport) as http:
                response=await http.send(outgoing)
        except httpx.HTTPError:
            raise HTTPException(503,'Сервис заявок временно недоступен') from None
        allowed={'content-type','content-disposition','content-range','accept-ranges','etag','last-modified','location'}
        output={k:v for k,v in response.headers.items() if k.lower() in allowed};output['Cache-Control']='no-store'
        return Response(response.content,status_code=response.status_code,headers=output)

def configure_service_gateway(app,auth=None,crm=None):
    gateway=ServiceGateway(os.environ['SERVICE_API_URL'],os.getenv('SERVICE_API_SECRET',''),crm=crm)
    async def page(request:Request):
        person=identity(request,auth)
        if request.url.path=='/service/business':require_lead(person)
        response=FileResponse(Path(__file__).with_name('static')/ASSETS[request.url.path],headers={'Cache-Control':'no-store'})
        if selected:=getattr(request.state,'active_role',None):
            from role_navigation import ROLE_COOKIE
            response.set_cookie(ROLE_COOKIE,selected,httponly=True,samesite='lax',secure=request.url.scheme=='https' or request.headers.get('x-forwarded-proto')=='https',path='/')
        return response
    for path in ASSETS:app.add_api_route(path,page,methods=['GET'],include_in_schema=False)
    @app.api_route('/api/service/{path:path}',methods=['GET','POST','PATCH','PUT','DELETE'])
    async def service_proxy(path:str,request:Request):
        person=identity(request,auth)
        # The worker keeps only a Core snapshot; refresh it when the editor requests links.
        if path=='business/core-deals' and person['role']=='lead' and crm:
            from starlette.concurrency import run_in_threadpool
            from installation_switch import service_snapshot
            await run_in_threadpool(lambda: gateway.business.sync_core(service_snapshot(crm.list('opportunities'))))
        return await gateway.forward(request,person)
    return gateway
