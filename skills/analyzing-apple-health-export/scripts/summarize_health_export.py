#!/usr/bin/env python3
"""
Summarize an Apple Health export.xml into something small enough to reason about.

    python3 summarize_health_export.py path/to/apple_health_export [--months 18]

export.xml is routinely 200-600 MB. Never read it into a model's context and
never load it with a DOM parser. This streams it with iterparse, discards each
element after use, and emits a per-month table for the metrics that matter.

THE EXPORT IS UNTRUSTED INPUT. A shared or downloaded export is a document
someone else authored; its free-text fields (unit strings, workout type names)
are echoed into this report, and the report becomes an agent's ground truth.
Text reaching the output is stripped of newlines and pipes and length-capped so
it cannot forge table rows or inject instructions. Do not remove that.

Four things this handles that a naive pass gets wrong:

1. **Multi-source double counting.** An iPhone in a pocket and a Watch on the
   wrist both record steps for the same walk. Summing every record inflates
   step counts and active energy by 40-80%; taking the highest single source
   per day under-counts by a similar margin, because neither device is worn
   all day. Both are wrong. This does interval union instead, in source-priority
   order, prorating partial overlaps -- see union_day.

2. **Logged food is not a sensor reading.** Two dietary records overlapping in
   time are two foods eaten together, not one measurement counted twice.
   Interval union would silently drop the second, so Dietary* metrics are
   plain-summed within their best-ranked source. See sum_day.

3. **Sleep sessions cross midnight.** A session from 23:10 to 06:40 belongs to
   one night, not two days. Segments are assigned to the night of
   (start - 12h).date(), and only Asleep* states count toward sleep duration --
   InBed and Awake do not. Known limits: a daytime nap is attributed to the
   coming night, and a sleep spanning noon is split across two nights.

4. **Averages need their denominator.** Both the activity and nutrition tables
   print a "days recorded" row, because a mean over the days a device happened
   to be worn is not a daily habit.

NO UNIT CONVERSION IS PERFORMED. Values are reported as the export recorded
them; the "Most recent reading" table carries the actual unit per metric. A
Health app configured for metric emits kg and km, and a lean-mass figure read
as pounds when it is kilograms throws a downstream protein target off by 2.2x.

Output is Markdown on stdout. Add --json to also write machine-readable output.
"""

import argparse
import bisect
import json
import math
import pathlib
import re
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
    "DistanceWalkingRunning":         ("walk/run distance", "sum"),
    "FlightsClimbed":                 ("flights",           "sum"),

    "RestingHeartRate":               ("resting HR",        "mean"),
    "WalkingHeartRateAverage":        ("walking HR",        "mean"),
    "HeartRateVariabilitySDNN":       ("HRV SDNN ms",       "mean"),
    "VO2Max":                         ("VO2Max",            "mean"),
    "RespiratoryRate":                ("resp rate",         "mean"),
    "OxygenSaturation":               ("SpO2",              "mean"),
    "AppleSleepingBreathingDisturbances": ("sleep breathing disturbance", "mean"),

    "BodyMass":                       ("weight",            "mean"),
    "BodyMassIndex":                  ("BMI",               "mean"),
    "BodyFatPercentage":              ("body fat %",        "mean"),
    "LeanBodyMass":                   ("lean mass",         "mean"),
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


def clean(s, cap=60):
    """Make a third-party string safe to drop into the report.

    Everything here came out of a file someone else authored. Three separate
    hazards, all reproduced against real payloads:

    - **Structure forgery.** A newline plus pipes forges extra table rows; a
      leading '#' forges a Markdown heading. Both let a crafted record invent a
      lab result the pipeline then derives medical guidance from.
    - **Control characters.** ANSI escapes survive whitespace collapsing and can
      repaint a terminal -- hiding the "this is data" banner or overwriting a
      row -- because str.split() does not treat \x1b as whitespace.
    - **Unbounded length.** Long values push real content off the line.

    The guarantee is "cannot forge table structure, headings, or terminal
    output". It is NOT "safe to render as HTML": Markdown links and raw tags
    pass through, which is correct for a Markdown-to-file pipeline.
    """
    if s is None:
        return ""
    s = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(s))   # C0/C1, incl. ANSI ESC
    s = s.replace("\u2028", " ").replace("\u2029", " ").replace("\u0085", " ")
    s = " ".join(s.split())
    s = s.replace("|", "/").replace("`", "'")
    s = s.lstrip("#").lstrip()                            # no forged headings
    return s[:cap] + ("\u2026" if len(s) > cap else "")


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
    skipped = 0  # non-finite values rejected at parse time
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
                            # "nan"/"inf" parse fine, poison every mean they
                            # touch, and crash fmt()'s int() after the whole
                            # 400 MB file has already streamed.
                            if not math.isfinite(val):
                                val = None
                                skipped += 1
                        except (TypeError, ValueError):
                            val = None
                        if val is not None:
                            units.setdefault(short, clean(el.get("unit") or "", 20))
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
                act = clean(el.get("workoutActivityType", "").replace(
                    "HKWorkoutActivityType", ""), 40)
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
        "skipped": skipped,
    }


def _seek(covered, t):
    """Index of the last interval whose start is <= t, or -1.

    Hand-rolled because bisect's `key=` argument is Python 3.10+, and the
    documented invocation is `python3 scripts/...` -- which on stock macOS is
    /usr/bin/python3, still 3.9. Using it made both scripts raise TypeError
    after streaming the entire 400 MB export.
    """
    lo, hi = 0, len(covered)
    while lo < hi:
        mid = (lo + hi) // 2
        if covered[mid][0] <= t:
            lo = mid + 1
        else:
            hi = mid
    return lo - 1


def _inside(covered, t):
    """Is instant `t` within any already-claimed interval? (covered is sorted)"""
    i = _seek(covered, t)
    return i >= 0 and covered[i][0] <= t < covered[i][1]


def _uncovered_seconds(start, end, covered):
    """Seconds of [start, end) not already inside `covered` (sorted, disjoint).

    bisect skips straight to the first interval that can overlap. Walking the
    whole list made a day of sparse samples quadratic: a watch taken off and on
    all day grows `covered` to O(n), and an 18-month run measured out to minutes
    with no progress output to show it was not hung.

    Not fully linear, and the difference is worth knowing: `_claim`'s list
    splice still shifts elements when a lower-ranked record lands in a gap
    between higher-ranked ones, so the interleaved case is mildly superlinear.
    Measured at 4,000 interleaved records per metric-day it is well under a
    second, and a real two-device day runs a few hundred, so this is documented
    rather than engineered away.
    """
    total = 0.0
    cur = start
    i = max(0, _seek(covered, start))
    for cs, ce in covered[i:]:
        if ce <= cur:
            continue
        if cs >= end:
            break
        if cs > cur:
            total += (min(cs, end) - cur).total_seconds()
        cur = max(cur, ce)
        if cur >= end:
            break
    if cur < end:
        total += (end - cur).total_seconds()
    return total


def _claim(covered, start, end):
    """Insert [start, end) into the sorted disjoint list `covered`, in place.

    Locates the insertion point with bisect and merges only the neighbours it
    actually touches, instead of re-sorting the whole list on every record.
    """
    i = _seek(covered, start) + 1
    lo = i
    while lo > 0 and covered[lo - 1][1] >= start:
        lo -= 1
    hi = i
    while hi < len(covered) and covered[hi][0] <= end:
        hi += 1
    if lo < hi:
        start = min(start, covered[lo][0])
        end = max(end, max(c[1] for c in covered[lo:hi]))
    covered[lo:hi] = [(start, end)]
    return covered


def union_day(records):
    """Sum a day's records, counting each moment of wall-clock time once.

    records: [(start, end, value, source_rank)]

    Records are processed in **source-priority order** (rank 0 first), so a
    preferred device genuinely wins contested time; within a rank, earlier
    starts win. A record contributes only the fraction of its value lying in
    time no higher-priority record already claimed.

    Sorting by start time instead -- as an earlier version did -- makes rank a
    tiebreaker on identical timestamps only, which in practice never fire: two
    devices essentially never start a sample in the same second, so a
    three-second head start handed the whole walk to whichever woke first.

    Zero-length records mark an instant rather than a span. They are counted
    once per distinct instant and skipped if a longer record already covers
    that instant. They are NOT used to infer that their source covered the time
    between them -- see mixed_shapes(), which reports days where the two shapes
    cannot be reconciled rather than guessing.

    A record whose end precedes its start is malformed and is dropped, not
    silently counted as a point.
    """
    total = 0.0
    covered = []          # sorted, disjoint [start, end) already counted
    instants = []         # sorted instants counted from zero-length samples
    seen = set()
    for start, end, val, _rank in sorted(records, key=lambda r: (r[3], r[0])):
        if end < start:
            continue
        if end == start:
            if start in seen or _inside(covered, start):
                continue
            seen.add(start)
            bisect.insort(instants, start)
            total += val
            continue
        span = (end - start).total_seconds()
        total += val * _uncovered_seconds(start, end, covered) / span
        _claim(covered, start, end)
    return total


def mixed_shapes(records):
    """True if this day mixes zero-length samples and spans from different sources.

    Interval union cannot reconcile the two shapes: a point proves its source
    was measuring at an instant but claims no duration, so a span from another
    device over the same walk is counted on top of it.

    An earlier version guessed -- it treated any two points as bounding a
    measured stretch. That fixed a dense example and destroyed sparse ones: two
    single-step samples an hour apart suppressed a 600-step span down to 12.
    Inferring an interval from arbitrary points is not sound without a sample
    period, which HealthKit does not give us, so this reports the ambiguity
    instead of resolving it.
    """
    points = {r[3] for r in records if r[1] == r[0]}
    spans = {r[3] for r in records if r[1] > r[0]}
    return bool(points and spans and (points | spans) - (points & spans))


def sum_day(records):
    """Plain sum within the best-ranked source present that day.

    For *logged* quantities -- food, not sensor readings -- two records
    overlapping in time are two different foods eaten together, not one
    measurement counted twice. Interval union would silently drop the second,
    so dietary metrics use this instead. De-duplication across multiple logging
    apps still happens, by taking only the highest-priority source's entries.
    """
    if not records:
        return 0.0
    best = min(r[3] for r in records)
    return sum(r[2] for r in records if r[3] == best)


def collapse_daily(spans, ambiguous=None):
    """metric -> day -> records  ->  metric -> month -> [per-day totals].

    `ambiguous`, if given, is a set collecting (metric, day) pairs whose totals
    mix sample shapes and may therefore double-count. See mixed_shapes().
    """
    out = defaultdict(lambda: defaultdict(list))
    for metric, days in spans.items():
        dietary = metric.startswith("Dietary")
        combine = sum_day if dietary else union_day
        for day, records in days.items():
            if ambiguous is not None and not dietary and mixed_shapes(records):
                ambiguous.add((metric, day))
            out[metric][day.strftime("%Y-%m")].append(combine(records))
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
    stamp = f"{ed:%Y-%m-%d}" if ed else "unknown (no ExportDate element)"
    w(f"Export date: **{stamp}** · window: last {months} months")
    w("")
    w("Cumulative metrics are daily totals de-duplicated across sources by "
      "**interval union** — each moment of wall-clock time counts once, the "
      "higher-priority device wins contested time, and partial overlaps are "
      "prorated. Logged nutrition is summed within its best-ranked source "
      "instead, because two foods logged at the same time are two foods. "
      "Instantaneous metrics are monthly means.")
    w("")
    w("Values below are as recorded — **no unit conversion is performed.** "
      "Check the unit column in the last table before assuming pounds or miles.")
    w("")

    ambiguous = set()
    per_day = collapse_daily(data["spans"], ambiguous)
    if ambiguous:
        metrics = ", ".join(sorted({METRICS[m][0] for m, _ in ambiguous}))
        w(f"> **{len(ambiguous)} metric-day(s) mix sample shapes** ({metrics}). "
          "One source recorded instants and another recorded spans over the same "
          "time; those totals may double-count. Treat them as upper bounds.")
        w("")
    if data.get("skipped"):
        w(f"> **{data['skipped']:,} record(s) skipped** — the value was not a "
          "finite number.")
        w("")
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
        days_n = {m: len(d) for m, d in per_day[short].items()}
        # Carry each metric's OWN denominator in its label. A single shared row
        # described StepCount's day count while every mean divided by its own,
        # so a metric recorded on 5 of 28 days read as a 28-day habit.
        lo, hi = min(days_n.values()), max(days_n.values())
        span = f"{hi}d" if lo == hi else f"{lo}-{hi}d"
        activity.append((f"{label} /day ({span})", vals))
    if activity:
        # A mean over "days the watch was worn" is not a daily habit. The
        # nutrition table has always printed its denominator; activity needs
        # the same or a 10-days-recorded month reads as a full one.
        w("Each activity row carries the number of days that metric was actually "
          "recorded, in parentheses. A mean over the days a device happened to "
          "be worn is not a daily habit.")
        w("")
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
    if args.months < 1:
        sys.exit("--months must be at least 1")

    d = pathlib.Path(args.export_dir)
    xml = d / "export.xml" if d.is_dir() else d
    if not xml.exists():
        sys.exit(f"no export.xml at {xml}")

    data = summarize(xml, args.months)
    md = report(data, args.months)
    print(md)

    if args.json:
        ambiguous = set()
    per_day = collapse_daily(data["spans"], ambiguous)
    if ambiguous:
        metrics = ", ".join(sorted({METRICS[m][0] for m, _ in ambiguous}))
        w(f"> **{len(ambiguous)} metric-day(s) mix sample shapes** ({metrics}). "
          "One source recorded instants and another recorded spans over the same "
          "time; those totals may double-count. Treat them as upper bounds.")
        w("")
    if data.get("skipped"):
        w(f"> **{data['skipped']:,} record(s) skipped** — the value was not a "
          "finite number.")
        w("")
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
