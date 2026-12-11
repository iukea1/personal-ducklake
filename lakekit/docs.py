"""Table and column comments of a domain, read from markdown files in a docs directory.

load_docs(docs_dir) -> (table_docs, column_docs): {table: comment}, {table: {column: comment}}. The text lives in
NN_<group>.md files, read in file-name order:

    # Group title                     (ignored)
    ## table_name                     (schema-qualified outside main: ## silver.events_alpaca)
    The table comment: one paragraph; wrapped lines are joined with one space.

    - column_name: The column comment; continuation lines are indented two spaces
      and joined with one space.
    - retrieved_at: @LOAD             (a whole value '@NAME' is the text of NAME in a file's shared items)

Comments never contain newlines or double spaces, so wrapping a line anywhere between words changes nothing.
"""
from pathlib import Path


def parse(path, shared, tables, columns):
    """Add one docs file's text to the dicts (all three are filled in file order)."""
    table = current = None  # current: (dict, key) the next continuation line extends
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.rstrip()
        where = f'{path.name}:{n}'
        if not line:
            current = None
        elif line.startswith('## '):
            table, current = line[3:].strip(), None
            if table in tables or table in columns:
                raise ValueError(f'{where}: {table} is documented twice')
            columns[table] = {}
        elif line.startswith('# '):
            table = current = None
        elif line.startswith('- '):
            key, sep, text = line[2:].partition(': ')
            target = shared if table is None else columns[table]
            if not sep or key in target:
                raise ValueError(f'{where}: expected a new "- name: text" item')
            target[key] = text
            current = (target, key)
        elif line.startswith('  ') and current:
            target, key = current
            target[key] += ' ' + line.strip()
        elif table is not None and line[0] not in ' -#':
            if current and current[0] is tables:
                tables[table] += ' ' + line
            elif table in tables:
                raise ValueError(f'{where}: {table} has two table paragraphs')
            else:
                tables[table] = line
                current = (tables, table)
        elif table is not None:
            raise ValueError(f'{where}: cannot parse {line[:40]!r}')
        # text outside any table (file notes) is ignored


def load_docs(docs_dir):
    """(table_docs, column_docs) from docs_dir/[0-9][0-9]_*.md."""
    shared, tables, columns = {}, {}, {}
    for path in sorted(Path(docs_dir).glob('[0-9][0-9]_*.md')):
        parse(path, shared, tables, columns)
    for docs in columns.values():
        for column, text in docs.items():
            if text.startswith('@'):
                docs[column] = shared[text[1:]]  # KeyError: an unknown @NAME
    return tables, columns
