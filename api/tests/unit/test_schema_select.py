"""Auto schema selection (experiment build): quality gate, evidence, fusion and decision, and
the AI proxy calls it adds. No network, no database."""

import json
from typing import Any

import httpx
from pydantic import SecretStr

from app.services import ai_proxy, schema_select
from app.services.schema_select.catalog import catch_all, siblings
from app.services.schema_select.classify import Classifier, Reading
from app.services.schema_select.learn import Learned, captions_of, usable
from app.services.schema_select.postcheck import fit

IDENTITY = [
    {
        "field_key": "manufacturer",
        "label": "Manufacturer",
        "data_type": "text",
        "is_required": True,
        "description": "The maker's name.",
    },
    {
        "field_key": "serial_number",
        "label": "Serial number",
        "data_type": "text",
        "is_required": True,
        "description": "After a caption such as S/N or SER. NO.",
    },
]


def _kind(tid: str, name: str, fields: list[tuple[str, str, str]]) -> dict[str, Any]:
    kind = _kind_fields(tid, name, fields)
    for f in kind["fields"]:
        f.setdefault("options", None)  # as the database gives every field
    return kind


def _kind_fields(tid: str, name: str, fields: list[tuple[str, str, str]]) -> dict[str, Any]:
    return {
        "id": tid,
        "name": name,
        "contract_id": f"c-{tid}",
        "fields": [dict(f) for f in IDENTITY]
        + [
            {
                "field_key": k,
                "label": label,
                "data_type": "number",
                "is_required": True,
                "description": desc,
            }
            for k, label, desc in fields
        ],
    }


MOTOR = _kind(
    "t-motor",
    "Electric Motor",
    [
        ("power_kw", "Rated power (kW)", "After a caption such as KW or OUTPUT."),
        ("speed_rpm", "Speed (rpm)", "After a caption such as RPM or MIN-1."),
    ],
)
PUMP = _kind(
    "t-pump",
    "Centrifugal Pump",
    [
        ("flow", "Flow (m3/h)", "After a caption such as Q or FLOW."),
        ("head", "Head (m)", "After a caption such as H or HEAD."),
    ],
)
TRANSFORMER = _kind(
    "t-trafo",
    "Dry-Type Transformer",
    [
        ("kva", "Rated power (kVA)", "After a caption such as KVA or RATING."),
        ("hv", "Primary voltage (V)", "After a caption such as HV or PRIMARY."),
    ],
)
OTHER = _kind("t-other", "Other equipment", [])
CATALOG = [MOTOR, PUMP, TRANSFORMER, OTHER]
MOTOR_PLATE = [
    "ACME MOTORS",
    "INDUCTION MOTOR",
    "TYPE M3 112",
    "KW 4.0",
    "RPM 1440",
    "S/N 12345",
    "V 400 A 8.1 HZ 50",
]


def test_given_little_readable_text_when_checked_then_a_retake_is_asked() -> None:
    bad = schema_select.quality([{"lines": ["AB", "x"], "scores": [0.9, 0.4]}])
    good = schema_select.quality([{"lines": MOTOR_PLATE, "scores": [0.95] * len(MOTOR_PLATE)}])
    assert (bad.ok, good.ok) == (False, True)
    assert "readable characters" in bad.reason


def test_given_the_catch_all_when_classifying_then_it_is_never_a_choice() -> None:
    clf = Classifier(CATALOG)
    assert catch_all(CATALOG) is OTHER
    assert "Other equipment" not in clf.prompt
    assert set(clf.short.values()) == {"t-motor", "t-pump", "t-trafo"}


def test_given_model_and_ocr_agree_on_a_named_motor_when_selected_then_it_is_picked() -> None:
    reading = Reading("t-motor", 0.95, None, "INDUCTION MOTOR", ["KW", "RPM", "S/N"])
    sel = schema_select.select(CATALOG, reading, MOTOR_PLATE, [])
    assert sel.verdict.action == "auto"
    assert sel.verdict.type_id == "t-motor"
    assert sel.evidence["mode"] == "cold"


def test_given_a_plate_naming_equipment_no_type_covers_when_selected_then_not_listed_wins() -> None:
    plate = ["HALDEN", "GENERATOR", "936 KVA", "COS PHI 0.8", "417 V", "SPEED 1500 RPM"]
    reading = Reading(None, None, None, "HALDEN GENERATOR", ["KVA", "COS PHI", "V", "SPEED"])
    sel = schema_select.select(CATALOG, reading, plate, [])
    assert sel.evidence["other_equipment_named"] == ["GENERATOR"]
    assert sel.verdict.action == "not_listed"
    assert sel.verdict.probabilities[0][0] == "none"


def test_given_two_near_identical_types_when_one_fits_then_the_technician_is_asked() -> None:
    twin = {**PUMP, "id": "t-pump-2", "name": "Coating Line Pump"}
    catalog = [MOTOR, PUMP, twin, TRANSFORMER, OTHER]
    assert siblings(catalog)["t-pump"] == ["t-pump-2"]
    plate = ["CENTRIFUGAL PUMP", "Q 40 M3/H", "H 32 M", "S/N 991"]
    reading = Reading("t-pump", 0.95, None, "CENTRIFUGAL PUMP", ["Q", "H", "S/N"])
    verdict = schema_select.select(catalog, reading, plate, []).verdict
    assert verdict.action == "ask"
    assert {"t-pump", "t-pump-2"} <= set(verdict.options)
    assert len(verdict.options) >= 3


# Approved scans: (type id, OCR lines, verified values)
VEM = ["VEM", "INDUCTION MOTOR", "KW 4.0", "RPM 1440", "V 400"]
WESTINGHOUSE = ["WESTINGHOUSE", "H.P. 25", "R.P.M. 483", "VOLTS 230", "AMPS 380", "MOTOR"]
PUMP_PLATE = ["CENTRIFUGAL PUMP", "Q 40 M3/H", "H 32 M"]


def test_given_one_approved_scan_of_a_type_then_it_is_not_used_yet() -> None:
    one = [("t-motor", VEM, {"power_kw": "4.0"})]
    assert usable(one) == []
    reading = Reading("t-motor", 0.9, None, None, ["KW", "RPM"])
    assert schema_select.select(CATALOG, reading, MOTOR_PLATE, one).evidence["mode"] == "cold"


def test_given_two_approved_scans_of_a_type_when_selected_then_the_warm_model_is_used() -> None:
    bank = [
        ("t-motor", VEM, {"power_kw": "4.0", "speed_rpm": "1440"}),
        ("t-motor", WESTINGHOUSE, {"power_kw": "25", "speed_rpm": "483"}),
        ("t-pump", PUMP_PLATE, {"flow": "40", "head": "32"}),  # only 1 pump: not used yet
    ]
    reading = Reading("t-motor", 0.9, None, None, ["KW", "RPM"])
    sel = schema_select.select(CATALOG, reading, MOTOR_PLATE, bank)
    assert sel.evidence["mode"] == "warm"
    assert sel.evidence["approved_used"] == {"Electric Motor": 2}
    assert sel.evidence["similar_type_profiles"][0][0] == "Electric Motor"


def test_given_an_approved_plate_then_the_captions_of_its_values_are_learned() -> None:
    values = {"power_kw": "25", "speed_rpm": "483", "serial_number": "S-1", "model": "M3"}
    caps = captions_of(
        [*WESTINGHOUSE, "S/N S-1", "MODEL M3"], values, {"serial_number", "model"}, {"S/N"}
    )
    assert caps == {"HP", "RPM"}  # H.P. and R.P.M. as the evidence compares them; never S/N


def test_given_learned_captions_then_the_ocr_evidence_uses_them() -> None:
    bank = [
        ("t-motor", WESTINGHOUSE, {"power_kw": "25", "speed_rpm": "483"}),
        (
            "t-motor",
            ["NEMA", "LEISTUNG 7.5", "DREHZAHL 1450"],
            {"power_kw": "7.5", "speed_rpm": "1450"},
        ),
    ]
    learned = Learned(CATALOG, bank)
    assert "LEISTUNG" in learned.captions()["t-motor"]
    from app.services.schema_select.evidence import EvidenceScorer

    plain = EvidenceScorer(CATALOG).score(["LEISTUNG 11", "DREHZAHL 2900"])
    taught = EvidenceScorer(CATALOG, learned.captions()).score(["LEISTUNG 11", "DREHZAHL 2900"])
    assert plain.top != "t-motor"
    assert taught.top == "t-motor"


def test_given_fields_that_do_not_fit_when_post_checked_then_check_type_is_raised() -> None:
    assert fit(PUMP["fields"], {"flow": "40", "head": "32"}).check_type is False
    assert fit(PUMP["fields"], {"flow": None, "head": "HIGH"}).check_type is True


def test_given_a_cut_off_answer_when_parsed_then_the_pick_is_recovered() -> None:
    clf = Classifier(CATALOG)
    raw = '{"title": "INDUCTION MOTOR", "captions_seen": ["KW", "RPM"], "type_id": "T01", "conf'
    reading = clf.parse(raw)
    assert (reading.type_id, reading.title, reading.parse_ok) == (
        "t-motor",
        "INDUCTION MOTOR",
        False,
    )


CONFIG = ai_proxy.AiConfig(
    url="http://local-ai.test/v1", api_key=SecretStr("local"), model="local", timeout_s=5
)


async def test_given_bare_values_when_extracted_then_they_are_kept_without_confidence() -> None:
    answer = {"fields": {"power_kw": "4.0", "speed_rpm": {"value": "1440", "confidence": 0.9}}}

    def reply(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(answer)}}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        result = await ai_proxy.extract(
            http,
            CONFIG,
            photos=[(b"\xff\xd8\xff", "image/jpeg")],
            type_name="Electric Motor",
            fields=MOTOR["fields"],
            type_names=[],
            extra_instructions=None,
        )
    assert result.fields["power_kw"] == {"value": "4.0", "confidence": None}
    assert result.fields["speed_rpm"] == {"value": "1440", "confidence": 0.9}


async def test_given_photos_when_classified_and_read_then_the_local_server_is_called() -> None:
    seen: list[httpx.Request] = []

    def reply(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path.endswith("/ocr"):
            return httpx.Response(200, json={"photos": [{"lines": ["KW 4"], "scores": [0.9]}]})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"type_id": "T01"}'}}]}
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as http:
        ocr = await ai_proxy.read_text(http, CONFIG, photos=[b"\xff\xd8\xff"])
        raw = await ai_proxy.classify(
            http, CONFIG, prompt="P", photos=[(b"\xff\xd8\xff", "image/jpeg")]
        )
    assert ocr == [{"lines": ["KW 4"], "scores": [0.9]}]
    assert raw == '{"type_id": "T01"}'
    body = json.loads(seen[1].content)
    assert (body["max_tokens"], body["repetition_penalty"]) == (400, 1.1)
    assert [str(r.url) for r in seen] == [
        "http://local-ai.test/v1/ocr",
        "http://local-ai.test/v1/chat/completions",
    ]


def test_given_dotted_abbreviations_when_normalised_then_units_are_recognised() -> None:
    from app.services.schema_select.evidence import normalise, unit_families

    assert normalise("H.P. 25 R.P.M.483 A.C.") == "HP 25 RPM 483 AC"
    assert unit_families(normalise("H.P. 25 R.P.M.483")) == {"power", "speed"}
    # Words and numbers with dots are left alone.
    assert normalise("E.PITTSBURGH.WORKS NO.1212 0.57 KW") == "E.PITTSBURGH.WORKS NO.1212 0.57 KW"
