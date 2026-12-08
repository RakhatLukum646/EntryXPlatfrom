"""A suggestion can identify an owned request; only a human can attach and submit evidence."""
import json,re
from pathlib import Path
from fastapi import HTTPException,Request
from fastapi.responses import FileResponse
from pydantic import BaseModel,Field

class ReportDraftQuestion(BaseModel):
    text:str=Field(min_length=1,max_length=4000)
    filenames:list[str]=Field(default_factory=list,max_length=8)

def suggest_report(bot,person,candidates,text,filenames):
    safe=[{'id':r['id'],'complex':(r.get('complex') or {}).get('name') or '', 'address':r.get('address') or '',
           'apartment':(r.get('apartment') or {}).get('number') or '', 'problem':r.get('problem') or r.get('work_detail') or ''} for r in candidates]
    allowed={r['id'] for r in safe}
    selected=None;method='choose'
    # An exact ID is an explicit choice by the reporting employee.
    ids=[identifier for identifier in allowed if identifier in text]
    if len(ids)==1:selected=ids[0];method='explicit'
    elif bot.configured and safe:
        question=('Нужно предложить привязку отчёта к одной из разрешённых заявок. Ничего не создавать и не закрывать. '
            'В поле answer верни строку JSON {"request_id": "ID или null", "confident": true/false}. '
            'Если данных мало или подходят несколько квартир — request_id=null и confident=false. '
            'Вложения ещё не просмотрены: не утверждай, что видел фото/видео. Сообщение сотрудника: '+text)
        try:
            answer=bot.ask(person['login'],'report-match','draft',question,{'kind':'report_matching','candidates':safe,
                'filenames':[str(n)[:120] for n in filenames],'attachment_contents_available':False},[])['answer']
            data=json.loads(re.sub(r'^```(?:json)?\s*|\s*```$','',answer.strip()))
            if data.get('confident') is True and data.get('request_id') in allowed:
                selected=data['request_id'];method='assistant'
        except (HTTPException,ValueError,TypeError,AttributeError):pass
    if not selected:
        normalized=lambda s:' '.join(re.findall(r'[а-яa-z0-9]+',str(s).lower()))
        query=normalized(text)
        exact=[r['id'] for r in safe if r['address'] and normalized(r['address']) in query and (not r['apartment'] or re.search(r'(?<!\d)'+re.escape(str(r['apartment']))+r'(?!\d)',query))]
        if len(exact)==1:selected=exact[0];method='address'
    return {'request_id':selected,'method':method,'needs_confirmation':True,'candidates':safe,
            'message':'Проверьте заявку и подтвердите отправку отчёта.' if selected else 'Не удалось однозначно выбрать заявку. Укажите её перед отправкой.'}

def configure_report_draft(router,client,workflow,access,bot):
    @router.get('/service/report',include_in_schema=False)
    def page(request:Request):
        access(request)
        return FileResponse(Path(__file__).with_name('static')/'service-report.html')
    @router.post('/api/service/report-draft')
    def draft(value:ReportDraftQuestion,request:Request):
        person=access(request)
        if person['role']=='technician':
            ids=workflow.assigned_ids(person['profile_id'])
            rows=[]
            for offset in range(0,len(ids),100):
                rows+=client.call('GET','requests',params={'id':'in.('+','.join(ids[offset:offset+100])+')','select':'id,complex:complexes(name),apartment:apartments(number),address,problem,work_detail,status','limit':'100'})
            rows=[r for r in rows if (workflow.get(r['id']) or {}).get('phase') in {'assigned','working','problem'}]
        else:
            rows=client.call('GET','requests',params={'status':'in.(open,in_progress,deferred)','select':'id,complex:complexes(name),apartment:apartments(number),address,problem,work_detail,status','limit':'500'})
        return suggest_report(bot,person,rows,value.text,value.filenames)
