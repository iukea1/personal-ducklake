"""Rows -> Arrow tables with exactly a table's declared column types (typed_batch), so DuckDB never infers a type."""
import math
from datetime import date, datetime, timezone

import pyarrow as pa

from lakekit.schema import ddl_columns

def _float(v):
    f = float(v)  # int, float, Decimal, numpy numbers, numeric strings
    return None if math.isnan(f) or math.isinf(f) else f


def _int(v):
    if isinstance(v, bool):
        raise TypeError('bool is not an integer')
    if isinstance(v, int):
        return v
    f = float(v)  # '200.0' -> 200; 200.5 is an error, not a silent truncation
    if math.isnan(f):
        return None
    if not f.is_integer():
        raise ValueError('not a whole number')
    return int(f)


def _date(v):
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if hasattr(v, 'to_pydatetime'):  # pandas Timestamp
        return v.to_pydatetime().date()
    return date.fromisoformat(str(v)[:10])


def _timestamp(v):
    if hasattr(v, 'to_pydatetime'):
        v = v.to_pydatetime()
    if isinstance(v, str):
        v = datetime.fromisoformat(v.replace('Z', '+00:00'))
    if isinstance(v, date) and not isinstance(v, datetime):
        v = datetime(v.year, v.month, v.day)
    if not isinstance(v, datetime):
        raise TypeError(f'{type(v).__name__} is not a timestamp')
    return v.replace(tzinfo=timezone.utc) if v.tzinfo is None else v.astimezone(timezone.utc)


def _bool(v):
    if isinstance(v, bool):
        return v
    text = str(v).strip().lower()
    if text in ('true', '1', 'yes', 't'):
        return True
    if text in ('false', '0', 'no', 'f'):
        return False
    raise ValueError('not a boolean')


# Declared SQL type -> (Python normaliser, Arrow type). Empty strings become NULL for non-text types.
TYPED = {
    'VARCHAR': (lambda v: v if isinstance(v, str) else str(v), pa.string()),
    'DOUBLE': (_float, pa.float64()),
    'BIGINT': (_int, pa.int64()),
    'INTEGER': (_int, pa.int32()),
    'DATE': (_date, pa.date32()),
    'TIMESTAMPTZ': (_timestamp, pa.timestamp('us', tz='UTC')),
    'BOOLEAN': (_bool, pa.bool_()),
}


_NUMBER_TEXT = r'^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$'  # plain decimals: float() and Arrow parse them alike
_NONE = type(None)


def _fast_column(sql_type, arrow_type, col):
    """Build one column in C, or return None when only the per-value path is sure to give the same result.

    The exact Python types of the column decide (bool is not int, a pandas Timestamp is not a datetime).
    Anything unusual, and every value Arrow rejects, falls back to the per-value path, which then
    produces the canonical value or error."""
    import pyarrow.compute as pc
    kinds = set(map(type, col)) - {_NONE}
    if not kinds or (sql_type == 'VARCHAR' and kinds == {str}):
        return pa.array(col, type=arrow_type)
    if kinds == {str}:  # numeric or date text, e.g. SEC TSV fields
        text = pa.array(col, type=pa.string())
        text = pc.if_else(pc.equal(text, ''), pa.scalar(None, pa.string()), text)  # '' -> NULL
        if sql_type == 'DATE':  # date.fromisoformat(str(v)[:10])
            text = pc.utf8_slice_codeunits(text, 0, 10)
            if pc.any(pc.less(text, '0001')).as_py():  # year 0: Arrow takes it, fromisoformat does not
                return None
            # Arrow's cast takes only YYYY-MM-DD with a real month and day; fromisoformat's other forms
            # (20260102, 2026-W01-1) raise here and go to the per-value path.
            return text.cast(pa.date32())
        if sql_type not in ('DOUBLE', 'BIGINT', 'INTEGER'):
            return None
        if not pc.all(pc.match_substring_regex(text, _NUMBER_TEXT)).as_py():
            return None
        num = text.cast(pa.float64())  # the per-value path also goes through float(), for ints too
    elif sql_type in ('BIGINT', 'INTEGER') and kinds == {int}:
        return pa.array(col, type=arrow_type)  # out of range raises -> per-value path's error
    elif sql_type in ('DOUBLE', 'BIGINT', 'INTEGER') and kinds <= {int, float}:
        num = pa.array(col, type=pa.float64())  # ints beyond 2**53 raise -> per-value path
    elif (sql_type, kinds) in (('DATE', {date}), ('TIMESTAMPTZ', {datetime}), ('BOOLEAN', {bool})):
        return pa.array(col, type=arrow_type)  # naive datetimes are taken as UTC, like _timestamp
    else:
        return None
    if sql_type == 'DOUBLE':  # NaN and inf -> NULL
        return pc.if_else(pc.is_finite(num), num, pa.scalar(None, pa.float64()))
    num = pc.if_else(pc.is_nan(num), pa.scalar(None, pa.float64()), num)  # NaN -> NULL
    return num.cast(arrow_type)  # safe cast: fractions, inf and overflow raise -> per-value path


def typed_batch(table, rows, tables):
    """Rows -> Arrow table with exactly the column types tables[table] declares. Bad values fail loudly.

    Each column is first built in C (_fast_column); the per-value path below runs only for columns the
    fast path declines or fails on, and defines the semantics both must match."""
    types = ddl_columns(tables[table][1])
    try:  # columns of a list of rows; anything else (ragged rows, an iterator) takes the per-value path
        cols = list(zip(*rows)) if isinstance(rows, (list, tuple)) and rows and min(map(len, rows)) >= len(types) else None
    except TypeError:
        cols = None
    if cols is None and not rows:
        cols = [()] * len(types)
    arrays, names = [], []
    for i, (name, sql_type) in enumerate(types):
        convert, arrow_type = TYPED[sql_type]
        if cols is not None:
            try:
                fast = _fast_column(sql_type, arrow_type, cols[i])
            except Exception:  # noqa: BLE001 - any refusal means: use the per-value path
                fast = None
            if fast is not None:
                arrays.append(fast)
                names.append(name)
                continue
        values = []
        for r in rows:
            v = r[i]
            if v is None or (sql_type != 'VARCHAR' and isinstance(v, str) and not v.strip()):
                values.append(None)
                continue
            try:
                values.append(convert(v))
            except (TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f'{table}.{name}: cannot store {v!r} as {sql_type} ({exc})') from None
        try:
            arrays.append(pa.array(values, type=arrow_type))
        except (pa.ArrowInvalid, OverflowError) as exc:
            raise ValueError(f'{table}.{name}: value out of range for {sql_type} ({exc})') from None
        names.append(name)
    return pa.Table.from_arrays(arrays, names=names)
