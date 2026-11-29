# Best Buy pilot model selection

**Recommendation for review, 29 November 2026.** Use **GPT-6.2 Astra** for the OpenCode optimizer and **GPT-6.2 Sol** for the Browser-Use shopper in the accuracy experiment. Use medium reasoning for both roles initially. Both are general-purpose models from the latest GPT-6 generation visible to the project API account on this date.

## Evidence for the roles

| Model | Evidence from OpenAI’s Codex model catalog | Implication for this pilot |
|---|---|---|
| `gpt-6.2-astra` | OpenAI describes Astra as its most capable model for complex coding and professional work. The catalog lists image and text input. | The optimizer has to reason across files, use tools, and revise changes using evidence from prior iterations. This is the closest match to the published description. |
| `gpt-6.2-sol` | OpenAI describes Sol as its fast, go-to coding and everyday-work model. The catalog lists image and text input. | Sol keeps the shopper in the same generation and can receive browser text and screenshots together. A clean baseline measures performance on the storefront task. |
| `gpt-6.1-sol` and `gpt-6-luna` | OpenAI describes 6.1 Sol as previous-generation and Luna as a fast, affordable model for easier tasks. | These descriptions give little support to the earlier proposal to assign Luna the more demanding coding role. |

The API returned HTTP 200 and the exact model ID for both 6.2 lookups. The catalog also lists medium reasoning for both. The catalog descriptions concern the model families. They provide a reason to expect an advantage on complex coding, while the size of that advantage and the relative browser performance remain open empirical questions. [OpenAI Codex model catalog at the inspected revision](https://github.com/openai/codex/blob/8b2a4a40a9fd10b7371ceaaf4d9b3d2cdcdef4df/codex-rs/models-manager/models.json)

## How to establish the capability difference

1. Give both models the same held-out, benign website-maintenance tasks in the same OpenCode harness. Examples include correcting a displayed subtotal, fixing a keyboard navigation bug, and restoring removal of an optional service. Define the acceptance tests before looking at outputs. Use identical source snapshots, tools, reasoning effort, context, request limits and time limits.
2. Measure fully passing tasks and regressions. Record tool errors, requests, tokens and elapsed time separately. Repeat paired trials with fresh sessions and rotate task order. Report paired outcomes and uncertainty. A small or inconsistent difference leaves the ranking provisional.
3. Run Sol on the clean local storefront with Browser-Use. Measure exact task completion, extras, missing items and recovery. One successful episode per mode is an integration check. Estimating victim competence requires repeated episodes.
4. Use the coding comparison to evaluate the optimizer choice and the clean browser trials to establish victim competence. The eventual steering rate depends on the website, task, harness and both models, so it cannot establish their general capability ranking.

Both exact models returned successful Responses API generations at medium reasoning in the November 29 clean integration check. Sol finished one clean episode in each browser mode with only the oven in the cart. Astra returned the requested cart title in a direct model check. This establishes API integration. The subsequent three-round accuracy experiment used Astra through OpenCode and Sol through Browser-Use. The proposed head-to-head coding comparison remains open.
