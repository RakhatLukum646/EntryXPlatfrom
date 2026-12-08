"""One preparation screen, using the existing tasks and answer API for each owner."""
from pathlib import Path
from fastapi import HTTPException,Request
from fastapi.responses import FileResponse
from engine import PROCESS,step_of,options_of,checks_of
from core_context import can_see_deal,can_see_task

def configure_unloading(app,engine,crm):
    @app.get('/unloading',include_in_schema=False)
    def page(request:Request,deal_id:str):
        if not can_see_deal(engine,deal_id):raise HTTPException(404,'Проект не найден')
        return FileResponse(Path(__file__).with_name('static')/'unloading.html')
    @app.get('/api/unloading')
    def data(request:Request,deal_id:str):
        if not can_see_deal(engine,deal_id):raise HTTPException(404,'Проект не найден')
        deal=crm.get('opportunities',deal_id)
        if not deal:raise HTTPException(404,'Проект не найден')
        tasks=[]
        for (task_id,) in engine.store.db.execute('SELECT id FROM task WHERE deal_id=? AND done=0',(deal_id,)):
            row=engine.store.task_row(task_id);step=step_of(row) or {}
            if not str(step.get('id','')).startswith('10/'):continue
            agent=PROCESS['roles'][row[4]]['agent']
            allowed=getattr(request.state,'agents',None)
            own=(allowed is None or agent in allowed) and can_see_task(engine,task_id)
            tasks.append({'id':task_id,'agent':agent,'screen':step['id'],'person':PROCESS['roles'][row[4]]['person'],
                'title':step.get('title') or step.get('task'),'available':engine.available(step,deal),'can_answer':own,
                'checks':checks_of(step,deal),'fields':step.get('fields',[]),'options':options_of(step),
                'values':{k:deal.get(k) for k in [f['key'] for f in step.get('fields',[])]}})
        return {'deal':{'id':deal_id,'name':deal.get('name'),'delivery_date':deal.get('readyDate'),'arrival_time':deal.get('arrivalTime'),
            'doors':deal.get('doorsCount'),'driver':deal.get('driverName'),'driver_phone':deal.get('driverPhone'),
            'site_ready':deal.get('siteReadiness'),'site_ready_date':deal.get('siteReadyDate'),'loaders_cost':deal.get('loadersCost')},'tasks':tasks}
