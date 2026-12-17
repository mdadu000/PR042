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
RESTRICTED_FIELD_IDS = ("MotherMaidenName", "HeaderLanguage", "Notes")
RESTRICTED_HEADERS = ("Mother Maiden Name", "Header Language", "Doctype")
EVENT_TYPES = ("Birth", "Marriage", "Banns", "Death")
DATA_DOCTYPES = ("Birth", "Marriage", "Banns", "Death", "Mixed")
NON_DATA_DOCTYPES = ("Content", "Miscellaneous", "UNKNOWN", "HWR Fail", "DoNotKey", "Capture", "Target",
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
    "Capture": "Non-data capture: blank/header/index/unfilled form; no keyed person fields.",
    "Target": "Calibration/focus target; prefer over generic Capture when a target is the content.",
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
        return "Target"
    if _has(norm, r"^content$", r"classification uncertain", r"temporary content"):
        return "Content"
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
    if _has(norm, r"inventaire", r"kodak gray scale", r"kodak grey scale", r"blank page", r"archival header",
            r"title page", r"cover page", r"index/list", r"unfilled form", r"no personal record", r"publication description"):
        return "Capture"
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
               "septembre", "octobre", "novembre", "décembre", "decembre")
REPUBLICAN_MONTHS = ("vendémiaire", "brumaire", "frimaire", "nivôse", "pluviôse", "ventôse", "germinal",
                     "floréal", "prairial", "messidor", "thermidor", "fructidor", "vendemiaire", "nivose",
                     "pluviose", "floreal")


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
    month_dict = {str(k).casefold(): v for k, v in (month_dictionary or {}).items()}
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
    # Numeric date: Y-D-M when the first token is a four-digit year, else D-M-Y.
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
    day = re.search(r"(?:^|\ble\s+)(\d{1,2})\b", norm, re.I)
    month = next((word for word in MONTH_WORDS if re.search(rf"(?<!\w){re.escape(word)}(?!\w)", _norm(norm))), None)
    if year:
        result["year"] = year.group(1)
    if day:
        result["day"] = day.group(1)
    if month:
        key = month.casefold()
        result["month"] = month_dict.get(key, month)
        if key not in month_dict:
            flags.append("unknown_month")
    elif not month:
        tokens = [t for t in re.findall(r"[A-Za-zÀ-ÿ]+", norm) if t.casefold() not in ("le", "la", "de", "en")]
        if tokens:
            result["month"] = tokens[0]
            flags.append("unknown_month")
            flags.append("raw_month_preserved")
    return result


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
    "de": (r"\bgeburt\b", r"\bheirat\b", r"\btod\b"),
    "du": (r"\bgeboorte\b", r"\bhuwelijk\b", r"\bdood\b"),
    "la": (r"\bnativitas\b", r"\bmatrimonium\b", r"\bmors\b"),
    "fr": (r"l'an", r"état de civil", r"etat de civil", r"acte de", r"\bnaissance\b", r"\bmariage\b",
           r"décédé", r"decede", r"registre"),
}


def detect_header_language(text: str) -> str:
    norm = _norm(text)
    for code in ("de", "du", "la", "fr"):
        if _has(norm, *_HEADER_LANGUAGE_CUES[code]):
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
        record.setdefault("_raw_values", {})[field_id] = record.get(field_id)
    record[field_id] = None
    reasons.append(f"{field_id}:{reason}")


def enforce_record(record: dict[str, Any], spec: dict[str, Any]) -> list[str]:
    """Enforce P14_042 rules on one record. Mutates record; returns '<field>:<reason>' strings."""
    config = spec.get("p14") or {}
    reasons: list[str] = []
    raw = record.get("_raw_values") if isinstance(record.get("_raw_values"), dict) else {}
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

    for field in spec.get("fields", []):
        field_id = field.get("field_id") or field.get("name")
        binding = field.get("binding")
        if binding in ("@filename", "@page", "@blank") or field_id in ("DocType",):
            continue
        value = record.get(field.get("name"))
        if value is None:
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
    if raw and record.get("_raw_values") is None:
        record["_raw_values"] = raw
    return reasons


def prompt_rules(spec: dict[str, Any]) -> list[str]:
    """Classification, scope and restricted-field instructions added to the per-page prompt."""
    config = spec.get("p14") or {}
    eligible = bool(config.get("batch_restricted_eligible")) or bool(config.get("client_exception_confirmed"))
    lines = [
        "Project P14_042 / Series 63448 keying standard. Do not interpret guidelines; apply the field rules shown here.",
        "Image class DocType: Birth, Marriage, Banns, Death, Mixed, Miscellaneous, Capture, Target, Page 2, Bad, Duplicate, DoNotKey. "
        "Never return Content, UNKNOWN or HWR Fail as a final DocType.",
        "Record Event Type must be one of Birth, Marriage, Banns, Death. Baptism is recorded as Event Type Birth with subtype baptism in metadata only. "
        "Burial is recorded as Event Type Death with subtype burial in metadata only. Never invent Baptism or Burial output columns.",
        "Mixed images: classify each record separately. Military enlistment records use Event Type Birth. "
        "A bilingual enlistment form repeating French left / Dutch right is keyed once from the French side.",
        "Leave every field that is not in the record's event scope blank (null). Return JSON keys as the field ids shown. "
        "Return null for uncertain or blank values. Use only visible image evidence; never fill from example rows.",
        "Mother Maiden Name needs a maiden/born/gebornen/née marker; otherwise use Mother Surname. "
        "Deceased flags are Y or blank (never N). Age is keyed as seen, never converted. Dates keep day/month/year as seen; "
        "French Republican dates use the same components, never converted to Gregorian; do not key hours.",
        "Header Language is fr, de, du or la (never nl). Notes codes: ID, N, J, A, D, O.",
    ]
    if not eligible:
        lines.append("Batch is not on the restricted-field allow-list: leave Mother Maiden Name, Header Language and Doctype blank.")
    else:
        lines.append("Batch is on the restricted-field allow-list: Mother Maiden Name, Header Language and Doctype may be keyed.")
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
            attrs["description"] = "Record language code: fr, de, du or la. Only keyable for approved batches."
        elif fid in ("SelfGender", "SpouseGender"):
            attrs["description"] = "Gender M or F from explicit evidence. Conflicting Mädchen/W evidence is flagged, never guessed."
        elif fid in ("FatherIsDeceased", "MotherIsDeceased", "SpouseIsDeceased",
                     "FatherInLawIsDeceased", "MotherInLawIsDeceased"):
            attrs["allowed_values"] = ["Y"]
            attrs["description"] = "Y when a death word relates to this person; otherwise blank. Never N, never infer from age."
        elif fid.endswith(("Day", "Month", "Year")):
            attrs["description"] = _field_description(fid, field) + " Keep components as seen; no Gregorian conversion; no hours."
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
        "Capture": {"description": "Blank, header/logo, index or other non-data image.", "rules": [], "fields": []},
        "Target": {"description": "Calibration target chart.", "rules": [], "fields": []},
        "Page 2": {"description": "Continuation of the preceding image.", "rules": [], "fields": []},
        "Bad": {"description": "Completely illegible image.", "rules": [], "fields": []},
        "Duplicate": {"description": "Duplicate scan within two images.", "rules": [], "fields": []},
        "DoNotKey": {"description": "Filename prefix in Appendix A. Excluded from indexing.", "rules": [], "fields": []},
    }
    rules = [
        "Guidelines compiled locally (P14_042 / Series 63448 keying standard). The workbook is authoritative for column order and spelling.",
        "Only Birth, Marriage, Banns and Death are valid Event Type values. Baptism maps to Birth; Burial maps to Death; subtype stays in review metadata.",
        "DocType is image-level. Content, UNKNOWN and HWR Fail are temporary and never final. Miscellaneous keys only Doctype/Notes.",
        "Scope determines eligible fields: B=40, M=81, D=53, XM=76, XN=76, O=Notes only. Ineligible fields stay blank.",
        "Mother Maiden Name, Header Language and Doctype are keyable only for 63448.IDX.016/.018/.019/.020/.021/.023/.024 batches; otherwise blank unless client exception is confirmed.",
        "Date components are keyed as seen (D-M-Y or Y-D-M). French Republican dates stay in the same components, never converted. Do not key hours.",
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
