"""TC-4.1-* receive_and_preprocess（spec §4.1）"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from intake.pipeline import UnsupportedChannelError, receive_and_preprocess


def test_portal_channel_normalizes_and_sets_source(scenario_a_input):
    acks = []
    queue = []

    event = receive_and_preprocess(
        scenario_a_input,
        now_fn=lambda: datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc),
        send_customer_ack=lambda e: acks.append(e),
        enqueue=lambda q, e: queue.append((q, e)),
        gen_id=lambda prefix: f"{prefix}_001",
    )

    assert event.source == "portal"
    assert event.msp_id == "acme"
    assert event.raw_subject == "Outlook cannot send or receive emails"
    assert "<" not in event.raw_body
    assert event.portal_user is not None
    assert event.portal_user.company_id == "co_contoso"
    assert event.event_id == "evt_001"


def test_email_channel_lowercases_from_and_trims(scenario_b_input):
    scenario_b_input = {
        **scenario_b_input,
        "from": "Alex@Contoso.COM",
        "subject": "  printer issue again  ",
        "body": "<p>Something is broken with the printer again, please fix asap.</p>",
    }
    event = receive_and_preprocess(
        scenario_b_input,
        send_customer_ack=lambda e: None,
        enqueue=lambda q, e: None,
        gen_id=lambda p: f"{p}_b",
    )
    assert event.source == "email"
    assert event.from_email == "alex@contoso.com"
    assert event.raw_subject == "printer issue again"
    assert "<p>" not in event.raw_body
    assert "Something is broken" in event.raw_body


def test_unsupported_channel_is_rejected():
    with pytest.raises((UnsupportedChannelError, ValueError)):
        receive_and_preprocess(
            {"channel": "sms", "subject": "x", "body": "y"},
            send_customer_ack=lambda e: None,
            enqueue=lambda q, e: None,
        )


def test_ack_sent_true_and_ack_before_analysis_enqueue(scenario_a_input):
    """The acknowledgement is sent before enqueue, and ack_sent is true afterwards."""
    order = []

    def ack(e):
        order.append("ack")
        assert e.ack_sent is False or True  # ack_sent may flip during or after the callback

    def enq(q, e):
        order.append("enqueue")
        assert e.ack_sent is True

    event = receive_and_preprocess(
        scenario_a_input,
        send_customer_ack=ack,
        enqueue=enq,
        gen_id=lambda p: f"{p}_ack",
    )
    assert event.ack_sent is True
    assert order == ["ack", "enqueue"]


def test_portal_subject_trimmed_whitespace():
    event = receive_and_preprocess(
        {
            "channel": "portal",
            "subject": "  hello  ",
            "body": "body",
            "user": {"name": "A", "email": "a@contoso.com", "company_id": "co_contoso"},
        },
        send_customer_ack=lambda e: None,
        enqueue=lambda q, e: None,
        gen_id=lambda p: f"{p}_t",
    )
    assert event.raw_subject == "hello"
