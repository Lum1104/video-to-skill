# video-to-skill

**English** | [中文](README.zh.md)

Learn a software operation from a video tutorial and keep it as an Agent Skill. Describe the problem, read the relevant steps with timestamps, and reuse what you learned locally.

The full video, playlist, and course workflow remains available for teaching, practice, reference, and applying complete methods.

<p align="center">
  <a href="docs/promo/video-to-skill.mp4"><img src="docs/video2skill-apple-hero.png" alt="Describe a problem, read the tutorial evidence, and keep a reusable local Skill" width="960" /></a>
</p>

[Watch the 30-second video](docs/promo/video-to-skill.mp4) · [Read the real operation card](docs/promo/hud.png) · [Measurements and reproduction](docs/promo/README.md)

<p align="center">
  <a href="docs/promo/video-to-skill.mp4"><img src="docs/promo/preview.gif" alt="A macOS-style operation card with physical keycaps and real Blender frames" width="800" /></a>
</p>

## What you get

Instead of dumping a raw transcript, `video-to-skill` compiles videos into a portable, on-demand Skill directory:

- `SKILL.md` — concise teaching and interaction instructions (localized to your requested language)
- `chapters/`, `exercises/`, `solutions/`, `playbooks/`, `reference/` — only the files justified by the source material, loaded on demand
- `assets/` — sparse, verified PNG screenshots only where visual state matters
- `sources.md`, `source-map.md`, `provenance.json` — timestamped citations and explicit coverage of any missing or failed videos

See [Ambitious AI Startup Playbook](https://github.com/Lum1104/ambitious-ai-startup-playbook) for an example generated Skill (`generated-skills/` submodule: `git submodule update --init --recursive`).

## Install

Install with the [Agent Skills CLI](https://github.com/vercel-labs/skills) (requires Node.js / `npx`):

```bash
npx skills add Lum1104/video-to-skill --skill video-to-skill --global --agent claude-code --agent codex --yes
```

Or ask Claude Code / Codex directly:

```text
Install video-to-skill globally from https://github.com/Lum1104/video-to-skill and verify its private runtime.
```

Start a new session after installing.

**Prerequisites**: Python 3.11–3.13, FFmpeg (`ffmpeg` + `ffprobe`), and network access on first run. The Skill creates and manages its own private Python runtime automatically—you do not need to create a virtualenv or run `pip`. Optional local ASR (`faster-whisper`) and OCR (`rapidocr`) are installed inside that private runtime only when needed.

## Usage

### Learn an operation while working

Install the command from your checkout with `uv tool install .`, then run:

```bash
video-to-skill learn "Blender 4.3 glass dispersion"
video-to-skill learn "Blender 4.3 glass dispersion" --hud --save codex
```

Search checks several candidates and reads their captions. Ranking accounts for the requested version, caption source, chapters, duration, caption coverage, and operation density. The result records why each tutorial was selected. Repeating a learned request reads the local cache without downloading or calling a model.

The default card contains timed operation excerpts, with shortcuts, menu references, checks, and recovery where the captions establish them. Codex and Claude can interpret the accompanying evidence using their own models. `--synthesize` explicitly enables one OpenAI API request to organize the selected evidence; it requires `OPENAI_API_KEY`. Missing information stays marked as missing.

`--hud` opens a local card with large text, a shortcut strip, and up to three video frames. Supported menus, checks, and recovery instructions are visible immediately. Repeated evidence appears once with its field labels; missing fields do not fill the screen. Use `--headless` to generate it without opening a window, and `--no-frames` for a text-only card. YouTube extraction requires Deno 2.3+ or Node.js 22+ on PATH and works with Fake-IP transparent proxies.

One real run searched for `Blender bevel tool` and selected Blender's [Bevel Tool — Blender 2.80 Fundamentals](https://www.youtube.com/watch?v=JSvGts95S7A):

| Measured operation | Time |
| --- | ---: |
| Search, read captions, extract steps from an empty application cache | 17.782 seconds |
| Acquire three frames and generate the card | 17.670 seconds |
| Read the learned operation locally, median of 50 calls | 10.315 milliseconds |
| Repeat through the full command, including process startup | 1.140 seconds |

The run used no paid model. Local reuse made no download or model request. [The measurement record](docs/promo/measurement.json) identifies the source and timing boundaries. The browser-watching side of the promotional film is a labeled illustration; its viewing time and allowance are scenario assumptions.

### Skydive

Give Skydive this instruction:

> When an unfamiliar software operation blocks the task, open Terminal and run `video-to-skill learn "APPLICATION VERSION OPERATION" --hud`. Read the card, check that the steps match the application, and continue the task. Include the operating system in the question when shortcuts matter.

The card uses the browser to display one local page. Skydive reads it from the screen. Add `--save codex` to keep the same operation under `~/.agents/skills`; use `recall` or `hud LESSON_ID` to reopen learned material.

### Codex, Claude Code, Cursor, and Freefall

Start the MCP server with `video-to-skill mcp`. It provides `search_tutorials`, `learn_operation`, `recall_skills`, `save_skill`, and `tutorial_frame`.

Claude Code:

```bash
claude mcp add video-to-skill -- video-to-skill mcp
video-to-skill install-helper --host claude
```

Codex (`~/.codex/config.toml`):

```toml
[mcp_servers.video_to_skill]
command = "video-to-skill"
args = ["mcp"]
```

```bash
video-to-skill install-helper --host codex
```

Cursor (`.cursor/mcp.json`):

```json
{"mcpServers":{"video-to-skill":{"command":"video-to-skill","args":["mcp"]}}}
```

Install its reminder with `video-to-skill install-helper --host cursor`. Restart the host session so it discovers the Skill. If the host cannot locate the executable, use the absolute path reported by `command -v video-to-skill`.

[Freefall exposes desktop controls through its own MCP server](https://github.com/walidboulanouar/freefall#use-it-from-other-agents-mcp). Register both `freefall mcp` and `video-to-skill mcp` in Codex, Claude Code, or Cursor. The host can then learn an operation and apply it through Freefall. Freefall's documented integration is a server; this setup does not assume an external-tool configuration inside its desktop planner.

See [the complete fast-learning guide](docs/fast-learning.md) for saving, cache refresh, evidence rules, and all commands. First-use time depends on YouTube, network access, and optional screenshots or synthesis. The project does not claim a measured 100× speedup or a fixed first-use time.

### 1. Generate a Skill from video sources

Pass a YouTube URL/playlist, Bilibili video/series, other `yt-dlp`-supported URL, or local video/audio file:

| Host | Command |
| --- | --- |
| Claude Code | `/video-to-skill https://www.youtube.com/playlist?list=...` |
| Codex | `$video-to-skill https://www.youtube.com/playlist?list=...` |

You can specify language or goals naturally:

```text
/video-to-skill https://... Build a Chinese Skill focused on applying this workflow to my repo.
```

Each run inventories accessible items, extracts speech and key visual evidence, runs `Analyze → Decompose → Author → Review`, validates each Skill package, and installs it for your host. Long or multi-topic videos automatically decompose into multiple focused Skills built in parallel (with a single confirmation prompt to build all or pick a subset) plus a `pack-manifest.json` summary. Interrupted runs resume cleanly from the saved workspace.

### 2. Use the generated Skill

Once installed (e.g. `react-performance-course`), invoke it directly (`/react-performance-course` in Claude Code or `$react-performance-course` in Codex):

| Goal | Example |
| --- | --- |
| Learn | `/react-performance-course start` |
| Practice | `/react-performance-course Give me an exercise and review my answer.` |
| Apply | `/react-performance-course Audit this repository using the course's method.` |
| Reference | `/react-performance-course What did the course recommend for this failure mode?` |

No second tutor Skill is needed.

## How it works

1. **Acquire**: resolves playlists/local files and collects metadata, captions, audio, and capped analysis video (default 720p). Isolated failures are recorded in `sources.md` without discarding working items.
2. **Analyze**: aligns transcripts, chapters, scene changes, and OCR; inspects contact sheets via native host vision and pulls dense frame windows only when needed.
3. **Decompose**: keeps cohesive single-topic videos as one Skill automatically, or splits long/multi-topic videos into focused Skills built in parallel with a shared `pack-manifest.json`.
4. **Author**: plans a curriculum per Skill, writes grounded Markdown artifacts, and selects only essential teaching visuals.
5. **Review & install**: runs one independent critic per Skill against the rendered preview (up to 2 repair cycles), validates structure/safety, and installs without silently overwriting existing different Skills.

## Privacy & access

- **Private workspace stays local**: raw media, transcripts, frames, cookies, and the SQLite workspace DB are excluded from generated Skills.
- **Native vision first**: frames stay with your active host agent by default; hosted vision providers are opt-in.
- **Authorized access only**: optional browser cookies or `cookies.txt` are snapshotted privately and deleted on exit. Does not bypass DRM or paywalls. You are responsible for permission to process and distribute source material.

## Documentation

- [Generated Skill V2 design](docs/generated-skill-v2.md)
- [Architecture](docs/architecture.md)
- [Development guide](docs/development.md)
- [Providers](docs/providers.md)
- [Security model](docs/security.md)

Inspired by [book-to-skill](https://github.com/virgiliojr94/book-to-skill) and [Youtube2Webpage](https://github.com/obra/Youtube2Webpage).
