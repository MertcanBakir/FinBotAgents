"""Provider model catalog persistence."""

from psycopg.types.json import Jsonb

from finbotagents.service.errors import AnalysisServiceError

MODEL_CATALOG_MAX_AGE_SECONDS = 900


def _catalog_models(conn, provider):
    row = conn.execute(
        """SELECT models FROM analysis_backend.provider_model_catalog
        WHERE provider=%s AND
              refreshed_at >= clock_timestamp()-make_interval(secs => %s)""",
        (provider, MODEL_CATALOG_MAX_AGE_SECONDS),
    ).fetchone()
    if not row or not isinstance(row["models"], list):
        return []
    return [
        item
        for item in row["models"]
        if isinstance(item, dict)
        and isinstance(item.get("id"), str)
        and item["id"]
        and isinstance(item.get("name"), str)
        and item["name"]
    ]


def provider_models(self, provider):
    """Return a fresh, non-secret runtime catalog or an empty list."""
    with self.transaction() as conn:
        return self._catalog_models(conn, provider)


def replace_provider_models(self, provider, models):
    """Atomically publish a provider catalog discovered by a trusted worker."""
    catalog = []
    seen = set()
    for name, model_id in models:
        if (
            not isinstance(name, str)
            or not name
            or not isinstance(model_id, str)
            or not model_id
            or model_id in seen
        ):
            continue
        seen.add(model_id)
        catalog.append({"name": name, "id": model_id})
    if not catalog:
        raise AnalysisServiceError("MODEL_CATALOG_EMPTY")
    with self.transaction() as conn:
        conn.execute(
            """INSERT INTO analysis_backend.provider_model_catalog
            (provider,models,refreshed_at) VALUES(%s,%s,clock_timestamp())
            ON CONFLICT(provider) DO UPDATE SET
            models=excluded.models,refreshed_at=excluded.refreshed_at""",
            (provider, Jsonb(catalog)),
        )
    return catalog

