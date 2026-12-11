"""Table and column comments for the lake, shown to AI agents by the MCP server.

TABLE_DOCS: {table: comment}. COLUMN_DOCS: {table: {column: comment}}. Names match lake.TABLES (stock_lake/domain.py asserts it).
`lake deploy` syncs them to prod as COMMENT ON TABLE / COLUMN (Lake.sync_comments, gated by the release hash), so an
edit here is live after the next deploy. Counts are approximate ('~') and as of 2026-11-08; most tables keep growing.

The text lives in table_docs/NN_<group>.md, read in file-name order by lakekit.docs.load_docs. Edit those files:

    # Group title                     (ignored)
    ## table_name                     (schema-qualified for silver: ## silver.events_alpaca)
    The table comment: one paragraph; wrapped lines are joined with one space.

    - column_name: The column comment; continuation lines are indented two spaces
      and joined with one space.
    - retrieved_at: @LOAD             (a whole value '@NAME' is the text of NAME in 00_shared.md)

Comments never contain newlines or double spaces, so wrapping a line anywhere between words changes nothing.
"""
from pathlib import Path

from lakekit.docs import load_docs, parse as _parse  # noqa: F401 - the parser is generic (lakekit.docs)

DOCS_DIR = Path(__file__).resolve().parent / 'table_docs'


def _load():
    return load_docs(DOCS_DIR)


TABLE_DOCS, COLUMN_DOCS = _load()
