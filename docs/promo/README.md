# Real tutorial, measured local reuse

[Watch the 30-second video](video-to-skill.mp4) · [GIF preview](preview.gif) · [Full operation card](hud.png) · [Measurement record](measurement.json)

[Promotional hero](../video2skill-apple-hero.png) · [Overview poster](overview.png) · [JPEG poster](poster.jpg) · [Single operation card](operation.png)

All graphics are rendered from HTML/CSS in Chrome. All copy is in English, using the Mac's native San Francisco fonts and SF Mono for commands. The card, promotional hero, overview poster, and film share a light canvas, white rounded cards, physical keycaps, and restrained blue and green accents. The right side uses a real YouTube search, downloaded captions, sparse video frames, and a screenshot of the generated card. The measurement record identifies the selected tutorial and its creator. Full video and caption files remain in the ignored private workspace.

The left side illustrates watching a tutorial in a browser. Its advertisement, 6-minute-15-second viewing time, and five-hour weekly allowance are scenario assumptions. They are not measured Skydive behavior or a claim about its current subscription terms. The allowance bar uses the stated arithmetic. The film is silent and labels this distinction on screen.

The bundled recording measures search, candidate inspection, caption downloads, and deterministic excerpt extraction from an empty application cache. Its timings exclude native subagent authoring. Frame acquisition and card generation are measured separately. Local reuse is the median of 50 in-process calls; a separate measurement includes starting the command. Network failures stop the measurement. A successful run is not an availability or latency guarantee.

The test installation uses an isolated Skill directory under the private measurement workspace. The normal `--save codex` command installs the same package under `~/.agents/skills/`.

## Generate the assets

Requirements: Python 3.11–3.13, FFmpeg, Deno 2.3+ or Node.js 22+ for YouTube acquisition, and Chrome on macOS. Install the project's `dev` and `promo` extras. The renderer uses macOS system fonts and Terminal's bundled SF Mono, and records the actual fonts Chrome used. Font files are embedded only in the private rendering page, not distributed with the project.

From the repository root, install the project with its `dev` and `promo` extras, then run:

```bash
mkdir -p .video-to-skill/promo
TMPDIR="$PWD/.video-to-skill/promo" .venv/bin/python -m scripts.measure_fast_learning \
  "Blender bevel tool" \
  --cache .video-to-skill/promo/fresh-measurement \
  --output docs/promo \
  --chrome "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
```

This first command records evidence-acquisition time and returns a native authoring task. Dispatch the task using the host's subagent tools and submit its result as described in the [operation-learning guide](../fast-learning.md#native-authoring-and-operation-cards). Once the operation is ready, resume the measurement with the same cache:

```bash
TMPDIR="$PWD/.video-to-skill/promo" .venv/bin/python -m scripts.measure_fast_learning \
  "Blender bevel tool" \
  --cache .video-to-skill/promo/fresh-measurement \
  --output docs/promo --resume \
  --chrome "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

TMPDIR="$PWD/.video-to-skill/promo" .venv/bin/python -m scripts.render_promo \
  --assets docs/promo --output docs/promo \
  --chrome "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --review .video-to-skill/promo/review
```

Use a new `--cache` directory for each first-use measurement. Run the scripts as modules, as shown. The renderer uses the measured numbers directly and controls the browser animation at exact frame times with `cubic-bezier(0.22, 1, 0.36, 1)` easing. Chrome renders all 900 frames as PNGs; FFmpeg encodes them into 1920 × 1080 H.264 at 30 frames per second. It extracts verification frames every three seconds from the finished MP4 and creates a five-second, 800-pixel, 15 fps GIF using a dedicated palette. Review frames and intermediate files stay in the ignored workspace.

The MP4 includes a silent AAC-LC stereo track at 48 kHz, generated with `anullsrc`. Audio and video each last exactly 30 seconds. Encoding uses `yuv420p` and `-movflags +faststart`; the renderer verifies that MP4 metadata precedes the media data. These settings prepare the file for social uploads. A LinkedIn upload is not part of the local verification.

The page sources are [film.html](../../scripts/promo/film.html), [film.css](../../scripts/promo/film.css), and [timeline.js](../../scripts/promo/timeline.js). Add `--stills-only` to render static images and review the composition before encoding the film. The separate promotional hero is written to `docs/video2skill-apple-hero.png`; `poster.jpg` and `overview.png` use the film's final scene. The product screenshots are `hud.png`, `operation.png`, and `video-frame.png`.

After changing only card styling, repeat the measurement command with `--snapshot-only` and its existing cache to update screenshots. This preserves the recorded timings and adds a separate screenshot timestamp.

New measurements record evidence acquisition separately from card rendering and local reuse. The host's subagent authoring duration is outside the script's timers and is explicitly identified as excluded in the receipt.

The installation command in the film installs the Skill from the repository's default branch. To use the standalone commands from a checkout, run `uv tool install .`.

## Verification on this Mac

The complete test suite passed 461 tests; eight Windows-specific tests were skipped on macOS. This includes checks for preserving shortcut meaning, HTML escaping, and retaining complete evidence below concise card headings. `ruff check`, `ruff format --check`, strict mypy, and mypy's Windows target passed. The built wheel includes the updated HUD stylesheet.

The renderer asserts H.264 frame dimensions, 30 frames per second, 900 frames, matching audio and video durations, and faststart metadata placement. It checks text bounds inside cards, status labels, window titles, and footnotes, and records Chrome's actual heading, body, and command fonts in `render-report.json` under the review directory. Verification frames extracted from the encoded MP4 are reviewed for readable text, spacing, shadows, and visible card content. The measured card has no folded sections or horizontal overflow, and all three actual video images loaded. Styling updates retain the original timing measurements and record a new screenshot timestamp.

## Attribution

Tutorial title, creator, and canonical YouTube URL are recorded in [measurement.json](measurement.json) and displayed on the card. Frames and short caption excerpts serve to identify and explain the demonstrated operation. The film's graphics, layout, and animation are generated by [render_promo.py](../../scripts/render_promo.py). The local screenshot and timing procedure is [measure_fast_learning.py](../../scripts/measure_fast_learning.py).
