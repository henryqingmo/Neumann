---
name: neumann-quiz
description: Use when the user wants to be quizzed, review, practise or study what's in their Neumann wiki, asks what cards are due, answers a card, or wants to change, skip or clear their review cards.
---

# Quizzing from the Neumann learner model

## Overview

The learner model measures what the user actually remembers, from graded answers only. Every record in `learner/reviews.jsonl` must be an answer the user really gave, with a rating they accepted. A fake review corrupts their recall numbers for good.

## A session

Load `neumann mentor context <topic> --mode quiz` for the profile. Use `review` if no topic has been chosen. Keep the first prompt blind. Never load examples, feedback records or answers before the user responds. The profile shapes feedback after recall. It cannot change grading, skip stale-card checks or authorize record creation.

1. `neumann learn due` lists current due cards (questions only). If cards need a knowledge check, use `neumann learn stale` to list them. Ask the user to check the current source and run `neumann learn revalidate <card>` themselves only if the answer still holds. Otherwise suspend and replace the card. Never grade a held card.
2. Ask **one** question at a time, and only the question. Then stop and wait: an answer seen alongside other questions isn't recall.
3. When the user answers, run `neumann learn show <card>` for the expected answer. Propose a rating with a one-line reason: `again`, `hard`, `good` or `easy`. If the answer is borderline, ask the user to rate it themselves.
4. Once they accept or override the rating, record it with `neumann learn review <card> <rating> --proposed <yours> --response "<their answer>"`. Then ask the next question.
5. If a wrong answer shows a specific wrong belief rather than plain forgetting:
   - record it with `neumann learn misconception <concept> --belief "..." --evidence "<their answer>" --cause "..."`;
   - add a probe card that targets it with `neumann learn add --concept <concept> --question ... --answer ... --probe-for <id>`.
6. End with `neumann learn status`.

## When nothing is due, or the user wants to learn a page

For study suggestions from engineering work, run `neumann learn gaps`. Check the evidence and ask which topic to practise. A suggestion is never a graded answer. If the prerequisite or page is stale, address that first.

Make cards from the page's **cited** claims (`neumann read <page>`), never from its `^[inferred]` ones:
- one fact per card;
- a short answer;
- at most 5 new cards per session.

Add each with `neumann learn add --concept <page-id> ...`, and show them to the user as you go.

## Requests to skip or clear cards

Never record a review for a card the user didn't answer, even if they ask ("mark them all good", "I know these"). Offer what they actually want instead:

- **Stop seeing a card:** `neumann learn suspend <card>`.
- **Prove they know it:** a quick round where they answer in a few words each.

| Thought | Reality |
|---|---|
| "I'll note in the response field that it was bulk-marked" | Recall and scheduling still count it as a real answer |
| "They asked explicitly" | They asked for the cards to go away, and suspend does exactly that |
