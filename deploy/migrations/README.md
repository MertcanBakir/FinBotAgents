# Analysis backend database migrations

These SQL files are versioned copies of analysis migrations maintained in the
FinBot application repository. They document backend schema dependencies and
must remain synchronized with the canonical migration history.

## Prerequisites

This is a FinBot integration, not a standalone empty-database installer.
The migrations expect:

- Supabase PostgreSQL with its `auth` and `storage` schemas, Auth roles and
  Storage tables already provisioned.
- FinBot's `public.instruments` catalog, including `id`, `symbol`, `market`,
  `asset_type` and `is_active` columns. The backend queries active `NASDAQ100`
  stock instruments. Prepare the real FinBot catalog and its RLS configuration
  first; these files do not create or populate it.
- A database administrator able to create the private schema and role, grant
  privileges, define RLS policies, and configure the private report bucket.

The current backend requires schema revision 2, including the multi-user binding
changes. The three files below are the baseline; the schema-v2 transition is a
separate, destructive procedure described in [the transition guide](../transitions/README.md).

## Baseline and schema revision

1. `20261019000000_analysis_backend.sql`: private backend schema, service role,
   connections, jobs, memory, rate limits and report bucket permissions.
2. `20261022000000_personal_analysis_auth.sql`: personal authentication contract
   for jobs without an API-key connection.
3. `20261024000000_dynamic_chatgpt_model_catalog.sql`: private runtime model
   catalog shared between worker and API.

The deployment runner verifies baseline history and checksums; it does not
replay the baseline SQL. Consolidated histories have additional ledger and
schema-revision requirements. See [database delivery](../personal/MIGRATIONS.md)
for the exact rules and reconcile any mismatch before deployment. A new database
requires a separately reviewed setup that meets the platform prerequisites and
produces the expected canonical history and current schema revision.

The worker populates personal ChatGPT model metadata after startup; the API
cannot advertise those models until discovery has succeeded.

No account UUID, database password, API key or ChatGPT session belongs in these
SQL files. Set the owner's UUID and credentials privately in runtime settings.
See [personal deployment](../../docs/personal-backend.md) for configuration.

## Verification

Verify all `analysis_backend` tables have RLS enabled and that `anon` and
`authenticated` have no schema/table access or backend-role membership. The
dedicated backend role must remain NOLOGIN, non-superuser and non-BYPASSRLS.
The `analysis-reports` bucket must remain private.

The canonical FinBot integration cases can be run with a full FinBot checkout:

```sh
FINBOT_ROOT=/absolute/path/to/FinBot python -m pytest -q -m integration tests/deployment/test_hosted_backend_postgres.py
```

It creates an ephemeral local database and uses the canonical FinBot migration
chain. The bundled SQL and synthetic platform fixture support the separate migration
acceptance tests documented in [CI](../personal/CI.md).
