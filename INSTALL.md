# Agent installation contract

This file is for the agent handling an installation request. `video-to-skill` is a Python package that ships its own Agent Skill. Install the package with pip, then let its `install` command write the Skill. Do not clone the repository into a Skill directory, copy `SKILL.md` by hand, or convert the Skill into a namespaced plugin.

## Install

```bash
pip install video-to-skill
video-to-skill install
```

`video-to-skill install` detects Claude Code, Codex, GitHub Copilot, and Cursor from their user configuration directories and installs the Skill for each. When the user asked for specific hosts, pass `--platform claude`, `--platform codex`, `--platform copilot`, or `--platform cursor` (repeatable). Add `--project` only when the user asks for a project-local installation.

Requirements:

- Python 3.11, 3.12, or 3.13 with pip.
- FFmpeg and ffprobe on `PATH` before media processing.
- Deno 2.3+ or Node.js 22+ on `PATH` for YouTube sources. The engine enables whichever it finds.

If a system program is missing, explain the prerequisite and obtain approval before installing a system package on the user's behalf.

Keep the standalone name. Claude Code must discover `/video-to-skill` and Codex must discover `$video-to-skill`.

## Verify

Run `video-to-skill doctor`, then run the installed launcher that `install` printed with `--version`. Report success only after both exit successfully and the host discovers the expected slash or dollar invocation. A new host session may be required for Skill discovery.

## How the Skill finds the engine

`install` writes `SKILL.md`, its `references/`, two launchers under `scripts/`, and `runtime.json` into the host's Skill directory. The launchers are bound to the absolute path of the Python interpreter that ran `install`, and start the engine with `python -P -m video_to_skill`. The Skill therefore runs exactly the package version installed in that environment.

- **Upgrade**: `pip install -U video-to-skill` in the same environment. The next launcher run notices the version change and rewrites the installed Skill files.
- **Moved or deleted environment**: the launcher reports that its Python environment is missing. Install the package again and re-run `video-to-skill install`.
- **Existing directory**: an identical installation is a no-op. A different `video-to-skill` Skill is never overwritten silently; `--force` updates the managed files and keeps unrelated files. A source-form copy or symbolic link left by an earlier release is replaced only with `--force`, and a replaced copy is moved to the user cache directory.
- **Uninstall**: `video-to-skill uninstall` removes the managed files and the unmodified `learn-software-operation` helper from every host. Generated Skills are kept.

## Enable route-specific capabilities

Run inspection first. Enable only the capability required by the selected evidence route:

```bash
video-to-skill ensure-capability asr
video-to-skill ensure-capability ocr
video-to-skill ensure-capability diarization
```

Use `asr` when an accessible source lacks adequate captions, `ocr` when local text extraction is material to the visual investigation, and `diarization` only when speaker separation is explicitly needed. Each command adds the matching extra of the installed version to the engine's own environment with pip, verifies it with a bounded import probe, and is a no-op when already present.

These capabilities can download large third-party packages, and speech recognition can later download a model. If the installation fails, the command prints the reason and what to run instead; report it and stop.

If installation, capability setup, doctor, or host discovery fails, report the failed prerequisite and stop. Never present a partially installed or unverified Skill as ready.
