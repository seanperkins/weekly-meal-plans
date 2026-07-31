---
name: reviewing-a-meal-plan
description: Use when about to publish or hand over a meal plan, recipe set, or nutrition document, and when asked to check whether a plan's macros, portions, or cooking instructions are correct.
---

# Reviewing a meal plan before it ships

## Overview

A meal plan is a document someone will follow literally, in a kitchen, for
weeks, in service of a health goal. Two error classes matter and neither is
visible by reading:

- **Numbers that don't survive recomputation** — the plan promises a target it
  doesn't deliver.
- **Instructions that don't survive a literal reading** — an undercooked
  chicken thigh.

**Recompute independently. Do not verify by re-reading.** Re-reading confirms
the plan is internally consistent with itself, which is the one thing that was
never in doubt. Every finding below was found by recomputing from raw
ingredients and comparing, and every one of them was invisible to careful
reading.

## The five checks

Work through all five. Show the arithmetic — a finding nobody can check is a
finding nobody will act on.

### 1. Do day totals equal the sum of their meals?

Re-add each day's meals from the recipes' own figures. Any day that doesn't
reconcile is either an arithmetic error or a silent inclusion — see check 3.

**Tolerance:** reconcile to ±1 in the last displayed digit per component. A day
total is the rounded sum of unrounded meals while each meal displays rounded, so
a four-meal day can differ by up to 2 kcal or 0.2 g of protein from pure
rounding. Opening findings on that is noise.

### 2. Does each recipe survive recomputation from its ingredients?

Recompute every recipe from raw ingredient weights against a standard
composition source. Compare to the stated figure.

**State your error bars first.** Cottage cheese at 1% vs 2%, tofu brand protein
density (10–17 g/100 g), canned bean drained weight, and farmed vs wild salmon
each move a recipe 5–15%. Flag as MAJOR only what exceeds that band, and say
where a finding is basis-dependent. A reviewer who flags everything gets ignored.

### 3. Are optional add-ons silently included in day totals?

The signature of this bug: a day total that is wrong by exactly the macros of
an item the recipe labels "optional". If adding the optional item makes the day
reconcile on three axes at once, that is not coincidence — the total was built
with it while the recipe presents it as a choice. A reader following the recipe
as written gets a different day from the one the table promises.

### 4. Is any raw weight carrying a cooked-weight claim?

**The most consequential error in this class, and the least visible.** Protein
is conserved through cooking; water is not. A recipe whose method starts from
raw meat but whose protein figure is only achievable at cooked density
overstates that meal by ~30% on its main ingredient.

Check each protein source: does the stated figure match the ingredient at the
density implied by the method? Aggregated across a week this is the difference
between hitting a protein target and missing it by 15 g/day.

### 5. Does every recipe have a doneness endpoint?

Time-and-temperature alone is not an endpoint — "6 oz chicken thighs" could be
one thick thigh or three small ones, and 20 minutes cooks those differently.
Every protein needs a verifiable endpoint: an internal temperature, or a
visual cue precise enough to act on.

Be precise about severity here. A recipe using a legitimate published technique
that omits a temperature has an **ambiguity** problem, not a food-safety
violation — the accurate finding is "missing or ambiguous doneness
verification", and the fix is one clause, not a rewrite. Overstating this
finding as CRITICAL discredits the rest of the review.

### Reviewing a computed plan

If the plan was built by **building-a-meal-plan-site**, checks 1 and 3 are
tautologically green — the build sums days from meals and there is no `macros`
field to drift. Don't spend the review there. The surfaces that *can* still be
wrong are the ones a human typed:

- **`display` vs `g`.** The line says "5¼ oz salmon"; the build prices `g: 150`.
  Only the grams count. A mismatch misleads whoever is holding the scale, and
  no guard catches it — check each `display` against its gram weight.
- **The target chips** at the top of each sheet are hand-written labels, not
  computed values. Compare them against the computed row beneath.
- **`ingredients.json` itself.** Every macro descends from these per-100 g
  numbers, so a wrong entry is wrong everywhere at once and reconciles
  perfectly with itself. Spot-check the highest-volume entries against USDA.
- **Raw-vs-cooked refs** — check 4 below, still the most consequential.

## Severity

| | |
|---|---|
| **CRITICAL** | Following the plan as written causes harm. Rare. Requires an actual unsafe instruction, not a missing one. |
| **MAJOR** | The plan misses a stated target, or an instruction can yield materially different results. |
| **MINOR** | Ambiguity, imprecision, or a basis-dependent discrepancy inside the error bars. |

Every finding needs: what's wrong, the arithmetic, the severity, and the
**minimum fix** — the smallest edit that resolves it. "Roast about 20 minutes,
until the thickest part reaches 165°F" is a minimum fix; "rewrite this recipe"
is not.

## Getting independent review

Recomputation is only independent if the reviewer doesn't inherit the author's
assumptions. If multiple reviewers are available, have them work from the plan
rather than from each other's findings, then reconcile — where they disagree on
severity, the disagreement itself is the useful output. Overturning an
overstated CRITICAL matters as much as confirming a real MAJOR.

Write review output to a **gitignored** directory, and confirm the rule is real
before writing — `git check-ignore -v <path>`. Reviews cite lab values and
personal targets; a review in an unignored scratch dir is one `git add -A` from
being published.

## After the review

**Fix the class, not the instance.** The right response to "four day totals
don't reconcile" is not to correct four numbers — it is to stop hand-entering
numbers. See **building-a-meal-plan-site**: derive every macro from ingredient
weights and the entire finding class becomes impossible.

Then re-run the review against the rebuilt plan. A fix that isn't re-checked
isn't verified.

## Common mistakes

| Mistake | Consequence |
|---|---|
| Verifying by re-reading | Confirms self-consistency, catches nothing |
| No stated error bars | Every rounding difference reads as a finding |
| Flagging normal technique as CRITICAL | Discredits the real findings |
| Findings without arithmetic | Unactionable, unfalsifiable |
| Findings without a minimum fix | Author doesn't know what "done" means |
| Patching the four wrong numbers | The fifth appears next week |
| Skipping re-review after fixes | Fixes that introduce new errors ship |
