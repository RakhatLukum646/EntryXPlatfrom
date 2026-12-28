"""Local browser regression. Run from repository root, separate disposable data only."""

import os, sys, tempfile, secrets, threading, time, logging
from io import BytesIO
from uuid import uuid4
from types import SimpleNamespace

if __name__ != "__main__":
    raise SystemExit("Run as a script")

from pathlib import Path

sys.path.insert(0, "bridge")
if Path("bridge/.env").exists() or Path(".env").exists():
    raise SystemExit("Use a clean checkout without .env files")
for key in list(os.environ):
    if key.startswith(
        (
            "SERVICE_",
            "BRIDGE_",
            "SPECFLOW_",
            "TWENTY_",
            "DIFY_",
            "SMTP_",
            "PTO_",
            "APP_",
            "CORE_",
            "FILES_DIR",
            "FIREBASE_",
        )
    ):
        del os.environ[key]
root = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ.update(
    SERVICE_SOURCE="local",
    BRIDGE_DB=root.name + "/test.db",
    APP_ADMIN_PASSWORD=secrets.token_hex(18),
    TWENTY_DEFAULT_MEMBER_ID="test",
    TWENTY_API_KEY="test",
)
import app as a, uvicorn
from openpyxl import Workbook
from playwright.sync_api import sync_playwright

logging.disable(logging.WARNING)
sys.path.insert(0, "tests")
from test_target_flow import TargetFlowTests

flow = TargetFlowTests()
flow.setUp()
c = flow.crm
for method in ["list", "get", "create", "update", "open_tasks", "attach", "delete"]:
    setattr(a.crm, method, getattr(c, method))
a.crm.refresh = lambda *args: None
e = a.engine
e.agents = None
e.mailer = flow.engine.mailer
e.registry = flow.engine.registry
flow.store.db.close()
e.before_apply = None
e.document_reviewer = None
flow.engine = e
flow.store = e.store
did = str(uuid4())
d = c.data["opportunities"].pop("project1")
d["id"] = did
c.data["opportunities"][did] = d
e.on_deal(d)
for stage in ["SVERKA", "SALES_NEW"]:
    item = dict(d, id=str(uuid4()), name=stage, stage=stage)
    c.data["opportunities"][item["id"]] = item
    e.on_deal(item)
e.store.db.execute("UPDATE task SET due='2025-01-01' WHERE stage='SVERKA'")
e.store.db.commit()

sv = uvicorn.Server(
    uvicorn.Config(
        a.app, host="127.0.0.1", port=19792, log_level="error", lifespan="off"
    )
)
threading.Thread(target=sv.run, daemon=True).start()
for attempt in range(100):
    if sv.started:
        break
    time.sleep(0.1)
else:
    raise RuntimeError("Local browser test server did not start")
with sync_playwright() as w:
    b = w.chromium.launch(channel=os.getenv("CRM_BROWSER_CHANNEL", "chrome"))
    p = b.new_page(
        base_url="http://127.0.0.1:19792", viewport={"width": 1440, "height": 844}
    )
    p.set_default_timeout(5500)
    errors = []
    p.on("pageerror", lambda x: errors.append(str(x)))
    p.on(
        "response", lambda x: print("bad", x.url, x.status) if x.status >= 400 else None
    )
    assert p.request.post(
        "/api/login",
        data=dict(login="admin", password=os.environ["APP_ADMIN_PASSWORD"]),
    ).ok
    p.goto("/admin")
    p.locator("nav strong").first.wait_for()
    assert p.locator("nav strong").count() == 3
    assert not p.locator('a[href="/status"]').count()
    p.goto("/status")
    p.locator("#check article").first.wait_for()
    p.locator("#check-link").click()
    p.locator(".board .card").first.wait_for()
    for width in (390, 1440):
        p.set_viewport_size(dict(width=width,height=844))
        assert p.locator(".board").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    p.goto("/analytics-mcp")
    p.locator("select").select_option("7")
    p.locator("form input").fill("Test")
    p.locator("form button").click()
    p.locator("li small").first.wait_for()
    p.goto("/step-feedback")
    p.locator('[data-sort="assignee"]').wait_for()
    p.goto("/flow-console")
    p.locator("#stage-select").select_option("SVERKA")
    dialogs = []
    def cancel_plan(dialog):
        dialogs.append(dialog.message)
        dialog.dismiss()
    p.once("dialog",cancel_plan)
    p.locator("#jump-stage").click()
    p.wait_for_function("document.querySelector('#console').getAttribute('aria-busy')==='false'")
    assert dialogs and "Закроются" in dialogs[0], p.locator("#message").inner_text()
    assert not errors, errors
    p.goto("/crm")
    p.locator('.card:has-text("SALES_NEW")').wait_for()
    sales_columns = p.locator("[data-column]")
    assert sales_columns.evaluate_all("cols => cols.map(col => col.dataset.column)") == [
        "SALES_NEW", "SALES_QUALIFY", "SALES_CALC", "SALES_COMPARE",
        "SALES_OFFER", "SALES_NEGOTIATE", "SALES_SIGN",
    ]
    assert not p.locator("[data-column].narrow").count()
    assert p.locator('.tabs a[href="#sales"].active').is_visible()
    p.locator('.tabs a[href="#execution"]').click()
    p.locator('[data-column="SVERKA"]').wait_for()
    p.locator(".card").first.wait_for()
    from crm_layout_check import compare_layout

    issues = []
    assert p.locator(".crm-hero").evaluate("node => getComputedStyle(node).backgroundColor") == "rgb(19, 36, 92)"
    assert p.locator("[data-column]").count() == 13
    assert not p.locator('[data-column^="SALES_"]').count()
    if os.getenv("CRM_SCREEN_DIR"):
        p.screenshot(path=str(Path(os.environ["CRM_SCREEN_DIR"]) / "crm-execution.png"))
    assert p.locator(".card").count() == 2
    p.locator("#search").fill("SVERKA")
    assert p.locator(".card").count() == 1
    p.locator("#search").fill("")
    p.locator('[data-action=view][data-key=table]').click()
    assert p.locator("tr[data-go]").count() == 2
    amount = p.locator('tr[data-go^="#deal/"] td:nth-child(3)').first
    original = amount.inner_text()
    for width in (320, 390, 430):
        p.set_viewport_size({"width": width, "height": 844})
        assert amount.evaluate("""cell => {
            cell.textContent = "20,38 млн ₸";
            const range = document.createRange();
            range.selectNodeContents(cell);
            return range.getClientRects().length === 1 &&
                cell.scrollWidth <= cell.clientWidth + 1 &&
                document.documentElement.scrollWidth <= window.innerWidth + 1;
        }"""), width
    amount.evaluate("(cell, value) => cell.textContent = value", original)
    p.set_viewport_size({"width": 1440, "height": 844})
    p.locator('[data-action=view][data-key=board]').click()
    p.locator(".narrow").first.click()
    assert p.locator(".column:not(.narrow)").count() == 3
    print("board, table and search OK")
    p.locator(".late.card").first.click()
    p.locator(".alert").wait_for()
    assert p.locator(".detail-rail button").count() == 4
    assert not p.locator("#detail-sheet").is_visible()
    assert p.locator(".deal-grid > #steps").is_visible()
    p.locator("[data-action=remind]").click()
    p.wait_for_selector('#feed:has-text("Просрочен шаг")', state="attached")
    p.locator("[data-action=stages]").click()
    assert p.locator("#stages span").count() == 13
    p.locator('.detail-rail [data-key="data"]').click()
    if os.getenv("CRM_SCREEN_DIR"):
        p.screenshot(path=str(Path(os.environ["CRM_SCREEN_DIR"]) / "crm-deal-panel.png"))
    p.locator("#detail-sheet [data-action=edit]").click()
    p.locator("[name=factory]").fill("QA factory")
    p.locator("#edit button").click()
    p.wait_for_selector('#fields:has-text("QA factory")')
    print("edited", c.list("opportunities")[-2]["factory"])
    p.keyboard.press("Escape")
    assert not p.locator("#detail-sheet").is_visible()
    p.locator('.detail-rail [data-key="feed"]').click()
    p.locator("#sheet-tab-people").click()
    assert p.locator("#sheet-people").is_visible()
    p.locator("#sheet-tab-feed").click()
    p.locator("#message textarea").fill("QA feed")
    p.locator("#message button").click()
    p.wait_for_selector('#feed:has-text("QA feed")')
    print("message OK")
    from unittest.mock import patch
    import httpx
    from auth import COOKIE

    with patch.object(a.auth, "refresh", lambda: None):
        a.auth.users["qa-purchase"] = {"name": "Юлия", "agents": ["zakupka"]}
        a.auth.users["qa-manager"] = {"name": "Данил", "agents": ["manager"]}
        key = c.list("opportunities")[1]["id"]
        with httpx.Client(base_url="http://127.0.0.1:19792") as client:
            for login, expected in [("qa-purchase", True), ("qa-manager", False)]:
                client.cookies.set(COOKIE, a.auth.issue(login))
                result = client.get("/api/crm").json()
                item = next((it for it in result["items"] if it["id"] == key), {})
                assert (
                    any(
                        "Просрочен шаг" in n["text"]
                        for n in item.get("notifications", [])
                    )
                    == expected
                ), (login, item.get("unread"))
    print("targeted reminder OK")
    p.goto("/crm#sales")
    p.wait_for_selector('.card:has-text("SALES_NEW")')
    print("sales OK")
    obj = dict(
        name="QA ЖК",
        doors=[dict(model="TD-60", type="Сталь", quantity=60)],
        locks=[dict(model="M3", quantity=60)],
        warranty_start="2026-01-01",
        warranty_end="2032-01-01",
    )
    response = p.request.post("/api/service/business/objects", data=obj)
    assert response.ok, response.text()
    p.goto("/service/crm")
    p.locator("button[data-action=newRequest]").wait_for()
    issues += compare_layout(p, "service", exact_raster=os.getenv("CRM_BROWSER_CHANNEL", "chrome") == "chrome")
    p.locator("button[data-action=newRequest]").click()
    p.locator("[name=complex_id]").select_option(label="QA ЖК")
    p.locator("[name=apartment_number]").fill("27")
    p.locator("[name=problem]").fill("QA дверь")
    p.locator("#newRequest button").click()
    p.wait_for_url("**/service*#*", timeout=4500)
    p.goto("/service/crm")
    p.wait_for_selector('.card:has-text("QA дверь")')
    p.wait_for_selector(".service .column")
    p.locator('a[href="#objects"]').click()
    p.wait_for_selector("table")
    p.wait_for_selector('td:has-text("TD-60")')
    issues += compare_layout(p, "objects", exact_raster=os.getenv("CRM_BROWSER_CHANNEL", "chrome") == "chrome")
    p.locator('td:has-text("M3")').click()
    p.wait_for_selector('.card:has-text("QA дверь")')
    print("service OK")
    p.goto("/crm#execution")
    p.locator('.card:has-text("SVERKA")').first.click()
    p.locator(".task-editor summary").first.click()
    p.locator("[data-action=answer]").filter(has_text="Нет").first.click()
    p.locator("[data-kind=factory_bill]").wait_for(state="attached")
    p.locator(".task-editor").filter(has=p.locator("[data-kind=factory_bill]")).locator("summary").click()
    p.locator("[data-kind=factory_bill]").wait_for()
    print("task step OK")
    p.locator("[data-field=factoryReadyDate]").fill("2031-01-10")
    invoice = Workbook()
    invoice.active.title = "Счёт"
    invoice.active.append(["Сумма", 150000])
    invoice.create_sheet("Итог").append(["К оплате", 150000])
    content = BytesIO()
    invoice.save(content)
    invoice.close()
    p.locator("[data-kind=factory_bill]").set_input_files(dict(
        name="factory_bill.xlsx",
        mimeType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        buffer=content.getvalue(),
    ))
    p.locator("[data-kind=spec_final]").set_input_files(
        dict(name="spec_final.txt", mimeType="text/plain", buffer=b"spec_final")
    )
    with p.expect_response("**/api/answer") as ans:
        p.locator("[data-action=answer]").first.click()
    print("upload result", ans.value.status, ans.value.text()[:210])
    assert ans.value.ok
    assert not p.locator("#comparison").count()
    assert len(e.store.docs(c.list("opportunities")[1]["id"])) >= 2
    print("files + next OK")
    p.locator('.detail-rail [data-key="documents"]').click()
    documents = p.locator("#sheet-documents")
    assert documents.locator("details").count() == 0
    assert documents.locator('[data-action="addDoc"]').count() == 1
    assert documents.locator('[data-xf="add"]').count() == 0
    assert documents.locator(".crm-document-group").count() >= 1
    docs = documents.locator('.crm-document-row a[title="factory_bill.xlsx"]')
    docs.first.click()
    viewer = p.locator("#detail-sheet .fv")
    viewer.get_by_role("cell", name="Сумма").wait_for()
    viewer.get_by_label("Лист Excel").select_option(label="Итог")
    viewer.get_by_role("cell", name="К оплате").wait_for()
    p.locator('#detail-sheet .fv [data-fv="save"]:enabled').wait_for()
    p.locator('#detail-sheet .fv [data-fv="close"]').click()
    assert documents.is_visible()
    spec = documents.locator('.crm-document-row').filter(has=p.locator('a[title="spec_final.txt"]'))
    with p.expect_file_chooser() as replacement:
        spec.get_by_role("button", name="Заменить").click()
    replacement.value.set_files(dict(name="spec_revision.txt", mimeType="text/plain", buffer=b"new specification"))
    with p.expect_response("**/api/answer") as revised:
        p.get_by_role("button", name="Новая версия от завода").click()
    assert revised.value.ok, revised.value.text()
    p.locator('.detail-rail [data-key="documents"]').click()
    documents.locator('a[title="spec_revision.txt"]').wait_for()
    assert documents.locator('a[title="spec_final.txt"]').is_visible()
    documents.locator('[data-action="addDoc"]').click()
    p.locator('#modal [data-action="history"]').wait_for()
    add_to_step = p.locator('#modal [data-action="addStepFile"]')
    if add_to_step.count():
        add_to_step.first.click()
        p.locator('.xf-sheet[open] [data-xf="files"]').wait_for()
        p.locator('.xf-sheet[open] [data-xf="close"]').click()
    else:
        p.locator('#close').click()
    p.locator('#detail-sheet [data-action="closePanel"]').click()
    print("grouped documents, preview and shared add button OK")
    deal_id = c.list("opportunities")[1]["id"]
    task = e.store.db.execute(
        "SELECT id FROM task WHERE deal_id=? AND done=0 AND stage='SVERKA'", (deal_id,)
    ).fetchone()[0]
    if "--live" in sys.argv:
        from local_specflow import live

        live(a, task, deal_id, p)
    else:
        e.store.db.execute(
            "INSERT INTO pto_run(id,task_id,deal_id,status,kind,remote_id) VALUES(?,?,?,'done','compare',?)",
            (str(uuid4()), task, deal_id, str(uuid4())),
        )
        e.store.db.commit()
        payload = dict(
            comparison_established=True,
            results=[
                dict(compliance_status="match"),
                dict(
                    spec_mark="Д-2",
                    spec_group_qty=4,
                    kp_group_qty=5,
                    compliance_status="mismatch",
                    field_diffs=[dict(field="qty", match=False)],
                ),
            ],
        )
        a.pto.compare = SimpleNamespace(
            http=SimpleNamespace(
                get=lambda *args, **kw: SimpleNamespace(
                    raise_for_status=lambda: SimpleNamespace(json=lambda: payload)
                )
            )
        )
    p.reload()
    p.locator("#steps").wait_for()
    assert not p.locator("#comparison").count()
    review_url = "/api/crm/" + deal_id
    comparison = p.request.get(review_url + "/comparison").json()
    assert comparison["matched"] == 1 and comparison["total"] == 2
    from crm_ui import check_review

    try:
        check_review(e.store, task)
        raise AssertionError("unreviewed comparison allowed")
    except ValueError:
        pass
    current = p.request.get(review_url).json()
    checked = p.request.post(review_url, data={
        "action": "accept", "run": comparison["run"], "item": comparison["rows"][0]["key"],
        "stage": current["stage"], "updated": current["updated"]
    }, headers={"X-Entryx": "crm"})
    assert checked.ok, checked.text()
    check_review(e.store, task)
    assert not issues, issues
    assert not errors, errors
    print("comparison fixture and review persistence OK")
    item = dict(d, id=str(uuid4()), stage="IZGOTOVLENIE", productionDue="2032-01-01")
    c.data["opportunities"][item["id"]] = item
    e.on_deal(item)
    url = "/api/crm/" + item["id"]
    state = p.request.get(url).json()
    assert any(
        t["role"] == "manager" and not t["blocking"] and "монтаж" in t["title"]
        for t in state["steps"]
    )
    assert p.request.get("/installation").status == 404
    assert (
        p.request.post(
            url,
            data={"action": "advance", "target": "OPLACHENO", "stage": item["stage"]},
            headers={"X-Entryx": "crm"},
        ).status
        == 409
    )
    assert (
        p.request.post(
            url,
            data={
                "action": "edit",
                "fields": {"stage": "OPLACHENO"},
                "stage": item["stage"],
            },
            headers={"X-Entryx": "crm"},
        ).status
        == 403
    )
    assert c.get("opportunities", item["id"])["stage"] == "IZGOTOVLENIE"
    print("2.1 and transition guards OK")
    # Point 14. Use a paid deal without typed values and an already read acceptance act.
    from crm_ui import paid_summary
    def read_act(kind):
        return "Итого 200 000 ₸" if kind == "acceptance_act" else ""
    assert paid_summary({}, None, read_act)[1:] == ("200000", "По акту")
    assert paid_summary({"doorsCount":"3"}, 0, read_act) == ("3", 0, "")
    assert paid_summary({}, None, lambda k: "Итого 200 ₸\nИтого 300 ₸" if k=="acceptance_act" else "")[1] is None
    paid_id = str(uuid4())
    c.data["opportunities"][paid_id] = {"id": paid_id, "name": "QA Маяк", "stage": "OPLACHENO"}
    previous_text = e.doc_text
    e.doc_text = lambda key, kind: (
        "D-1, D-2 / 2 doors / 200000 KZT" if key == paid_id and kind == "acceptance_act"
        else "" if key == paid_id else previous_text(key, kind)
    )
    p.goto("/crm#execution")
    paid = p.locator('.card:has-text("QA Маяк")')
    paid.wait_for()
    assert p.evaluate("[1,2,5,11,21,22].map(dealCount)") == [
        "1 сделка","2 сделки","5 сделок","11 сделок","21 сделка","22 сделки"
    ]
    for width in (320,390,430,1440):
        p.set_viewport_size({"width":width,"height":844})
        paid.scroll_into_view_if_needed()
        assert p.locator(".board > div:first-child").evaluate("""row => [...row.querySelectorAll(":scope > section")].every(
          (el,i,all) => el.scrollWidth <= el.clientWidth + 1 &&
            (!i || all[i-1].getBoundingClientRect().right <= el.getBoundingClientRect().left + 1)
        )""")
        assert p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        assert "2 двери" in paid.inner_text() and "200 000 ₸" in paid.inner_text().replace(chr(160)," ")
        if os.getenv("CRM_SCREEN_DIR"):
            p.screenshot(path=str(Path(os.environ["CRM_SCREEN_DIR"])/f"CRM-{width}.png"))
    paid.click()
    p.get_by_text("Сумма по акту",exact=True).first.wait_for()
    assert not c.get("opportunities",paid_id).get("customerContractSum")
    assert not errors, errors
    print("Paid card, plural forms and mobile headers OK")
    p.set_viewport_size({"width": 390, "height": 844})
    p.goto("/app?agent=manager&section=funnel")
    p.get_by_role("button", name="Калькулятор", exact=True).click()
    picker = p.get_by_role("dialog", name="Для какой сделки считаем?")
    picker.get_by_role("button", name="Закрыть", exact=True).click()
    picker.wait_for(state="hidden")
    p.get_by_role("button", name="Калькулятор", exact=True).click()
    picker.get_by_role("link", name="Без сделки, просто прикинуть цену").click()
    p.get_by_label("Название позиции").fill("Пробный расчёт")
    p.get_by_label("Цена за штуку у завода").fill("100000")
    p.locator("#totals").get_by_text("Сумма КП", exact=True).wait_for()
    p.reload()
    p.get_by_label("Название позиции").wait_for()
    assert p.get_by_label("Название позиции").input_value() == "Пробный расчёт"
    p.get_by_role("button", name="Готово, скрыть").click()
    assert not p.locator("#common-costs fieldset").is_visible()
    p.locator("#common-costs").get_by_role("button", name="Изменить").click()
    p.get_by_text("Ещё", exact=True).click()
    own_markup = p.get_by_label("Своя наценка", exact=True)
    own_markup.fill("25")
    p.get_by_role("button", name="Пробный расчёт Своя наценка 25%").wait_for()
    own_markup.fill("")
    p.get_by_role("button", name="Пробный расчёт", exact=False).filter(has_not_text="Своя наценка").wait_for()
    p.get_by_role("button", name="Сохранить расчёт").click()
    p.get_by_role("button", name="Расчёт 1", exact=False).wait_for()
    p.get_by_label("Цена за штуку у завода").fill("200000")
    p.get_by_role("button", name="Сохранить расчёт").click()
    p.get_by_role("button", name="Расчёт 2", exact=False).wait_for()
    p.get_by_role("button", name="Расчёт 1", exact=False).click()
    assert p.get_by_label("Цена за штуку у завода").input_value() == "100000"
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    from sales_book import book_of

    sverka = next(deal for deal in c.list("opportunities") if deal["name"] == "SVERKA")
    book_of(e).add(sverka["id"], "quote", {
        "quote_id": str(uuid4()), "factory": "Тестовый завод", "status": "received",
        "price": "150000", "quantity": 10, "currency": "KZT",
    })
    p.get_by_role("link", name="← Сегодня").click()
    p.get_by_role("button", name="Калькулятор", exact=True).click()
    picker.get_by_role("link", name="SVERKA", exact=False).click()
    p.get_by_role("heading", name="SVERKA", exact=True).wait_for()
    p.get_by_role("heading", name="Тестовый завод", exact=True).wait_for()
    p.get_by_role("button", name="Выбрать завод", exact=True).click()
    p.get_by_label("Цена за штуку у завода").wait_for()
    assert p.get_by_label("Цена за штуку у завода").input_value() == "15000"
    p.goto("/app?agent=manager&section=funnel")
    p.get_by_role("button", name="Калькулятор", exact=True).click()
    picker.get_by_role("link", name="SALES_NEW", exact=False).click()
    p.get_by_role("heading", name="SALES_NEW", exact=True).wait_for()
    p.get_by_role("link", name="← К сделке").click()
    p.get_by_role("link", name="Калькулятор сделки").wait_for()
    assert not errors, errors
    print("Manager calculator picker, deal and standalone draft OK")
    b.close()
sv.should_exit = True
