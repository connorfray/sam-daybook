import hashlib
import os
import stat
import zipfile
from datetime import date, datetime

import pytest

from daybook import xlsx_read
from tests import builders


def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def test_read_copy_leaves_original_untouched_and_no_copies(tmp_path):
    src = builders.make_tracker(tmp_path / "src" / "tracker.xlsx", builders.default_tracker_rows(date(2026, 11, 3)))
    before = (_sha(src), os.stat(src).st_mtime_ns)
    tmp_dir = tmp_path / "tmp"

    def reader(wb):
        rows = xlsx_read.sheet_rows(wb["Renewals"])
        hi = xlsx_read.find_header_row(rows, ["Renewal Status", "Title", "End Date"])
        return hi, xlsx_read.header_index(rows[hi]), rows[hi + 1:]

    hi, idx, data = xlsx_read.read_workbook_copy(src, tmp_dir, reader)
    assert hi == 0
    assert idx["title"] == 3 and idx["non-renewal notice by"] == 10
    assert len(data) == 6
    assert (_sha(src), os.stat(src).st_mtime_ns) == before
    assert list(tmp_dir.iterdir()) == []


def test_header_row_found_below_a_title_row(tmp_path):
    src = builders.make_tracker(tmp_path / "t.xlsx", [], header_row=3)
    hi = xlsx_read.read_workbook_copy(
        src, tmp_path / "tmp",
        lambda wb: xlsx_read.find_header_row(xlsx_read.sheet_rows(wb["Renewals"]), ["Title", "End Date"]))
    assert hi == 2


def test_missing_workbook_raises(tmp_path):
    try:
        xlsx_read.read_workbook_copy(tmp_path / "nope.xlsx", tmp_path / "tmp", lambda wb: None)
    except xlsx_read.WorkbookUnavailable:
        pass
    else:
        raise AssertionError("expected WorkbookUnavailable")


def test_cell_date():
    assert xlsx_read.cell_date(datetime(2026, 11, 16)) == ("2026-11-16", None)
    assert xlsx_read.cell_date(date(2026, 11, 16)) == ("2026-11-16", None)
    assert xlsx_read.cell_date("11/16/2026") == ("2026-11-16", None)
    assert xlsx_read.cell_date("11/16/26") == ("2026-11-16", None)
    assert xlsx_read.cell_date("2026-11-16") == ("2026-11-16", None)
    assert xlsx_read.cell_date("Nov 16, 2026") == ("2026-11-16", None)
    assert xlsx_read.cell_date("TBD") == (None, "TBD")
    assert xlsx_read.cell_date(None) == (None, None)
    assert xlsx_read.cell_date("2/30/2026") == (None, "2/30/2026")


def test_cell_date_text_with_a_time_part_or_other_plain_forms():
    assert xlsx_read.cell_date("2026-11-20 00:00:00") == ("2026-11-20", None)
    assert xlsx_read.cell_date("2026-11-20T14:30:00") == ("2026-11-20", None)
    assert xlsx_read.cell_date("2026-11-20 14:30:00.250") == ("2026-11-20", None)
    assert xlsx_read.cell_date("11/20/2026 0:00") == ("2026-11-20", None)
    assert xlsx_read.cell_date("11/20/2026 2:30 PM") == ("2026-11-20", None)
    assert xlsx_read.cell_date("2026/11/20") == ("2026-11-20", None)
    assert xlsx_read.cell_date("20-Nov-2026") == ("2026-11-20", None)
    assert xlsx_read.cell_date("20 Nov 2026") == ("2026-11-20", None)
    assert xlsx_read.cell_date("11-20-2026") == ("2026-11-20", None)
    # anything that is not a plain date (or a date and a time) stays text
    for text in ("2026-11-20 or later", "11/20/2026 or sooner", "2026-11-20 25:00", "31-Nov-2026", "Q2 2026"):
        assert xlsx_read.cell_date(text) == (None, text)


def test_copy_is_deleted_when_openpyxl_cannot_load_it(tmp_path):
    good = builders.make_tracker(tmp_path / "src" / "good.xlsx", builders.default_tracker_rows(date(2026, 11, 3)))
    bad = tmp_path / "src" / "bad.xlsx"
    with zipfile.ZipFile(good) as zin, zipfile.ZipFile(bad, "w") as zout:
        for info in zin.infolist():
            zout.writestr(info, b"<workbook><broken" if info.filename == "xl/workbook.xml" else zin.read(info))
    tmp_dir = tmp_path / "tmp"
    with pytest.raises(Exception):
        xlsx_read.read_workbook_copy(bad, tmp_dir, lambda wb: wb.sheetnames)
    assert list(tmp_dir.iterdir()) == []


def test_copy_is_deleted_when_the_source_is_read_only(tmp_path):
    src = builders.make_tracker(tmp_path / "src" / "ro.xlsx", builders.default_tracker_rows(date(2026, 11, 3)))
    os.chmod(src, stat.S_IREAD)
    tmp_dir = tmp_path / "tmp"
    try:
        assert "Renewals" in xlsx_read.read_workbook_copy(src, tmp_dir, lambda wb: wb.sheetnames)
        assert os.stat(src).st_file_attributes & stat.FILE_ATTRIBUTE_READONLY      # the original is untouched
        left = list(tmp_dir.iterdir())
    finally:
        os.chmod(src, stat.S_IREAD | stat.S_IWRITE)
        for p in tmp_dir.rglob("*"):
            os.chmod(p, stat.S_IREAD | stat.S_IWRITE)
    assert left == []
