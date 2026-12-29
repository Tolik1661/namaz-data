#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Парсер расписаний намазов Малайзии: api.waktusolat.app — официальные данные
JAKIM (Jabatan Kemajuan Islam Malaysia, e-Solat). Шафиитский мазхаб.
API отдаёт весь текущий месяц unix-таймстампами; конвертируем в HH:mm
малайзийского времени (вся страна UTC+8).
"""

import json
import pathlib
import sys
import urllib.request
from datetime import datetime, timezone, timedelta

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from calc_engine import KEYS, Profile, month_schedule  # noqa: E402
from local_authorities import validate_day, write_json_if_changed  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
MYT = timezone(timedelta(hours=8))   # Malaysia Time, UTC+8


def _city(zone, slug, name, lat, lon):
    return {
        "zone": zone, "slug": f"my/{slug}", "name": name,
        "country": "MY", "lat": lat, "lon": lon,
        "timezone": "Asia/Kuala_Lumpur", "madhab": "shafi",
    }


# Зоны JAKIM для крупных городов (коды проверены по /zones)
CITIES = [
    _city("WLY01", "kuala-lumpur", "Куала-Лумпур", 3.1390, 101.6869),
    _city("SGR01", "shah-alam",    "Шах-Алам",     3.0733, 101.5185),
    _city("JHR02", "johor-bahru",  "Джохор-Бару",  1.4927, 103.7414),
    _city("PNG01", "george-town",  "Джорджтаун (Пенанг)", 5.4141, 100.3288),
    _city("PRK02", "ipoh",         "Ипох",         4.5975, 101.0901),
    _city("KTN01", "kota-bharu",   "Кота-Бару",    6.1254, 102.2381),
    _city("SWK08", "kuching",      "Кучинг",       1.5533, 110.3592),
    _city("SBH07", "kota-kinabalu","Кота-Кинабалу", 5.9804, 116.0735),
]

SOURCE = "JAKIM e-Solat (api.waktusolat.app, шафиитский мазхаб)"
CALC_SOURCE = "JAKIM e-Solat (резервный расчёт по методике JAKIM: API не отдал месяц)"
CALC_URL = "https://github.com/Tolik1661/namaz-data/blob/main/scripts/parse_jakim.py"
# Методика JAKIM: Фаджр 18°, Иша 18°, шафиитский Аср. Поправки (ихтият и разница между
# координатами города и опорной точкой зоны) подбираются по уже сохранённым официальным
# месяцам этого же города — см. calibrated_profile
BASE_PROFILE = dict(fajr_angle=18, isha_angle=18, asr_factor=1, high_lat="none", madhab="shafi")
# Сколько последних официальных месяцев города берём для подбора поправок
CALIBRATION_MONTHS = 6

HEADERS = {"User-Agent": "NamazZamanBot/1.0 (+https://github.com/Tolik1661/namaz-data)"}


def fetch_json(url):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def hhmm(ts):
    return datetime.fromtimestamp(ts, MYT).strftime("%H:%M")


def parse_city(city, year=None, month=None):
    """Месяц по зоне JAKIM. Без year/month — текущий месяц (так отдаёт API)."""
    url = f"https://api.waktusolat.app/v2/solat/{city['zone']}"
    if year and month:
        url += f"?year={year}&month={month}"
    data = fetch_json(url)
    got_year, got_month = int(data["year"]), int(data["month_number"])
    if year and month and (got_year, got_month) != (year, month):
        raise ValueError(f"{city['slug']}: запрошен {year}-{month:02d}, пришёл {got_year}-{got_month:02d}")
    year, month = got_year, got_month
    if data.get("zone") != city["zone"]:
        raise ValueError(f"{city['slug']}: ответ для другой зоны {data.get('zone')!r}")

    days = []
    for p in data["prayers"]:
        days.append({
            "date": f"{year:04d}-{month:02d}-{int(p['day']):02d}",
            "fajr": hhmm(p["fajr"]), "sunrise": hhmm(p["syuruk"]),
            "dhuhr": hhmm(p["dhuhr"]), "asr": hhmm(p["asr"]),
            "maghrib": hhmm(p["maghrib"]), "isha": hhmm(p["isha"]),
        })

    if len(days) < 28:
        raise ValueError(f"{city['slug']}: мало дней: {len(days)}")
    nums = [int(d["date"][-2:]) for d in days]
    if nums != list(range(1, len(days) + 1)):
        raise ValueError(f"{city['slug']}: дни не по порядку")

    def minutes(t):
        h, m = t.split(":")
        return int(h) * 60 + int(m)

    for d in days:
        seq = [minutes(d[k]) for k in ("fajr", "sunrise", "dhuhr", "asr", "maghrib", "isha")]
        if seq != sorted(seq):
            raise ValueError(f"{city['slug']}: немонотонные времена {d}")

    return {
        "city": city["name"], "slug": city["slug"], "country": city["country"],
        "lat": city["lat"], "lon": city["lon"], "timezone": city["timezone"],
        "madhab": city["madhab"],
        "source": SOURCE,
        "source_url": url,
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "year": year, "month": month, "days": days,
    }


def _minutes(t):
    h, m = t.split(":")
    return int(h) * 60 + int(m)


def official_months(city):
    """Сохранённые официальные месяцы города (не резервный расчёт), старые → новые."""
    out = []
    for f in sorted((ROOT / "timetables" / city["slug"]).glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("source") == SOURCE and data.get("days"):
            out.append(data)
    return out[-CALIBRATION_MONTHS:]


def calibrated_profile(city):
    """Профиль JAKIM с поправками под конкретный город.

    Поправка по каждому намазу — максимальное расхождение «официальное − расчёт» за
    последние официальные месяцы, для восхода — минимальное. Так резервный расчёт
    не даёт намаз раньше официального времени и восход позже него (сторона ихтията):
    ошибка — 0…2 мин в сторону осторожности. Без истории — None (не гадаем)."""
    base = Profile("JAKIM", **BASE_PROFILE)
    diffs = {k: [] for k in KEYS}
    for month in official_months(city):
        calc = month_schedule(base, month["year"], month["month"], city["lat"], city["lon"], city["timezone"])
        by_date = {d["date"]: d for d in calc}
        for day in month["days"]:
            c = by_date.get(day["date"])
            if c:
                for k in KEYS:
                    diffs[k].append(_minutes(day[k]) - _minutes(c[k]))
    if len(diffs["fajr"]) < 28:
        return None
    adjust = {k: (min(v) if k == "sunrise" else max(v)) for k, v in diffs.items()}
    return Profile("JAKIM", adjust=adjust, **BASE_PROFILE)


def calc_month(city, year, month):
    """Резервный месяц по методике JAKIM, в том же формате, что и официальный."""
    profile = calibrated_profile(city)
    if profile is None:
        raise ValueError(f"{city['slug']}: нет официальной истории для резервного расчёта")
    days = month_schedule(profile, year, month, city["lat"], city["lon"], city["timezone"])
    for d in days:
        validate_day(city["slug"], d)
    return {
        "city": city["name"], "slug": city["slug"], "country": city["country"],
        "lat": city["lat"], "lon": city["lon"], "timezone": city["timezone"],
        "madhab": city["madhab"], "source": CALC_SOURCE, "source_url": CALC_URL,
        "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "year": year, "month": month, "days": days,
    }


def collect(index, failures):
    # Текущий и следующий месяц: иначе в конце месяца запас данных падает до нуля
    now = datetime.now(MYT)
    months = [(now.year, now.month), (now.year + (now.month == 12), now.month % 12 + 1)]
    for city in CITIES:
        data = None
        for i, (year, month) in enumerate(months):
            try:
                got = parse_city(city, year, month)
                status = "OK"
            except Exception as e:                                # noqa: BLE001
                # API JAKIM выкладывает новый год не по всем зонам сразу (декабрь 2026:
                # SGR01 и SBH07 на 2027-01 отвечали 404 весь месяц). Не оставляем город без
                # данных: дописываем месяц резервным расчётом, официальный месяц заменит его,
                # как только API его отдаст. Следующий месяц — только предупреждение,
                # текущий без официальных данных — ошибка (алерт)
                level = "WARN" if i else "ERROR"
                print(f"[{level}] {city['slug']} {year}-{month:02d}: {e}", file=sys.stderr)
                if i == 0:
                    failures.append(f"{city['slug']}:{year}-{month:02d}")
                stored = next((m for m in official_months(city)
                               if (m["year"], m["month"]) == (year, month)), None)
                if stored:
                    # сохранённый официальный месяц расчётом не затираем
                    print(f"[KEEP] {city['slug']} {year}-{month:02d} — сохранённый официальный месяц")
                    data = data or {**city, "city": city["name"], **stored}
                    continue
                try:
                    got = calc_month(city, year, month)
                    status = "CALC"
                except Exception as ce:                           # noqa: BLE001
                    print(f"[ERROR] {city['slug']} {year}-{month:02d}: резервный расчёт: {ce}", file=sys.stderr)
                    if i:
                        failures.append(f"{city['slug']}:{year}-{month:02d}")
                    continue
            out_dir = ROOT / "timetables" / got["slug"]
            out_dir.mkdir(parents=True, exist_ok=True)
            # не переписываем ради одного поля updated
            write_json_if_changed(out_dir / f"{got['year']:04d}-{got['month']:02d}.json", got)
            print(f"[{status}] {got['slug']} {got['year']}-{got['month']:02d} — {len(got['days'])} дней")
            data = data or got
        if not data:
            continue
        index.append({
            "slug": data["slug"], "name": data["city"], "country": data["country"],
            "lat": data["lat"], "lon": data["lon"], "timezone": data["timezone"],
            "madhab": data["madhab"], "source": SOURCE,
        })


if __name__ == "__main__":
    idx, fails = [], []
    collect(idx, fails)
    print(f"городов: {len(idx)}, ошибок: {len(fails)}")
    sys.exit(1 if fails else 0)
