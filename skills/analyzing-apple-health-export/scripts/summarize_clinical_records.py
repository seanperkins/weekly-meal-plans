#!/usr/bin/env python3
"""
Pull labs, conditions, and medications out of an Apple Health clinical-records
folder (FHIR JSON, one resource per file).

    python3 summarize_clinical_records.py path/to/apple_health_export

Emits Markdown: a lab table with every result that has a numeric value, sorted
newest first and grouped by test, plus the problem list and active medications.

Why a script rather than reading the files: a clinical-records folder is
routinely 150-500 separate JSON documents of 100+ lines each. Reading them into
context costs six figures of tokens and buries the ten numbers that matter.

Interpretation notes that the output depends on:

- **Out-of-range is computed against the lab's own reference range**, not a
  textbook, because ranges are assay-specific. A flagged value means "outside
  the range this lab printed", nothing more.
- **A result is only as current as its date.** The script always prints the
  date, and sorts so the newest reading of each test is first. Do not reason
  about a lab drawn a year ago as though it were today's.
- **Medications are what was prescribed, not what is being taken.** A
  MedicationRequest can be stale. Treat the list as a starting point to confirm.
"""

import argparse
import json
import pathlib
import sys
from collections import defaultdict


def txt(node, *path):
    """Dig for a human-readable string through the usual FHIR shapes."""
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    if isinstance(node, dict):
        # "text" on a CodeableConcept, "display" on a Reference — medication
        # names live under the latter and silently render as "?" without it.
        return node.get("text") or node.get("display") or (
            node.get("coding", [{}])[0].get("display") if node.get("coding") else None)
    if isinstance(node, list) and node:
        return txt({"x": node[0]}, "x")
    return node


def load(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError):
        return None


def effective_date(r):
    for key in ("effectiveDateTime", "issued", "authoredOn", "recordedDate",
                "onsetDateTime"):
        if r.get(key):
            return str(r[key])[:10]
    period = r.get("effectivePeriod") or {}
    return str(period.get("start", ""))[:10] or "?"


def collect(folder):
    labs = defaultdict(list)      # test name -> [(date, value, unit, range, flag)]
    conditions, meds, allergies = [], [], []

    for path in sorted(folder.glob("*.json")):
        r = load(path)
        if not isinstance(r, dict):
            continue
        kind = r.get("resourceType")
        date = effective_date(r)

        if kind == "Observation":
            name = txt(r, "code") or "?"
            val = r.get("valueQuantity")
            if not val or val.get("value") is None:
                continue  # non-numeric result (culture, sample site, narrative)
            unit = val.get("unit", "")
            lo = hi = None
            ranges = r.get("referenceRange") or []
            if ranges:
                lo = (ranges[0].get("low") or {}).get("value")
                hi = (ranges[0].get("high") or {}).get("value")
            v = val["value"]
            flag = ""
            if isinstance(v, (int, float)):
                if hi is not None and v > hi:
                    flag = "HIGH"
                elif lo is not None and v < lo:
                    flag = "LOW"
            rng = ""
            if lo is not None and hi is not None:
                rng = f"{lo}–{hi}"
            elif hi is not None:
                rng = f"<{hi}"
            elif lo is not None:
                rng = f">{lo}"
            labs[name].append((date, v, unit, rng, flag))

        elif kind == "Condition":
            conditions.append((date, txt(r, "code") or "?",
                               txt(r, "clinicalStatus") or ""))

        elif kind in ("MedicationRequest", "MedicationStatement"):
            name = (txt(r, "medicationCodeableConcept")
                    or txt(r, "medicationReference") or "?")
            instr = ""
            di = r.get("dosageInstruction") or []
            if di:
                instr = di[0].get("text") or ""
            meds.append((date, name, r.get("status", ""), instr))

        elif kind == "AllergyIntolerance":
            allergies.append((date, txt(r, "code") or "?"))

    return labs, conditions, meds, allergies


def report(labs, conditions, meds, allergies):
    out = []
    w = out.append

    w("# Clinical records summary")
    w("")
    w("Flags are against **the reporting lab's own reference range**, printed in "
      "the range column. Every row carries its draw date — a value from last "
      "year is not a current value.")
    w("")

    w("## Labs — newest result first, abnormal results marked")
    w("")
    w("| test | latest | unit | ref range | flag | date | prior values |")
    w("|---|---|---|---|---|---|---|")
    ordered = sorted(labs.items(),
                     key=lambda kv: max(r[0] for r in kv[1]), reverse=True)
    for name, rows in ordered:
        rows = sorted(rows, key=lambda r: r[0], reverse=True)
        date, v, unit, rng, flag = rows[0]
        prior = " · ".join(f"{r[1]} ({r[0][:7]})" for r in rows[1:5]) or "—"
        mark = f"**{flag}**" if flag else ""
        w(f"| {name} | {v} | {unit} | {rng or '—'} | {mark} | {date} | {prior} |")
    w("")

    abnormal = [(n, sorted(r, key=lambda x: x[0], reverse=True)[0])
                for n, r in labs.items()
                if sorted(r, key=lambda x: x[0], reverse=True)[0][4]]
    if abnormal:
        w("## Out of range on the most recent draw")
        w("")
        for name, (date, v, unit, rng, flag) in sorted(abnormal, key=lambda kv: kv[1][0],
                                                       reverse=True):
            w(f"- **{name}** — {v} {unit} ({flag}, ref {rng or 'n/a'}), {date}")
        w("")

    if conditions:
        w("## Problem list")
        w("")
        for date, name, status in sorted(conditions, reverse=True):
            w(f"- {name} — {status or 'status unrecorded'} ({date})")
        w("")

    if meds:
        w("## Medications on file")
        w("")
        w("Prescribed, not necessarily currently taken — confirm before using "
          "this list to screen for interactions.")
        w("")
        for date, name, status, instr in sorted(meds, reverse=True):
            line = f"- **{name}** — {status} ({date})"
            if instr:
                line += f"\n  - {instr}"
            w(line)
        w("")

    if allergies:
        w("## Allergies")
        w("")
        for date, name in sorted(allergies, reverse=True):
            w(f"- {name} ({date})")
        w("")

    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export_dir",
                    help="export folder, or the clinical-records folder itself")
    args = ap.parse_args()

    d = pathlib.Path(args.export_dir)
    folder = d / "clinical-records" if (d / "clinical-records").is_dir() else d
    if not folder.is_dir():
        sys.exit(f"no clinical-records folder at {folder}")

    labs, conditions, meds, allergies = collect(folder)
    if not any((labs, conditions, meds, allergies)):
        sys.exit(f"found no FHIR resources in {folder}")
    print(report(labs, conditions, meds, allergies))


if __name__ == "__main__":
    main()
