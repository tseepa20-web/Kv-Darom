#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Синхронизация реальных постов для «Краснодар | Квартиры Даром».
Источники:
  - Telegram: https://t.me/s/<TG_CHANNEL> (по умолчанию firstprices) — работает без ключей
  - ВКонтакте: VK API wall.get (нужен секрет VK_TOKEN и VK_GROUP_ID=244465560)
  - MAX: необязательная переменная MAX_FEED_URL (JSON-лента)

Скрипт не добавляет демо-посты и не подставляет выдуманные цены:
если цена не указана однозначно, сохраняется price = 0 («Цена по запросу»).
"""

import hashlib
import html as html_lib
import json
import os
import re
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timezone

TG_CHANNEL = os.environ.get("TG_CHANNEL", "firstprices").lstrip("@").strip() or "firstprices"
VK_GROUP_ID = re.sub(r"\D", "", os.environ.get("VK_GROUP_ID", "244465560")) or "244465560"
VK_TOKEN = os.environ.get("VK_TOKEN", "").strip()
MAX_FEED_URL = os.environ.get("MAX_FEED_URL", "").strip()
OUT_PATH = os.environ.get("OUT_PATH", "posts.json")

DISTRICTS = [
    "Любимово", "Губернский", "Панорама", "Парк Галицкого", "ФМР", "Фестивальный",
    "ЮМР", "Юбилейный", "ГМР", "Гидрострой", "КМР", "Комсомольский", "ЧМР", "Черёмушки",
    "Энка", "Западный обход", "Музыкальный", "Российский", "ККБ", "Центр", "ЗИП", "ЗиП",
    "Знаменский", "Новознаменский", "Немецкая деревня", "Молодёжный", "Восточно-Кругликовский",
    "Плодородный", "Индустриальный", "Прикубанский", "Карасунский", "Северный", "Яблоновский",
    "Самолёт", "Достояние", "Родные просторы", "Дыхание", "Фонтаны", "Свобода", "Красная площадь",
    "Новая Адыгея", "Энем", "Северная", "Бауцентр"
]

EXCLUDE_BEFORE_RE = re.compile(
    r"(?:взнос|пв\b|первоначальн|мат\.?\s*кап|маткап|материнск|скидк|торг\s+на|"
    r"выгод\w*\s+на|субсид|доплат|комисси|ипотек\w*\s+до|лимит|одобрени|долг|"
    r"обременени|плат[её]ж|ежемесячн|страховк|депозит|залог|коммунал|на\s+ремонт|"
    r"ремонт\s+на|вложен|сертификат|херсонск|эскроу|цена\s+за\s+м|стоимость\s+м|"
    r"за\s+квадрат|за\s+1\s*м|снижен\w*\s+на|дешевле\s+на|старая\s+цена|вместо|"
    r"ранее|было|была|налог|за\s+услуги|оформлени)",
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
    r"(\d{1,3})[ \t]*(?:млн\.?|миллион[а-яё]*)[ \t]+(\d{1,3})[ \t]*(?:тыс\.?|т\.?[ \t]*р\.?)"
    r"|(\d{1,3})[ \t]*(?:млн\.?|миллион[а-яё]*)[ \t]+(\d{3})(?![0-9а-яёa-z]|[ \t]*(?:м2|м²|кв|эт|сот|комн|год))"
    r"|(\d{1,3}(?:[.,]\d{1,3})?)[ \t]*(?:млн\.?|миллион[а-яё]*)"
    r"|(\d{1,3}(?:[ .,\u00a0\u202f]\d{3})+|\d{3,5})[ \t]*(?:тыс\.?(?:[ \t]*р(?:уб)?\.?)?|т\.?[ \t]*р\.?|к(?![а-яёa-z0-9]))"
    r"|(\d{1,3}(?:[ .,\u00a0\u202f]\d{3}){1,2}|\d{5,9})"
    r")"
)
AMOUNT_RE = re.compile(AMOUNT_PATTERN, re.I)

def clean_for_price(text: str) -> str:
    t = re.sub(r"[\u00a0\u202f\u2009\u2007]", " ", text or "")
    t = re.sub(r"[\u200b-\u200d\ufeff]", "", t)
    t = re.sub(r"https?://\S+|(?:t\.me|vk\.ru|vk\.com|max\.ru)/\S+", " ", t, flags=re.I)
    t = re.sub(r"\b\d{1,2}\.\d{1,2}\.\d{2,4}\b", " ", t)
    t = re.sub(r"(^|[^\d])(?:\+7|8|7)[\s\-\(\)]*\d{3}[\s\-\(\)]*\d{3}[\s\-]*\d{2}[\s\-]*\d{2}(?!\d)", r"\1 ", t)
    t = re.sub(r"(^|[^\d])\d{3}[\s\-]\d{2}[\s\-]\d{2}(?!\d)", r"\1 ", t)
    t = re.sub(r"(^|[^\d])\d{10,}(?!\d)", r"\1 ", t)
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
        r"(?:прода[её]тся|продажа|куп[ия]|ипотек|новострой|собственник|в\s+договоре|млн|плат[её]ж|ежемесячн|первоначальн|взнос|₽\s*/\s*м|за\s*м²)",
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

    filler = r"[^\d\n]{0,20}"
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

    if not is_rent:
        fmt_re = re.compile(r"(^|[^\d])(\d{1,3}[ .,\u00a0\u202f]\d{3}[ .,\u00a0\u202f]\d{3})(?!\d)")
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

def parse_post_text(raw_text, source, source_url, photos=None, date_str=None, custom_id=None):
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
              or re.search(r"\b(\d{1,2}/\d{1,2})\s*(?:эт|этаж)?", text, re.I)
    if floor_m:
        floor = re.sub(r"\s+", "", floor_m.group(1))

    ptype = "1-к"
    if re.search(r"дом|коттедж|таунхаус|участок|соток|сот\.", text, re.I):
        ptype = "Дома/Участки"
    elif re.search(r"студи", text, re.I):
        ptype = "Студия"
    elif re.search(r"(?:3\s*-?\s*к|3\s*комн|тр[её]хкомн|тр[её]шка|4\s*-?\s*к|евро\s*-?\s*3)", text, re.I):
        ptype = "3-к+"
    elif re.search(r"(?:2\s*-?\s*к|2\s*комн|двухкомн|двушка|евро\s*-?\s*2|евродвуш)", text, re.I):
        ptype = "2-к"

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
        "photos": photos or [],
        "date": date_str or datetime.now(timezone.utc).isoformat(),
        "isNew": True,
        "isDemo": False
    }

def is_real_estate_post(text: str) -> bool:
    return bool(text and len(text) >= 18 and re.search(
        r"(кварт|студи|дом|участ|жк|м²|м2|кв\.|₽|руб|млн|этаж|комн|ремонт|ипотек|аренд|евро|соток|таунхаус|новострой|вторичк|прода[её])",
        text, re.I
    ))

def fetch_telegram():
    url = f"https://t.me/s/{TG_CHANNEL}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        page = resp.read().decode("utf-8", errors="ignore")

    posts = []
    blocks = page.split("tgme_widget_message_wrap")
    for blk in blocks[1:]:
        pm = re.search(r'data-post="([^"]+)"', blk)
        data_post = pm.group(1) if pm else ""
        tm = re.search(r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', blk, re.S)
        if not tm:
            continue
        raw_html = tm.group(1)
        raw_html = re.sub(r"<br\s*/?>", "\n", raw_html, flags=re.I)
        raw_html = re.sub(r"</?(?:p|div)[^>]*>", "\n", raw_html, flags=re.I)
        text = html_lib.unescape(re.sub(r"<[^>]+>", "", raw_html)).strip()
        if not is_real_estate_post(text):
            continue
        photos = []
        for pm_url in re.findall(r'class="tgme_widget_message_photo_wrap[^"]*"[^>]*style="[^"]*url\([\'"]?(https?://[^\'")]+)[\'"]?\)', blk, re.I):
            if pm_url not in photos:
                photos.append(pm_url)
        if not photos:
            for vm_url in re.findall(r'class="tgme_widget_message_video_thumb[^"]*"[^>]*style="[^"]*url\([\'"]?(https?://[^\'")]+)[\'"]?\)', blk, re.I):
                if vm_url not in photos:
                    photos.append(vm_url)
        dt_m = re.search(r'<time[^>]+datetime="([^"]+)"', blk)
        date_str = dt_m.group(1) if dt_m else datetime.now(timezone.utc).isoformat()
        post_url = f"https://t.me/{data_post}" if data_post else f"https://t.me/{TG_CHANNEL}"
        post_id = f"tg-live-{data_post.replace('/', '-')}" if data_post else None
        parsed = parse_post_text(text, "tg", post_url, photos, date_str, post_id)
        if parsed:
            posts.append(parsed)
    return posts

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
        photos = []
        for att in item.get("attachments", []):
            if att.get("type") == "photo":
                sizes = att.get("photo", {}).get("sizes", [])
                if sizes:
                    best = max(sizes, key=lambda s: s.get("width", 0))
                    if best.get("url"):
                        photos.append(best["url"])
            elif att.get("type") == "video":
                imgs = att.get("video", {}).get("image", [])
                if imgs:
                    best = max(imgs, key=lambda s: s.get("width", 0))
                    if best.get("url"):
                        photos.append(best["url"])
        ts = item.get("date")
        date_str = datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None
        pid = f"vk-live-{VK_GROUP_ID}-{item.get('id')}"
        purl = f"https://vk.ru/wall-{VK_GROUP_ID}_{item.get('id')}"
        parsed = parse_post_text(text, "vk", purl, photos, date_str, pid)
        if parsed:
            posts.append(parsed)
    return posts

def fetch_max():
    if not MAX_FEED_URL:
        return []
    with urllib.request.urlopen(MAX_FEED_URL, timeout=20) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    items = data if isinstance(data, list) else (data.get("items") or data.get("posts") or [])
    posts = []
    for i, it in enumerate(items):
        text = it.get("description") or it.get("text") or ""
        parsed = parse_post_text(text, "max", it.get("url") or "https://max.ru/", it.get("photos") or [], it.get("date"), it.get("id") or f"max-feed-{i}")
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
            for p in fetched:
                by_id[p["id"]] = p
            print(f"{label}: {len(fetched)} posts fetched")
        except Exception as e:
            print(f"{label} sync warning: {e}", file=sys.stderr)

    result = sorted(by_id.values(), key=lambda x: x.get("date", ""), reverse=True)
    with open(OUT_PATH, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"Saved {len(result)} real posts to {OUT_PATH}")

if __name__ == "__main__":
    main()
