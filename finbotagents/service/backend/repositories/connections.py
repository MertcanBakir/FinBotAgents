"""Owner-scoped provider connection persistence."""

from finbotagents.service.errors import AnalysisServiceError


def add_connection(self, user_id, connection_id, provider, ciphertext, *, name=""):
    with self.transaction() as conn:
        conn.execute("SELECT pg_advisory_xact_lock(710191)")
        count = conn.execute(
            "SELECT count(*) AS n FROM analysis_backend.connections WHERE user_id=%s AND status='active'",
            (user_id,),
        ).fetchone()["n"]
        if count >= 10:
            raise AnalysisServiceError("CONNECTION_LIMIT")
        conn.execute(
            """INSERT INTO analysis_backend.connections
            (id,user_id,provider,secret_ciphertext,status,verified_at,name)
            VALUES(%s,%s,%s,%s,'active',clock_timestamp(),%s)""",
            (connection_id, user_id, provider, ciphertext, name),
        )


def connections(self, user_id):
    with self.transaction() as conn:
        return conn.execute(
            """SELECT id,provider,name,status,created_at,verified_at
            FROM analysis_backend.connections WHERE user_id=%s AND status='active'
            ORDER BY created_at DESC,id DESC""",
            (user_id,),
        ).fetchall()


def connection(self, user_id, connection_id):
    with self.transaction() as conn:
        row = conn.execute(
            "SELECT * FROM analysis_backend.connections WHERE user_id=%s AND id=%s AND status='active'",
            (user_id, connection_id),
        ).fetchone()
    if not row:
        raise AnalysisServiceError("CONNECTION_NOT_FOUND")
    return row


def revoke_connection(self, user_id, connection_id):
    with self.transaction() as conn:
        conn.execute(
            "UPDATE analysis_backend.connections SET status='revoked',secret_ciphertext=NULL WHERE user_id=%s AND id=%s",
            (user_id, connection_id),
        )


def mark_verified(self, user_id, connection_id):
    with self.transaction() as conn:
        conn.execute(
            "UPDATE analysis_backend.connections SET verified_at=clock_timestamp() WHERE user_id=%s AND id=%s AND status='active'",
            (user_id, connection_id),
        )

