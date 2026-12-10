"""TC-4.10-* submit_to_mock_psa（spec §4.10）"""

from __future__ import annotations


class FakePSA:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.created = []

    def create(self, payload):
        if self.fail:
            raise RuntimeError("psa down")
        self.created.append(payload)
        return type("T", (), {"id": "PSA-2001"})()


def test_success_maps_p0_and_defaults(draft_from_fields):
    from intake.pipeline import submit_to_mock_psa

    draft = draft_from_fields()
    psa = FakePSA()
    customer_n = []
    staff_n = []
    result = submit_to_mock_psa(
        draft,
        mock_psa=psa,
        notify_customer_created=lambda d: customer_n.append("created"),
        notify_staff_created=lambda d: staff_n.append("staff"),
        notify_staff_pending=lambda d: None,
    )
    assert result["ok"] is True
    assert result["ticket"].id == "PSA-2001"
    assert draft.status == "submitted"
    assert draft.psa_ticket_id == "PSA-2001"
    payload = psa.created[0]
    assert payload["board"] == "Service Desk"
    assert payload["status"] == "New"
    assert payload["summary"] == draft.fields["summary"].value
    assert payload["category"] == draft.fields["category"].value
    assert customer_n == ["created"]
    assert staff_n == ["staff"]


def test_failure_pending_records_error_notifies_staff_keeps_fields(draft_from_fields):
    from intake.pipeline import submit_to_mock_psa

    draft = draft_from_fields()
    original_summary = draft.fields["summary"].value
    pending = []
    result = submit_to_mock_psa(
        draft,
        mock_psa=FakePSA(fail=True),
        notify_customer_created=lambda d: (_ for _ in ()).throw(AssertionError("no created")),
        notify_staff_created=lambda d: (_ for _ in ()).throw(AssertionError("no staff created")),
        notify_staff_pending=lambda d: pending.append(d),
    )
    assert result["ok"] is False
    assert draft.route == "pending_review"
    assert draft.psa_error
    assert pending
    assert draft.fields["summary"].value == original_summary


def test_created_notification_only_after_success(draft_from_fields):
    """The created notification is sent only after a successful write."""
    from intake.pipeline import submit_to_mock_psa

    created = []
    submit_to_mock_psa(
        draft_from_fields(),
        mock_psa=FakePSA(),
        notify_customer_created=lambda d: created.append(1),
        notify_staff_created=lambda d: None,
    )
    assert created == [1]
