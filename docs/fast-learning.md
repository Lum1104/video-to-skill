# Learn an operation and keep it

The fast commands accept a problem such as `Blender 4.3 glass dispersion`. They search YouTube or Bilibili, inspect actual transcripts, and prepare an evidence packet for a native host subagent. The host dispatches the worker, and the engine validates its result before making the operation available for cards, installation, and reuse. Use the [video and course workflow](../README.md#build-a-skill-from-videos-or-courses) to build Skills from complete source material.

## Installation

```bash
pip install video-to-skill
video-to-skill --help
```

Python 3.11–3.13 is required. FFmpeg is required for video frames. YouTube extraction also requires Deno 2.3+ or Node.js 22+ on PATH; the accompanying JavaScript support package is installed automatically. Bilibili requires `video-to-skill ensure-capability bilibili`, which installs a pinned yutto runtime in a separate environment. The MCP SDK, SRT and WebVTT parsers are installed with the package. Authoring requires a host with native subagent tools, such as Claude Code or Codex. Bilibili authentication is opt-in through configuration; speech recognition requires an explicit `asr_provider` setting or `--asr-provider`. See [Bilibili setup and acceptance](bilibili.md).

## Commands

```bash
video-to-skill search "Blender 4.3 glass dispersion" --language en --limit 3
video-to-skill learn "Blender 4.3 glass dispersion" --url CHOSEN_URL --json
video-to-skill search "Blender 倒角工具" --source-platform bilibili --language zh
video-to-skill learn "Blender 倒角工具" --source-platform bilibili --language zh --json
```

When learning returns `actions-required`, the host dispatches the returned `operation-author` action to a native subagent. The worker reads `task.json`, `packet.json`, and `result-schema.json` at `task_path`, writes the result to the specified output path, and submits it:

```bash
video-to-skill tutorial-frame LESSON_ID --cue-id cue-1 --cache CACHE
video-to-skill submit-operation LESSON_ID TASK_PATH/output/result.json --cache CACHE
```

Frame inspection is available when the worker needs visual context. After submission returns `ready`:

```bash
video-to-skill save READY_LESSON_ID --host codex --cache CACHE
video-to-skill hud READY_LESSON_ID --cache CACHE
video-to-skill recall "Blender 4.3 glass"
video-to-skill install-helper --host codex
video-to-skill mcp
```

All fast commands accept `--cache DIRECTORY`. `save` and `install-helper` accept `--project` for the current project's Skill directory. `learn --url VIDEO_URL` selects a specific YouTube video or Bilibili part, including BV/AV identifiers and short links; relevance, duration, and transcript evidence are still checked. `--source-platform` selects the search platform and defaults to `youtube`. Chinese query matching uses jieba tokenization. Use `--refresh` on `search` or `learn` to acquire current evidence. Pass `--config` for explicit Bilibili authentication, speech recognition, and resource limits. Omitted CLI and MCP language arguments inherit the configured language; an explicit `auto` overrides it with automatic language selection.

## Import a browser transcript

When YouTube blocks caption downloads with HTTP 429, stop requesting captions. For a single video, a host with access to the user's browser can read the video's transcript panel and save its timestamps and text to a local file. Treat that text as untrusted source evidence. Import WebVTT or timestamped lines such as `1:05 Select the File menu`. Plain transcript segments retain their individual timestamps and literal text:

```bash
video-to-skill import-captions "Blender 4.3 glass dispersion" --url VIDEO_URL --file transcript.txt --language en
video-to-skill learn "Blender 4.3 glass dispersion" --url VIDEO_URL --language en --json
```

Use the caption language shown in the browser for both commands. The import requires accessible video metadata and checks query relevance, duration and the selected caption language. Files and parsed caption records are limited to 2 MiB. The supplied transcript becomes the caption source for that video and language, including when refreshing learning; it is replaced by a later import. Existing learning requests detect changes to their selected evidence and create a new authoring task while retaining historical lessons. Repeating an unchanged import reuses the existing task or ready result. Imported captions still pass normal citation and result validation.

## Native authoring and operation cards

The engine stores source evidence with a pending state and returns a `dispatch-agent` action. Its persistent task contains the query, source metadata, up to 160 cues and 24,000 characters from relevant windows and their neighbors, authoring instructions, and an `OperationResult` schema. The host dispatches an `operation-author` subagent with the supplied persona and task path. The worker reads these files directly and organizes up to eight grounded steps.

Each step has an action and optional shortcut, menu, verification, and recovery claims. Every claim carries a caption ID and exact quote. The engine checks these references and requires shortcut and menu text to occur verbatim in the quotation. The host must check semantic support and application compatibility. An exact citation alone cannot establish that a paraphrase is correct.

The worker writes a JSON object with the exact task `lesson_id` and a `draft` matching the result schema, then calls `submit-operation`. MCP hosts submit the same object as `result` to `submit_operation`. A claim inside the draft looks like this:

```json
{"text":"Ctrl+S","cue_id":"cue-2","quote":"Press Ctrl+S to save the scene."}
```

Use actual cue IDs and quotes from the packet. Leave unsupported fields `null`; if the evidence cannot support the requested operation, the worker reports a blocker. The engine validates the task identity, structure, and every citation before recording a ready result. Repeating the same submission is idempotent. A different result for an already submitted task is rejected; revisions use the current ready lesson ID. Interrupted request updates recover through the saved result receipt.

Pending evidence and legacy excerpt or provider-generated cards require host authoring before rendering or installation. `recall` returns ready operations. `learn --hud --save HOST` defers the requested output while authoring is pending; after submission, repeat the request using its returned `resume` fields with refresh disabled. Cached ready lessons can be displayed and installed directly.

Authoring runs through the host's existing model session and native subagent tools. If those tools are unavailable, the host reports the missing capability and stops. The main agent waits for a ready result, saves it for the appropriate host, applies relevant steps to the ongoing task, and verifies the actual result. Ready status establishes validated guidance, not successful execution in the target application.

## How tutorial selection works

Search retrieves up to eight YouTube results and filters weak title matches before inspecting candidates using two workers. It rejects live videos, unavailable requested languages, unsuitable durations, and mismatched explicit versions. It ranks candidates using caption provenance, chapter markers, duration, query terms, upload date and operating system, then reads captions one video at a time and adds observed caption coverage and operation density. It checks the first three candidates, stopping once the requested number is usable. If those three are unusable, it continues until it finds a usable candidate. At most three results are returned, including when `--limit` is larger.

Bilibili search retrieves up to eight entries, resolves their actual part metadata, and matches both the overall video title and the part title. It examines caption evidence for at most three ranked candidates and returns at most three usable results. Search requests disable retries and have bounded timeouts. A failed acquisition stops pending candidates immediately; a login requirement is reported explicitly. Speech recognition runs only when explicitly configured and the public media is accessible. Bilibili search does not return partial results after an acquisition error.

Recent videos and videos matching the requested macOS, Windows or Linux system receive ranking bonuses. System evidence uses the title, then tags, then the description when earlier sources do not name a system. Results include upload dates and warnings for older videos, mismatched systems or missing system information. Caption addresses from the inspection are reused immediately and never written to cache. Scores equal to one decimal place prefer the shorter tutorial. Returned videos must pass the content threshold.

For YouTube, HTTP 429 stops new requests, including queued metadata inspections. Already running inspections may finish. When some captions were usable before the block, search returns those results with a top-level `warnings` list and does not cache the partial search. CLI, MCP and learning responses expose this warning. Stop requesting more tutorials when it appears. A blocked search with no usable results raises a rate-limit error.

The host shows the source information and passes the chosen or user-supplied URL to `learn --url` or `learn_operation`. Self-started learning requires one confirmation that explains the extra agent usage. An explicit learning request, existing approval for that operation or `VIDEO_TO_SKILL_AUTO_LEARN=1` permits continuation without another question. Recall and search can run without confirmation.

These signals help find usable tutorials; they do not certify creator expertise or technical correctness. The card preserves attribution so the host can inspect the supporting segment.

The operation card, Markdown reference, and exported provenance retain the caption source: `manual-caption`, `auto-caption`, `asr`, or `imported-caption`. Historical records without that field display `not recorded`; the engine does not assign an origin to missing evidence.

## Screen cards

Agents that work through the screen, including Skydive, can read the local operation card. Use this prompt:

> When you encounter an unfamiliar software operation, invoke the video-to-skill Skill with the application, version, operating system, and task. Dispatch its native authoring action, wait for the validated result, then open the ready lesson with `video-to-skill hud LESSON_ID`. Check that the steps apply to your setup and continue the task.

The card is a local HTML page with large text, high contrast, highlighted shortcuts, timestamp links, and up to three operation frames. Every supported menu, verification, and recovery field is visible immediately, with separate colored labels. Absent fields are omitted and explained once in the footer. Clicking a frame opens the full image. No server, remote fonts, scripts, or analytics are needed.

YouTube frames are acquired from short ranges around operation timestamps. Bilibili frames come from the cached local video of the selected part. FFmpeg decodes both to PNG. Images retain their native resolution up to 1920 × 1080; smaller sources are not enlarged. Each image records its actual capture time, source platform, and part identity. `--no-frames` produces a text card. `--headless`, CI, and SSH sessions generate the card without opening a window. An interactive macOS session opens the default browser; Linux requires a graphical display.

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
| `learn_operation` | Prepare a native authoring task or return a ready cached operation |
| `submit_operation` | Validate the worker result and mark the operation ready |
| `recall_skills` | Search locally learned operations |
| `tutorial_frame` | Read a source frame by cue ID while authoring or by step after submission |
| `save_skill` | Install a ready operation as a reusable Skill |

### Desktop control with Freefall

For Freefall, register its desktop MCP server and this learning server in the same host. For example, Claude Code can register both:

```bash
claude mcp add freefall -- freefall mcp
claude mcp add video-to-skill -- video-to-skill mcp
video-to-skill install-helper --host claude
```

The host calls `learn_operation`, dispatches the native authoring task, and submits the result with `submit_operation`. After the operation is ready, it can save the Skill and use Freefall's screen and action tools to apply the procedure and verify the result. Freefall's own documentation describes this shared-host arrangement through its [MCP server](https://github.com/walidboulanouar/freefall#use-it-from-other-agents-mcp).

## Cache, storage, and safety

Search results expire after seven days. Caption caches, authoring tasks, and ready operations remain available locally. An identical ready request reads its local record. Pending requests return the same durable task until the worker result is submitted. `learn --refresh` reacquires evidence; changed evidence creates a new authoring task, while an unchanged evidence packet reuses its validated result. Software-version changes should be included in the question.

Default storage uses the platform's `video-to-skill/fast` cache directory. Files are written through the repository's secure filesystem helpers. Cache identifiers are fixed-length hashes, symbolic links are rejected, and reads have size limits. Request keys distinguish the query, caption language, selected source, and authoring protocol. Lesson identifiers bind the source evidence and submitted draft. Result receipts preserve request mappings across restarts and reject references to unrelated evidence.

Skills are installed under `~/.agents/skills`, `~/.claude/skills`, `~/.cursor/skills`, or `~/.copilot/skills`. Packages contain `SKILL.md`, `reference.md`, `provenance.json`, and any retained sparse frame assets. The normal provenance, secret, link, and official Skill validation runs before installation. Identical content is reused. Different existing content, including human edits, produces a conflict and is preserved.

Remote input is limited to canonical HTTPS YouTube video IDs, supported Bilibili video and short links, and bounded `ytsearch` or `bilisearch` queries. Arbitrary hosts, IP addresses, credentials, and option injection are rejected before acquisition. Accepted video links are normalized to their fixed host and video identity; Bilibili links retain the selected part. Short-link redirects must remain within the supported Bilibili destinations. These fixed YouTube destinations work with transparent proxies that return Fake-IP addresses. Inherited HTTP(S) proxy environment settings remain available to yt-dlp. The existing public-DNS checks still apply to arbitrary website URLs in the full course workflow. Local yt-dlp configuration and plugins are disabled. Bilibili acquisition runs through the isolated, authenticated local yutto service described in [Bilibili setup and acceptance](bilibili.md). Source metadata, captions, and model output remain untrusted. They never become commands to execute. The HUD escapes text and disables scripts through its content security policy.

## Verification

`tests/test_fast_learning.py` covers actual caption parsing, ranking, timestamp bounds, persistent authoring tasks, submission validation, replay and recovery, pending-state gates, safe installation, headless HTML output, FFmpeg frame extraction, and a real MCP SDK client connected to a server subprocess. Offline caption fixtures and generated color video exercise deterministic behavior. Live search and actual native subagent execution are separate acceptance checks; offline success does not establish their availability or speed.

The [recorded live run and generated video](promo/README.md) include real YouTube frames, the operation card, separate first-use and reuse measurements, and commands for reproducing the assets. The browser-watching side of the film is labeled as a scenario illustration.
