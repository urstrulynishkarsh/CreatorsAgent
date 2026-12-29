# Research questions

CreatorOS studies whether AI agents that understand a creator's videos, remember the creator, and learn from published results can give better content support than a single general-purpose model.

These are open questions. No results exist yet. [methodology.md](methodology.md) describes how each will be tested.

## Main question

Does combining multimodal video understanding, creator-specific memory, multiple agents and performance feedback produce content that creators rate higher, and that performs better, than a single-model baseline?

## RQ1: Multimodal video intelligence

Does combining visual, audio and transcript signals find video highlights more accurately than the transcript alone?

- **Hypothesis:** the combination helps most where key moments are not spoken, such as reactions, demonstrations and visual humor.
- **Would count against it:** no meaningful gain in agreement with human-marked highlights, or a gain too small to justify the added processing cost.

## RQ2: Creator-specific memory

Does persistent memory of a creator's style, audience and history make generated content fit that creator better?

- **Hypothesis:** creators edit memory-informed drafts less and more often recognize them as their own style.
- **Would count against it:** creators cannot tell the difference, or memory makes ideas repetitive.

## RQ3: Multi-agent collaboration

Do specialized agents for research, strategy, writing and evaluation outperform one agent with the same model, tools and token budget?

- **Hypothesis:** a separate evaluator catches factual and style problems that a self-reviewing agent misses.
- **Would count against it:** a single agent matches the quality at equal or lower cost.

## RQ4: Feedback-driven optimization

Do recommendations improve when the system learns from the performance of published content?

- **Hypothesis:** predictions of relative performance within one channel become more accurate as feedback accumulates.
- **Would count against it:** no improvement over simply predicting the channel's recent average.

## Questions across all four

- How does human approval affect quality, trust and time saved?
- Does optimizing for engagement push creators toward clickbait or sameness?
- How well do findings carry over between YouTube and Instagram, and between large and small creators?
