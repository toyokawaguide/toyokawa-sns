/**
 * さくっとPR 掲載申込フォーム（2026-08-02）
 *
 * これを1回実行するだけで、
 *   ① 申込フォームを新規作成
 *   ② 送信されたら「ライト記事キュー_v2」の PRキュー タブへ自動で1行追加（状態=申込）
 *   ③ 申込者へ受付メールを自動返信（控え付き）
 *   ④ 社長へ「申込が入りました」通知
 * まで全部そろいます。
 *
 * ■ 使い方（1回だけ）
 *   1. ブラウザで https://script.google.com/home を開く
 *   2. 左上の「新しいプロジェクト」をクリック
 *   3. 出てきたコードを全部消して、このファイルの中身を貼り付けて保存
 *      （※スプレッドシート側の Apps Script は開かない。既存コードに触れないため）
 *   4. 関数 setupPrForm を選んで実行（初回だけ権限の確認 → 許可）
 *   5. 実行ログに出てくる「公開URL」を、WPの募集ページに貼る
 *
 * ■ 2回目以降
 *   もう実行しなくてOK。項目を変えたいときだけ、フォームを直接編集してください。
 */

// ★このスクリプトは「ライト記事キュー」とは独立した単体プロジェクトとして動く。
//   スプレッドシートに付いている既存のスクリプトには一切触れない。
var SPREADSHEET_ID = '1grn6UiQf8HqxcRSB3tMiZBLWGQCT1H7fCUNqv5CBA7A';   // ★さくっとPRキュー（専用シート・2026-08-05分離）。旧IDに戻すと旧シートに空タブを作って PR001 から採番し直す事故になる（2026-09-15）

// ⚠️ 触るのはこのタブだけ。ライト記事の本番タブ「キュー」には絶対に触れない。
var SHEET_NAME = 'PRキュー';
var OWNER_MAIL = 'toyokawa.rentallife@gmail.com';   // 社長への通知先
var SITE_NAME  = '豊川ガイド';
var PUBLIC_FROM = 'info@toyokawaguide.com';   // ★申込者に見える差出人（2026-11-09 ドメイン移行）。Gmailの「他のアドレス」に登録済みのエイリアス
var SERIES     = 'さくっとPR';

/** 掲載基準（フォームの説明にも、受付メールにも同じ文面を使う） */
var POLICY = [
  '【お断りする内容】',
  '・アダルト、性風俗に関するもの',
  '・反社会的勢力に関係するもの',
  '・宗教の勧誘を目的とするもの',
  '・公序良俗に反する内容',
  '・特定の個人、団体への誹謗中傷を含むもの',
  '・法令に違反する、または違反のおそれがあるもの',
  '・事実と異なる表示や、誇大な表現を含むもの',
  '・その他、当サイトが不適切と判断したもの',
  '',
  '※内容によっては掲載をお断りする場合があります。あらかじめご了承ください。'
].join('\n');

/** PRキューの列（既存の並びに合わせる。後ろの5列は今回の申込フォーム用に追加） */
var COLS = ['ID', '公開希望日', '状態', '店名', 'ひとことキャッチ', 'ジャンル',
            'エリア・住所', '営業時間', '定休日', 'リンク', '特典・クーポン',
            '紹介文メモ', 'つぶやき', '備考',
            '申込者名', 'メールアドレス', '電話番号', '受付日時', '料金区分'];

/** フォームの質問（title は回答オブジェクトのキーになるので、変えたら MAP も直すこと） */
var QUESTIONS = [
  {t: 'お店・教室のお名前', req: true,  help: '記事の見出しに使います'},
  {t: 'ジャンル',           req: true,  help: '例：カフェ／美容室／学習塾／整体'},
  {t: 'ひとことキャッチ',   req: true,  help: '20文字くらい。例：「朝7時から開いてます」／改行するとその位置で行が変わります', long: true},
  {t: 'エリア・住所',       req: true,  help: '例：豊川市諏訪3丁目○○'},
  {t: '営業時間',           req: false, help: '空欄でもOK'},
  {t: '定休日',             req: false, help: '空欄でもOK'},
  {t: 'ホームページ・SNSのURL', req: false, help: '複数ある場合は改行で'},
  {t: '特典・クーポン',     req: false, help: '例：「この記事を見たと言うと1ドリンク無料」'},
  {t: '紹介してほしい内容', req: true,  help: '箇条書きで構いません。ここをもとに記事を書きます', long: true},
  {t: '読者へのひとこと',   req: false, help: '店主さんの言葉としてそのまま載せます', long: true},
  {t: 'ご担当者のお名前',   req: true,  help: ''},
  {t: 'メールアドレス',     req: true,  help: '完成イメージ（プレビュー）をこちらへお送りします'},
  {t: '電話番号',           req: false, help: ''}
];

/** 質問タイトル → PRキューの列名 */
var MAP = {
  'お店・教室のお名前': '店名',
  'ジャンル': 'ジャンル',
  'ひとことキャッチ': 'ひとことキャッチ',
  'エリア・住所': 'エリア・住所',
  '営業時間': '営業時間',
  '定休日': '定休日',
  'ホームページ・SNSのURL': 'リンク',
  '特典・クーポン': '特典・クーポン',
  '紹介してほしい内容': '紹介文メモ',
  '読者へのひとこと': 'つぶやき',
  'ご担当者のお名前': '申込者名',
  'メールアドレス': 'メールアドレス',
  '電話番号': '電話番号'
};

// ───────────────────────────── セットアップ ─────────────────────────────

function setupPrForm() {
  var ss = SpreadsheetApp.openById(SPREADSHEET_ID);
  var props = PropertiesService.getScriptProperties();
  var existing = props.getProperty('PR_FORM_ID');
  if (existing) {
    var f = FormApp.openById(existing);
    Logger.log('すでに作成済みです。\n公開URL: ' + f.getPublishedUrl() + '\n編集URL: ' + f.getEditUrl());
    return;
  }

  var form = FormApp.create(SITE_NAME + '「' + SERIES + '」掲載のお申し込み');
  form.setDescription(
    SITE_NAME + 'の広告コーナー「' + SERIES + '」への掲載申し込みフォームです。\n' +
    '送信いただくと、こちらで記事の下書きと画像を作り、完成イメージをメールでお送りします。\n' +
    '内容をご確認いただいてから公開しますので、送信した時点では公開されません。\n\n' +
    POLICY
  );
  form.setCollectEmail(false);
  form.setLimitOneResponsePerUser(false);
  form.setConfirmationMessage(
    'お申し込みありがとうございます。\n' +
    '完成イメージができ次第、ご入力のメールアドレスへお送りします（通常1〜2日以内・まれに数日いただく場合があります）。\n' +
    '内容の修正はメールへの返信でお受けします。'
  );

  QUESTIONS.forEach(function (q) {
    var item = q.long ? form.addParagraphTextItem() : form.addTextItem();
    item.setTitle(q.t).setRequired(!!q.req);
    if (q.help) item.setHelpText(q.help);
  });

  form.addCheckboxItem()
      .setTitle('掲載基準の確認')
      .setChoiceValues(['上記の掲載基準を確認し、同意します'])
      .setRequired(true);

  form.addParagraphTextItem()
      .setTitle('写真について')
      .setHelpText('写真がある場合は、このあと届く受付メールに添付して返信してください。'
                 + '（写真が無くてもカード型の画像で掲載できます）\nご要望があればこちらへ。')
      .setRequired(false);

  ensureSheet(ss);
  props.setProperty('PR_FORM_ID', form.getId());

  ScriptApp.newTrigger('onPrFormSubmit').forForm(form).onFormSubmit().create();

  Logger.log('できました。\n公開URL: ' + form.getPublishedUrl() + '\n編集URL: ' + form.getEditUrl());
}

function ensureSheet(ss) {
  var sh = ss.getSheetByName(SHEET_NAME);
  if (!sh) {   // ★2026-09-15: 勝手に作らない。タブが無い＝参照先が間違っている
    throw new Error('PRキュー タブが見つかりません。SPREADSHEET_ID が「さくっとPRキュー」を指しているか確認: ' + SPREADSHEET_ID);
  }
  var head = sh.getRange(1, 1, 1, Math.max(sh.getLastColumn(), 1)).getValues()[0];
  COLS.forEach(function (c) {                       // 足りない列だけ後ろに追加（既存は触らない）
    if (head.indexOf(c) === -1) {
      sh.getRange(1, head.length + 1).setValue(c);
      head.push(c);
    }
  });
  return sh;
}

// ───────────────────────────── 送信されたとき ─────────────────────────────


// メールアドレスの正規化（全角英数字・記号→半角、空白除去、小文字化）と厳密チェック（2026-09-17）
var MAIL_RE = /^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$/;
function normMail(v) {
  return String(v || '').normalize('NFKC').replace(/[\s\u3000]/g, '').replace(/＠/g, '@').replace(/。/g, '.').toLowerCase();
}
function onPrFormSubmit(e) {
  var ss = SpreadsheetApp.openById(SPREADSHEET_ID);
  var sh = ensureSheet(ss);
  var head = sh.getRange(1, 1, 1, sh.getLastColumn()).getValues()[0];

  var ans = {};
  e.response.getItemResponses().forEach(function (r) {
    ans[r.getItem().getTitle()] = String(r.getResponse() || '').trim();
  });

  var row = new Array(head.length).fill('');
  function put(col, val) {
    var i = head.indexOf(col);
    if (i >= 0) row[i] = val;
  }
  Object.keys(MAP).forEach(function (q) { put(MAP[q], ans[q] || ''); });

  put('ID', nextPrId(sh, head));
  put('状態', '申込');                 // 社長が確認して draft に変えると配信対象になる
  put('受付日時', Utilities.formatDate(new Date(), 'Asia/Tokyo', 'yyyy-MM-dd HH:mm'));
  put('料金区分', '無料');        // 当面すべて無料枠。有料商品は別途つくる予定（社長方針 2026-08-02）
  put('備考', ans['写真について'] || '');

  row[head.indexOf('メールアドレス')] = normMail(ans['メールアドレス'] || '');
  if (!MAIL_RE.test(row[head.indexOf('メールアドレス')])) {
    row[head.indexOf('備考')] = '⚠メールアドレス不正（届かない可能性）：' + (ans['メールアドレス'] || '') + '\n' + (row[head.indexOf('備考')] || '');
  }
  sh.appendRow(row);

  var id = row[head.indexOf('ID')];
  var shop = ans['お店・教室のお名前'] || '';
  // メールアドレスは全角→半角に正規化して使う（PR006不達事故の再発防止 2026-09-17）
  var to = normMail(ans['メールアドレス'] || '');
  var mailNg = !MAIL_RE.test(to);

  if (to && !mailNg) {
    sendToApplicant_({
      to: to,
      subject: '【' + SITE_NAME + '】' + SERIES + ' お申し込みを受け付けました（' + id + '）',
      body: [
        (ans['ご担当者のお名前'] || 'ご担当者') + ' 様',
        '',
        SITE_NAME + 'です。「' + SERIES + '」へのお申し込みありがとうございます。',
        '受付番号：' + id,
        '',
        '━━━━━━━━━━━━━━━━━━',
        '【重要】写真を載せたい方へ',
        'このメールに写真を添付して、そのまま返信してください（最大5枚・1枚でもOK）',
        '※お申し込みページで選んだ写真は、仕組みの都合で送信されていません',
        '（写真が無くてもカード型の画像で掲載できます）',
        '━━━━━━━━━━━━━━━━━━',
        '',
        'これから記事の下書きと画像を作り、完成イメージをこのメールアドレスへお送りします。',
        '（通常1〜2日以内・まれに数日いただく場合があります）',
        '※管理人からのご連絡・作業は、基本的に夜の時間帯となります。',
        '　ご返信が遅い時間や翌日以降になる場合がありますが、必ずお返事いたします。',
        '内容をご確認いただいてから公開しますので、まだ公開はされていません。',
        '',
        '───────────────',
        '■ お申し込み内容',
        'お店・教室：' + shop,
        'ジャンル：' + (ans['ジャンル'] || ''),
        'ひとことキャッチ：' + (ans['ひとことキャッチ'] || ''),
        'エリア・住所：' + (ans['エリア・住所'] || ''),
        '営業時間：' + (ans['営業時間'] || ''),
        '定休日：' + (ans['定休日'] || ''),
        'リンク：' + (ans['ホームページ・SNSのURL'] || ''),
        '特典・クーポン：' + (ans['特典・クーポン'] || ''),
        '',
        '紹介してほしい内容：',
        (ans['紹介してほしい内容'] || ''),
        '',
        '読者へのひとこと：',
        (ans['読者へのひとこと'] || ''),
        '───────────────',
        '',
        POLICY,
        '',
        SITE_NAME
      ].join('\n')
    });
  }

  if (mailNg) { shop = '⚠メール不達の可能性（アドレス不正：' + (ans['メールアドレス'] || '') + '）' + shop; }
  MailApp.sendEmail(OWNER_MAIL,
    '【申込】' + SERIES + ' ' + id + '：' + shop,
    ['さくっとPRの申し込みが入りました。',
     '',
     '受付番号：' + id,
     'お店：' + shop + '（' + (ans['ジャンル'] || '') + '）',
     '担当者：' + (ans['ご担当者のお名前'] || '') + ' / ' + to,
     '',
     'PRキュータブの一番下に「状態=申込」で入っています。',
     'プレビューは自動で申込者へ送られます。',
     '内容を確認して問題なければ、公開希望日を入れて 状態を draft にしてください。'
    ].join('\n'));
}

function nextPrId(sh, head) {
  var i = head.indexOf('ID');
  if (i < 0) throw new Error('ID 列がありません');
  if (sh.getLastRow() < 2) throw new Error('PRキューが空です（本番は必ず PR000 サンプル行がある）。参照先のシートを確認: ' + SPREADSHEET_ID);   // ★2026-09-15 PR001 からの振り直し事故を防ぐ
  var vals = sh.getRange(2, i + 1, sh.getLastRow() - 1, 1).getValues();
  var max = 0;
  vals.forEach(function (v) {
    var m = String(v[0] || '').match(/^PR(\d+)$/);
    if (m) max = Math.max(max, parseInt(m[1], 10));
  });
  return 'PR' + ('00' + (max + 1)).slice(-3);
}


/**
 * 申込者あてのメールを info@toyokawaguide.com 名義で送る（2026-11-09）。
 * GmailApp の from は Gmail の「他のアドレス」に登録済みのアドレスだけ使える。
 * 何らかの理由で使えないときは、受付メールが届かない方が困るので従来どおり MailApp で送る（差出人は Gmail のまま）。
 */
function sendToApplicant_(o) {
  try {
    GmailApp.sendEmail(o.to, o.subject, o.body, { from: PUBLIC_FROM, name: SITE_NAME });
  } catch (err) {
    console.warn('info@ 名義で送れなかったので通常送信に切り替え: ' + err);
    MailApp.sendEmail({ to: o.to, subject: o.subject, body: o.body, name: SITE_NAME });
  }
}

/**
 * 貼り替えたあとに1回だけ実行する（Gmail の権限の許可を出すため）。何も送らない。
 * 実行ログに「info@toyokawaguide.com を使えます」と出れば準備完了。
 */
function authorizeInfoMail() {
  var aliases = GmailApp.getAliases();
  if (aliases.indexOf(PUBLIC_FROM) >= 0) {
    console.log(PUBLIC_FROM + ' を使えます（準備完了）');
  } else {
    console.log('⚠ ' + PUBLIC_FROM + ' が Gmail の「他のアドレス」に見つかりません。登録済みのもの: ' + aliases.join(', '));
  }
}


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
