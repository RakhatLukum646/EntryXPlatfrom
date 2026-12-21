from datetime import datetime, timedelta, timezone
import sys
from pathlib import Path
import unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from engine import Store
from installations import configure_installations
from installation_flow import FINAL, PRE

def exercise(client,key,full=True,training=True,assets=None,thread=False):
    path='/api/installation/'+key
    today=datetime.now(timezone(timedelta(hours=5))).date()
    day=str(today)
    def read():
        r=client.get(path+'/flow')
        assert r.status_code==200,r.status_code
        return r.json()
    flow=read()
    assert len(flow['titles'])==19
    assert flow['state']['version']==0
    version=0
    def action(op,fail=False,**data):
        nonlocal version
        r=client.post(path+'/flow',json={'version':version,'action':op,'data':data})
        assert r.status_code==(422 if fail else 200),(op,r.status_code,r.text[:220])
        if not fail:
            version+=1
            assert r.json()['version']==version
    def upload(k,door=''):
        ext,content=(assets or {}).get(k,('pdf',b'%PDF-1.5 '+k.encode()))
        r=client.post(path+'/files',params={'kind':k,'day':day,'door':door},files={'file':('install_'+k+'.'+ext,content)})
        assert r.status_code==200 and r.json()['synced'],(k,r.status_code,r.text[:160])
        assert client.get('/files/'+r.json()['id']).content==content
        return r.json()['id']
    action('layout',doors='201\n202',hardware=2,crew='Учебная бригада',checked=True)
    if flow['state'].get('manual'):
        action('start',ready=True)
        upload('safety')
        action('brief',safety=True)
        action('meet',fail=True,itr='ИТР',project=False)
        upload('project')
        action('meet',itr='ИТР',project=True)
        action('verify',fail=True,received=1,fittings=2,intact=True)
        action('verify',received=2,fittings=2,intact=True)
        upload('handover')
        action('transfer',accepted=True)
        assert 'day' not in read()['ops']
        action('defect',fail=True,door='201',day=day)
        for k in ['door','defect','label']: upload(k,'201')
        action('defect',door='201',day=day)
        ticket=str(version)
        action('send_claim',ticket=ticket,sent=True)
        action('claim',ticket=ticket,sent=True,reply='Скидка')
        action('schedule',door='201',day=day)
        upload('commission','201')
        action('commission',ticket=str(version),participants='Заказчик, надзор, СБ',signed=True)
        upload('last')
        action('lift',fail=True,day=day,number=2,itrSign=False,visa=True,reasons=True)
        action('lift',day=day,number=2,itrSign=True,visa=True,reasons=True)
        for k in ['hidden','scheme','avr','balance']: upload(k)
        action('submit',ks2=False)
        action('invoice',sent_invoice=True)
        action('terms',amount=200000,paid=100000,years=2,rate=3,due=str(today+timedelta(days=730)),sla=7,
               factory='Завод',crew='Бригада',contract='А1',builder='Заказчик',address='Адрес',product='Двери')
        assets.update({k:('pdf',b'%PDF-1.5 signed '+k.encode()) for k in FINAL})
        review={k:dict(id=upload(k),date=day,qty=2,amount=200000,seal=True,signature=True) for k in FINAL}
        action('sign',signed=True)
        action('finish',fail=True,day=day,review={})
        action('finish',day=day,review=review)
        assert read()['state']['stage']==8
        assert read()['delivery']
        return
    start=dict(advance=True,register=True,ready=True)
    if training:
        action('start',fail=True,**start)
        action('training',ready=True)
    action('start',**start)
    upload('safety')
    if thread:
        assert read()['sequence']==['brief']
        action('brief',safety=True)
        action('meet',itr='Учебный ИТР',project=False)
        action('shortage',reason='Не хватает ручек')
        assert read()['sequence']==['resolve']
        action('verify',fail=True,received=2,fittings=2,intact=True)
        action('resolve',comment='Нашлись на складе')
        action('verify',received=2,fittings=2,intact=True)
    else:
        action('first',itr='Учебный ИТР',safety=True,project=False)
    upload('handover')
    if thread:
        action('transfer',accepted=True)
        assert read()['sequence']==['supply']
        action('day',fail=True,day=day,plan={'201':'✓','202':'✓'})
        c=client.post(path+'/files',params=dict(day=day,kind='issue'),files={'file':('stock.pdf',b'%PDF-1.5 stock')})
        assert c.status_code==200
        action('supply',day=day)
        action('message',comment='Смена начата')
        assert read()['sequence']==['day']
    else:
        action('accept',fail=True,received=2,fittings=1,accepted=True)
        action('accept',received=2,fittings=2,accepted=True)
    if not full:
        action('defect',fail=True,day=day,door='201')
        action('request',fail=True,item='Ручка',qty=1,need=day,move=False)
        action('request',item='Ручка',qty=1,need=str(today+timedelta(days=2)),move=False)
        ticket=str(version)
        action('route',ticket=ticket)
        upload('issue')
        action('issue',ticket=ticket,day=day)
        action('schedule',door='201',day=day)
        ticket=str(version)
        upload('commission','201')
        action('commission',ticket=ticket,participants='Заказчик, надзор, СБ',signed=True)
        if assets:
            for k in ('door','defect','label'):upload(k,'201')
            action('defect',door='201',day=day)
            action('claim',ticket=str(version),sent=True,reply='Скидка')
    action('day',day=day,plan={'201':'✓','202':'✓' if full else 'Проём не готов'})
    action('lift',fail=True,lifted=True)
    upload('daily')
    checks=dict(day=day,number=2 if full else 1,visa=True,reasons=True,included=True)
    action('daily',fail=True,itrSign=False,**checks)
    if not training:return
    action('daily',itrSign=True,**checks)
    action('pack',packed=True)
    if full:
        action('lift',lifted=True)
        review={k:dict(id=upload(k),date=day,qty=2,amount=200000,seal=True,signature=True) for k in FINAL}
        action('submit',ks2=False)
        if thread:
            upload('balance')
            assert read()['sequence']==['invoice']
            action('invoice',sent_invoice=True)
            assert read()['sequence']==['terms']
        action('terms',amount=200000,paid=100000,years=2,rate=3,due=str(today+timedelta(days=730)),sla=7,
               factory='Учебный завод',crew='Учебная бригада',contract='ДЕМО')
        action('sign',signed=True)
        action('finish',fail=True,day=day,review={})
        action('finish',day=day,review=review)
        action('service',checked=True,zip='Учебная приёмка ЗИП')
    else:
        action('lift',fail=True,lifted=True)
    current=read()
    assert len(current['feed'])==version
    assert current['state']['stage']==(8 if full else 5)
    print(key,version,current['state']['stage'])

class FlowTests(unittest.TestCase):
    def test_manual_daily(self):
        from installation_flow import change, allowed
        from fastapi import HTTPException
        self.assertFalse(allowed('override',{},True,None,False))
        self.assertFalse(allowed('override',{},False,['manager'],False))
        self.assertTrue(allowed('override',{},False,['rukovoditel'],False))
        s=dict(manual=True,stage=5,days={'2026-12-14':{'due':'2026-12-15'}},
               pending='2026-12-14',doors=['1','2'],used=[],tickets={})
        data=dict(day=s['pending'],number=1,itrSign=True,visa=True,reasons=True)
        files=[dict(kind='install_'+k,id=k,day=s['pending'],synced=True) for k in ('daily','photo1','photo2')]
        def submit(f):
            change(s,'daily',data,{},f,datetime(2026,12,15).date(),False)
        with self.assertRaises(HTTPException): submit(files[:2])
        submit(files)
        self.assertEqual(s['pending'],'2026-12-15')
        self.assertEqual(s['days'][s['pending']]['due'],'2026-12-17')

    def test_routes(self):
        with TemporaryDirectory() as folder:
            root=Path(folder)
            store=Store(root/'db')
            try:
                app=FastAPI()
                crm=Mock()
                crm.attach.return_value={'id':'ok'}
                crm.get.side_effect=lambda _,k:dict(id=k,name='ДЕМО ЖК-'+k if k!='real' else 'ЖК',stage='OPLACHENO' if k=='real' else 'PODGOTOVKA')
                @app.middleware('http')
                async def user(request:Request,call):
                    request.state.user='test'
                    request.state.agents=None
                    return await call(request)
                configure_installations(app,crm,SimpleNamespace(store=store),root)
                from fastapi.responses import FileResponse
                @app.get('/files/{key}')
                def file(key:str):
                    d=store.doc(key)
                    return FileResponse(root/d['deal_id']/(key+'_'+d['name']))
                with TestClient(app) as c:
                    exercise(c,'one')
                    exercise(c,'thread',thread=True)
                    exercise(c,'two',False,assets={'label':('mp4',b'0000ftypisom'),'door':('jpg',bytes.fromhex('ffd8ff')),'defect':('jpg',bytes.fromhex('ffd8ff01'))})
                    for k in PRE:
                        if k!='install_hardware':store.add_doc(k,'real','',k,'test.pdf',3,'alex')
                    c.post('/api/installation/real/files',params=dict(day='2026-01-01',kind='hardware'),files={'file':('test.pdf',b'%PDF-1.5')})
                    exercise(c,'real',training=False)
                    crm.update.assert_not_called()
                    from unittest.mock import patch
                    with patch.dict('os.environ',INSTALL_ENABLED='1'):
                        crm.get.side_effect=lambda _,k:dict(id=k,name='ДЕМО ЖК-проверка',stage='OPLACHENO')
                        for k in PRE:
                            if k!='install_hardware':store.add_doc('m'+k,'12345678-1234-4234-8234-123456789012','',k,'test.pdf',3,'alex')
                        c.post('/api/installation/12345678-1234-4234-8234-123456789012/files',params=dict(day='2026-01-01',kind='hardware'),files={'file':('test.pdf',b'%PDF-1.5')})
                        exercise(c,'12345678-1234-4234-8234-123456789012',assets={'label':('mp4',b'0000ftypisom'),'door':('jpg',bytes.fromhex('ffd8ff')),'defect':('jpg',bytes.fromhex('ffd8ff01'))})
            finally:
                store.db.close()
