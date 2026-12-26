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
    f = _fit(d, "さくっとお知らせ", W - 90, 140)
    d.text((W / 2, 140), "さくっとお知らせ", font=f, fill=NAVY, anchor="mm")
    if month:
        d.text((W - 28, 44), month, font=_noto(28, "Medium"), fill=(60, 50, 40), anchor="rm")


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
