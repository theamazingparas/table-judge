import asyncio
import logging
import os
from http.cookies import SimpleCookie

import chainlit as cl
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage

from table_judge.agent.context import ChatContext
from table_judge.agent.graph import build_agent
from table_judge.agent.tools import clarifications, where_to_buy
from table_judge.core import auth, chat_history, monitoring
from table_judge.core.config import ConfigError, model_name
from table_judge.web import citations

logger = logging.getLogger(__name__)

_agent = None


def get_agent():
    """Build the agent once and reuse it; its checkpointer keeps each chat's memory."""
    global _agent
    if _agent is None:
        _agent = build_agent()
    return _agent


@cl.data_layer
def data_layer() -> chat_history.DataLayer:
    """Turns on Chainlit's chat history: the sidebar, search, rename, delete and reopening."""
    return chat_history.data_layer()


@cl.on_chat_resume
async def resume(_thread) -> None:
    """Lets players continue a saved chat. Chainlit restores the messages, and the agent finds
    its memory by thread id, so there is nothing else to do."""


@cl.on_chat_start
async def start() -> None:
    try:
        agent = get_agent()
    except ConfigError as e:
        await cl.Message(content=f"⚠️ Configuration error: {e}").send()
        return
    user = await _signed_in_user()
    if user and user.is_publisher and (question := await _clarification(agent, user)):
        await cl.Message(content=question).send()
        return
    greeting = (
        f"Hi{f' {user.name}' if user else ''}, I'm TableJudge. Ask me a rules question and I'll answer from "
        "the publisher's rulebook, with the section and page. Ask *which games do you have?* "
        "to see what's available."
    )
    if user and user.is_publisher and (n := await clarifications.waiting(user.id, user.is_superuser)):
        greeting += f"\n\n**{n} player question{'s' if n != 1 else ''}** waiting for you: [answer them](/publishers/questions)"
    await cl.Message(content=greeting).send()


async def _clarification(agent, user: auth.User) -> str | None:
    """After the Clarify link (main.py): attach this new chat to that player's question."""
    cookie = SimpleCookie(cl.context.session.environ.get("HTTP_COOKIE", "")).get(clarifications.COOKIE)
    question = cookie and clarifications.read_token(cookie.value, user.id)
    if not question:
        return None
    try:
        return await clarifications.open_chat(agent, cl.context.session.thread_id, question, user.id)
    except Exception:
        logger.exception("Could not open clarification %s", question)
        return None


async def _signed_in_user() -> auth.User | None:
    """The account behind this chat connection's session, or None once it has expired."""
    try:
        return await auth.current_user(cl.context.session.token)
    except Exception:
        logger.exception("Could not look up the signed-in user")
        return None


@cl.on_message
@monitoring.timed("Chat answer")
async def on_message(message: cl.Message) -> None:
    try:
        agent = get_agent()
    except ConfigError as e:
        await cl.Message(content=f"⚠️ Configuration error: {e}").send()
        return

    answer = Answer()
    thread_id = cl.context.session.thread_id  # the saved chat, the same after reopening it
    # Checked on every message, so an expired session can't change variants.
    user = await _signed_in_user()
    user_id = user.id if user else None
    config = {
        "configurable": {"thread_id": thread_id},
        # LangSmith: name the trace and group a chat's turns into one thread.
        "run_name": "TableJudge chat",
        "tags": ["chainlit"],
        "metadata": {
            "thread_id": thread_id,
            "model": model_name(),
            "environment": os.getenv("LANGSMITH_AGENT_ENVIRONMENT", "unset"),
            "user_id": user_id,
        },
    }
    # tool_call_id -> (step, args). Keep args ourselves: Chainlit turns step.input into a JSON string.
    steps: dict[str, tuple[cl.Step, dict]] = {}
    # ref -> search hit, for every passage the agent has seen in this chat, so the answer's
    # [ref:…] citations (including to earlier turns' passages) resolve to chunks and pages.
    refs: dict[str, dict] = {}
    links: dict[str, dict] = {}  # the same for buying links: code -> link
    try:
        await _load_memory(agent, config, refs, links)
        async for mode, data in agent.astream(
            {"messages": [{"role": "user", "content": message.content}]},
            config=config,
            context=ChatContext(user_id=None if user and user.is_guest else user_id),
            stream_mode=["messages", "updates"],
        ):
            if mode == "messages":
                chunk, metadata = data
                # Only the agent's own words: a summary of the chat is also written by a model.
                if metadata.get("langgraph_node") == "model" and isinstance(chunk, AIMessageChunk):
                    if isinstance(chunk.content, str) and chunk.content:
                        await answer.write(chunk.content)
                continue
            try:
                answer = await _show_tool_steps(data, steps, answer, refs, links)
            except Exception:
                # A display problem must not cost the player their answer.
                logger.exception("Could not show tool steps")
    except asyncio.CancelledError:  # the player pressed Stop: keep what was written so far
        if answer.raw:
            await _finish(answer, refs, links)
            await answer.message.send()
        raise
    except Exception:
        # The error itself can hold keys or addresses, so it only goes to the log and Sentry.
        logger.exception("Agent call failed")
        await cl.Message(content="⚠️ Sorry, I couldn't answer that right now. Please try again.").send()
        return
    finally:
        for step, _args in steps.values():  # tool calls that never returned
            step.is_error = True
            await step.update()

    await _finish(answer, refs, links)
    await answer.message.send()


class Answer:
    """The message being written on screen, and its text exactly as the model wrote it."""

    def __init__(self) -> None:
        self.message = cl.Message(content="")
        self._text = where_to_buy.StreamedText()

    @property
    def raw(self) -> str:
        return self._text.raw

    async def write(self, token: str) -> None:
        if text := self._text.add(token):
            await self.message.stream_token(text)


async def _load_memory(agent, config: dict, refs: dict[str, dict], links: dict[str, dict]) -> None:
    """Collect the refs of passages (and buying links) found earlier in this chat, and close unfinished tool calls.

    Pressing Stop during a search leaves a tool call without a result in the agent's memory.
    Models reject such a conversation, so the chat would fail on every later question.
    """
    messages = (await agent.aget_state(config)).values.get("messages", [])
    results = {}
    for msg in messages:
        if isinstance(msg, ToolMessage):
            results[msg.tool_call_id] = msg
            _collect(msg, refs, links)
    # Only the last tool-calling message can be unfinished: earlier ones were closed here.
    calls = next((m.tool_calls for m in reversed(messages) if isinstance(m, AIMessage) and m.tool_calls), [])
    if all(call["id"] in results for call in calls):
        return
    # Include the results of calls that did finish. The state above shows them, but they belong
    # to the interrupted step, and this update would drop them.
    closed = [
        results.get(call["id"])
        or ToolMessage(
            content="Stopped by the player before it finished.",
            tool_call_id=call["id"],
            name=call["name"],
            status="error",
        )
        for call in calls
    ]
    await agent.aupdate_state(config, {"messages": closed}, as_node="tools")


def _collect(msg: ToolMessage, refs: dict[str, dict], links: dict[str, dict]) -> None:
    artifact = msg.artifact if isinstance(msg.artifact, dict) else {}
    for hit in artifact.get("hits", []):
        if hit.get("ref") and hit.get("rulebook_id") is not None:
            refs[hit["ref"]] = hit
    where_to_buy.collect_links(artifact, links)


async def _finish(answer: Answer, refs: dict[str, dict], links: dict[str, dict]) -> None:
    """Turn what the model wrote into what the player keeps: numbered sources for its [ref:…]
    markers, with the cited rulebook pages, approved links for [buy:…], and no other links."""
    reply = answer.message
    reply.content = where_to_buy.strip_links(answer.raw)
    try:
        resolved = citations.resolve(reply.content, refs)
    except Exception:
        logger.exception("Could not resolve citations")
        return
    text = where_to_buy.add_buying_links(resolved.text, links)
    if not resolved.sources:
        reply.content = text
        return
    reply.content = f"{text}\n\n{resolved.sources_markdown()}"
    try:
        images = await citations.page_image_urls(resolved.pages)
    except Exception:
        # Page images are a bonus: the answer and its sources still go out.
        logger.exception("Could not load page images")
        return
    reply.elements = [
        cl.Image(url=image.url, name=f"Page {image.page_number}", display="inline", size="large")
        for image in images
    ]


async def _show_tool_steps(
    data, steps: dict, answer: Answer, refs: dict[str, dict], links: dict[str, dict]
) -> Answer:
    """Render one "updates" event: open a step per tool call, close it when its result arrives.

    Returns the answer that text should keep streaming into.

    Only the model and the tools take part: other updates, such as a summary replacing old
    messages, would show old steps again.
    """
    for update in _updates(data):
        for msg in update.get("messages", []):
            if isinstance(msg, AIMessage) and msg.tool_calls:
                if answer.raw:
                    # Text written before a tool call stays above the step; the
                    # answer that follows goes in a new message below it.
                    await _finish(answer, refs, links)
                    await answer.message.send()
                    answer = Answer()
                for call in msg.tool_calls:
                    args = call.get("args") or {}
                    step = cl.Step(name=_step_name(call["name"], args), type="tool")
                    # Messages join the current turn on their own; a step sent this way doesn't,
                    # and would be drawn below the whole turn, under the answer and its pages.
                    step.parent_id = answer.message.parent_id
                    step.input = args
                    await step.send()
                    steps[call["id"]] = (step, args)
            elif isinstance(msg, ToolMessage) and msg.tool_call_id in steps:
                step, args = steps.pop(msg.tool_call_id)
                artifact = msg.artifact if isinstance(msg.artifact, dict) else {"error": msg.status == "error"}
                _collect(msg, refs, links)
                step.name = _step_done_name(msg.name, args, artifact)
                step.output = msg.content
                step.is_error = bool(artifact.get("error"))
                await step.update()
    return answer


def _updates(data) -> list[dict]:
    """The changes made by the model and the tools. A tool that also changes the agent's state
    (choosing a variant) reports a list."""
    found = []
    for node in ("model", "tools"):
        update = (data or {}).get(node)
        found += [u for u in (update if isinstance(update, list) else [update]) if isinstance(u, dict)]
    return found


def _step_name(tool: str, args: dict) -> str:
    if tool == "list_games":
        return "Listing games"
    if tool == "search_rulebook":
        return f"Searching rulebook: {args.get('query', '')}"
    if tool == "list_variants":
        return "Listing variants"
    if tool == "create_variant":
        return f"Creating variant: {args.get('name', '')}"
    if tool == "choose_variant":
        return f"Switching to variant: {args['name']}" if args.get("name") else "Switching to official rules only"
    if tool == "recall_game_facts":
        return f"Checking clarifications and variant rules: {args.get('query') or ''}"
    if tool == "remember_game_facts":
        where = args.get("variant") or "publisher clarifications"
        return f"Saving rule in {where}: {args.get('fact', '')}"
    if tool == "forget_game_facts":
        return f"Removing rule from {args.get('variant') or 'publisher clarifications'}"
    if tool == "ask_publisher":
        return f"Sending question to the publisher: {args.get('question', '')}"
    if tool == "finish_clarification":
        return "Marking the question as answered"
    if tool == where_to_buy.TOOL_NAME:
        return f"Searching approved websites: {args.get('query', '')}"
    return tool


def _step_done_name(tool: str, args: dict, artifact: dict | None) -> str:
    artifact = artifact or {}
    if artifact.get("error"):
        return f"{_step_name(tool, args)} (failed)"
    if tool == "list_games":
        n = len(artifact.get("games", []))
        return f"Listed {n} game{'s' if n != 1 else ''}"
    if tool == "search_rulebook":
        n = len(artifact.get("hits", []))
        game = artifact.get("game", "")
        return f"Searched {game} rulebook: {args.get('query', '')} ({n} passage{'s' if n != 1 else ''})"
    if tool == where_to_buy.TOOL_NAME:
        n = len(artifact.get("links", []))
        return f"Searched approved websites: {args.get('query', '')} ({n} page{'s' if n != 1 else ''} found)"
    variant = artifact.get("variant")
    if tool == "list_variants":
        n = artifact.get("variants", 0)
        return f"Listed {n} {artifact.get('game', '')} variant{'s' if n != 1 else ''}"
    if tool == "create_variant":
        return f"Created variant {variant}"
    if tool == "choose_variant":
        return f"Switched to variant {variant}" if variant else "Switched to official rules only"
    if tool == "recall_game_facts":
        n, c = artifact.get("facts", 0), artifact.get("clarifications", 0)
        found = [f"{c} publisher clarification{'s' if c != 1 else ''}"] if c else []
        found += [f"{variant} ({n} rule{'s' if n != 1 else ''})"] if variant else []
        return f"Checked {' and '.join(found)}" if found else "No clarifications or active variant"
    where = variant or "publisher clarifications"
    if tool == "remember_game_facts":
        return f"Saved rule in {where}" if artifact.get("created") else f"Rule already in {where}"
    if tool == "forget_game_facts":
        return f"Removed rule from {where}"
    if tool == "ask_publisher":
        return f"Sent question to the publisher of {artifact.get('game', '')}"
    if tool == "finish_clarification":
        return "Marked the question as answered"
    return tool
