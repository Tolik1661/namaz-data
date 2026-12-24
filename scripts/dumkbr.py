#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Духовное управление мусульман Кабардино-Балкарской Республики (ДУМ КБР):
годовой «График намазов по КБР» — одна таблица на всю республику.

Таблица выходит раз в год (обычно в декабре) PDF-файлом на cloud.mail.ru,
ссылка — на главной kbrdum.ru. Проверенные таблицы лежат снимками в
scripts/data/dumkbr/<год>.json (2026 и 2027 сверены с PDF: по 365 дней). Если на раннере
есть pypdf, скрипт сам скачивает PDF и подхватывает таблицу нового года.

Формулой таблица не воспроизводится (Фаджр = восход − 90…109 мин, Иша =
Магриб + 100…110 мин по сезонам), поэтому резервного расчёта нет: где таблицы
нет, приложение считает само. Мазхаб таблицы — ханафитский (решение владельца).
"""

import calendar as cal
import json
import pathlib
import re
import sys
from datetime import date, datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from local_authorities import http, horizon, validate_day      # noqa: E402
from official_feeds import entry, write_horizon                # noqa: E402

DATA = pathlib.Path(__file__).resolve().parent / "data" / "dumkbr"
KEYS = ("fajr", "sunrise", "dhuhr", "asr", "maghrib", "isha")
OFFICIAL = ("kbrdum.ru (Духовное управление мусульман КБР — официальная таблица по республике)",
            "https://kbrdum.ru")

# Таблица «по КБР» действует для всей республики
CITIES = [
    {"slug": "ru/nalchik", "name": "Нальчик", "lat": 43.4846, "lon": 43.6071},
    {"slug": "ru/baksan", "name": "Баксан", "lat": 43.6819, "lon": 43.5345},
    {"slug": "ru/prokhladny", "name": "Прохладный", "lat": 43.7575, "lon": 44.0297},
    {"slug": "ru/tyrnyauz", "name": "Тырныауз", "lat": 43.3981, "lon": 42.9214},
    {"slug": "ru/nartkala", "name": "Нарткала", "lat": 43.5578, "lon": 43.8575},
    {"slug": "ru/terek", "name": "Терек", "lat": 43.4839, "lon": 44.1402},
    {"slug": "ru/mayskiy", "name": "Майский", "lat": 43.6281, "lon": 44.0517},
    {"slug": "ru/chegem", "name": "Чегем", "lat": 43.5667, "lon": 43.5833},
    {"slug": "ru/zalukokoazhe", "name": "Залукокоаже", "lat": 43.9000, "lon": 43.2167},
    {"slug": "ru/kashkhatau", "name": "Кашхатау", "lat": 43.3181, "lon": 43.6069},
]
for _c in CITIES:
    _c.update(country="RU", timezone="Europe/Moscow")

MONTHS = ["ЯНВАРЬ", "ФЕВРАЛЬ", "МАРТ", "АПРЕЛЬ", "МАЙ", "ИЮНЬ", "ИЮЛЬ", "АВГУСТ",
          "СЕНТЯБРЬ", "ОКТЯБРЬ", "НОЯБРЬ", "ДЕКАБРЬ"]


# Соседние дни отличаются на 0–3 минуты. В таблице 2027 года у самого ДУМ есть ступенька:
# Фаджр 31 мая 02:53, 1 июня 02:41. Поэтому от 6 минут — предупреждение, от 21 — отказ
WARN_JUMP, MAX_JUMP = 5, 20


def hhmm(t):
    h, m = t.replace(".", ":").split(":")
    return f"{int(h):02d}:{m}"


def check_year(year, table):
    n = 366 if cal.isleap(year) else 365
    if len(table) != n:
        raise ValueError(f"ДУМ КБР {year}: {len(table)} дней вместо {n}")
    for ds, times in table.items():
        validate_day(f"ДУМ КБР {ds}", dict(zip(KEYS, times), date=ds))


def glyph_groups(line):
    """Строка PDF со шрифтом без имён букв: «/59 □/8 /23□ /38 /60 …» → группы номеров глифов."""
    return [g for g in (re.findall(r"/(\d+)", part) for part in re.split(r"[^/\d\s]+", line)) if g]


def parse_glyph_pages(texts):
    """Таблица из PDF, где вместо букв и цифр номера глифов (так вышел график на 2027 год).

    Имён букв в таком файле нет, но строки идут по порядку дней 1, 2, 3 … — по номерам дней
    однозначно восстанавливаются все цифры. Год берётся из заголовка, месяц — по порядку
    страниц. Дальше проверки: цифра и день недели не меняют глиф, времена соседних дней близки."""
    if len(texts) != 12:
        raise ValueError(f"ДУМ КБР: страниц {len(texts)} вместо 12")
    rows, heads = [], []
    for text in texts:
        page_rows, head = [], []
        for line in text.split("\n"):
            groups = glyph_groups(line)
            flat = [g for group in groups for g in group]
            # день (1–2 глифа) + день недели (2) + шесть времён по пять глифов
            if len(flat) in (33, 34) and len({flat[-3 - 5 * i] for i in range(6)}) == 1:
                page_rows.append((flat[:-32], flat[-32:-30], [flat[-30 + 5 * i:][:5] for i in range(6)]))
            else:
                head += groups
        rows.append(page_rows)
        heads.append(head)

    digit = {}
    for page_rows in rows:
        for number, (day, _, _) in enumerate(page_rows, 1):
            if len(day) != len(str(number)):
                raise ValueError(f"ДУМ КБР: нарушен порядок дней около {number}")
            for glyph, char in zip(day, str(number)):
                if digit.setdefault(glyph, char) != char:
                    raise ValueError(f"ДУМ КБР: глиф /{glyph} — и {digit[glyph]}, и {char}")

    def read(glyphs):
        return "".join(digit.get(g, "?") for g in glyphs)

    years = {next((read(g) for g in head if re.fullmatch(r"20\d\d", read(g))), None) for head in heads}
    if len(years) != 1 or None in years:
        raise ValueError(f"ДУМ КБР: год в заголовках не прочитан ({years})")
    year = int(years.pop())

    table, weekday = {}, {}
    for month, page_rows in enumerate(rows, 1):
        if len(page_rows) != cal.monthrange(year, month)[1]:
            raise ValueError(f"ДУМ КБР {year}-{month:02d}: строк {len(page_rows)}")
        for number, (_, name, times) in enumerate(page_rows, 1):
            day = date(year, month, number)
            if weekday.setdefault(tuple(name), day.weekday()) != day.weekday():
                raise ValueError(f"ДУМ КБР {day}: день недели не сходится с календарём")
            table[day.isoformat()] = [f"{read(t[:2])}:{read(t[3:])}" for t in times]
    check_year(year, table)
    check_smooth(year, table)
    return year, table


def check_smooth(year, table):
    """Соседние дни отличаются на минуты: скачок — признак перепутанных страниц или цифр."""
    days = sorted(table)
    for a, b in zip(days, days[1:]):
        for key, x, y in zip(KEYS, table[a], table[b]):
            jump = abs((int(y[:2]) - int(x[:2])) * 60 + int(y[3:]) - int(x[3:]))
            if jump > MAX_JUMP:
                raise ValueError(f"ДУМ КБР {year}: {key} {a} {x} → {b} {y}")
            if jump > WARN_JUMP:
                print(f"[WARN] ДУМ КБР {year}: ступенька в таблице, {key} {a} {x} → {b} {y}", file=sys.stderr)


def parse_pdf(data):
    """Текст PDF: страница на месяц, строки «день  Дн  HH:MM ×6»; кириллица как /uniXXXX."""
    import io
    import pypdf                                                      # есть не на всех раннерах
    year, table = None, {}
    texts = [page.extract_text() for page in pypdf.PdfReader(io.BytesIO(data)).pages]
    for text in texts:
        text = re.sub(r"/uni([0-9A-Fa-f]{4})", lambda m: chr(int(m.group(1), 16)), text)
        head = re.search(r"НА\s+(" + "|".join(MONTHS) + r")\s+(\d{4})", text.upper())
        if not head:
            continue
        month, year = MONTHS.index(head.group(1)) + 1, int(head.group(2))
        t = r"(\d{1,2}[:.]\d{2})"
        for row in re.findall(r"(?m)^\s*(\d{1,2})\s+\S{2}\s+" + r"\s+".join([t] * 6), text):
            table[f"{year:04d}-{month:02d}-{int(row[0]):02d}"] = [hhmm(x) for x in row[1:]]
    if year is None:
        return parse_glyph_pages(texts)
    check_year(year, table)
    return year, table


def fetch_online():
    """Все PDF «график намазов» по ссылкам cloud.mail.ru с главной kbrdum.ru."""
    page = http("https://kbrdum.ru/").decode("utf-8", "replace")
    found = {}
    for link in sorted(set(re.findall(r"https://cloud\.mail\.ru/public/[\w/]+", page))):
        # Каждая ссылка отдельно: битая или удалённая старая PDF не должна мешать подхватить новую
        try:
            public = link.split("/public/", 1)[1]
            html = http(link).decode("utf-8", "replace")
            # 2026kbr.pdf, «01График намазов на 2027 год по КБР.pdf» — имя каждый год новое
            name = re.search(r'"name":\s*"[^"]*20\d\d[^"]*\.pdf"', html)
            server = re.search(r'weblink_get[^}]*?"url":\s*"([^"]+)"', html)
            if not (name and server):
                continue
            data = http(f"{server.group(1)}/{public}", headers={"Referer": link})
            year, table = parse_pdf(data)
        except Exception as e:                                        # noqa: BLE001
            print(f"[WARN] ДУМ КБР: {link} не разобран: {e}", file=sys.stderr)
            continue
        found[year] = table
    return found


def tables(today):
    known = {int(f.stem): json.loads(f.read_text(encoding="utf-8")) for f in DATA.glob("*.json")}
    for year, table in known.items():
        check_year(year, table)
    try:
        import pypdf  # noqa: F401
    except ImportError:
        print("[WARN] ДУМ КБР: pypdf не установлен — используются только снимки таблиц", file=sys.stderr)
        return known
    try:
        for year, table in fetch_online().items():
            if year not in known:
                print(f"[OK] ДУМ КБР: новая таблица на {year} год — сохраните снимок scripts/data/dumkbr/{year}.json")
                (DATA / f"{year}.json").write_text(json.dumps(table, ensure_ascii=False, separators=(",", ":")),
                                                   encoding="utf-8")
                known[year] = table
            elif table != known[year]:
                print(f"[WARN] ДУМ КБР: таблица {year} на сайте изменилась — снимок обновлён", file=sys.stderr)
                (DATA / f"{year}.json").write_text(json.dumps(table, ensure_ascii=False, separators=(",", ":")),
                                                   encoding="utf-8")
                known[year] = table
    except Exception as e:                                            # noqa: BLE001
        print(f"[WARN] ДУМ КБР: PDF с kbrdum.ru не получен, используются снимки: {e}", file=sys.stderr)
    return known


def collect(index, failures, today=None):
    today = today or datetime.now(timezone.utc).date()
    known = tables(today)
    if today.year not in known:
        print(f"[ERROR] ДУМ КБР: нет таблицы на {today.year} год", file=sys.stderr)
        failures.append("ru/nalchik")
    if today.month == 12 and today.year + 1 not in known:
        if today >= date(today.year, 12, 15):
            # Ранний алерт: 1 января без таблицы 10 городов КБР уйдут на расчёт приложения.
            # Commit всё равно выполнится (шаг «Fail if some sources failed» идёт после него)
            print(f"[ERROR] ДУМ КБР: до 1 января нет таблицы на {today.year + 1} год — добавьте снимок "
                  f"scripts/data/dumkbr/{today.year + 1}.json", file=sys.stderr)
            if "ru/nalchik" not in failures:
                failures.append("ru/nalchik")
        else:
            print(f"[WARN] ДУМ КБР: таблица на {today.year + 1} год ещё не опубликована", file=sys.stderr)
    days = {}
    for table in known.values():
        for ds, times in table.items():
            days[ds] = {"date": ds, **dict(zip(KEYS, times))}
    for city in CITIES:
        # Таблица «по КБР» — как есть для всех городов республики (решение владельца)
        written = write_horizon(city, today, days, *OFFICIAL, None, None, "hanafi")
        print(f"[OK] {city['slug']}: {' '.join(written) or 'нет данных'}")
        current = f"{today.year}-{today.month:02d}"
        if any(w.startswith(current) for w in written):
            index.append(entry(city, "hanafi", OFFICIAL[0], "official"))


if __name__ == "__main__":
    idx, fails = [], []
    collect(idx, fails)
    print(f"городов: {len(idx)}, ошибок: {len(fails)}")
    sys.exit(1 if fails else 0)
