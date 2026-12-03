# Assignment 3: Painter and Critic agents with Google ADK

For this assignment I built a small multi-agent system with Google ADK (version 2.14.1). A Painter agent draws on a 200x200 canvas using drawing tools. A Critic agent looks at the picture and gives feedback. They take turns in rounds until the Critic decides the picture is finished, or until 30 rounds have passed. Both agents use Gemma 4 31B through LiteLLM. (I used Gemma 4 31B because GPT OSS 120B is being removed.)

![All rounds of the final run](output/progression.png)

## Files

| File / folder | What it contains |
|---|---|
| `main.py` | Starts the system, runs it, and saves the log and images |
| `painter_critic/agent.py` | The two agents, their callbacks and the LoopAgent (the architecture) |
| `painter_critic/prompts.py` | The instructions for both agents |
| `painter_critic/canvas.py` | The canvas and the Painter's drawing tools |
| `requirements.txt` | Pinned package versions |
| `.env.example` | Template for the API key |
| `output/` | My final run: `round_001.png` ... `round_029.png`, `final.png`, `progression.png`, `conversation_log.md` (the full conversation) and `console_output.txt` (the terminal output) |
| `docs/comparison.png` | Rounds 1, 3, 13 and 25 of the final run next to each other (used below in the README) |
| `runs/run1_original_tools/`, `runs/run2/` | Two earlier full runs. I kept them because I discuss them in the observations |

## How to run it

You need Python 3.11 or newer, and you need to be on the university network or VPN, otherwise the Lehmus API can't be reached.

```bash
python -m venv .venv
source .venv/bin/activate            # on Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -c "import google.adk; print(google.adk.__version__)"   # should print 2.14.1
```

Then copy `.env.example` to `.env` and put the API key in it:

```
LEHMUS_API_KEY=your_key_here
```

Then run:

```bash
python main.py
```

Some optional arguments:

```bash
python main.py --max-rounds 10                 # fewer rounds (30 is the maximum)
python main.py --subject "A red fox in snow"   # draw something else
python main.py --out runs/test                 # save to a different folder
```

The whole conversation is printed to the terminal and also saved to `output/conversation_log.md`. After each round the canvas is saved as `round_NNN.png`. At the end the program also saves `final.png` and `progression.png`, which shows all rounds next to each other. My full runs took between 29 and 46 minutes.

## Subject prompt

> A red-and-white striped lighthouse standing on a dark rocky cliff on the right side of the picture, at sunset. The sky is a warm gradient from deep purple at the top to orange and pink near the horizon, with a large glowing orange sun half-sunk into the sea. The sea is deep blue with lighter wave lines and an orange reflection of the sun. The lighthouse has a dark lantern room with a bright yellow light and light beams. Two or three small seagulls fly in the sky.

I picked a lighthouse at sunset because it's simple enough to draw with basic shapes, but it still has quite a lot of parts. Each part also fits one of the tools quite naturally: gradients for the sky and sea, polygons for the cliff, rectangles for the stripes, a circle for the sun and lines for the birds and light beams. The prompt also has details that are easy to check by looking ("on the right", "half-sunk", "striped"), which gives the Critic something concrete to judge.

## Design

### Structure

```
LoopAgent "drawing_loop"   (max_iterations = 30)
 ├── LlmAgent "painter"    10 drawing tools
 └── LlmAgent "critic"     exit_loop tool
```

I used the generator-critic pattern (sometimes called reflection or iterative refinement). One agent makes something, another agent evaluates it, and this repeats. It matches the round structure in the assignment, so it seemed like the obvious choice. I also think it's better to keep the two roles in separate agents. The Critic then judges the actual image and not what the Painter says it did, and in practice those were often different (more on this below).

The rounds are run by ADK's `LoopAgent`. It runs the painter and then the critic, which is one round, and `max_iterations=30` makes sure it stops after 30 rounds. In `main.py` there is no for-loop over rounds. I call `runner.run_async()` once, and the loop happens inside ADK. My code only reads the events to print and save them. (ADK 2.14.1 shows a deprecation warning for `LoopAgent`. The assignment says this is fine, so I just hid the warning.)

### How the Critic stops the loop

The Critic has one tool: ADK's built-in `exit_loop`. When it calls it, ADK sets `escalate=True` and the LoopAgent stops. The Critic can't draw anything, it can only review or stop.

The assignment doesn't say *how* the Critic should decide when to stop, so I had to choose something. I made the Critic give a score from 1 to 10 every round, with a short scoring guide in its instructions. I told it to stop when the score is 8 or more and every element of the subject is clearly in the picture, or when the drawing has stopped improving. **The score and the "8 or more" rule are my own design choice, not something from the assignment or built into the model.** I added them because without a clear standard the model either stops too early to be polite or keeps going forever, and the scores also make it easy to follow progress in the log. My code never checks the score. The Critic reads its own score and decides by itself whether to call `exit_loop`. In run 2 it gave 8/10 four times and still decided to continue, so the decision really is the model's.

### Passing feedback to the Painter

The Critic has `output_key="critique"`, so ADK saves its review in the session state. The Painter's instruction is a Python function instead of a fixed string, and every round it builds the prompt from the subject, the round number and the latest critique. I used a function instead of a `{critique}` placeholder because I also wanted the round number in there, and because the Critic's text could contain curly braces that would break the template.

### Agent instructions and roles

The full instructions are in [`painter_critic/prompts.py`](painter_critic/prompts.py). I put them in their own file so it's easy to read both and compare them. The parts in curly braces (`{subject}`, `{round}`, `{critique}`, ...) are filled in by `agent.py` every round.

I wanted the two roles to be clearly different, so they don't only have different instructions. They also have different tools, see different images and have different settings:

| | Painter | Critic |
|---|---|---|
| Role | Pixel artist that draws | Art director that only judges |
| Tools | 10 drawing tools | Only `exit_loop` |
| Sees | Canvas with a coordinate grid, refreshed after every batch of tool calls | Clean image (to judge) and gridded image (for coordinates) |
| Gets from the other agent | The Critic's latest review, inside its instruction | The Painter's short summary (but told not to trust it) |
| Output | Tool calls, then a 2-5 sentence summary | Review in a fixed format, or `exit_loop` |
| Temperature | 0.6 | 0.3 |

**Painter.** The instruction starts with its role and the one rule that matters most:

> You are PAINTER, a digital pixel artist. You draw on a 200x200 pixel canvas ONLY by calling your drawing tools. You cannot draw any other way.

After that it gets the subject, then the task for this round. In round 1 it is told to lay out the whole picture (background first, then big shapes, then details). From round 2 on, the Critic's review is pasted in, and the Painter is told to:

> Work through the critic's 'NEXT STEPS' in order. Change what they point at, keep what they say works, and do NOT repaint the whole picture from scratch unless the critic asks for that.

The rest explains the coordinate system and the grid, lists the tools, and gives rules for removing things. These rules came from what went wrong in run 1:

> NEVER hide an unwanted object by painting a flat "sky-coloured" rectangle over it. The sky is a gradient, so a flat patch shows up as an ugly block. Use erase_region.

At the end of a round the Painter writes a short summary of what it changed, with coordinates, which the Critic reads.

**Critic.** Its instruction makes clear that it doesn't draw and must trust its eyes, not the Painter:

> You are CRITIC, an experienced and demanding art director. [...] You do not draw. You look at the image and give feedback the painter can act on.
>
> Base your review strictly on what you SEE in the image. The painter's own summary may be wrong.

It has to answer in a fixed format every round:

```
SCORE: <integer 1-10>/10
WHAT WORKS:
- ...
PROBLEMS:
- <what is wrong, where (coordinates), and why it hurts the picture>
NEXT STEPS:
1. <one concrete action with coordinates, colours and shape type>
(3-5 steps, most important first)
```

The fixed format made the feedback much more useful. The Painter gets concrete steps like "erase (150,40)-(154,44)" instead of general comments like "the lighthouse could look better". The instruction ends with a scoring guide and the rule for when to stop (explained in the section above).

### Letting both agents see the canvas

This was the most important part. Each agent has a `before_model_callback` that adds the current canvas as a PNG image (`types.Part` with `inline_data`) to the request just before it goes to the model. LiteLLM converts it to the OpenAI `image_url` format, which Gemma can read.

- The **Painter** gets the canvas enlarged 3x with a magenta grid every 20 pixels, labelled with coordinates (0-200). It gets a new image before every model call, so after each batch of drawing calls it can see where its shapes actually ended up. Without the grid it would have to guess coordinates. With the grid it can read them from the picture.
- The **Critic** gets two images: the clean drawing (2x), to judge how it looks, and the gridded version, to give exact coordinates in its feedback.

The images are only added to the request and not saved in the session history, so old canvas images don't pile up over 30 rounds.

### Tools

The Painter has 10 tools. All of them draw many pixels at once, so every call makes a visible difference.

| Tool | What I use it for |
|---|---|
| `fill_background` | Filling the whole canvas with one colour |
| `draw_gradient` | Sky and sea (smooth colour changes) |
| `draw_rectangle` | Lighthouse stripes, lantern room |
| `draw_ellipse` | Sun, round shapes |
| `draw_polygon` | Cliff, rocks and other irregular shapes |
| `draw_line` | Seagulls, light beams, waves |
| `flood_fill` | Paint bucket |
| `erase_region` | Eraser that brings back the original sky/sea behind a removed object (added after run 1) |
| `pick_color` | Tells the colour of a pixel (added after run 1) |
| `undo_last_action` | Undo, up to 20 steps |

The tools return an error message instead of crashing when the input is wrong (like an unknown colour). The model can then read the message and try again. Coordinates outside the canvas are clamped to the edge.

### Other things I needed to make it work

- `include_contents="none"` on both agents, so each agent only sees the current round and not the whole history. Otherwise the context would keep growing for 30 rounds. Everything important between rounds goes through the state and the image anyway.
- A limit of 30 drawing actions per round for the Painter (`before_tool_callback`) and 8 model calls per turn (`before_model_callback`). Without these, one Painter turn could in theory go on forever.
- An `after_agent_callback` on the Painter that saves `round_NNN.png` when it finishes, so the saved image is exactly the one the Critic reviews.
- `RunConfig(max_llm_calls=5000)`, because ADK's default limit is too low for 30 rounds with many tool calls.
- Temperature 0.6 for the Painter and 0.3 for the Critic, so the drawing is a bit creative but the judging is more consistent.

## Results and observations

I did three full runs and changed the code a bit after each one. All runs are included with every image and the full log.

| Run | Folder | What was different | Rounds | How it ended | Scores |
|---|---|---|---|---|---|
| 1 | `runs/run1_original_tools/` | 8 tools, no eraser | 30 | 30-round limit | 2-7 |
| 2 | `runs/run2/` | Added `erase_region` and `pick_color` | 30 | Critic called `exit_loop` at 9/10 | 6-9 |
| 3 | `output/` (final) | Fixed a colour parsing bug | 29 | Critic called `exit_loop` at 8/10 | 6-9 |

### Improvement across rounds (final run)

![Rounds 1, 3, 13 and 25 of the final run](docs/comparison.png)

I picked four rounds from the final run to show how the picture changed. (`progression.png` in `output/` has every round.)

- **Round 1 (6/10):** The Painter drew the whole scene in the first round, but the sun floats in front of the sea, its "reflection" is a solid orange rectangle, and the cliff is a flat grey slab.
- **Round 3 (7/10):** In its first review the Critic asked the Painter to erase the rectangle, redraw the reflection as horizontal stripes and add rocks to the cliff. All three changes are in round 3, and the sun now sits half-sunk in the sea like the prompt says.
- **Round 13 (8/10):** The lighthouse now stands on the cliff and has a dark lantern room. The beam is a fan of three rays, and there are white wave highlights on the sea. But an orange line has appeared along the horizon, and there is a blue patch on the cliff.
- **Round 25 (9/10):** The orange line and the blue patch are gone, and the seagulls are now white so they stand out against the dark sky. Not everything got better though: the beam turned into one big yellow wedge, and there is a red block at the bottom of the lighthouse (both discussed under run 3 below).

### Run 1

The beginning went well. In round 1 the Painter already drew the whole scene, and around rounds 10-14 the picture had all the parts and got 7/10. But the score dropped badly twice (3/10 in round 5 and 2/10 in round 17). Both times the reason was the same. When the Critic asked the Painter to move or remove something, the Painter tried to "erase" it by painting a flat purple rectangle over it. The sky is a gradient, so this left big ugly blocks in the sky. In round 20 it even covered the cliff, and the lighthouse ended up standing in the sea.

What I found interesting is that the Critic noticed this every time and gave the exact coordinates of the blocks, even when the Painter's summary claimed everything went fine. So the feedback loop worked, but the tools were the problem: there was no proper way to erase something and get the background back.

### Run 2

To fix this I gave the canvas a separate background layer. Everything drawn with `fill_background` or `draw_gradient` is also saved there, and the new `erase_region` tool copies that layer back into a rectangle. I also added `pick_color`, told the Painter never to cover things with a flat colour, and told the Critic that the eraser exists.

This helped a lot. The lowest score went from 2 to 6, and the Painter used the eraser 77 times without leaving a single block. It got to 7/10 in round 3 (run 1 needed 10 rounds) and 8/10 around rounds 18-20. The light beams also went from thick yellow bars to thin lines, and the cliff got a much nicer rocky look made of many small polygons.

Some new problems showed up though:

- **The Critic didn't want to stop.** It gave 8/10 four times but still asked for more changes each time, mostly small things like one stray pixel or the seagulls being in too straight a line. It finally stopped at 9/10 in round 30.
- **Too much refining made things worse.** After about round 20, small fixes started breaking parts that were already good. For example, the lighthouse got thinner and lost some stripes. I think rounds 18-19 actually look better than the final round.
- **The Critic got too generous at the end.** In the last rounds it said the sun was "half-sunk into the sea", but in the picture it is sitting on top of the horizon. Once it had given high scores a few times, it seemed to stick with that opinion.
- **The Critic's coordinates are a few pixels off.** In rounds 28-30 the Critic kept asking the Painter to erase a black dot around (151-153, 39-41). I checked the image afterwards and the dot was actually at (156-159, 35-39). So each erase only removed a small part of it, and the dot was still there at the end. The model is good at seeing roughly where things are, but not accurate to a few pixels, even with the grid.
- **A bug in my colour parsing.** Gemma often wrote colours with extra quotes, like `"'#FFB347'"`. My code rejected these as invalid, which happened 115 times in run 2 (and 90 times in run 1). The Painter just retried, but it wasted part of its 30 actions per round. I fixed this by removing the quotes before parsing, and did a third run with the fixed code.

### Run 3 (final)

This is the run I'm submitting. It used exactly the code in this repository, and the Critic stopped it itself in round 29. It took 28.7 minutes. (It was run with `--out runs/run3` and then copied to `output/`, which is why the file paths inside the log say `runs/run3`.)

The scores were 6, 6, 7, 7, 7, 7, 6, 7, 7, 7, 7, 7, 8, 7, 7, 7, 7, 7, 7, 6, 7, 7, 7, 8, 9, 8, 8, 8, 8. This was the steadiest of the three runs. It never dropped below 6, and after the colour fix only 2 tool calls failed. Both times the Painter tried a see-through colour (`rgba(255, 255, 0, 0.3)`), which my tools don't support. The Painter used the eraser 69 times and never ran out of actions in a round.

What went well:

- **The sun was right almost immediately.** From round 3 the sun is properly half-sunk into the sea, with a striped orange reflection under it, and it stayed like that until the end. In run 2 the sun sat on top of the horizon for all 30 rounds, so this was a clear improvement.
- **The scene matches the subject.** The final picture has a purple-to-pink sky, a deep blue sea with wave lines, a red-and-white lighthouse on a dark cliff on the right, a light beam and three seagulls.
- **Mistakes got fixed.** For example, in rounds 17-25 there was a red block stuck at the bottom of the lighthouse. The Critic kept pointing at it, and the Painter got rid of it by round 26.

What went wrong:

- **The light beam was the hardest part.** It went from thin lines (rounds 1-4), to a messy fan of yellow lines (rounds 8-11), to a huge solid yellow wedge that covered half the sky (rounds 16-18), and then to a slimmer wedge. The Critic kept asking for more "glow" and "volume", but the Painter can only draw solid colours, so more glow just meant a bigger yellow shape. The Painter even tried a transparent colour once, which shows it understood what was wanted but didn't have the right tool for it.
- **The cliff got worse over time.** In the early rounds it had some rock shapes and shading. Later it turned into a flatter grey shape with a few stray dark lines, and the Critic didn't really complain about it. It was more focused on the lighthouse and the beam.
- **The ending was a bit inconsistent.** In round 25 the Critic gave 9/10 but didn't stop, because of some small gaps at the bottom of the lighthouse. Then it gave 8/10 four times in a row, and in round 29 it called `exit_loop`. I think it used the "stopped improving" part of its stop rule, which makes sense to me. But it still wrote three next steps instead of "none - finished", like the instruction says. Also, in round 29 the Painter cleaned up the lantern room and accidentally removed the yellow light. The Critic even mentioned this, but it stopped anyway. So the final image is missing the yellow light that round 28 still had.

Compared with run 2, run 3 ended a round earlier and was 5 minutes faster. Its best picture (rounds 25-28) is, in my opinion, the best result of all three runs.

### What I learned overall

- The vision part works on both sides. The Critic often talks about things that are only visible in the image (stray marks, objects in the wrong place, colours that don't match), and it often disagrees with the Painter's own summary.
- The coordinate grid made a big difference. Both agents could talk about positions in the same numbers, so the Painter could actually follow the feedback.
- The model is clearly better at criticising than at drawing. The Critic usually finds the right problem, but the Painter sometimes fixes one thing and breaks another, or repeats a fix that didn't work.
- Good tools matter as much as good prompts. The biggest improvement in the whole project came from adding the eraser, not from changing the instructions.
