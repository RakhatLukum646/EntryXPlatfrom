"""Публичная демонстрация. Сценарий не принимает карточки, учётные записи или соединение с CRM."""
import json
from datetime import timedelta
from types import SimpleNamespace

from engine import Store
from report_data import SALES, SUPPLY, Snapshot
from report_journal import SALES_REASONS, SUPPLY_REASONS
from trucks import Trucks

TEAM = [
    ("Алина", "manager", "Согласовать договор", "contract"),
    ("Марат", "manager", "Подготовить предложение", "sales_offer"),
    ("Лейла", "manager", "Согласовать спецификацию", "spec"),
    ("Тимур", "yulia", "Проверить счёт завода", "factory_bill"),
    ("Елена", "ruslan", "Заказать машину", "transport_contract"),
    ("Арсен", "erkanat", "Принять поставку", "acceptance_act"),
    ("Полина", "buh", "Проверить накладные", "waybill"),
    ("Мирлан", "zhenya", "Утвердить изменение цены", "customer_invoice"),
]
PROJECTS = ["Солнечный берег", "Клевер", "Южные сады", "Речной квартал", "Маяк", "Липовый парк",
            "Меридиан", "Каскад", "Лазурь", "Панорама", "Зелёный мыс", "Северный ветер"]
CLIENTS = ["Кедр Строй", "Сити Групп", "Атлас Девелопмент", "Вега Проект", "Новый горизонт"]
PLANTS = ["Стальформ", "Волжский контур", "Грань Металл", "Фабрика Линия"]
DAYS = [5, 2, 2, 3, 30, 3, 1, 8, 1, 1, 2, 5]


def preview(now, period):
    store = Store(":memory:")
    try:
        engine = SimpleNamespace(store=store)
        Trucks(engine)
        return populate(engine, now, period)
    finally:
        store.db.close()


def populate(engine, now, period):
    db = engine.store.db
    base = now.replace(hour=0, minute=0, second=0, microsecond=0)
    rows = []

    def day(n):
        return (base - timedelta(days=n)).date().isoformat()

    def fact(kind, key, age, **values):
        data = dict(kind=kind, key=key, day=day(age), **values)
        db.execute("insert into metric_fact values (?,?,?,?,?)",
                   (kind, key, json.dumps(data), "demo", day(age)))

    def event(kind, at, task=None, **values):
        db.execute("insert into metric_event(at,deal_id,task_id,kind,data) values(?,?,?,?,?)",
                   (at.isoformat(), deal, task, kind, json.dumps(values)))

    def assignment(person, tid, start, duration=None, seq=0):
        name, role, title, slot = TEAM[person]
        engine.store.add_task(tid, deal, stage, 0, dict(id=slot, card=slot, role=role, title=title),
                              (start + timedelta(hours=16)).isoformat())
        db.execute("update task set at=?,done=? where id=?", (start.isoformat(), int(duration is not None), tid))
        event("assigned", start, tid, login=name)
        opened = start + timedelta(minutes=8 + (seq*17 + person*13) % (48+person*7))
        if opened < now:
            event("open", opened, tid)
        if duration is None:
            return
        end = start + timedelta(hours=duration)
        event("check", opened, tid, slot=slot, ok=(seq+person)%9 != 3, proposed={})
        if duration > 16:
            event("reminder",start + timedelta(hours=16),tid)
        if person == 7 and seq % 3 == 1:
            event("escalation",start,tid,source_task=tid,
                  reason=["Согласование цены","Перенос отгрузки","Замена позиции","Доплата перевозчику"][seq%4])
        event("response",end,tid,fields={},returned=(seq+person)%11==2,single=seq%3!=2)
        event("closed",end,tid)
        for kind in ("task", "group", "mail") if seq % 2 else ("task",):
            db.execute("insert into event(deal_id, at, kind, text) values(?,?,?,?)",
                       (deal, start.isoformat(), kind, title))
        fact("bot",tid,(base.date()-end.date()).days,deal_id=deal,step="auto",
             automated=True,accepted=(seq+person)%7!=2,model_cost=12)

    fact("targets","norms",400,stage_days=dict(zip(SUPPLY,DAYS)),reaction_minutes=60,
         cycle_days=55,unload_per_door=3500,documents_percent=90,tasks_percent=90,
         shipment_percent=90,min_load_percent=70,max_late_percent=30,max_invoice_error_percent=18,
         max_reply_hours=12,max_defects_per_100=1.5,max_mismatches_per_100=5,
         score_normal=65,score_strong=80)
    for step, minutes in [("auto",8),("check",12),("notification",2),("mail",7)]:
        fact("effort",step,400,step=step,minutes=minutes,hourly_rate=3700)
    for index,(name,*_) in enumerate(TEAM[:3]):
        fact("plan",name,364,until=day(0),login=name,amount=(420+index*65)*1000000)

    # Завершённые поставки, активный портфель и потери до и после подписи.
    states = (["OPLACHENO"]*36 + SUPPLY + ["IZGOTOVLENIE","OZHIDAET_OPLATU","V_PUTI",
              "OZHIDAET_OPLATU","OZHIDAET_OPLATU","DOGOVOR"] + ["OTLOZHENA","OTMENENA"]*4
              + ["OTMENENA"]*12 + SALES)
    for i,stage in enumerate(states):
        deal = f"demo-{i}"
        manager = TEAM[i%3][0]
        presale = i >= 62
        age = (i*2+1 if i<36 else (i*7)%15+1)
        if i in (40,48):
            age = 33 + i%5
        if stage in SALES:
            age = 1
        end = base - timedelta(days=age)
        doors = 42+(i*19)%54
        price = doors*(121000+9000*(i%5))
        city = ["Белгород","Йошкар-Ола"][i%2]
        row = dict(id=deal,name=f"ЖК «{PROJECTS[i%12]}» · корпус {1+i//12}",stage=stage,
                   managerLogin=manager,customerCompany=CLIENTS[i%5],factory=PLANTS[i%4],
                   doorsCount=doors,customerContractSum=price,salesMargin=22,salesSigned=not presale,
                   paymentDays=7,paymentDue=day(age+i%7-3),readyDate=day(age+6+i%4),
                   productionDue=day(age+15),pickupAddress=city)
        rows.append(row)
        if presale:
            path = SALES[:SALES.index(stage)] if stage in SALES else SALES[:1+i%6]
        else:
            path = SALES + (SUPPLY[:SUPPLY.index(stage)] if stage in SUPPLY else
                            SUPPLY[:4] if stage in ("OTLOZHENA","OTMENENA") else SUPPLY)
        transitions = [(stage, end)]
        for j, previous in enumerate(reversed(path)):
            length = DAYS[SUPPLY.index(previous)] if previous in SUPPLY else 1
            delta = ((i+j)%3-1) + (2 if previous=="SVERKA" else -4 if previous=="IZGOTOVLENIE" else 0)
            transitions.append((previous,transitions[-1][1]-timedelta(days=max(1,length+delta))))
        for key, at in reversed(transitions):
            event("transition",at,stage=key)
        if stage in ("OTLOZHENA","OTMENENA"):
            reasons = SALES_REASONS if presale else SUPPLY_REASONS
            event("outcome",end,stage=stage,previous=path[-1],category=reasons[i%len(reasons)],
                  day=day(-2-i%10),owner=manager)
        if stage in SUPPLY:
            actor = [i%3,3,4,5,6][i%5]
            assignment(actor,"open-"+deal,now-timedelta(hours=3+i%23))
        if stage not in ("OPLACHENO","OZHIDAET_OPLATU"):
            continue
        truck = "trip-"+deal
        cost = 520000+25000*(i%9)
        arrival = day(age+7)
        db.execute("insert into truck values(?,?,1,?,null,100,1,?,?)",
                   (truck,deal,row["factory"],json.dumps(dict(transportCost=cost,
                    carrierName=["Вектор Транс","Тулпар Карго","Северный путь"][i%3])),day(age+15)))
        db.execute("insert into cargo values(?,?,?,1,?)",(truck,deal,doors,day(age+7+(i%4==0))))
        fact("trip",truck,age+15,truck_id=truck,direction=city,arrival=arrival,border_days=1+i%3)
        event("plan",end-timedelta(days=38),values={"productionDue":day(age+15)})
        if i%4==1:
            event("plan",end-timedelta(days=20),values={"productionDue":day(age+13)})
        payment = {"paid":day(age)} if stage=="OPLACHENO" else {}
        damage = i%3==1
        loss = (2+i%9)*56000
        fact("delivery",deal,age,deal_id=deal,signed=day(age+48+i%9),waybill=day(age+6),
             shipped=day(age+15-(i%4==1)),delivered=arrival,full=i%10!=3,city=city,
             team=["Бригада № 2","Бригада № 5","Бригада № 8"][i%3],workers=5,actual_workers=5-int(i%6==2),
             unload=doors*(2750+(i%7)*180),confirmed=i%8!=2,factory_cost=doors*91500,
             factory_paid=doors*91500,invoice_error=i%7==0,reply_hours=3+(i%4)*4,
             compensation=loss if damage else 0, **payment)
        for j in range(24):
            error = dict(caught=["bot","bot","human","missed","bot"][i%5],
                         source=["Счёт завода","Спецификация заказчика"][i%2],cost=loss) if j==0 or (i%4==3 and j==1) else {}
            fact("position",f"{deal}-{j}",age,deal_id=deal,review=deal,position=str(j),**error)
        if damage:
            k = i%5
            fact("claim",deal,age+6,deal_id=deal,position="Д-04",truck_id=truck,
                 title=["Замена полотна","Довоз комплекта","Замена коробки","Повторный замер","Замена фурнитуры"][k],
                 stage="Приёмка",reason=["Брак","Недостача","Повреждение в пути","Ошибка спецификации","Пересорт"][k],
                 source=["Завод","Логистика","Перевозчик","ENTRYX","Заказчик"][k],cost=loss,
                 compensation=loss,delay=1+i%6,**({"resolved":day(age+2)} if i%4 else {}))
    for person in range(len(TEAM)):
        for seq in range(32):
            index = 3*(seq%12) + person%3
            deal,stage = rows[index]["id"],rows[index]["stage"]
            start = base - timedelta(days=1+seq*2,hours=10)
            assignment(person,f"task-{person}-{seq}",start,3+(seq*7+person*3)%(15+person),seq)
    sample = Snapshot(engine,rows,now,period)
    # Исключаем подстановку контактов из настроек рабочих ролей.
    sample.names = {name:name for name, _, _, _ in TEAM}
    return sample
