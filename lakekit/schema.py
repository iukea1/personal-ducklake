"""Table-map helpers shared by every domain: a domain's tables are {name: (key columns, DDL column list)}."""


def sql_str(text):
    """SQL string literal (for COMMENT ON, which takes no parameters)."""
    return "'" + str(text).replace("'", "''") + "'"


def split_name(name):
    """'silver.events_alpaca' -> ('silver', 'events_alpaca'); 'prices' -> ('main', 'prices')."""
    schema, _, table = name.rpartition('.')
    return schema or 'main', table


def qualified(schema, table):
    """Inverse of split_name: the tables / views key for a catalog (schema, name)."""
    return table if schema == 'main' else f'{schema}.{table}'


def ddl_columns(ddl):
    """'a VARCHAR, b DECIMAL(10,2)' -> [('a', 'VARCHAR'), ('b', 'DECIMAL(10,2)')]. Splits on top-level commas only,
    so DECIMAL(p,s), STRUCT(...) and MAP(...) types stay whole."""
    out, depth, start = [], 0, 0
    for i, ch in enumerate(ddl + ','):
        if ch in '([':
            depth += 1
        elif ch in ')]':
            depth -= 1
        elif ch == ',' and depth == 0:
            name, _, sql_type = ddl[start:i].strip().partition(' ')
            out.append((name, sql_type.strip()))
            start = i + 1
    return out


def create_table_sql(tables, table, name=None, if_not_exists=False, *, alias='lake', sorted_by=None,
                     partitioned_by=None):
    """CREATE TABLE for a tables entry with its partitioned_by / sorted_by layout inline: one statement, one
    snapshot, so no insert can land before the layout is set. `name` overrides the target (e.g. 'x__typed')."""
    sorted_by, partitioned_by = sorted_by or {}, partitioned_by or {}
    sql = f"CREATE TABLE {'IF NOT EXISTS ' if if_not_exists else ''}{alias}.{name or table} ({tables[table][1]})"
    if table in partitioned_by:
        sql += f" PARTITIONED BY ({', '.join(partitioned_by[table])})"
    if table in sorted_by:  # bare names: inline SORTED BY (a ASC) is a parser error
        sql += f" SORTED BY ({', '.join(sorted_by[table])})"
    return sql


# The release log every domain needs (Lake.deploy writes it; sync_views / sync_comments compare with its newest
# row). Add it to a domain's tables as RELEASES_TABLE: RELEASES.
RELEASES_TABLE = 'lake_releases'
RELEASES = ('content_hash,deployed_at', '''content_hash VARCHAR, git_sha VARCHAR, deployed_at TIMESTAMPTZ, deployed_by VARCHAR''')
