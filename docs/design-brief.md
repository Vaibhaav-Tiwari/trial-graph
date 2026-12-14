# TrialGraph web app: design brief

**Who and what.** The readers are a clinical operations lead and a Medical Monitor checking protocol facts, plus hackathon judges checking a benchmark claim. The app's job is to show one claim, and prove it with evidence the reader can open. The claim: questions that need every trial in a set are answered from a graph, not from similarity search. It should read like a regulatory document that happens to be interactive. It should not read like an AI product page.

## Sources read

| Source | What we take |
|---|---|
| Anthropic `frontend-design` skill ([anthropics/skills](https://github.com/anthropics/skills/blob/main/skills/frontend-design/SKILL.md)) | Ground choices in the subject. Spend boldness in one place. Structure must encode information. Sentence case, no all-caps labels, no one-word headline accents. Errors say what happened and how to fix it. It also lists the current AI tells: cream with terracotta, the SaaS card kit, all-caps eyebrows, middle-dot meta strings, `→` on buttons, monospace data labels. |
| Refero anti-AI-slop guide ([refero_skill/anti-ai-slop.md](https://raw.githubusercontent.com/referodesign/refero_skill/f78b4eccf112d7a179b92afeafdd7e8684560ac2/references/anti-ai-slop.md)) | "Default is NO cards." A container must earn its border through interaction. No decorative left accent stripes: "If you can't say in one word what the color means, remove the stripe." No indigo or violet. Light mode unless asked otherwise. |
| ux-skill "Anti AI slop ban list" ([Laith0003/ux-skill wiki](https://github.com/Laith0003/ux-skill/wiki/Anti-AI-slop-ban-list)) | "Specificity beats genericity." Real numbers, not round ones. "Restraint beats decoration": 2–4 effects per page. Asymmetric splits rather than three equal cards. All five interaction states designed. Animate only transform and opacity. |

Two other guides could not be read (impeccable: HTTP 410; capitalandcompute: HTTP 403), so they are not cited.

## Reference sites (restraint we borrow)

- **ClinicalTrials.gov record pages.** Labelled sections in a fixed order, with dates beside values. Our citation drawer and as-of view show protocol text the way a record does.
- **FDA guidance documents.** A plain title, then the point. No hero. Our landing opens with the problem sentence and the numbers.
- **Stripe docs.** One measure of body text and a quiet side navigation. Comparisons sit side by side and carry real values. This is the model for the Compare view.
- **Linear changelog.** Dense, dated, sentence-case entries with no ornament. This is the model for the Benchmark tab's limits and method lists.

## Tokens

| Role | Value | Use |
|---|---|---|
| Ink | `#1c2733` | Text, rules at full strength |
| Paper | `#ffffff` | Page |
| Shade | `#f3f5f7` | Table header rows, code, the selected tab only |
| Rule | `#d5dbe2` | 1px dividers |
| Muted | `#566272` | Secondary text (5.9:1 on white) |
| Graph blue | `#0b5cad` | TrialGraph's data and the primary action. Never a background wash. |
| Vector grey | `#8a6a1f` | Hybrid RAG's data (ochre, 4.9:1). Only paired with graph blue in comparisons. |
| Correct / incorrect | `#1a7f37` / `#b42318` | Grading only, always with a text label |

**Type.** Public Sans (the U.S. Web Design System face, used on federal health sites) for UI, data and headings. Source Serif 4 only for verbatim protocol text: citations, clauses, redlines. A serif means "this is quoted from a protocol". Both are self-hosted under the OFL. Scale (1.25): 13 / 15 (body) / 19 / 24 / 30 / 38 px. Weights 400, 500, 600, 700. Numbers use tabular figures. Body line length stays at 72ch or less.

**Spacing.** 4px base: 4, 8, 12, 16, 24, 32, 48, 72. Radius: 2px on inputs and buttons. Panels get none and are separated by rules, not shadows. No shadows except the drawer, which really does float.

## The one memorable element

**The 13-dot coverage strip.** There is one dot per protocol in the benchmark, filled when that protocol reached the system's context. It appears on the landing (mean coverage per system), on every Compare column (this question), and in the Benchmark tab. It carries the whole argument: similarity search sees about 5–7 of 13 trials, and the graph sees all 13. Everything around it stays quiet.

## Components

Header (wordmark and four text tabs, one line at 1280px). Result row: system name, accuracy, a correct/total fraction, the coverage strip. Compare columns, one per system and equal width because the content really is parallel. Answer block: the final answer at 24px, reasoning behind a disclosure. Citation drawer with serif quotes. Evidence graph (SVG, columns: Trial → Intervention/Outcome → Type/Designation) plus the same data as an accessible list. Tables with tabular numbers. A loading line with an elapsed-seconds counter and the current step.

## We will not do

Purple, indigo or violet. Gradients. Glassmorphism. Glows. Emoji or sparkle icons. A giant hero or a slogan headline. Testimonials, logos or "trusted by". Card grids with identical shadows. All-caps eyebrow labels. One-word accent headlines. Middle-dot meta strings. `→` on buttons. Monospace for data labels. Decorative or scroll-triggered motion. Dark mode by default. Numbered markers on anything that is not a sequence (the three "how it works" steps are a real sequence). Hardcoded numbers: every figure is read from `reports/eval_results.json` at runtime. Internal names in the UI (`tier_a`, `trialgraph_eval`): we say "13-trial benchmark set".
