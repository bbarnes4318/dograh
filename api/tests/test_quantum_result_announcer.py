from api.services.pipecat.quantum_result_announcer import outcome_text


def test_receipt_announcement_refuses_inconsistent_completion():
    assert (
        outcome_text({"state": "completed", "completed": 1, "total": 2, "steps": []})
        is None
    )
    assert (
        outcome_text(
            {
                "state": "completed",
                "completed": 1,
                "total": 1,
                "steps": [{"status": "pending"}],
            }
        )
        is None
    )


def test_appointment_receipt_announcement():
    assert (
        outcome_text(
            {
                "state": "completed",
                "completed": 1,
                "total": 1,
                "steps": [{"status": "completed", "capability": "appointment"}],
            }
        )
        == "Your appointment booking has been recorded."
    )


def test_partial_and_uncertain_announcements():
    base = {
        "completed": 1,
        "total": 2,
        "steps": [{"status": "completed"}, {"status": "pending"}],
    }
    assert "not yet confirmed" in outcome_text({**base, "state": "partial"})
    assert "Check history" in outcome_text({**base, "state": "uncertain"})
    assert "cancelled" in outcome_text({**base, "state": "cancelled"})


def test_sensitive_operation_announcements_do_not_overstate_outcome():
    for capability, expected in [
        ("prepare", "not a submission"),
        ("deferred", "issuance-dependent"),
        ("dial", "not confirmed contact"),
        ("communication", "not confirmed delivery"),
    ]:
        result = outcome_text(
            {
                "state": "completed",
                "completed": 1,
                "total": 1,
                "steps": [{"status": "completed", "capability": capability}],
            }
        )
        assert result is not None and expected in result
