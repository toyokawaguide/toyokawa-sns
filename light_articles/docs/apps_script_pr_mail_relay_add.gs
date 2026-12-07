// ───────────────────── GitHub からのメール送信口（2026-12-08 追加） ─────────────────────
// 理由: XSERVER のメールサーバーが海外IP（GitHub Actions）からの送信を拒否する
//       （554 5.7.1 Client host rejected: Access denied）。12/6〜PR022 の完成イメージが30分おきに失敗していた。
//       Google の中から GmailApp（from: info@）で送れば、XSERVER の守りを弱めずに送れる（受付メールと同じルート）。
// 守り:
//   ① 合言葉（スクリプトのプロパティ MAIL_RELAY_SECRET）が一致しないと送らない
//   ② 宛先は「PRキューのメールアドレス列にある人」か社長だけ（よその人には絶対に送れない）
//   ③ 控えは必ず社長へ Bcc
//   ④ 添付は5枚・合計15MBまで、件名200字・本文2万字まで
// 使い方: setupMailRelay を1回実行 → 「デプロイ」→「新しいデプロイ」→ 種類「ウェブアプリ」
//         （実行するユーザー＝自分 ／ アクセスできるユーザー＝全員）→ 出てきたURLを GitHub の Secrets へ

function setupMailRelay() {
  var props = PropertiesService.getScriptProperties();
  var s = props.getProperty('MAIL_RELAY_SECRET');
  if (!s) {
    s = Utilities.getUuid().replace(/-/g, '') + Utilities.getUuid().replace(/-/g, '');
    props.setProperty('MAIL_RELAY_SECRET', s);
  }
  console.log('合言葉（GitHub の PR_MAIL_RELAY_SECRET に貼る）: ' + s);
  var ok = GmailApp.getAliases().indexOf(PUBLIC_FROM) >= 0;
  console.log(ok ? (PUBLIC_FROM + ' を使えます（準備完了）') : ('⚠ ' + PUBLIC_FROM + ' が Gmail の「他のアドレス」に見つかりません'));
}

function relayJson_(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}

function isAllowedRecipient_(to) {
  if (to === normMail(OWNER_MAIL)) return true;
  var sh = SpreadsheetApp.openById(SPREADSHEET_ID).getSheetByName(SHEET_NAME);
  var vals = sh.getDataRange().getValues();
  var col = vals[0].indexOf('メールアドレス');
  if (col < 0) return false;
  for (var i = 1; i < vals.length; i++) {
    if (normMail(vals[i][col]) === to) return true;
  }
  return false;
}

function doPost(e) {
  try {
    var d = JSON.parse(e.postData.contents);
    var secret = PropertiesService.getScriptProperties().getProperty('MAIL_RELAY_SECRET');
    if (!secret || String(d.secret || '') !== secret) return relayJson_({ ok: false, error: '合言葉が違います' });

    var to = normMail(d.to);
    if (!MAIL_RE.test(to)) return relayJson_({ ok: false, error: '宛先の形がおかしい' });
    if (!isAllowedRecipient_(to)) return relayJson_({ ok: false, error: '宛先がPRキューにありません' });

    var subject = String(d.subject || '');
    var body = String(d.body || '');
    if (!subject || !body) return relayJson_({ ok: false, error: '件名か本文が空' });
    if (subject.length > 200 || body.length > 20000) return relayJson_({ ok: false, error: '件名か本文が長すぎる' });

    var atts = d.attachments || [];
    if (atts.length > 5) return relayJson_({ ok: false, error: '添付は5枚まで' });
    var blobs = [], total = 0;
    for (var i = 0; i < atts.length; i++) {
      var bytes = Utilities.base64Decode(String(atts[i].b64 || ''));
      total += bytes.length;
      blobs.push(Utilities.newBlob(bytes, String(atts[i].mime || 'image/png'), String(atts[i].name || ('image' + (i + 1) + '.png'))));
    }
    if (total > 15 * 1024 * 1024) return relayJson_({ ok: false, error: '添付が大きすぎる（15MBまで）' });

    // from が使えないときは送らずにエラーを返す（Gmail名義で送ってしまわない＝送った側が赤で気づく）
    GmailApp.sendEmail(to, subject, body, { from: PUBLIC_FROM, name: SITE_NAME, bcc: OWNER_MAIL, attachments: blobs });
    return relayJson_({ ok: true });
  } catch (err) {
    return relayJson_({ ok: false, error: String(err) });
  }
}
