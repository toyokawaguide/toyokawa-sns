# -*- coding: utf-8 -*-
"""ig_cover_poster.py — さくっとお知らせ IGフィード表紙の新レイアウト（2026-12-27 社長決定）

キューの AB〜AF 列（表紙_札・表紙_大見出し1・表紙_大見出し2・表紙_赤帯・表紙_補足）に
大見出しが入っている記事だけ、表紙をこの形にする。空欄なら今までの紺カード（generate_ig_feed）のまま。
  写真あり → 上=写真／下=紺カードに大見出し（B案）
  写真なし → 紺地に大見出しだけ（D案）
どちらも一番上に大きく「豊川ガイド的 さくっとお知らせ」の帯。記事SNSのポスター型（写真全面）と一覧で見分けられる形。
"""
from __future__ import annotations
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent
NOTO = ROOT / "_assets" / "fonts" / "NotoSansJP-VF.ttf"   # 同梱（ローカル/GHA共通＝出力一致）
W, H = 1080, 1350
NAVY = (27, 58, 138); GOLD = (212, 160, 23); CREAM = (253, 246, 232)
INK = (10, 14, 30); RED = (210, 20, 30); WH = (255, 255, 255); SUBC = (230, 230, 240)
BAND_H = 220


FOX = ROOT / "_assets" / "fox_logo_blue.png"   # 豊川ガイドのロゴ（青いキツネ）
LOGO_X0, LOGO_SIZE = 26, 180                  # 帯の左に置く


def _title_with_logo(im, d, text_y, maxsize):
    """「さくっとお知らせ」とロゴを同じ高さで横に並べる（2026-12-27 社長「文字と同じ高さにして」）
    ロゴの大きさ＝文字の大きさ、ロゴの中心＝文字の中心の高さ。並び全体を横の真ん中に置く"""
    t = "さくっとお知らせ"
    try:
        fx0 = Image.open(FOX).convert("RGBA")
        fx0 = fx0.crop(fx0.split()[-1].point(lambda v: 255 if v > 60 else 0).getbbox())  # 透明な余白を切る
    except Exception:
        fx0 = None
    gap = 14
    size = maxsize
    while size > 40:
        f = _noto(size, "Black")
        gb = f.getbbox(t)                       # 文字の実際の上下（字の形の高さ）
        lh = int((gb[3] - gb[1]) * 1.12)        # ロゴの高さ＝文字の高さ（細い輪の分だけ少し大きく）
        logo = int(lh * fx0.width / fx0.height) if fx0 else 0
        total = logo + (gap if fx0 else 0) + d.textlength(t, font=f)
        if total <= W - 60:
            break
        size -= 2
    x = (W - total) / 2
    if fx0:
        fx = fx0.resize((logo, lh), Image.LANCZOS)
        x_txt = x + logo + gap
        tb = d.textbbox((x_txt, text_y), t, font=f, anchor="lm")
        cy = (tb[1] + tb[3]) / 2                 # 字の形の真ん中にロゴの真ん中をそろえる
        im.paste(fx, (int(x), int(cy - lh / 2)), fx)
        x = x_txt
    d.text((x, text_y), t, font=f, fill=NAVY, anchor="lm")


def _noto(size, w="Black"):
    f = ImageFont.truetype(str(NOTO), size)
    try:
        f.set_variation_by_name(w)
    except Exception:
        pass
    return f


def _fit(d, text, maxw, maxsize, w="Black"):
    s = maxsize
    while s > 26:
        f = _noto(s, w)
        if d.textlength(text, font=f) <= maxw:
            return f
        s -= 2
    return _noto(s, w)


def _clean(t):
    # 絵文字（BMP外）だけ除去
    return "".join(c for c in (t or "") if ord(c) <= 0xFFFF).strip()


def _band(im, month):
    d = ImageDraw.Draw(im)
    d.rectangle((0, 0, W, BAND_H), fill=CREAM)
    d.rectangle((0, BAND_H, W, BAND_H + 10), fill=GOLD)
    d.text((W / 2, 44), "豊川ガイド的", font=_noto(40, "Bold"), fill=(60, 50, 40), anchor="mm")
    _title_with_logo(im, d, 140, 132)
    if month:
        d.text((W - 28, 44), month, font=_noto(30, "Bold"), fill=(60, 50, 40), anchor="rm")


def _footer(im):
    d = ImageDraw.Draw(im)
    d.text((W / 2, H - 30), "続きは記事で ▶ プロフィールのリンクから",
           font=_noto(32, "Bold"), fill=(225, 225, 235), anchor="ms")


def _tag(d, text, cy, size):
    if not text:
        return
    t = text if text.startswith("【") else f"【{text}】"
    fk = _noto(size, "Bold")
    tw = d.textlength(t, font=fk)
    d.rounded_rectangle((W / 2 - tw / 2 - 18, cy - size * 0.75, W / 2 + tw / 2 + 18, cy + size * 0.75),
                        radius=10, fill=GOLD)
    d.text((W / 2, cy), t, font=fk, fill=INK, anchor="mm")


def make_cover(photo_path, *, kicker="", big_lines=(), red="", sub="", place="", month="",
               output_path=None):
    kicker, red, sub, place = [_clean(x) for x in (kicker, red, sub, place)]
    big = [_clean(x) for x in big_lines if x and _clean(x)]
    im = Image.new("RGB", (W, H), NAVY)
    if photo_path:
        # ── 写真あり（B案）──
        ph = ImageOps.exif_transpose(Image.open(photo_path)).convert("RGB")
        # 番号写真は日付透かし(下90%)とロゴ(右上)入り → 少し上寄りで切って日付を外す
        im.paste(ImageOps.fit(ph, (W, 446), Image.LANCZOS, centering=(0.5, 0.38)), (0, 230))
        _band(im, month)
        d = ImageDraw.Draw(im)
        d.rectangle((0, 676, W, 682), fill=GOLD)
        _tag(d, kicker, 740, 38)
        y = 780
        for ln in big:
            fb = _fit(d, ln, W - 120, 112)
            y += int(fb.size * 1.12)
            d.text((W / 2, y), ln, font=fb, fill=WH, anchor="ms")
        y += 40
        if red:
            fr = _fit(d, red, W - 200, 64)
            tw = d.textlength(red, font=fr); bh = int(fr.size * 1.4)
            d.rectangle((W / 2 - tw / 2 - 28, y, W / 2 + tw / 2 + 28, y + bh), fill=RED)
            d.text((W / 2, y + bh / 2), red, font=fr, fill=WH, anchor="mm")
            y += bh
        if sub:
            fs_ = _fit(d, sub, W - 120, 38, "Bold")
            d.text((W / 2, min(y + 62, H - 90)), sub, font=fs_, fill=SUBC, anchor="ms")
    else:
        # ── 写真なし（D案）──
        _band(im, month)
        d = ImageDraw.Draw(im)
        _tag(d, kicker, 335, 44)
        if place:
            fp = _fit(d, place, W - 120, 60, "Bold")
            d.text((W / 2, 450), place, font=fp, fill=WH, anchor="ms")
        y = 640
        for ln in big:
            fb = _fit(d, ln, W - 110, 150)
            d.text((W / 2, y), ln, font=fb, fill=WH, anchor="ms")
            y += int(fb.size * 1.15)
        if red:
            fr = _fit(d, red, W - 200, 72)
            tw = d.textlength(red, font=fr); bh = int(fr.size * 1.4)
            d.rectangle((W / 2 - tw / 2 - 30, y, W / 2 + tw / 2 + 30, y + bh), fill=RED)
            d.text((W / 2, y + bh / 2), red, font=fr, fill=WH, anchor="mm")
            y += bh
        if sub:
            fs_ = _fit(d, sub, W - 120, 40, "Bold")
            d.text((W / 2, min(y + 90, H - 90)), sub, font=fs_, fill=SUBC, anchor="ms")
    _footer(im)
    if output_path:
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        im.save(str(output_path))
    return im


def cover_fields(row: dict):
    """キュー行から表紙の文言を取り出す。大見出しが空なら None（＝今の紺カードのまま）"""
    g = lambda k: (row.get(k, "") or "").strip()
    big = [g("表紙_大見出し1"), g("表紙_大見出し2")]
    if not any(big):
        return None
    return dict(kicker=g("表紙_札") or g("ラベル"), big_lines=big, red=g("表紙_赤帯"), sub=g("表紙_補足"),
                place=g("場所"))


# ── リール（1080×1920）版 2026-12-27 社長「さくっとお知らせのリールは変わってないじゃん！」──
# IGリールの画面に重なる所をよける：上180px（「リール」の文字）・下320px（キャプション）・
# 右下（いいね・コメントなどのアイコン＝x 880〜1080 / y 1050〜1600）。文字は左寄りの中心 CX に置く。
RH = 1920
R_TOP = 180          # 上のよけ
R_BOTTOM = 1600      # これより下はキャプションがかぶる
CX = 450             # アイコンをよけた文字の中心（0〜880 の真ん中くらい）
TXT_W = 800          # 文字の最大幅（CX±400 → 50〜850）


def _band_r(im, month):
    d = ImageDraw.Draw(im)
    y0, y1 = R_TOP, R_TOP + 230
    d.rectangle((0, y0, W, y1), fill=CREAM)
    d.rectangle((0, y1, W, y1 + 10), fill=GOLD)
    d.text((W / 2, y0 + 46), "豊川ガイド的", font=_noto(42, "Bold"), fill=(60, 50, 40), anchor="mm")
    _title_with_logo(im, d, y0 + 146, 138)
    if month:
        d.text((W - 28, y0 + 46), month, font=_noto(30, "Bold"), fill=(60, 50, 40), anchor="rm")
    return y1 + 10


def _tag_at(d, text, cx, cy, size):
    if not text:
        return
    t = text if text.startswith("【") else f"【{text}】"
    fk = _noto(size, "Bold")
    tw = d.textlength(t, font=fk)
    d.rounded_rectangle((cx - tw / 2 - 18, cy - size * 0.75, cx + tw / 2 + 18, cy + size * 0.75),
                        radius=10, fill=GOLD)
    d.text((cx, cy), t, font=fk, fill=INK, anchor="mm")


def make_reel_cover(photo_path, *, kicker="", big_lines=(), red="", sub="", place="", month=""):
    """表紙と同じ見た目の縦長1枚（リール用）。返り値は PIL.Image（1080×1920）"""
    kicker, red, sub, place = [_clean(x) for x in (kicker, red, sub, place)]
    big = [_clean(x) for x in big_lines if x and _clean(x)]
    im = Image.new("RGB", (W, RH), NAVY)
    y = _band_r(im, month)
    d = ImageDraw.Draw(im)
    if photo_path:
        ph = ImageOps.exif_transpose(Image.open(photo_path)).convert("RGB")
        im.paste(ImageOps.fit(ph, (W, 560), Image.LANCZOS, centering=(0.5, 0.38)), (0, y))
        y += 560
        d.rectangle((0, y, W, y + 6), fill=GOLD)
        y += 70
        _tag_at(d, kicker, CX, y, 40)
        y += 40
        bigmax = 116
    else:
        y += 120
        _tag_at(d, kicker, CX, y, 46)
        y += 70
        if place:
            fp = _fit(d, place, TXT_W, 62, "Bold")
            y += int(fp.size * 1.2)
            d.text((CX, y), place, font=fp, fill=WH, anchor="ms")
        y += 110
        bigmax = 150
    for ln in big:
        fb = _fit(d, ln, TXT_W, bigmax)
        y += int(fb.size * 1.15)
        d.text((CX, y), ln, font=fb, fill=WH, anchor="ms")
    y += 40
    if red:
        fr = _fit(d, red, TXT_W - 60, 68)
        tw = d.textlength(red, font=fr); bh = int(fr.size * 1.4)
        d.rectangle((CX - tw / 2 - 28, y, CX + tw / 2 + 28, y + bh), fill=RED)
        d.text((CX, y + bh / 2), red, font=fr, fill=WH, anchor="mm")
        y += bh
    if sub:
        fs_ = _fit(d, sub, TXT_W, 40, "Bold")
        d.text((CX, min(y + 70, R_BOTTOM - 90)), sub, font=fs_, fill=SUBC, anchor="ms")
    d.text((CX, R_BOTTOM - 20), "続きは記事で ▶ プロフィールのリンクから",
           font=_fit(d, "続きは記事で ▶ プロフィールのリンクから", TXT_W, 34, "Bold"),
           fill=(225, 225, 235), anchor="ms")
    return im
