# 🧰 lakekit

> *The toolbox every pond is dug with. Bring your own ducks (domain); lakekit brings the water.*

The generic DuckLake core package: what it contains and how to depend on it.

**Read this when** you add a data domain, build the package, or use it from another project.

The generic DuckLake core shared by every data domain (catalog) of the lake: `Domain`, `Lake` / `attach`,
commit-conflict handling (`transaction`, `retry_conflicts`), typed loads (`typed_batch`), silver contracts,
views, docs, the guarded gold build, the domain registry (`lakekit.domains` entry points), the read-only
`reader` and the `testing` kit. Domain content (tables, views, rules, gold SQL) lives in the domain packages
(`stock_lake/` for markets, `web_lake/` for web).

Dependencies: `duckdb>=2.0.1,<3` and `pyarrow>=17,<24` only.

## In this repo

`lakekit` is a uv workspace member of the root `stock-lake` project (root `pyproject.toml`:
`[tool.uv.workspace] members = ["lakekit"]`, `lakekit = { workspace = true }`), so `uv sync` installs it
editable alongside the root project. The modules sit directly in `lakekit/` (no `src/` or nested package);
the wheel maps this directory onto the `lakekit` package.

```bash
uv build --package lakekit          # dist/lakekit-0.1.0-py3-none-any.whl with lakekit/*.py only
```

## From another project

A separate uv project (for example `backtest/`, which has its own `pyproject.toml` and `uv.lock` and is excluded
from this workspace) can depend on it by path, without joining the workspace:

```toml
[project]
dependencies = ["lakekit"]

[tool.uv.sources]
lakekit = { path = "../lakekit", editable = true }
```

or pin a git revision: `lakekit = { git = "https://github.com/<owner>/stock-lake", subdirectory = "lakekit", rev = "<sha>" }`.
