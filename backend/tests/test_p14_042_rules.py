"""P14_042 / Series 63448 table-driven rule tests (pure functions and in-code enforcement)."""
import asyncio
import io
import json
from collections import Counter

import pytest
from PIL import Image
from starlette.datastructures import UploadFile

from app import p14_042, projects
from app.batches import BatchService
from app.rules import check_evidence, check_example_mask, validate_value
from p14_helpers import RecordingProvider, approve_p14, file, headers_from_fixture, make_settings, prepare_p14


# 1. Batch-restricted eligibility
@pytest.mark.parametrize("series,expected", [
    ("63448.IDX.016", True), ("63448.IDX.018", True), ("63448.IDX.019.001", True),
    (" 63448.idx.020 ", True), ("63448.IDX.021", True), ("63448.IDX.023", True), ("63448.IDX.024", True),
    ("63448.IDX.017", False), ("63448.IDX.0160", False), ("63448.IDX", False), ("63447.IDX.016", False), ("", False),
])
def test_batch_restricted_allow_list(series, expected):
    assert p14_042.is_batch_restricted_eligible(series) is expected


def test_notes_dictionary_and_final_doctypes():
    assert set(p14_042.NOTES_CODES) == {"ID", "N", "J", "A", "D", "O"}
    assert p14_042.notes_code_for_text("Certificat d'habitation") == "ID"
    assert p14_042.notes_code_for_text("JUGDEMENT du tribunal") == "J"
    assert p14_042.notes_code_for_text("Acte de divorce (DEVORCE)") == "D"
    assert p14_042.notes_code_for_text("Adoption") == "A"
    assert p14_042.notes_code_for_text("Acte Respectueux") == "N"
    for value in ("Content", "UNKNOWN", "HWR Fail"):
        assert p14_042.is_final_doctype(value) is False
    assert p14_042.is_final_doctype("Birth") is True
    assert "review" in p14_042.doctype_action("Content").lower()
    assert "exclude" in p14_042.doctype_action("DoNotKey").lower()


# 2. Event classification and subtype normalization
@pytest.mark.parametrize("text,event,subtype", [
    ("Acte de naissance de Jean", "Birth", None),
    ("Baptême de Marie, née le 3 mai", "Birth", "baptism"),
    ("Baptismus Petri", "Birth", "baptism"),
    ("Acte de mariage de Jean et Marie", "Marriage", None),
    ("Publication du marriage, trois fois", "Banns", None),
    ("Acte de décès de Jean", "Death", None),
    ("Sépulture de Jean, enterré le lendemain", "Death", "burial"),
    ("Militaire enlistment record", "Birth", None),
])
def test_event_classification_and_keyword_conflicts(text, event, subtype):
    result = p14_042.classify_event(text)
    assert result is not None and result["event_type"] == event and result["subtype"] == subtype
    assert result["event_type"] in p14_042.EVENT_TYPES


def test_mixed_image_and_standalone_consent():
    page = p14_042.classify_page("Naissance de Jean. Mariage de Pierre et Anne.")
    assert page["mixed"] is True
    assert {e["event_type"] for e in page["events"]} == {"Birth", "Marriage"}
    assert p14_042.is_standalone_consent("Acte de consentement à mariage") is True
    assert p14_042.classify_doctype("Acte de consentement à mariage") == "Miscellaneous"
    assert p14_042.notes_code_for_text("Acte de consentement à mariage") == "N"
    assert p14_042.classify_doctype("Acte de mariage") == "Marriage"
    assert p14_042.normalize_event_type("Baptism") == ("Birth", "baptism")
    assert p14_042.normalize_event_type("Burial") == ("Death", "burial")
    assert p14_042.normalize_event_type("Sépulture") == ("Death", "burial")


# 3. Non-data DocTypes and DoNotKey
@pytest.mark.parametrize("text,filename,doctype", [
    ("Inventaire du registre", None, "Capture"),
    ("KODAK Gray Scale", None, "Capture"),
    ("Colour calibration chart target", None, "Capture"),
    ("INVENTAIRE des pièces produites - Certificat d'indigence", None, "Capture"),
    ("acte de jugement", None, "Miscellaneous"),
    ("Acte de divorce", None, "Miscellaneous"),
    ("", None, "UNKNOWN"),
    ("HWR Fail recognition failed", None, "HWR Fail"),
    ("mentions: classement incertain", None, "UNKNOWN"),
    ("lisible", "004034922_00001.jpg", "DoNotKey"),
    ("lisible", "999999_00001.jpg", "Birth" if False else "UNKNOWN"),
])
def test_doctype_classification(text, filename, doctype):
    assert p14_042.classify_doctype(text, filename) == doctype


def test_no_target_doctype_in_042():
    assert "Target" not in p14_042.DOCTYPE_VALUES
    assert "Target" not in p14_042.DOCTYPE_ACTIONS


def test_french_words_convert_to_numeric_dates():
    assert p14_042.french_number_to_int("trente et un") == 31
    assert p14_042.french_number_to_int("mil huit cent soixante-six") == 1866
    assert p14_042.french_number_to_int("soixante - dix - huit") == 78
    assert p14_042.french_number_to_int("quatre-vingt-dix-huit") == 98
    assert p14_042.french_number_to_int("septante-quatre") == 74
    assert p14_042.french_number_to_int("nonante") == 90
    assert p14_042.french_number_to_int("vingt-six") == 26
    assert p14_042.normalize_day_value("trente et un") == ("31", [])
    assert p14_042.normalize_day_value("le huit") == ("8", [])
    assert p14_042.normalize_month_value("janvier") == ("janv", [])
    assert p14_042.normalize_month_value("Février") == ("févr", [])
    assert p14_042.normalize_month_value("7bre") == ("sept", [])
    assert p14_042.normalize_month_value("Xbre") == ("déc", [])
    assert p14_042.normalize_month_value("10") == ("10", [])
    assert p14_042.normalize_year_value("mil huit cent soixante-six") == ("1866", [])
    assert p14_042.normalize_year_value("huit cent septante quatre",
                                        ["L'an mil huit cent septante quatre"]) == ("1874", [])
    assert p14_042.evidence_contains_date("SelfBirthDay", "31", ["le trente et un janvier 1866"])
    assert p14_042.evidence_contains_date("SelfBirthMonth", "02", ["le 4 février 1878"])
    assert p14_042.evidence_contains_date("SelfBirthYear", "1866", ["mil huit cent soixante-six"])
    assert not p14_042.evidence_contains_date("SelfBirthDay", "12", ["le trente et un janvier 1866"])


def test_do_not_key_compares_complete_prefix_and_leading_zeros():
    assert p14_042.is_do_not_key("004034922_00001.jpg") is True
    assert p14_042.is_do_not_key("4034922_00002.jpg") is True
    assert p14_042.is_do_not_key("40349220_00001.jpg") is False
    assert p14_042.is_do_not_key("scan_4034922_1.jpg") is False
    assert len(p14_042.do_not_key_prefixes()) == 1869


# 4. Names, roles and relationship rules
def test_name_split_keeps_prefix_suffix_out_of_names():
    assert p14_042.split_name("Dr. Ada Marie Lovelace III") == {
        "prefix": "Dr.", "given": "Ada", "surname": "Marie Lovelace", "suffix": "III"}
    assert p14_042.split_name("Lovelace, Ada")["given"] == "Lovelace,"  # context read instead of comma guess


def test_declarant_substitution_rules():
    birth = "comparu Jean Martin, de lui déclarant, est comparu Pierre Martin, père de l'enfant"
    assert p14_042.resolve_declarant_father(birth, "Birth") == "Pierre Martin"
    assert p14_042.resolve_declarant_father("est comparu Jean Martin", "Birth") is None
    death = "premier déclarant, sout comparu Paul Martin"
    assert p14_042.resolve_declarant_father(death, "Death") == "Paul Martin"
    assert p14_042.resolve_declarant_father("premier déclarant, est comparu Paul", "Death") == "Paul"


def test_maiden_name_marker_and_spouse_rules():
    assert p14_042.apply_maiden_rule("Martin", "Marie née Martin") == ("Martin", "")
    assert p14_042.apply_maiden_rule("Martin", "Marie Martin") == (None, "Martin")
    assert p14_042.apply_maiden_rule("Martin", "Marie born Martin") == ("Martin", "")
    assert p14_042.last_spouse("veuf de Marie puis épouse de Anne et veuf de Jeanne") == "Jeanne"
    headers = headers_from_fixture()
    assert "Spouse Mother Maiden Name" not in headers
    assert "Spouse Mother Maiden Name" not in [f["label"] for f in p14_042.canonical_fields()]


# 5. Gender and deceased flags
def test_gender_mapping_and_madchen_conflict_flag():
    assert p14_042.map_gender("Masculin") == {"value": "M", "flag": None}
    assert p14_042.map_gender("Fille") == {"value": "F", "flag": None}
    assert p14_042.map_gender("Veuve") == {"value": "F", "flag": None}
    assert p14_042.map_gender("Masculin Femelle")["flag"] == "gender_conflict"
    madchen = p14_042.map_gender("Mädchen")
    assert madchen["value"] is None and madchen["flag"] == "gender_conflict"
    assert p14_042.map_gender("", "Ada Lovelace")["value"] is None  # never infer from a given name


@pytest.mark.parametrize("text,expected", [
    ("son père défunt", {"father": "Y"}),
    ("sa mère vivante", {}),
    ("père et mère défunts", {"father": "Y", "mother": "Y"}),
    ("veuf de Marie", {"spouse": "Y"}),
    ("père décédé et mère morte", {"father": "Y", "mother": "Y"}),
    ("beau-père décédé", {"spouse_father": "Y"}),
])
def test_deceased_flags_never_n(text, expected):
    flags = p14_042.deceased_flags(text)
    for key, value in flags.items():
        assert value in ("", "Y")
    for key, value in expected.items():
        assert flags[key] == value


def test_age_keyed_as_seen():
    for raw in ("17", "21", "thirty-two", "three weeks old", "10 years; 6 days"):
        assert p14_042.age_as_seen(raw) == raw
    assert p14_042.age_as_seen(17) == "17"


# 6. Dates, places, entry number, header language
def test_date_components_and_republican_conversion_blocked():
    assert p14_042.parse_date_components("03-05-1842") | {"flags": []} == {"day": "03", "month": "05", "year": "1842", "flags": []}
    assert p14_042.parse_date_components("1842-05-03")["flags"] == ["year_day_month"]
    assert p14_042.parse_date_components("1842-05-03")["year"] == "1842"
    assert p14_042.parse_date_components("1842-05-03")["day"] == "05"
    rep = p14_042.parse_date_components("15 germinal an IV")
    assert (rep["day"], rep["month"], rep["year"]) == ("15", "germinal", "an IV")
    assert "republican_kept" in rep["flags"]
    no_hours = p14_042.parse_date_components("le 3 mai 1842 à 4 heures")
    assert (no_hours["day"], no_hours["month"], no_hours["year"]) == ("3", "mai", "1842")
    assert "unknown_month" not in no_hours["flags"]
    assert p14_042.parse_date_components("3 mai 1842", {"mai": "05"})["month"] == "05"
    assert p14_042.parse_date_components("trente et un janvier mil huit cent soixante-six") | {"flags": []} == {
        "day": "31", "month": "janv", "year": "1866", "flags": []}
    partial = p14_042.parse_date_components("1842")
    assert (partial["day"], partial["month"], partial["year"]) == ("", "", "1842")


@pytest.mark.parametrize("raw,expected", [
    ("Lyon (Rhône)", "Lyon"),
    ("12 rue de la Paix, Lyon", "Lyon"),
    ("Rue Neuve 5, Bruxelles", "Bruxelles"),
    ("Namur", "Namur"),
])
def test_place_rules(raw, expected):
    assert p14_042.clean_place(raw) == expected


def test_entry_number_and_header_language():
    assert p14_042.normalize_entry_number("No. 0012") == "0012"
    assert p14_042.normalize_entry_number(42) == "42"
    assert p14_042.normalize_header_language("nl") == "du"
    assert p14_042.normalize_header_language("FR") == "fr"
    assert p14_042.normalize_header_language("en") is None
    assert p14_042.detect_header_language("L'an ... Etat de Civil ... Naissance") == "fr"
    assert p14_042.detect_header_language("Geburt Heirat Tod") == "de"
    assert p14_042.detect_header_language("geboorte huwelijk dood") == "du"
    assert p14_042.detect_header_language("nativitas matrimonium mors") == "la"


# 7. Scope / evidence / example-mask enforcement
async def test_scope_restriction_and_review_reasons_enforced_in_code(tmp_path):
    service = BatchService(make_settings(tmp_path), RecordingProvider())
    await service.initialize()
    try:
        from app.rules import enforce_record
        project = await prepare_p14(service)
        # Ineligible batch: restricted fields are rejected with batch_restricted.
        await approve_p14(service, project, series_id="63448.IDX.099")
        profile = await projects.profile(service, project["project_id"], project["version"])
        spec = projects.extraction_spec(profile)
        record = {"DocType": "Birth", "RecordType": "Baptism", "SelfGivenName": "Édith", "SelfGender": "F",
                  "SpouseGivenName": "Paul", "MotherMaidenName": "Martin", "HeaderLanguage": "fr", "Notes": "ID",
                  "MotherSurname": "Martin"}
        reasons = enforce_record(record, {**spec, "type_hint": ""})
        assert "MotherMaidenName:batch_restricted" in reasons
        assert "HeaderLanguage:batch_restricted" not in reasons
        assert record["HeaderLanguage"] == "fr"
        assert "Notes:batch_restricted" in reasons
        assert "SpouseGivenName:out_of_scope" in reasons
        assert record["MotherMaidenName"] is None and record["SpouseGivenName"] is None
        assert record["RecordType"] == "Birth"
        assert record["_review_metadata"]["subtype"] == "baptism"
        assert record["SelfGivenName"] == "Édith" and record["SelfGender"] == "F"

        # Eligible batch: maiden marker, gender conflict and non-final DocType are enforced.
        project2 = await prepare_p14(service, name="P14_042 eligible")
        await approve_p14(service, project2, series_id="63448.IDX.016")
        profile2 = await projects.profile(service, project2["project_id"], project2["version"])
        spec2 = projects.extraction_spec(profile2)
        conflict = {"DocType": "Content", "RecordType": "Birth", "SelfGender": "Mädchen",
                    "MotherMaidenName": "Martin", "MotherSurname": None,
                    "_evidence": ["Acte de naissance de Marie Martin, fille de Jean Martin"]}
        reasons2 = enforce_record(conflict, {**spec2, "type_hint": ""})
        assert "DocType:doctype_requires_review" in reasons2
        assert "SelfGender:gender_conflict" in reasons2
        assert "MotherMaidenName:maiden_marker_missing" in reasons2
        assert conflict["MotherSurname"] == "Martin" and conflict["MotherMaidenName"] is None
        # Ineligible fields and invalid Notes/gender codes are rejected.
        bad = {"DocType": "Birth", "RecordType": "Death", "SelfGender": "X", "Notes": "Z", "SelfMarriageDay": "03"}
        reasons3 = enforce_record(bad, {**spec2, "type_hint": ""})
        assert "SelfGender:not_allowed" in reasons3 and "Notes:not_allowed" in reasons3
        assert "SelfMarriageDay:out_of_scope" in reasons3
    finally:
        await service.close()


async def test_enforcement_scope_and_markers_through_end_to_end_response(tmp_path):
    provider = RecordingProvider()
    service = BatchService(make_settings(tmp_path), provider)
    await service.initialize()
    try:
        project = await prepare_p14(service)
        await approve_p14(service, project, series_id="63448.IDX.016")
        batch_id = (await projects.launch(service, project["project_id"], projects.Launch(
            version=project["version"], external_authorized=True, free_usage_confirmed=True,
            models=["nvidia:vision"], budget=10)))["batch_id"]
        provider.handler = None
        data = io.BytesIO(); Image.new("RGB", (32, 32), (1, 2, 3)).save(data, "PNG")
        await service.add_upload(batch_id, UploadFile(io.BytesIO(data.getvalue()), filename="scan1.png"))
        await asyncio.wait_for(service.queue.join(), 10)
        rows = await service.results(batch_id)
        assert rows[0]["SelfGivenName"] == "Ada"
        assert rows[0]["RecordType"] == "Birth"
    finally:
        await service.close()


def test_evidence_and_example_mask_rules():
    rule = {"type": "string", "name": "SelfGivenName"}
    assert validate_value(rule, "Ada", ["Record of Ada"]) == ("Ada", None)
    assert validate_value(rule, "Ada", ["Record of Grace"]) == (None, "not_in_evidence")
    assert check_evidence("Ada", []) is None
    assert check_example_mask("XXX", ["XXX"], ["text XXX visible"]) is None
    assert check_example_mask("XXX", ["XXX"], ["no mask"]) == "example_mask_value"


def test_reconcile_dates_from_fragmented_written_evidence_and_names():
    spec = {"fields": [
        {"field_id": "SelfBirthDay", "name": "SelfBirthDay"},
        {"field_id": "SelfBirthMonth", "name": "SelfBirthMonth"},
        {"field_id": "SelfBirthYear", "name": "SelfBirthYear"},
        {"field_id": "SelfVitalDay", "name": "SelfVitalDay"},
        {"field_id": "SelfVitalMonth", "name": "SelfVitalMonth"},
        {"field_id": "SelfVitalYear", "name": "SelfVitalYear"},
        {"field_id": "SpouseBirthDay", "name": "SpouseBirthDay"},
        {"field_id": "SpouseBirthMonth", "name": "SpouseBirthMonth"},
        {"field_id": "SpouseBirthYear", "name": "SpouseBirthYear"},
    ]}
    evidence = ["L'an mil huit cent soixante-dix-huit", "le trente du mois de juin",
                "Délivré le 5 janvier 1901", "Baelen le vingt-trois Avril mil huit cent soixante-deux"]
    record = {"SelfBirthDay": "30", "SelfBirthMonth": "06", "SelfBirthYear": "1868",
              "SelfVitalDay": "5", "SelfVitalMonth": "01", "SelfVitalYear": "1901",
              "SpouseBirthDay": "23", "SpouseBirthMonth": "04", "SpouseBirthYear": "1872"}
    plan = p14_042._reconcile_record_dates(record, spec, evidence, None, False, set())
    assert plan["SelfBirthYear"] == "1878"
    assert plan["SelfBirthMonth"] == "juin"
    assert plan["SelfVitalMonth"] == "janv"
    assert plan["SpouseBirthMonth"] == "avr"
    assert plan["SpouseBirthYear"] == "1862"
    # Header language auto-detection for French evidence and explicit supported codes.
    assert p14_042.detect_header_language("L'an mil huit cent ... Etat civil ...") == "fr"
    assert p14_042.detect_header_language("Geburt Heirat Tod") == "de"
    assert p14_042.detect_header_language("KODAK Gray Scale") == ""
    # Surname-first comma split and evidence-backed given-name order.
    name_spec = {"p14": {}, "fields": [
        {"field_id": "DocType", "name": "DocType"},
        {"field_id": "RecordType", "name": "RecordType"},
        {"field_id": "SelfGivenName", "name": "SelfGivenName"},
        {"field_id": "SelfSurname", "name": "SelfSurname"},
        {"field_id": "SpouseNamePrefix", "name": "SpouseNamePrefix"},
        {"field_id": "SpouseGivenName", "name": "SpouseGivenName"},
        {"field_id": "SpouseSurname", "name": "SpouseSurname"},
        {"field_id": "HeaderLanguage", "name": "HeaderLanguage"},
    ]}
    names = {"DocType": "Marriage", "RecordType": "Marriage",
             "SelfGivenName": "Bauduin, Léon - Alphonse - Ghislain", "SelfSurname": None,
             "SpouseNamePrefix": "Niem", "SpouseGivenName": "Adèle Marie Catherine", "SpouseSurname": "Niem",
             "_evidence": ["L'an mil huit cent septante, le deux du mois de octobre, est né à Erquelinnes Bauduin, Léon - Alphonse - Ghislain",
                           "Niem Marie Catherine Adèle"]}
    p14_042.enforce_record(names, name_spec)
    assert names["SelfSurname"] == "Bauduin" and names["SelfGivenName"] == "Léon - Alphonse - Ghislain"
    assert names["SpouseGivenName"] == "Marie Catherine Adèle"
    assert names["SpouseNamePrefix"] is None
    assert names["HeaderLanguage"] == "fr"


def test_relative_birth_day_hier_keeps_previous_day_and_registration_date():
    spec = {"p14": {}, "fields": [
        {"field_id": "SelfBirthDay", "name": "SelfBirthDay"},
        {"field_id": "SelfBirthMonth", "name": "SelfBirthMonth"},
        {"field_id": "SelfBirthYear", "name": "SelfBirthYear"},
        {"field_id": "SelfVitalDay", "name": "SelfVitalDay"},
        {"field_id": "SelfVitalMonth", "name": "SelfVitalMonth"},
        {"field_id": "SelfVitalYear", "name": "SelfVitalYear"},
    ]}
    evidence = ["L'an 1878 le huit juillet à onze heures du matin est né hier à onze heures du matin Alfred Nicolay"]
    assert p14_042.evidence_contains_date("SelfBirthDay", "7", evidence)
    record = {"_evidence": evidence, "SelfBirthDay": "7", "SelfBirthMonth": "07", "SelfBirthYear": "1878",
              "SelfVitalDay": "8", "SelfVitalMonth": "07", "SelfVitalYear": "1878"}
    p14_042.enforce_record(record, spec)
    assert record["SelfBirthDay"] == "7"
    assert record["SelfBirthMonth"] == "juil"
    assert record["SelfVitalDay"] == "8"
    assert record["SelfVitalMonth"] == "juil"


def test_given_name_order_uses_nearest_name_group_not_earlier_person():
    evidence = ("Hennuy Oscar Elie Joseph, fils de Hennuy Henri Joseph et de Roger Joséphine. "
                "Caluy Marie Sophie, fille de Gabriel Joseph et de Prulez, Zoé Joseph.")
    plain = p14_042._plain_text(evidence)
    assert p14_042._evidence_name_order(["Henri", "Joseph"], plain) == ["Henri", "Joseph"]
    assert p14_042._evidence_name_order(["Zoé", "Joseph"], plain) == ["Zoé", "Joseph"]
    assert p14_042._evidence_name_order(["Adèle", "Marie", "Catherine"], p14_042._plain_text("Niem Marie Catherine Adèle")) == ["Marie", "Catherine", "Adèle"]
