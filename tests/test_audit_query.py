"""审计查询走索引 + 分页（decisions/0084，AC-13）。"""

from __future__ import annotations

from seven_deck import audit, db


def test_audit_query_plan_uses_index():
    audit.record("a", {}, {})
    with db.read_conn() as con:
        plan = " ".join(
            str(r["detail"])
            for r in con.execute(
                "EXPLAIN QUERY PLAN SELECT * FROM audit ORDER BY ts DESC, id DESC LIMIT 20"
            )
        )
    assert "idx_audit_ts_id" in plan
    assert "TEMP B-TREE" not in plan


def test_audit_pagination_has_no_duplicates_or_gaps():
    for i in range(10):
        audit.record("t", {"i": i}, {})
    first = audit.page(4)
    second = audit.page(4, int(first[-1]["id"]))
    third = audit.page(4, int(second[-1]["id"]))
    all_ids = [int(r["id"]) for r in first + second + third]
    assert len(all_ids) == 10
    assert len(set(all_ids)) == 10
    assert all_ids == sorted(all_ids, reverse=True)
    # tail 仍是旧→新，字段形状兼容
    rows = audit.tail(3)
    assert [r["params"]["i"] for r in rows] == [7, 8, 9]
