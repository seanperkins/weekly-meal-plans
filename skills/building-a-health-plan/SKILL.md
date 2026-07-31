---
name: building-a-health-plan
description: Use when turning someone's labs, vitals, body composition, or health data into a personal plan — nutrition targets, training, supplements — or when they ask what they should be eating, doing, or taking given their numbers.
---

# Building a personal health plan

## Overview

The plan's job is to convert a pile of measurements into a small number of
targets, ranked by how much they actually matter, with the medical decisions
handed to a clinician rather than made for them.

**The organizing principle: rank by impact and be honest when diet and exercise
are not the biggest lever.** A plan that quietly omits "your cholesterol
medication is probably underdosed" because that isn't a lifestyle change is a
worse plan, however good its recipes are.

## The plan document

Seven sections, in this order. The order is the point — it puts the biggest
levers where they'll be read.

1. **Safety header** — not medical advice; current diagnoses and medications;
   an instruction to run this past a prescriber before acting.
2. **The one-paragraph version** — what the data shows and what the plan
   therefore is. If you can't write this paragraph, you don't understand the
   data yet.
3. **Exercise** — in priority order, with a weekly template.
4. **Nutrition targets** — a table of numbers with a *why* column, then the
   eating pattern that hits them.
5. **Supplements** — screened against the medication list. Include an
   explicit **Avoid** list.
6. **Ask your doctor** — the highest-impact items, ranked.
7. **What to measure in 90 days** — current value beside target value.

Write it to a **gitignored** path. See "Handling the data" below.

## Deriving nutrition targets

Each target needs a number and a reason traceable to that person's data.
Targets with no traceable reason are padding — cut them.

| Target | Typical basis |
|---|---|
| Calories | Estimated TDEE minus a deficit sized to the goal. Use the export's basal + active energy rather than a formula when you have it. |
| Protein | The lean-mass anchor. Grams per unit of *lean* mass, not body weight — and raised, not lowered, during weight loss or on an appetite-suppressing drug. |
| Fiber | Driven by lipids, glycemic control, and gut side effects of any current medication. |
| Saturated fat | Driven by ApoB / LDL and cardiac findings. |
| Added sugar | Driven by liver fat and triglycerides. |
| Sodium | Driven by blood pressure, and by what their logged intake actually was. |
| Alcohol | Driven by liver enzymes. Say "effectively zero" rather than "moderate" when the enzymes justify it. |

Then state the **eating pattern** that produces those numbers — foods to eat
most days, foods to minimize — and one worked sample day proving the targets
are reachable with real food. If you can't build a sample day that hits them,
the targets are wrong, not the person.

### Watch for the target that fights the medication

The most common failure is setting a protein or fiber target that is correct on
paper and unreachable in practice, because something is suppressing appetite or
slowing the gut. When that's the case, say so and give the workaround —
front-loading the macro into the meal of the day when symptoms are lowest,
ramping fiber over weeks rather than at once, planning easy high-protein food
for predictable bad days.

## Screening supplements against medications

**Always produce an Avoid list, not just a Take list.** The Take list is easy
and low-stakes. The Avoid list is where the harm is, and it is specific to that
person's prescriptions.

For each supplement you recommend, name the finding it addresses. A supplement
with no finding behind it doesn't go in the plan.

For the Avoid list, work through each medication on file and ask what commonly
sold supplement duplicates its mechanism, is cleared by the same organ, or
opposes it. See `references/supplement-interactions.md` for the recurring
classes and the reasoning pattern.

If a medication list came from an export, **confirm it with the person first** —
prescription records go stale, and screening against a wrong list is worse than
not screening.

## The "Ask your doctor" section

This section outranks everything above it, and should say so.

An item belongs here when it is (a) plausibly high-impact and (b) not a
lifestyle change — a dose that looks low against guidelines for that person's
risk, a lab that hasn't been repeated since something material changed, a
symptom pattern worth screening for, a side effect worth flagging.

Rank by expected impact. For each: the finding, the number, and the specific
question to ask. Not "discuss your cholesterol" but "ApoB is 100 with a
non-zero calcium score at 42; ask whether the statin dose should increase or
ezetimibe should be added."

**Frame these as questions to ask, never as changes to make.** You are
identifying what a clinician should weigh in on; you are not adjusting anyone's
prescription.

## Handling the data

This is somebody's medical record.

- Write plan documents and any lab summaries to a **gitignored** directory.
  Confirm the ignore rule is real before writing — `git check-ignore -v <path>`.
- Never publish labs, diagnoses, or medications to a site, artifact, or
  anywhere shared. A published meal plan is fine; the bloodwork behind it is not.
- Don't put diagnoses in filenames or commit messages.

## Common mistakes

| Mistake | Why it's wrong |
|---|---|
| Leading with the meal plan | Buries the items that matter more than food |
| Omitting medication questions because "that's not my lane" | The person loses the biggest lever in their plan |
| Targets with no stated why | Unmaintainable, and indistinguishable from generic advice |
| Protein target set per pound of *body* weight | Overshoots badly at higher body fat |
| A Take list with no Avoid list | The dangerous half is the one you skipped |
| Screening against unconfirmed prescription records | Stale list, false confidence |
| Recommending a supplement for a finding they don't have | Padding that costs money and credibility |
| Committing the plan to a public repo | Publishes a medical record |

## Next

Take the nutrition targets to **designing-meal-plan-options**. Do not start
writing recipes from the targets directly — the option gate comes first.
