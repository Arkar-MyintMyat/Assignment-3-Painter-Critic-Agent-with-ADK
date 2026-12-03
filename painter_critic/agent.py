"""The two agents (Painter and Critic) and the loop that connects them.

Structure:

    LoopAgent "drawing_loop"   (max 30 rounds)
      ├── LlmAgent "painter"   10 drawing tools from canvas.py
      └── LlmAgent "critic"    ADK's built-in exit_loop tool

One time through the loop is one round: first the painter draws, then the
critic reviews. The critic's review is saved in the session state (output_key)
and put into the painter's instruction in the next round. The critic stops
the loop by calling exit_loop. Otherwise the LoopAgent stops after 30 rounds.

Both agents get the actual canvas image. A before_model_callback adds it to
the request just before it is sent to the model.

The instruction texts are in prompts.py.
"""

from __future__ import annotations

import os
import warnings
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv
from google.adk.agents import LlmAgent, LoopAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models.lite_llm import LiteLlm
from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.tools import exit_loop
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from . import prompts
from .canvas import CANVAS, CANVAS_SIZE, PAINTER_TOOLS

load_dotenv()  # reads LEHMUS_API_KEY from the .env file


# ---------------------------------------------------------------- settings --

MAX_ROUNDS = 30                # the assignment allows at most 30 rounds
MAX_TOOL_CALLS_PER_ROUND = 30  # how many drawing actions the painter gets per round
MAX_PAINTER_MODEL_CALLS = 8    # how many times the painter can call the model per round

MODEL_ID = os.getenv("LEHMUS_MODEL_ID", "jwwqblcgkizlhxjjbkcp")  # Gemma 4 31B
API_BASE = os.getenv("LEHMUS_API_BASE", "https://api.lehmus-ai.oulu.fi/v1")

# What the agents draw (can be changed with --subject in main.py)
DEFAULT_SUBJECT = (
    "A red-and-white striped lighthouse standing on a dark rocky cliff on the"
    " right side of the picture, at sunset. The sky is a warm gradient from"
    " deep purple at the top to orange and pink near the horizon, with a large"
    " glowing orange sun half-sunk into the sea. The sea is deep blue with"
    " lighter wave lines and an orange reflection of the sun. The lighthouse"
    " has a dark lantern room with a bright yellow light and light beams."
    " Two or three small seagulls fly in the sky."
)


def _model() -> LiteLlm:
    """Gemma 4 31B on the Lehmus server, used through LiteLLM.

    The "openai/" prefix tells LiteLLM to use the OpenAI-compatible API.
    """
    api_key = os.getenv("LEHMUS_API_KEY")
    if not api_key:
        raise RuntimeError(
            "LEHMUS_API_KEY is not set. Copy .env.example to .env and add your key."
        )
    return LiteLlm(
        model=f"openai/{MODEL_ID}",
        api_base=API_BASE,
        api_key=api_key,
        timeout=300,     # some painter turns take a while
        num_retries=3,   # retry if the server has a hiccup
    )


# ----------------------------------------------------------------- helpers --

def _png_part(data: bytes) -> types.Part:
    """Wraps PNG bytes as an image part, which is how ADK sends images to a model."""
    return types.Part(inline_data=types.Blob(mime_type="image/png", data=data))


def _append_user_parts(llm_request: LlmRequest, parts: list[types.Part]) -> None:
    """Adds text/image parts to the end of the request as a user message.

    If the last message is already a normal user message, I add the parts to
    it instead of making a new one, so the user/assistant roles still
    alternate. This only changes the request that is sent, not the session
    history, so old images don't pile up over the rounds.
    """
    contents = llm_request.contents
    last = contents[-1] if contents else None
    if (
        last is not None
        and last.role == "user"
        and last.parts
        and not any(p.function_response for p in last.parts)
    ):
        last.parts.extend(parts)
    else:
        contents.append(types.Content(role="user", parts=parts))


def _round(state: Any) -> int:
    return int(state.get("round", 0))


# ------------------------------------------------------------ instructions --
# The instructions are functions instead of fixed strings, so the round
# number and the critic's latest feedback can be put in each round. (With a
# {critique} placeholder ADK would also try to read curly braces inside the
# critique as variables.)

def painter_instruction(ctx: ReadonlyContext) -> str:
    state = ctx.state
    rnd = _round(state)
    critique = state.get("critique")

    if rnd <= 1 or not critique:
        task = prompts.PAINTER_FIRST_ROUND
    else:
        task = prompts.PAINTER_LATER_ROUND.format(round=rnd, critique=critique)

    return prompts.PAINTER_INSTRUCTION.format(
        canvas_size=CANVAS_SIZE,
        subject=state.get("subject", DEFAULT_SUBJECT),
        task=task,
        max_actions=MAX_TOOL_CALLS_PER_ROUND,
    )


def critic_instruction(ctx: ReadonlyContext) -> str:
    state = ctx.state
    return prompts.CRITIC_INSTRUCTION.format(
        canvas_size=CANVAS_SIZE,
        subject=state.get("subject", DEFAULT_SUBJECT),
        round=_round(state),
        max_rounds=MAX_ROUNDS,
    )


# --------------------------------------------------------------- callbacks --

def painter_before_agent(callback_context: CallbackContext) -> None:
    """Runs when the painter starts: a new round begins."""
    state = callback_context.state
    state["round"] = _round(state) + 1
    state["painter_tool_calls"] = 0
    state["painter_model_calls"] = 0
    return None


def painter_before_model(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """Runs before every painter model call: shows it the current canvas."""
    state = callback_context.state
    calls = int(state.get("painter_model_calls", 0)) + 1
    state["painter_model_calls"] = calls

    # Safety limit: if the painter keeps going too long, I skip the model call
    # and return a short reply instead, which ends its turn.
    if calls > MAX_PAINTER_MODEL_CALLS:
        return LlmResponse(
            content=types.Content(
                role="model",
                parts=[types.Part(text=prompts.PAINTER_OUT_OF_STEPS)],
            )
        )

    used = int(state.get("painter_tool_calls", 0))
    note = prompts.PAINTER_CANVAS_NOTE.format(
        round=_round(state),
        used=used,
        left=max(0, MAX_TOOL_CALLS_PER_ROUND - used),
    )
    if used:
        note += prompts.PAINTER_ALREADY_APPLIED

    # The painter sees the canvas enlarged 3x with a labelled grid, so it can
    # read coordinates from the picture instead of guessing.
    _append_user_parts(llm_request, [
        types.Part(text=note),
        _png_part(CANVAS.gridded_png_bytes(scale=3)),
    ])
    return None


def painter_before_tool(
    tool: BaseTool, args: dict[str, Any], tool_context: ToolContext
) -> Optional[dict]:
    """Runs before every drawing tool: counts the actions used this round.

    When the painter has used all its actions, the tool is not run and the
    painter gets a message telling it to finish instead.
    """
    state = tool_context.state
    used = int(state.get("painter_tool_calls", 0))
    if used >= MAX_TOOL_CALLS_PER_ROUND:
        return {"status": "error", "message": prompts.PAINTER_OUT_OF_ACTIONS}
    state["painter_tool_calls"] = used + 1
    return None


async def painter_after_agent(callback_context: CallbackContext) -> None:
    """Runs when the painter is done: saves the round's image (round_NNN.png).

    It is saved here, before the critic runs, so the file is exactly the image
    the critic reviews. I also save it as an ADK artifact.
    """
    state = callback_context.state
    rnd = _round(state)
    out_dir = Path(state.get("output_dir", "output"))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"round_{rnd:03d}.png"
    CANVAS.save(str(path))
    state["last_image"] = str(path)
    try:
        await callback_context.save_artifact(
            f"round_{rnd:03d}.png", _png_part(CANVAS.png_bytes())
        )
    except ValueError:
        pass  # happens only if the runner has no artifact service
    return None


def critic_before_model(
    callback_context: CallbackContext, llm_request: LlmRequest
) -> Optional[LlmResponse]:
    """Runs before the critic's model call: gives it the actual image.

    Two images: the clean drawing to judge, and the gridded one so the
    feedback can include exact coordinates.
    """
    rnd = _round(callback_context.state)
    _append_user_parts(llm_request, [
        types.Part(text=prompts.CRITIC_IMAGE_1_NOTE.format(round=rnd)),
        _png_part(CANVAS.png_bytes(scale=2)),
        types.Part(text=prompts.CRITIC_IMAGE_2_NOTE),
        _png_part(CANVAS.gridded_png_bytes(scale=3)),
        types.Part(text=prompts.CRITIC_REQUEST),
    ])
    return None


# ------------------------------------------------------------------ agents --

def build_root_agent(max_rounds: int = MAX_ROUNDS) -> LoopAgent:
    """Creates the painter, the critic and the loop around them."""
    model = _model()

    painter = LlmAgent(
        name="painter",
        model=model,
        description="Draws and refines a picture on a 200x200 canvas using drawing tools.",
        instruction=painter_instruction,
        tools=PAINTER_TOOLS,
        # "none" = the painter only sees this round's messages, not the
        # whole history. Otherwise the context would keep growing for 30
        # rounds. The feedback comes in through the instruction anyway.
        include_contents="none",
        generate_content_config=types.GenerateContentConfig(
            temperature=0.6, max_output_tokens=4096,
        ),
        before_agent_callback=painter_before_agent,
        before_model_callback=painter_before_model,
        before_tool_callback=painter_before_tool,
        after_agent_callback=painter_after_agent,
        output_key="painter_summary",
    )

    critic = LlmAgent(
        name="critic",
        model=model,
        description="Visually evaluates the drawing and gives actionable feedback, or stops the loop.",
        instruction=critic_instruction,
        tools=[exit_loop],  # its only tool: it can't draw, only review or stop
        include_contents="none",
        generate_content_config=types.GenerateContentConfig(
            temperature=0.3, max_output_tokens=2048,  # lower = more consistent judging
        ),
        before_model_callback=critic_before_model,
        output_key="critique",  # the review is saved in state for the painter
    )

    # LoopAgent shows a DeprecationWarning in ADK 2.14.1. The assignment says
    # it's fine to use, so I hide the warning.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return LoopAgent(
            name="drawing_loop",
            description="Painter draws, Critic reviews; repeats until the Critic stops or the round limit is reached.",
            sub_agents=[painter, critic],
            max_iterations=max_rounds,
        )
