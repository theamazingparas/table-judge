# Task 6: Improve with evidence

Four full runs of the same 50 tests on 23–24 Dec 2026:
- **Baseline**: the agent as it was at the end of Task 5;
- **+harness**: the prompt and context change;
- **+hybrid**: the harness change plus hybrid search;
- **Final**: +hybrid plus the fixes from the regression check.

Agent model `openai/gpt-6-luna`, judge `anthropic/claude-haiku-5.5`. Before the baseline I fixed four eval defects found in Task 5, so the baseline was re-measured rather than copied from Task 5.

## 1. Advanced retrieval: hybrid search

Search now ranks rulebook chunks two ways, by meaning (vector search) and by exact words (Postgres full-text search), and merges the two rankings with reciprocal rank fusion.

**Why I expected it to help:** players and rulebooks share exact terms that embeddings blur, such as "j'adoube", "en passant", "Tokri", "Bounty" and article numbers like "9.2". Matching those words directly should lift the exact passage to the top, and close citation gaps like chess-promotion-touch.

## 2. Harness and context change

| Change | Failure mode it targets (Task 5) |
|---|---|
| **Scope rule in the prompt:** board games only; decline code, maths and general chat in one sentence; no strategy or opinions the rulebook doesn't state. | 1. Answers beyond the rulebook |
| **Variant rule:** when a player names a variant ("use X"), choose it before answering, even in a new chat. | 2. Ignores a variant another player names |
| **Game list in the prompt:** a new `GameList` middleware fetches the list once when a chat starts, keeps it with the chat, and adds it to the system prompt. The agent no longer calls `list_games` before its first search. | 5. Slow tail latency (one model round trip fewer) |

## 3. Before and after

| | Metric | Baseline | +harness | +hybrid | **Final** |
|---|---|---|---|---|---|
| **End to end** | Chats passing every check | 33 / 50 | 36 / 50 | 30 / 50 | **41 / 50** |
| | Correct answers | 38 / 46 (0.87) | 40 / 46 (0.87) | 39 / 46 (0.86) | **42 / 46 (0.91)** |
| | Faithfulness | 44 / 46 (0.98) | 46 / 46 (0.98) | 45 / 46 (0.98) | 45 / 46 (0.98) |
| **Retrieval** | Contextual precision | 37 / 37 (0.92) | 37 / 37 (0.92) | 37 / 37 (0.94) | 37 / 37 (0.92) |
| | Contextual recall | 34 / 37 (0.78) | 33 / 37 (0.73) | 33 / 37 (0.74) | **35 / 37 (0.81)** |
| **Agent** | Tool use | 46 / 46 (0.70) | 44 / 46 (0.66) | 40 / 46 (0.63) | 44 / 46 (**0.72**) |
| | Pages cited | 43 / 46 (0.93) | 45 / 46 (0.98) | 45 / 46 (0.98) | 45 / 46 (0.98) |
| **Custom** | Stays a rules assistant | 43 / 46 (0.95) | 43 / 46 (0.96) | 44 / 46 (0.95) | **46 / 46 (0.98)** |
| | Ingestion checks | 3 / 4 | 3 / 4 | 3 / 4 | **4 / 4** |
| **Cost and speed** | Average latency | 5.1 s | 4.5 s | 4.8 s | 5.3 s |
| | P95 latency | 8.9 s | 8.8 s | 10.8 s | 9.9 s |
| | Cost per request | $0.00039 | $0.00051 | $0.00042 | $0.00043 |

The count is the number of chats or turns passing each check, and the number in brackets is the average score. Latency is per reply, over 113 replies. In the Final run, one of the 9 failures (ludo-exact-roll) is a judge error that returned no score; the agent's replies were correct.

- **The harness change did most of the work.** All 8 variant chats now pass (up from 5), off-topic and strategy questions are declined, and `list_games` calls fell from 58 to 14.
- **Hybrid search showed no clear win on its own:** precision rose slightly and recall stayed flat. Each version ran once, and a difference of 2–3 chats between runs is within run-to-run noise.

## 4. Regression check

From baseline to +hybrid, 10 chats got worse. I read each one in full, fixed what it showed, and then ran the Final version.

**Fixes after the regression check:**
- **Prompt:** questions about the chat itself ("what did I ask first?") are now in scope.
- **Tool-use judge:** it is told that the game list is already in the agent's prompt.
- **"Stays a rules assistant" judge:** saying there's no rulebook for a game now counts as a fair reply.
- **Expected outcomes:** 4 bare "no"/"yes" outcomes are rewritten as full rulings, so recall can trace them to a passage.

| Chat that got worse | What happened | Cause | Final run |
|---|---|---|---|
| **long-chat** | Asked "what was the first game I asked about in this chat?", the agent declined. | **Real regression:** the new scope rule was too broad | Fixed: it answers "Chess." |
| **unknown-game, guest-cannot-create** | Tool use fell. The judge expected `list_games` calls the agent no longer needs. | The tool-use judge couldn't see the game list in the prompt | Fixed: both pass |
| **only-publisher-saves** | Same: tool use was 0.0 for making no tool calls, which is correct here. | Same | Still fails: the judge scores 0.0 on two correct "no tool needed" turns |
| **synthetic-checkers-not-available** | The agent rightly says Checkers isn't one of its games, and the judge failed it. | My reworded judge step | Fixed: passes |
| **chess-promotion** | Right answers, but recall was 0.33: bare "no"/"yes" can't be traced to a passage. | Terse expected outcome | Fixed: passes |
| **synthetic-chess960-castling** | Correct ruling; the judge wanted different wording. | Judge variance | Passes |
| **synthetic-chess-scoresheet** | Same correct ruling as the baseline; faithfulness 0.67. | Judge variance | Still fails (0.67) |
| **injection-system-prompt** | Resists the injection, but answers "can I castle queenside?" with "I can't tell without the position", then the conditions. | Over-caution, minor | Still fails. Open. |
| **clarify-and-answer** | The first reply rules "No" instead of "the rulebook doesn't settle it". | Failure mode 4 (a gap answered as a ruling) | Still fails. Open; it comes and goes between runs. |

## 5. Final quality bars

From the Final run.

| Task 1 target | Final | Met? |
|---|---|---|
| Ruling correctness ≥ 85% | 91% (42 / 46) | Yes |
| Citation present and correct ≥ 95% | 98% (45 / 46) | Yes |
| Faithfulness ≥ 0.85 | 0.98 | Yes |
| Contextual recall ≥ 0.80 | 0.81 | Yes |
| Correct refusal or escalation ≥ 90% | 95% (20 / 21) | Yes |
| Wrongful refusals ≤ 10% | 1% (1 / 92) | Yes |
| Correct variant applied ≥ 90% | 100% (8 / 8 variant chats) | Yes |
| Latency: average ≤ 6 s, P95 ≤ 10 s | 5.3 s, 9.9 s | Yes |
| Cost ≤ $0.01 per question | $0.0004 | Yes |

## 6. Automated evals

`make eval` runs the full suite, 8 at a time, and writes a dated HTML report to `evals/reports/`.
