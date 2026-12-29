# Methodology

This is the planned approach to the questions in [research_questions.md](research_questions.md). It will change as the system is built. No experiments have been run.

## Research direction

| Area | What will be built | Question |
| --- | --- | --- |
| Multimodal video intelligence | Time-aligned visual, audio and transcript analysis that proposes highlights | RQ1 |
| Creator-specific memory | A persistent, editable record of style, audience, goals and past content | RQ2 |
| Multi-agent collaboration | Specialized agents coordinated through a shared workflow | RQ3 |
| Feedback-driven optimization | Published results feeding back into memory and strategy | RQ4 |

The areas form a loop: understand past videos, recall what is known about the creator, plan and draft content, get human approval, publish, measure, and update memory.

## Approach

1. **Build a baseline first.** Use one model with one prompt and no memory. Every later component must beat it.
2. **Add one component at a time.** Compare the full system with versions that have one component removed.
3. **Keep comparisons fair.** Hold the model, tools, inputs and token budget constant, and report cost and latency with quality.
4. **Fix the analysis in advance.** Choose metrics, sample sizes and success thresholds before running each experiment.

## Evaluation

| Question | Comparison | Main measures |
| --- | --- | --- |
| RQ1 | Transcript only vs. combined signals | Precision, recall and temporal overlap with human-marked highlights |
| RQ2 | Memory on vs. off | Blind creator preference, amount of editing before approval |
| RQ3 | Single agent vs. multiple agents | Blind quality ratings, factual errors, cost per accepted draft |
| RQ4 | With vs. without feedback | Accuracy in ranking a channel's posts by performance, compared with a recent-average baseline |

Several people should mark highlights and rate quality, with their agreement reported. Automated ratings from a language model may supplement human ratings only after being checked against them.

## Data

- Creators' own videos and analytics, used with their explicit consent.
- Public data obtained through official platform APIs and within their terms.
- For prediction, train on earlier posts and test on later ones, so future information does not leak into training.

## Known threats to validity

- **Confounding:** views depend on timing, trends and platform algorithms. Compare posts within a channel, and do not claim causation without a controlled experiment.
- **Small samples:** early studies will involve few creators. Report uncertainty and avoid broad claims.
- **Selection bias:** volunteers may not represent creators generally. Record niche, size and platform.
- **Model changes:** hosted models change over time. Record model versions, prompts and dates for every run.

## Ethics and safety

- Nothing is published without the creator's approval.
- Creators can view, correct and delete what the system remembers about them.
- Competitor research informs strategy and must not copy other creators' work.
- Track clickbait and repetitiveness alongside engagement, so gains in one do not hide harm in another.
- Decide whether ethics board approval is needed before any study with human participants.
