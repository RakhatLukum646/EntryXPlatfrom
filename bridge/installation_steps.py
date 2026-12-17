"""Project chat actions. Keep existing stage numbers and previously signed acts."""
EXTRA = {
    'brief': (4,'foreman','Пройти инструктаж по ТБ','safety','safety'),
    'meet': (4,'foreman','Познакомиться с ИТР объекта','itr project',''),
    'shortage': (5,'foreman','Сообщить о расхождении','reason',''),
    'resolve': (5,'montazh','Разобрать расхождение','comment',''),
    'verify': (5,'foreman','Сверить поставку','received fittings intact',''),
    'transfer': (5,'foreman','Подписать внутренний акт передачи','accepted','handover'),
    'supply': (10,'priemka','Выдать фурнитуру и ЗИП по акту','day','issue'),
    'send_claim': (9,'zakupka','Подтвердить отправку рекламации','ticket sent',''),
    'invoice': (14,'manager','Передать заказчику АВР и счёт','sent_invoice','avr balance'),
    'message': (18,'foreman montazh pto manager rukovoditel zakupka priemka biot','Сообщение','comment',''),
}
STEPS = {
    'layout':'2.1','start':'14/1','brief':'14/2','meet':'14/3','verify':'14/5',
    'shortage':'14/5','resolve':'14/5а','transfer':'14/6','supply':'14/8',
    'day':'14/9','daily':'14/10','pack':'14/10','defect':'14а/1','send_claim':'14а/3',
    'claim':'14а/5','commission':'14/13','lift':'14/14','submit':'15/2',
    'invoice':'15/3','terms':'15/4','sign':'15/5','finish':'15/6','service':'С1',
}

def sequence(s,stage):
    if s.get('stop'): return ['resume']
    if not s.get('started') and stage<=4:
        return ['start'] if s['doors'] else ['layout']
    if stage==4:
        if not s.get('brief') and not s.get('first'): return ['brief']
        if not s.get('first'): return ['meet']
        if s.get('shortage'): return ['resolve']
        return ['transfer'] if s.get('verify') else ['verify']
    if stage==5 and s.get('manual'):
        return ['daily','lift']
    if stage==5:
        if s.get('transfer') and not s.get('supply'): return ['supply']
        if s.get('pending'): return ['daily']
        if s.get('packing'): return ['pack']
        return ['lift'] if len(s['done'])==len(s['doors']) else ['day']
    if s.get('next')=='terms' and not s.get('invoice'): return ['invoice']
    return [s['next']] if s.get('next') not in (None,'closed') else []

def actions(s,stage):
    ops=sequence(s,stage)
    if not s.get('stop'):
        for ticket in s['tickets'].values():
            op=ticket.get('next')
            if op=='claim' and not ticket.get('sent') and not ticket.get('claim'):
                op='send_claim'
            if op and op not in ops: ops.append(op)
    return ops

def extra_change(s,op,x,stage,require):
    if op=='message':return
    require(op in actions(s,stage) or (op=='shortage' and 'verify' in actions(s,stage)),
            'Завершите предыдущий шаг')
    if op=='shortage':
        require(isinstance(x['reason'],str) and 0<len(x['reason'].strip())<=500,'Опишите расхождение')
    if op=='resolve':
        s.pop('shortage')
    if op=='meet':
        s['first']={**s['brief'],**x}
    if op=='verify':
        require(x['received']==len(s['doors']) and x['fittings']==s['hardware'],
                'Есть расхождение. Передайте его Александру.')
    if op=='transfer':
        s.update(stage=5,accept={**s['verify'],**x})
    if op=='send_claim':
        t=s['tickets'][x['ticket']]
        require(not t.get('sent') and not t.get('claim'),'Отправка уже подтверждена')
        t['sent']=True
        return
    s[op]=x
