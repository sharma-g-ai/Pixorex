"""Scores the on-device OCR run (offline_device_test.dart) on the computer.

Synthetic labels: for each value printed on the plate (labels.jsonl), is it in the text ML Kit read
on the phone? This is the ceiling for the text-only extraction: the model cannot fill a value the
phone did not read. Real photos have no answer key yet, so they are summarised only.

    python score_ocr.py results.jsonl <experiment>/data/synthetic/labels.jsonl
"""

import json
import re
import statistics
import sys
from collections import Counter, defaultdict
from datetime import date


def norm(s: str) -> str:
    return re.sub(r"[\s]+", "", s).lower()


def printed_forms(key: str, value: str) -> list[str]:
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        d = date.fromisoformat(value)
        return [d.isoformat(), d.strftime("%d.%m.%Y"), d.strftime("%m/%d/%Y")]
    return [value]


def kind(key: str, value: str) -> str:
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return "date"
    if re.fullmatch(r"-?\d+(\.\d+)?", value):
        return "number"
    if key in ("serial_number", "model") or re.search(r"\d", value):
        return "code"
    return "word"


def main(results_path: str, labels_path: str) -> None:
    rows = [json.loads(line) for line in open(results_path, encoding="utf-8") if line.strip()]
    summary = next((r for r in rows if r.get("summary")), {})
    rows = [r for r in rows if not r.get("summary")]
    truth = {}
    for line in open(labels_path, encoding="utf-8"):
        if line.strip():
            t = json.loads(line)
            truth["synthetic/" + t["file"].split("data/synthetic/", 1)[1]] = t

    for set_name in ("synthetic", "real"):
        part = [r for r in rows if r["file"].startswith(set_name + "/")]
        ok = [r for r in part if r.get("ok")]
        print(f"\n== {set_name}: {len(part)} images, {len(part) - len(ok)} errors")
        if not ok:
            continue
        print(f"   OCR time on the phone: median {statistics.median(r['ocr_ms'] for r in ok):.0f} ms,"
              f" max {max(r['ocr_ms'] for r in ok)} ms")
        print(f"   lines read: median {statistics.median(r['lines'] for r in ok):.0f};"
              f" no text at all: {sum(1 for r in ok if r['lines'] == 0)}")
        print(f"   barcodes decoded: {sum(len(r['barcodes']) for r in ok)} in"
              f" {sum(1 for r in ok if r['barcodes'])} images")
        print(f"   sealed text: median {statistics.median(r['sealed_bytes'] for r in ok):.0f} bytes,"
              f" max {max(r['sealed_bytes'] for r in ok)}")
        warn = Counter(w for r in ok for w in r["warnings"])
        print(f"   pre-gate warnings: {dict(warn) or 'none'}"
              f" ({sum(1 for r in ok if r['warnings'])} of {len(ok)} images)")
        for r in part:
            if not r.get("ok"):
                print(f"   ERROR {r['file']}: {r.get('error')}")

        if set_name != "synthetic":
            continue
        found = defaultdict(lambda: [0, 0])
        per_image = []
        misses = Counter()
        for r in ok:
            t = truth.get(r["file"])
            if not t:
                continue
            text = norm(" ".join(r["text"]))
            hit = total = 0
            for key, value in t["values"].items():
                if value is None or value in ("true", "false"):
                    continue  # not printed, or printed as a mark
                k = kind(key, value)
                found[k][1] += 1
                total += 1
                if any(norm(f) in text for f in printed_forms(key, value)):
                    found[k][0] += 1
                    hit += 1
                else:
                    misses[key] += 1
            if total:
                per_image.append(hit / total)
        all_hit = sum(v[0] for v in found.values())
        all_total = sum(v[1] for v in found.values())
        print(f"\n   Printed values found in the phone's text: {all_hit}/{all_total}"
              f" = {all_hit / all_total:.1%}")
        for k, (h, n) in sorted(found.items()):
            print(f"     {k:7s} {h}/{n} = {h / n:.1%}")
        print(f"   images with every value read: {sum(1 for x in per_image if x == 1)}/{len(per_image)}")
        print(f"   most-missed fields: {misses.most_common(6)}")

    if summary:
        print(f"\nDatabase file encrypted (no plain SQLite header): {not summary['db_plain_header']}")
    first = next((r for r in rows if "vault_encrypted" in r), None)
    if first:
        print(f"Vault photo encrypted on disk: {first['vault_encrypted']};"
              f" opens back byte-for-byte: {first['vault_roundtrip']}")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
