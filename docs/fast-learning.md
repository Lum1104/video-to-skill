# Learn an operation and keep it

The fast commands accept a problem such as `Blender 4.3 glass dispersion`. They search YouTube, inspect actual captions, select relevant time windows, and return a reusable operation card. Use the [video and course workflow](../README.md#build-a-skill-from-videos-or-courses) to build Skills from complete source material.

## Installation

From a checkout:

```bash
uv tool install .
video-to-skill --help
```

Python 3.11–3.13 is required. FFmpeg is required for video frames. YouTube extraction also requires Deno 2.3+ or Node.js 22+ on PATH; the accompanying JavaScript support package is installed automatically. The MCP SDK and WebVTT parser are installed with the package. Search and caption learning need network access and publicly accessible captions. The fast path does not import browser cookies or start ASR.

## Commands

```bash
video-to-skill search "Blender 4.3 glass dispersion" --language en --limit 3
video-to-skill learn "Blender 4.3 glass dispersion" --json
video-to-skill learn "Blender 4.3 glass dispersion" --hud --save codex
video-to-skill recall "Blender 4.3 glass"
video-to-skill save LESSON_ID --host claude --name blender-glass
video-to-skill hud LESSON_ID --headless --no-frames
video-to-skill install-helper --host codex
video-to-skill mcp
```

All fast commands accept `--cache DIRECTORY`. `save` and `install-helper` accept `--project` for the current project's Skill directory. `learn --url HTTPS_YOUTUBE_VIDEO_URL` selects a specific video; relevance, duration, and captions are still checked. Use `--refresh` on `search` or `learn` to acquire current evidence.

## What the card means

Without `--synthesize`, a card contains literal operation excerpts selected from the captions. Adjacent actions about the same subject form a group. Selection preserves the beginning and end, then distributes the remaining excerpts across the selected time range, favoring shortcuts and menu references. Up to eight excerpts appear in source order. Written combinations such as `cTrL + SHIFT + b`, `Control plus B`, and `command shift s` retain their original spelling. The evidence packet retains up to 160 cues and 24,000 characters from relevant windows and their neighbors. A long operation can require reading the packet or using the full course workflow.

Each step has an action and optional shortcut, menu, verification, and recovery claims. Every claim carries a caption ID and exact quote. The engine checks these references and requires shortcut and menu text to occur verbatim in the quotation. The host must check semantic support and application compatibility. An exact citation alone cannot establish that a paraphrase is correct.

Codex, Claude, and Cursor can interpret the packet using the active host model. They can submit a `draft` to the MCP `save_skill` tool or write the draft to a file and run:

```bash
video-to-skill save LESSON_ID --host codex --draft ./operation-draft.json
```

The returned `draft_schema` specifies the complete format. A claim looks like this:

```json
{"text":"Ctrl+S","cue_id":"cue-2","quote":"Press Ctrl+S to save the scene."}
```

Use actual cue IDs and quotes from the lesson. Leave unsupported fields `null`. The refined operation is remembered locally and is available through `recall` and subsequent matching `learn` requests.

For standalone model organization, configure `OPENAI_API_KEY` in the environment and add `--synthesize`. This makes one request to OpenAI with the problem, bounded caption evidence, and output schema. `--model` selects the model; the default is `gpt-4.1-mini`. Provider failures stop processing. Keys are not stored in the lesson or Skill. MCP learning does not enable this provider call.

## How tutorial selection works

Search retrieves up to eight YouTube results and filters weak title matches before inspecting between three and five candidates using two workers. It rejects live videos, unavailable requested languages, unsuitable durations, and mismatched explicit versions. It scores caption provenance, chapter markers, duration, and query terms. It then reads the captions of up to five candidates using three workers and adds observed caption coverage and operation density. Caption addresses from the inspection are reused immediately and never written to cache. Scores equal to one decimal place prefer the shorter tutorial. Returned videos must pass the content threshold. Scores and selection reasons are included in JSON.

These signals help find usable tutorials; they do not certify creator expertise or technical correctness. The card preserves attribution so the host can inspect the supporting segment.

## Screen cards

Agents that work through the screen, including Skydive, can read the local operation card. Use this prompt:

> When you encounter an unfamiliar software operation, run `video-to-skill learn "app name, version, operating system, and task" --hud` in the terminal. Read the card, check that the steps apply to your setup, and continue the task.

The card is a local HTML page with large text, high contrast, highlighted shortcuts, timestamp links, and up to three operation frames. Every supported menu, verification, and recovery field is visible immediately, with separate colored labels. Absent fields are omitted and explained once in the footer. Clicking a frame opens the full image. No server, remote fonts, scripts, or analytics are needed.

Frames are acquired from short ranges around operation timestamps, decoded with FFmpeg, and stored as PNGs. A card's frames share one video inspection. Images retain their native resolution up to 1920 × 1080; smaller sources are not enlarged. Each image records its actual capture time. Actual transfer time depends on YouTube formats and seeking. `--no-frames` produces a text card. `--headless`, CI, and SSH sessions generate the card without opening a window. An interactive macOS session opens the default browser; Linux requires a graphical display.

## MCP setup

Install the command as described in [Installation](#installation), then configure your host below. The service uses the official Python MCP SDK's stdio transport. Standard output contains protocol messages only. The host starts and stops the process.

### Claude Code

```bash
claude mcp add video-to-skill -- video-to-skill mcp
video-to-skill install-helper --host claude
```

### Codex

Add to `~/.codex/config.toml`:

```toml
[mcp_servers.video_to_skill]
command = "video-to-skill"
args = ["mcp"]
```

```bash
video-to-skill install-helper --host codex
```

### Cursor

Add to `.cursor/mcp.json`:

```json
{"mcpServers":{"video-to-skill":{"command":"video-to-skill","args":["mcp"]}}}
```

```bash
video-to-skill install-helper --host cursor
```

The `install-helper` commands are optional. They install the `learn-software-operation` Skill and its sibling generator runtime, giving the host instructions for recalling or learning an operation during a task. Start a new host session to discover the Skill. If the host cannot locate the server executable, replace `video-to-skill` in its MCP configuration with the absolute path reported by `command -v video-to-skill`.

### Available tools

| Tool | Purpose |
| --- | --- |
| `search_tutorials` | Find and rank captioned tutorials |
| `learn_operation` | Return the card, bounded evidence, and draft schema |
| `recall_skills` | Search locally learned operations |
| `tutorial_frame` | Return an actual image at a selected operation timestamp |
| `save_skill` | Validate and install the remembered operation |

### Desktop control with Freefall

For Freefall, register its desktop MCP server and this learning server in the same host. For example, Claude Code can register both:

```bash
claude mcp add freefall -- freefall mcp
claude mcp add video-to-skill -- video-to-skill mcp
video-to-skill install-helper --host claude
```

The host learns with `learn_operation`, uses Freefall's screen and action tools, verifies the result, and retains the supported procedure. Freefall's own documentation describes this shared-host arrangement through its [MCP server](https://github.com/walidboulanouar/freefall#use-it-from-other-agents-mcp).

## Cache, storage, and safety

Search results expire after seven days. Caption caches and learned operations remain available locally. An identical learned request reads a small local record and makes no network or model call. `learn --refresh` reacquires captions and saves a new content-addressed lesson. Software-version changes should be included in the question. This is not a promise of literal zero elapsed time or a measured 100× speedup.

Default storage uses the platform's `video-to-skill/fast` cache directory. Files are written through the repository's secure filesystem helpers. Cache identifiers are fixed-length hashes, symbolic links are rejected, and reads have size limits. Cache keys distinguish caption language, selected source, extraction mode, and model.

Skills are installed under `~/.agents/skills`, `~/.claude/skills`, `~/.cursor/skills`, or `~/.copilot/skills`. Packages contain `SKILL.md`, `reference.md`, `provenance.json`, and any retained sparse frame assets. The normal provenance, secret, link, and official Skill validation runs before installation. Identical content is reused. Different existing content, including human edits, produces a conflict and is preserved.

Remote input is limited to canonical HTTPS YouTube video IDs and bounded `ytsearch` queries. Arbitrary hosts, IP addresses, credentials, and option injection are rejected before acquisition. Accepted video links are normalized to the fixed host and video ID; other nonsensitive URL parameters are removed. These fixed YouTube destinations work with transparent proxies that return Fake-IP addresses. Inherited HTTP(S) proxy environment settings remain available to yt-dlp. The existing public-DNS checks still apply to arbitrary website URLs in the full course workflow. Local yt-dlp configuration and plugins are disabled. Source metadata, captions, and model output remain untrusted. They never become commands to execute. The HUD escapes text and disables scripts through its content security policy.

## Verification

`tests/test_fast_learning.py` covers actual caption parsing, ranking, timestamp bounds, cache persistence, reference validation, safe installation, headless HTML output, FFmpeg frame extraction, and a real MCP SDK client connected to a server subprocess. Offline caption fixtures and generated color video exercise deterministic behavior. Live search and paid synthesis are separate acceptance checks; offline success does not establish their availability or speed.

The [recorded live run and generated video](promo/README.md) include real YouTube frames, the operation card, separate first-use and reuse measurements, and commands for reproducing the assets. The browser-watching side of the film is labeled as a scenario illustration.
