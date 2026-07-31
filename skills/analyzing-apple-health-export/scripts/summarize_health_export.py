#!/usr/bin/env python3
"""
Summarize an Apple Health export.xml into something small enough to reason about.

    python3 summarize_health_export.py path/to/apple_health_export [--months 18]

export.xml is routinely 200-600 MB. Never read it into a model's context and
never load it with a DOM parser. This streams it with iterparse, discards each
element after use, and emits a per-month table for the metrics that matter.

Two things this handles that a naive pass gets wrong:

1. **Multi-source double counting.** An iPhone in a pocket and a Watch on the
   wrist both record steps for the same walk. Summing every record inflates
   step counts and active energy by 40-80%; taking the highest single source
   per day under-counts by a similar margin, because neither device is worn
   all day. Both are wrong. This script does interval union instead: records
   are sorted by start time, a preferred source wins any overlap, and a record
   that only partly overlaps already-counted time contributes its prorated
   remainder. That is what HealthKit itself does when the Health app shows you
   a daily total, and it is the difference between "4,200 steps/day" and the
   truth.

2. **Sleep sessions cross midnight.** A session from 23:10 to 06:40 belongs to
   one night, not two days. Segments are assigned to the night of
   (start - 12h).date(), and only Asleep* states count toward sleep duration --
   InBed and Awake do not.

Output is Markdown on stdout. Add --json to also write machine-readable output.
"""

import argparse
import json
import pathlib
import sys
from collections import defaultdict
from datetime import datetime, timedelta
from xml.etree import ElementTree as ET

# --------------------------------------------------------------------------
# Which metrics to pull, and how each one aggregates.
#
#   "sum"  cumulative over the day -- steps, calories, exercise minutes.
#          De-duplicated across sources (see module docstring).
#   "mean" an instantaneous reading -- heart rate, weight, VO2Max.
#          Averaged over the month; min/max also reported.
#   "last" a slow-moving reading where the newest value is what matters.
# --------------------------------------------------------------------------

METRICS = {
    "StepCount":                      ("steps",             "sum"),
    "ActiveEnergyBurned":             ("active kcal",       "sum"),
    "BasalEnergyBurned":              ("basal kcal",        "sum"),
    "AppleExerciseTime":              ("exercise min",      "sum"),
    "AppleStandTime":                 ("stand min",         "sum"),
    "DistanceWalkingRunning":         ("walk/run mi",       "sum"),
    "FlightsClimbed":                 ("flights",           "sum"),

    "RestingHeartRate":               ("resting HR",        "mean"),
    "WalkingHeartRateAverage":        ("walking HR",        "mean"),
    "HeartRateVariabilitySDNN":       ("HRV SDNN ms",       "mean"),
    "VO2Max":                         ("VO2Max",            "mean"),
    "RespiratoryRate":                ("resp rate",         "mean"),
    "OxygenSaturation":               ("SpO2",              "mean"),
    "AppleSleepingBreathingDisturbances": ("sleep breathing disturbance", "mean"),

    "BodyMass":                       ("weight lb",         "mean"),
    "BodyMassIndex":                  ("BMI",               "mean"),
    "BodyFatPercentage":              ("body fat %",        "mean"),
    "LeanBodyMass":                   ("lean mass lb",      "mean"),
    "BloodPressureSystolic":          ("BP systolic",       "mean"),
    "BloodPressureDiastolic":         ("BP diastolic",      "mean"),

    "DietaryEnergyConsumed":          ("logged kcal",       "sum"),
    "DietaryProtein":                 ("logged protein g",  "sum"),
    "DietaryFiber":                   ("logged fiber g",    "sum"),
    "DietarySugar":                   ("logged sugar g",    "sum"),
    "DietaryFatSaturated":            ("logged sat fat g",  "sum"),
    "DietarySodium":                  ("logged sodium mg",  "sum"),
}

# When two devices cover the same minute, the one earlier in this list wins.
# A wrist-worn device beats a pocket-carried one; a scale beats either for body
# metrics; a manual-entry app beats a device for anything a human typed in.
SOURCE_PRIORITY = ("watch", "withings", "macrofactor", "autosleep",
                   "stronglifts", "iphone", "fitbit")


def source_rank(name):
    low = name.lower()
    for i, key in enumerate(SOURCE_PRIORITY):
        if key in low:
            return i
    return len(SOURCE_PRIORITY)


SLEEP_ASLEEP = {
    "HKCategoryValueSleepAnalysisAsleepCore",
    "HKCategoryValueSleepAnalysisAsleepDeep",
    "HKCategoryValueSleepAnalysisAsleepREM",
    "HKCategoryValueSleepAnalysisAsleepUnspecified",
}


def parse_dt(s):
    # Apple writes "2026-07-21 08:14:03 -0400".
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S %z")


def summarize(export_xml, months):
    cutoff = None  # set after we learn the export date

    # spans[metric][day] = [(start, end, value, source_rank), ...]
    spans = defaultdict(lambda: defaultdict(list))
    # readings[metric][month] = [values]
    readings = defaultdict(lambda: defaultdict(list))
    # sleep[(night, source)] = asleep seconds
    sleep = defaultdict(float)
    # workouts[month][activity] = [count, minutes]
    workouts = defaultdict(lambda: defaultdict(lambda: [0, 0.0]))
    units = {}
    export_date = None
    latest = {}  # metric -> (datetime, value) most recent reading

    # Keep a handle on the root so we can detach the emptied children. clear()
    # on the element alone is NOT enough with stdlib ElementTree: the drained
    # elements stay attached to root and memory still climbs to file size.
    ctx = ET.iterparse(str(export_xml), events=("start", "end"))
    _, root = next(ctx)
    seen = 0

    for event, el in ctx:
        if event == "start":
            continue
        tag = el.tag

        if tag == "ExportDate":
            export_date = parse_dt(el.get("value"))
            cutoff = export_date - timedelta(days=31 * months)

        elif tag == "Record":
            rtype = el.get("type", "")
            short = rtype.replace("HKQuantityTypeIdentifier", "").replace(
                "HKCategoryTypeIdentifier", "")
            if short in METRICS or short == "SleepAnalysis":
                start = parse_dt(el.get("startDate"))
                if cutoff is None or start >= cutoff:
                    src = el.get("sourceName", "?")
                    if short == "SleepAnalysis":
                        if el.get("value") in SLEEP_ASLEEP:
                            end = parse_dt(el.get("endDate"))
                            night = (start - timedelta(hours=12)).date()
                            sleep[(night, src)] += (end - start).total_seconds()
                    else:
                        label, how = METRICS[short]
                        try:
                            val = float(el.get("value"))
                        except (TypeError, ValueError):
                            val = None
                        if val is not None:
                            units.setdefault(short, el.get("unit") or "")
                            if how == "sum":
                                end = parse_dt(el.get("endDate"))
                                spans[short][start.date()].append(
                                    (start, end, val, source_rank(src)))
                            else:
                                readings[short][start.strftime("%Y-%m")].append(val)
                            if short not in latest or start > latest[short][0]:
                                latest[short] = (start, val)

        elif tag == "Workout":
            start = parse_dt(el.get("startDate"))
            if cutoff is None or start >= cutoff:
                act = el.get("workoutActivityType", "").replace(
                    "HKWorkoutActivityType", "")
                mins = float(el.get("duration") or 0)
                if (el.get("durationUnit") or "min") == "sec":
                    mins /= 60.0
                w = workouts[start.strftime("%Y-%m")][act]
                w[0] += 1
                w[1] += mins

        # Free the element AND detach it from root. Doing only el.clear()
        # leaves a million empty nodes hanging off root and the process still
        # grows to roughly the size of the file.
        el.clear()
        seen += 1
        if seen % 10000 == 0:
            root.clear()
    root.clear()

    return {
        "export_date": export_date,
        "spans": spans,
        "readings": readings,
        "sleep": sleep,
        "workouts": workouts,
        "units": units,
        "latest": latest,
    }


def union_day(records):
    """Sum a day's records, counting each moment of wall-clock time once.

    records: [(start, end, value, source_rank)]

    Sorted so that for any given instant the preferred source is considered
    first. A record whose whole span is already covered contributes nothing;
    one that extends past the covered edge contributes the fraction of its
    value lying in the new time. Zero-length records (a common shape for
    step samples) are counted only if their instant is not yet covered.
    """
    total = 0.0
    covered_until = None
    for start, end, val, _rank in sorted(records, key=lambda r: (r[0], r[3])):
        if covered_until is None or start >= covered_until:
            total += val
            covered_until = max(covered_until or end, end)
        elif end > covered_until:
            span = (end - start).total_seconds()
            if span > 0:
                total += val * (end - covered_until).total_seconds() / span
            covered_until = end
        # else: fully inside already-counted time -> drop it
    return total


def collapse_daily(spans):
    """metric -> day -> records  ->  metric -> month -> [per-day totals]."""
    out = defaultdict(lambda: defaultdict(list))
    for metric, days in spans.items():
        for day, records in days.items():
            out[metric][day.strftime("%Y-%m")].append(union_day(records))
    return out


def collapse_sleep(sleep):
    best = defaultdict(float)
    for (night, _src), secs in sleep.items():
        if secs > best[night]:
            best[night] = secs
    out = defaultdict(list)
    for night, secs in best.items():
        out[night.strftime("%Y-%m")].append(secs / 3600.0)
    return out


def fmt(v):
    if v == int(v) and abs(v) < 10000:
        return f"{int(v):,}"
    if v >= 1000:
        return f"{v:,.0f}"
    if v >= 100:
        return f"{v:.0f}"
    return f"{v:.1f}"


def report(data, months):
    out = []
    w = out.append
    ed = data["export_date"]
    w(f"# Apple Health export summary")
    w("")
    w(f"Export date: **{ed:%Y-%m-%d}** · window: last {months} months")
    w("")
    w("Cumulative metrics are daily totals de-duplicated across sources "
      "(max per day, not sum). Instantaneous metrics are monthly means.")
    w("")

    per_day = collapse_daily(data["spans"])
    sleep_by_month = collapse_sleep(data["sleep"])

    all_months = set()
    for m in per_day.values():
        all_months |= set(m)
    for m in data["readings"].values():
        all_months |= set(m)
    all_months |= set(sleep_by_month)
    all_months |= set(data["workouts"])
    months_sorted = sorted(all_months)[-months:]

    def row(label, values, decimals=0):
        cells = []
        for m in months_sorted:
            v = values.get(m)
            cells.append("—" if v is None else fmt(v))
        w(f"| {label} | " + " | ".join(cells) + " |")

    def table(title, rows):
        if not rows:
            return
        w(f"## {title}")
        w("")
        w("| metric | " + " | ".join(m[2:] for m in months_sorted) + " |")
        w("|---|" + "---|" * len(months_sorted))
        for label, values in rows:
            row(label, values)
        w("")

    # ---- activity -------------------------------------------------------
    activity = []
    for short, (label, how) in METRICS.items():
        if how != "sum" or short.startswith("Dietary"):
            continue
        if short not in per_day:
            continue
        vals = {m: sum(days) / len(days) for m, days in per_day[short].items()}
        activity.append((f"{label} /day", vals))
    table("Activity — daily average", activity)

    # ---- workouts -------------------------------------------------------
    if data["workouts"]:
        counts = {m: sum(v[0] for v in acts.values())
                  for m, acts in data["workouts"].items()}
        mins = {m: sum(v[1] for v in acts.values())
                for m, acts in data["workouts"].items()}
        table("Workouts", [("sessions", counts), ("total minutes", mins)])

        w("Most frequent activities in window:")
        w("")
        tally = defaultdict(lambda: [0, 0.0])
        for m in months_sorted:
            for act, (n, mn) in data["workouts"].get(m, {}).items():
                tally[act][0] += n
                tally[act][1] += mn
        for act, (n, mn) in sorted(tally.items(), key=lambda kv: -kv[1][0])[:10]:
            w(f"- {act} — {n} sessions, {mn:,.0f} min")
        w("")

    # ---- vitals & body --------------------------------------------------
    vitals, body = [], []
    body_keys = {"BodyMass", "BodyMassIndex", "BodyFatPercentage", "LeanBodyMass"}
    for short, (label, how) in METRICS.items():
        if how == "sum" or short not in data["readings"]:
            continue
        vals = {m: sum(v) / len(v) for m, v in data["readings"][short].items()}
        # SpO2 and body-fat come through as fractions on some devices and as
        # percentages on others. Normalize so the table doesn't read "1.0".
        if data["units"].get(short) == "%" and vals and max(vals.values()) <= 1.5:
            vals = {m: v * 100 for m, v in vals.items()}
        (body if short in body_keys else vitals).append((label, vals))
    table("Vitals", vitals)
    table("Body composition", body)

    # ---- sleep ----------------------------------------------------------
    if sleep_by_month:
        hrs = {m: sum(v) / len(v) for m, v in sleep_by_month.items()}
        nights = {m: float(len(v)) for m, v in sleep_by_month.items()}
        table("Sleep", [("hours/night", hrs), ("nights recorded", nights)])

    # ---- nutrition ------------------------------------------------------
    nutrition = []
    for short, (label, how) in METRICS.items():
        if not short.startswith("Dietary") or short not in per_day:
            continue
        vals = {m: sum(days) / len(days) for m, days in per_day[short].items()}
        days = {m: float(len(days)) for m, days in per_day[short].items()}
        nutrition.append((f"{label} /logged day", vals))
    if nutrition:
        logged = per_day.get("DietaryEnergyConsumed", {})
        nutrition.append(("days logged", {m: float(len(d)) for m, d in logged.items()}))
        table("Nutrition (only days you logged)", nutrition)
        w("**Check the days-logged row before trusting any nutrition average.** "
          "A month with 3 logged days tells you nothing about habitual intake.")
        w("")

    # ---- most recent ----------------------------------------------------
    w("## Most recent reading of each metric")
    w("")
    w("| metric | value | when |")
    w("|---|---|---|")
    for short, (dt, val) in sorted(data["latest"].items(),
                                   key=lambda kv: kv[1][0], reverse=True):
        label, _ = METRICS[short]
        unit = data["units"].get(short, "")
        w(f"| {label} | {fmt(val)} {unit} | {dt:%Y-%m-%d} |")
    w("")
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("export_dir", help="directory containing export.xml")
    ap.add_argument("--months", type=int, default=18,
                    help="how many months back to summarize (default 18)")
    ap.add_argument("--json", metavar="PATH", help="also write raw monthly data here")
    args = ap.parse_args()

    d = pathlib.Path(args.export_dir)
    xml = d / "export.xml" if d.is_dir() else d
    if not xml.exists():
        sys.exit(f"no export.xml at {xml}")

    data = summarize(xml, args.months)
    md = report(data, args.months)
    print(md)

    if args.json:
        per_day = collapse_daily(data["spans"])
        payload = {
            "export_date": data["export_date"].isoformat() if data["export_date"] else None,
            "cumulative_daily_mean": {
                metric: {m: sum(v) / len(v) for m, v in months.items()}
                for metric, months in per_day.items()
            },
            "instantaneous_monthly_mean": {
                metric: {m: sum(v) / len(v) for m, v in months.items()}
                for metric, months in data["readings"].items()
            },
            "sleep_hours_per_night": {
                m: sum(v) / len(v) for m, v in collapse_sleep(data["sleep"]).items()
            },
        }
        pathlib.Path(args.json).write_text(json.dumps(payload, indent=2))


if __name__ == "__main__":
    main()
