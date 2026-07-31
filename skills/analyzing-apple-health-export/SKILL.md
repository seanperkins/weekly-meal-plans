---
name: analyzing-apple-health-export
description: Use when someone shares an Apple Health export (export.xml, clinical-records/, workout-routes/), a Health app data dump, or asks what their health data, labs, wearable history, or bloodwork say about them.
---

# Analyzing an Apple Health export

## Overview

An Apple Health export is two very different datasets in one folder: a
multi-hundred-megabyte XML firehose of device readings, and a folder of FHIR
JSON documents holding real clinical labs. Both are far too large to read
directly. Summarize each with a script, reason about the summary.

**The core discipline: never read the raw data into context.** `export.xml` is
routinely 200–600 MB. `clinical-records/` is routinely 150–500 JSON files.
Reading either burns six figures of tokens and buries the ten numbers that
matter.

## What's in the folder

| Path | What it is | How to handle |
|---|---|---|
| `export.xml` | Every device reading ever synced. 200–600 MB. | `summarize_health_export.py` |
| `clinical-records/*.json` | FHIR resources — labs, conditions, prescriptions. | `summarize_clinical_records.py` |
| `export_cda.xml` | A redundant CDA rendering of the same clinical data. | Ignore it. |
| `workout-routes/*.gpx` | GPS traces per outdoor workout. | Ignore unless asked about routes. |
| `electrocardiograms/*.csv` | Raw ECG waveforms. | Ignore — you cannot read an ECG. |

## Do this

```sh
python3 scripts/summarize_health_export.py    ~/path/apple_health_export --months 18
python3 scripts/summarize_clinical_records.py ~/path/apple_health_export
```

The first takes about 10 seconds on a 400 MB file and returns ~5 KB of monthly
tables. The second returns a lab table with reference ranges and flags. Read
both outputs; that is your dataset.

Run `--help` on either for the remaining options.

## The multi-source trap

**This is the mistake to care about.** An iPhone in a pocket and a Watch on the
wrist both record steps, distance, and active energy for the same walk. Three
ways to combine them, only one defensible:

| Method | Effect | |
|---|---|---|
| Sum every record | Inflates cumulative metrics 40–80% | ❌ |
| Take the best single source per day | Under-counts — neither device is worn all day | ❌ |
| Union the time intervals, prorating partial overlaps | What HealthKit itself does | ✅ |

The shipped script does interval union. This is not a rounding difference. On
one real export, naive summing reported **6,340 steps/day** where the true
figure was **4,563** — and a plan was written around a "return to form" that
had never happened.

**Only cumulative metrics are affected.** Instantaneous readings — resting
heart rate, VO2Max, weight, labs — have no double-counting problem and can be
trusted as reported.

If you ever compute a cumulative metric by hand instead of using the script,
say which method you used and why.

## Reading the output honestly

- **Check the days-logged row before quoting any nutrition average.** Health
  nutrition data is only present on days the person logged food. A month with
  3 logged days says nothing about habitual intake, and the script prints the
  count precisely so you cannot forget this.
- **Every lab carries a draw date.** A value from ten months ago describes ten
  months ago. Say so, especially when something has changed since — weight
  loss, a new medication, a dose escalation.
- **Reference-range flags are the reporting lab's own ranges**, which are
  assay-specific. "Outside the printed range" is the claim; "abnormal" is a
  clinician's call.
- **Medications are prescriptions on file, not confirmed current use.**
  Statuses go stale, and a `stopped` entry may have been replaced by an
  equivalent drug under a brand name. Confirm the list with the person before
  screening anything against it.
- **Absence is not zero.** A metric with no rows means it was never recorded,
  not that the value was low.

## Common mistakes

| Mistake | Consequence |
|---|---|
| `Read`-ing export.xml or globbing clinical-records into context | Blown context, no analysis |
| Parsing export.xml with a DOM parser (`ET.parse`, `BeautifulSoup`) | Memory blowup on a 400 MB file |
| `el.clear()` without also clearing the root | Memory still grows to file size — drained elements stay attached |
| Summing steps across sources | 40–80% overstatement, wrong conclusions |
| Averaging nutrition over logged days only, without saying so | A "2,400 kcal/day habit" from four logged days |
| Treating an old lab as current | Advice aimed at a body that has since changed |

## Next

Hand the two summaries to **building-a-health-plan** to turn findings into
targets. That skill also covers the safety framing this data requires.
