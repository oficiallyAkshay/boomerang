"""Tests for the card fingerprint, the Who paid policy in code."""

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path

import cards
import clean
import pytest
from cards import find_last4, fingerprint, main, receipt_text, singletons, strip_tags
from fixtures.make_fixture import CARD_LAST4, RIDS, pdf_bytes

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPANY_CARD = "8802"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Visa *4321", {"4321"}),
        ("Visa *4321 charged", {"4321"}),
        ("Visa* 4321", {"4321"}),
        ("Paid with Visa Ending in 4321", {"4321"}),
        ("card ending in 4321", {"4321"}),
        ("Visa ending 4321", {"4321"}),
        ("corporate card ending 8802", {"8802"}),
        ("Mastercard xxxx4321", {"4321"}),
        ("Mastercard XXXXXX4321", {"4321"}),
        ("Visa •••• 4321", {"4321"}),
        ("Visa ••4321", {"4321"}),
        ("Mastercard *4321", {"4321"}),
        ("VISA ****4321", {"4321"}),
        ("ending in 4321", {"4321"}),
        ("Card ending 4321", {"4321"}),
        ("card x4321", {"4321"}),
        ("Amex xxxx-4321", {"4321"}),
        ("Amex xxxx.4321", {"4321"}),
        ("**** **** **** 4321", {"4321"}),
    ],
)
def test_each_printed_shape_is_read(text: str, expected: set[str]):
    assert find_last4(text) == expected


def test_a_body_can_name_two_cards():
    text = "Ticket on the card ending 8802, checked bag on Visa ending 4321"
    assert find_last4(text) == {"8802", "4321"}


@pytest.mark.parametrize(
    "text",
    [
        "Total *4321",
        "Flight UA *1234",
        "* 1500 bonus miles",
        "Footnote: *2025 terms",
        "x4321",
        "Order 998877 total",
        "Confirmation ending 123",
        "ending in 123456",
        "Reference xxxx98765",
        "Visa *54321",
        "•••• 123456789",
    ],
)
def test_a_footnote_marker_or_a_longer_digit_run_is_not_a_card(text: str):
    assert find_last4(text) == set()


def test_one_mask_character_needs_a_card_word_close_in_front():
    """Twenty characters of room, and not one more."""
    assert find_last4("card" + " " * 15 + "*4321") == {"4321"}
    assert find_last4("card" + " " * 17 + "*4321") == set()


def test_digits_before_the_marker_do_not_confuse_the_match():
    assert find_last4("Total 42.00 on Visa ending 4321") == {"4321"}


def test_strip_tags_resolves_entities_so_bullet_runs_are_readable():
    stripped = strip_tags('<td style="color:#000">Visa &bull;&bull;&bull;&bull; 4321</td>')
    assert "•••• 4321" in stripped
    assert find_last4(stripped) == {"4321"}


def test_strip_tags_drops_script_and_style_bodies():
    stripped = strip_tags("<style>.a{content:'ending 1111'}</style><p>ending 4321</p>")
    assert find_last4(stripped) == {"4321"}


def test_fingerprint_reads_html_text_and_pdf_and_ignores_the_rest(tmp_path: Path):
    (tmp_path / "one.html").write_text("<p>Visa *4321</p>", encoding="utf-8")
    (tmp_path / "two.txt").write_text("Card on file Visa ending 4321", encoding="utf-8")
    (tmp_path / "three.pdf").write_bytes(pdf_bytes([["Charged to Visa ending 8802"]]))
    (tmp_path / "four.png").write_bytes(b"\x89PNG Visa ending 1111")
    (tmp_path / "sub").mkdir()
    assert fingerprint(tmp_path) == {"4321": ["one", "two"], "8802": ["three"]}


def test_a_folio_names_the_card_that_paid_for_the_room(tmp_path: Path):
    """The folio is a PDF, and it is the receipt most likely to name a second card."""
    (tmp_path / "stay.pdf").write_bytes(
        pdf_bytes([["Harborview folio page 1"], ["Charged to Visa ending 8802"]])
    )
    (tmp_path / "ride.html").write_text("<p>Visa *4321</p>", encoding="utf-8")
    assert fingerprint(tmp_path) == {"4321": ["ride"], "8802": ["stay"]}
    assert singletons(fingerprint(tmp_path)) == {"4321", "8802"}


def test_a_pdf_that_will_not_open_names_no_card_and_stops_nothing(tmp_path: Path):
    (tmp_path / "torn.pdf").write_bytes(b"%PDF-1.4 and then nothing at all")
    (tmp_path / "ride.txt").write_text("Visa ending 4321", encoding="utf-8")
    assert fingerprint(tmp_path) == {"4321": ["ride"]}


def test_receipt_text_refuses_a_file_that_is_not_a_receipt(tmp_path: Path):
    other = tmp_path / "notes.meta.json"
    other.write_text("{}", encoding="utf-8")
    assert receipt_text(other) is None


def test_singletons_are_the_last4_seen_once():
    assert singletons({"4321": ["a", "b"], "8802": ["c"]}) == {"8802"}


def test_no_singletons_when_every_card_repeats():
    assert singletons({"4321": ["a", "b"]}) == set()


# --------------------------------------------------- a vendor's own card line

# Stripe's shape, and the reason the field exists: the brand is an image, so
# nothing survives the tag strip except a dash and four digits.
STRIPE_LINE = "Payment method\n   \n    - 4321\n"
STRIPE_RULES = {"last4_pattern": r"Payment method\s*-\s*(\d{4})"}


def test_a_card_line_no_default_shape_reads_is_found_by_the_vendor_pattern():
    """The line the built-in shapes miss, and the rules that find it."""
    assert find_last4(STRIPE_LINE) == set()
    assert find_last4(STRIPE_LINE, STRIPE_RULES) == {"4321"}


def test_the_vendor_pattern_replaces_the_built_in_shapes():
    """A folder that describes its card line is a folder the defaults got wrong.

    So the pattern is not one more shape to try. A receipt carrying both its
    own line and something the defaults would have read answers with the
    vendor's line alone.
    """
    both = STRIPE_LINE + "Visa ending in 8802"
    assert find_last4(both) == {"8802"}
    assert find_last4(both, STRIPE_RULES) == {"4321"}


def test_rules_that_name_no_pattern_change_nothing():
    for rules in ({}, {"last4_pattern": ""}, {"last4_pattern": None}, {"name": "lyft"}):
        assert find_last4("Visa *4321", rules) == {"4321"}


@pytest.mark.parametrize(
    "text",
    [
        "Payment method - 43215",
        "Payment method - 921",
        "Payment method - 4321",
    ],
)
def test_a_loose_vendor_pattern_still_cannot_take_a_longer_run(text: str):
    """Four digits, standing alone, however loosely the folder wrote it.

    The first two are a reference number and a short code; only the third is
    a card, and it is the only one that comes back.
    """
    found = find_last4(text, {"last4_pattern": r"-\s*(\d+)"})
    assert found == ({"4321"} if text.endswith("- 4321") else set())


# ------------------------------------------- a whole directory, with vendors

VENDORS_DIR = Path(__file__).resolve().parents[1] / "vendors"
STRIPE_RID = "stripeReceipt"
RIDE_RID = "lyftReceipt"


def write_stripe_receipt(receipts: Path, rid: str = STRIPE_RID) -> None:
    """A receipt in Stripe's shape, with the headers fetch would have saved.

    The brand is an image, so the tag strip leaves a dash and four digits and
    nothing a built-in shape would recognise as a card at all.
    """
    receipts.mkdir(parents=True, exist_ok=True)
    (receipts / f"{rid}.html").write_text(
        "<table><tr><td><span>Payment method</span></td>"
        '<td><span><img alt="Mastercard" src="https://example.invalid/mc.png">'
        "</span><span>- 7788</span></td></tr></table>",
        encoding="utf-8",
    )
    (receipts / f"{rid}.meta.json").write_text(
        json.dumps(
            {
                "from": "Stripe <invoice+statements@stripe.com>",
                "subject": "Your receipt from Northgate Labs Inc. #4106-8823",
                "date": "Thu, 11 Jun 2026 09:02:00 -0500",
            }
        ),
        encoding="utf-8",
    )


def test_a_stripe_card_is_counted_only_once_the_vendors_are_given(tmp_path: Path):
    """The whole point of wiring the rules through fingerprint.

    Without them the receipt names no card and the directory reports nothing.
    With them the same file answers with the digits Stripe printed.
    """
    write_stripe_receipt(tmp_path)
    assert fingerprint(tmp_path) == {}
    rules = clean.load_vendor_rules(VENDORS_DIR)
    assert fingerprint(tmp_path, rules) == {"7788": [STRIPE_RID]}


def test_a_stripe_card_seen_once_is_named_as_someone_else_s(tmp_path: Path):
    """A card the defaults never saw can now be the singleton that answers."""
    write_stripe_receipt(tmp_path)
    (tmp_path / f"{RIDE_RID}.txt").write_text("Visa *4321\nVisa *4321", encoding="utf-8")
    (tmp_path / f"{RIDE_RID}.meta.json").write_text(
        json.dumps({"from": "Lyft <no-reply@lyftmail.com>", "subject": "Your ride with a driver"}),
        encoding="utf-8",
    )
    fp = fingerprint(tmp_path, clean.load_vendor_rules(VENDORS_DIR))
    assert fp == {"4321": [RIDE_RID], "7788": [STRIPE_RID]}
    assert singletons(fp) == {"4321", "7788"}


def test_two_attachments_of_one_email_printing_one_card_count_as_one_receipt(tmp_path: Path):
    """A folio and an invoice on one booking email are one purchase, not two.

    fetch saves the second attachment as ``<rid>.1.pdf``; it still belongs to
    the email ``<rid>``, so the company card it prints stays a singleton. Files
    fetch did not name, with no meta file beside them, keep their own stems.
    """
    (tmp_path / "booking.meta.json").write_text("{}", encoding="utf-8")
    (tmp_path / "booking.pdf").write_bytes(pdf_bytes([["Folio charged to Visa ending 8802"]]))
    (tmp_path / "booking.1.pdf").write_bytes(pdf_bytes([["Invoice paid by Visa ending 8802"]]))
    (tmp_path / "trip.pdf").write_bytes(pdf_bytes([["Visa ending 4321"]]))
    (tmp_path / "trip.1.pdf").write_bytes(pdf_bytes([["Visa ending 4321"]]))
    fp = fingerprint(tmp_path)
    assert fp == {"4321": ["trip", "trip.1"], "8802": ["booking"]}
    assert singletons(fp) == {"8802"}


def test_a_numbered_attachment_is_read_with_its_email_s_vendor_rules(tmp_path: Path):
    """The headers sit beside ``<rid>``, so ``<rid>.1.pdf`` is read by them too."""
    write_stripe_receipt(tmp_path)
    (tmp_path / f"{STRIPE_RID}.1.pdf").write_bytes(pdf_bytes([["Payment method - 5566"]]))
    fp = fingerprint(tmp_path, clean.load_vendor_rules(VENDORS_DIR))
    assert fp == {"5566": [STRIPE_RID], "7788": [STRIPE_RID]}


def test_a_receipt_with_no_meta_file_falls_back_to_the_default_shapes(tmp_path: Path):
    """Nothing names the vendor, so the built-in reading is what is left."""
    (tmp_path / "loose.txt").write_text("Visa *4321", encoding="utf-8")
    rules = clean.load_vendor_rules(VENDORS_DIR)
    assert fingerprint(tmp_path, rules) == {"4321": ["loose"]}


def test_headers_naming_a_vendor_the_rules_do_not_hold_use_the_defaults(tmp_path: Path):
    """Not some other folder's card line, which would be worse than none."""
    (tmp_path / "a.txt").write_text("Visa *4321", encoding="utf-8")
    (tmp_path / "a.meta.json").write_text(
        json.dumps({"from": "someone@nowhere.example", "subject": "A receipt"}),
        encoding="utf-8",
    )
    assert cards.rules_for(tmp_path / "a.txt", {}) is None
    assert fingerprint(tmp_path, {"lyft": {"name": "lyft", "sender_domains": []}}) == {
        "4321": ["a"]
    }


def test_rules_for_is_none_without_any_vendor_rules(tmp_path: Path):
    write_stripe_receipt(tmp_path)
    assert cards.rules_for(tmp_path / f"{STRIPE_RID}.html", None) is None


# ------------------------------------------------------- against the fixture


def test_the_fixture_traveller_card_is_on_many_receipts(fixture_dir: Path):
    fp = fingerprint(fixture_dir / "receipts")
    assert len(fp[CARD_LAST4]) > 1


def test_the_company_card_is_the_one_seen_once(fixture_dir: Path):
    fp = fingerprint(fixture_dir / "receipts")
    assert singletons(fp) == {COMPANY_CARD}
    assert fp[COMPANY_CARD] == [RIDS["flight"]]


# --------------------------------------------------------------------- cli


def test_the_cli_prints_the_table_and_names_the_singleton(fixture_dir: Path, capsys):
    assert main([str(fixture_dir / "receipts")]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0] == "last4  count  rids"
    assert any(line.startswith(f"{COMPANY_CARD}  1  ") for line in lines)
    assert lines[-1] == f"{COMPANY_CARD}: seen once, probably someone else's card"


def test_the_cli_reads_a_vendor_card_line_only_when_given_the_vendors(tmp_path: Path, capsys):
    write_stripe_receipt(tmp_path)
    assert main([str(tmp_path)]) == 0
    assert "7788" not in capsys.readouterr().out

    assert main([str(tmp_path), "--vendors", str(VENDORS_DIR)]) == 0
    out = capsys.readouterr().out
    assert f"7788  1  {STRIPE_RID}" in out
    assert out.splitlines()[-1].startswith("7788: seen once")


def test_the_cli_says_so_when_no_card_stands_alone(tmp_path: Path, capsys):
    (tmp_path / "a.txt").write_text("Visa ending 4321", encoding="utf-8")
    (tmp_path / "b.txt").write_text("Visa ending 4321", encoding="utf-8")
    assert main([str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines()[-1].startswith("No last-4 seen once")


def test_running_the_file_as_a_script_hits_the_main_guard(
    fixture_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """``python scripts/cards.py`` is the documented command line, not just the function."""
    monkeypatch.setattr(sys, "argv", ["cards.py", str(fixture_dir / "receipts")])
    with pytest.raises(SystemExit) as exc_info:
        runpy.run_path(str(REPO_ROOT / "scripts" / "cards.py"), run_name="__main__")
    assert exc_info.value.code == 0
    assert capsys.readouterr().out.splitlines()[0] == "last4  count  rids"
