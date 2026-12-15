"""Generate a manually labeled, synthetic multilingual document suite."""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent

CASES = [
    {"id":"fr_print","language":"French","style":"printed","records":[{"record_id":"FR-001","name":"\u00c9lodie Martin","date":"14 mars 1890","location":"Lyon"}]},
    {"id":"fr_script","language":"French","style":"handwriting-style synthetic","records":[{"record_id":"FR-002","name":"Jeanne Moreau","date":"3 ao\u00fbt 1902","location":"Toulouse"}]},
    {"id":"es_print","language":"Spanish","style":"printed","records":[{"record_id":"ES-001","name":"Mar\u00eda Garc\u00eda","date":"12 de mayo de 1888","location":"Sevilla"}]},
    {"id":"es_script","language":"Spanish","style":"handwriting-style synthetic","records":[{"record_id":"ES-002","name":"Jos\u00e9 \u00c1lvarez","date":"7 de enero de 1901","location":"C\u00f3rdoba"}]},
    {"id":"it_print","language":"Italian","style":"printed","records":[{"record_id":"IT-001","name":"Giovanni Rossi","date":"21 settembre 1879","location":"Firenze"}]},
    {"id":"it_script","language":"Italian","style":"handwriting-style synthetic","records":[{"record_id":"IT-002","name":"Lucia Bianchi","date":"5 febbraio 1910","location":"Bologna"}]},
    {"id":"degraded_low_contrast","language":"French","style":"degraded, low contrast","records":[{"record_id":"FR-003","name":"Andr\u00e9 Petit","date":"9 novembre 1864","location":"Rouen"}]},
    {"id":"it_multiple_records","language":"Italian","style":"printed, two logical records","records":[{"record_id":"IT-003","name":"Anna Conti","date":"2 aprile 1894","location":"Parma"},{"record_id":"IT-004","name":"Pietro Neri","date":"18 giugno 1896","location":"Modena"}]},
    {"id":"fr_multiple_records","language":"French","style":"printed, two logical records","records":[{"record_id":"FR-004","name":"\u00c9mile Bernard","date":"11 juin 1881","location":"Dijon"},{"record_id":"FR-005","name":"Claire Dubois","date":"29 juillet 1883","location":"Nancy"}]},
    {"id":"es_degraded_low_contrast","language":"Spanish","style":"degraded, low contrast","records":[{"record_id":"ES-003","name":"In\u00e9s Navarro","date":"8 de abril de 1899","location":"Granada"}]},
]


def load_font(script: bool, size: int) -> ImageFont.ImageFont:
    candidates = ([Path("C:/Windows/Fonts/segoepr.ttf"), Path("C:/Windows/Fonts/comic.ttf")]
                 if script else [Path("C:/Windows/Fonts/georgia.ttf"), Path("C:/Windows/Fonts/arial.ttf")])
    for candidate in candidates:
        if candidate.is_file():
            return ImageFont.truetype(str(candidate), size=size)
    return ImageFont.load_default()


def render(case: dict) -> Image.Image:
    is_multi = len(case["records"]) > 1
    canvas = Image.new("RGB", (1200, 720 if is_multi else 500), "#f7f3e9")
    draw = ImageDraw.Draw(canvas)
    draw.text((70, 48), "Registro histórico · extrait de registre", fill="#403b32", font=load_font(False, 31))
    draw.line((65, 100, 1135, 100), fill="#817866", width=2)
    script = case["style"].startswith("handwriting-style")
    font = load_font(script, 37 if script else 34)
    y = 145
    for index, record in enumerate(case["records"], 1):
        if is_multi:
            draw.text((70, y), f"Entrée {index} :", fill="#403b32", font=load_font(False, 25))
            y += 52
        draw.text((90, y), f"N° {record['record_id']}   {record['name']}", fill="#403b32", font=font)
        draw.text((90, y + 62), f"Date : {record['date']}   Lieu : {record['location']}", fill="#403b32", font=font)
        y += 180
    if case["id"].startswith("degraded"):
        canvas = ImageEnhance.Contrast(canvas).enhance(0.38)
        canvas = ImageEnhance.Brightness(canvas).enhance(1.16)
        canvas = canvas.filter(ImageFilter.GaussianBlur(radius=0.55))
    return canvas


def main() -> None:
    ROOT.mkdir(parents=True, exist_ok=True)
    manifest = {"notice": "Synthetic test data only; names, dates and locations are invented. Handwriting-style files use a script font and are not samples of genuine historical handwriting.", "cases": []}
    for case in CASES:
        case = dict(case)
        name = f"{case['id']}.png"
        render(case).save(ROOT / name, optimize=True)
        manifest["cases"].append({**case, "image": name, "expected_record_count": len(case["records"])})
    (ROOT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
