<p align="center">
  <a href="https://lum.is-a.dev/video-to-skill/">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/logo-dark.png" />
      <img src="docs/logo-light.png" alt="video-to-skill" width="360" />
    </picture>
  </a>
</p>

# video-to-skill

**English** | [中文](README.zh.md)

Turn videos, playlists, and courses into reusable Agent Skills for learning, practice, and real projects.

Build a Skill from a complete course, or describe a software operation, find a relevant tutorial, and save its timestamped steps for future use.

<p align="center">
  <img src="docs/video2skill-hero.png" alt="Video to Skill — Turn video courses into evidence-grounded, reusable AI skills" width="800" />
</p>

## What you get

For a video or course, `video-to-skill` organizes the material into a portable Skill directory that your agent loads on demand:

- `SKILL.md` — concise teaching and interaction instructions (localized to your requested language)
- `chapters/`, `exercises/`, `solutions/`, `playbooks/`, `reference/` — only the files justified by the source material, loaded on demand
- `assets/` — sparse, verified PNG screenshots only where visual state matters
- `sources.md`, `source-map.md`, `provenance.json` — timestamped citations and explicit coverage of any missing or failed videos

See [Ambitious AI Startup Playbook](https://github.com/Lum1104/ambitious-ai-startup-playbook) for four Skills from one founder interview, published in English with timestamped sources (`generated-skills/` submodule: `git submodule update --init --recursive`).

## Install

```bash
pip install video-to-skill
video-to-skill install
```

`video-to-skill install` detects Claude Code, Codex, GitHub Copilot, and Cursor, and installs the Skill for each one it finds. Pick hosts yourself with `--platform claude` (repeat the option for several), or add `--project` to install into the current project. Start a new session after installing.

**Prerequisites**: Python 3.11–3.13 and FFmpeg (`ffmpeg` + `ffprobe`). YouTube sources also need Deno 2.3+ or Node.js 22+ on `PATH`. The Skill runs in the Python environment you installed it into. Optional local ASR (`faster-whisper`) and OCR (`rapidocr`) are added to that environment only when a source needs them.

Upgrade with `pip install -U video-to-skill`; the installed Skill is refreshed the next time it runs. `video-to-skill uninstall` removes the Skill and leaves your generated Skills in place.

If you installed an earlier release with `npx skills add`, run `video-to-skill install --force` once to replace that copy.

## Usage

### Build a Skill from videos or courses

Pass a YouTube video or playlist, a Bilibili video or collection, another `yt-dlp`-supported URL, or a local video or audio file.

Bilibili support comes with `pip install video-to-skill`. In the same Python environment, `httpx` resolves links and retrieves metadata and subtitles. The shared `yt-dlp` searches tutorials and downloads the selected part for audio or video processing. See the [Bilibili guide](docs/bilibili.md) for collections, login, and optional speech recognition.

| Host | Command |
| --- | --- |
| Claude Code | `/video-to-skill https://www.youtube.com/playlist?list=...` |
| Codex | `$video-to-skill https://www.youtube.com/playlist?list=...` |

You can specify language or goals naturally:

```text
/video-to-skill https://... Build a Chinese Skill focused on applying this workflow to my repo.
```

Each run inventories accessible items, extracts speech and key visual evidence, runs `Analyze → Decompose → Author → Review`, validates each Skill package, and installs it for your host. Long or multi-topic videos automatically decompose into multiple focused Skills built in parallel (with a single confirmation prompt to build all or pick a subset) plus a `pack-manifest.json` summary. Interrupted runs resume cleanly from the saved workspace.

#### Use the generated Skill

Once installed (e.g. `react-performance-course`), invoke it directly (`/react-performance-course` in Claude Code or `$react-performance-course` in Codex):

| Goal | Example |
| --- | --- |
| Learn | `/react-performance-course start` |
| Practice | `/react-performance-course Give me an exercise and review my answer.` |
| Apply | `/react-performance-course Audit this repository using the course's method.` |
| Reference | `/react-performance-course What did the course recommend for this failure mode?` |

No second tutor Skill is needed.

### Learn a software operation

Describe the application and operation you need help with, including the version and operating system when relevant. Your agent searches YouTube or Bilibili tutorials, then dispatches a native subagent to organize the relevant evidence into an operation with timestamped references. Use `--source-platform bilibili` for Bilibili search or `--url` for a specific video part. Speech recognition requires explicit configuration when usable captions are unavailable.

Invoke the installed Skill:

| Host | Example |
| --- | --- |
| Claude Code | `/video-to-skill Learn Blender's bevel tool and save it as a reusable Skill.` |
| Codex | `$video-to-skill Learn Blender's bevel tool and save it as a reusable Skill.` |

The engine validates the subagent's result before the operation can be displayed, installed, or recalled. The operation card shows timestamp links, supported shortcuts, and up to three video frames. The main agent can then apply the steps to your task and verify the result. Saved operations remain available for later use.

When the agent starts learning on its own, it checks saved operations first, then shows the videos it found (date and operating system included) and asks before learning from one. The search prefers recent videos for your operating system and warns about old or mismatching ones. Set `VIDEO_TO_SKILL_AUTO_LEARN=1` to skip that question.

Authoring uses your host's existing model through its native subagent tools. The [operation-learning guide](docs/fast-learning.md) covers the CLI and MCP task protocol, runtime requirements, local recall, and card options.

### Connect your agent through MCP

Codex, Claude Code, and Cursor can use the MCP server to search tutorials, read operation evidence and video frames, recall learned operations, and save Skills during a task. Configure your host to run `video-to-skill mcp`; see [MCP setup](docs/fast-learning.md#mcp-setup) for configuration and the optional learning helper Skill.

## How it works

The video and course workflow follows five stages:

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

- [Operation learning and MCP setup](docs/fast-learning.md)
- [Operation card, demo video, and recorded measurements](docs/promo/README.md)
- [Generated Skill V2 design](docs/generated-skill-v2.md)
- [Architecture](docs/architecture.md)
- [Development guide](docs/development.md)
- [Providers](docs/providers.md)
- [Security model](docs/security.md)

Inspired by [book-to-skill](https://github.com/virgiliojr94/book-to-skill) and [Youtube2Webpage](https://github.com/obra/Youtube2Webpage).
