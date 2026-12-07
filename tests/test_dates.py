from datetime import date, datetime

import pytest

from daybook import dates

BASE = date(2026, 11, 3)   # Tuesday


def test_formats():
    assert dates.fmt_date("2026-11-03") == "Nov 3, 2026"
    assert dates.fmt_date_short("2026-11-16") == "Mon, Nov 16"
    assert dates.fmt_weekday_date(BASE) == "Tue, Nov 3, 2026"
    assert dates.fmt_month_day("2026-11-20") == "Nov 20"
    assert dates.fmt_time(datetime(2026, 11, 3, 15, 42)) == "3:42 PM"
    assert dates.fmt_time(datetime(2026, 11, 3, 0, 5)) == "12:05 AM"
    assert dates.fmt_time(datetime(2026, 11, 3, 12, 0)) == "12:00 PM"
    assert dates.fmt_datetime("2026-11-03T15:42:00") == "Nov 3, 2026, 3:42 PM"
    assert dates.fmt_date(None) == ""


@pytest.mark.parametrize("day,expected", [
    ("2026-11-03", "FY27 Q2"), ("2026-07-01", "FY27 Q1"), ("2026-09-30", "FY27 Q1"),
    ("2026-10-01", "FY27 Q2"), ("2027-01-15", "FY27 Q3"), ("2027-04-01", "FY27 Q4"),
    ("2027-06-30", "FY27 Q4"), ("2027-07-01", "FY28 Q1"), ("2026-06-30", "FY26 Q4"),
])
def test_fy_quarter_with_a_july_start(day, expected):
    """A fiscal year that starts in July : named for the June it ends in."""
    assert dates.fy_quarter(day, 7) == expected


@pytest.mark.parametrize("start,day,expected", [
    (1, "2026-11-03", "FY26 Q4"), (1, "2026-01-01", "FY26 Q1"), (1, "2026-12-31", "FY26 Q4"),
    (1, "2026-03-31", "FY26 Q1"), (1, "2026-04-01", "FY26 Q2"), (1, "2027-01-01", "FY27 Q1"),
    (10, "2026-10-01", "FY27 Q1"), (10, "2026-09-30", "FY26 Q4"), (10, "2026-12-31", "FY27 Q1"),
    (10, "2027-01-01", "FY27 Q2"), (10, "2027-09-30", "FY27 Q4"),
    (12, "2026-12-01", "FY27 Q1"), (12, "2026-11-30", "FY26 Q4"), (2, "2026-01-31", "FY26 Q4"),
])
def test_fy_quarter_follows_the_start_month(start, day, expected):
    """a fiscal year is named for the calendar year it ends in, and its quarters count from the start
    month. January is a new install's: the fiscal year is the calendar year."""
    assert dates.fy_quarter(day, start) == expected


@pytest.mark.parametrize("start,day,expected", [
    (7, "2026-11-03", 2027), (7, "2026-07-01", 2027), (7, "2026-06-30", 2026), (1, "2026-11-03", 2026),
    (1, "2026-01-01", 2026), (10, "2026-10-01", 2027), (10, "2026-09-30", 2026),
])
def test_fy_year_follows_the_start_month(start, day, expected):
    assert dates.fy_year(day, start) == expected


@pytest.mark.parametrize("value", [None, 0, 13, -1, "7", 7.0, True, "July"])
def test_a_start_month_that_is_not_1_to_12_reads_as_january(value):
    """The setting is checked when it is saved (app.clean_setting); a value that is not a whole number from 1 to 12
    anyway (a database edited by hand) counts as January, the default, rather than breaking every day's header."""
    assert dates.fy_start_month(value) == 1
    assert dates.fy_quarter("2026-11-03", value) == "FY26 Q4"
    assert [dates.fy_start_month(m) for m in range(1, 13)] == list(range(1, 13))


@pytest.mark.parametrize("expr,expected", [
    ("fri", date(2026, 11, 6)), ("friday", date(2026, 11, 6)), ("Fri", date(2026, 11, 6)),
    ("tue", date(2026, 11, 10)),            # strictly after base
    ("mon", date(2026, 11, 9)),
    ("tomorrow", date(2026, 11, 4)), ("tom", date(2026, 11, 4)), ("today", BASE),
    ("+3", date(2026, 11, 6)), ("+3d", date(2026, 11, 6)), ("+2w", date(2026, 11, 17)),
    ("11/16", date(2026, 11, 16)), ("1/15", date(2027, 1, 15)), ("10/30", date(2026, 10, 30)),
    ("11/16/27", date(2027, 11, 16)), ("11/16/2026", date(2026, 11, 16)),
    ("2026-11-16", date(2026, 11, 16)), ("fri.", date(2026, 11, 6)),
])
def test_parse_due(expr, expected):
    assert dates.parse_due(expr, BASE) == expected


@pytest.mark.parametrize("expr", ["", "someday", "2/30", "13/1", "2026-02-30", "fr", "1"])
def test_parse_due_rejects(expr):
    assert dates.parse_due(expr, BASE) is None


@pytest.mark.parametrize("text,expected", [
    ("oct 28", date(2026, 10, 28)), ("October 28", date(2026, 10, 28)), ("oct 28, 2026", date(2026, 10, 28)),
    ("28 oct", date(2026, 10, 28)), ("yesterday", date(2026, 11, 2)), ("today", BASE),
    ("fri", date(2026, 10, 30)), ("tue", BASE), ("last tue", date(2026, 10, 27)),
    ("next mon", date(2026, 11, 9)), ("dec 25", date(2026, 12, 25)), ("10/28", date(2026, 10, 28)),
    ("2026-10-28", date(2026, 10, 28)), ("sept 3", date(2026, 9, 3)),
])
def test_parse_human_date(text, expected):
    assert dates.parse_human_date(text, BASE) == expected


def test_clock_is_pinnable(clock):
    assert dates.today() == date(2026, 11, 3)
    clock.advance(days=1)
    assert dates.today_iso() == "2026-11-04"
    assert dates.now_iso().startswith("2026-11-04T15:42:00")


def test_week_start_and_days_between():
    assert dates.week_start(BASE) == date(2026, 11, 2)
    assert dates.days_between("2026-10-28", BASE) == 6
