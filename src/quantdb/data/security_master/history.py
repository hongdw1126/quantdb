"""기준 시각과 기록 시각, 릴리스 상한을 적용해 공급사 코드를 해석한다."""

from quantdb.core import utc


def resolve_at(conn, provider, code, kind, effective_at, recorded_as_of, cutoff=None):
    row = conn.execute(
        """
        SELECT coalesce(entity_id, security_id, listing_id) AS target
        FROM identifier_event WHERE provider = %s AND code = %s AND kind = %s
          AND effective_at <= %s AND recorded_at <= %s AND event_id <= coalesce(%s, event_id)
        ORDER BY effective_at DESC, recorded_at DESC LIMIT 1
    """,
        (provider.upper(), code, kind, utc(effective_at), utc(recorded_as_of), cutoff),
    ).fetchone()
    return row["target"] if row else None
