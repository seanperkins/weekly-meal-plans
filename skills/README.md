# health-plan — Claude Code plugin

Five skills that take someone from a health data export to a printable weekly
meal plan whose numbers are true.

## Install

```
/plugin marketplace add seanperkins/weekly-meal-plans
/plugin install health-plan@weekly-meal-plans
```

## The pipeline

```
Apple Health export
        │
        ▼
analyzing-apple-health-export     summarize 400 MB of XML + FHIR labs
        │                          into ~5 KB you can actually reason about
        ▼
building-a-health-plan            findings → targets, training, supplements
        │                          screened against medications, and the
        │                          "ask your doctor" items that outrank food
        ▼
designing-meal-plan-options       3–4 genuinely different plans, compared
        │                          honestly  ── PERSON CHOOSES ──┐
        ▼                                                        │
building-a-meal-plan-site         the chosen plan as data: every macro
        │                          computed from ingredient weights
        ▼
reviewing-a-meal-plan             recompute independently before publishing
        │
        ▼
   printable weekly sheet + grocery list + PDF
```

Each skill works alone. Someone who already knows their targets can start at
`designing-meal-plan-options`; someone reviewing a plan they didn't write can
use `reviewing-a-meal-plan` on its own.

## What ships with them

| | |
|---|---|
| `analyzing-apple-health-export/scripts/` | Two extractors. Stream `export.xml` without loading it; pull labs, conditions and prescriptions out of FHIR JSON. |
| `building-a-health-plan/references/` | How to screen supplements against a medication list. |
| `building-a-meal-plan-site/assets/` | `build.py`, `pdf.sh`, `style.css`, seed recipes and week, and ~110 foods of USDA per-100 g data spanning East/SE Asian, Latin, South Asian and Middle Eastern staples as well as Mediterranean. |
| `building-a-meal-plan-site/references/` | Full data model reference. |
| `tests/` | 60 regression tests, one per defect found across three review rounds. `for t in tests/test_*.py; do python3 $t; done` |

## The three ideas worth stealing

**Every macro is computed from ingredient weights, never typed.** Nutrition
lives in one per-100 g table; recipes reference it by ingredient and gram
weight; day totals are the sum of their meals at build time. There is no
`macros` field anywhere to drift, and a portion change that breaks a target
exits 1 instead of shipping.

This exists because the first version of this plan had hand-entered macro
tables, and an independent review found they had drifted badly — day totals
that didn't equal their own meals, protein figures assuming cooked weights
against recipes using raw ones, and a snack line claiming 0 g carb for a bowl
of yogurt and berries.

**Treat the export as hostile.** The advertised entry point is a file someone
else gave you. Free text in a FHIR record — a lab name, a dosage line — is
copied into the agent's context and drives medical guidance downstream, so a
crafted record can forge a lab row or plant a fake instruction. Both extractors
strip newlines and pipes, defang headings, and cap length before anything
reaches the report, and the report opens by stating it is data, not
instructions.

**Multi-source health data double-counts.** An iPhone and a Watch both record
the same walk. Summing inflates steps 40–80%; taking the best single source
under-counts. The extractor unions the time intervals in source-priority order.
On the export these skills were built from, naive summing reported 6,340
steps/day against a de-duplicated 4,531 — and a plan was written around a
"return to form" that had never happened.

## Privacy

Labs, diagnoses, and medications stay local. Every skill writes personal
documents to a **gitignored** path, and this repo ignores `private/`. A
published meal plan is fine; the bloodwork behind it is not.

## Not medical advice

These skills produce general nutrition and fitness information, and are
explicitly designed to route medical decisions to a clinician rather than make
them. The "ask your doctor" section is a required output, not an optional one.
