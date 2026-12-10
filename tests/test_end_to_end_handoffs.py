"""Unified sales→payment handoffs with real document parsing and isolated CRM.

This exercises the engine path called by /api/answer. External CRM, Dify, mail,
registry and SmartPTO are not live services in this test.
"""
import json
import unittest
from datetime import datetime
from pathlib import Path
from decimal import Decimal
from uuid import uuid4

import test_target_flow as flow
from test_delivery_docs import docx_bytes, TABLE, PACKET, POA
from delivery_docs import Reviewer
from engine import BUSINESS_TZ, PROCESS, checks_of, options_of, step_of, upload_kinds
from sales_book import book_of


def run_scenario(customer_advance=False, factory_advance=False):
    case = flow.TargetFlowTests()
    case.setUp()
    try:
        case.crm.update("opportunities", "project1", {
            "stage": "SALES_NEW", "ourCompany": "Entryx", "doorsCount": "10",
            "driverName": "Иванов Иван Иванович", "invoiceNumber": "1656"})
        reviewer = case.engine.document_reviewer = Reviewer(case.store, Path(case.temp.name) / "files")
        book = book_of(case.engine)
        case.store.db.execute('CREATE TABLE IF NOT EXISTS doc_seal(sha TEXT PRIMARY KEY,status TEXT,result TEXT,error TEXT,at TEXT)')
        class Signatures:
            seal_client=True
            def start_seal(self,name,data,both):
                from doc_check import sha
                case.store.db.execute('INSERT OR REPLACE INTO doc_seal VALUES(?,?,?,?,?)',(sha(data),'done',json.dumps({'customer_signature':'yes','supplier_signature':'yes'}),'','now'))
                case.store.db.commit()
            def seal(self,digest):return {'status':'done','ok':True}
        case.engine.sales_checker=Signatures()
        case.engine.doc_text = lambda deal_id, kind: (reviewer.saved(deal_id, kind) or {}).get("text", "")
        case.engine.on_deal(case.crm.get("opportunities", "project1"))
        trace = []
        for _ in range(180):
            rows = case.open_rows()
            if not rows:
                break
            row=next((r for r in rows if case.engine.available(step_of(r),case.crm.get('opportunities','project1'))),None)
            if row is None:raise AssertionError('No task is available to continue the handoff')
            step = step_of(row)
            screen = step["id"]
            agent = PROCESS["roles"][row[4]]["agent"]
            visible = {item[3][0] for item in case.views.live_items(agent)}
            if row[0] not in visible:
                raise AssertionError(f"{screen} is not visible to its agent {agent}")
            opt = int(factory_advance) if screen == "1/17" else 0
            # SmartPTO transport is covered separately; this scenario selects the manual conversion route.
            if screen == "1/2a":
                opt = 1
            option = options_of(step)[opt]
            values = {}
            for f in step.get("fields", []):
                values[f["key"]] = (f["choices"][0] if f.get("choices") else
                                     "2000-01-01" if f.get("type") == "date" else
                                     "09:00" if f.get("type") == "time" else
                                     str(max(f.get("min", 0), 120)) if f.get("type") == "number" else
                                     "СНТ-1" if f.get("pattern") else "Тест")
            stable = {"ourCompany": "Entryx", "doorsCount": "10", "brigadeVolume": "10",
                      "driverName": "Иванов Иван Иванович", "invoiceNumber": "1656",
                      "carrierName": "Добавить ТОО", "newCarrierName": "ТОО Тест-Транс", "newCarrierBin": "123456789012",
                      "shipmentCustomerInvoiceNumber": "70", "shipmentCustomerInvoiceSum": "125000",
                      "customerAdvanceSum": "125000",
                      "salesRevenue": "1000000", "salesCost": "800000",
                      "salesOfferDate": datetime.now(BUSINESS_TZ).date().isoformat(),
                      "needCustomerAdvance": "Нужен" if customer_advance else "Не нужен"}
            values.update({k: v for k, v in stable.items() if k in values})
            if screen=='П1/1':
                values.update(gisLink='https://2gis.kz/astana/geo/123',salesContactName='Иван',salesContactPhone='+77000000000')
            if screen=='П3/1':
                for name in ('Завод А','Завод Б'):
                    book.add('project1','quote',{'quote_id':str(uuid4()),'factory':name,'lead_days':30,'terms':'Без аванса','status':'received','price':'80000','document':'fixture'})
            if screen=='П4/1':
                quote=book.quotes('project1')[0]
                book.add('project1','selection',{'quote_id':quote['quote_id'],'quote_revision':quote['id']})
                book.save_version(case.crm.get('opportunities','project1'),[{'name':'Двери','kind':'apartment','quantity':10,'factory_price':8000,
                    'currency':'KZT','markup':str((Decimal('125000')/(Decimal('80000')*Decimal('1.16'))-1)*100),'sez':False}],
                    str(uuid4()),'fixture',reviewer.files_dir,'http://test',row[0])
            payloads = {
                "contract": "Договор поставки №1\nПредмет договора: поставка дверей. Стоимость договора 125 000 тенге.\nТОО «ENTRYX» и заказчик.",
                "spec": "Спецификация №1\n" + TABLE,
                "spec_final": "Спецификация №1\n" + TABLE,
                "driver_poa": POA, "customer_poa": POA,
                "factory_scans": PACKET,
                "sales_invoices": "Накладная на отпуск №1\n" + TABLE,
                "shipment_customer_invoice": "Счёт на оплату №70\nИтого: 125 000",
                "customer_invoice": "Счёт на аванс №A70\nИтого: 125 000",
            }
            payloads.update(sales_tz='Техническое задание заказчика: двери, 10 шт.',
                sales_factory_spec=payloads['spec'],sales_offer='Коммерческое предложение. Итого 125 000 тенге.',
                sales_contract_draft=payloads['contract'],sales_spec_draft=payloads['spec'],sales_our_signed=payloads['contract'])
            files = [(kind + (".pdf" if kind == "signed_invoices" else ".docx"), docx_bytes(payloads.get(kind, "Документ " + kind)), kind)
                     for kind in upload_kinds(option)]
            if screen == "11/5":
                files = [("storage.mp4", b"video", "storage_video")]
            if step.get("positions") == "fact":  # «по факту» = сколько в накладной
                values = {**values, **{f"fact:{i}": r["qty"] for i, r in enumerate(reviewer.positions(row[1]))}}
            if step.get("document_review"):
                report = reviewer.review_task(row[0], row[1])
                if report["status"] != "verified":
                    raise AssertionError(report)
            if screen == "П7/аванс":
                with case.assertRaisesRegex(ValueError, "Загрузите файл"):
                    case.engine.answer(row[0], opt, fields=values)
            before = set(case.store.open_task_ids())
            stage = case.crm.get("opportunities", "project1")["stage"]
            outcome = case.engine.answer(row[0], opt, checks=checks_of(step, case.crm.get("opportunities", "project1")),
                                         fields=values, files=files, files_dir=reviewer.files_dir, public_url="http://test")
            if not outcome.get("kept"):
                case.engine.on_task_done(row[0])
            if screen == "П7/6" and customer_advance:
                case.assertEqual(case.crm.get("opportunities", "project1")["stage"], "SVERKA",
                                 "The customer invoice must not delay the purchasing handoff")
            created = [r for r in case.open_rows() if r[0] not in before]
            trace.append({"step": screen, "role": row[4], "person": PROCESS["roles"][row[4]]["person"],
                          "agent": agent, "stage_before": stage,
                          "stage_after": case.crm.get("opportunities", "project1")["stage"],
                          "created": [{"step": step_of(r)["id"], "role": r[4],
                                       "agent": PROCESS["roles"][r[4]]["agent"]} for r in created]})
        deal = case.crm.get("opportunities", "project1")
        if deal["stage"] != "OPLACHENO" or case.open_rows():
            raise AssertionError({"stage": deal["stage"], "open": [step_of(r) for r in case.open_rows()]})
        if len(case.crm.list("opportunities")) != 1:
            raise AssertionError("Handoff created a duplicate deal")
        return trace
    finally:
        case.tearDown()


class EndToEndHandoffTests(unittest.TestCase):
    def test_sales_to_payment_with_new_document_checks_and_all_advance_combinations(self):
        for customer in (False, True):
            for factory in (False, True):
                with self.subTest(customer_advance=customer, factory_advance=factory):
                    trace = run_scenario(customer, factory)
                    self.assertEqual(trace[0]["step"], "П1/1")
                    self.assertEqual(trace[-1]["stage_after"], "OPLACHENO")
                    self.assertTrue(any(t["step"] == "5/10" for t in trace))
                    self.assertTrue(any(t["step"] == "6.1/2" for t in trace))
                    self.assertNotIn("7/4", {t["step"] for t in trace})
                    order=[t['step'] for t in trace]
                    self.assertLess(order.index('10/2'),order.index('10/6'))
                    self.assertLess(order.index('10/6'),order.index('10/8'))
                    agents = {t["agent"] for t in trace}
                    self.assertEqual(agents, set(PROCESS["agents"]))


if __name__ == "__main__":
    unittest.main()
