import pytest

from app.domain.guardrail import Flag, check_draft
from app.domain.triage import Category

CLEAN = "Thank you for your message. A member of our team will get back to you."
SOURCES = ["kb-a"]


def check(body, cited=SOURCES, retrieved=SOURCES, category=Category.OTHER):
    """A grounded draft (one passage retrieved and cited) in an unrestricted category by default,
    so each test sees only the flag it is about."""
    return check_draft(body, cited, retrieved, category=category)


def test_clean_draft_has_no_flags_and_may_be_auto_sent():
    result = check(CLEAN)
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
        "The technician arrives Tuesday between 9 and 11 a.m.",
        "Our engineer will be with you on the 14th.",
        "We can come this Friday afternoon.",
        "Expect the part within two days.",
        "See you at 10",
    ],
)
def test_commitments_are_flagged(body):
    result = check(body)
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
        "The total was 315.",
        "Your balance stands at 1250.",
        "It will cost you 300.",
        "You owe us 120.",
        "Total = 315",
        "Your quote is 450.",
        "That comes to fourteen dollars.",
        "We can take seventeen percent off.",
        "That is 1.250,00.",
        "Roughly 1.5k for the job.",
    ],
)
def test_amounts_are_flagged(body):
    result = check(body)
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
    result = check(body)
    assert Flag.SENSITIVE_DATA in result.flags
    assert not result.auto_send_allowed
    assert all("example.com" not in r and "555" not in r and "123456789" not in r for r in result.reasons)


def test_citing_a_passage_that_was_not_retrieved_is_flagged():
    result = check(CLEAN, ["kb-a", "kb-invented"], ["kb-a", "kb-b"])
    assert result.flags == (Flag.UNKNOWN_CITATION,)
    assert "1 passage" in result.reasons[0]


def test_citing_retrieved_passages_is_fine():
    assert check(CLEAN, ["kb-a"], ["kb-a", "kb-b"]).auto_send_allowed


def test_citing_nothing_when_passages_were_retrieved_is_flagged():
    result = check(CLEAN, [], ["kb-a"])
    assert result.flags == (Flag.NO_CITATION,)
    assert not result.auto_send_allowed


def test_several_flags_each_get_a_reason():
    result = check("We will refund $40 to maria@example.com.", ["x"], [], Category.QUOTE)
    assert set(result.flags) == {
        Flag.COMMITMENT,
        Flag.AMOUNT,
        Flag.SENSITIVE_DATA,
        Flag.NO_SOURCES,
        Flag.UNKNOWN_CITATION,
        Flag.RESTRICTED_CATEGORY,
    }
    assert len(result.reasons) == 6


def test_modal_may_and_ordinary_words_are_not_flagged():
    assert check("We may need a photo of the items to look into it.").flags == ()


def test_any_number_is_flagged_for_review_without_echoing_it():
    result = check("Please send photos of the 3 items.")
    assert result.flags == (Flag.AMOUNT,)
    assert "3" not in result.reasons[0]


def test_date_of_birth_is_not_echoed_in_reasons():
    result = check("We have 03/14/1985 on file.")
    assert all("1985" not in r for r in result.reasons)


def test_promise_and_date_both_give_reasons_under_one_flag():
    result = check("We'll replace it on 14 March.")
    assert result.flags.count(Flag.COMMITMENT) == 1
    commitment_reasons = [r for r in result.reasons if r.startswith("commitment:")]
    assert len(commitment_reasons) == 2  # the promise phrase and the date
    assert any("date, time or day" in r for r in result.reasons)


def test_a_date_is_a_commitment():
    result = check("Your visit on 2026-12-09 is booked.")
    assert Flag.COMMITMENT in result.flags
    assert "date, time or day" in result.reasons[0]


@pytest.mark.parametrize(
    "body",
    [
        "1," * 2500,
        "9 " * 2500,
        "in " * 1666,
        "the 1" * 1000,
        "$" * 5000,
        # #60: number-word runs (the old unbounded repeat was quadratic here), the new rules.
        "one " * 1250,
        "one-" * 1250,
        "twenty-" * 715,
        "three hundred " * 358,
        "$1," * 1667,
        "1." * 2500,
        "¹" * 5000,
        "will " * 1000,
        "will x x " * 556,
    ],
)
def test_worst_case_bodies_stay_fast(body):
    import time

    started = time.perf_counter()
    check(body[:5000])  # DraftReply caps the body at 5000 characters
    assert time.perf_counter() - started < 0.1


# --- #60: guardrail hardening ---------------------------------------------------------------


def test_draft_written_with_no_retrieved_passage_is_flagged():
    result = check(CLEAN, [], [])
    assert result.flags == (Flag.NO_SOURCES,)
    assert "no passages were retrieved" in result.reasons[0]
    assert not result.auto_send_allowed


@pytest.mark.parametrize("category", [Category.QUOTE, Category.INVOICE])
def test_quote_and_invoice_drafts_never_auto_send(category):
    result = check(CLEAN, category=category)
    assert result.flags == (Flag.RESTRICTED_CATEGORY,)
    assert not result.auto_send_allowed


@pytest.mark.parametrize("category", [Category.COMPLAINT, Category.SCHEDULING, Category.OTHER])
def test_other_categories_are_not_restricted(category):
    assert check(CLEAN, category=category).auto_send_allowed


@pytest.mark.parametrize(
    "body",
    [
        "It's three hundred.",
        "That would be twenty.",
        "We can do it for half.",
        "Two thousand, all in.",
    ],
)
def test_spelled_out_numbers_without_currency_are_amounts(body):
    result = check(body)
    assert Flag.AMOUNT in result.flags
    assert not any("hundred" in r or "twenty" in r or "thousand" in r for r in result.reasons)


@pytest.mark.parametrize(
    "body",
    [
        "A technician will arrive at noon.",
        "The part arrives in a fortnight.",
        "Your deposit will be returned in full.",
        "We need it by end of business.",
        "It goes out by close of business.",
        "The courier shall deliver the parcel.",
        "Someone will be there at midday.",
        "Expect it ASAP.",
    ],
)
def test_commitments_without_digits_or_promise_phrases_are_flagged(body):
    assert Flag.COMMITMENT in check(body).flags


@pytest.mark.parametrize("body", ["It costs ¹⁵⁰.", "We take ½ off.", "Part Ⅻ is missing.", "Fee: １５０"])
def test_number_characters_that_backslash_d_misses_are_amounts(body):
    result = check(body)
    assert Flag.AMOUNT in result.flags
    assert not result.auto_send_allowed


def test_fullwidth_currency_amount_is_echoed_normalised():
    assert "amount: '$250'" in check("Total ＄２５０.").reasons


@pytest.mark.parametrize(
    ("body", "shown"),
    [
        ("The total is $250.", "'$250'"),
        ("That is $1,250.00 in total.", "'$1,250.00'"),
        ("That comes to 1,200 EUR.", "'1,200 EUR'"),
        ("USD 4999 per year.", "'USD 4999'"),
        ("€ 99", "'€ 99'"),
    ],
)
def test_amount_reason_shows_the_whole_amount(body, shown):
    reasons = check(body).reasons
    assert f"amount: {shown}" in reasons


@pytest.mark.parametrize(
    "body",
    [
        "Charge $4,111,111,111,111,111 to it.",
        "Charge $4,111,111,111,111,111,111,111,111 to it.",
        "That is 4111 1111 1111 1111 dollars.",
        "That is 4111-1111-1111-1111 USD.",
        "That is 4111.1111.1111.1111 $.",
        "Within 4111111111111111 days we'll refund you.",
    ],
)
def test_long_or_grouped_digit_runs_are_never_echoed(body):
    result = check(body)
    assert Flag.AMOUNT in result.flags
    for reason in result.reasons:
        assert "1111" not in reason and "4111" not in reason


def test_ordinary_acknowledgement_is_still_clean():
    # "will get back to you" promises a reply, not an outcome; "one of" is not a price.
    assert check("Thanks! One of our team will get back to you.").flags == ()


@pytest.mark.parametrize(
    "body",
    [
        # Each is caught only by the rule it names (no "will", digit or other promise word).
        "The technician arrives at noon.",  # noon
        "Delivery is around midday.",  # midday
        "It is done by midnight.",  # midnight
        "Your deposit is returned in full.",  # in full
        "It goes out end of business.",  # end of business
        "Send it EOD.",  # EOD
    ],
)
def test_each_new_time_or_promise_word_is_flagged_on_its_own(body):
    assert Flag.COMMITMENT in check(body).flags


def test_future_action_rule_is_flagged_on_its_own():
    result = check("A technician will arrive.")
    assert result.flags == (Flag.COMMITMENT,)
    assert result.reasons == ("commitment: 'will arrive'",)


@pytest.mark.parametrize(
    "body",
    [
        "Ring us tomorrow at 4155550134.",
        "Ring us tomorrow at 415 555 0134.",
        "Pay $4155550134 now.",
        "Pay $41555501 now.",
        "Ring 415-555-0134 about the $250.",
        "Write to bob@example.com about the $250.",
    ],
)
def test_reasons_never_echo_a_phone_number_id_or_email(body):
    result = check(body)
    assert not result.auto_send_allowed
    for reason in result.reasons:
        assert "555" not in reason and "41555501" not in reason and "example.com" not in reason


def test_phone_with_unicode_dashes_is_sensitive_and_never_echoed():
    result = check("Call us tomorrow at 415–555–0134.")
    assert Flag.SENSITIVE_DATA in result.flags
    assert all("415" not in r and "0134" not in r for r in result.reasons)


def test_echo_window_sees_an_email_that_runs_past_it():
    result = check("Send 5k@averyveryverylongdomainnameforthistest.com")
    assert Flag.SENSITIVE_DATA in result.flags
    assert all("5k" not in r for r in result.reasons)
