"""Status and remark history built from feedback audit changes."""

from feedback_backend.customer_store import build_status_history, remark_entries


def test_history_keeps_each_status_and_remark_newest_first():
    history = build_status_history(
        [
            {
                "at": "2026-11-01T04:00:00+00:00",
                "changes": {
                    "development_status": {"from": "Open", "to": "In Progress"},
                    "developer_remarks": {"from": "", "to": "Looking into this"},
                },
            },
            {
                "at": "2026-11-05T09:30:00+00:00",
                "changes": {
                    "developer_remarks": {"from": "Looking into this", "to": "Fixed in the next build"},
                },
            },
            {
                "at": "2026-11-12T08:15:00+00:00",
                "changes": {
                    "development_status": {"from": "In Progress", "to": "Closed"},
                },
            },
        ],
        current_status="Closed",
        current_remarks="Fixed in the next build",
        opened_at="2026-10-28T06:00:00+00:00",
        current_at="2026-11-12T08:15:00+00:00",
    )

    assert [row["status"] for row in history] == ["Closed", "In Progress", "In Progress", "Open"]
    assert history[0]["remarks"] == "Fixed in the next build"
    assert history[0]["at"] == "2026-11-12T08:15:00+00:00"
    assert history[-1] == {
        "at": "2026-10-28T06:00:00+00:00",
        "status": "Open",
        "remarks": "",
    }
    assert remark_entries(history) == [
        {"at": "2026-11-05T09:30:00+00:00", "remarks": "Fixed in the next build"},
        {"at": "2026-11-01T04:00:00+00:00", "remarks": "Looking into this"},
    ]


def test_repeated_remark_uses_the_date_it_was_written():
    history = build_status_history(
        [
            {
                "at": "2026-11-02T04:00:00+00:00",
                "changes": {"developer_remarks": {"from": "", "to": "Same note"}},
            },
            {
                "at": "2026-11-03T04:00:00+00:00",
                "changes": {"development_status": {"from": "Open", "to": "Testing"}},
            },
        ],
        current_status="Testing",
        current_remarks="Same note",
        opened_at="2026-11-01T04:00:00+00:00",
    )
    assert remark_entries(history) == [
        {"at": "2026-11-02T04:00:00+00:00", "remarks": "Same note"},
    ]


def test_owner_only_change_does_not_add_a_row():
    history = build_status_history(
        [{"at": "2026-11-04T04:00:00+00:00", "changes": {"action_by_owner": {"from": "A", "to": "B"}}}],
        current_status="Open",
        current_remarks="Noted",
        current_at="2026-11-04T05:00:00+00:00",
    )
    assert history == [{"at": "2026-11-04T05:00:00+00:00", "status": "Open", "remarks": "Noted"}]


def test_live_row_is_kept_when_no_audit_exists():
    history = build_status_history(
        [],
        current_status="Open",
        current_remarks="First note",
        opened_at="2026-11-01T04:00:00+00:00",
        current_at="2026-11-01T04:00:00+00:00",
    )
    assert history == [{"at": "2026-11-01T04:00:00+00:00", "status": "Open", "remarks": "First note"}]
    assert remark_entries(history) == [
        {"at": "2026-11-01T04:00:00+00:00", "remarks": "First note"},
    ]
