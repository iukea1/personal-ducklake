"""lakekit: the generic DuckLake core shared by every data domain (catalog) of the lake.

    Domain                    one catalog: alias, tables, views, docs, env prefix (lakekit.domain)
    Lake(root, read_only, domain)   that catalog in a DuckDB connection, attached as domain.alias (lakekit.lake)
    attach(domains, roots, read_only)   one connection with several domains attached, for joins across catalogs
    transaction, retry_conflicts      commit-conflict handling (lakekit.txn)
    typed_batch(table, rows, tables)  rows -> Arrow with the declared types (lakekit.typed)
    lakekit.contracts         silver-view generator (Rule, Context, Silver, freshness_check)
    lakekit.views             view_comment / view_requires / release_hash
    lakekit.docs              load_docs(docs_dir): table and column comments from markdown
    lakekit.gold_build        the guarded gold replace, build_all, run_chunks

Domain content (tables, views, rules, docs, gold SQL) lives in the domain's package (stock_lake/ for markets).
"""
from lakekit.domain import Domain
from lakekit.lake import Lake, attach
from lakekit.schema import RELEASES, RELEASES_TABLE, create_table_sql, ddl_columns, qualified, split_name, sql_str
from lakekit.txn import retry_conflicts, transaction
from lakekit.typed import TYPED, typed_batch

__all__ = ['Domain', 'Lake', 'attach', 'RELEASES', 'RELEASES_TABLE', 'create_table_sql', 'ddl_columns', 'qualified',
           'split_name', 'sql_str', 'retry_conflicts', 'transaction', 'TYPED', 'typed_batch']
