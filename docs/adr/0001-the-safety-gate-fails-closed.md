# 1. The safety gate fails closed

## Context

Before a command runs, the gate asks a decision model how risky it is. Until December 2026, when that model was missing, slow, failed or answered without a score, the gate fell back to matching keywords in the task text and treated the result as a score. In live mode a click for "reply to Sam" and a Return for "email the signed contract" went through unasked. Most people who try Freefall have no OpenAI key, so the fallback was the normal case, not the rare one.

## Decision

A command runs unasked only when a checker scored it below the threshold. Everything else is unknown risk, and unknown risk asks the user.

- No checker, a timeout, an error or an answer without a score: ask.
- The offline checker reads words, never pixels. It scores typed text by what it says and gives no score for anything that depends on the screen, so clicks and key presses ask.
- When the checker's key is missing, the planner's own provider answers the checks. Only with no model at all is the offline checker used, and the run says so.
- Hard rules still come first: dangerous shell text is denied and irreversible key combinations always ask, whatever any checker says.

## Consequences

Without a decision model the tool is slower to use: every click and Return asks. That is the honest state of a tool that cannot see what it is about to click. The fix for the friction is a checker that can look at the screen, not a guess.

Tests: `tests/test_gate_fails_closed.py`, `tests/test_stop_paths.py`.
