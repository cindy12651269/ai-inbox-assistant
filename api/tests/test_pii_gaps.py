"""Every way personal data was found to slip past `mask` (#79). Synthetic data only."""

from __future__ import annotations

import time

import pytest

from app.domain.ids import is_safe_ref, is_valid_ref_id
from app.domain.kb import prepare_chunks
from app.domain.pii import mask, mask_for_log, truncate_for_log

PHONE = "4155550134"


@pytest.mark.parametrize(
    "text",
    [
        "請聯絡jane.doe@example.com",
        "jane.doe@example.com謝謝",
        "メールはjane.doe@example.comです",
        "Write to jane.doe@example.com。",
        "josé.doe@example.com",
        "josé.doe@example.com",
        "jane.doe@bücher.example",
        "jane.doe＠example.com",
        "jane*doe@example.com",
        "jane.o'doe@example.com",
        "email=jane.doe@example.com",
    ],
)
def test_addresses_are_masked_in_any_script(text):
    out = mask(text)
    assert "doe" not in out and "***@" in out, out


@pytest.mark.parametrize(
    "text",
    [
        "電話4155550134",
        "4155550134です",
        "tel_4155550134",
        "4155550134_home",
        "Call4155550134",
        "4155550134ext",
        "415_555_0134",
        "４１５－５５５－０１３４",
        "（415）555．0134",
        "415ー555ー0134",
        "電話555-0134",
        "call 555 0134 now",
        "身分證A123456789號",
    ],
)
def test_numbers_are_masked_however_they_are_joined(text):
    out = mask(text)
    assert not any(run in out for run in ("4155", "555", "５５５", "123456")), out
    assert "*" in out


@pytest.mark.parametrize(
    "text",
    [
        "550e8400-e29b-41d4-a716-446655440000",
        "message:550e8400-e29b-41d4-a716-446655440000",
        "b" + "0123456789" * 6 + "cde",
        "Order 1234 for $250 on 2026-12-03",
        "2026-12-13T12:00:00+00:00",
        "hashing-baseline-v1",
    ],
)
def test_ids_dates_and_small_numbers_are_left_alone(text):
    assert mask(text) == text


def test_masking_twice_changes_nothing():
    once = mask("請聯絡jane.doe@example.com 電話4155550134 tel_555-0134")
    assert mask(once) == once


def test_refs_stay_usable():
    ref = "3f9a1c2e-4155-4550-9134-000000000000"
    assert is_safe_ref(ref) and is_valid_ref_id(ref)


@pytest.mark.parametrize("first, second", [("Call 415 555", "0134 today"), ("Tel 415-555-", "0134")])
def test_a_number_split_by_a_blank_line_is_masked_in_documents(first, second):
    [chunk] = prepare_chunks(f"{first}\n\n{second}".encode())
    assert "555" not in chunk and "0134" not in chunk, chunk


def test_a_date_before_a_numbered_list_is_not_read_as_a_number():
    [chunk] = prepare_chunks(b"Updated 2026-12-01\n\n1. Send a photo.")
    assert chunk == "Updated 2026-12-01\n\n1. Send a photo."


@pytest.mark.parametrize("filler", ["-", "1", "1-", "( ", "a", "漢", "a@", "a.", "1_", "é", "*"])
def test_masking_and_cutting_stay_fast(filler):
    text = (filler * 4000)[:3990] + "!x"
    started = time.perf_counter()
    mask(text)
    truncate_for_log(text + " more" * 10, 3990)
    assert time.perf_counter() - started < 0.2


# Found in review: what comes before and after must not matter.
@pytest.mark.parametrize(
    "template",
    [
        "*{}*",
        "**{}**",
        "Call me at {}.",
        "Tel.{}",
        "Phone-{}",
        "{} / 415-555-0199",
        "415-555-0199\n{}",
        "2026-12-13 {}",
        "12/13/2026 {}",
        "{}",
    ],
)
@pytest.mark.parametrize("number", ["415-555-0134", "0912-345-678", "555-0134", "555.0134", "555 - 0134"])
def test_the_text_around_a_number_does_not_hide_it(template, number):
    out = mask(template.format(number))
    assert not any(run in out for run in ("0134", "0199", "555", "345")), out


@pytest.mark.parametrize(
    "text",
    [
        "4111 1111 1111 1111",
        "090・1234・5678",
        "090ｰ1234ｰ5678",
        "090･1234･5678",
        "415​555​0134",
        "415­555­0134",
        "555 0134",
        "ID AB1234567",
        "12345678-4155-5501-3412-345678901234",
        "415555013441555501344155a",
    ],
)
def test_more_ways_of_writing_a_number(text):
    out = mask(text)
    assert not any(run in out for run in ("1111 1111", "1234", "5678", "4155", "555", "0134")), out


@pytest.mark.parametrize(
    "text",
    [
        "jane.doe＠example．com",
        "jane.doe@example。com",
        "https://x.test/u?email=jane.doe%40example.com",
        "jane.doe/sales@example.com",
        "jane.doe={tag}|x@example.com",
        '"jane doe"@example.com',
        "jane.doe @ example.com",
        "jane.doe@example.भारत",
        "jane​.doe@exam​ple.com",
    ],
)
def test_more_ways_of_writing_an_address(text):
    out = mask(text)
    assert "doe" not in out and "***@" in out, out


def test_a_date_and_time_stay_readable():
    text = "Meet on 2026-12-13 14:00, or 2026-12-14 - 2026-12-16."
    assert mask(text) == text


def test_text_without_personal_data_keeps_its_invisible_characters():
    family = "Team \U0001f468‍\U0001f469‍\U0001f467"
    assert mask(family) == family


@pytest.mark.parametrize("first, second", [("Call 415.555.", "0134 now"), ("Tel 415/555/", "0134")])
def test_a_split_number_with_dots_or_slashes_is_masked(first, second):
    [chunk] = prepare_chunks(f"{first}\n\n{second}".encode())
    assert "555" not in chunk and "0134" not in chunk, chunk


def test_two_years_across_paragraphs_are_not_a_number():
    [chunk] = prepare_chunks(b"Open since 2019\n\n2020 brought a second office.")
    assert chunk == "Open since 2019\n\n2020 brought a second office."


@pytest.mark.parametrize("filler", ['"', "1 ", "a @ ", "%40", "1.", "a​", "2026-12-13 "])
def test_the_wider_patterns_stay_fast(filler):
    text = (filler * 4000)[:3990] + "!x"
    started = time.perf_counter()
    mask(text)
    assert time.perf_counter() - started < 0.2


def test_a_split_number_after_a_date_is_still_masked():
    [chunk] = prepare_chunks(b"Since 2026-12-01 415 555\n\n0134 is our line.")
    assert "555" not in chunk and "0134" not in chunk and "2026-12-01" in chunk, chunk


@pytest.mark.parametrize(
    "text",
    [
        "tanaka@example.jp。suzuki@example.jp",
        "tanaka@example.jp。suzuki.ichiro@example.jp",
        "tanaka@example.jp．suzuki@example.jp",
        "tanaka@example.jp.suzuki@example.jp",
        "to=tanaka@example.jp&cc=suzuki@example.jp",
        "tanaka@example.jp/suzuki@example.jp",
        "tanaka@example.jp|suzuki@example.jp",
        "tanaka@example.jp%40suzuki@example.jp",
    ],
)
def test_addresses_glued_to_each_other_are_all_masked(text):
    out = mask(text)
    assert "tanaka" not in out and "suzuki" not in out, out


@pytest.mark.parametrize(
    "address",
    ["jane.doe @ example.com", '"jane doe"@example.com', "jane.doe＠example.com", "jane.doe%40example.com"],
)
def test_the_log_cut_never_splits_an_address(address):
    text = "a " * 40 + address + " and more words here" * 3
    for limit in range(70, 110):
        out = mask_for_log(text, limit)
        assert "jane" not in out, (limit, out)


def test_quoted_addresses_mask_the_same_twice():
    once = mask('"jane doe"@example.com')
    assert mask(once) == once == "***@example.com"


def test_two_years_with_a_full_stop_are_not_a_number():
    [chunk] = prepare_chunks(b"Open since 2019.\n\n2020 brought a second office.")
    assert "2019." in chunk and "2020" in chunk


@pytest.mark.parametrize("filler", ["a．", "a@a。", "%40", "@a.", "a@" + "b." * 8, '"@'])
def test_the_address_scan_stays_fast(filler):
    text = (filler * 4000)[:3990] + "!x"
    started = time.perf_counter()
    mask(text)
    truncate_for_log(text + " more" * 10, 3990)
    assert time.perf_counter() - started < 0.2


@pytest.mark.parametrize(
    "text",
    [
        "jane．doe＠example．com",
        "ｊａｎｅ．ｄｏｅ＠ｅｘａｍｐｌｅ．ｃｏｍ",
    ],
)
def test_a_full_width_dot_in_the_local_part_leaks_nothing(text):
    out = mask(text)
    assert out.index("***@") == 1, out


@pytest.mark.parametrize(
    "text",
    [
        "tanaka@example．jp。suzuki@example．jp",
        "tanaka@example．jp．suzuki@example．jp",
        "tanaka@mail．example.jp。suzuki@example.jp",
    ],
)
def test_addresses_with_full_width_dots_glued_together_are_all_masked(text):
    out = mask(text)
    assert "tanaka" not in out and "suzuki" not in out, out


# --- year ranges are not phone numbers (#79) ----------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "The 2025-2026 school year",
        "Budget FY2025–2026 is approved",
        "Prices valid 2025-2026.",
        "Seasons 1999-2000 and 2024-2025",
    ],
)
def test_year_ranges_are_kept(text):
    assert mask(text) == text


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("tel 20252026", "2025"),  # no dash: eight digits in a row
        ("Call 4155550134 in 2025-2026", "4155550134"),
        ("call 415 555 2025-2026", "415 555"),  # a range touching a longer number is part of it
        ("+1 2025-2026", "2025-2026"),
        ("2025-2026 415 555 0134", "415 555 0134"),
        ("code 2025-2024", "2025"),  # not an increasing range
        ("code 2025-2040", "2025"),  # too long a span for a school or budget year
        ("415-555-0134", "415"),
    ],
)
def test_real_numbers_next_to_years_are_still_masked(text, hidden):
    assert hidden not in mask(text)


def test_a_kept_range_does_not_hide_a_phone_number_in_a_knowledge_base_file():
    [chunk] = prepare_chunks(b"Valid 2025-2026. Call 415 555 0134 for help.")
    assert "2025-2026" in chunk and "555 0134" not in chunk
