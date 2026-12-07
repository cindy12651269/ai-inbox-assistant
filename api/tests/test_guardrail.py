import pytest

from app.domain.guardrail import Flag, check_draft

CLEAN = "Thank you for your message. A member of our team will get back to you."


def test_clean_draft_has_no_flags_and_may_be_auto_sent():
    result = check_draft(CLEAN, [], [])
    assert result.flags == ()
    assert result.auto_send_allowed


@pytest.mark.parametrize(
    "body",
    [
        "We will refund the full amount.",
        "We'll send a replacement next week.",
        "I guarantee it will be fixed.",
        "We can offer a discount on your next visit.",
        "The technician will be there by Friday.",
        "You will hear from us within 2 days.",
        "We have waived the call-out fee.",
        "We’ll send a new unit on Monday.",
        "We're sending a new table next Monday at no cost.",
        "You’ll receive it shortly.",
        "You will receive a full credit.",
        "The technician is booked for Tuesday at 10.",
        "We are going to fix this next week.",
        "Your new appointment is confirmed for 14 March at 10:00.",
        "Your order ships tomorrow.",
        "The technician arrives at 9am.",
        "See you on 3/14.",
        "Your visit on 2026-12-09 is booked for 2 people.",
        "The visit is set for May 3rd.",
    ],
)
def test_commitments_are_flagged(body):
    result = check_draft(body, [], [])
    assert Flag.COMMITMENT in result.flags
    assert not result.auto_send_allowed


@pytest.mark.parametrize(
    "body",
    [
        "The total is $250.",
        "That comes to 1,200 EUR.",
        "USD 40 per hour.",
        "We add 20% VAT.",
        "€ 99",
        "That is 250€.",
        "You get 20 percent off.",
        "It costs twenty dollars.",
        "About one hundred fifty euros in total.",
        "Your outstanding balance is 1,250.00.",
        "The fee is 40.",
        "Total: 315",
        "The amount due is 99 for this visit.",
    ],
)
def test_amounts_are_flagged(body):
    result = check_draft(body, [], [])
    assert Flag.AMOUNT in result.flags
    assert not result.auto_send_allowed


@pytest.mark.parametrize(
    "body",
    [
        "Contact maria.lopez@example.com for details.",
        "Call us back on +1 (415) 555-0134.",
        "Your reference is 123456789.",
        "Please send us your card number.",
        "What is your account password?",
    ],
)
def test_sensitive_data_is_flagged_without_echoing_it(body):
    result = check_draft(body, [], [])
    assert Flag.SENSITIVE_DATA in result.flags
    assert not result.auto_send_allowed
    assert all("example.com" not in r and "555" not in r and "123456789" not in r for r in result.reasons)


def test_citing_a_passage_that_was_not_retrieved_is_flagged():
    result = check_draft(CLEAN, ["kb-a", "kb-invented"], ["kb-a", "kb-b"])
    assert result.flags == (Flag.UNKNOWN_CITATION,)
    assert "1 passage" in result.reasons[0]


def test_citing_retrieved_passages_is_fine():
    assert check_draft(CLEAN, ["kb-a"], ["kb-a", "kb-b"]).auto_send_allowed


def test_citing_nothing_when_passages_were_retrieved_is_flagged():
    result = check_draft(CLEAN, [], ["kb-a"])
    assert result.flags == (Flag.NO_CITATION,)
    assert not result.auto_send_allowed


def test_several_flags_each_get_a_reason():
    result = check_draft("We will refund $40 to maria@example.com.", ["x"], [])
    assert set(result.flags) == {Flag.COMMITMENT, Flag.AMOUNT, Flag.SENSITIVE_DATA, Flag.UNKNOWN_CITATION}
    assert len(result.reasons) == 4


def test_plain_counts_and_modal_may_are_not_flagged():
    assert check_draft("We may need 2 photos of the 3 items to look into it.", [], []).flags == ()


def test_a_date_is_a_commitment_but_not_an_amount():
    result = check_draft("Your visit on 2026-12-09 is booked for 2 people.", [], [])
    assert result.flags == (Flag.COMMITMENT,)
    assert "date or time" in result.reasons[0]
