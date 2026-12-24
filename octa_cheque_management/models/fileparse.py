# -*- coding: utf-8 -*-
"""قراءة ملفات الاستيراد (CSV / XLSX / نص ملصوق) وتحليل المبالغ والتواريخ بأرقام عربية وإنجليزية.

مشترك بين استيراد محضر الاستلام واستيراد نتائج البنك. لا يكتب شيئًا في قاعدة البيانات.
"""
import csv
import io
import re
from datetime import date, datetime

from odoo import _
from odoo.exceptions import UserError

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_ROWS = 2000

ARABIC_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬', '01234567890123456789.,')


def norm_header(text):
    return re.sub(r'[\s_\-/().:؛،]+', '', str(text or '')).lower()


def to_text(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def parse_amount(value):
    if isinstance(value, (int, float)):
        return float(value)
    txt = str(value or '').translate(ARABIC_DIGITS).replace(' ', '').replace(' ', '')
    if not txt:
        return None
    if txt.count(',') and txt.count('.'):
        txt = txt.replace(',', '')
    elif txt.count(',') == 1 and len(txt.split(',')[1]) != 3:
        txt = txt.replace(',', '.')
    else:
        txt = txt.replace(',', '')
    try:
        return float(txt)
    except ValueError:
        return None


def parse_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    txt = str(value or '').translate(ARABIC_DIGITS).strip()
    if not txt:
        return None
    txt = txt.split(' ')[0].split('T')[0]
    for sep in ('-', '/', '.'):
        parts = txt.split(sep)
        if len(parts) == 3 and all(p.isdigit() for p in parts):
            a, b, c = (int(p) for p in parts)
            try:
                if len(parts[0]) == 4:
                    return date(a, b, c)
                if len(parts[2]) == 4:
                    return date(c, b, a)            # يوم/شهر/سنة (الأرقام المصرية)
                if len(parts[2]) == 2:
                    return date(2000 + c, b, a)
            except ValueError:
                return None
    return None


def csv_rows(text):
    first = next((ln for ln in text.splitlines() if ln.strip()), '')
    delimiter = max((',', ';', '\t'), key=lambda d: first.count(d))
    if first.count(delimiter) == 0:
        delimiter = ','
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    return [row for row in reader if any((c or '').strip() for c in row)]


def xlsx_rows(data, max_rows=MAX_ROWS):
    try:
        import openpyxl
    except ImportError:                                  # pragma: no cover
        raise UserError(_('The library that reads XLSX is not available on the server; use CSV.'))
    try:
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:
        raise UserError(_('The XLSX file could not be read; make sure it is not corrupted or password protected.'))
    ws = wb.worksheets[0]
    rows = []
    for i, row in enumerate(ws.iter_rows(values_only=True)):
        if i > max_rows + 1:
            break
        if any(c not in (None, '') for c in row):
            rows.append(list(row))
    wb.close()
    return rows


def decode_text(data):
    for enc in ('utf-8-sig', 'cp1256'):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    raise UserError(_('The encoding of the file could not be read; save it as UTF-8.'))


def read_file_rows(data, filename=''):
    """يرجع قائمة الصفوف من ملف CSV أو XLSX (بعد فحص الحجم)."""
    if len(data) > MAX_FILE_BYTES:
        raise UserError(_('The file is larger than the allowed limit (%s MB).', MAX_FILE_BYTES // (1024 * 1024)))
    name = (filename or '').lower()
    if name.endswith('.xlsx') or data[:2] == b'PK':
        return xlsx_rows(data)
    if name.endswith('.xls'):
        raise UserError(_('The old xls format is not supported; save the file as xlsx or csv.'))
    return csv_rows(decode_text(data))
