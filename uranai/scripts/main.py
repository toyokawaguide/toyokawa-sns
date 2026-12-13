"""
占い配信オーケストレーター（メインエントリポイント）
====================================================

毎朝6時 JST に GitHub Actions cron から起動される。

【実行フロー】
1. 今日の日付・曜日を確定
2. ラッキースポット選定（select_lucky_spot.py）
3. 文脈ヒント生成（context_hints.py）
4. 占い記事生成（generate_text.py：テンプレ＋プレースホルダ方式）
5. 画像生成（generate_image.py：曜日別レイアウト・WP+IG）
6. WP 投稿（post_wordpress.py）※--publish 時のみ。それ以外は下書き保存
7. SNS 投稿・配信ログ記録 ※Phase 3 で実装

【使い方】
  # dry-run（ダミーデータ・¥0・WP下書き更新あり）
  python main.py --date 2026-05-11 --dry

  # 実API（Anthropic API課金あり・WP下書きに保存）
  python main.py --date 2026-05-11

  # 実API＋本番公開（Phase 3 で実装予定）
  python main.py --date 2026-05-11 --publish

【現状】
- Phase 2 完了：記事生成＋画像生成＋WP下書き保存
- Phase 3 未実装：本番公開・SNS投稿・配信ログ記録
"""
from __future__ import annotations
import os
import sys
import json
import argparse
import base64
import html
import dataclasses
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

import requests

sys.stdout.reconfigure(encoding="utf-8")

ROOT = Path(__file__).resolve().parent.parent
OUTPUT_DIR = ROOT / "output"
RAW_DIR = OUTPUT_DIR / "raw"
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
RAW_DIR.mkdir(parents=True, exist_ok=True)


def _items_to_jsonable(items):
    """bridge保存用に items（ArticleItem dataclass のリスト）を JSON 化可能な dict のリストへ。
    （2026-06-20 真因修正：従来 "items": items を json.dumps→"ArticleItem is not JSON serializable"で
     bridge保存が毎回失敗→bridge未連携→毎朝フォールバック再生成→WPタイムアウトでSNSスキップの連鎖だった）
    generate_reel は dict/dataclass 両対応、post_all_sns は data(dict)を使うので消費側はそのままでOK。"""
    out = []
    for it in (items or []):
        if isinstance(it, dict):
            out.append(it)
        elif dataclasses.is_dataclass(it) and not isinstance(it, type):
            out.append(dataclasses.asdict(it))
        else:
            out.append(getattr(it, "__dict__", {}) or {})
    return out

# .env 読み込み（claude/.env を優先・占い/.env もフォールバック）
from dotenv import load_dotenv
for env_path in [
    ROOT.parent / "claude" / ".env",
    ROOT / ".env",
]:
    if env_path.exists():
        load_dotenv(env_path, override=True)
        break

# ローカルモジュール
import config
from select_lucky_spot import select_lucky_spot
from context_hints import build_context_hints, get_planetary_ruler, get_moon_phase
from notify_failure import notify_uranai_failure
from generate_text import generate_uranai_article_template
from generate_image import generate_image

JST = timezone(timedelta(hours=9))
WEEKDAY_KEYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
WEEKDAY_JP = ["月", "火", "水", "木", "金", "土", "日"]

# WP下書き付け先（dry-run/通常時に使用）
DRAFT_POST_IDS = {
    "mon": 30318, "tue": 30370, "wed": 30372, "thu": 30374,
    "fri": 30376, "sat": 30378, "sun": 30380,
}


def get_today_jst() -> date:
    return datetime.now(JST).date()


def build_extra(weekday_key: str, target_date: date) -> dict | None:
    """金/土/日 用の追加入力を構築"""
    if weekday_key == "fri":
        try:
            from load_groups import load_birthyear_group, get_week_number
            week = get_week_number(target_date, weekday_kind="fri")
            rows = load_birthyear_group(week)
            years = [r.get("生まれ年") for r in rows if r.get("生まれ年")]
            return {"years": years} if years else None
        except Exception as e:
            print(f"  [warn] load_birthyear_group failed: {e}")
            return None
    if weekday_key == "sat":
        try:
            from load_groups import load_town_group, get_week_number
            week = get_week_number(target_date, weekday_kind="sat")
            rows = load_town_group(week)
            towns = [r.get("町名") for r in rows if r.get("町名")]
            return {"towns": towns} if towns else None
        except Exception as e:
            print(f"  [warn] load_town_group failed: {e}")
            return None
    if weekday_key == "sun":
        # 過去6日（月〜土）のスポットを weekly_logs として渡す
        weekly_logs = []
        for i in range(6, 0, -1):
            past_d = target_date - timedelta(days=i)
            try:
                past_spot = select_lucky_spot(past_d)
                weekly_logs.append({
                    "date": past_d.isoformat(),
                    "weekday": WEEKDAY_JP[past_d.weekday()],
                    "lucky_spot": past_spot.name,
                })
            except Exception:
                pass
        return {"weekly_logs": weekly_logs} if weekly_logs else None
    return None


def fix_sunday_spots_week(data: dict, target_date: date) -> dict:
    """日曜の data に spots_week が無ければ補完"""
    if data.get("spots_week"):
        return data
    spots_week = {}
    for i, key in enumerate(["mon", "tue", "wed", "thu", "fri", "sat"]):
        past_d = target_date - timedelta(days=6 - i)
        try:
            spots_week[key] = select_lucky_spot(past_d).name
        except Exception:
            spots_week[key] = "-"
    data["spots_week"] = spots_week
    return data


def check_already_published(target_date: date) -> bool:
    """今日の占い記事が既にWPで公開済みか判定（保険cron冪等チェック用）

    今日の post_id が status=publish かつ slug=uranai-YYYYMMDD なら True。
    06:00 が成功済みの時に 09:00 保険cron が二重投稿しないためのガード。
    判定不能（認証無し・API失敗等）は False を返し、配信を試みる側に倒す。
    """
    wk = WEEKDAY_KEYS[target_date.weekday()]
    post_id = DRAFT_POST_IDS.get(wk)
    if not post_id:
        return False
    WP_URL = os.getenv("WP_URL")
    if not (WP_URL and os.getenv("WP_USERNAME") and os.getenv("WP_PASSWORD")):
        return False
    creds = f"{os.getenv('WP_USERNAME')}:{os.getenv('WP_PASSWORD')}"
    token = base64.b64encode(creds.encode()).decode()
    try:
        r = requests.get(
            f"{WP_URL}/wp-json/wp/v2/posts/{post_id}",
            params={"context": "edit"},
            headers={"Authorization": f"Basic {token}"},
            timeout=30,
        )
        if r.status_code != 200:
            return False
        j = r.json()
        expect_slug = f"uranai-{target_date.strftime('%Y%m%d')}"
        return j.get("status") == "publish" and j.get("slug") == expect_slug
    except Exception:
        return False


def update_wp_post(post_id: int, title: str, content: str,
                    eyecatch_path: Path | None = None,
                    *, publish: bool = False,
                    ig_eyecatch_path: Path | None = None,
                    ig2_eyecatch_path: Path | None = None,
                    reel_video_path: Path | None = None,
                    slug: str | None = None) -> dict:
    """WP の指定 post を更新（status=draft or publish）

    Returns: {"preview_url"|"link", "wp_image_url", "ig_image_url", "reel_video_url"}
    """
    WP_URL = os.getenv("WP_URL")
    if not WP_URL:
        return {"error": "WP_URL not set"}
    creds = f"{os.getenv('WP_USERNAME')}:{os.getenv('WP_PASSWORD')}"
    token = base64.b64encode(creds.encode()).decode()
    headers_post = {"Authorization": f"Basic {token}", "Content-Type": "application/json"}
    headers_up = {"Authorization": f"Basic {token}"}

    def _content_type(name: str) -> str:
        n = name.lower()
        if n.endswith(".mp4"):
            return "video/mp4"
        if n.endswith(".jpg") or n.endswith(".jpeg"):
            return "image/jpeg"
        if n.endswith(".gif"):
            return "image/gif"
        return "image/png"

    def _req_post(url, *, headers, data, timeout, what="WP通信"):
        """接続タイムアウト等に強い POST（XSERVERがGHA海外IPを一時遮断する事象の対策・2026-06-19）。
        最大3回・8/16秒バックオフ。最終失敗でも例外を投げず None を返す（呼び出し側で graceful 処理）。
        ※従来は requests.post が connect timeout で例外→パイプライン全体がクラッシュし、
          『記事は公開されたのにSNSが出ない＋再生成ロック』の連鎖障害になっていた（2026-06-19）。"""
        import time as _t
        last = None
        for attempt in range(1, 4):
            try:
                return requests.post(url, headers=headers, data=data, timeout=timeout)
            except Exception as e:
                last = str(e)
                if attempt < 3:
                    print(f"  [retry] {what} 接続失敗（{attempt}/3）→ {8*attempt}秒後に再試行: {last[:120]}")
                    _t.sleep(8 * attempt)
        print(f"  [warn] {what} 通信失敗（リトライ尽きた）: {last}")
        return None

    def _upload_media(p: Path) -> tuple[int | None, str | None]:
        with open(p, "rb") as f:
            blob = f.read()
        uph = {**headers_up,
               "Content-Disposition": f'attachment; filename="{p.name}"',
               "Content-Type": _content_type(p.name)}
        r = _req_post(f"{WP_URL}/wp-json/wp/v2/media", headers=uph, data=blob,
                      timeout=(20, 180), what=f"メディアアップロード({p.name})")
        if r is not None and r.status_code in (200, 201):
            j = r.json()
            return j["id"], j.get("source_url")
        if r is not None:
            print(f"  [warn] メディアアップロード失敗 {p.name}: HTTP {r.status_code}")
        return None, None

    wp_media_id = None
    wp_image_url = None
    if eyecatch_path and eyecatch_path.exists():
        wp_media_id, wp_image_url = _upload_media(eyecatch_path)

    ig_image_url = None
    if ig_eyecatch_path and ig_eyecatch_path.exists():
        _, ig_image_url = _upload_media(ig_eyecatch_path)

    ig2_image_url = None   # カルーセル2枚目（4位〜最下位・2026-10-11）
    if ig2_eyecatch_path and ig2_eyecatch_path.exists():
        _, ig2_image_url = _upload_media(ig2_eyecatch_path)

    reel_video_url = None
    if reel_video_path and reel_video_path.exists():
        _, reel_video_url = _upload_media(reel_video_path)

    # XSERVER WAF対策：content + status を1回で送ると 403 になることがあるため、
    # ①content・タイトル・アイキャッチを draft で更新 → ②publish なら status だけ別リクエスト で切替
    payload1 = {"title": title, "content": content, "status": "draft"}
    if slug:
        payload1["slug"] = slug
        # slug=uranai-YYYYMMDD から公開日を配信日に設定。
        # これが無いと draft作成日のまま公開され URL(/YYYY/MM/DD/)がズレ
        # X予約投稿リンク404＋トップ最新非表示になる（2026-05-19 障害の真因）
        #
        # 2026-05-25 修正：時刻部分を「現在時刻」に変更（旧: 06:00 固定）。
        # 旧仕様だと cron 5:00 発火時に date=06:00（未来）となり、WPが
        # status=publish 送っても future に強制→ WP_CRON 待ちになる。
        # 06:00 前後にサイトアクセス無いと WP_CRON が動かず future 残留→
        # 「予約投稿失敗」マーク。現在時刻にすれば必ず過去時刻＝即 publish。
        ymd = slug.split("uranai-")[-1]
        if len(ymd) == 8 and ymd.isdigit():
            from datetime import datetime as _dt, timezone as _tz, timedelta as _td
            _jst = _tz(_td(hours=9))
            _now = _dt.now(_jst)
            payload1["date"] = (
                f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
                f"T{_now.strftime('%H:%M:%S')}"
            )
    if wp_media_id:
        payload1["featured_media"] = wp_media_id
    body1 = json.dumps(payload1, ensure_ascii=False).encode("utf-8")
    r1 = _req_post(f"{WP_URL}/wp-json/wp/v2/posts/{post_id}", headers=headers_post, data=body1,
                   timeout=(20, 60), what="WP本文更新")
    if r1 is None:
        return {"error": "WP draft update failed: 接続不可（タイムアウト・リトライ尽きた）"}
    if r1.status_code != 200:
        return {"error": f"WP draft update failed: {r1.status_code} {r1.text[:200]}"}

    if publish:
        body2 = json.dumps({"status": "publish"}, ensure_ascii=False).encode("utf-8")
        r2 = _req_post(f"{WP_URL}/wp-json/wp/v2/posts/{post_id}", headers=headers_post, data=body2,
                       timeout=(20, 60), what="WP公開切替")
        if r2 is None:
            return {"error": "WP publish failed: 接続不可（タイムアウト・リトライ尽きた）"}
        if r2.status_code != 200:
            return {"error": f"WP publish failed: {r2.status_code} {r2.text[:200]}"}
        j = r2.json()
    else:
        j = r1.json()

    return {
        "preview_url": f"{WP_URL}/?p={post_id}&preview=true",
        "link": j.get("link") or f"{WP_URL}/?p={post_id}",
        "wp_image_url": wp_image_url,
        "ig_image_url": ig_image_url,
        "ig2_image_url": ig2_image_url,
        "reel_video_url": reel_video_url,
        "status": j.get("status"),
    }


def update_homepage_uranai_card(post_url: str, title: str, image_url: str | None,
                                 target_date: date, *, page_id: int = 25,
                                 dry: bool = False) -> dict:
    """トップ固定ページ(ID=25)の「占いコーナー」カードを当日の記事に更新する。

    占いカテゴリ(711)はSWELLの「投稿リスト除外」設定のため動的ブロックでは表示
    できない（"記事が見つかりませんでした"になる）。そこで .uranai-spot-card
    グループの中身を、当日記事を指す静的カードHTMLで毎日上書きして最新化する。
    ※メイン配信フローを絶対に止めないよう、呼び出し側で try/except する前提。
    """
    WP_URL = os.getenv("WP_URL")
    if not (WP_URL and os.getenv("WP_USERNAME") and os.getenv("WP_PASSWORD")):
        return {"status": "skip", "reason": "no_creds"}
    if not (post_url and image_url and title):
        return {"status": "skip", "reason": "missing_data"}

    creds = f"{os.getenv('WP_USERNAME')}:{os.getenv('WP_PASSWORD')}"
    token = base64.b64encode(creds.encode()).decode()
    auth_header = {"Authorization": f"Basic {token}"}

    r = requests.get(
        f"{WP_URL}/wp-json/wp/v2/pages/{page_id}",
        params={"context": "edit", "_fields": "content"},
        headers=auth_header, timeout=30,
    )
    if r.status_code != 200:
        return {"status": "failed", "error": f"fetch {r.status_code}"}
    raw = r.json()["content"]["raw"]

    GROUP_OPEN = '<!-- wp:group {"className":"uranai-spot-card"} -->'
    gstart = raw.find(GROUP_OPEN)
    if gstart < 0:
        return {"status": "skip", "reason": "spot_card_group_not_found"}
    gend = raw.find("<!-- /wp:group -->", gstart)
    if gend < 0:
        return {"status": "skip", "reason": "group_end_not_found"}
    gend_full = gend + len("<!-- /wp:group -->")

    e_url = html.escape(post_url, quote=True)
    e_img = html.escape(image_url, quote=True)
    e_title = html.escape(title)
    date_iso = target_date.strftime("%Y-%m-%d")
    date_jp = f"{target_date.year}年{target_date.month:02d}月{target_date.day:02d}日"

    new_group = (
        GROUP_OPEN + "\n"
        '<div class="wp-block-group uranai-spot-card">\n'
        "<!-- wp:html -->\n"
        '<div class="uranai-feature-wrap">\n'
        '<ul class="p-postList -type-card -pc-col1 -sp-col1">\n'
        '<li class="p-postList__item">\n'
        f'<a href="{e_url}" class="p-postList__link">\n'
        '<div class="p-postList__thumb c-postThumb">\n'
        '<figure class="c-postThumb__figure">\n'
        f'<img src="{e_img}" alt="" class="c-postThumb__img u-obf-cover" width="1024" height="576" loading="lazy">\n'
        "</figure>\n</div>\n"
        '<div class="p-postList__body">\n'
        f'<h2 class="p-postList__title">{e_title}</h2>\n'
        '<div class="p-postList__meta">\n'
        '<div class="p-postList__times c-postTimes u-thin">\n'
        f'<time class="c-postTimes__posted icon-posted" datetime="{date_iso}" aria-label="公開日">{date_jp}</time>\n'
        "</div>\n"
        '<span class="p-postList__cat u-thin icon-folder">占い</span>\n'
        "</div>\n</div>\n</a>\n</li>\n</ul>\n</div>\n"
        "<style>\n"
        ".uranai-feature-wrap{max-width:800px;margin:0 auto;}\n"
        ".uranai-feature-wrap .p-postList__item{width:100%!important;float:none!important;}\n"
        "</style>\n"
        "<!-- /wp:html -->\n"
        "</div>\n"
        "<!-- /wp:group -->"
    )
    new_raw = raw[:gstart] + new_group + raw[gend_full:]
    if new_raw == raw:
        return {"status": "nochange"}
    if dry:
        return {"status": "dry_ok", "new_len": len(new_raw)}

    headers_post = {**auth_header, "Content-Type": "application/json"}
    body = json.dumps({"content": new_raw}, ensure_ascii=False).encode("utf-8")
    resp = requests.post(f"{WP_URL}/wp-json/wp/v2/pages/{page_id}",
                         headers=headers_post, data=body, timeout=30)
    if resp.status_code != 200:
        return {"status": "failed", "error": f"{resp.status_code} {resp.text[:150]}"}
    return {"status": "ok", "post_url": post_url}


def post_all_sns(weekday_key, data, spot, target_date, post_url, ig_image_url, reel_video, ig2_image_url=None):
    """X / Threads / Instagram(Feed+Reels) へ投稿。run_pipeline と run_sns_only 共通。
    ★既投稿マーカー(sns_done_{date}.json) で、リトライ時に成功済みの媒体は再投稿しない
      （= 朝6:00/6:30/7:00/8:00 を何度走らせても二重投稿にならない自動リトライの要）。
      マーカーは GHA キャッシュで各リトライ間に引き継ぐ。"""
    from post_x_uranai import post_x_uranai
    from post_threads_uranai import post_threads_uranai
    from post_instagram_uranai import (post_instagram_uranai,
                                        post_instagram_uranai_reel_resumable)
    done_file = OUTPUT_DIR / f"sns_done_{target_date}.json"
    done = {}
    if done_file.exists():
        try:
            done = json.loads(done_file.read_text(encoding="utf-8"))
            posted = [k for k, v in done.items() if v == "ok"]
            if posted:
                print(f"  ✅ 既投稿マーカー: {posted} は再投稿しません（リトライ二重投稿防止）")
        except Exception:
            done = {}
    def mark(platform):
        done[platform] = "ok"
        try:
            done_file.parent.mkdir(parents=True, exist_ok=True)
            done_file.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
    sns_results = {}

    print("  [X]")
    if done.get("x") == "ok":
        print("     [skip] 既投稿済み"); sns_results["x"] = {"status": "already_posted"}
    else:
        x_res = post_x_uranai(weekday_key=weekday_key, data=data, spot=spot,
                              target_date=target_date, post_url=post_url, dry=False)
        print(f"     status={x_res['status']}  url={x_res.get('url')}")
        sns_results["x"] = x_res
        if x_res.get("status") == "ok": mark("x")

    print("  [Threads]")
    if done.get("threads") == "ok":
        print("     [skip] 既投稿済み"); sns_results["threads"] = {"status": "already_posted"}
    else:
        th_res = post_threads_uranai(weekday_key=weekday_key, data=data, spot=spot,
                                     target_date=target_date, post_url=post_url, dry=False)
        print(f"     status={th_res['status']}  post_id={th_res.get('post_id')}")
        sns_results["threads"] = th_res
        if th_res.get("status") == "ok": mark("threads")

    print("  [Instagram Feed]")
    if done.get("instagram") == "ok":
        print("     [skip] 既投稿済み"); sns_results["instagram"] = {"status": "already_posted"}
    elif not ig_image_url:
        print("     [skip] IG画像URL未取得")
        sns_results["instagram"] = {"status": "skipped", "reason": "no_ig_url"}
    else:
        ig_res = post_instagram_uranai(weekday_key=weekday_key, data=data, spot=spot,
                                       target_date=target_date, ig_image_url=ig_image_url,
                                       ig_image_url2=ig2_image_url, dry=False)
        print(f"     status={ig_res['status']}  post_id={ig_res.get('post_id')}")
        sns_results["instagram"] = ig_res
        if ig_res.get("status") == "ok": mark("instagram")

    print("  [Instagram Reels（Resumable Upload）]")
    if done.get("instagram_reel") == "ok":
        print("     [skip] 既投稿済み"); sns_results["instagram_reel"] = {"status": "already_posted"}
    elif not (reel_video and Path(reel_video).exists()):
        print(f"     [skip] Reel動画ファイル未生成: {reel_video}")
        sns_results["instagram_reel"] = {"status": "skipped", "reason": "no_reel_file"}
    else:
        ig_reel_res = post_instagram_uranai_reel_resumable(
            weekday_key=weekday_key, data=data, spot=spot,
            target_date=target_date, video_path=reel_video, cover_path=None, dry=False)
        print(f"     status={ig_reel_res['status']}  post_id={ig_reel_res.get('post_id')}")
        sns_results["instagram_reel"] = ig_reel_res
        if ig_reel_res.get("status") == "ok": mark("instagram_reel")

    # YouTube ショート（2026-09-29 追加・YT_SHORTS_ENABLED=1 の時だけ動く／失敗してもここで止めない）
    print("  [YouTube ショート]")
    if done.get("youtube_short") == "ok":
        print("     [skip] 既投稿済み"); sns_results["youtube_short"] = {"status": "already_posted"}
    elif reel_video and Path(reel_video).exists():
        try:
            sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "youtube_shorts"))
            import re
            import youtube_shorts
            from caption import make_instagram_reel_caption
            cap = make_instagram_reel_caption(weekday_key, data, spot, target_date)
            head = cap.strip().splitlines()[0].strip("✨ ")                 # 例：2026年9/29(火)の占い・血液型
            head = re.sub(r"^\d{4}年", "", head)
            spot_name = getattr(spot, "name", "") or ""
            title = f"{head}｜今日のラッキースポットは{spot_name}" if spot_name else head
            desc = (f"{cap}\n\n▼今日の占い（全項目）\n{post_url}\n\n"
                    "豊川市の地域情報サイト「豊川ガイド」が毎朝お届けする占いです。")
            yt = youtube_shorts.post_short(reel_video, title, desc,
                                           tags=["豊川市", "豊川ガイド", "とよサポ", "今日の占い", "占い", "愛知県"],
                                           bgm=os.environ.get("YT_BGM_URANAI", "uranai"), log=lambda m: print("     " + m))
        except Exception as e:
            yt = {"status": "error", "error": str(e)[:200]}
        print(f"     status={yt.get('status')}  {yt.get('url') or yt.get('reason') or yt.get('error') or ''}")
        sns_results["youtube_short"] = yt
        if yt.get("status") == "ok": mark("youtube_short")

    return sns_results


def _threads_already_posted(target_date: date, weekday_jp: str) -> bool:
    """Threadsの実投稿一覧に本日の占いがあるか（曜日付き日付キーで判定・全曜日対応）。
    チェック失敗時は False（従来動作で投稿続行・安全側=投稿優先）。"""
    tok = os.environ.get("THREADS_ACCESS_TOKEN")
    if not tok:
        return False
    try:
        import requests as _rq
        r = _rq.get("https://graph.threads.net/v1.0/me/threads",
                    params={"fields": "text,timestamp", "limit": 10, "access_token": tok},
                    timeout=30)
        key = f"{target_date.month}/{target_date.day}({weekday_jp})"
        for m in r.json().get("data", []):
            if key in (m.get("text") or ""):
                return True
    except Exception as e:
        print(f"  [warn] Threads実投稿チェック失敗（続行）: {e}")
    return False


def _ig_posted_media_types(target_date: date, weekday_jp: str) -> set:
    """Instagramの実投稿一覧にある本日の占いの media_type の集合（IMAGE=フィード / VIDEO=リール）。
    2026-10-02：媒体ごとのスキップ判定用。失敗時は空集合（＝投稿続行の安全側）"""
    tok = os.environ.get("META_ACCESS_TOKEN")
    if not tok:
        return set()
    try:
        import requests as _rq
        ig = os.environ.get("INSTAGRAM_ACCOUNT_ID") or os.environ.get("IG_USER_ID") or "17841467629335560"
        r = _rq.get(f"https://graph.facebook.com/v21.0/{ig}/media",
                    params={"fields": "caption,media_type,timestamp", "limit": 12, "access_token": tok}, timeout=30)
        key = f"{target_date.month}/{target_date.day}({weekday_jp})"
        return {m.get("media_type") for m in r.json().get("data", []) if key in (m.get("caption") or "")}
    except Exception as e:
        print(f"  [warn] Instagram実投稿(種別)チェック失敗（続行）: {e}")
        return set()


def _ig_already_posted(target_date: date, weekday_jp: str) -> bool:
    """Instagramの実投稿一覧に本日の占いがあるか（2026-09-28追加）。
    9/27: GHAのcronが2時間以上遅れ、朝8:15のローカル見張り番が先にIG投稿→遅れて来たGHAがもう一度IG投稿して二重になった。
    見張り番はThreads投稿に失敗していたため、Threadsだけを見るガードをすり抜けた。IGも実物で確認する。
    チェック失敗時は False（投稿続行＝安全側）。"""
    tok = os.environ.get("META_ACCESS_TOKEN")
    if not tok:
        return False
    try:
        import requests as _rq
        ig = os.environ.get("INSTAGRAM_ACCOUNT_ID") or os.environ.get("IG_USER_ID")
        if not ig:
            pg = _rq.get("https://graph.facebook.com/v21.0/me", params={"fields": "instagram_business_account", "access_token": tok}, timeout=30).json()
            ig = (pg.get("instagram_business_account") or {}).get("id")
        if not ig:
            return False
        r = _rq.get(f"https://graph.facebook.com/v21.0/{ig}/media",
                    params={"fields": "caption,timestamp", "limit": 10, "access_token": tok}, timeout=30)
        key = f"{target_date.month}/{target_date.day}({weekday_jp})"
        for m in r.json().get("data", []):
            if key in (m.get("caption") or ""):
                return True
    except Exception as e:
        print(f"  [warn] Instagram実投稿チェック失敗（続行）: {e}")
    return False


def run_sns_only(target_date: date) -> dict:
    """別ジョブ（6:00）：WP公開ジョブが保存した bridge を読み、SNSのみ投稿する。
    bridge が無ければSNSはスキップ（記事は既に公開済＝Xリンクは生きてる）＋失敗通知。"""
    from types import SimpleNamespace
    weekday_key = WEEKDAY_KEYS[target_date.weekday()]
    weekday_jp = WEEKDAY_JP[target_date.weekday()]
    print(f"\n{'='*60}\n占い SNS投稿のみ  {target_date} ({weekday_jp})\n{'='*60}\n")

    # ── 実投稿ガード（2026-08-28 二重投稿の恒久対策）──
    # GHA内マーカーはローカル復旧を知らない。GitHub障害で溜まったcronが昼に遅延発火し、
    # 朝のローカル復旧分と二重投稿になった（8/28 Threads/IG各2件）。
    # 投稿先そのもの（Threads実投稿一覧）を確認し、当日の占いが既にあれば環境を問わずスキップする。
    # 2026-10-02 修正：媒体ごとに判定する。旧実装は「IGがあれば全SNSスキップ」だったため、
    #   Threadsだけ失敗した日（10/2・Media Not Found）は以後のリトライが全部スキップ→Threadsが永遠に出なかった。
    #   → 実投稿が確認できた媒体だけマーカー(sns_done)に ok を書き、post_all_sns の媒体別スキップに任せる。
    live_done = {}
    if _threads_already_posted(target_date, weekday_jp):
        live_done["threads"] = "ok"
    ig_types = _ig_posted_media_types(target_date, weekday_jp)
    if "IMAGE" in ig_types or "CAROUSEL_ALBUM" in ig_types:
        live_done["instagram"] = "ok"
    if "VIDEO" in ig_types:
        live_done["instagram_reel"] = "ok"
    if live_done:
        done_file = OUTPUT_DIR / f"sns_done_{target_date}.json"
        try:
            cur = json.loads(done_file.read_text(encoding="utf-8")) if done_file.exists() else {}
        except Exception:
            cur = {}
        cur.update(live_done)
        done_file.parent.mkdir(parents=True, exist_ok=True)
        done_file.write_text(json.dumps(cur, ensure_ascii=False), encoding="utf-8")
        print(f"  ✅ 実投稿を確認済みの媒体（スキップ対象）: {sorted(live_done)}")
        if all(cur.get(k) == "ok" for k in ("threads", "instagram", "instagram_reel")):
            print("  ✅ 主要SNSは全部投稿済み → 二重投稿防止で終了")
            return {"status": "already_posted_live_check"}

    bridge_file = OUTPUT_DIR / f"bridge_{target_date}.json"
    if not bridge_file.exists():
        # ── bridge未連携フォールバック（根本対策 2026-06-17）──
        # Plan Bのbridge受け渡し(GHAキャッシュ)が不発でも、SNSを必ず出す。
        # 旧実装は「SNSスキップ＋失敗通知」で静かに止まり、6/15〜17の占いSNSが
        # 3日間サイレント欠落した（記事=WPは出るのにSNSだけ出ない）。
        print(f"  [warn] bridge未連携: {bridge_file.name}（キャッシュ未連携 or WP公開ジョブ未完）")
        # 既に主要SNS投稿済み(マーカー)なら再生成しない＝¥0・二重投稿防止・無駄な再課金回避
        done_file = OUTPUT_DIR / f"sns_done_{target_date}.json"
        done = {}
        if done_file.exists():
            try:
                done = json.loads(done_file.read_text(encoding="utf-8"))
            except Exception:
                done = {}
        core = ("threads", "instagram", "instagram_reel")
        if all(done.get(k) == "ok" for k in core):
            print("  ✅ 主要SNSは既に投稿済み(マーカー) → 再生成せず終了")
            return {"status": "already_posted_no_bridge"}
        # ── 再生成は1日1回まで（コスト暴走ガード）──
        # bridge欠落＋SNS失敗が重なる異常日に、06:00/06:30/07:00/08:00 の4リトライが
        # それぞれ記事を再生成(Claude API)すると最悪4倍課金。トークン切れ等の持続的失敗は
        # リトライ再生成では直らないので、再生成は本日1回に制限する。
        # フラグは sns_done に同居させGHAキャッシュで次リトライへ引き継ぐ。
        if done.get("_fallback_regen_done"):
            # ここに来る＝本日すでに再生成したのに bridge も無い＝SNS未投稿のまま。
            # 旧実装は status を返して「成功(緑)」で静かに終わり、SNSが出てないのに気付けなかった
            # （2026-06-19 障害の核）。恒久対策（WP公開時にbridgeを必ず残す）後は通常ここに来ない。
            # 万一来たら再課金はしないが、黙って成功にせず「失敗」にして Gmail 通知を確実に出す。
            print("  ⛔ 本日再生成済みだが bridge 欠落＝SNS未投稿のまま。再課金はしないが失敗扱いで通知する")
            raise RuntimeError(
                "占いSNS未投稿: bridge欠落＋本日の再生成上限に到達。"
                "手動 workflow_dispatch(publish) で復旧が必要")
        done["_fallback_regen_done"] = True
        try:
            done_file.parent.mkdir(parents=True, exist_ok=True)
            done_file.write_text(json.dumps(done, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass
        # 未投稿あり → フルパイプライン再実行で再生成して直接SNS投稿（本日1回限り）。
        #   WP更新はDRAFT_POST_IDS+slugで冪等／SNSはsns_doneマーカーで二重投稿しない。
        print("  → フォールバック: フルパイプライン再実行（再生成して直接SNS投稿・本日1回限り）")
        return run_pipeline(target_date, publish=True)

    bridge = json.loads(bridge_file.read_text(encoding="utf-8"))
    data = bridge.get("data", {})
    items = bridge.get("items", [])
    spot = SimpleNamespace(**bridge.get("spot", {"name": "", "is_chain": False, "source": "", "area": "", "memo": ""}))
    post_url = bridge.get("post_url")
    ig_image_url = bridge.get("ig_image_url")
    ig2_image_url = bridge.get("ig2_image_url")
    print(f"  bridge読込OK: spot={spot.name}  post_url={post_url}  carousel2={'あり' if ig2_image_url else 'なし'}")

    # Reel動画をローカル再生成（¥0・Claude非使用）
    reel_video = OUTPUT_DIR / f"{target_date}_{weekday_key}_reel.mp4"
    try:
        from generate_reel import generate_reel
        generate_reel(target_date=target_date, weekday_key=weekday_key, items=items,
                      spot={"name": spot.name, "area": getattr(spot, "area", ""), "memo": getattr(spot, "memo", "")},
                      output_path=reel_video, data=data)
        print(f"  Reel再生成: {reel_video.name} ({reel_video.stat().st_size/1024:.0f}KB)")
    except Exception as e:
        print(f"  [warn] Reel再生成失敗（Feed等は継続）: {e}")
        reel_video = None

    sns_results = post_all_sns(weekday_key, data, spot, target_date, post_url, ig_image_url, reel_video,
                               ig2_image_url=ig2_image_url)

    # 配信ログ
    try:
        claude_path = ROOT.parent / "claude"
        if str(claude_path) not in sys.path:
            sys.path.insert(0, str(claude_path))
        from sns_log import append_log
        memo_parts = ["占い", weekday_key]
        from datetime import date as _date
        if _date(2026, 5, 11) <= target_date <= _date(2026, 5, 17):
            memo_parts.append("テスト配信中")
        append_log(title=bridge.get("title") or f"今日の占い {target_date}",
                   url=post_url, time="06:00", memo=" / ".join(memo_parts))
        print("  → 配信ログ追記OK")
    except Exception as e:
        print(f"  [warn] 配信ログ失敗: {e}")

    print(f"\n{'='*60}\nSNS投稿完了: {target_date}\n{'='*60}")
    return {"status": "ok", "sns": sns_results}


def run_pipeline(target_date: date, dry: bool = False, publish: bool = False,
                 skip_wp: bool = False, wp_only: bool = False) -> dict:
    weekday_idx = target_date.weekday()
    weekday_key = WEEKDAY_KEYS[weekday_idx]
    weekday_jp = WEEKDAY_JP[weekday_idx]

    print(f"\n{'='*60}")
    print(f"占い配信パイプライン  {target_date} ({weekday_jp})")
    print(f"  dry={dry}  publish={publish}  IS_BETA={getattr(config, 'IS_BETA', False)}")
    print(f"{'='*60}\n")

    result = {"date": str(target_date), "weekday": weekday_key, "dry": dry, "steps": {}}

    # ---------- Step 1: ラッキースポット選定 ----------
    print("[1/7] ラッキースポット選定")
    spot = select_lucky_spot(target_date)
    if weekday_key == "sun" and spot.source != "input":
        # 2026-11-15 日曜は入力シートに書いたときだけ「本日のラッキースポット」を出す（空ならマスタから選ばず、今までどおり振り返りだけ）
        spot.name, spot.memo = "", ""
    print(f"  → {spot.name or '（日曜・入力なし＝スポットを出さない）'} (is_chain={spot.is_chain}, source={spot.source})")
    result["steps"]["spot"] = {"name": spot.name, "is_chain": spot.is_chain, "source": spot.source}

    # ---------- Step 2: 文脈ヒント生成 ----------
    print("\n[2/7] 文脈ヒント生成")
    ruler = get_planetary_ruler(target_date)
    moon = get_moon_phase(target_date)
    print(f"  → {ruler['name']}・{ruler['planet']}支配 / 月相: {moon['emoji']} {moon['name']}")
    result["steps"]["context"] = {"ruler": ruler["planet"], "moon": moon["name"]}

    # ---------- Step 3: 占い記事生成 ----------
    print("\n[3/7] 占い記事生成（テンプレ＋プレースホルダ方式）")
    extra = build_extra(weekday_key, target_date)
    if extra:
        ext_keys = ", ".join(extra.keys())
        print(f"  追加入力: {ext_keys}")

    article = generate_uranai_article_template(
        target_date=target_date, weekday_key=weekday_key, spot=spot, dry=dry, extra=extra,
    )

    # 日曜はテンプレ側で spots_week を必須にしているので補完
    if weekday_key == "sun":
        article["data"] = fix_sunday_spots_week(article.get("data", {}), target_date)
        from generate_text import fill_template
        article["wp_content"] = fill_template("sun", article["data"], target_date, spot)

    # raw 保存
    raw_file = RAW_DIR / f"{weekday_key}_{target_date}_data.json"
    raw_file.write_text(json.dumps(article.get("data", {}), ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"  raw保存: {raw_file.name}  / 本文 {len(article['wp_content'])}字")
    result["steps"]["article"] = {"title": article["title"], "wp_chars": len(article["wp_content"]),
                                   "raw_file": str(raw_file)}

    # ---------- Step 4: 画像生成（WP + IG + Reel動画） ----------
    print("\n[4/7] 画像生成（WP + IG + Reel）")
    items = article.get("items_for_image", [])
    wp_img = OUTPUT_DIR / f"{target_date}_{weekday_key}_wp.png"
    ig_img = OUTPUT_DIR / f"{target_date}_{weekday_key}_ig.png"
    reel_video = OUTPUT_DIR / f"{target_date}_{weekday_key}_reel.mp4"
    ig2_img = None
    try:
        generate_image(target_date=target_date, weekday_key=weekday_key, format="wp",
                       spot_name=spot.name, items=items, output_path=wp_img)
        generate_image(target_date=target_date, weekday_key=weekday_key, format="ig",
                       spot_name=spot.name, items=items, output_path=ig_img)
        print(f"  WP画像: {wp_img.name}")
        print(f"  IG画像: {ig_img.name}")
        # IGカルーセル2枚目（4位〜最下位）。失敗しても1枚投稿で続行
        try:
            from uranai_ig_slide2 import generate_ig_ranking_slide
            ig2_img = generate_ig_ranking_slide(target_date, weekday_key, article.get("data", {}),
                                                OUTPUT_DIR / f"{target_date}_{weekday_key}_ig2.png")
            print(f"  IG画像2枚目: {ig2_img.name if ig2_img else 'なし（この曜日は1枚）'}")
        except Exception as e_ig2:
            print(f"  [warn] IG2枚目生成失敗（1枚で続行）: {e_ig2}")
            ig2_img = None
        # 2026-11-15 日曜：1枚目＝本日（日曜）のスポット、2枚目＝今週のまとめ（日曜入り）。失敗したら今までどおり1枚
        if weekday_key == "sun" and spot.name:
            try:
                from uranai_sunday import generate_sunday_spot_card, generate_sunday_recruit_card
                from generate_image import _finalize_ig_image
                sw = (article.get("data") or {}).get("spots_week", {}) or {}
                week = [{"day": j, "name": sw.get(k, "-")} for j, k in zip("月火水木金土", ["mon", "tue", "wed", "thu", "fri", "sat"])]
                week.append({"day": "日", "name": (f"お近くの{spot.name}" if getattr(spot, "is_chain", False) else spot.name)})
                sun2 = OUTPUT_DIR / f"{target_date}_{weekday_key}_ig2.png"
                generate_sunday_recruit_card(target_date, str(sun2)); _finalize_ig_image(sun2, target_date)  # 2026-12-13 2枚目＝募集の告知中心
                sun1 = OUTPUT_DIR / f"{target_date}_{weekday_key}_ig_spot.png"
                generate_sunday_spot_card(target_date, {"name": (f"お近くの{spot.name}" if getattr(spot, "is_chain", False) else spot.name),
                                                        "memo": getattr(spot, "memo", "")}, str(sun1), week=week)
                _finalize_ig_image(sun1, target_date)
                ig_img, ig2_img = sun1, sun2
                print(f"  日曜IG: 1枚目={sun1.name}（本日のスポット） 2枚目={sun2.name}（まとめ・日曜入り）")
            except Exception as e_sun:
                print(f"  [warn] 日曜IG 2枚組の生成失敗（今までどおり1枚で続行）: {e_sun}")
        # Reel動画生成（失敗してもメインフローは止めない）
        try:
            from generate_reel import generate_reel
            generate_reel(
                target_date=target_date, weekday_key=weekday_key,
                items=items,
                spot={"name": spot.name, "area": getattr(spot, "area", ""), "memo": getattr(spot, "memo", "")},
                output_path=reel_video,
                data=article.get("data", {}),  # 日曜の spots_week 用
            )
            print(f"  Reel動画: {reel_video.name} ({reel_video.stat().st_size/1024:.0f}KB)")
            result["steps"]["image"] = {"wp": str(wp_img), "ig": str(ig_img), "reel": str(reel_video)}
        except Exception as e_reel:
            print(f"  [warn] Reel動画生成失敗（メインフロー継続）: {e_reel}")
            result["steps"]["image"] = {"wp": str(wp_img), "ig": str(ig_img),
                                          "reel_error": str(e_reel)}
            reel_video = None
    except Exception as e:
        print(f"  [error] 画像生成失敗: {e}")
        result["steps"]["image"] = {"error": str(e)}
        wp_img = None
        reel_video = None

    # ---------- Step 5: WP投稿（draft or publish） ----------
    label = "WP公開投稿" if publish else "WP下書き保存"
    print(f"\n[5/7] {label}")
    wp_image_url = None
    ig_image_url = None
    ig2_image_url = None
    reel_video_url = None
    post_url = None
    if skip_wp:
        print("  → [skip] --skip-wp 指定")
        result["steps"]["wp"] = {"status": "skipped"}
    else:
        post_id = DRAFT_POST_IDS.get(weekday_key)
        if not post_id:
            print(f"  [skip] {weekday_key} の DRAFT_POST_IDS 未定義")
            result["steps"]["wp"] = {"status": "no_post_id"}
        else:
            slug = f"uranai-{target_date.strftime('%Y%m%d')}"
            wp_res = update_wp_post(
                post_id, article["title"], article["wp_content"],
                eyecatch_path=wp_img, publish=publish,
                ig_eyecatch_path=ig_img,
                ig2_eyecatch_path=ig2_img,
                reel_video_path=reel_video,
                slug=slug,
            )
            if "error" in wp_res:
                print(f"  [error] {wp_res['error']}")
                result["steps"]["wp"] = {"status": "failed", "error": wp_res["error"]}
            else:
                wp_image_url = wp_res.get("wp_image_url")
                ig_image_url = wp_res.get("ig_image_url")
                ig2_image_url = wp_res.get("ig2_image_url")
                reel_video_url = wp_res.get("reel_video_url")
                post_url = wp_res.get("link") if publish else wp_res.get("preview_url")
                print(f"  → {wp_res.get('link')}  status={wp_res.get('status')}")
                if publish:
                    print(f"     公開URL: {wp_res.get('link')}")
                else:
                    print(f"     プレビュー: {wp_res.get('preview_url')}")
                result["steps"]["wp"] = {
                    "status": wp_res.get("status"),
                    "post_id": post_id,
                    "link": wp_res.get("link"),
                    "preview_url": wp_res.get("preview_url"),
                }

    # ---------- Step 5.5: トップページの占いカードを最新記事へ更新 ----------
    if publish and post_url:
        print("\n[5.5] トップページ占いカード更新")
        try:
            hp_res = update_homepage_uranai_card(
                post_url=post_url, title=article["title"],
                image_url=wp_image_url, target_date=target_date,
            )
            print(f"  → {hp_res.get('status')} {hp_res.get('reason', '')}{hp_res.get('error', '')}")
            result["steps"]["homepage_card"] = hp_res
        except Exception as e:
            print(f"  [warn] トップ占いカード更新失敗（メインフロー継続）: {e}")
            result["steps"]["homepage_card"] = {"status": "failed", "error": str(e)}

    # ---------- bridge 保存：WP公開に成功したら必ず残す（SNS再投稿の自己修復・2026-06-19）----------
    # publish成功＝記事が生きている時は、モードに関わらず bridge を保存する。
    # これにより、この実行の Step6(SNS) が落ちても／別ジョブのSNSリトライが、
    # bridge から¥0・WP再アップロード無しでSNSを出せる（再生成ロック障害の恒久対策）。
    # bridge は post_all_sns が使う最小データ（data/items/spot/post_url/ig_image_url）。
    if publish and post_url:
        try:
            _bridge = {
                "weekday_key": weekday_key,
                "title": article["title"],
                "data": article.get("data", {}),
                "items": _items_to_jsonable(items),
                "spot": {"name": spot.name, "is_chain": getattr(spot, "is_chain", False),
                          "source": getattr(spot, "source", ""), "area": getattr(spot, "area", ""), "memo": getattr(spot, "memo", "")},
                "post_url": post_url,
                "ig_image_url": ig_image_url,
                "ig2_image_url": ig2_image_url,
            }
            _bf = OUTPUT_DIR / f"bridge_{target_date}.json"
            _bf.parent.mkdir(parents=True, exist_ok=True)
            _bf.write_text(json.dumps(_bridge, ensure_ascii=False), encoding="utf-8")
            print(f"  [bridge] 保存OK: {_bf.name}（SNS再投稿の自己修復用）")
        except Exception as e:
            print(f"  [warn] bridge保存失敗（継続）: {e}")

    # ---------- WP-only モード：bridge を保存して SNS/ログは別ジョブ(6:00)へ委譲 ----------
    if wp_only:
        if post_url:
            bridge = {
                "weekday_key": weekday_key,
                "title": article["title"],
                "data": article.get("data", {}),
                "items": _items_to_jsonable(items),
                "spot": {"name": spot.name, "is_chain": getattr(spot, "is_chain", False),
                          "source": getattr(spot, "source", ""), "area": getattr(spot, "area", ""), "memo": getattr(spot, "memo", "")},
                "post_url": post_url,
                "ig_image_url": ig_image_url,
                "ig2_image_url": ig2_image_url,
            }
            (OUTPUT_DIR / f"bridge_{target_date}.json").write_text(
                json.dumps(bridge, ensure_ascii=False), encoding="utf-8")
            print("\n  [wp-only] bridge保存 → SNSは6:00の別ジョブで投稿")
            result["steps"]["sns"] = {"status": "deferred", "reason": "wp_only"}
        else:
            print("\n  [wp-only] WP未公開のため bridge保存せず（次リトライへ）")
            result["steps"]["sns"] = {"status": "deferred", "reason": "wp_not_published"}
        result["steps"]["log"] = {"status": "deferred"}
        print(f"\n{'='*60}\nパイプライン完了(wp-only): {target_date}\n{'='*60}")
        return result

    # ---------- Step 6: SNS 投稿 ----------
    print("\n[6/7] SNS投稿（X / Threads / Instagram）")
    sns_results = {}
    if not publish:
        # dry-run時はキャプションだけ生成して txt 保存（artifact 確認用）
        print("  → [skip] publish=False（dry-run時は SNS投稿なし）")
        print("     ただしキャプションは txt として保存します")
        try:
            from caption import (
                make_x_caption, make_threads_caption,
                make_instagram_caption, make_instagram_reel_caption,
            )
            dummy_url = f"https://toyokawa-rentallife.com/dry-run/{target_date}/"
            captions_to_save = {
                "x": make_x_caption(weekday_key, article.get("data", {}), spot,
                                      target_date, dummy_url),
                "threads": make_threads_caption(weekday_key, article.get("data", {}),
                                                  spot, target_date, dummy_url),
                "instagram_feed": make_instagram_caption(weekday_key,
                                                          article.get("data", {}),
                                                          spot, target_date),
                "instagram_reel": make_instagram_reel_caption(weekday_key,
                                                                article.get("data", {}),
                                                                spot, target_date),
            }
            for sns_name, cap_text in captions_to_save.items():
                cap_file = OUTPUT_DIR / f"{target_date}_{weekday_key}_caption_{sns_name}.txt"
                cap_file.write_text(cap_text, encoding="utf-8")
                print(f"     キャプション保存: {cap_file.name} ({len(cap_text)}字)")
            result["steps"]["sns"] = {"status": "skipped", "reason": "publish=False",
                                       "captions_saved": True}
        except Exception as e:
            print(f"     [warn] キャプション生成失敗: {e}")
            result["steps"]["sns"] = {"status": "skipped", "reason": "publish=False",
                                       "caption_error": str(e)}
    elif not post_url:
        print("  → [skip] WP投稿失敗のため SNS投稿スキップ")
        result["steps"]["sns"] = {"status": "skipped", "reason": "wp_failed"}
    else:
        # 2026-10-20: 2枚目(ig2)を渡し忘れていた→記事公開と同じ実行でSNSまで出す日(手動実行・月/木の朝など)は
        # カルーセルにならず1枚投稿になっていた（10/12・10/15・10/19）。bridge経由(--sns-only)は渡していたので正常だった
        sns_results = post_all_sns(weekday_key, article.get("data", {}), spot,
                                   target_date, post_url, ig_image_url, reel_video,
                                   ig2_image_url=ig2_image_url)
        result["steps"]["sns"] = sns_results

    # ---------- Step 7: 配信ログ ----------
    print("\n[7/7] 配信ログ記録")
    if not publish:
        print("  → [skip] publish=False")
        result["steps"]["log"] = {"status": "skipped"}
    elif not post_url:
        print("  → [skip] WP投稿失敗")
        result["steps"]["log"] = {"status": "skipped"}
    else:
        try:
            # claude/sns_log.py を import
            claude_path = ROOT.parent / "claude"
            if str(claude_path) not in sys.path:
                sys.path.insert(0, str(claude_path))
            from sns_log import append_log
            ok_x = sns_results.get("x", {}).get("status") == "ok"
            ok_th = sns_results.get("threads", {}).get("status") == "ok"
            ok_ig = sns_results.get("instagram", {}).get("status") == "ok"
            memo_parts = ["占い", weekday_key]
            from datetime import date as _date
            if _date(2026, 5, 11) <= target_date <= _date(2026, 5, 17):
                memo_parts.append("テスト配信中")
            append_log(
                title=article["title"],
                url=post_url,
                time="06:00",
                memo=" / ".join(memo_parts),
            )
            print("  → 配信ログ追記OK")
            result["steps"]["log"] = {"status": "ok"}
        except Exception as e:
            print(f"  [warn] 配信ログ失敗: {e}")
            result["steps"]["log"] = {"status": "failed", "error": str(e)}

    print(f"\n{'='*60}")
    print(f"パイプライン完了: {target_date}")
    print(f"{'='*60}")
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", help="対象日 YYYY-MM-DD（未指定時は JST の今日）")
    parser.add_argument("--dry", action="store_true", help="ダミーデータで実行（実API課金なし・¥0）")
    parser.add_argument("--publish", action="store_true", help="本番公開＋SNS投稿（Phase 3 で実装）")
    parser.add_argument("--skip-wp", action="store_true", help="WP下書き保存もスキップ（ローカル生成のみ）")
    parser.add_argument("--skip-if-published", action="store_true",
                        help="今日の記事が既にWP公開済みなら何もせず終了（リトライ用・二重公開防止）")
    parser.add_argument("--wp-only", action="store_true",
                        help="WP公開のみ（SNS無し）＋bridge保存。早朝リトライ安全（SNS二重投稿なし）")
    parser.add_argument("--sns-only", action="store_true",
                        help="bridge を読み SNS投稿のみ（6:00別ジョブ用）")
    args = parser.parse_args()

    target_date = (
        datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else get_today_jst()
    )

    # SNS-only モード（6:00 別ジョブ）：bridge から SNS投稿のみ
    if args.sns_only:
        try:
            res = run_sns_only(target_date)
            print(json.dumps(res, ensure_ascii=False, indent=2, default=str))
        except Exception as e:
            try:
                notify_uranai_failure(e, context={"target_date": str(target_date), "phase": "sns_only"})
            except Exception:
                pass
            raise
        return

    # 冪等ガード：既にWP公開済みなら何もしない（wp-only 早朝リトライ用）
    if args.skip_if_published and check_already_published(target_date):
        print(f"[skip] {target_date} は既にWP公開済み → 冪等スキップ（二重公開回避）")
        return

    try:
        result = run_pipeline(target_date, dry=args.dry, publish=args.publish,
                              skip_wp=args.skip_wp, wp_only=args.wp_only)
        print()
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    except Exception as e:
        try:
            notify_uranai_failure(e, context={
                "target_date": str(target_date),
                "dry": args.dry,
            })
        except Exception:
            pass
        raise


if __name__ == "__main__":
    main()
