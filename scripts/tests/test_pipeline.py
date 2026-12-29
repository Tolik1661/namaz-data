#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Юнит-тесты конвейера данных: строгий формат времени, аудит по дням, запись файлов
только при изменении, очистка индекса в build_all, ранние алерты о таблицах
следующего года. Без сети; файлы пишутся только во временные каталоги.

Запуск: python3 -m unittest discover -s scripts/tests
"""

import contextlib
import io
import json
import pathlib
import sys
import tempfile
import unittest
from datetime import date
from unittest import mock

SCRIPTS = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "compat"))

import audit_timetables                              # noqa: E402
import build_all                                     # noqa: E402
import check_schema                                  # noqa: E402
import dumkbr                                        # noqa: E402
import official_feeds                                # noqa: E402
import parse_diyanet                                 # noqa: E402
import parse_jakim                                   # noqa: E402
from calc_engine import Profile, month_schedule      # noqa: E402
from local_authorities import validate_day, write_json_if_changed  # noqa: E402

GOOD_DAY = {"date": "2026-10-10", "fajr": "04:43", "sunrise": "06:13", "dhuhr": "12:03",
            "asr": "15:06", "maghrib": "17:34", "isha": "19:14"}


class StrictTimeFormat(unittest.TestCase):
    BAD = ["25:00", "24:00", "12:75", "99:99", "٠٤:٣٠", "04:30\n", "4:3", "", "04.30", " 04:30"]

    def test_validate_day_accepts_two_digit_24h(self):
        validate_day("t", GOOD_DAY)
        validate_day("t", {**GOOD_DAY, "fajr": "00:00", "isha": "23:59"})

    def test_validate_day_rejects_bad_times(self):
        for bad in self.BAD + ["4:30", None]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                validate_day("t", {**GOOD_DAY, "isha": bad})

    def test_file_level_regex_allows_one_digit_hour_only(self):
        # umma.ru и islamdag.ru хранят «2:11» — это допустимо и в приложении
        for ok in ("2:11", "02:11", "0:00", "23:59"):
            self.assertTrue(check_schema.TIME.fullmatch(ok), ok)
            self.assertTrue(audit_timetables.TIME.fullmatch(ok), ok)
        for bad in self.BAD:
            with self.subTest(bad=bad):
                self.assertIsNone(check_schema.TIME.fullmatch(bad))
                self.assertIsNone(audit_timetables.TIME.fullmatch(bad))
                with self.assertRaises(ValueError):
                    audit_timetables.to_min(bad)


class WriteIfChanged(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self.tmp.name) / "ru" / "x" / "2026-10.json"
        self.data = {"city": "X", "slug": "ru/x", "lat": 43.4846, "lon": 43.6071, "source": "s",
                     "updated": "2026-09-01T00:00:00Z", "year": 2026, "month": 10, "days": [GOOD_DAY]}

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_updated_changed_is_not_rewritten(self):
        self.assertTrue(write_json_if_changed(self.path, self.data))
        before = self.path.read_text(encoding="utf-8")
        self.assertFalse(write_json_if_changed(self.path, {**self.data, "updated": "2026-09-23T00:00:00Z"}))
        self.assertEqual(self.path.read_text(encoding="utf-8"), before)

    def test_changed_days_or_metadata_are_written(self):
        write_json_if_changed(self.path, self.data)
        self.assertTrue(write_json_if_changed(self.path, {**self.data, "days": [{**GOOD_DAY, "isha": "19:15"}]}))
        self.assertTrue(write_json_if_changed(self.path, {**self.data, "lat": 43.5}))
        self.assertTrue(write_json_if_changed(self.path, {**self.data, "source": "другой"}))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["source"], "другой")

    def test_broken_file_is_rewritten(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{битый", encoding="utf-8")
        self.assertTrue(write_json_if_changed(self.path, self.data))
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["days"], [GOOD_DAY])


def index_entry(slug="ru/x", **over):
    e = {"slug": slug, "name": "X", "country": "RU", "lat": 43.48, "lon": 43.6, "timezone": "Europe/Moscow",
         "madhab": "hanafi", "source": "src (подпись)"}
    e.update(over)
    return e


class BuildAllIndex(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.today = date(2026, 10, 10)

    def tearDown(self):
        self.tmp.cleanup()

    def put_month(self, slug, day):
        f = self.root / "timetables" / slug / f"{day:%Y-%m}.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"slug": slug, "days": [{**GOOD_DAY, "date": day.isoformat()}]}), encoding="utf-8")

    def test_entry_problem(self):
        self.assertIsNone(build_all.entry_problem(index_entry()))
        self.assertIsNone(build_all.entry_problem(index_entry(lat=43)))           # int — тоже число
        e = index_entry()
        del e["timezone"]
        broken = [e, index_entry(lat="43.48"), index_entry(lon=True), index_entry(madhab="maliki"),
                  index_entry(timezone="Mars/Olympus"), index_entry(source=""), index_entry(lat=95.0),
                  index_entry(lat=float("nan")), "не объект", index_entry(name=None)]
        for b in broken:
            with self.subTest(entry=b):
                self.assertIsNotNone(build_all.entry_problem(b))

    def test_sanitize_drops_cities_without_today_and_broken(self):
        for slug in ("ru/a", "ru/b", "ru/dup"):
            self.put_month(slug, self.today)
        self.put_month("ru/stale", date(2026, 9, 30))       # данные только за прошлый месяц
        index = [index_entry("ru/a"), index_entry("ru/stale"), index_entry("ru/b", lat="x"),
                 index_entry("ru/dup"), index_entry("ru/dup", name="Дубль"), index_entry("ru/nofiles")]
        failures = []
        with contextlib.redirect_stderr(io.StringIO()):
            clean = build_all.sanitize_index(index, failures, self.today, self.root)
        self.assertEqual([e["slug"] for e in clean], ["ru/a", "ru/dup"])
        self.assertEqual(clean[1]["name"], "X")                   # остаётся первая запись slug
        self.assertEqual(sorted(failures), ["ru/b", "ru/dup", "ru/nofiles", "ru/stale"])

    def test_has_day(self):
        self.put_month("ru/a", self.today)
        self.assertTrue(build_all.has_day("ru/a", self.today, self.root))
        self.assertFalse(build_all.has_day("ru/a", date(2026, 10, 11), self.root))
        self.assertFalse(build_all.has_day("ru/none", self.today, self.root))


class AuditPerDay(unittest.TestCase):
    """Аудит на синтетическом городе: времена из calc_engine близки к астрономии,
    затем портим отдельные дни."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        self.slug = "kw/test"
        profile = Profile("test", fajr_angle=18, isha_angle=17.5)
        self.days = month_schedule(profile, 2026, 10, 29.3759, 47.9774, "Asia/Kuwait")
        (self.root / "index.json").write_text(json.dumps({"updated": "x", "cities": [
            {"slug": self.slug, "name": "T", "country": "KW", "lat": 29.3759, "lon": 47.9774,
             "timezone": "Asia/Kuwait", "madhab": "shafi", "source": "Test (расчёт)"}]}), encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def run_audit(self):
        f = self.root / "timetables" / self.slug / "2026-10.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"slug": self.slug, "days": self.days}), encoding="utf-8")
        with mock.patch.object(audit_timetables, "ROOT", self.root):
            _, _, _, issues = audit_timetables.audit(date(2026, 10, 5))
        return [i for i in issues if "запас вперёд" not in i[3]]

    @staticmethod
    def shift(t, minutes):
        h, m = map(int, t.split(":"))
        v = h * 60 + m + minutes
        return f"{v // 60:02d}:{v % 60:02d}"

    def test_clean_month_has_no_issues(self):
        self.assertEqual(self.run_audit(), [])

    def test_single_day_maghrib_shift_is_error(self):
        self.days[10]["maghrib"] = self.shift(self.days[10]["maghrib"], 59)
        self.days[10]["isha"] = self.shift(self.days[10]["isha"], 59)          # порядок времён цел
        issues = self.run_audit()
        errors = [i for i in issues if i[0] == "ERROR"]
        self.assertEqual(len(errors), 1)
        self.assertIn("2026-10-11: maghrib", errors[0][3])

    def test_bad_format_is_error(self):
        self.days[3]["dhuhr"] = "11:75"
        errors = [i for i in self.run_audit() if i[0] == "ERROR"]
        self.assertTrue(any("2026-10-04: битый формат" in e[3] for e in errors))

    def test_fajr_hour_typo_is_warning_only(self):
        self.days[20]["fajr"] = self.shift(self.days[20]["fajr"], -60)
        issues = self.run_audit()
        self.assertEqual([i for i in issues if i[0] == "ERROR"], [])
        warns = [i for i in issues if i[0] == "WARN"]
        self.assertEqual(len(warns), 1)
        self.assertIn("2026-10-21: fajr", warns[0][3])

    def test_neighbor_angles_skip_ramadan(self):
        angles = {f"2027-02-{d:02d}": (18.0, 17.0) for d in range(1, 15)}
        for d in range(8, 15):                          # Иша +30 мин в Рамадан: у Мекки ≈ +6,5°
            angles[f"2027-02-{d:02d}"] = (18.0, 24.0)
        self.assertTrue(audit_timetables.neighbor_angle_issues(angles))
        skip = audit_timetables.ramadan_dates()
        self.assertIn("2027-02-06", skip)                                     # запас ±2 дня
        self.assertEqual(audit_timetables.neighbor_angle_issues(angles, skip), [])


class NextYearAlerts(unittest.TestCase):
    def run_dumkbr(self, today, years):
        table = {f"{y}-01-01": ["06:00", "07:30", "12:10", "14:40", "16:40", "18:20"] for y in years}
        known = {y: {k: v for k, v in table.items() if k.startswith(str(y))} for y in years}
        failures, index = [], []
        with mock.patch.object(dumkbr, "tables", return_value=known), \
                mock.patch.object(dumkbr, "write_horizon", return_value=[]), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            dumkbr.collect(index, failures, today)
        return failures

    def test_dumkbr_alert_from_december_15(self):
        self.assertEqual(self.run_dumkbr(date(2026, 12, 10), [2026]), [])
        self.assertEqual(self.run_dumkbr(date(2026, 12, 15), [2026]), ["ru/nalchik"])
        self.assertEqual(self.run_dumkbr(date(2026, 12, 20), [2026, 2027]), [])
        self.assertEqual(self.run_dumkbr(date(2027, 1, 1), [2026]), ["ru/nalchik"])   # без дубля

    def test_rt_next_year_missing(self):
        dec = {"2026-12-31": {}}
        self.assertFalse(official_feeds.rt_next_year_missing(dec, date(2026, 12, 14)))
        self.assertTrue(official_feeds.rt_next_year_missing(dec, date(2026, 12, 15)))
        self.assertFalse(official_feeds.rt_next_year_missing({**dec, "2027-01-01": {}}, date(2026, 12, 20)))
        self.assertTrue(official_feeds.rt_next_year_missing({}, date(2026, 12, 20)))

    def test_fetch_online_skips_broken_link(self):
        page = b"https://cloud.mail.ru/public/aaa/1 https://cloud.mail.ru/public/bbb/2"
        good = b'"name":"2027kbr.pdf" weblink_get {"url": "https://srv"}'

        def fake_http(url, **kw):
            if url == "https://kbrdum.ru/":
                return page
            if url.endswith("aaa/1"):
                raise OSError("404")                                          # старая ссылка мертва
            return good if "cloud.mail.ru" in url else b"%PDF"
        with mock.patch.object(dumkbr, "http", side_effect=fake_http), \
                mock.patch.object(dumkbr, "parse_pdf", return_value=(2027, {"2027-01-01": []})), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(dumkbr.fetch_online(), {2027: {"2027-01-01": []}})
        self.assertIn("aaa/1", err.getvalue())


class DumkbrGlyphPdf(unittest.TestCase):
    """График на 2027 год вышел со шрифтом без имён букв: вместо текста номера глифов"""

    @staticmethod
    def pages(year, table):
        """Страницы в том виде, в каком их отдаёт pypdf: пятница жирным — другим набором глифов"""
        plain = dict(zip("0123456789:", ("68", "74", "65", "73", "75", "81", "69", "72", "76", "71", "70")))
        bold = dict(zip("0123456789:", ("38", "59", "37", "62", "63", "85", "60", "39", "64", "61", "24")))
        names = [("66", "67"), ("77", "78"), ("79", "80"), ("77", "82"), ("8", "23"), ("66", "83"), ("84", "82")]
        out = []
        for month in range(1, 13):
            lines = ["/33 /9 /10 /34/12 /17\u25a1 " + " ".join("/" + bold[c] for c in str(year)) + " \u25a1/40 /26"]
            for ds in sorted(d for d in table if d[5:7] == f"{month:02d}"):
                day = date.fromisoformat(ds)
                font = bold if day.weekday() == 4 else plain
                cells = [str(day.day)] + table[ds]
                coded = [" ".join("/" + font[c] for c in cell) for cell in cells]
                coded.insert(1, " ".join("/" + g for g in names[day.weekday()]))
                lines.append("\u25a1 ".join(coded) + "\u25a1")
            out.append("\n".join(lines))
        return out

    def setUp(self):
        self.table = json.loads((SCRIPTS / "data" / "dumkbr" / "2027.json").read_text(encoding="utf-8"))

    def parse(self, pages):
        with contextlib.redirect_stderr(io.StringIO()):
            return dumkbr.parse_glyph_pages(pages)

    def test_table_restored_from_glyph_numbers(self):
        self.assertEqual(self.parse(self.pages(2027, self.table)), (2027, self.table))

    def test_swapped_pages_rejected(self):
        # Январь и октябрь 2027 начинаются с пятницы и оба по 31 дню — ловит только проверка соседних дней
        pages = self.pages(2027, self.table)
        pages[0], pages[9] = pages[9], pages[0]
        with self.assertRaises(ValueError):
            self.parse(pages)

    def test_wrong_weekday_and_lost_row_rejected(self):
        with self.assertRaises(ValueError):
            self.parse([p.replace("/37 /38 /37 /39", "/37 /38 /37 /64") for p in self.pages(2027, self.table)])
        pages = self.pages(2027, self.table)
        pages[4] = "\n".join(pages[4].split("\n")[:-1])
        with self.assertRaises(ValueError):
            self.parse(pages)

    def test_file_name_changes_every_year(self):
        for name in ("2026kbr.pdf", "01График намазов на 2027 год по КБР.pdf"):
            html = f'"name":"{name}" weblink_get {{"url": "https://srv"}}'.encode()

            def fake_http(url, **kw):
                return b"https://cloud.mail.ru/public/aaa/1" if url == "https://kbrdum.ru/" else html
            with self.subTest(name=name), mock.patch.object(dumkbr, "http", side_effect=fake_http), \
                    mock.patch.object(dumkbr, "parse_pdf", return_value=(2027, self.table)):
                self.assertEqual(list(dumkbr.fetch_online()), [2027])


class JakimFallback(unittest.TestCase):
    """API JAKIM не отдал следующий месяц (зоны SGR01/SBH07, декабрь 2026): месяц
    дописывается резервным расчётом, прогон не красный; без текущего месяца — алерт."""

    CITY = parse_jakim.CITIES[1]   # Шах-Алам

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)
        out = self.root / "timetables" / self.CITY["slug"]
        out.mkdir(parents=True)
        # «Официальная» история: расчёт базовой методикой со сдвигом +2 мин, восход −1
        base = Profile("t", adjust={"fajr": 2, "sunrise": -1, "dhuhr": 2, "asr": 2, "maghrib": 2, "isha": 2},
                       **parse_jakim.BASE_PROFILE)
        for y, m in [(2026, 11), (2026, 12)]:
            days = month_schedule(base, y, m, self.CITY["lat"], self.CITY["lon"], self.CITY["timezone"])
            (out / f"{y}-{m:02d}.json").write_text(json.dumps(
                {"source": parse_jakim.SOURCE, "year": y, "month": m, "days": days}), encoding="utf-8")
        self.addCleanup(self.tmp.cleanup)

    def run_collect(self, fail_months):
        def fake(city, year, month):
            if city is self.CITY and (year, month) in fail_months:
                raise OSError("HTTP Error 404: Not Found")
            return {**parse_jakim.calc_month(city, year, month), "source": parse_jakim.SOURCE}
        idx, fails = [], []
        now = parse_jakim.datetime(2026, 12, 29, tzinfo=parse_jakim.MYT)
        with mock.patch.object(parse_jakim, "ROOT", self.root), \
                mock.patch.object(parse_jakim, "CITIES", [self.CITY]), \
                mock.patch.object(parse_jakim, "parse_city", side_effect=fake), \
                mock.patch.object(parse_jakim, "datetime", wraps=parse_jakim.datetime) as dt, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            dt.now.return_value = now
            parse_jakim.collect(idx, fails)
        return idx, fails

    def test_calibrated_profile_never_earlier_than_official(self):
        with mock.patch.object(parse_jakim, "ROOT", self.root):
            prof = parse_jakim.calibrated_profile(self.CITY)
        self.assertEqual(prof.adjust, {"fajr": 2, "sunrise": -1, "dhuhr": 2, "asr": 2, "maghrib": 2, "isha": 2})

    def test_next_month_missing_is_calculated_not_failure(self):
        idx, fails = self.run_collect({(2027, 1)})
        jan = json.loads((self.root / "timetables" / self.CITY["slug"] / "2027-01.json").read_text())
        self.assertEqual(jan["source"], parse_jakim.CALC_SOURCE)
        self.assertEqual(len(jan["days"]), 31)
        for d in jan["days"]:
            validate_day("t", d)
        self.assertNotIn("my/shah-alam:2027-01", fails)
        self.assertEqual([c["source"] for c in idx], [parse_jakim.SOURCE])

    def test_current_month_missing_is_failure_but_official_kept(self):
        idx, fails = self.run_collect({(2026, 12), (2027, 1)})
        self.assertIn("my/shah-alam:2026-12", fails)
        self.assertNotIn("my/shah-alam:2027-01", fails)
        dec = json.loads((self.root / "timetables" / self.CITY["slug"] / "2026-12.json").read_text())
        self.assertEqual(dec["source"], parse_jakim.SOURCE)
        self.assertEqual(len(idx), 1)

    def test_no_history_no_guess(self):
        with mock.patch.object(parse_jakim, "ROOT", self.root / "empty"):
            self.assertIsNone(parse_jakim.calibrated_profile(self.CITY))


class DiyanetDistrictHorizon(unittest.TestCase):
    """Районы Турции: хранятся текущий месяц и два следующих — от сегодня, а не от начала страницы"""

    CITY = {"ilce": 9175, "slug": "tr/9175", "name": "Emirdağ", "country": "TR",
            "lat": 39.0142, "lon": 31.335, "timezone": "Europe/Istanbul", "madhab": "shafi"}

    @staticmethod
    def year_days(year):
        """Годовая таблица, как на странице Диянета: все дни с 1 января по 31 декабря"""
        out, cur = {}, date(year, 1, 1)
        while cur.year == year:
            out[cur.isoformat()] = dict(GOOD_DAY, date=cur.isoformat())
            cur = date.fromordinal(cur.toordinal() + 1)
        return out

    def merge(self, days, today):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(parse_diyanet, "ROOT", pathlib.Path(tmp)):
            parse_diyanet.merge_months(self.CITY, days, months_horizon=3, today=today)
            folder = pathlib.Path(tmp) / "timetables" / "tr" / "9175"
            return {f.stem: len(json.loads(f.read_text(encoding="utf-8"))["days"])
                    for f in sorted(folder.glob("*.json"))}

    def test_horizon_months_crosses_year(self):
        self.assertEqual(parse_diyanet.horizon_months(date(2026, 11, 19), 3), ["2026-11", "2026-12", "2027-01"])
        self.assertEqual(parse_diyanet.horizon_months(date(2026, 12, 31), 3), ["2026-12", "2027-01", "2027-02"])
        self.assertEqual(parse_diyanet.horizon_months(date(2027, 1, 1), 3), ["2027-01", "2027-02", "2027-03"])

    def test_yearly_table_from_january_keeps_current_months(self):
        # Страница от 2026-11-19: год целиком с января. Раньше в файлы попадали январь–март
        self.assertEqual(self.merge(self.year_days(2026), date(2026, 11, 19)), {"2026-11": 30, "2026-12": 31})

    def test_next_year_table_keeps_january(self):
        days = {k: v for k, v in self.year_days(2026).items() if "2026-11-01" <= k <= "2026-12-01"}
        days.update(self.year_days(2027))
        self.assertEqual(self.merge(days, date(2026, 11, 1)), {"2026-11": 30, "2026-12": 1, "2027-01": 31})

    def test_page_without_current_months_is_failure(self):
        with self.assertRaises(ValueError):
            self.merge(self.year_days(2026), date(2027, 1, 3))

    def test_curated_cities_keep_all_months(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(parse_diyanet, "ROOT", pathlib.Path(tmp)):
            written = parse_diyanet.merge_months(self.CITY, self.year_days(2026))
        self.assertEqual(len(written), 12)


if __name__ == "__main__":
    unittest.main()
