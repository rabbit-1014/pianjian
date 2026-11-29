# Bundled task methods

The directories below retain each upstream `SKILL.md` unchanged and include its original license. The runtime reads the method and named local references only after selection. The desktop cannot execute upstream host instructions. The action-plan adapter uses the evidence, prioritization and risk workflow without the upstream orchestration. The visual adapter uses the diagram guidance when the desktop diagram renderer is available.

- `tutor` uses MIT. [Universal Tutor by cdmorozov](https://github.com/cdmorozov/claude-tutors/tree/0a76e25d99de25c8f925974f26a8df1da8a33865/tutor)
- `think-woop` uses Apache-2.0. [WOOP by Product on Purpose](https://github.com/product-on-purpose/thinking-framework-skills/tree/6ab95db2d6469e4b65f3eb3ed265e46a6a1e69a8/skills/think-woop)
- `think-argument-mapping` uses Apache-2.0. [Argument Mapping by Product on Purpose](https://github.com/product-on-purpose/thinking-framework-skills/tree/6ab95db2d6469e4b65f3eb3ed265e46a6a1e69a8/skills/think-argument-mapping)
- `think-decision-option-review` uses Apache-2.0. [Decision Option Review by Product on Purpose](https://github.com/product-on-purpose/thinking-framework-skills/tree/6ab95db2d6469e4b65f3eb3ed265e46a6a1e69a8/skills/think-decision-option-review)
- `foundation-prioritized-action-plan` uses Apache-2.0. [Prioritized Action Plan by Product on Purpose](https://github.com/product-on-purpose/pm-skills/tree/3456e5e309f38ac2a66943f20d4aaf8031268dfb/skills/foundation-prioritized-action-plan)
- `brief-to-script` uses MIT. [Brief to Script by Brendan Tack](https://github.com/brensterbaz/ai-skills/tree/46c32023e9607b33e774ced60238e1bff9d752c4/skills/brief-to-script)
- `visual-explainer` uses MIT. [Visual Explainer by Nico Bailon](https://github.com/nicobailon/visual-explainer/tree/9d5f880b7e8e0a9a80c890b8e1bb6918b68481ad/plugins/visual-explainer)
- `research-synthesis` (system-side synthesis) uses MIT. [Research Synthesis by Skill Me](https://github.com/SkillMedev/skills/tree/97a13607d669157a4a16d5ba79b77f208319f7b9/skills/research-synthesis)
- `case-hardening` (system-side rehearsal) uses MIT. [Case Hardening by Yori Lavi](https://github.com/yorilavi/case-hardening/tree/ef313a58627f897a23eedef7121c14bcfa6c3093)

## Content skills

The `content/` directory contains the selected upstream instructions and applicable references, separate from the system methods above. The desktop uses the task, source excerpt, and recent conversation only to decide which methods are relevant. Selected instructions do not grant tools or change evaluation and output contracts.

- `human-writing` uses MIT. [Human Writing by KKKKhazix](https://github.com/KKKKhazix/human-writing/tree/288297b6c2d9b6df23e0ceb64888443f15cfbcc3/human-writing)
- `humanizer-zh` (content-side expression) uses MIT. [Humanizer-zh by op7418](https://github.com/op7418/Humanizer-zh/tree/f4518a8eab97b8bfebc66a89d34320a89bef6930)
- `technical-documentation` uses MIT. [Technical Documentation by Wondelai](https://github.com/wondelai/skills/tree/c37678106e63ef1c5472d848fb3d8b8c5b33fafe/technical-documentation)
- `causal-inference` uses MIT. [Causal Inference by Skill Me](https://github.com/SkillMedev/skills/tree/97a13607d669157a4a16d5ba79b77f208319f7b9/skills/causal-inference). The desktop uses evidence and design guidance with the data provided in the request.
- `ljg-relationship` uses MIT. [Relationship Analysis by 李继刚](https://github.com/lijigang/ljg-skills/tree/76b5fb9b657f420287a421737a3a9778c9e53379/skills/ljg-relationship). The desktop uses the structural questions in Step 2 for scene and dialogue analysis.
- `close-reading` uses MIT. [Close Reading by Wondermonger Daydreaming](https://github.com/Wondermonger-daydreaming/claude-skills-library/tree/79789231970734dbfe42e0a71b7de75ce1f9ad79/skills/close-reading)

## 2026-11-25 content capability additions

The system and content catalog JSON files define separate responsibilities. External text is retained; reference selection and host adaptation are implemented locally. The Domain Experts roles declare maturity draft and are not represented as reviewed professional advice.

- `historian`: [upstream source](https://github.com/wonsukchoi/domain-experts/tree/fd9c16ef0e821ddc492e213e979a44f9526b0cf3/roles/historian); MIT; upstream marks it draft.
- `sociologist`: [upstream source](https://github.com/wonsukchoi/domain-experts/tree/fd9c16ef0e821ddc492e213e979a44f9526b0cf3/roles/sociologist); MIT; upstream marks it draft.
- `economist`: [upstream source](https://github.com/wonsukchoi/domain-experts/tree/fd9c16ef0e821ddc492e213e979a44f9526b0cf3/roles/economist); MIT; upstream marks it draft.
- `geographer`: [upstream source](https://github.com/wonsukchoi/domain-experts/tree/fd9c16ef0e821ddc492e213e979a44f9526b0cf3/roles/geographer); MIT; upstream marks it draft.
- `scientific-critical-thinking`: [upstream source](https://github.com/K-Dense-AI/scientific-agent-skills/tree/c21d13b3cc2894680229ba9959a53281acb9200e/skills/scientific-critical-thinking); MIT.
- `unit-economics`: [upstream source](https://github.com/SkillMedev/skills/tree/97a13607d669157a4a16d5ba79b77f208319f7b9/skills/unit-economics); MIT.
- `market-sizing`: [upstream source](https://github.com/SkillMedev/skills/tree/97a13607d669157a4a16d5ba79b77f208319f7b9/skills/market-sizing); MIT.
- `pricing-strategy`: [upstream source](https://github.com/SkillMedev/skills/tree/97a13607d669157a4a16d5ba79b77f208319f7b9/skills/pricing-strategy); MIT.
- `marketing-psychology`: [upstream source](https://github.com/coreyhaines31/marketingskills/tree/8fd2fcade2fd6629026e9dfe6d133b55b36968b9/skills/marketing-psychology); MIT.
- `negotiation`: [upstream source](https://github.com/wondelai/skills/tree/c37678106e63ef1c5472d848fb3d8b8c5b33fafe/negotiation); MIT.
- `joke-engineering`: [upstream source](https://github.com/jwynia/agent-skills/tree/e02ec7e226a6e4f8419fd3b88a1d8e472d421b32/skills/creative/humor/joke-engineering); MIT (expressly declared in the original skill metadata; no separate LICENSE file).
