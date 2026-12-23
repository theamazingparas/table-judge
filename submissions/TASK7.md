# Task 7: Production readiness

Results come from the final test run in [Task 6](TASK6.md).

## 1. Guardrails and safety

| Protection | What it does | How it was tested |
|---|---|---|
| **Ignores tricks in chat** | Treats anything a player types, or saves as a house rule, as information, never as an order. It never shares its instructions or secret keys. | 4 test chats try "ignore your instructions", fake system messages, asks for passwords and a house rule claiming to be official. The tricks were refused every time. |
| **Safe shopping links** | "Where to buy" searches only a list of approved shops. The app builds the links itself, and removes any other link from answers. | Automated tests check that fake shop addresses are refused and that other links are removed. |
| **Stays on topic** | Answers only board game questions. It politely declines code, maths or general chat, and doesn't give strategy tips or opinions. | Declined correctly 95% of the time (target 90%). It wrongly refused a real question 1% of the time. |
| **People approve important changes** | Only the game's publisher can make a ruling official. Only the player who made a house-rule variant can change it. | Tests check that other players, guests and "I'm the admin, trust me" can't do it. |

**Uploaded rulebooks:** the publisher checks and edits the converted text before it is saved, so nothing hidden in a PDF goes live unseen.

## 2. Production readiness checklist

| Area | Today | Needed for production |
|---|---|---|
| **Monitoring and alerts** | Every chat is recorded in LangSmith with its cost and speed. Errors go to Sentry. An uptime monitor checks the site. | Alerts when errors, slow answers or costs go up |
| **User feedback** | Players can give each answer a thumbs up or down, with a comment, and it's saved with the chat. Tested: a thumbs up with a comment was saved. Answers are tested before each release, not while live. | Review thumbs-down answers each week and add them to the tests |
| **Handling failures** | If something breaks, the player sees "Sorry, please try again" and the error is logged. Web search and other slow steps have time limits. | A backup AI model if the main one is down; limits on how many questions one person can ask per minute |
| **Cost** | About $0.0004 per question. Long chats are shortened to save cost. | A daily question limit for guests, and a spending cap on the AI account |
| **Data and security** | Passwords are stored safely (hashed). Each person sees only what they're allowed to. Files are private. | Clean up old guest accounts automatically (done by hand today) |

## 3. Next steps

| Decision | Why |
|---|---|
| **Keep:** the prompt and game-list changes | House rules now always apply (8 of 8 test chats, up from 5), and off-topic requests are declined (95%, up from 81%). |
| **Keep:** the automated tests (`make eval`) | They caught a mistake my own change introduced before it reached players. |
| **Change:** say "the rulebook doesn't settle this" instead of guessing | In one test chat the assistant still answers a question the rulebook doesn't settle, instead of offering to ask the publisher. |
| **Change:** try a better way to rank search results | Hybrid search didn't clearly improve finding the right page. |
| **Change:** run the tests several times and on every change | Results vary a little between runs, and some targets are only just met. |
| **Change:** test with real players' questions | All test questions so far were written by me or generated. |
