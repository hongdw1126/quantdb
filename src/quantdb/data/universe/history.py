"""두 시각 및 릴리스 상한에서 유효한 상장 종목을 조회한다."""

from quantdb.core import SecurityIdentity, utc


def active_at(conn, effective_at, recorded_as_of, cutoff=None):
    rows = conn.execute(
        """
        WITH observed AS (
            SELECT DISTINCT ON (listing_id) listing_id, active
            FROM listing_event WHERE effective_at <= %s AND recorded_at <= %s
              AND event_id <= coalesce(%s, event_id)
            ORDER BY listing_id, effective_at DESC, recorded_at DESC
        )
        SELECT s.entity_id, s.security_id, l.listing_id, s.asset_class, s.currency, l.exchange
        FROM observed o JOIN listing l USING (listing_id) JOIN security s USING (security_id)
        WHERE o.active ORDER BY l.listing_id
    """,
        (utc(effective_at), utc(recorded_as_of), cutoff),
    ).fetchall()
    return [SecurityIdentity(**row) for row in rows]
