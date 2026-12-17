def test_every_tally_and_bank_record_is_mapped_or_classified(completed_pipeline):
    connection, _, _ = completed_pipeline
    for table in ("tally_vouchers", "bank_lines"):
        statuses = {
            row["party_status"]: row["count"]
            for row in connection.execute(
                f"""
                SELECT party_status, COUNT(*) AS count
                FROM {table}
                GROUP BY party_status
                """
            )
        }
        assert statuses.get("unresolved", 0) == 0
        assert statuses.get("mapped", 0) + statuses.get("non_party", 0) > 0

    assert connection.execute(
        """
        SELECT COUNT(*) FROM tally_vouchers
        WHERE party_status = 'mapped' AND party_id IS NULL
        """
    ).fetchone()[0] == 0
