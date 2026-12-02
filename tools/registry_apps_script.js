/**
 * Реестр платежей Entryx: веб-приложение Apps Script, через которое мост (bridge/registry.py) ставит
 * счёт на аванс заводу строкой в таблицу. Ключей Google у моста нет — пишет сам скрипт от имени владельца таблицы.
 *
 * Установка (один раз):
 * 1. Откройте таблицу «Реестр платежей» → Расширения → Apps Script, вставьте этот файл.
 * 2. Проект → Настройки → Свойства скрипта: TOKEN = длинная случайная строка (та же, что REGISTRY_TOKEN в bridge/.env).
 * 3. Развернуть → Новое развертывание → Веб-приложение: «Выполнять от имени: я», «Доступ: все».
 * 4. URL развертывания → REGISTRY_WEBHOOK_URL в bridge/.env, ссылка на таблицу → REGISTRY_SHEET_URL.
 *
 * Колонки листа «Реестр платежей»: № | Сервис | Поставщик | Описание | Период | Срок оплаты | Сумма | Валюта | Комментарии
 */
const SHEET = 'Реестр платежей';

function doPost(e) {
  const out = (obj) => ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
  try {
    const body = JSON.parse(e.postData.contents);
    const token = PropertiesService.getScriptProperties().getProperty('TOKEN');
    if (!token || body.token !== token) return out({ok: false, error: 'неверный токен'});
    const r = body.row || {};
    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = ss.getSheetByName(SHEET) || ss.getSheets()[0];
    const lock = LockService.getScriptLock();
    lock.waitLock(20000);
    try {
      // Первая строка без поставщика и суммы — свободная (шаблон с «1» в колонке № тоже считается свободным).
      const values = sheet.getDataRange().getValues();
      let at = values.findIndex((v, i) => i > 0 && !v[2] && !v[6]);
      if (at < 0) at = values.length;
      const num = at; // строка 2 → № 1
      sheet.getRange(at + 1, 1, 1, 9).setValues([[
        num, r.service || 'Аванс заводу', r.supplier || '', r.description || '', r.period || '',
        r.due || '', r.amount || '', r.currency || 'KZT', r.comment || '',
      ]]);
      SpreadsheetApp.flush();
      return out({ok: true, url: ss.getUrl() + '#gid=' + sheet.getSheetId() + '&range=A' + (at + 1)});
    } finally {
      lock.releaseLock();
    }
  } catch (err) {
    return out({ok: false, error: String(err)});
  }
}
