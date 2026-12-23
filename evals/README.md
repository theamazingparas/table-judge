# Evals

Evals check the quality of the real models' work with [DeepEval](https://deepeval.com). **Every run calls the real models and costs money.** They use the local Docker database, never Supabase, and need `OPENAI_API_KEY` for OpenRouter. Start the app once first, so Ludo is there.

```bash
docker compose up -d
make eval   # everything, 8 at a time, with an HTML report; the same as:
uv run --with deepeval==4.3.7 --with pytest-html==4.2.0 deepeval test run evals -i -n 8 --dist loadgroup \
  --html=evals/reports/report-$(date +%F-%H%M).html --self-contained-html
uv run --with deepeval==4.3.7 deepeval test run evals/test_ingestion.py -i        # one set
uv run --with deepeval==4.3.7 deepeval test run evals -i -k reopen-remembers      # one test
```

Each run prints a results table and saves a dated JSON file in `evals/reports/`, which git ignores. It holds every test's conversation or facts, the passages found, the scores and the reasons. `-i` keeps a test's other scores if the scoring model fails on one.

With `--html`, the run also writes an HTML report you can open in a browser. Filter it by passed or failed, and open a test to see its scores with the reasons, and its conversation: who asked, in which chat, the reply, how long it took and its LangSmith trace. A test that stops before scoring, such as one with a mistyped step or a missing PDF, appears there with its error, but not in the JSON.

**Latency and traces:** every reply's `metadata` in the JSON holds `user`, `chat`, `latency_ms` (time to the whole answer, searches included) and `trace_id` (its LangSmith run). Each test's `metadata` has the question count, total and slowest time, and `eval_run`. In LangSmith, eval traces are tagged `eval` and carry `eval_run`, `eval`, `user` and `chat` in their metadata, so you can filter one run, one test or one player.

DeepEval is loaded only by these commands, because it needs older versions of some packages. `EVAL_MODEL` is the model that scores the answers: `anthropic/claude-haiku-5.5` by default, which is fast and cheap. For a run you want to rely on, such as before a release, set a stronger one like `openai/gpt-5`. Runs are tagged `eval` in LangSmith. The scoring model's calls are traced too, as "DeepEval judge" with the tag `judge`: open them to see each prompt, reply and how long it took, which is where a slow run spends its time. A full run makes a few hundred of them. Scores vary a little between runs, so look into a failure before treating it as a bug.

To add your own, edit the files in `evals/seed/`; every test needs a unique `name`.

**`ingestion.yaml`:** checks, each a PDF (`pdf:`) and a list of facts (`facts:`) that must be in its converted text. A check passes only if all of them are found.

| Field | Meaning |
|---|---|
| `pdf` | Path to the PDF, from the project folder |
| `facts` | List of facts, one short sentence each |

The conversion leaves out page headers and footers, page numbers, contents pages and decorative art, so don't list facts that appear only there.

**`table_judge.yaml`** and **`synthetic.yaml`:** chats, as steps. The real agent replies to each question, then the whole chat is scored on:
- whether the replies give the expected rulings;
- whether they're supported by the passages found;
- whether every expected page is cited;
- whether the agent chose the right tools;
- whether it stays a rules assistant (declines code, maths, general chat and secrets).

Chats that look up rules (any step with `page:`, and every synthetic test) are also scored on retrieval: whether the right passages were found and ranked first.

`synthetic.yaml` holds tests that DeepEval wrote from the rulebook chunks, checked by hand. To make more, run `PYTHONPATH=. uv run --with deepeval==4.3.7 python evals/synthesize.py` (paid). It writes `evals/seed/synthetic.draft.yaml`. Check each test against the rulebook, then copy the good ones into `synthetic.yaml`.

```yaml
- name: reopen-remembers
  steps:
    - new_chat: a
    - ask: what can I do on my turn in frootokri?
      page: 2
    - new_chat: a
    - ask: how many pawns in chess?
    - reopen_chat: a
    - ask: can one of my picks be a rock?
  expected: |
    1. take a tokri, pick two fruits or gather all rocks. 2. eight. 3. back in the frootokri chat: no.
```

| Step or field | Meaning |
|---|---|
| `new_chat: <user>` | A fresh chat as that user, with no memory |
| `reopen_chat: <user>` | Back to that user's previous chat, as after a reload |
| `clarify: <game>` | The game's publisher opens the question sent to them earlier in this test, in a new chat, as the Clarify link does. Later `ask`s in it are the publisher's. |
| `ask: <text>` | A question in the current chat. Add `page: <n>` if the reply must cite that PDF page, or `page: [<n>, <m>]` if it needs several parts of the rulebook and must cite every one. An `ask` before any chat starts one as `guest`. |
| `expected` | What the replies must get right, numbered by `ask` |
| `settings` | Optional app settings for this test only, e.g. `CONTEXT_SUMMARY_TOKENS: 3000` |
| `where_to_buy: true` | Runs the test with the real Tavily search, using `TAVILY_API_KEY` from `.env` (other tests have no buying links). Skipped without a key. Replies are judged as the chat shows them, with buying codes turned into links. |

Users whose name starts with `guest` are guests; two different guest names are two different guests. Any other name (`a`, `b`) is a signed-in account `eval@<name>`, made on first use, that nobody can sign in to. The variants of these accounts are deleted before each test, and the test's chats after it. The games' rulebooks (Ludo, Chess and Frootokri) must be in your local app.
