"""Starts the Painter + Critic system.

How to use:
    python main.py                       # default subject, up to 30 rounds
    python main.py --max-rounds 10       # fewer rounds
    python main.py --subject "A cat..."  # draw something else
    python main.py --out runs/try2       # save to another folder

What it saves (in the output folder, "output" by default):
    round_001.png, round_002.png, ...   the canvas after each round
    final.png                           the last canvas
    progression.png                     all rounds next to each other
    conversation_log.md                 the whole Painter <-> Critic conversation

Note: there is no for-loop over the rounds in this file. I call
runner.run_async() once, and ADK's LoopAgent runs all the rounds inside it.
This file only prints and saves what happens.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
import time
import warnings
from datetime import datetime
from pathlib import Path

from google.adk.agents.run_config import RunConfig
from google.adk.runners import InMemoryRunner
from google.genai import types

from painter_critic.agent import DEFAULT_SUBJECT, MAX_ROUNDS, MODEL_ID, build_root_agent
from painter_critic.canvas import CANVAS

# hide warnings that would clutter the output (e.g. the LoopAgent deprecation)
warnings.filterwarnings("ignore", category=DeprecationWarning)
warnings.filterwarnings("ignore", category=UserWarning)
logging.getLogger("LiteLLM").setLevel(logging.WARNING)

APP_NAME = "painter_critic"
USER_ID = "student"


class ConversationLog:
    """Prints everything to the terminal and also writes it to a Markdown file."""

    def __init__(self, path: Path):
        self.path = path
        self.fh = path.open("w", encoding="utf-8")
        self.last_round = 0

    def write(self, text: str = "") -> None:
        print(text, flush=True)
        self.fh.write(text + "\n")
        self.fh.flush()

    def close(self) -> None:
        self.fh.close()


def _short(value, limit: int = 300) -> str:
    """Cuts long tool arguments/results so the log stays readable."""
    s = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _render_event(event, log: ConversationLog, round_no: int) -> None:
    """Writes one ADK event to the log: agent messages, tool calls and tool results."""
    if round_no != log.last_round:
        log.last_round = round_no
        log.write(f"\n---\n\n## Round {round_no}\n")

    if not event.content or not event.content.parts:
        return
    author = event.author.upper()
    for part in event.content.parts:
        if part.thought:  # skip the model's hidden reasoning, if any
            continue
        if part.text and part.text.strip():
            log.write(f"**{author}:**\n\n{part.text.strip()}\n")
        elif part.function_call:
            fc = part.function_call
            log.write(f"- `{event.author}` -> tool `{fc.name}({_short(fc.args or {}, 400)})`")
        elif part.function_response:
            fr = part.function_response
            resp = fr.response or {}
            msg = resp.get("message", resp) if isinstance(resp, dict) else resp
            log.write(f"  - result `{fr.name}`: {_short(msg, 200)}")


def _make_contact_sheet(out_dir: Path) -> None:
    """Puts all round images in one picture (progression.png), 5 per row."""
    from PIL import Image, ImageDraw

    files = sorted(out_dir.glob("round_*.png"))
    if not files:
        return
    cols = min(5, len(files))
    rows = (len(files) + cols - 1) // cols
    cell, label = 200, 18
    sheet = Image.new("RGB", (cols * (cell + 6) + 6, rows * (cell + label + 6) + 6), "white")
    d = ImageDraw.Draw(sheet)
    for i, f in enumerate(files):
        x = 6 + (i % cols) * (cell + 6)
        y = 6 + (i // cols) * (cell + label + 6)
        d.text((x, y + 2), f.stem.replace("_", " "), fill="black")
        sheet.paste(Image.open(f).convert("RGB"), (x, y + label))
    sheet.save(out_dir / "progression.png")


async def run(subject: str, max_rounds: int, out_dir: Path) -> None:
    # remove images from an older run so they don't get mixed up
    if out_dir.exists():
        for old in out_dir.glob("round_*.png"):
            old.unlink()
    out_dir.mkdir(parents=True, exist_ok=True)
    CANVAS.reset("white")

    # the LoopAgent with the painter and the critic (see painter_critic/agent.py)
    root_agent = build_root_agent(max_rounds=max_rounds)
    runner = InMemoryRunner(agent=root_agent, app_name=APP_NAME)
    # the starting state: the agents read the subject and the output folder from it
    session = await runner.session_service.create_session(
        app_name=APP_NAME,
        user_id=USER_ID,
        state={"subject": subject, "output_dir": str(out_dir), "round": 0},
    )

    log = ConversationLog(out_dir / "conversation_log.md")
    log.write("# Painter <-> Critic conversation log\n")
    log.write(f"- Started: {datetime.now().isoformat(timespec='seconds')}")
    log.write(f"- Model: Gemma 4 31B (`{MODEL_ID}`) via LiteLLM, for both agents")
    log.write(f"- Max rounds: {max_rounds}")
    log.write(f"- Subject prompt: {subject}\n")

    # the first message, which starts the painter in round 1
    user_msg = types.Content(
        role="user",
        parts=[types.Part(text=f"Please paint this subject on the canvas: {subject}")],
    )
    log.write(f"**USER:**\n\n{user_msg.parts[0].text}\n")

    t0 = time.time()
    stopped_by_critic = False
    round_no = 0
    saved_rounds: set[int] = set()
    # This is the only call that runs the agents. The LoopAgent does all the
    # rounds inside it, and here I just go through the events it produces.
    # max_llm_calls is raised because ADK's default limit is too low for 30 rounds.
    async for event in runner.run_async(
        user_id=USER_ID,
        session_id=session.id,
        new_message=user_msg,
        run_config=RunConfig(max_llm_calls=5000),
    ):
        # painter_before_agent writes the new round number to the state
        if event.actions and event.actions.state_delta.get("round"):
            round_no = int(event.actions.state_delta["round"])
        if event.author == "painter" and round_no == 0:
            round_no = 1
        _render_event(event, log, round_no)
        if (event.author == "painter" and event.is_final_response()
                and round_no not in saved_rounds):
            saved_rounds.add(round_no)
            log.write(f"*[saved {out_dir / f'round_{round_no:03d}.png'}]*\n")
        # exit_loop sets escalate=True, which is how the critic stops the loop
        if event.actions and event.actions.escalate:
            stopped_by_critic = True

    # the loop is finished: save the final image, the overview and a summary
    elapsed = time.time() - t0
    CANVAS.save(str(out_dir / "final.png"))
    _make_contact_sheet(out_dir)
    final = await runner.session_service.get_session(
        app_name=APP_NAME, user_id=USER_ID, session_id=session.id
    )
    rounds_done = int(final.state.get("round", 0))
    reason = (
        "the Critic called exit_loop" if stopped_by_critic
        else f"the {max_rounds}-round limit was reached"
    )
    log.write("\n---\n\n## Summary\n")
    log.write(f"- Rounds completed: {rounds_done}")
    log.write(f"- Stopped because: {reason}")
    log.write(f"- Wall time: {elapsed / 60:.1f} min")
    log.write(f"- Images: {out_dir}/round_001.png ... round_{rounds_done:03d}.png, final.png, progression.png")
    log.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="ADK Painter + Critic multi-agent drawing")
    parser.add_argument("--subject", default=DEFAULT_SUBJECT, help="What to paint")
    parser.add_argument("--max-rounds", type=int, default=MAX_ROUNDS,
                        help=f"Maximum Painter+Critic rounds (default and cap: {MAX_ROUNDS})")
    parser.add_argument("--out", default="output", help="Output folder")
    args = parser.parse_args()
    max_rounds = max(1, min(MAX_ROUNDS, args.max_rounds))
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")  # so the Windows terminal can print all characters
    asyncio.run(run(args.subject, max_rounds, Path(args.out)))


if __name__ == "__main__":
    main()
