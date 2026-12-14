"""Учебные расчёты на отдельной SQLite в памяти, без вызовов рабочих обработчиков."""
import json
from datetime import timedelta
from types import SimpleNamespace

from engine import Store
from report_data import SALES, Snapshot
from trucks import Trucks

PREFIX = "[УЧЕБНАЯ] "


def training_snapshot(cards, now, period):
    store = Store(":memory:")
    try:
        engine = SimpleNamespace(store=store)
        Trucks(engine)
        return build(engine, cards, now, period)
    finally:
        store.db.close()


def build(engine, cards, now, period):
    store = engine.store
    db = store.db
    rows = []
    base = now.replace(hour=0, minute=0, second=0, microsecond=0)

    def day(n):
        return (base - timedelta(days=n)).date().isoformat()

    def fact(kind, key, n, **values):
        data = dict(kind=kind, key=key, day=day(n), **values)
        db.execute("insert into metric_fact values (?,?,?,?,?)",
                   (kind, key, json.dumps(data), "training", day(n)))

    def event(kind, at, task=None, **values):
        db.execute("insert into metric_event(at,deal_id,task_id,kind,data) values(?,?,?,?,?)",
                   (at.isoformat(), deal, task, kind, json.dumps(values)))

    def task(login, role, title, start, minutes, duration=None):
        tid = deal + role
        store.add_task(tid, deal, stage, 0, dict(id=role, card=role, title=title, role=role),
                       (start + timedelta(hours=8)).isoformat())
        db.execute("update task set at=?,done=? where id=?", (start.isoformat(), int(duration is not None), tid))
        event("assigned", start, tid, login=login)
        if duration is None:
            return
        opened = start + timedelta(minutes=minutes)
        closed = start + timedelta(hours=duration)
        event("open", opened, tid)
        event("check", opened, tid, slot="spec", ok=i % 4 != 2, proposed={})
        event("response", closed, tid, fields={}, returned=i % 6 == 4, single=True)
        event("closed", closed, tid)

    # Учебные параметры действуют исключительно в этой временной БД.
    fact("targets", "rules", 120, reaction_minutes=45, cycle_days=40, tasks_percent=85,
         shipment_percent=95, documents_percent=92, unload_per_door=3000, min_load_percent=75,
         score_normal=60, score_strong=85, stage_days={"IZGOTOVLENIE": 15, "V_PUTI": 6,
         "OZHIDAET_OPLATU": 4, "DOGOVOR": 3})
    fact("plan", "plan", 89, login="training-manager", until=day(0), amount=105000000)
    fact("effort", "checks", 120, step="check", minutes=12, hourly_rate=3600)
    for i in range(28):
        deal = "training-" + str(i)
        age = i * 3 + 1
        stage = {0:"OZHIDAET_OPLATU", 1:"IZGOTOVLENIE", 2:"V_PUTI", 3:"OTMENENA",
                 4:"OTLOZHENA", 5:"OZHIDAET_OPLATU", 6:"IZGOTOVLENIE"}.get(i, "OPLACHENO")
        if i % 3 == 0 and i >= 9:
            age = i - 8
        end = base - timedelta(days=age)
        city = ["Белгород", "Йошкар-Ола"][i % 2]
        doors = 40 + 10 * (i % 6)
        price = doors * 126000
        rows.append(dict(id=deal, name=f"Учебный объект {i+1:02}", stage=stage,
                         managerLogin="training-manager", factory=f"Учебный завод {i%2+1}",
                         customerCompany=f"Учебный заказчик {i%3+1}", doorsCount=doors, salesSigned=True,
                         paymentDays=5, paymentDue=day(age+1), readyDate=day(age+7),
                         productionDue=day(age+12), salesMargin=18, customerContractSum=price))
        for j, step in enumerate([*SALES, "DOGOVOR", "IZGOTOVLENIE", "V_PUTI", "OZHIDAET_OPLATU"]):
            if step == stage:
                break
            event("transition", end - timedelta(days=32 - 2*j), stage=step)
        event("transition", end, stage=stage)
        if stage in ("OTMENENA","OTLOZHENA"):
            event("outcome",end,stage=stage,previous="DOGOVOR",category="Объект заморожен",
                  day=day(-7),owner="training-manager")
        for j, (login, role, title) in enumerate([("training-manager","manager","Проверить условия сделки"),
                                                ("training-buyer","yulia","Сверить счёт завода")]):
            start = base - timedelta(days=i*2+1, hours=14-j)
            task(login, role, title, start, 12+(i*13+j*4)%70, 3+(i+j)%9)
        if stage not in ("OZHIDAET_OPLATU","OPLACHENO"):
            continue
        truck = "trip-"+deal
        cost = 490000 + i*9000
        db.execute("insert into truck values(?,?,1,?,null,100,1,?,?)",
                   (truck,deal,rows[-1]["factory"],json.dumps(dict(transportCost=cost,carrierName=f"Учебный перевозчик {i%3+1}")),day(age+12)))
        db.execute("insert into cargo values(?,?,?,1,?)",(truck,deal,doors,day(age+7)))
        arrival = day(age+7-i%2)
        fact("trip",truck,age+12,truck_id=truck,direction=city,arrival=arrival,border_days=1+i%2)
        payment = {"paid":day(age)} if stage=="OPLACHENO" else {}
        fact("delivery",deal,age,deal_id=deal,signed=day(age+29),waybill=day(age+6),
             shipped=day(age+12-i%3),delivered=arrival,full=i%5!=0,city=city,team=f"Бригада {i%3+1}",
             workers=4,actual_workers=3+i%2,unload=doors*(2600+i*45),confirmed=i%4!=0,
             factory_cost=doors*85000,factory_paid=doors*85000,invoice_error=i%4==0,
             reply_hours=4+i%8,compensation=30000 if i%5==0 else 0, **payment)
        for j in range(8):
            error = dict(caught=["bot","human","missed"][i%3],source="Счёт завода",cost=30000) if j==0 else {}
            fact("position",f"{deal}-{j}",age,deal_id=deal,review=deal,position=str(j),**error)
        if i%5==0:
            fact("claim",deal,age,deal_id=deal,position="0",truck_id=truck,title="Замена полотна",
                 stage="Приёмка",reason="Брак",source="Завод",cost=30000,compensation=30000,delay=2)
    for card in cards:
        deal, stage = card["id"], card["stage"]
        rows.append(dict(card,managerLogin="training-manager"))
        task("training-manager","manager",card["name"],now-timedelta(hours=10),0)
    s = Snapshot(engine,rows,now,period)
    s.names.update({"training-manager":"Данил","training-buyer":"Учебный закупщик"})
    return s
