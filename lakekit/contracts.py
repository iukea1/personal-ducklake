"""Silver-view generator: data rules over a domain's bronze tables, and the views generated from them.

For every bronze table (a main-schema table the domain does not derive), Silver.views() generates a view
<alias>.silver.<table> that applies `normalize` (deterministic fixes, {table: {column: SQL expression}}) and leaves
out the rows that break a `reject` Rule, plus <alias>.silver.quarantine, which lists exactly those left-out rows with
the rule they break. Nothing is stored or deleted: the views are always current, and the bronze rows stay.

  reject   the row is excluded from silver and listed in silver.quarantine
  flag     the row stays in silver; a domain's checks report it

A rule's `where` selects the BAD rows of alias `t` (the normalized row), using columns of `t`, constants,
current_date and now(). A rule that needs other rows (a run length, a window) reads a column added by the table's
Context: `subset` picks the few bronze rows that need it, `sql` returns exactly those rows with the extra `columns`
(window functions partitioned by a key column, so a filter on that key still reaches the scan), and every other row
gets NULL there. The silver view leaves the extra columns out; silver.quarantine's row_json keeps them. The domain's content (tables, rules, normalizers) stays in the domain's package; this module
only renders SQL from it. freshness_check() renders one per-table staleness check.
"""
from collections import namedtuple

from lakekit.schema import ddl_columns

Rule = namedtuple('Rule', 'table name action where')
# subset: SQL predicate over alias t (bronze); sql: SELECT of the subset rows, every bronze column plus `columns`
# ({name: SQL type}), '{src}' standing for the schema-qualified bronze table. Not combinable with normalize.
Context = namedtuple('Context', 'subset sql columns')

DEFAULT_NORMALIZED_NOTE = ' normalized'
DEFAULT_QUARANTINE_DOC = ('Bronze rows that break a reject rule, and so are left out of their silver view: one row per '
                          '(row, broken rule). Always current (a view over bronze, nothing is deleted); filter on '
                          'table_name.')


def _summary(doc):
    doc = ' '.join((doc or '').split())
    end = doc.find('. ')
    return doc[:end + 1] if 0 < end < 300 else doc[:300]


class Silver:
    """The silver views of one domain. Every argument is read when a method runs (pass the live registries)."""

    def __init__(self, tables, rules=(), normalize=None, derived=(), alias='lake', docs=None,
                 normalized_note=DEFAULT_NORMALIZED_NOTE, quarantine_doc=DEFAULT_QUARANTINE_DOC, rules_ref='its rules',
                 context=None):
        self.tables, self.all_rules, self.normalize = tables, rules, normalize or {}
        self.context = context or {}
        self.derived, self.alias, self.docs = derived, alias, docs
        self.normalized_note, self.quarantine_doc, self.rules_ref = normalized_note, quarantine_doc, rules_ref

    def rules(self, table, action='reject'):
        return [r for r in self.all_rules if r.table == table and r.action == action]

    def columns(self, table):
        return [name for name, _ in ddl_columns(self.tables[table][1])]

    def bronze_tables(self):
        """Tables that get a silver view: every main-schema table that no derive step fills."""
        return [t for t in self.tables if '.' not in t and t not in self.derived]

    @staticmethod
    def qualified_main(table):
        """Schema-qualified name: 'prices' -> 'main.prices'. Inside a view in <alias>.silver, <alias>.prices would
        mean <alias>.silver.prices, so generated SQL always names the schema."""
        return table if '.' in table else f'main.{table}'

    def source_sql(self, table):
        """FROM item (alias t) of the table's rows as silver sees them: bronze with normalize applied in place.
        A table with a schema (silver.x) is read as is."""
        norm, ctx = self.normalize.get(table), self.context.get(table)
        src = f'{self.alias}.{self.qualified_main(table)}'
        if ctx:  # rows outside the subset straight from bronze (filters push down), the subset with its context columns
            if norm:
                raise ValueError(f'{table}: a Context table cannot also have normalize')
            nulls = ', '.join(f'NULL::{typ} AS {col}' for col, typ in ctx.columns.items())
            return (f'(SELECT *, {nulls} FROM {src} AS t WHERE NOT coalesce(({ctx.subset}), false)\n'
                    f'UNION ALL BY NAME\n{ctx.sql.format(src=src)}) AS t')
        if not norm:
            return f'{src} AS t'
        repl = ', '.join(f'{expr} AS {col}' for col, expr in norm.items())
        return f'(SELECT * REPLACE ({repl}) FROM {src}) AS t'

    def any_broken(self, table):
        """SQL predicate over alias t: the row breaks at least one reject rule (NULL counts as not broken)."""
        preds = ' OR '.join(f'({r.where})' for r in self.rules(table))
        return f'coalesce({preds}, false)' if preds else 'false'

    def broken_rules(self, table):
        """SQL list expression over alias t: the names of the reject rules the row breaks (empty when clean)."""
        cases = ', '.join(f"CASE WHEN coalesce(({r.where}), false) THEN '{r.name}' END" for r in self.rules(table))
        return f'list_filter([{cases}], lambda x: x IS NOT NULL)'

    def row_key(self, table):
        """SQL over alias t: the natural key values joined with '|'."""
        return "concat_ws('|', " + ', '.join(f't.{k}::VARCHAR' for k in self.tables[table][0].split(',')) + ')'

    def silver_sql(self, table):
        """SELECT of the silver rows of a bronze table: normalized, reject-rule rows left out."""
        ctx = self.context.get(table)
        star = f"* EXCLUDE ({', '.join(ctx.columns)})" if ctx else '*'
        if not self.rules(table):
            return f'SELECT {star} FROM {self.source_sql(table)}'
        return f'SELECT {star} FROM {self.source_sql(table)}\nWHERE NOT {self.any_broken(table)}'

    def quarantine_sql(self):
        """UNION ALL, one bronze scan per table with reject rules: (table_name, rule, row_key, row_json) per broken
        rule."""
        arms = [f"""SELECT '{t}' AS table_name, unnest({self.broken_rules(t)}) AS rule, {self.row_key(t)} AS row_key,
  to_json(t)::VARCHAR AS row_json
FROM {self.source_sql(t)} WHERE {self.any_broken(t)}""" for t in self.bronze_tables() if self.rules(t)]
        return '\nUNION ALL\n'.join(arms) or ('SELECT NULL::VARCHAR AS table_name, NULL::VARCHAR AS rule, '
                                              'NULL::VARCHAR AS row_key, NULL::VARCHAR AS row_json WHERE false')

    def views(self):
        """View specs for <alias>.silver: one view per bronze table, then silver.quarantine (dict order)."""
        table_docs, column_docs = self.docs() if callable(self.docs) else (self.docs or ({}, {}))
        a, out = self.alias, {}
        for t in self.bronze_tables():
            names = [r.name for r in self.rules(t)]
            norm = list(self.normalize.get(t, {}))
            doc = (f'Silver: {a}.{t} (bronze, as received)'
                   + (f" with {', '.join(norm)}{self.normalized_note}" if norm else ', unchanged')
                   + (f"; rows breaking {', '.join(names)} removed (see silver.quarantine)." if names
                      else '; no rows removed.')
                   + f' Same columns as {a}.{t}; its comment has the caveats. {_summary(table_docs.get(t))}')
            docs = column_docs.get(t, {})
            out[f'silver.{t}'] = {'doc': doc, 'columns': {c: docs.get(c, f'See {a}.{t}.{c}.') for c in self.columns(t)},
                                  'sql': self.silver_sql(t)}
        out['silver.quarantine'] = {
            'doc': self.quarantine_doc,
            'columns': {
                'table_name': f'Bronze table ({a}.<table_name>) the row is in.',
                'rule': f'Name of the reject rule the row breaks ({self.rules_ref}).',
                'row_key': "The row's natural key values joined with '|'.",
                'row_json': 'The whole row (normalized as in silver) as JSON.',
            },
            'sql': self.quarantine_sql(),
        }
        return out


# Newest value of a column from the catalog's per-file max (DuckLake file column stats), not a scan. Small inserts
# kept inlined in the catalog are not counted.
_FILE_MAX = """(SELECT max(s.max_value::{type}) FROM __ducklake_metadata_ALIAS.ducklake_file_column_stats s
        JOIN __ducklake_metadata_ALIAS.ducklake_data_file f USING (data_file_id, table_id)
        JOIN __ducklake_metadata_ALIAS.ducklake_table t ON t.table_id = s.table_id AND t.end_snapshot IS NULL
        JOIN __ducklake_metadata_ALIAS.ducklake_column c
          ON c.table_id = s.table_id AND c.column_id = s.column_id AND c.end_snapshot IS NULL
        WHERE f.end_snapshot IS NULL AND t.table_name = '{table}' AND c.column_name = '{column}')"""


def file_max_template(alias='lake'):
    """_FILE_MAX for one catalog: a str.format template with {type}, {table}, {column}."""
    return _FILE_MAX.replace('ALIAS', alias)


def freshness_check(table, column, basis, max_lag, *, alias='lake', newest=None, from_catalog=False,
                    last_final=None, sessions=None):
    """(name, 'error', SQL) for one freshness entry. The SQL returns one row (newest value, last final session,
    sessions behind / age) when the table is stale, or empty; an empty table is stale.

    basis 'days': max(column) more than max_lag days before now(). basis 'sessions': more than max_lag sessions of
    `sessions` (SQL of a relation with trade_date; default <alias>.sessions) after max(column) are at or before
    `last_final` (SQL of a scalar subquery). newest: SQL of the newest value instead of max(column); from_catalog:
    take it from the catalog's file stats."""
    is_time = column.endswith('_at')  # *_at columns are TIMESTAMPTZ load times, the others DATEs
    newest = newest or (
        file_max_template(alias).format(type='TIMESTAMPTZ' if is_time else 'DATE', table=table, column=column)
        if from_catalog else f'(SELECT max({column}) FROM {alias}.{table})')
    if basis == 'days':
        return (f'{table}: stale (max({column}) over {max_lag} days old)', 'error',
                f"""SELECT newest, date_trunc('second', now() - newest) AS age FROM (SELECT {newest} AS newest)
        WHERE newest IS NULL OR newest < now() - INTERVAL {max_lag} DAY""")
    if basis != 'sessions' or last_final is None:
        raise ValueError(f"{table}: basis must be 'days', or 'sessions' with last_final")
    sessions = sessions or f'{alias}.sessions'
    day = "(newest AT TIME ZONE 'America/New_York')::DATE" if is_time else 'newest'
    what = f'the ET date of max({column})' if is_time else f'max({column})'
    return (f'{table}: stale ({max_lag + 1}+ final sessions after {what})', 'error',
            f"""SELECT newest, last_final, behind FROM (SELECT newest, last_final,
          (SELECT count(*) FROM {sessions} s WHERE s.trade_date > coalesce({day}, DATE '1900-01-01')
             AND s.trade_date <= last_final) AS behind
        FROM (SELECT {newest} AS newest, {last_final} AS last_final)) WHERE behind > {max_lag}""")
