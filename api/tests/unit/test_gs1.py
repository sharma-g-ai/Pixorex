"""GS1 parsing (offline capture pilot): the label cases from proposal 0.3 plus GS1-128 fixtures."""

from datetime import date

from app.services import gs1

GROUP = gs1.GS


def test_ean13_with_a_valid_check_digit_is_a_gtin() -> None:
    # GIVEN the Roff Cera Clean EAN-13 WHEN parsed THEN it is a valid GTIN, padded to 14
    p = gs1.parse("ean13", "8901860810018")
    assert p.valid and p.kind == "gtin"
    assert p.elements["01"] == "08901860810018"
    assert gs1.value_for(p, "01") == "8901860810018"  # kept exactly as decoded


def test_upca_and_its_ean13_reading_compare_equal() -> None:
    # Loctite 272: UPC-A 079340272408, which some decoders return as EAN-13 with a leading 0
    upca = gs1.parse("upca", "079340272408")
    ean = gs1.parse("ean13", "0079340272408")
    assert upca.valid and ean.valid
    assert gs1.same_value("01", gs1.value_for(upca, "01") or "", "0079340272408")


def test_a_gtin_that_fails_its_check_digit_fills_nothing() -> None:
    p = gs1.parse("ean13", "8901860810019")
    assert not p.valid and p.problems == ["gtin_check_digit"]
    assert gs1.value_for(p, "01") is None


def test_gs1_128_element_string_with_fnc1() -> None:
    raw = f"]C1010950110153000317271200{GROUP}10AB-123"
    p = gs1.parse("code128", raw)
    assert p.kind == "gs1" and p.valid
    assert p.elements == {"01": "09501101530003", "17": "271200", "10": "AB-123"}
    assert gs1.value_for(p, "10") == "AB-123"
    assert gs1.value_for(p, "17") == "2027-12-31"  # day 00 = end of the month


def test_bracketed_human_form() -> None:
    p = gs1.parse("code128", "(01)09501101530003(10)SF6610(17)260630")
    assert p.valid and p.elements["10"] == "SF6610"
    assert gs1.gs1_date("260630") == date(2026, 6, 30)


def test_digital_link_with_a_bad_gtin_is_evidence_only() -> None:
    # Birla Opus: a QR shaped like a Digital Link whose GTIN fails its check digit
    p = gs1.parse("qr", "https://id.example.com/01/09501101530004/10/B1?17=270101")
    assert p.kind == "digital_link" and not p.valid
    assert gs1.value_for(p, "01") is None and gs1.value_for(p, "10") is None


def test_valid_digital_link() -> None:
    p = gs1.parse("qr", "https://id.example.com/01/09501101530003/10/D368")
    assert p.valid and gs1.value_for(p, "10") == "D368"


def test_vendor_code128_is_other() -> None:
    # Asian Paints lids: Code 128 1017759588 matches no text; it must fill nothing
    p = gs1.parse("code128", "1017759588")
    assert p.kind == "other" and p.elements == {}


def test_barcode_sources_gate_the_field() -> None:
    p = gs1.parse("ean13", "8901860810018")
    upc_sources = [{"ai": "01", "symbologies": ["ean13", "upca"]}]
    assert gs1.allowed(upc_sources, p, "01")
    assert not gs1.allowed([{"ai": "10"}], p, "01")  # batch_number takes (10) only
    assert not gs1.allowed([], p, "01")  # empty by default: no barcode fills it
