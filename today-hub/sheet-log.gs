/**
 * Today hub ↔ Google Sheet. Writes notes to the "Log" tab; lets the weekly content studio read
 * Log, X Posts, LinkedIn Posts and Content (nothing else).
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

// Reading (for the weekly content studio). Only these tabs can ever be read, even with the token:
// the Log, the posts you actually published (kept up to date by Instinct), and post stats.
const READABLE = ['Log', 'X Posts', 'LinkedIn Posts', 'Content'];

// GET /exec                         -> {"ok":true,"alive":true}  (quick check that the deployment works)
// GET /exec?token=…&tab=Log         -> {"ok":true,"tab":"Log","header":[…],"rows":[[…],…]}  (cells as displayed)
function doGet(e) {
  const p = (e && e.parameter) || {};
  if (!p.tab) return reply({ ok: true, alive: true });
  if (p.token !== TOKEN) return reply({ ok: false, error: 'unauthorised' });
  if (READABLE.indexOf(p.tab) < 0) return reply({ ok: false, error: 'tab not readable: ' + p.tab });
  const book = SHEET_ID ? SpreadsheetApp.openById(SHEET_ID) : SpreadsheetApp.getActiveSpreadsheet();
  const sheet = book.getSheetByName(p.tab);
  if (!sheet) return reply({ ok: true, tab: p.tab, header: [], rows: [], missing: true });
  const values = sheet.getDataRange().getDisplayValues();
  return reply({ ok: true, tab: p.tab, header: values[0] || [], rows: values.slice(1).filter(function (r) { return r.join('') !== ''; }) });
}

function reply(obj) {
  return ContentService.createTextOutput(JSON.stringify(obj)).setMimeType(ContentService.MimeType.JSON);
}
