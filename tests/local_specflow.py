"""Generated workbooks use the local Gladium reader, no cloud parsing."""

from io import BytesIO
from openpyxl import Workbook, load_workbook
from pathlib import Path
from dotenv import dotenv_values
import os
import time


def workbook(quantity):
    book = Workbook()
    sheet = book.active
    sheet.title = "Заказ"
    for col, label in {
        1: "Маркировка",
        2: "Наименование",
        4: "Кол-во, ед.",
        5: "Высота двери по коробке, мм",
        6: "Ширина двери по коробке, мм",
        7: "Открывание",
        12: "Окрас",
        14: "Доводчик",
        26: "Примечание (доп. информация)",
        29: "цена за шт БЕЗ ДОСТАВКИ",
        30: "стоимость",
    }.items():
        sheet.cell(19, col, label)
    for i, qty in enumerate([3, quantity], 1):
        for col, val in {
            1: f"Д-{i}",
            2: "Дверь противопожарная EI60",
            4: qty,
            5: 2100,
            6: 900 if i == 1 else 1000,
            7: "левое",
            12: "RAL 7035",
            14: "да",
            29: 125000,
            30: 125000 * qty,
        }.items():
            sheet.cell(19 + i, col, val)
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def live(a, task, did, page):
    from specflow_compare import Compare

    os.environ.update(
        SPECFLOW_API_KEY=dotenv_values(Path.home() / "pto" / ".env")[
            "SPECFLOW_API_KEY"
        ],
        SPECFLOW_BASE_URL="http://127.0.0.1:18003",
    )
    c = a.pto.compare = Compare.configured(a.pto)
    store = a.engine.store
    for kind, qty in [("spec", 4), ("spec_final", 5)]:
        a.engine.save_files(
            did,
            task,
            kind,
            [(kind + ".xlsx", workbook(qty))],
            "yulia",
            a.FILES_DIR,
            a.PUBLIC_URL,
        )
    os.environ["CRM_LOCAL_COMPARE"] = "1"
    page.locator("[data-action=startCompare]").click()
    page.wait_for_selector("#comparison.running")
    page.wait_for_selector('#comparison a[href*="/files/"]', timeout=45000)
    report = store.docs(did, "pto_result")[-1]
    file = next((a.FILES_DIR / did).glob(report["id"] + "_*"))
    download = page.request.get("/files/" + report["id"])
    assert download.ok and download.body() == file.read_bytes()
    assert load_workbook(BytesIO(download.body()), read_only=True).sheetnames
    print("UI live comparison, progress and XLSX OK", file.stat().st_size)
