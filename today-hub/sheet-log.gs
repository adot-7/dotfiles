/**
 * Today hub → Google Sheet "Log" tab.
 * Setup: open the sheet → Extensions → Apps Script → paste this file → set TOKEN to the "token" value
 * from ~/.config/today-hub/sheet.json → Deploy → New deployment → Web app
 * (Execute as: Me, Who has access: Anyone) → copy the /exec URL into sheet.json's "url".
 * "Anyone" is needed because the request comes from your laptop without a Google login; the token is what
 * stops other people from writing to your sheet, so keep it private.
 */
const TOKEN = 'PASTE_TOKEN_HERE';
const TAB = 'Log';
// Optional: the sheet's ID (from its URL). Needed only if this script was not created from inside the sheet.
const SHEET_ID = '';

function doPost(e) {
  let d;
  try { d = JSON.parse(e.postData.contents); } catch (err) { return reply({ ok: false, error: 'bad json' }); }
  if (!d || d.token !== TOKEN) return reply({ ok: false, error: 'unauthorised' });

  const lock = LockService.getScriptLock();
  lock.waitLock(10000);
  try {
    const book = SHEET_ID ? SpreadsheetApp.openById(SHEET_ID) : SpreadsheetApp.getActiveSpreadsheet();
    const sheet = book.getSheetByName(TAB);
    if (!sheet) return reply({ ok: false, error: 'no tab named ' + TAB });
    const row = sheet.getLastRow() + 1;
    // columns: Date & time IST | Type | Entry | Links / attachments / transcript | Used in post
    sheet.getRange(row, 2, 1, 3).setNumberFormat('@');        // text as written: no formulas, dates or numbers
    sheet.getRange(row, 1).setNumberFormat('dd mmm yyyy, hh:mm');
    sheet.getRange(row, 1, 1, 4).setValues([[new Date(d.epochMs || Date.now()), String(d.type || 'log'),
                                             String(d.entry || ''), String(d.links || '')]]);
    return reply({ ok: true, row: row });
  } finally {
    lock.releaseLock();
  }
}

// Visiting the /exec URL in a browser should show {"ok":true,"alive":true}: a quick check that the deployment is reachable.
function doGet() { return reply({ ok: true, alive: true }); }

function reply(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
