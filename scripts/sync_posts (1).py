#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Синхронизация реальных постов (TG + ВК + MAX) и локальное кеширование медиа
для «Краснодар | Квартиры Даром».

Источники:
  - Telegram: https://t.me/s/<TG_CHANNEL> (по умолчанию firstprices, 2 страницы)
  - ВКонтакте: VK API wall.get (секрет VK_TOKEN + VK_GROUP_ID=244465560)
  - MAX:
      1) Официальный MAX Bot API (секрет MAX_BOT_TOKEN от @MasterBot в MAX + необяз. MAX_CHAT_ID)
      2) JSON или RSS/Atom лента (переменная MAX_FEED_URL)
      Примечание: обычная ссылка-приглашение https://max.ru/join/... — это HTML-страница
      входа, она не отдаёт посты напрямую без бота MAX_BOT_TOKEN.

Локальное сохранение медиа (MIRROR_MEDIA=1):
  Скачивает фото и короткие видео (до MAX_VIDEO_MB МБ) в папку ./media/,
  чтобы они мгновенно открывались с GitHub Pages без блокировок и истечения ссылок Telegram.
"""

import hashlib
import html as html_lib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

TG_CHANNEL = os.environ.get("TG_CHANNEL", "firstprices").lstrip("@").strip() or "firstprices"
VK_GROUP_ID = re.sub(r"\D", "", os.environ.get("VK_GROUP_ID", "244465560")) or "244465560"
VK_TOKEN = os.environ.get("VK_TOKEN", "").strip()

MAX_BOT_TOKEN = os.environ.get("MAX_BOT_TOKEN", "").strip()
MAX_CHAT_ID = os.environ.get("MAX_CHAT_ID", "").strip()
MAX_CHANNEL_URL = os.environ.get("MAX_CHANNEL_URL", "").strip()
MAX_FEED_URL = os.environ.get("MAX_FEED_URL", "").strip()

TG_PAGES = max(1, min(4, int(os.environ.get("TG_PAGES", "2"))))
MIRROR_MEDIA = os.environ.get("MIRROR_MEDIA", "1").strip() not in ("0", "false", "no")
MEDIA_DIR = os.environ.get("MEDIA_DIR", "media")
MAX_POSTS_KEEP = int(os.environ.get("MAX_POSTS_KEEP", "45"))
MAX_VIDEO_BYTES = int(float(os.environ.get("MAX_VIDEO_MB", "22")) * 1024 * 1024)
OPTIMIZE_VIDEO = os.environ.get("OPTIMIZE_VIDEO", "1").strip() not in ("0", "false", "no")
MAX_PHOTO_BYTES = int(float(os.environ.get("MAX_PHOTO_MB", "2.5")) * 1024 * 1024)
MAX_MIRRORED_VIDEOS = int(os.environ.get("MAX_MIRRORED_VIDEOS", "25"))
MAX_MEDIA_TOTAL_BYTES = int(float(os.environ.get("MAX_MEDIA_TOTAL_MB", "100")) * 1024 * 1024)
OUT_PATH = os.environ.get("OUT_PATH", "posts.json")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"

DISTRICTS = [
    "Любимово", "Губернский", "Панорама", "Парк Галицкого", "ФМР", "Фестивальный",
    "ЮМР", "Юбилейный", "ГМР", "Гидрострой", "КМР", "Комсомольский", "ЧМР", "Черёмушки",
    "Энка", "Западный обход", "Музыкальный", "Российский", "ККБ", "Центр", "ЗИП", "ЗиП",
    "Знаменский", "Новознаменский", "Немецкая деревня", "Молодёжный", "Восточно-Кругликовский",
    "Плодородный", "Индустриальный", "Прикубанский", "Карасунский", "Северный", "Яблоновский",
    "Самолёт", "Достояние", "Родные просторы", "Дыхание", "Фонтаны", "Свобода", "Красная площадь",
    "Новая Адыгея", "Энем", "Северная", "Бауцентр", "Репино", "Аврора", "Славянский",
    "Почтовый", "Хутор Ленина", "Янтарный", "Солнечный", "Перспектива", "Московский"
]

EXCLUDE_BEFORE_RE = re.compile(
    r"(?:взнос|пв\b|первоначальн|мат\.?\s*кап|маткап|материнск|скидк|торг\s+на|"
    r"выгод\w*\s+на|субсид|доплат|комисси|ипотек\w*\s+до|лимит|одобрени|долг|"
    r"обременени|плат[её]ж|ежемесячн|страховк|депозит|залог|коммунал|на\s+ремонт|"
    r"ремонт\s+на|вложен|сертификат|херсонск|эскроу|цена\s+за\s+м|стоимость\s+м|"
    r"за\s+квадрат|за\s+1\s*м|снижен\w*\s+на|дешевле\s+на|старая\s+цена|вместо|"
    r"ранее|было|была|налог|за\s+услуги|оформлени|кадастр|инн\b|огрн\b|id\b)",
    re.I
)
EXCLUDE_AFTER_SALE_RE = re.compile(
    r"^\s*(?:(?:/|за)\s*(?:м2|м²|кв|1\s*м|квадрат)|(?:/|в)\s*(?:мес|месяц|сут|сутки|день)|"
    r"[—–\-]?\s*(?:первоначальн|пв\b|взнос|скидк|торг|маткап|мат\.?\s*кап|залог|депозит|комисси|вложен|на\s+ремонт|старая)|"
    r"(?:->|→|➡|➡️))",
    re.I
)
EXCLUDE_AFTER_SQM_RE = re.compile(
    r"^\s*(?:(?:/|за)\s*(?:м2|м²|кв|1\s*м|квадрат)|(?:->|→|➡|➡️))",
    re.I
)

AMOUNT_PATTERN = (
    r"(?:"
    r"(\d{1,3})[ \t]*(?:млн\.?|миллион[а-яё]*|лям[а-яё]*|🍋)[ \t]*(\d{1,3})[ \t]*(?:тыс\.?|т\.?[ \t]*р\.?)"
    r"|(\d{1,3})[ \t]*(?:млн\.?|миллион[а-яё]*|лям[а-яё]*)[ \t]+(\d{3})(?![0-9а-яёa-z]|[ \t]*(?:м2|м²|кв|эт|сот|комн|год))"
    r"|(\d{1,3}(?:[.,]\d{1,3})?)[ \t]*(?:млн\.?(?:[ \t]*р(?:уб)?\.?)?|миллион[а-яё]*|лям[а-яё]*|🍋|м(?=[ \t]*(?:₽|руб|р\.|р(?![а-яёa-z]))))"
    r"|(\d{1,3}(?:[ .,\u00a0\u202f]\d{3})+|\d{3,5})[ \t]*(?:тыс\.?(?:[ \t]*р(?:уб)?\.?)?|т\.?[ \t]*р\.?|тр(?![а-яёa-z])|к(?![а-яёa-z0-9]))"
    r"|(\d{1,3}(?:[ .,\u00a0\u202f]\d{3}){1,2}|\d{5,9})"
    r")"
)
AMOUNT_RE = re.compile(AMOUNT_PATTERN, re.I)


def clean_for_price(text: str) -> str:
    t = re.sub(r"[\u00a0\u202f\u2009\u2007]", " ", text or "")
    t = re.sub(r"[\u200b-\u200d\ufeff]", "", t)
    t = re.sub(r"https?://\S+|(?:t\.me|vk\.ru|vk\.com|max\.ru)/\S+", " ", t, flags=re.I)
    t = re.sub(r"\b\d{1,2}\.\d{1,2}\.\d{2,4}\b", " ", t)
    # Удаляем телефоны (+7..., 8..., 7... 10-11 цифр)
    t = re.sub(r"(^|[^\d])(?:\+7|8|7)[\s\-\(\)]*\d{3}[\s\-\(\)]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)", r"\1 ", t)
    t = re.sub(r"(^|[^\d])\d{3}[\s\-]\d{2}[\s\-]\d{2}(?!\d)", r"\1 ", t)
    # Удаляем 9+ значные ID / кадастровые номера
    t = re.sub(r"(^|[^\d])\d{9,}(?!\d)", r"\1 ", t)
    return t


def match_to_value(m: re.Match) -> int:
    if m.group(1) and m.group(2):
        return int(m.group(1)) * 1_000_000 + int(m.group(2)) * 1_000
    if m.group(3) and m.group(4):
        return int(m.group(3)) * 1_000_000 + int(m.group(4)) * 1_000
    if m.group(5):
        return round(float(m.group(5).replace(",", ".")) * 1_000_000)
    if m.group(6):
        digits = re.sub(r"\D", "", m.group(6))
        return int(digits) * 1_000
    if m.group(7):
        digits = re.sub(r"\D", "", m.group(7))
        return int(digits) if digits else 0
    return 0


def extract_price(raw_text: str):
    cleaned = clean_for_price(raw_text)
    has_sale_word = bool(re.search(
        r"(?:прода[её]тся|продажа|куп[ия]|ипотек|новострой|собственник|в\s+договоре|млн|лям|плат[её]ж|ежемесячн|первоначальн|взнос|₽\s*/\s*м|за\s*м²)",
        cleaned, re.I
    ))
    has_explicit_rent = bool(re.search(
        r"(?:аренд[ауы]|сдам\b|сда[её]тся\s+(?:кварт|студи|комн|дом|помещ|на\s+долг|посуточ)|посуточн|долгосрочн)",
        cleaned, re.I
    ))
    has_per_month = bool(re.search(r"(?:₽|руб\.?|р\.?)\s*(?:/\s*мес|в\s+месяц)", cleaned, re.I))
    is_rent = has_explicit_rent or (has_per_month and not has_sale_word)

    min_v = 8_000 if is_rent else 300_000
    max_v = 500_000 if is_rent else 200_000_000

    # Stage 1: явные метки цены (допускаем перенос строки сразу после «Цена:»)
    filler = r"[^\d\n]{0,20}(?:\n[ \t]*[^\d\n]{0,10})?"
    label_patterns = [
        re.compile(r"(?:новая|актуальная|итоговая|финальная|супер)\s*[- ]?\s*цена" + filler + AMOUNT_PATTERN, re.I),
        re.compile(r"(?:цена|стоимость|прайс|прода[её]тся\s+за|продажа\s+за|всего\s+за|отдам\s+за|отдадим\s+за)" + filler + AMOUNT_PATTERN, re.I),
    ]
    for lpat in label_patterns:
        for lm in lpat.finditer(cleaned):
            prefix = cleaned[max(0, lm.start() - 18):lm.start()]
            if "\n" in prefix:
                prefix = prefix.split("\n")[-1]
            if re.search(r"(?:старая|была|было)\s*$", prefix, re.I):
                continue
            head = lm.group(0)
            num_pos = re.search(r"\d", head)
            if not num_pos:
                continue
            between = head[:num_pos.start()]
            if re.search(r"(?:снижен\w*\s+на|упала\s+на|за\s*м|за\s+квадрат|за\s+1\s*м|ниже\s+на|дешевле\s+на)", between, re.I):
                continue
            am = AMOUNT_RE.match(head[num_pos.start():])
            if not am:
                continue
            val = match_to_value(am)
            after_txt = cleaned[lm.end():lm.end() + 30]
            if "\n" in after_txt:
                after_txt = after_txt.split("\n")[0]
            if EXCLUDE_AFTER_SQM_RE.match(after_txt):
                continue
            if not is_rent and EXCLUDE_AFTER_SALE_RE.match(after_txt):
                continue
            if min_v <= val <= max_v:
                return val, is_rent

    # Stage 1b: короткая запись цены в тысячах после слова «Цена / Стоимость» (например «Цена: 3.650» или «Цена 3 650»)
    if not is_rent:
        short_lbl_re = re.compile(
            r"(?:новая\s+цена|актуальная\s+цена|цена|стоимость)\s*[:\-–—=]?\s*(\d[ .,\u00a0\u202f]\d{3}|\d{4})(?![\d.,]|\s*(?:м2|м²|кв|сот|год))",
            re.I
        )
        for sm in short_lbl_re.finditer(cleaned):
            prefix = cleaned[max(0, sm.start() - 14):sm.start()]
            if re.search(r"старая\s*$", prefix, re.I):
                continue
            raw_num = int(re.sub(r"\D", "", sm.group(1)))
            if 1000 <= raw_num <= 99999:
                return raw_num * 1000, False

    # Stage 2: суммы с валютой или единицей (₽, руб, млн, тыс, т.р., тр, к)
    curr_re = re.compile(
        AMOUNT_PATTERN + r"(?:[ \t]*(?:₽|руб(?:лей|ля|\.)?|р\.(?!\w)|р(?![а-яёa-z])))?",
        re.I
    )
    for m in curr_re.finditer(cleaned):
        raw_slice = m.group(0)
        has_unit_inside = bool(m.group(1) or m.group(3) or m.group(5) or m.group(6))
        has_currency = bool(re.search(r"(?:₽|руб|р\.|р$)", raw_slice, re.I))
        if not (has_unit_inside or has_currency):
            continue
        before = cleaned[max(0, m.start() - 42):m.start()]
        if "\n" in before:
            before = before.split("\n")[-1]
        after = cleaned[m.end():m.end() + 32]
        if "\n" in after:
            after = after.split("\n")[0]
        if EXCLUDE_BEFORE_RE.search(before):
            continue
        if EXCLUDE_AFTER_SQM_RE.match(after):
            continue
        if not is_rent and EXCLUDE_AFTER_SALE_RE.match(after):
            continue
        val = match_to_value(m)
        if min_v <= val <= max_v:
            return val, is_rent

    # Stage 3: отдельно стоящие числа (4 250 000 / 4.250.000 / 3650000)
    if not is_rent:
        fmt_re = re.compile(r"(^|[^\d])(\d{1,3}[ .,\u00a0\u202f]\d{3}[ .,\u00a0\u202f]\d{3}|\d{7,8})(?!\d)")
        for m in fmt_re.finditer(cleaned):
            num_start = m.start() + len(m.group(1))
            before = cleaned[max(0, num_start - 42):num_start]
            if "\n" in before:
                before = before.split("\n")[-1]
            after = cleaned[m.end():m.end() + 32]
            if "\n" in after:
                after = after.split("\n")[0]
            if EXCLUDE_BEFORE_RE.search(before):
                continue
            if EXCLUDE_AFTER_SALE_RE.match(after):
                continue
            val = int(re.sub(r"\D", "", m.group(2)))
            if 500_000 <= val <= 200_000_000:
                return val, False

    return 0, is_rent


def format_duration(sec):
    try:
        s = int(sec)
        if s <= 0:
            return ""
        return f"{s // 60}:{s % 60:02d}"
    except Exception:
        return ""


def parse_post_text(
    raw_text, source, source_url,
    photos=None, date_str=None, custom_id=None,
    videos=None, has_video=False, video_poster="", video_duration="",
    tg_post="", embed_url="", video_too_big=False
):
    text = (raw_text or "").strip()
    if not text:
        return None
    price, is_rent = extract_price(text)

    area = 0.0
    area_m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:м2|м²|кв\.?\s*м|квадрат)", text, re.I)
    if area_m:
        try:
            area = float(area_m.group(1).replace(",", "."))
        except ValueError:
            area = 0.0

    floor = ""
    floor_m = re.search(r"(?:этаж|эт\.?)\s*[:\-]?\s*(\d{1,2}\s*/\s*\d{1,2}|\d{1,2})", text, re.I) \
              or re.search(r"\b(\d{1,2}/\d{1,2})\s*(?:эт|этаж|\(|$|\s|,)", text, re.I)
    if floor_m:
        floor = re.sub(r"\s+", "", floor_m.group(1))

    ptype = "1-к"
    is_flat_hint = bool(re.search(r"(?:студи|кварт|\b[1-4]\s*-?\s*к\b|комн\.?|однушк|двушк|тр[её]шк|евро\s*-?\s*[23]|жк\s|лифт|этаж\s*\d+\s*/\s*\d+)", text, re.I))
    if re.search(r"студи", text, re.I):
        ptype = "Студия"
    elif re.search(r"(?:\b[345]\s*-?\s*к\b|[345]\s*-?\s*комн|тр[её]хкомн|тр[её]шка|евро\s*-?\s*3)", text, re.I):
        ptype = "3-к+"
    elif re.search(r"(?:\b2\s*-?\s*к\b|2\s*-?\s*комн|двухкомн|двушка|евро\s*-?\s*2|евродвуш)", text, re.I):
        ptype = "2-к"
    elif re.search(r"(?:\b1\s*-?\s*к\b|1\s*-?\s*комн|однокомн|однушка)", text, re.I):
        ptype = "1-к"
    elif (not is_flat_hint) and re.search(r"(?:коттедж|таунхаус|участок|соток|сот\.|частный\s+дом|продам\s+дом|дом\s+\d+\s*(?:м2|м²|кв))", text, re.I):
        ptype = "Дома/Участки"
    elif re.search(r"(?:коттедж|таунхаус|земельн\w*\s+участок|участок\s+\d+\s*сот)", text, re.I):
        ptype = "Дома/Участки"

    district = "Краснодар"
    jk_m = re.search(r"ЖК\s*[«\"']?([А-ЯЁA-Za-z0-9\-\s]{3,28})[»\"']?", text, re.I)
    if jk_m:
        district = "ЖК " + re.split(r"[,\n.!]", jk_m.group(1).strip())[0].strip()
    else:
        low = text.lower()
        for d in DISTRICTS:
            if d.lower() in low:
                district = d
                break

    area_lbl = f" {area:g} м²" if area else ""
    prefix_lbl = "Аренда • " if is_rent else ""
    base_lbl = "Студия" if ptype == "Студия" else ("Дом / Участок" if ptype == "Дома/Участки" else f"{ptype} квартира")
    title = f"{prefix_lbl}{base_lbl}{area_lbl}, {district}"

    lines = [re.sub(r"[🆘✅‼️🔥⚡🏠📍📞📱💰]+", "", ln).strip() for ln in text.splitlines()]
    lines = [ln for ln in lines if len(ln) > 8 and not re.match(r"^(?:новый объект|внимание)", ln, re.I)]
    if lines and len(lines[0]) <= 58:
        title = lines[0]

    h = hashlib.md5(text.encode("utf-8")).hexdigest()[:10]
    group_map = {
        "tg": f"Telegram • @{TG_CHANNEL}",
        "vk": f"ВКонтакте • club{VK_GROUP_ID}",
        "max": "MAX • Квартиры Даром"
    }
    clean_videos = [v for v in (videos or []) if v]
    clean_photos = [p for p in (photos or []) if p]
    return {
        "id": custom_id or f"{source}-{h}",
        "source": source,
        "sourceGroup": group_map.get(source, source),
        "sourceUrl": source_url,
        "title": title,
        "type": ptype,
        "price": price,
        "isRent": is_rent,
        "area": area,
        "floor": floor,
        "district": district,
        "description": text,
        "photos": clean_photos,
        "remotePhotos": list(clean_photos),
        "videos": clean_videos,
        "remoteVideos": list(clean_videos),
        "hasVideo": bool(has_video or clean_videos or embed_url),
        "videoPoster": video_poster or "",
        "videoDuration": video_duration or "",
        "videoTooBig": bool(video_too_big and not clean_videos),
        "tgPost": tg_post or "",
        "embedUrl": embed_url or "",
        "date": date_str or datetime.now(timezone.utc).isoformat(),
        "isNew": True,
        "isDemo": False
    }


def is_real_estate_post(text: str) -> bool:
    return bool(text and len(text) >= 16 and re.search(
        r"(кварт|студи|дом|участ|жк|м²|м2|кв\.|₽|руб|млн|лям|этаж|комн|ремонт|ипотек|аренд|евро|соток|таунхаус|новострой|вторичк|прода[её]|лифт)",
        text, re.I
    ))


# =========================================================
# TELEGRAM
# =========================================================
def parse_telegram_page(page: str, channel: str):
    posts = []
    min_msg_num = None
    blocks = page.split("tgme_widget_message_wrap")
    for blk in blocks[1:]:
        pm = re.search(r'data-post="([^"]+)"', blk)
        data_post = pm.group(1).strip() if pm else ""
        if data_post and "/" in data_post:
            try:
                num = int(data_post.rsplit("/", 1)[1])
                if min_msg_num is None or num < min_msg_num:
                    min_msg_num = num
            except ValueError:
                pass

        tm = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', blk, re.S)
        if not tm:
            continue
        raw_html = tm.group(1)
        raw_html = re.sub(r"<br\s*/?>", "\n", raw_html, flags=re.I)
        raw_html = re.sub(r"</?(?:p|div)[^>]*>", "\n", raw_html, flags=re.I)
        text = html_lib.unescape(re.sub(r"<[^>]+>", "", raw_html)).strip()
        if not is_real_estate_post(text):
            continue

        videos = []
        for vm in re.findall(r'<video\b[^>]*\bsrc=["\'](https?://[^"\']+)["\']', blk, re.I):
            u = html_lib.unescape(vm)
            if u not in videos:
                videos.append(u)
        for sm in re.findall(r'<source\b[^>]*\bsrc=["\'](https?://[^"\']+)["\']', blk, re.I):
            u = html_lib.unescape(sm)
            if u not in videos:
                videos.append(u)

        has_video = bool(videos) or bool(re.search(
            r'tgme_widget_message_(?:video|roundvideo)', blk, re.I
        ))
        video_too_big = has_video and (not videos) and bool(re.search(
            r'message_media_not_supported|too\s+big', blk, re.I
        ))

        dur_m = re.search(r'class="[^"]*message_video_duration[^"]*"[^>]*>([^<]+)<', blk, re.I)
        video_duration = dur_m.group(1).strip() if dur_m else ""

        photos = []
        for pm_url in re.findall(
            r'class="[^"]*tgme_widget_message_photo_wrap[^"]*"[^>]*style="[^"]*url\([\'"]?(https?://[^\'")]+)[\'"]?\)',
            blk, re.I
        ):
            u = html_lib.unescape(pm_url)
            if u not in photos:
                photos.append(u)

        video_poster = ""
        for p_attr in re.findall(r'<video\b[^>]*\bposter=["\'](https?://[^"\']+)["\']', blk, re.I):
            video_poster = html_lib.unescape(p_attr)
            break
        if not video_poster:
            for vt in re.findall(
                r'class="[^"]*tgme_widget_message_(?:video|roundvideo)_thumb[^"]*"[^>]*style="[^"]*url\([\'"]?(https?://[^\'")]+)[\'"]?\)',
                blk, re.I
            ):
                video_poster = html_lib.unescape(vt)
                break

        if not photos and video_poster and not video_too_big:
            photos.append(video_poster)

        dt_m = re.search(r'<time[^>]+datetime="([^"]+)"', blk)
        date_str = dt_m.group(1) if dt_m else datetime.now(timezone.utc).isoformat()
        post_url = f"https://t.me/{data_post}" if data_post else f"https://t.me/{channel}"
        post_id = f"tg-live-{data_post.replace('/', '-')}" if data_post else None
        parsed = parse_post_text(
            text, "tg", post_url,
            photos=photos, date_str=date_str, custom_id=post_id,
            videos=videos, has_video=has_video, video_poster=video_poster,
            video_duration=video_duration, tg_post=data_post,
            video_too_big=video_too_big
        )
        if parsed:
            posts.append(parsed)
    return posts, min_msg_num


def fetch_telegram():
    all_posts = []
    before_id = None
    seen_ids = set()
    for _ in range(TG_PAGES):
        url = f"https://t.me/s/{TG_CHANNEL}" + (f"?before={before_id}" if before_id else "")
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=20) as resp:
            page = resp.read().decode("utf-8", errors="ignore")
        page_posts, min_num = parse_telegram_page(page, TG_CHANNEL)
        for p in page_posts:
            if p["id"] not in seen_ids:
                seen_ids.add(p["id"])
                all_posts.append(p)
        if not min_num or (before_id is not None and min_num >= before_id):
            break
        before_id = min_num
    return all_posts


# =========================================================
# VKONTAKTE
# =========================================================
def fetch_vk():
    if not VK_TOKEN:
        return []
    params = urllib.parse.urlencode({
        "owner_id": f"-{VK_GROUP_ID}",
        "count": "40",
        "v": "5.199",
        "access_token": VK_TOKEN
    })
    url = f"https://api.vk.com/method/wall.get?{params}"
    with urllib.request.urlopen(url, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    items = data.get("response", {}).get("items", [])
    posts = []
    for item in items:
        text = (item.get("text") or "").strip()
        if not is_real_estate_post(text):
            continue
        photos, videos = [], []
        video_poster, video_duration, embed_url, has_video = "", "", "", False
        for att in item.get("attachments", []):
            if att.get("type") == "photo":
                sizes = att.get("photo", {}).get("sizes", [])
                if sizes:
                    best = max(sizes, key=lambda s: s.get("width", 0))
                    if best.get("url") and best["url"] not in photos:
                        photos.append(best["url"])
            elif att.get("type") == "video":
                has_video = True
                vid = att.get("video", {})
                imgs = vid.get("image", [])
                if imgs:
                    best = max(imgs, key=lambda s: s.get("width", 0))
                    if best.get("url"):
                        if not video_poster:
                            video_poster = best["url"]
                        if best["url"] not in photos:
                            photos.append(best["url"])
                if not video_duration and vid.get("duration"):
                    video_duration = format_duration(vid.get("duration"))
                if not embed_url and vid.get("player"):
                    embed_url = vid["player"]
                files = vid.get("files") or {}
                for qk in ("mp4_720", "mp4_480", "mp4_360", "mp4_240"):
                    if files.get(qk):
                        if files[qk] not in videos:
                            videos.append(files[qk])
                        break
        ts = item.get("date")
        date_str = datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None
        pid = f"vk-live-{VK_GROUP_ID}-{item.get('id')}"
        purl = f"https://vk.ru/wall-{VK_GROUP_ID}_{item.get('id')}"
        parsed = parse_post_text(
            text, "vk", purl,
            photos=photos, date_str=date_str, custom_id=pid,
            videos=videos, has_video=has_video, video_poster=video_poster,
            video_duration=video_duration, embed_url=embed_url
        )
        if parsed:
            posts.append(parsed)
    return posts


# =========================================================
# MAX (Bot API platform-api.max.ru + JSON + RSS/Atom XML)
# =========================================================
def max_api_get(path: str, params: dict = None):
    qs = ("?" + urllib.parse.urlencode(params)) if params else ""
    url = f"https://platform-api.max.ru{path}{qs}"
    req = urllib.request.Request(url, headers={
        "Authorization": MAX_BOT_TOKEN,
        "User-Agent": UA,
        "Accept": "application/json"
    })
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_max_bot_messages(messages, channel_url=""):
    posts = []
    fallback_url = channel_url or MAX_CHANNEL_URL or "https://max.ru/"
    for msg in (messages or []):
        body = msg.get("body") or {}
        text = (body.get("text") or msg.get("text") or "").strip()
        if not is_real_estate_post(text):
            continue

        photos, videos = [], []
        video_poster, video_duration, has_video = "", "", False

        for att in (body.get("attachments") or msg.get("attachments") or []):
            atype = (att.get("type") or "").lower()
            payload = att.get("payload") or {}
            if atype in ("image", "photo"):
                u = payload.get("url") or att.get("url")
                if u and u not in photos:
                    photos.append(u)
            elif atype == "video":
                has_video = True
                thumb = (att.get("thumbnail") or {}).get("url") or payload.get("thumbnail")
                if thumb and not video_poster:
                    video_poster = thumb
                if att.get("duration") and not video_duration:
                    video_duration = format_duration(att.get("duration"))
                urls = att.get("urls") or payload.get("urls") or {}
                vurl = (
                    urls.get("mp4_720") or urls.get("mp4_480") or urls.get("mp4_360")
                    or urls.get("mp4_1080") or payload.get("url") or att.get("url")
                )
                if vurl and vurl not in videos:
                    videos.append(vurl)

        if not photos and video_poster:
            photos.append(video_poster)

        ts = msg.get("timestamp")
        if ts:
            ts_sec = ts / 1000.0 if ts > 1e12 else float(ts)
            date_str = datetime.fromtimestamp(ts_sec, timezone.utc).isoformat()
        else:
            date_str = datetime.now(timezone.utc).isoformat()

        mid = body.get("mid") or msg.get("mid") or msg.get("id")
        pid = f"max-bot-{mid}" if mid else None
        link_url = (msg.get("link") or {}).get("url") or fallback_url

        parsed = parse_post_text(
            text, "max", link_url,
            photos=photos, date_str=date_str, custom_id=pid,
            videos=videos, has_video=has_video,
            video_poster=video_poster, video_duration=video_duration
        )
        if parsed:
            posts.append(parsed)
    return posts


def fetch_max_via_bot():
    if not MAX_BOT_TOKEN:
        return []
    chat_ids = []
    if MAX_CHAT_ID:
        for cid in re.split(r"[,\s]+", MAX_CHAT_ID.strip()):
            if cid:
                chat_ids.append(cid)
    else:
        chats_resp = max_api_get("/chats", {"count": 50})
        for ch in (chats_resp.get("chats") or []):
            cid = ch.get("chat_id") or ch.get("id")
            if cid is not None:
                chat_ids.append(str(cid))

    if not chat_ids:
        print("MAX Bot API: бот авторизован, но не добавлен ни в один канал/чат (добавьте бота администратором в ваш канал MAX).", file=sys.stderr)
        return []

    all_posts = []
    for cid in chat_ids:
        try:
            resp = max_api_get("/messages", {"chat_id": cid, "count": 40})
            msgs = resp.get("messages") or []
            all_posts.extend(parse_max_bot_messages(msgs, MAX_CHANNEL_URL))
        except Exception as e:
            print(f"MAX Bot API warning (chat_id={cid}): {e}", file=sys.stderr)
    return all_posts


def parse_max_feed_payload(raw_text: str, source_url: str):
    trimmed = (raw_text or "").lstrip()
    if not trimmed:
        return []
    # HTML guard (e.g., user pasted https://max.ru/join/...)
    if trimmed.startswith("<!DOCTYPE") or trimmed.startswith("<html") or "<html" in trimmed[:300].lower():
        raise ValueError(
            "Указана HTML-страница (например, ссылка-приглашение max.ru/join/...), а не лента данных. "
            "MAX закрывает каналы от прямого парсинга: для автозагрузки из MAX добавьте токен бота "
            "MAX_BOT_TOKEN (от @MasterBot в MAX) в GitHub Secrets."
        )

    # RSS / Atom XML
    if trimmed.startswith("<"):
        root = ET.fromstring(trimmed)
        items = root.findall(".//item") or root.findall(".//{http://www.w3.org/2005/Atom}entry")
        posts = []
        for idx, el in enumerate(items):
            def get_tag(names):
                for nm in names:
                    node = el.find(nm)
                    if node is not None and node.text:
                        return node.text.strip()
                return ""
            title = get_tag(["title", "{http://www.w3.org/2005/Atom}title"])
            desc = get_tag(["description", "content", "{http://www.w3.org/2005/Atom}summary", "{http://www.w3.org/2005/Atom}content"])
            desc = html_lib.unescape(re.sub(r"<[^>]+>", "\n", desc)).strip()
            link = get_tag(["link"]) or MAX_CHANNEL_URL or "https://max.ru/"
            if not link or link == "https://max.ru/":
                lnode = el.find("{http://www.w3.org/2005/Atom}link")
                if lnode is not None and lnode.attrib.get("href"):
                    link = lnode.attrib["href"]
            text = (f"{title}\n{desc}".strip() if title and title not in desc else (desc or title))
            if not is_real_estate_post(text):
                continue
            photos, videos = [], []
            for enc in el.findall("enclosure"):
                eu = enc.attrib.get("url") or ""
                et = (enc.attrib.get("type") or "").lower()
                if not eu:
                    continue
                if "video" in et or eu.lower().endswith(".mp4"):
                    videos.append(eu)
                elif "image" in et or re.search(r"\.(?:jpe?g|png|webp)(\?|$)", eu, re.I):
                    photos.append(eu)
            guid = get_tag(["guid", "{http://www.w3.org/2005/Atom}id"]) or f"{idx}"
            pid = "max-rss-" + hashlib.md5(guid.encode("utf-8")).hexdigest()[:10]
            parsed = parse_post_text(text, "max", link, photos=photos, custom_id=pid, videos=videos, has_video=bool(videos))
            if parsed:
                posts.append(parsed)
        return posts

    # JSON
    data = json.loads(trimmed)
    items = data if isinstance(data, list) else (data.get("items") or data.get("posts") or data.get("messages") or [])
    posts = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            continue
        text = (it.get("description") or it.get("text") or (it.get("body") or {}).get("text") or "").strip()
        if not is_real_estate_post(text):
            continue
        parsed = parse_post_text(
            text, "max",
            it.get("url") or MAX_CHANNEL_URL or "https://max.ru/",
            photos=it.get("photos") or [],
            date_str=it.get("date"),
            custom_id=it.get("id") or f"max-feed-{i}",
            videos=it.get("videos") or [],
            has_video=bool(it.get("hasVideo") or it.get("videos")),
            video_poster=it.get("videoPoster") or "",
            video_duration=it.get("videoDuration") or "",
            embed_url=it.get("embedUrl") or ""
        )
        if not parsed:
            continue
        if it.get("title"):
            parsed["title"] = it["title"]
        if it.get("price"):
            parsed["price"] = int(it["price"])
        if it.get("area"):
            parsed["area"] = float(it["area"])
        posts.append(parsed)
    return posts


def fetch_max():
    posts = []
    if MAX_BOT_TOKEN:
        posts.extend(fetch_max_via_bot())
    if MAX_FEED_URL:
        if re.match(r"^https?://(?:www\.|web\.)?max\.ru/join/", MAX_FEED_URL, re.I):
            print(
                "MAX: MAX_FEED_URL содержит ссылку-приглашение max.ru/join/..., "
                "которая не отдаёт посты напрямую. Используйте её в MAX_CHANNEL_URL (для кнопки на сайте), "
                "а для автозагрузки постов добавьте MAX_BOT_TOKEN от @MasterBot в GitHub Secrets.",
                file=sys.stderr
            )
        else:
            req = urllib.request.Request(MAX_FEED_URL, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = resp.read().decode("utf-8", errors="ignore")
            posts.extend(parse_max_feed_payload(body, MAX_FEED_URL))
    return posts


# =========================================================
# LOCAL MEDIA MIRRORING (fixes expired TG CDN & mobile blocks)
# =========================================================
def safe_slug(s: str) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", s or "item")[:48]


def guess_ext(url: str, content_type: str, default_ext: str) -> str:
    ct = (content_type or "").lower()
    if "mp4" in ct:
        return ".mp4"
    if "webm" in ct:
        return ".webm"
    if "png" in ct:
        return ".png"
    if "webp" in ct:
        return ".webp"
    if "jpeg" in ct or "jpg" in ct:
        return ".jpg"
    m = re.search(r"\.(mp4|webm|jpe?g|png|webp)(?:\?|$)", url or "", re.I)
    if m:
        ext = "." + m.group(1).lower()
        return ".jpg" if ext == ".jpeg" else ext
    return default_ext


def download_media_file(url: str, target_base: str, max_bytes: int, default_ext: str, expected_kind: str):
    if not url or not re.match(r"^https?://", url, re.I):
        return None
    # Check if already downloaded with any supported extension
    for ext in (".mp4", ".webm", ".jpg", ".png", ".webp"):
        existing = target_base + ext
        if os.path.exists(existing) and os.path.getsize(existing) > 512:
            return existing.replace("\\", "/")

    req = urllib.request.Request(url, headers={"User-Agent": UA, "Referer": "https://t.me/"})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            ctype = resp.headers.get("Content-Type", "")
            if expected_kind == "video" and ("html" in ctype.lower() or "text/" in ctype.lower()):
                return None
            if expected_kind == "image" and ("html" in ctype.lower() or "text/" in ctype.lower()):
                return None
            clen = resp.headers.get("Content-Length")
            if clen and int(clen) > max_bytes:
                return None
            chunks = []
            total = 0
            while True:
                buf = resp.read(65536)
                if not buf:
                    break
                total += len(buf)
                if total > max_bytes:
                    return None
                chunks.append(buf)
            if total < 512:
                return None
            ext = guess_ext(url, ctype, default_ext)
            out_file = target_base + ext
            with open(out_file, "wb") as f:
                for ch in chunks:
                    f.write(ch)
            return out_file.replace("\\", "/")
    except Exception as e:
        print(f"Media download warning ({url[:60]}): {e}", file=sys.stderr)
        return None



def optimize_video_faststart(src_path: str, dst_path: str):
    """Перекодирует видео в лёгкий 480p H.264 с -movflags +faststart для мгновенного старта на телефоне."""
    if not src_path or not os.path.exists(src_path):
        return None
    ffmpeg_bin = shutil.which("ffmpeg")
    if not OPTIMIZE_VIDEO or not ffmpeg_bin:
        return src_path.replace("\\", "/")
    tmp_out = dst_path + ".tmp.mp4"
    try:
        cmd = [
            ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-i", src_path,
            "-vf", "scale='min(480,iw)':-2",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "64k", "-ac", "1",
            "-movflags", "+faststart",
            tmp_out
        ]
        res = subprocess.run(cmd, timeout=90)
        if res.returncode == 0 and os.path.exists(tmp_out) and os.path.getsize(tmp_out) > 1024:
            os.replace(tmp_out, dst_path)
            if src_path != dst_path and os.path.exists(src_path):
                try:
                    os.remove(src_path)
                except OSError:
                    pass
            return dst_path.replace("\\", "/")
    except Exception:
        pass
    if os.path.exists(tmp_out):
        try:
            os.remove(tmp_out)
        except OSError:
            pass
    return src_path.replace("\\", "/")


def extract_hd_poster(video_path: str, poster_path: str):
    """Вытаскивает чёткий кадр из видео (1-я секунда), чтобы вместо размытой заглушки сразу была картинка."""
    if os.path.exists(poster_path) and os.path.getsize(poster_path) > 1024:
        return poster_path.replace("\\", "/")
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin or not video_path or not os.path.exists(video_path):
        return None
    try:
        cmd = [
            ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
            "-ss", "00:00:01", "-i", video_path,
            "-vframes", "1", "-vf", "scale='min(540,iw)':-2", "-q:v", "4",
            poster_path
        ]
        res = subprocess.run(cmd, timeout=20)
        if res.returncode == 0 and os.path.exists(poster_path) and os.path.getsize(poster_path) > 512:
            return poster_path.replace("\\", "/")
    except Exception:
        pass
    return None


def mirror_media_for_posts(posts):
    if not MIRROR_MEDIA:
        return
    os.makedirs(MEDIA_DIR, exist_ok=True)
    used_files = set()
    total_bytes = 0
    mirrored_videos = 0

    for post in posts[:35]:
        slug = safe_slug(post.get("id"))
        remote_photos = list(post.get("remotePhotos") or [u for u in (post.get("photos") or []) if str(u).startswith("http")])
        remote_videos = list(post.get("remoteVideos") or [u for u in (post.get("videos") or []) if str(u).startswith("http")])
        post["remotePhotos"] = remote_photos
        post["remoteVideos"] = remote_videos

        # Mirror up to 4 photos per post
        local_photos = []
        for idx, purl in enumerate(remote_photos[:4]):
            if total_bytes >= MAX_MEDIA_TOTAL_BYTES:
                local_photos.append(purl)
                continue
            base = os.path.join(MEDIA_DIR, f"{slug}_p{idx}")
            local_p = download_media_file(purl, base, MAX_PHOTO_BYTES, ".jpg", "image")
            if local_p:
                used_files.add(os.path.basename(local_p))
                total_bytes += os.path.getsize(local_p)
                local_photos.append(local_p)
            else:
                local_photos.append(purl)
        if local_photos:
            post["photos"] = local_photos

        # Mirror video poster
        vp = post.get("videoPoster") or ""
        vp_orig = vp
        if vp.startswith("http") and total_bytes < MAX_MEDIA_TOTAL_BYTES:
            base = os.path.join(MEDIA_DIR, f"{slug}_vp")
            local_vp = download_media_file(vp, base, MAX_PHOTO_BYTES, ".jpg", "image")
            if local_vp:
                used_files.add(os.path.basename(local_vp))
                total_bytes += os.path.getsize(local_vp)
                post["videoPoster"] = local_vp
        elif vp.startswith(MEDIA_DIR + "/") and os.path.exists(vp):
            used_files.add(os.path.basename(vp))

        # Mirror & optimize first direct video with ffmpeg (faststart + 480p = starts in <0.5s!)
        local_videos = []
        for idx, vurl in enumerate(remote_videos[:1]):
            if mirrored_videos < MAX_MIRRORED_VIDEOS and total_bytes < MAX_MEDIA_TOTAL_BYTES:
                base = os.path.join(MEDIA_DIR, f"{slug}_v{idx}")
                opt_path = base + "_fast.mp4"
                if os.path.exists(opt_path) and os.path.getsize(opt_path) > 1024:
                    local_v = opt_path.replace("\\", "/")
                else:
                    raw_v = download_media_file(vurl, base, MAX_VIDEO_BYTES, ".mp4", "video")
                    local_v = optimize_video_faststart(raw_v, opt_path) if raw_v else None
                if local_v and os.path.exists(local_v):
                    used_files.add(os.path.basename(local_v))
                    total_bytes += os.path.getsize(local_v)
                    mirrored_videos += 1
                    local_videos.append(local_v)
                    # Extract crisp HD poster from the video itself (replaces Telegram blurry thumb!)
                    poster_path = os.path.join(MEDIA_DIR, f"{slug}_hd.jpg")
                    hd_poster = extract_hd_poster(local_v, poster_path)
                    if hd_poster:
                        used_files.add(os.path.basename(hd_poster))
                        total_bytes += os.path.getsize(hd_poster)
                        post["videoPoster"] = hd_poster
                        if len(post.get("photos") or []) == 1 and post.get("remotePhotos") == [vp_orig]:
                            post["photos"] = [hd_poster]
                    continue
            local_videos.append(vurl)
        if local_videos:
            post["videos"] = local_videos

        # Mark already-local paths as used
        for pth in (post.get("photos") or []) + (post.get("videos") or []):
            if str(pth).startswith(MEDIA_DIR + "/") and os.path.exists(pth):
                used_files.add(os.path.basename(pth))

    # Prune old unreferenced media files so repository never bloats
    if os.path.isdir(MEDIA_DIR):
        for fn in os.listdir(MEDIA_DIR):
            if fn == ".gitkeep":
                continue
            if fn not in used_files:
                try:
                    os.remove(os.path.join(MEDIA_DIR, fn))
                except OSError:
                    pass
    print(f"Media mirror: {len(used_files)} files kept (~{total_bytes / (1024 * 1024):.1f} MB, videos: {mirrored_videos})")


def main():
    all_posts = []
    if os.path.exists(OUT_PATH):
        try:
            with open(OUT_PATH, "r", encoding="utf-8") as f:
                existing = json.load(f)
            if isinstance(existing, list):
                all_posts = [p for p in existing if not p.get("isDemo")]
        except Exception as e:
            print("Warning reading existing posts.json:", e, file=sys.stderr)

    by_id = {p["id"]: p for p in all_posts if p.get("id")}
    for label, fn in [("Telegram", fetch_telegram), ("VK", fetch_vk), ("MAX", fetch_max)]:
        try:
            fetched = fn()
            vid_cnt = sum(1 for p in fetched if p.get("videos"))
            for p in fetched:
                old = by_id.get(p["id"])
                if old and old.get("manualEdited"):
                    p["price"] = old.get("price", p["price"])
                    p["title"] = old.get("title", p["title"])
                    p["manualEdited"] = True
                by_id[p["id"]] = p
            print(f"{label}: {len(fetched)} posts fetched ({vid_cnt} with direct video)")
        except Exception as e:
            print(f"{label} sync warning: {e}", file=sys.stderr)

    result = sorted(by_id.values(), key=lambda x: x.get("date", ""), reverse=True)[:MAX_POSTS_KEEP]
    mirror_media_for_posts(result)

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"Saved {len(result)} real posts to {OUT_PATH}")


if __name__ == "__main__":
    main()
