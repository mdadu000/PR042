"""P14_042 / Series 63448 (Wallonia, Belgium, civil registration) keying standard.

Project-specific rules compiled from the uploaded consolidated guideline PDFs and
applied locally (no cloud call). The project is detected from guideline text, not
from a hard-coded project name in the workflow.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

RULES_VERSION = "p14_042-v1"
PROJECT = "P14_042"
SERIES = "63448"
BATCH_PREFIXES = tuple(f"63448.IDX.{n}" for n in ("016", "018", "019", "020", "021", "023", "024"))
RESTRICTED_FIELD_IDS = ("MotherMaidenName", "Notes")
RESTRICTED_HEADERS = ("Mother Maiden Name", "Doctype")
EVENT_TYPES = ("Birth", "Marriage", "Banns", "Death")
DATA_DOCTYPES = ("Birth", "Marriage", "Banns", "Death", "Mixed")
NON_DATA_DOCTYPES = ("Content", "Miscellaneous", "UNKNOWN", "HWR Fail", "DoNotKey", "Capture",
                     "Page 2", "Bad", "Duplicate")
FINAL_FORBIDDEN_DOCTYPES = ("Content", "UNKNOWN", "HWR Fail")
DOCTYPE_VALUES = DATA_DOCTYPES + NON_DATA_DOCTYPES

NOTES_CODES = {
    "ID": "Certificat d'habitation / d'indigence (D'HABITATION, D'INDIGENCE)",
    "N": "Procès-verbal, Acte Respectueux, Acte de consentement à mariage",
    "J": "Jugement du tribunal (JUGDEMENT)",
    "A": "Adoption",
    "D": "Acte de divorce (DEVORCE)",
    "O": "Other non-traditional record (generic Notification needs confirmation if N is intended)",
}
HEADER_LANGUAGES = ("fr", "de", "du", "la")
GENDER_CONFLICTS = ("mädchen", "madchen", "madchen")

_DO_NOT_KEY_PREFIXES: list[str] = []
_CANONICAL: list[dict[str, Any]] = []
_FIELD_BY_ID: dict[str, dict[str, Any]] = {}
_PATH = Path(__file__).with_name("p14_042_data.json")


def _load_data() -> None:
    global _DO_NOT_KEY_PREFIXES, _CANONICAL, _FIELD_BY_ID
    if _CANONICAL:
        return
    data = json.loads(_PATH.read_text(encoding="utf-8"))
    _CANONICAL = data["canonical"]
    _FIELD_BY_ID = {item["field_id"]: item for item in _CANONICAL}
    _DO_NOT_KEY_PREFIXES = [str(v).lstrip("0") or "0" for v in data["do_not_key_prefixes"]]


_load_data()


def canonical_fields() -> list[dict[str, Any]]:
    return [dict(item) for item in _CANONICAL]


def field_for_id(field_id: str) -> dict[str, Any] | None:
    return _FIELD_BY_ID.get(field_id)


def field_for_label(label: str) -> dict[str, Any] | None:
    clean = label.replace("*", "").strip()
    return next((item for item in _CANONICAL if item["label"] == clean), None)


def detect(text: str) -> dict[str, Any] | None:
    """Detect the P14_042 / Series 63448 standard from uploaded guideline text."""
    if not text:
        return None
    folded = text.casefold()
    if "p14_042" in folded and "63448" in folded and (
            "canonical field map" in folded or "consolidated keying standard" in folded):
        return {
            "project": PROJECT, "series": SERIES, "rules_version": RULES_VERSION,
            "restricted_field_ids": list(RESTRICTED_FIELD_IDS),
            "restricted_headers": list(RESTRICTED_HEADERS),
            "restricted_batch_prefixes": list(BATCH_PREFIXES),
            "event_types": list(EVENT_TYPES),
            "doctype_values": list(DOCTYPE_VALUES),
            "non_data_doctypes": list(NON_DATA_DOCTYPES),
            "final_forbidden_doctypes": list(FINAL_FORBIDDEN_DOCTYPES),
            "notes_codes": dict(NOTES_CODES),
            "header_languages": list(HEADER_LANGUAGES),
            "scope_headers": {s: [f["label"] for f in _CANONICAL if s in f["scopes"]]
                              for s in ("B", "M", "D", "XM", "XN", "O")},
            "scope_counts": {s: sum(1 for f in _CANONICAL if s in f["scopes"])
                             for s in ("B", "M", "D", "XM", "XN", "O")},
            "canonical_count": len(_CANONICAL),
        }
    return None


# ---------------------------------------------------------------------------
# Batch restriction, scope and exclusions
# ---------------------------------------------------------------------------

def is_batch_restricted_eligible(series_id: str) -> bool:
    """True only for the seven approved 63448.IDX batch prefixes."""
    text = re.sub(r"\s+", "", str(series_id or "")).upper()
    if not text:
        return False
    return any(re.match(rf"^{re.escape(prefix)}(?!\d)", text) for prefix in BATCH_PREFIXES)


def scope_for_event(event_type: str | None, page_type: str = "") -> str | None:
    kind, _ = normalize_event_type(event_type)
    if not kind:
        return None
    mixed = str(page_type or "").strip().casefold() == "mixed"
    if kind == "Birth":
        return "B"
    if kind == "Death":
        return "D"
    if kind == "Marriage":
        return "XM" if mixed else "M"
    if kind == "Banns":
        return "XN" if mixed else "M"
    return None


def eligible_fields(scope: str) -> list[str]:
    return [field["field_id"] for field in _CANONICAL if scope in field["scopes"]]


def eligible_headers(scope: str) -> list[str]:
    return [field["label"] for field in _CANONICAL if scope in field["scopes"]]


def do_not_key_prefixes() -> list[str]:
    return list(_DO_NOT_KEY_PREFIXES)


def is_do_not_key(filename: str) -> bool:
    """Compare the complete numeric prefix before the first underscore, leading zeros stripped."""
    name = Path(str(filename or "")).name
    match = re.match(r"^0*(\d+)(?:_|\.|$)", name)
    if not match:
        return False
    return match.group(1) in _DO_NOT_KEY_PREFIXES or ("0" + match.group(1)) in (
        str(v) for v in _DO_NOT_KEY_PREFIXES)


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "").replace("\u2019", "'")).casefold()


def _has(text: str, *cues: str) -> bool:
    return any(re.search(cue, text) for cue in cues)


_BAPTISM_CUES = (r"\bbaptism", r"\bbatimise", r"\bbaptise", r"\bbaptismus", r"\bbaptizus", r"baptême", r"baptisé", r"\bbapteme")
_BIRTH_CUES = (r"\bnaissance", r"\baccouchee", r"\baccouchée", r"\bnatif", r"\bnatus", r"\bnata", r"\bnaquit",
               r"\borignairie", r"\bné\b", r"\bnée\b", r"\bne\b", r"\bnee\b", r"acte de naissance", r"\bes né", r"\bné\(e\)")
_BANNS_CUES = (r"publication du marriage", r"publication du mariage", r"\bbanns\b", r"trois fois",
               r"promise du marriage", r"promesse du mariage", r"futur mariage", r"promese de mariage",
               r"promesse de mariage")
_MARRIAGE_CUES = (r"\bmarriage\b", r"\bmariage\b", r"benediction du nuptial", r"bénédiction du nuptial", r"\bnupt\b",
                  r"celebration du marriage", r"célébration du mariage", r"consentement de marriage",
                  r"consentement de mariage", r"\bwedding\b", r"\bcontract\b", r"acte de mariage")
_DEATH_CUES = (r"decedé", r"décédé", r"décédée", r"decedee", r"morte de", r"\bobüt\b", r"\bobut\b", r"\bmourut\b",
               r"décès", r"\bdeces\b", r"acte de décès", r"\bdied\b")
_BURIAL_CUES = (r"sepulture", r"sépulture", r"enterre", r"inhumée", r"inhumee", r"cemetrie", r"onderree", r"onderrée",
                r"ondoye", r"inhumé")


def normalize_event_type(value: str | None) -> tuple[str | None, str | None]:
    """Map Baptism -> Birth and Burial -> Death. Returns (event_type, subtype)."""
    text = _norm(value)
    if not text:
        return None, None
    if text in ("birth", "naissance", "baptism", "baptême", "bapteme", "baptized"):
        subtype = "baptism" if _has(text, *_BAPTISM_CUES) or "bapt" in text else None
        return "Birth", subtype
    if text in ("marriage", "mariage", "wedding"):
        return "Marriage", None
    if text in ("banns", "ban", "publication"):
        return "Banns", None
    if text in ("death", "décès", "deces", "burial", "sépulture", "sepulture"):
        subtype = "burial" if _has(text, *_BURIAL_CUES) or "bur" in text or "sepul" in text else None
        return "Death", subtype
    return None, None


def classify_page(text: str) -> dict[str, Any]:
    """Run the local keyword classifier. Returns event records plus mixed flag."""
    norm = _norm(text)
    events: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(event_type: str, subtype: str | None, match: str):
        if event_type in seen:
            existing = next(e for e in events if e["event_type"] == event_type)
            if subtype and not existing.get("subtype"):
                existing["subtype"] = subtype
            return
        seen.add(event_type)
        events.append({"event_type": event_type, "subtype": subtype, "cue": match})

    def first_match(cues):
        return next((cue for cue in cues if re.search(cue, norm)), None)

    banns = first_match(_BANNS_CUES)
    if banns:
        add("Banns", None, banns)
    birth = first_match(_BIRTH_CUES)
    baptism = first_match(_BAPTISM_CUES)
    if birth or baptism:
        add("Birth", "baptism" if baptism else None, baptism or birth or "")
    marriage_text = norm
    if banns:
        marriage_text = re.sub("|".join(_BANNS_CUES), " ", norm)
    marriage = first_match(_MARRIAGE_CUES) if marriage_text else None
    if marriage and re.search(marriage, marriage_text):
        if not ("consentement" in marriage and is_standalone_consent(norm)):
            add("Marriage", None, marriage)
    if _has(norm, r"military enlistment", r"\benlistment\b", r"engagement volontaire", r"enr[oô]lement militaire"):
        add("Birth", None, "military enlistment")
    death = first_match(_DEATH_CUES)
    burial = first_match(_BURIAL_CUES)
    if death or burial:
        add("Death", "burial" if burial else None, burial or death or "")
    return {"events": events, "mixed": len(events) > 1}


def classify_event(text: str) -> dict[str, Any] | None:
    events = classify_page(text)["events"]
    return events[0] if events else None


def is_standalone_consent(text: str) -> bool:
    norm = _norm(text)
    return bool(_has(norm, r"consentement de marriage", r"consentement de mariage", r"acte de consentement")) and not bool(
        _has(norm, r"acte de mariage", r"\bcontract\b", r"célébration", r"celebration"))


def notes_code_for_text(text: str) -> str | None:
    norm = _norm(text)
    if _has(norm, r"habitation", r"indigence"):
        return "ID"
    if _has(norm, r"jugement", r"jugdement"):
        return "J"
    if _has(norm, r"adoption"):
        return "A"
    if _has(norm, r"divorce", r"devorce"):
        return "D"
    if _has(norm, r"procès-verbal", r"proces-verbal", r"acte respectueux", r"consentement"):
        return "N"
    if _has(norm, r"notification"):
        return "N"  # generic Notification needs client confirmation if N is intended
    return None


DOCTYPE_ACTIONS = {
    "Content": "Temporary: review and reclassify/rekey; no final Content records.",
    "Miscellaneous": "Only Doctype/Notes keyable, subject to batch restriction.",
    "UNKNOWN": "Temporary: review and reclassify; no final UNKNOWN records.",
    "HWR Fail": "Temporary: same as UNKNOWN; failed recognition is not proof of non-data.",
    "DoNotKey": "Filename prefix in Appendix A; exclude from indexing and review.",
    "Capture": "Non-data capture: blank/header/inventory/index/unfilled form; no keyed person fields.",
    "Page 2": "Continuation of preceding image; no new record; merge into preceding record only.",
    "Bad": "Completely illegible: no keyed fields unless some content is readable.",
    "Duplicate": "Duplicate within two images: keep the more legible (or first) scan; no new record.",
}


def doctype_action(value: str) -> str:
    return DOCTYPE_ACTIONS.get(str(value or "").strip(), "Key record fields within the event scope.")


def is_final_doctype(value: str) -> bool:
    return str(value or "").strip() not in FINAL_FORBIDDEN_DOCTYPES


def classify_doctype(text: str = "", filename: str | None = None) -> str:
    if filename and is_do_not_key(filename):
        return "DoNotKey"
    norm = _norm(text)
    if not norm.strip():
        return "UNKNOWN"
    if _has(norm, r"hwr fail", r"recognition failed", r"ocr failed"):
        return "HWR Fail"
    if _has(norm, r"colour calibration", r"color calibration", r"calibration chart", r"calibration target",
            r"resolution target", r"focus chart"):
        return "Capture"
    if _has(norm, r"^content$", r"classification uncertain", r"temporary content"):
        return "Content"
    if _has(norm, r"\binventaire\b", r"kodak gray scale", r"kodak grey scale", r"blank page", r"archival header",
            r"title page", r"cover page", r"index/list", r"unfilled form", r"no personal record", r"publication description"):
        return "Capture"
    if is_standalone_consent(norm) or _has(norm, r"miscellaneous", r"certificat d'habitation", r"certificat d'indigence",
                                  r"d'habitation", r"d'indigence", r"jugement", r"jugdement", r"adoption",
                                  r"acte de divorce", r"devorce", r"acte respectueux", r"procès-verbal",
                                  r"proces-verbal", r"notification"):
        return "Miscellaneous"
    if _has(norm, r"duplicate scan", r"duplicate image", r"\bduplicate\b"):
        return "Duplicate"
    if _has(norm, r"\bpage 2\b", r"continuation of preceding", r"continues from preceding"):
        return "Page 2"
    if _has(norm, r"completely illegible", r"illegible.*corrupt", r"unreadable.*corrupt"):
        return "Bad"
    if _has(norm, *_BIRTH_CUES, *_BAPTISM_CUES):
        return "Birth"
    if _has(norm, *_MARRIAGE_CUES, *_BANNS_CUES):
        return "Mixed" if classify_page(norm)["mixed"] else "Marriage"
    if _has(norm, *_DEATH_CUES, *_BURIAL_CUES):
        return "Death"
    return "UNKNOWN"


# ---------------------------------------------------------------------------
# Names, roles, gender, deceased, age
# ---------------------------------------------------------------------------

_TITLES = ("dr.", "dr", "mr.", "mr", "mrs.", "mrs", "m.", "mme", "mlle", "sieur", "dame")
_SUFFIXES = ("jr.", "jr", "sr.", "sr", "ii", "iii", "iv")


def split_name(raw: str) -> dict[str, str]:
    """Split prefix / given / surname / suffix. Never put prefix or suffix in a name part."""
    tokens = [t for t in str(raw or "").strip().split() if t]
    prefix, suffix = [], []
    while tokens and tokens[0].casefold() in _TITLES:
        prefix.append(tokens.pop(0))
    while tokens and tokens[-1].casefold() in _SUFFIXES:
        suffix.insert(0, tokens.pop())
    if not tokens:
        return {"prefix": " ".join(prefix), "given": "", "surname": "", "suffix": " ".join(suffix)}
    if len(tokens) == 1:
        given, surname = tokens[0], ""
    else:
        given, surname = tokens[0], " ".join(tokens[1:])
    return {"prefix": " ".join(prefix), "given": given, "surname": surname, "suffix": " ".join(suffix)}


def resolve_declarant_father(text: str, event_type: str) -> str | None:
    """Birth Q127 / Death Q149 declarant substitution for the father's name."""
    norm = _norm(text)
    kind, _ = normalize_event_type(event_type)
    if kind == "Birth" and _has(norm, r"de lui d[ée]clarant", r"de lui declarant"):
        match = re.search(r"(?:est|sont)\s+comparu\s+([^,;.\n]{2,80})", str(text), re.I)
        if match:
            return match.group(1).strip()
    if kind == "Death" and _has(norm, r"premier d[ée]clarant", r"premier declarant"):
        match = re.search(r"(?:sout|sont|est)\s+comparu\s+([^,;.\n]{2,80})", str(text), re.I)
        if match:
            return match.group(1).strip()
    return None


_MAIDEN_MARKERS = (r"\bmaiden\b", r"\bborn\b", r"\bgebornen\b", r"\bn[ée]e\b", r"\bnee\b")


def has_maiden_marker(text: str) -> bool:
    return _has(_norm(text), *_MAIDEN_MARKERS)


def apply_maiden_rule(surname_value: str, text: str) -> tuple[str | None, str]:
    """Return (maiden_name, surname). Without a marker the value stays Mother Surname."""
    if not surname_value:
        return None, ""
    if has_maiden_marker(text):
        return surname_value, ""
    return None, surname_value


def last_spouse(text: str) -> str | None:
    """Death records with several spouses: key only the last one."""
    pattern = (r"(?i:[ée]pou[se]?|espou[se]?|veuf|veuve)\s+de\s+"
               r"([^\s,;.(]+(?:\s+(?!(?i:et|puis|ou|en|de|du|des|[ée]pou[se]?|espou[se]?|veuf|veuve)\b)[^\s,;.(]+){0,2})")
    names = [m.strip() for m in re.findall(pattern, str(text)) if m.strip()]
    if not names:
        return None
    return names[-1]


_GENDER_MAP = {
    "male": "M", "fils": "M", "espoux": "M", "époux": "M", "epoux": "M", "masculin": "M", "veuf": "M",
    "männlich": "M", "mannlich": "M", "knabe": "M",
    "female": "F", "fille": "F", "espouse": "F", "épouse": "F", "epouse": "F", "feminin": "F",
    "féminin": "F", "femme": "F", "veuve": "F", "weiblich": "F", "femelle": "F",
}


def map_gender(value: str, surrounding_text: str = "") -> dict[str, Any]:
    """Map explicit gender words to M/F. Conflicting Mädchen/W evidence is flagged, never guessed."""
    raw_value = str(value or "").strip()
    if raw_value.upper() in ("M", "F"):
        return {"value": raw_value.upper(), "flag": None}
    text = _norm(value or surrounding_text)
    if not text:
        return {"value": None, "flag": None}
    raw_match = next((conflict for conflict in ("mädchen", "madchen") if conflict in text), None)
    if raw_match:
        return {"value": None, "flag": "gender_conflict", "raw": raw_match}
    hits = []
    for word, code in _GENDER_MAP.items():
        if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text):
            hits.append(code)
    unique = list(dict.fromkeys(hits))
    if len(unique) == 1:
        return {"value": unique[0], "flag": None}
    if len(unique) > 1:
        return {"value": None, "flag": "gender_conflict"}
    return {"value": None, "flag": None}


_DECEASED_WORDS = r"(?:d[ée]c[ée]d[ée]e?|decede|d[ée]funt[e]?|defunt[e]?|mort[e]?|died|dead|deceased)"


def deceased_flags(text: str) -> dict[str, str]:
    """Return Y/blank for the five deceased flag fields. Never N; never infer from age."""
    norm = _norm(text)
    result = {"father": "", "mother": "", "spouse": "", "spouse_father": "", "spouse_mother": ""}
    plural_parents = bool(re.search(r"(?:d[ée]funts|defunts)", norm)) and bool(
        re.search(r"p[èe]re|père|m[èe]re|mere|parents|parent", norm))
    if plural_parents:
        result["father"] = "Y"
        result["mother"] = "Y"

    def near(relation_cues: str, death_cues: str = _DECEASED_WORDS, window: int = 60) -> bool:
        for match in re.finditer(relation_cues, norm):
            start, end = max(0, match.start() - window), min(len(norm), match.end() + window)
            window_text = norm[start:end]
            if re.search(r"\bvivante?s?\b", window_text):
                continue
            if re.search(death_cues, window_text):
                return True
        return False

    if not result["father"] and near(r"p[èe]re|pere|father|pater"):
        result["father"] = "Y"
    if not result["mother"] and near(r"m[èe]re|mere|mother|mater"):
        result["mother"] = "Y"
    if near(r"(?:belle?[- ]m[èe]re|spouse mother|mother[- ]in[- ]law)"):
        result["spouse_mother"] = "Y"
    if near(r"(?:beau[- ]p[èe]re|spouse father|father[- ]in[- ]law)"):
        result["spouse_father"] = "Y"
    if re.search(r"\b(?:veuf|veuve)\b", norm) or near(r"[ée]pou[se]?|espou[se]?|spouse|husband|wife"):
        # Only mark spouse when a spouse death word or the primary person's veuf/veuve is present.
        if re.search(r"\b(?:veuf|veuve)\b", norm) or near(r"[ée]pou[se]?|espou[se]?|spouse|husband|wife"):
            result["spouse"] = "Y"
    return result


def age_as_seen(value: Any) -> str:
    """Key age exactly as seen: number, words, unit or compound. Never convert or calculate."""
    if value is None:
        return ""
    return str(value).strip()


# ---------------------------------------------------------------------------
# Dates, places, entry number, header language
# ---------------------------------------------------------------------------

MONTH_WORDS = ("janv", "jan", "févr", "fevr", "fév", "fev", "mars", "avr", "mai", "juin", "juil", "août", "aout",
               "sept", "oct", "nov", "déc", "dec", "janvier", "février", "fevrier", "avril", "juillet",
               "septembre", "octobre", "novembre", "décembre", "decembre", "7bre", "8bre", "9bre", "xbre", "10bre")
REPUBLICAN_MONTHS = ("vendémiaire", "brumaire", "frimaire", "nivôse", "pluviôse", "ventôse", "germinal",
                     "floréal", "prairial", "messidor", "thermidor", "fructidor", "vendemiaire", "nivose",
                     "pluviose", "floreal")

# French month abbreviations (the guideline: key the month as an abbreviation from the dictionary;
# numeric source months stay as seen).
MONTH_ABBREVIATIONS = {
    "01": "janv", "02": "févr", "03": "mars", "04": "avr", "05": "mai", "06": "juin",
    "07": "juil", "08": "août", "09": "sept", "10": "oct", "11": "nov", "12": "déc",
}
_MONTH_NUMBERS = {value: key for key, value in MONTH_ABBREVIATIONS.items()}

_DEFAULT_MONTH_NUMBERS = {
    "janvier": "janv", "janv": "janv", "jan": "janv", "jenvier": "janv",
    "fevrier": "févr", "février": "févr", "fevr": "févr", "févr": "févr", "fev": "févr", "fév": "févr",
    "feb": "févr", "febr": "févr",
    "mars": "mars",
    "avril": "avr", "avr": "avr",
    "mai": "mai",
    "juin": "juin",
    "juillet": "juil", "juil": "juil",
    "aout": "août", "août": "août",
    "septembre": "sept", "sept": "sept", "septbre": "sept", "7bre": "sept", "7b": "sept",
    "octobre": "oct", "oct": "oct", "8bre": "oct", "8b": "oct",
    "novembre": "nov", "nov": "nov", "9bre": "nov", "9b": "nov",
    "decembre": "déc", "décembre": "déc", "dec": "déc", "déc": "déc", "xbre": "déc", "10bre": "déc",
}

_UNIT_WORDS = {
    "zero": 0, "un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "cing": 5, "cinque": 5,
    "six": 6, "sept": 7, "huit": 8, "neuf": 9, "dix": 10, "onze": 11, "douze": 12, "treize": 13,
    "quatorze": 14, "quinze": 15, "seize": 16,
}
_TENS_WORDS = {
    "vingt": 20, "vingts": 20, "trente": 30, "quarante": 40, "cinquante": 50, "soixante": 60,
    "septante": 70, "octante": 80, "nonante": 90, "nonaute": 90, "nouante": 90,
}
_ORDINAL_MAP = {
    "premier": "un", "premiere": "un", "second": "deux", "seconde": "deux", "deuxieme": "deux",
    "troisieme": "trois", "quatrieme": "quatre", "cinquieme": "cinq", "cinqième": "cinq",
    "sixieme": "six", "septieme": "sept", "huitieme": "huit", "neuvieme": "neuf", "dixieme": "dix",
    "onzieme": "onze", "douzieme": "douze", "treizieme": "treize", "quatorzieme": "quatorze",
    "quinzieme": "quinze", "seizieme": "seize", "dixseptieme": "dix sept", "dixhuitieme": "dix huit",
    "dixneuvieme": "dix neuf", "vingtieme": "vingt", "vingtunieme": "vingt un", "vingtdeuxieme": "vingt deux",
    "vingttroisieme": "vingt trois", "vingtquatrieme": "vingt quatre", "vingtcinquieme": "vingt cinq",
    "vingtsixieme": "vingt six", "vingtseptieme": "vingt sept", "vingthuitieme": "vingt huit",
    "vingtneuvieme": "vingt neuf", "trentieme": "trente", "trenteetunieme": "trente et un",
    "quarantieme": "quarante", "cinquantieme": "cinquante", "soixantieme": "soixante",
}
_NUMBER_WORD_TOKENS = (set(_UNIT_WORDS) | set(_TENS_WORDS) | set(_ORDINAL_MAP)
                       | {"et", "mil", "mille", "cent", "cents", "quatre", "vingts"})
_REPUBLICAN_KEYS = {re.sub(r"[^a-z]", "", m) for m in REPUBLICAN_MONTHS}


def _plain_text(value: Any) -> str:
    import unicodedata
    text = unicodedata.normalize("NFKD", str(value or "").replace("\u2019", "'"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", text.casefold()).strip()


def _plain_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", _plain_text(value))


_PLAIN_MONTH_LOOKUP = {_plain_key(k): v for k, v in _DEFAULT_MONTH_NUMBERS.items()}


def _month_lookup(month_dictionary: dict[str, str] | None = None) -> dict[str, str]:
    mapping = dict(_PLAIN_MONTH_LOOKUP)
    path = Path(__file__).resolve().parents[2] / "projects" / PROJECT / "dictionaries" / "Dict_STND_French_Month_Key.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            mapping.update({_plain_key(k): str(v) for k, v in data.items()})
    except (OSError, ValueError):
        pass
    if month_dictionary:
        mapping.update({_plain_key(k): str(v) for k, v in month_dictionary.items()})
    return mapping


def _month_number(value: Any, month_dictionary: dict[str, str] | None = None) -> str:
    """Resolve a month token (French word/abbrev or numeric) to 01-12 for comparisons."""
    raw = str(value if value is not None else "").strip()
    if not raw:
        return ""
    if re.fullmatch(r"\d{1,2}", raw):
        number = int(raw)
        return f"{number:02d}" if 1 <= number <= 13 else ""
    mapping = _month_lookup(month_dictionary)
    key = _plain_key(raw)
    target = mapping.get(key)
    if target is None:
        return ""
    if re.fullmatch(r"\d{1,2}", str(target)):
        number = int(target)
        return f"{number:02d}" if 1 <= number <= 13 else ""
    return _MONTH_NUMBERS.get(str(target), "")


def french_number_to_int(text: Any) -> int | None:
    """Convert a French cardinal/ordinal phrase (including Belgian septante/nonante) to an integer."""
    if isinstance(text, bool) or text is None:
        return None
    if isinstance(text, (int, float)):
        return int(text)
    raw = _plain_text(text).replace("-", " ")
    raw = re.sub(r"\b(\d+)\s*(?:er|ere|eme|iemes?)\b", r"\1", raw)
    tokens = re.findall(r"\d+[a-z]*|[a-z]+", raw)
    if not tokens:
        return None
    if any(t.isdigit() for t in tokens) and any(t.isalpha() for t in tokens):
        return None
    expanded: list[str] = []
    for token in tokens:
        expanded.extend(_ORDINAL_MAP.get(token, token).split())
    tokens = expanded
    total = 0
    current = 0
    seen = False
    i = 0
    while i < len(tokens):
        token = tokens[i]
        if token == "et":
            i += 1
            continue
        if token in ("mil", "mille"):
            total += (current or 1) * 1000
            current = 0
            seen = True
            i += 1
            continue
        if token in ("cent", "cents"):
            current = (current or 1) * 100
            seen = True
            i += 1
            continue
        if token == "quatre" and i + 1 < len(tokens) and tokens[i + 1] in ("vingt", "vingts"):
            current += 80
            seen = True
            i += 2
            continue
        if token in _UNIT_WORDS:
            current += _UNIT_WORDS[token]
            seen = True
            i += 1
            continue
        if token in _TENS_WORDS:
            current += _TENS_WORDS[token]
            seen = True
            i += 1
            continue
        if token.isdigit():
            current += int(token)
            seen = True
            i += 1
            continue
        return None
    return total + current if seen else None


def _numbers_in_text(text: str) -> set[int]:
    """Numbers written in one text fragment; punctuation separates unrelated dates."""
    values: set[int] = set()
    for chunk in re.split(r"[,;.!?():/|]+", _plain_text(text).replace("-", " ")):
        tokens = re.findall(r"\d+[a-z]*|[a-z]+", chunk)
        groups: list[list[str]] = []
        current: list[str] = []
        for token in tokens:
            if token == "et" and not current:
                continue
            if re.fullmatch(r"\d+[a-z]*", token):
                number_token = re.sub(r"^(.*\d{1,4})(?:er|ere|eme|iemes?)$", r"\1", token)
                current.append(number_token)
            elif token in _NUMBER_WORD_TOKENS:
                current.append(token)
            else:
                while current and current[-1] == "et":
                    current.pop()
                if current:
                    groups.append(current)
                current = []
        while current and current[-1] == "et":
            current.pop()
        if current:
            groups.append(current)
        for group in groups:
            value = french_number_to_int(" ".join(group))
            if value is not None:
                values.add(value)
    return values


def _evidence_string(evidence: Any) -> str:
    if isinstance(evidence, (list, tuple)):
        return " | ".join(str(item) for item in evidence if item is not None)
    return str(evidence or "")


def _numbers_in_evidence(evidence: Any) -> set[int]:
    return _numbers_in_text(_evidence_string(evidence))


def _evidence_years(evidence: Any) -> set[int]:
    return {value for value in _numbers_in_evidence(evidence) if 1500 <= value <= 2100}


def normalize_day_value(value: Any) -> tuple[str, list[str]]:
    raw = str(value if value is not None else "").strip()
    if not raw:
        return "", []
    if re.fullmatch(r"\d{1,2}", raw):
        number = int(raw)
        return (raw, []) if 1 <= number <= 31 else (raw, ["invalid_day"])
    clean = re.sub(r"^(?:le|la|ler)\s+", "", _plain_text(raw))
    number = french_number_to_int(clean)
    if number is not None and 1 <= number <= 31:
        return str(number), []
    return raw, ["unparseable_day"]


def normalize_month_value(value: Any, month_dictionary: dict[str, str] | None = None) -> tuple[str, list[str]]:
    raw = str(value if value is not None else "").strip()
    if not raw:
        return "", []
    if re.fullmatch(r"\d{1,2}", raw):
        number = int(raw)
        return (raw, []) if 1 <= number <= 13 else (raw, ["invalid_month"])
    key = _plain_key(raw)
    if key in _REPUBLICAN_KEYS:
        return raw, ["republican_month_kept"]
    mapping = _month_lookup(month_dictionary)
    if key in mapping:
        target = mapping[key]
        # Custom dictionaries may still supply a number; default/dictionary output is the French abbreviation.
        if re.fullmatch(r"\d{1,2}", str(target)):
            number = int(target)
            if 1 <= number <= 13 and not month_dictionary:
                return MONTH_ABBREVIATIONS.get(f"{number:02d}", str(target)), []
        return str(target), []
    return raw, ["unknown_month"]


def normalize_year_value(value: Any, evidence: Any = None) -> tuple[str, list[str]]:
    raw = str(value if value is not None else "").strip()
    if not raw:
        return "", []
    if re.fullmatch(r"\d{1,4}", raw):
        return raw, []
    plain = _plain_text(raw)
    if re.search(r"\ban\b", plain) and re.search(r"\b[ivxlcdm]+\b", plain):
        return raw, []
    clean = re.sub(r"^(?:l\s+an|en\s+l\s+an|an)\s+", "", plain).replace("-", " ")
    number = french_number_to_int(clean)
    if number is None:
        return raw, ["unparseable_year"]
    if number >= 1000:
        return str(number), []
    for year in sorted(_evidence_years(evidence), reverse=True):
        if year % 1000 == number or (number < 100 and year % 100 == number):
            return str(year), []
    if 800 <= number <= 999 and re.search(r"\bcent\b", clean):
        return str(number + 1000), []
    return raw, ["ambiguous_year"]


def parse_date_components(text: str, month_dictionary: dict[str, str] | None = None) -> dict[str, Any]:
    """Read D-M-Y or Y-D-M. Keep Republican dates in the same components, never convert."""
    flags: list[str] = []
    raw = str(text or "")
    cleaned = re.sub(r"\b(?:[àa]\s+)?\d{1,2}\s*(?:heures?|h)\b(?:\s*\d{1,2})?", " ", raw, flags=re.I)
    cleaned = re.sub(r"\b(?:at\s+)?\d{1,2}\s*(?:o'clock|hours?)\b", " ", cleaned, flags=re.I)
    norm = cleaned.strip()
    result = {"day": "", "month": "", "year": "", "flags": flags}
    if not norm:
        return result
    plain = _plain_text(norm)
    month_dict = _month_lookup(month_dictionary)
    republican = re.search(
        r"\b(\d{1,2})\s+(" + "|".join(re.escape(m) for m in REPUBLICAN_MONTHS) + r")\s+(an\s+[ivxlcdm]+)\b",
        norm, re.I)
    if not republican:
        republican = re.search(
            r"\b(\d{1,2})\s+(" + "|".join(re.escape(m) for m in REPUBLICAN_MONTHS) + r")\s+([ivxlcdm]+)\b", norm, re.I)
    if republican:
        result["day"], result["month"], result["year"] = republican.group(1), republican.group(2), republican.group(3)
        flags.append("republican_kept")
        return result
    nums = re.findall(r"\b(\d{1,4})\b", norm)
    if len(nums) >= 3:
        first, second, third = nums[0], nums[1], nums[2]
        if len(first) == 4:
            result["year"], result["day"], result["month"] = first, second, third
            flags.append("year_day_month")
        else:
            result["day"], result["month"], result["year"] = first, second, third
            flags.append("day_month_year")
        return result
    year = re.search(r"\b(\d{4})\b", norm)
    if not year:
        evidence_years = sorted(_evidence_years(norm))
        year_value = str(evidence_years[0]) if len(evidence_years) == 1 else ""
    else:
        year_value = year.group(1)
    month_token = next((token for token in re.findall(r"\d+[a-z]*|[a-z]+", plain)
                        if not token.isdigit() and _plain_key(token) in month_dict), None)
    if year_value:
        result["year"] = year_value
    if month_token:
        result["month"] = month_dict[_plain_key(month_token)]
    else:
        tokens = [t for t in re.findall(r"[A-Za-zÀ-ÿ]+", norm)
                  if t.casefold() not in ("le", "la", "de", "en", "an", "l")]
        if tokens and not re.search(r"\b(" + "|".join(REPUBLICAN_MONTHS) + r")\b", plain):
            result["month"] = tokens[0]
            flags.append("unknown_month")
            flags.append("raw_month_preserved")
    day_match = re.search(r"\b(?:le\s+|l\s*'?an\s+\S+\s+)?(\d{1,2})\b", plain)
    day_value = day_match.group(1) if day_match else ""
    if not day_value:
        day_words = re.search(r"\ble\s+([a-z0-9 -]+?)(?=\s+(?:du\s+mois\s+de|de|d\s)?\s*(?:" +
                              "|".join(re.escape(k) for k in month_dict) + r")\b)", plain)
        if not day_words:
            day_words = re.search(r"\ble\s+([a-z-]+(?:\s+(?:et\s+)?[a-z-]+){0,3})", plain)
        if day_words:
            candidate = day_words.group(1)
            words = candidate.split()
            for length in range(len(words), 0, -1):
                number = french_number_to_int(" ".join(words[:length]))
                if number is not None and 1 <= number <= 31:
                    day_value = str(number)
                    break
    if not day_value:
        before = re.search(r"(.+?)\s+(?:du\s+mois\s+de\s+|de\s+|d\s*)?(" +
                           "|".join(re.escape(k) for k in month_dict) + r")\b", plain)
        if before:
            words = re.findall(r"[a-z0-9]+", before.group(1))
            for length in range(min(len(words), 6), 0, -1):
                number = french_number_to_int(" ".join(words[-length:]))
                if number is not None and 1 <= number <= 31:
                    day_value = str(number)
                    break
    if day_value:
        result["day"] = day_value
    return result


_DATE_TOKEN_RE = re.compile(r"[a-z]+|\d+[a-z]*|[,;:.!?()|/]")
_DATE_BOUNDARY_RE = re.compile(
    r"\b(?:delivre\w*|delivr\w*|expedition\w*|dresse\w*|enregistr\w*|transcrit\w*|publie\w*|copie)\b")
_DATE_EVENT_CUES = {
    "birth": re.compile(r"\b(?:naissance|ne|nee|nes|naquis|naquit|fils|fille)\b"),
    "death": re.compile(r"\b(?:decede\w*|deces|mort\w*|decedee)\b"),
    "marriage": re.compile(r"\b(?:mariage|marier?\w*|epous\w*|unis?|uni)\b"),
    "banns": re.compile(r"\b(?:banns|publication\w*|promesse|promese)\b"),
    "registration": re.compile(r"\b(?:delivre\w*|delivr\w*|expedition\w*|dresse\w*|enregistr\w*|transcrit\w*|publie\w*)\b"),
}


def _plain_tokens_with_positions(plain: str) -> list[tuple[str, int, int]]:
    return [(m.group(0), m.start(), m.end()) for m in _DATE_TOKEN_RE.finditer(plain)]


def _number_expressions(plain: str) -> list[dict[str, Any]]:
    """Day-scale and year-scale number expressions with character positions."""
    tokens = _plain_tokens_with_positions(plain)
    groups: list[dict[str, Any]] = []
    current: list[str] = []
    start = end = 0
    last_was_digit = False

    def flush() -> None:
        nonlocal current, start, end, last_was_digit
        if current:
            value = french_number_to_int(" ".join(current))
            if value is not None:
                groups.append({"tokens": list(current), "value": value, "start": start, "end": end})
        current = []
        start = end = 0
        last_was_digit = False

    for token, token_start, token_end in tokens:
        if re.fullmatch(r"\d+[a-z]*", token):
            if current and last_was_digit:
                flush()
            if not current:
                start = token_start
            current.append(token)
            end = token_end
            last_was_digit = True
        elif token in _NUMBER_WORD_TOKENS:
            if token == "et" and not current:
                continue
            if not current:
                start = token_start
            current.append(token)
            end = token_end
            last_was_digit = False
        else:
            flush()
    flush()
    return groups


def extract_evidence_dates(evidence: Any) -> list[dict[str, Any]]:
    """Find complete French dates (day, French month, year) in the quoted evidence."""
    raw_text = _evidence_string(evidence)
    plain = _plain_text(raw_text)
    if not plain:
        return []
    month_lookup = _month_lookup()
    month_pattern = "|".join(re.escape(key) for key in sorted(month_lookup, key=len, reverse=True))
    republican_pattern = "|".join(re.escape(_plain_key(m)) for m in REPUBLICAN_MONTHS)
    month_re = re.compile(rf"(?<![a-z0-9])({month_pattern}|{republican_pattern})(?![a-z0-9])")
    months = []
    for match in month_re.finditer(plain):
        token = match.group(1)
        key = _plain_key(token)
        # "sept" inside compound numbers (dix-sept, nonante-sept) is a number, never a month.
        if key == "sept" and re.search(
                r"(?:dix|vingt|trente|quarante|cinquante|soixante|septante|octante|nonante|cent|mil)[\s-]+$",
                plain[:match.start()]):
            continue
        if key in _REPUBLICAN_KEYS:
            canonical = token
        else:
            canonical = month_lookup.get(key, token)
        months.append({"start": match.start(), "end": match.end(), "month": canonical})
    if not months:
        return []

    expressions = _number_expressions(plain)
    day_candidates = [{"value": str(expr["value"]), "start": expr["start"], "end": expr["end"]}
                      for expr in expressions if 1 <= expr["value"] <= 31]
    year_candidates = []
    for expr in expressions:
        if 1500 <= expr["value"] <= 2100:
            year_candidates.append({"value": str(expr["value"]), "start": expr["start"], "end": expr["end"]})
    for match in re.finditer(r"(?<!\d)(\d{4})(?!\d)", plain):
        value = int(match.group(1))
        if 1500 <= value <= 2100:
            if not any(item["value"] == str(value) and item["start"] <= match.start() <= item["end"]
                       for item in year_candidates):
                year_candidates.append({"value": str(value), "start": match.start(), "end": match.end()})

    month_starts = [item["start"] for item in months]
    candidates: list[dict[str, Any]] = []

    def has_other_month(start: int, end: int, skip: int) -> bool:
        return any(position != skip and start <= position < end for position in month_starts)

    # Numeric dates: 03-05-1842, 03/05/1842, 1842-05-03, 10 12 1815.
    used_spans: list[tuple[int, int]] = []
    numeric_patterns = [
        (re.compile(r"(?<!\d)(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})(?!\d)"), "dmy"),
        (re.compile(r"(?<!\d)(\d{4})[/.-](\d{1,2})[/.-](\d{1,2})(?!\d)"), "ymd"),
        (re.compile(r"(?<!\d)(\d{1,2})\s+(\d{1,2})\s+(\d{4})(?!\d)"), "dmy"),
    ]
    for pattern, order in numeric_patterns:
        for match in pattern.finditer(plain):
            if order == "dmy":
                day, month, year = match.group(1), match.group(2), match.group(3)
            else:
                year, month, day = match.group(1), match.group(2), match.group(3)
            if not (1 <= int(day) <= 31 and 1 <= int(month) <= 13 and 1500 <= int(year) <= 2100):
                continue
            candidates.append({"day": day, "month": month, "year": year, "start": match.start(), "end": match.end()})
            used_spans.append((match.start(), match.end()))

    for index, month in enumerate(months):
        m_start, m_end = month["start"], month["end"]
        month_number = _month_number(month["month"])
        if any(start <= m_start < end for start, end in used_spans):
            continue
        # Day: nearest expression before the month, otherwise shortly after it.
        day_value = ""
        day_start = day_end = None
        before_days = [item for item in day_candidates
                       if item["end"] <= m_start and m_start - item["end"] <= 80
                       and not has_other_month(item["end"], m_start, index)]
        if before_days:
            chosen = max(before_days, key=lambda item: item["end"])
            day_value, day_start, day_end = chosen["value"], chosen["start"], chosen["end"]
        else:
            after_days = [item for item in day_candidates
                          if item["start"] >= m_end and item["start"] - m_end <= 20
                          and not has_other_month(m_end, item["start"], index)]
            if after_days:
                chosen = min(after_days, key=lambda item: item["start"])
                day_value, day_start, day_end = chosen["value"], chosen["start"], chosen["end"]

        # Year: nearest valid expression before or after the month, never across another date or delivery boundary.
        year_value = ""
        year_start = year_end = None
        options: list[tuple[int, str, int, int]] = []
        for item in year_candidates:
            if item["end"] <= m_start:
                gap = plain[item["end"]:m_start]
                if m_start - item["end"] <= 160 and not has_other_month(item["end"], m_start, index) \
                        and not _DATE_BOUNDARY_RE.search(gap):
                    options.append((m_start - item["end"], item["value"], item["start"], item["end"]))
            elif item["start"] >= m_end:
                gap = plain[m_end:item["start"]]
                if item["start"] - m_end <= 120 and not has_other_month(m_end, item["start"], index) \
                        and not _DATE_BOUNDARY_RE.search(gap):
                    options.append((item["start"] - m_end, item["value"], item["start"], item["end"]))
        if options:
            _, year_value, year_start, year_end = min(options, key=lambda item: item[0])
        if not day_value and not year_value and not month_number:
            continue
        starts = [value for value in (day_start, m_start, year_start) if value is not None]
        ends = [value for value in (day_end, m_end, year_end) if value is not None]
        candidates.append({
            "day": day_value, "month": month["month"], "year": year_value,
            "start": min(starts), "end": max(ends), "month_position": index,
        })

    # Attach context cues and deduplicate identical dates.
    seen: set[tuple[str, str, str]] = set()
    result: list[dict[str, Any]] = []
    for candidate in sorted(candidates, key=lambda item: item["start"]):
        canonical_month = _month_number(candidate["month"]) or candidate["month"]
        key = (candidate["day"], canonical_month, candidate["year"])
        if key in seen:
            continue
        seen.add(key)
        snippet_plain = plain[max(0, candidate["start"] - 110):min(len(plain), candidate["end"] + 90)]
        cues = {name for name, pattern in _DATE_EVENT_CUES.items() if pattern.search(snippet_plain)}
        candidate["cues"] = cues
        candidate["month_number"] = canonical_month
        result.append(candidate)
    return result


def _reconcile_record_dates(record: dict[str, Any], spec: dict[str, Any], evidence: Any,
                            scope: str | None, non_data: bool, allowed: set[str]) -> dict[str, str]:
    """Use complete dates quoted in evidence to correct misread/missing date components."""
    if non_data:
        return {}
    candidates = extract_evidence_dates(evidence)
    if not candidates:
        return {}
    groups: dict[str, dict[str, dict[str, Any]]] = {}
    for field in spec.get("fields", []):
        field_id = field.get("field_id") or field.get("name")
        match = re.fullmatch(r"(.+?)(Day|Month|Year)", str(field_id))
        if not match or field_id in RESTRICTED_FIELD_IDS:
            continue
        if scope is not None and field_id not in allowed:
            continue
        groups.setdefault(match.group(1), {})[match.group(2)] = field
    plan: dict[str, str] = {}
    evidence_text = _evidence_string(evidence)
    for prefix, parts in groups.items():
        values: dict[str, Any] = {}
        normalized: dict[str, str] = {}
        flags: dict[str, list[str]] = {}
        for part, field in parts.items():
            value = record.get(field["name"])
            if part == "Day":
                normalized[part], flags[part] = normalize_day_value(value)
            elif part == "Month":
                normalized[part], flags[part] = normalize_month_value(value)
            else:
                normalized[part], flags[part] = normalize_year_value(value, evidence)
            values[part] = value
        current_day = normalized.get("Day", "")
        current_month = normalized.get("Month", "")
        current_year = normalized.get("Year", "")
        if not (current_day or current_month or current_year):
            continue
        current_month_no = _month_number(current_month)

        preferred_cue = None
        if "Vital" in prefix:
            preferred_cue = "registration"
        elif "Banns" in prefix:
            preferred_cue = "banns"
        elif "Birth" in prefix:
            preferred_cue = "birth"
        elif "Marriage" in prefix:
            preferred_cue = "marriage"
        elif "Death" in prefix:
            preferred_cue = "death"

        pool = list(candidates)

        def same_number(left: Any, right: Any) -> bool:
            try:
                return str(int(str(left).strip())) == str(int(str(right).strip()))
            except (TypeError, ValueError):
                return False

        def score(candidate: dict[str, Any]) -> int:
            points = 0
            if current_month_no and candidate.get("month_number") == current_month_no:
                points += 5
            if current_day and candidate.get("day") and same_number(candidate["day"], current_day):
                points += 3
            if current_year and candidate.get("year") and candidate["year"] == current_year:
                points += 5
            if preferred_cue and preferred_cue in candidate["cues"]:
                points += 4
            # Prefer candidates that are not just delivery dates for vital-event groups.
            if preferred_cue != "registration" and preferred_cue and "registration" in candidate["cues"] \
                    and not (candidate["cues"] & ({preferred_cue} | {c for c in ("birth", "marriage", "banns", "death") if c != "registration"})):
                points -= 3
            # On the other hand, a non-registration date is not a registration date.
            if preferred_cue == "registration" and "registration" not in candidate["cues"]:
                points -= 5
            return points

        if not any((current_day, current_month, current_year)):
            if not preferred_cue:
                continue
            cued = [candidate for candidate in pool if preferred_cue in candidate["cues"]]
            if not cued:
                continue
            candidate_matches_any = True
            best = cued[0]
        else:
            best = max(pool, key=score)
            candidate_matches_any = (
                (current_month_no and best.get("month_number") == current_month_no)
                or (current_day and best.get("day") and same_number(best["day"], current_day))
                or (current_year and best.get("year") == current_year)
            )
        if not candidate_matches_any:
            continue

        # Month: use French abbreviation from written months; keep numeric source months as seen.
        if "Month" in parts and best.get("month") and best.get("month_number"):
            current_supported = bool(current_month_no) and evidence_contains_date(
                parts["Month"].get("field_id") or parts["Month"]["name"], current_month, evidence, values.get("Month"))
            month_candidate = str(best["month"])
            if best.get("month_number") and not re.fullmatch(r"\d{1,2}", month_candidate):
                # Convert old numeric output to the French month abbreviation when the source month is written.
                if not current_supported or current_month != month_candidate:
                    if current_month_no == best.get("month_number") or not current_month_no:
                        plan[parts["Month"].get("field_id") or parts["Month"]["name"]] = month_candidate
            elif not current_month:
                plan[parts["Month"].get("field_id") or parts["Month"]["name"]] = month_candidate

        if "Day" in parts and best.get("day"):
            field_id = parts["Day"].get("field_id") or parts["Day"]["name"]
            day_supported = bool(current_day) and evidence_contains_date(field_id, current_day, evidence, values.get("Day"))
            day_invalid = any(flag in ("unparseable_day", "invalid_day") for flag in flags.get("Day", []))
            if not current_day or day_invalid or not day_supported:
                normalized_day = str(int(best["day"]))
                if current_day != normalized_day or not current_day or day_invalid or not day_supported:
                    plan[field_id] = normalized_day

        if "Year" in parts and best.get("year"):
            field_id = parts["Year"].get("field_id") or parts["Year"]["name"]
            year_tokens = _numbers_in_evidence(evidence)
            current_year_supported = bool(current_year) and (
                (current_year.isdigit() and int(current_year) in year_tokens)
                or evidence_contains_date(field_id, current_year, evidence, values.get("Year")))
            if not current_year or not current_year_supported or (
                    current_year != best["year"] and int(best["year"]) in year_tokens and not current_year_supported):
                if current_year != best["year"]:
                    plan[field_id] = best["year"]
    return plan


def evidence_contains_number(value: Any, evidence: Any) -> bool:
    try:
        target = int(str(value).strip())
    except (TypeError, ValueError):
        return False
    text = _evidence_string(evidence)
    if not text.strip():
        return True
    if re.search(rf"(?<!\d){target}(?!\d)", text):
        return True
    return target in _numbers_in_evidence(evidence)


def evidence_contains_date(field_id: str, value: Any, evidence: Any, raw_value: Any = None) -> bool:
    if value is None:
        return True
    text = _evidence_string(evidence)
    if not text.strip():
        return True
    plain = _plain_text(text)
    value_text = str(value).strip()

    def matches(needle: Any) -> bool:
        needle_plain = _plain_text(needle)
        if not needle_plain:
            return False
        if needle_plain in plain:
            return True
        needle_key = _plain_key(needle)
        return bool(needle_key) and needle_key in _plain_key(text)

    if matches(value_text) or (raw_value is not None and matches(raw_value)):
        return True
    if field_id.endswith("Month"):
        target_month = _month_number(value_text)
        for token in re.findall(r"\d+[a-z]*|[a-z]+", plain):
            mapped, flags = normalize_month_value(token)
            if not flags and mapped == value_text:
                return True
            if target_month and not flags and _month_number(mapped) == target_month:
                return True
            if target_month and re.fullmatch(r"\d{1,2}", token) and f"{int(token):02d}" == target_month:
                return True
        if target_month:
            for candidate in extract_evidence_dates(evidence):
                if candidate.get("month_number") == target_month:
                    return True
        return False
    try:
        target = int(value_text)
    except ValueError:
        return True
    if field_id.endswith("Day") and re.search(r"\b(?:hier|veille)\b", plain):
        for candidate in extract_evidence_dates(evidence):
            try:
                candidate_day = int(candidate.get("day") or 0)
            except (TypeError, ValueError):
                continue
            if candidate_day > 1 and target == candidate_day - 1:
                return True
    if field_id.endswith("Year") and target >= 1000 and target in _evidence_years(evidence):
        return True
    return target in _numbers_in_evidence(evidence)


_STREET_WORDS = r"(?:rue|avenue|boulevard|place|chemin|impasse|straat|strasse|straße|street|road|all[ée]e|quai|square)"


def clean_place(value: str) -> str:
    """Keep communes/villes only: no street addresses, omit parenthetical département."""
    if value is None:
        return ""
    text = re.sub(r"\([^)]*\)", " ", str(value)).strip()
    if not text:
        return ""
    parts = [part.strip() for part in re.split(r"[,;]", text) if part.strip()]
    kept = []
    for part in parts:
        if re.search(_STREET_WORDS, part, re.I) or re.match(r"^\d+\s", part) or re.search(r"\b\d+[a-z]?\b", part):
            continue
        kept.append(part)
    if not kept:
        # Street address with no separate city segment: try text after the known street pattern.
        cleaned = re.sub(rf"^\s*\d*\s*{_STREET_WORDS}\b[^,]*?(?=\s+[A-ZÀ-Ý])", " ", text, flags=re.I).strip()
        return cleaned if cleaned and cleaned != text else ""
    return ", ".join(kept)


def normalize_entry_number(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    text = re.sub(r"^(?:no\.?|n°|nº|#)\s*", "", text, flags=re.I)
    return text


_HEADER_LANGUAGE_CUES = {
    "de": (r"\bgeburt\b", r"\bheirat\b", r"\btod\b", r"\behe\b", r"\bsterbe\b"),
    "du": (r"\bgeboorte\b", r"\bhuwelijk\b", r"\bdood\b", r"\boverleden\b", r"\bgetuige\b"),
    "la": (r"\bnativitas\b", r"\bmatrimonium\b", r"\bmors\b", r"\bbaptizatus\b", r"\bobiit\b"),
    "fr": (r"\bl[' ]?\s*an\b", r"\betat civil\b", r"\betat de civil\b", r"\bacte de\b", r"\bnaissance\b",
           r"\bmariage\b", r"\bdecede\w*\b", r"\bregistre\b", r"\bne\b", r"\bnee\b", r"\bnes\b",
           r"\bsexe\b", r"\bfils\b", r"\bfille\b", r"\bepouse\b", r"\bepoux\b", r"\bcommune\b",
           r"\bextrait\b", r"\bdeces\b", r"\bmil\b", r"\bseptante\b", r"\bnonante\b", r"\bsoixante\b",
           r"\bjanvier\b", r"\bfevrier\b", r"\bavril\b", r"\bjuin\b", r"\bjuillet\b", r"\baout\b",
           r"\bseptembre\b", r"\boctobre\b", r"\bnovembre\b", r"\bdecembre\b"),
}


def detect_header_language(text: str) -> str:
    plain = _plain_text(text)
    for code in ("de", "du", "la", "fr"):
        if _has(plain, *_HEADER_LANGUAGE_CUES[code]):
            return code
    return ""


def normalize_header_language(value: Any) -> str | None:
    text = str(value or "").strip().casefold()
    if text == "nl":
        return "du"  # source code is du, never nl
    return text if text in HEADER_LANGUAGES else None


# ---------------------------------------------------------------------------
# Enforcement used after every model response
# ---------------------------------------------------------------------------

def _clean_field(record: dict[str, Any], field_id: str, reason: str, reasons: list[str]) -> None:
    if record.get(field_id) is not None:
        record.setdefault("_raw_values", {}).setdefault(field_id, record.get(field_id))
    record[field_id] = None
    reasons.append(f"{field_id}:{reason}")


_NAME_FIELD_RE = re.compile(r"^(Self|Spouse|Father|Mother|FatherInLaw|MotherInLaw)"
                            r"(GivenName|Surname|NamePrefix|NameSuffix)$")


def _remember_original(record: dict[str, Any], field_id: str, value: Any) -> None:
    if value is not None:
        record.setdefault("_raw_values", {}).setdefault(field_id, value)


def _evidence_name_order(tokens: list[str], evidence_plain: str) -> list[str]:
    """Return tokens in the order they occur verbatim in the evidence, if all are present."""
    if len(tokens) < 2 or not evidence_plain:
        return tokens
    needles = []
    for token in tokens:
        needle = _plain_text(token)
        if not needle:
            return tokens
        needles.append(needle)
    if re.search(r"\W+".join(re.escape(needle) for needle in needles), evidence_plain):
        return tokens
    events: list[tuple[int, int]] = []
    for index, needle in enumerate(needles):
        found = [m.start() for m in re.finditer(rf"(?<![a-z]){re.escape(needle)}(?![a-z])", evidence_plain)]
        if not found:
            return tokens
        events.extend((position, index) for position in found)
    events.sort()
    counts: dict[int, int] = {}
    have = left = 0
    best: tuple[int, list[tuple[int, int]]] | None = None
    for right, (position, index) in enumerate(events):
        counts[index] = counts.get(index, 0) + 1
        if counts[index] == 1:
            have += 1
        while have == len(tokens):
            span = position - events[left][0]
            if best is None or span < best[0]:
                best = (span, events[left:right + 1])
            left_index = events[left][1]
            counts[left_index] -= 1
            if counts[left_index] == 0:
                have -= 1
            left += 1
    if best is None:
        return tokens
    first: dict[int, int] = {}
    for position, index in best[1]:
        first.setdefault(index, position)
    return [tokens[index] for index in sorted(first, key=lambda index: first[index])]


def _clean_person_names(record: dict[str, Any], spec: dict[str, Any], scope: str | None,
                        non_data: bool, allowed: set[str]) -> None:
    """Fix surname-first commas, duplicated surnames/prefixes and evidence-backed given-name order."""
    if non_data:
        return
    evidence_plain = _plain_text(_evidence_string(record.get("_evidence")))
    name_fields: dict[str, dict[str, dict[str, Any]]] = {}
    for field in spec.get("fields", []):
        field_id = field.get("field_id") or field.get("name")
        match = _NAME_FIELD_RE.match(str(field_id))
        if not match:
            continue
        if field_id in RESTRICTED_FIELD_IDS:
            continue
        if scope is not None and field_id not in allowed:
            continue
        name_fields.setdefault(match.group(1), {})[match.group(2)] = field

    for person, parts in name_fields.items():
        def field_name(part: str) -> str | None:
            item = parts.get(part)
            return item["name"] if item else None

        given_key = field_name("GivenName")
        surname_key = field_name("Surname")
        given = record.get(given_key) if given_key else None
        surname = record.get(surname_key) if surname_key else None
        if isinstance(given, str) and isinstance(surname, str):
            given, surname = given.strip(), surname.strip()

        # Surname-first output such as "Bauduin, Léon - Alphonse": move left part to Surname.
        if isinstance(given, str) and "," in given and given_key:
            left, right = [piece.strip() for piece in given.split(",", 1)]
            if left and right:
                if surname_key and (not surname or _plain_key(surname) == _plain_key(left)):
                    _remember_original(record, surname_key, surname if surname else None)
                    record[surname_key] = left
                    surname = left
                if _plain_key(left) == _plain_key(surname):
                    _remember_original(record, given_key, given)
                    record[given_key] = right
                    given = right

        # Strip a duplicate surname copied into Given Name.
        if isinstance(given, str) and isinstance(surname, str) and given and surname and given_key:
            if _plain_key(given) == _plain_key(surname):
                _remember_original(record, given_key, given)
                record[given_key] = None
                given = None
            else:
                pattern = re.compile(rf"^{re.escape(surname)}[\s,]+|\s+{re.escape(surname)}$", re.I)
                if pattern.search(given):
                    cleaned = pattern.sub("", given).strip()
                    if cleaned and _plain_key(cleaned) != _plain_key(surname):
                        _remember_original(record, given_key, given)
                        record[given_key] = cleaned
                        given = cleaned

        # Reorder given-name tokens to the visible evidence order (e.g. Adèle Marie Catherine -> Marie Catherine Adèle).
        if isinstance(given, str) and given_key and " - " not in given:
            tokens = [token for token in re.split(r"\s+", given.strip()) if token]
            if len(tokens) > 1 and all("-" not in token for token in tokens):
                ordered = _evidence_name_order(tokens, evidence_plain)
                if ordered != tokens:
                    _remember_original(record, given_key, given)
                    record[given_key] = " ".join(ordered)

        # A surname or given name is not a name prefix; remove copies placed in prefix fields.
        prefix_key = field_name("NamePrefix")
        if prefix_key and record.get(prefix_key) is not None:
            prefix_value = str(record.get(prefix_key)).strip()
            duplicates = {_plain_key(part) for part in (given, surname) if isinstance(part, str) and part.strip()}
            duplicate_tokens = {_plain_key(token) for token in re.split(r"[\s,]+", " ".join(
                part for part in (given, surname) if isinstance(part, str))) if token}
            if _plain_key(prefix_value) in duplicates or (
                    prefix_value and _plain_key(prefix_value) in duplicate_tokens and len(prefix_value) > 2):
                _remember_original(record, prefix_key, record.get(prefix_key))
                record[prefix_key] = None


def enforce_record(record: dict[str, Any], spec: dict[str, Any]) -> list[str]:
    """Enforce P14_042 rules on one record. Mutates record; returns '<field>:<reason>' strings."""
    config = spec.get("p14") or {}
    reasons: list[str] = []
    raw = record.get("_raw_values") if isinstance(record.get("_raw_values"), dict) else {}
    # Fields rejected by an older run keep their value in _raw_values; retry date fields so
    # reconciliation from the quoted evidence can repair them.
    if raw:
        for field in spec.get("fields", []):
            field_id = field.get("field_id") or field.get("name")
            if field_id and field_id.endswith(("Day", "Month", "Year")) and record.get(field["name"]) is None:
                candidate = raw.get(field_id)
                if candidate is not None:
                    record[field["name"]] = candidate
    # Subtype hint (baptism/burial) goes to review metadata only, never to a workbook column.
    metadata = record.get("_review_metadata") if isinstance(record.get("_review_metadata"), dict) else {}
    if "subtype" in record:
        hint = record.pop("subtype")
        if hint:
            metadata["subtype"] = str(hint).strip().casefold()
    if "_unresolved_reasons" in record and "subtype" in record:
        record.pop("subtype", None)
    evidence = record.get("_evidence")
    evidence_text = " ".join(str(item) for item in evidence) if isinstance(evidence, list) else str(evidence or "")
    eligible = bool(config.get("batch_restricted_eligible")) or bool(config.get("client_exception_confirmed"))

    # Normalize record-level event type; Baptism -> Birth, Burial -> Death.
    event_field = "RecordType"
    if event_field in record and record.get(event_field) is not None:
        original = record.get(event_field)
        kind, subtype = normalize_event_type(str(original))
        if kind is None:
            _clean_field(record, event_field, "invalid_event_type", reasons)
        else:
            record[event_field] = kind
            if subtype:
                metadata["subtype"] = subtype
    if metadata:
        record["_review_metadata"] = metadata

    # DocType rules: no final Content / UNKNOWN / HWR Fail.
    doc_type = record.get("DocType")
    if doc_type is not None:
        clean = str(doc_type).strip()
        if clean in FINAL_FORBIDDEN_DOCTYPES:
            _clean_field(record, "DocType", "doctype_requires_review", reasons)
            doc_type = None
        elif clean not in DOCTYPE_VALUES:
            _clean_field(record, "DocType", "invalid_doctype", reasons)
            doc_type = None
        else:
            record["DocType"] = clean
    non_data = str(doc_type) in NON_DATA_DOCTYPES
    scope = "O" if str(doc_type) == "Miscellaneous" else None
    if not non_data:
        scope = scope_for_event(record.get(event_field), spec.get("type_hint") or "")
    allowed = set(eligible_fields(scope)) if scope else set()
    date_plan = _reconcile_record_dates(record, spec, evidence, scope, non_data, allowed)

    for field in spec.get("fields", []):
        field_id = field.get("field_id") or field.get("name")
        binding = field.get("binding")
        if binding in ("@filename", "@page", "@blank") or field_id in ("DocType",):
            continue
        value = record.get(field.get("name"))
        if field_id == "HeaderLanguage" and not non_data and (scope is None or field_id in allowed):
            if value is None or not str(value).strip():
                detected = detect_header_language(evidence_text)
                if not detected:
                    visible_text = " ".join(str(item) for key, item in record.items()
                                            if isinstance(item, str) and not key.startswith("_"))
                    detected = detect_header_language(visible_text)
                if detected:
                    record[field["name"]] = detected
                    value = detected
        if value is None and field_id not in date_plan:
            continue
        if field_id in RESTRICTED_FIELD_IDS and not eligible:
            _clean_field(record, field["name"], "batch_restricted", reasons)
            continue
        if scope is not None and field_id not in allowed:
            _clean_field(record, field["name"], "out_of_scope", reasons)
            continue
        if non_data and field_id not in ("Notes",):
            _clean_field(record, field["name"], "non_data_record", reasons)
            continue
        if field_id == "HeaderLanguage":
            normalized = normalize_header_language(value)
            if normalized is None:
                normalized = detect_header_language(evidence_text) or None
            if normalized is None:
                _clean_field(record, field["name"], "not_allowed", reasons)
            else:
                record[field["name"]] = normalized
        elif field_id == "Notes":
            if str(value).strip().upper() not in NOTES_CODES:
                record.setdefault("_raw_values", {})[field_id] = value
                record[field["name"]] = None
                reasons.append(f"{field_id}:not_allowed")
        elif field_id in ("SelfGender", "SpouseGender"):
            result = map_gender(str(value), evidence_text)
            if result["value"] is None:
                record.setdefault("_raw_values", {})[field_id] = value
                record[field["name"]] = None
                reasons.append(f"{field_id}:{result['flag'] or 'not_allowed'}")
            else:
                record[field["name"]] = result["value"]
        elif field_id in ("FatherIsDeceased", "MotherIsDeceased", "SpouseIsDeceased",
                          "FatherInLawIsDeceased", "MotherInLawIsDeceased"):
            if str(value).strip().upper() != "Y":
                record.setdefault("_raw_values", {})[field_id] = value
                record[field["name"]] = None
                reasons.append(f"{field_id}:not_allowed")
        elif field_id == "MotherMaidenName":
            if not has_maiden_marker(evidence_text):
                # Without a maiden marker the surname belongs in Mother Surname, not Maiden Name.
                surname_field = next((f["name"] for f in spec.get("fields", [])
                                      if (f.get("field_id") or f.get("name")) == "MotherSurname"), None)
                if surname_field and not record.get(surname_field):
                    record[surname_field] = value
                _clean_field(record, field["name"], "maiden_marker_missing", reasons)
        elif field_id.endswith(("Day", "Month", "Year")):
            if field_id in date_plan:
                value = date_plan[field_id]
                _remember_original(record, field_id, record.get(field["name"]))
                record[field["name"]] = value
            if field_id.endswith("Day"):
                normalized, flags = normalize_day_value(value)
            elif field_id.endswith("Month"):
                normalized, flags = normalize_month_value(value)
            else:
                normalized, flags = normalize_year_value(value, evidence)
            if field_id in date_plan:
                normalized, flags = str(value), []
            if normalized != str(value).strip():
                _remember_original(record, field_id, value)
                record[field["name"]] = normalized
            blocking = [flag for flag in flags if flag != "republican_month_kept"]
            if blocking:
                reasons.append(f"{field_id}:{blocking[0]}")
    _clean_person_names(record, spec, scope, non_data, allowed)
    if raw and record.get("_raw_values") is None:
        record["_raw_values"] = raw
    return reasons


def prompt_rules(spec: dict[str, Any]) -> list[str]:
    """Classification, scope and restricted-field instructions added to the per-page prompt."""
    config = spec.get("p14") or {}
    eligible = bool(config.get("batch_restricted_eligible")) or bool(config.get("client_exception_confirmed"))
    lines = [
        "Project P14_042 / Series 63448 keying standard. Do not interpret guidelines; apply the field rules shown here.",
        "Image class DocType: Birth, Marriage, Banns, Death, Mixed, Miscellaneous, Capture, Page 2, Bad, Duplicate, DoNotKey. "
        "Never return Content, UNKNOWN or HWR Fail as a final DocType. There is no Target DocType in P14_042: never return Target.",
        "A Kodak/colour gray scale strip or calibration rule laid over or beside a record is not a Target and does not change the page class: "
        "classify and key the underlying Birth/Marriage/Banns/Death record. Use Capture only for a blank, header/logo, cover, index, "
        "INVENTAIRE list (inventory of produced certificates) or other page with no personal record; Inventory pages are Capture, never Miscellaneous.",
        "A continuation or signature page belonging to the preceding record is Page 2, not a second Birth/Marriage/Banns/Death record.",
        "Record Event Type must be one of Birth, Marriage, Banns, Death. Baptism is recorded as Event Type Birth with subtype baptism in metadata only. "
        "Burial is recorded as Event Type Death with subtype burial in metadata only. Never invent Baptism or Burial output columns.",
        "Mixed images: classify each record separately. Military enlistment records use Event Type Birth. "
        "A bilingual enlistment form repeating French left / Dutch right is keyed once from the French side.",
        "Leave every field that is not in the record's event scope blank (null). Return JSON keys as the field ids shown. "
        "Return null for uncertain or blank values. Use only visible image evidence; never fill from example rows.",
        "Mother Maiden Name needs a maiden/born/gebornen/née marker; otherwise use Mother Surname. "
        "Deceased flags are Y or blank (never N). Age is keyed as seen, never converted.",
        "Dates: Registration Day/Month/Year (SelfVital*) are the date the record was made at the beginning (usually after L'An/Le), "
        "not a later delivery, expedition or legalisation date; a certificate with no act date may use the certificate date. "
        "Birth/Marriage/Death dates follow their event clause; 'né hier' means the day before the act date. "
        "Convert written French day and year words to numeric digits (trente et un -> 31, mil huit cent soixante-six -> 1866, "
        "septante -> 70, nonante -> 90, quatre-vingt-dix-huit -> 98). Key a written month as the French abbreviation from the dictionary: "
        "janv, févr, mars, avr, mai, juin, juil, août, sept, oct, nov, déc (janvier -> janv, juillet -> juil, 7bre -> sept, Xbre -> déc). "
        "If the month itself appears as a number, key as seen. Always derive day, month and year from the complete date written in the record, "
        "including years written only in words; keep numeric source components as seen. French Republican dates keep the same components, never converted to Gregorian; do not key hours.",
        "Evidence: echo a short exact original quote from the image for every populated field, including the complete date clause (day, month and year words), "
        "places, ages, entry numbers and every name. Never omit the year, place or age clause when it is visible on the image. "
        "When a date is converted to digits, the source words/numbers must appear in that quote (for example 'le trente et un janvier mil huit cent soixante-six').",
        "Names: transcribe spelling and accents exactly as seen; do not guess or normalize surnames and places. Read name order from context. "
        "When text says 'Roger Josephine, son epouse' or 'Bauduin, Léon', left of the comma is Surname and the rest is Given Name; key given names in image order, "
        "never copy a surname into Given Name or Prefix, and never duplicate a surname in Prefix. Put true titles (M., Mme, Veuf, Veuve) in Prefix only.",
        "Header Language is always keyed for every Birth/Marriage/Banns/Death record: fr for French, de for German, du for Dutch, la for Latin (never nl). "
        "Notes codes: ID, N, J, A, D, O.",
    ]
    if not eligible:
        lines.append("Batch is not on the restricted-field allow-list: leave Mother Maiden Name and Doctype/Notes blank; Header Language is still keyed.")
    else:
        lines.append("Batch is on the restricted-field allow-list: Mother Maiden Name, Doctype/Notes and Header Language may be keyed.")
    scope_lines = []
    for scope in ("B", "M", "D", "XM", "XN", "O"):
        labels = eligible_headers(scope)
        scope_lines.append(f"Scope {scope} ({len(labels)} fields): " + ", ".join(labels))
    lines.append("Eligible field sets by scope (ineligible fields must be null): " + " | ".join(scope_lines))
    lines.append("Source conflicts: consolidated P14_042 PDF wins over Keywords.pdf (Baptism -> Birth, Burial -> Death).")
    return lines


def build_guide(config: dict[str, Any], template: dict[str, Any]) -> dict[str, Any]:
    """Build the local guide definitions and workbook column mappings for P14_042."""
    headers = [column["header"] for column in template.get("columns", [])]
    canonical = canonical_fields()
    label_by_norm = {re.sub(r"\W+", "", f["label"].casefold()): f for f in canonical}
    definitions: dict[str, Any] = {}
    warnings: list[str] = []
    for header in headers:
        if header == "ImageName":
            continue
        if header == "DocType":
            definitions[header] = {
                "name": header, "field_id": "DocType", "type": "string",
                "description": "Image-level document type (DocType). Never final Content, UNKNOWN or HWR Fail.",
                "allowed_values": list(DOCTYPE_VALUES),
            }
            continue
        field = label_by_norm.get(re.sub(r"\W+", "", header.casefold()))
        if not field:
            warnings.append(f"Workbook column '{header}' is not a known P14_042 canonical field.")
            continue
        fid = field["field_id"]
        attrs: dict[str, Any] = {
            "name": header, "field_id": fid, "type": "string",
            "description": _field_description(fid, field),
            "scope": field["scopes"], "priority": field["priority"],
        }
        if fid == "Notes":
            attrs["allowed_values"] = list(NOTES_CODES)
            attrs["description"] = "Doctype (Notes) code: ID, N, J, A, D or O. Only keyable for approved batches."
        elif fid == "HeaderLanguage":
            attrs["allowed_values"] = list(HEADER_LANGUAGES)
            attrs["description"] = "Record language code: fr for French, de for German, du for Dutch, la for Latin (never nl). Always keyed for data records."
        elif fid in ("SelfGender", "SpouseGender"):
            attrs["description"] = "Gender M or F from explicit evidence. Conflicting Mädchen/W evidence is flagged, never guessed."
        elif fid in ("FatherIsDeceased", "MotherIsDeceased", "SpouseIsDeceased",
                     "FatherInLawIsDeceased", "MotherInLawIsDeceased"):
            attrs["allowed_values"] = ["Y"]
            attrs["description"] = "Y when a death word relates to this person; otherwise blank. Never N, never infer from age."
        elif fid.endswith(("Day", "Month", "Year")):
            attrs["description"] = _field_description(fid, field) + (
                " Convert written French day/year words to numeric digits. Written months use French abbreviations "
                "(janv, févr, mars, avr, mai, juin, juil, août, sept, oct, nov, déc); numeric source months stay as seen. "
                "No Gregorian conversion; no hours.")
        definitions[header] = attrs
    missing = [f["label"] for f in canonical if f["label"] not in definitions]
    unexpected = [h for h in headers if h not in ("ImageName", "DocType") and h not in definitions]
    if missing:
        warnings.append("Canonical fields missing from the reference workbook: " + ", ".join(missing))
    if unexpected:
        warnings.append("Workbook columns not in the canonical field map: " + ", ".join(unexpected))
    mappings: dict[str, str] = {}
    for column in template.get("columns", []):
        header, key = column["header"], column["key"]
        if header == "ImageName":
            mappings[key] = "@filename"
        elif header in definitions:
            mappings[key] = header
        else:
            mappings[key] = ""
    classification = {
        "Birth": {"description": "Birth or baptism record (baptism is Birth with subtype baptism).",
                  "rules": ["Baptism keywords map to Birth.", "Military enlistment is Birth."], "fields": []},
        "Marriage": {"description": "Marriage record.", "rules": ["Consent to marriage alone is Miscellaneous N."], "fields": []},
        "Banns": {"description": "Banns / publication of marriage.", "rules": [], "fields": []},
        "Death": {"description": "Death or burial record (burial is Death with subtype burial).",
                  "rules": ["Burial keywords map to Death."], "fields": []},
        "Miscellaneous": {"description": "Non-traditional record: notes code only.", "rules": ["Only Doctype/Notes is keyable."], "fields": []},
        "Capture": {"description": "Blank, header/logo, cover, index, INVENTAIRE inventory or other non-data image.", "rules": [], "fields": []},
        "Page 2": {"description": "Continuation of the preceding image.", "rules": [], "fields": []},
        "Bad": {"description": "Completely illegible image.", "rules": [], "fields": []},
        "Duplicate": {"description": "Duplicate scan within two images.", "rules": [], "fields": []},
        "DoNotKey": {"description": "Filename prefix in Appendix A. Excluded from indexing.", "rules": [], "fields": []},
    }
    rules = [
        "Guidelines compiled locally (P14_042 / Series 63448 keying standard). The workbook is authoritative for column order and spelling.",
        "Only Birth, Marriage, Banns and Death are valid Event Type values. Baptism maps to Birth; Burial maps to Death; subtype stays in review metadata.",
        "DocType is image-level. Content, UNKNOWN and HWR Fail are temporary and never final. Miscellaneous keys only Doctype/Notes. "
        "There is no Target DocType; a Kodak/colour scale over a record leaves the record class (Birth/Marriage/Banns/Death) intact. "
        "INVENTAIRE inventory pages are Capture; continuation/signature pages are Page 2.",
        "Scope determines eligible fields: B=40, M=81, D=53, XM=76, XN=76, O=Notes only. Ineligible fields stay blank.",
        "Mother Maiden Name and Doctype/Notes are keyable only for 63448.IDX.016/.018/.019/.020/.021/.023/.024 batches; otherwise blank unless client exception is confirmed. "
        "Header Language is always keyed for data records: fr for French, de German, du Dutch, la Latin (never nl).",
        "Dates: Registration Day/Month/Year (SelfVital*) use the date the record was made at the beginning (usually after L'An/Le), "
        "not a later delivery, expedition or legalisation date; certificates with no act date may use the certificate date. "
        "Birth/Marriage/Death dates follow their event clause; 'né hier' means the day before the act date. "
        "Written French day/year words are converted to numeric digits. Written French months are keyed as dictionary abbreviations "
        "(janv, févr, mars, avr, mai, juin, juil, août, sept, oct, nov, déc); if the month appears as a number, key as seen. "
        "Numeric day/year components stay as seen; French Republican dates stay in the same components, never converted to Gregorian. Do not key hours.",
        "Evidence must quote the exact source words/numbers supporting every populated field, including complete date clauses with year words and places/ages. "
        "Name spelling and accents are keyed exactly as seen; name order follows the text (surname before a comma is Surname); never copy a surname into Given Name or Prefix.",
        "Ages are keyed as seen, never converted. Deceased flags are Y or blank, never N. Gender comes only from explicit evidence; conflicting Mädchen/W evidence is flagged.",
        "Places are communes/cities only: no street address, omit parenthetical département.",
        "Do not use reference example rows as data. Report uncertainty as null with a reason.",
    ]
    return {
        "definitions": definitions, "classification": classification, "validation": {}, "rules": rules,
        "warnings": warnings, "placements": [], "checkpoints": [],
        "exclusion_lists": [{"worksheet": "Appendix A", "name": "Appendix A DoNotKey prefixes",
                             "match_mode": "do_not_key", "leading_zero_policy": "strip",
                             "values": do_not_key_prefixes()}],
        "conditional_fields": [], "prefixes": [], "policies": {}, "p14": config,
    }


def _field_description(field_id: str, field: dict[str, Any]) -> str:
    label = field["label"]
    if field_id.startswith("Self") and field_id.endswith(("GivenName", "Surname", "NamePrefix", "NameSuffix")):
        return f"Primary person {label}: read context for given-name-first or surname-first order; keep prefix/suffix separate."
    if field_id.startswith("Father") and not field_id.startswith("FatherInLaw"):
        return f"Primary person's father {label}: explicit relationship linkage required; declarant substitution needs the stated phrase."
    if field_id.startswith("FatherInLaw"):
        return f"Spouse's father {label}: after 'fille de' / spouse parents; father first, mother second."
    if field_id.startswith("MotherInLaw"):
        return f"Spouse's mother {label}: no spouse-mother maiden-name field exists."
    if field_id.startswith("Mother"):
        return f"Primary person's mother {label}: explicit relationship linkage required; maiden marker needed for Mother Maiden Name."
    if field_id.startswith("Spouse"):
        return f"Spouse {label}: names after et/en, époux de, espouse de, veuf de, veuve de; death keeps only the last spouse."
    if field_id.endswith("BirthPlace") or field_id.endswith("DeathPlace") or field_id == "SelfVitalCity":
        return f"{label}: commune/city only; no street address; omit parenthetical département."
    if field_id == "EntryNumber":
        return "Entry Number from the margin near record start, often after No.; preserve identifier format and leading zeros."
    if field_id == "RecordType":
        return "Record-level Event Type: Birth, Marriage, Banns or Death only."
    if field_id.endswith("IsDeceased"):
        return "Y when a death word relates to this specific person; otherwise blank. Never N."
    if "Age" in field_id or field_id.endswith("Age"):
        return "Key age as seen: number, words, unit or compound. Never calculate or convert."
    return f"{label}: follow the approved P14_042 guideline rule for this role."
