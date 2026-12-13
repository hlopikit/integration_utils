"""Проверки пятидневного календаря 2027 года по опубликованным нормам.

Источник: https://www.consultant.ru/law/ref/calendar/proizvodstvennye/2027/
Запуск из корня проекта: python -B -m unittest integration_utils.iu_datetime.tests
"""
from calendar import monthrange
from datetime import date, timedelta
from unittest import TestCase

from integration_utils.iu_datetime.functions import is_workday


class Calendar2027Tests(TestCase):
    def test_all_dates_against_holiday_periods(self):
        # Интервалы отдыха из производственного календаря, независимо от словаря исключений.
        holiday_periods = ((1, 1, 10), (2, 21, 23), (3, 6, 8), (5, 1, 3), (5, 8, 10), (6, 12, 14), (11, 4, 7), (12, 31, 31))
        holidays = {date(2027, month, day) for month, start, end in holiday_periods for day in range(start, end + 1)}
        for offset in range(365):
            day = date(2027, 1, 1) + timedelta(days=offset)
            expected = day == date(2027, 2, 20) or (day.weekday() < 5 and day not in holidays)
            with self.subTest(day=day):
                self.assertEqual(is_workday(day), expected)

    def test_monthly_and_annual_totals(self):
        expected = (15, 19, 22, 22, 19, 21, 22, 22, 22, 21, 20, 22)
        actual = tuple(sum(is_workday(date(2027, month, day)) for day in range(1, monthrange(2027, month)[1] + 1)) for month in range(1, 13))
        self.assertEqual(actual, expected)
        self.assertEqual(sum(actual), 247)
        self.assertEqual(365 - sum(actual), 118)

    def test_year_boundary(self):
        self.assertFalse(is_workday(date(2026, 12, 31)))
        for day in range(1, 11):
            with self.subTest(day=day):
                self.assertFalse(is_workday(date(2027, 1, day)))
        self.assertTrue(is_workday(date(2027, 1, 11)))
        self.assertTrue(is_workday(date(2027, 12, 30)))
        self.assertFalse(is_workday(date(2027, 12, 31)))

    def test_shortened_days_remain_workdays(self):
        # Булев календарь определяет рабочий день; продолжительность смены здесь не хранится.
        for month, day in ((2, 20), (4, 30), (6, 11), (11, 3)):
            with self.subTest(month=month, day=day):
                self.assertTrue(is_workday(date(2027, month, day)))
