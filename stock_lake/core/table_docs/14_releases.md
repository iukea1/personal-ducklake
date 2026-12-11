# Deploy log (written by Lake.deploy, `lake deploy`)

## lake_releases
Which code release the shared lake's views and comments come from. One row per `lake deploy` that changed the
release: content_hash is lake.release_hash() of the deploying checkout (sha256 over every view's name and comment,
which carries the hash of its SQL, plus all table and column docs). Writers (workers, derive, maintenance) sync
views and comments only when their own release_hash() equals the newest row's content_hash; any other checkout,
worktree or image leaves them as deployed. A deploy of the hash already newest adds no row. Key (content_hash,
deployed_at): rolling back to an earlier release adds a new row with the old hash. Read the newest row with ORDER BY
deployed_at DESC LIMIT 1.

- content_hash: Key part. sha256 hex of the deployed view specs and table/column docs (lake.release_hash()).
- git_sha: Code identity of the deploy: env LAKE_RELEASE when set (container images), else the checkout's git HEAD,
  with '-dirty' when stock_lake/core/ had uncommitted changes, else 'unknown'.
- deployed_at: Key part. When the deploy committed (UTC).
- deployed_by: Hostname of the machine or container that ran the deploy.
