<p align="center">
  <a href="https://lum.is-a.dev/video-to-skill/">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/logo-dark.png" />
      <img src="docs/logo-light.png" alt="video-to-skill" width="360" />
    </picture>
  </a>
</p>

# video-to-skill

[English](README.md) | **中文**

把视频、合集和课程里的知识与方法，转成 AI 助手可以反复使用的 Agent Skills，用于学习、练习和实际项目。

你可以从完整课程构建 Skill，也可以描述一个具体的软件操作，让助手查找教程、提取带时间戳的步骤，并保存下来供后续使用。

<p align="center">
  <img src="docs/video2skill-hero.png" alt="Video to Skill — 把视频课程变成有据可查、可复用的 AI 技能" width="800" />
</p>

## 你会得到什么

对于视频或课程，`video-to-skill` 会把内容整理成一套结构清晰、按需加载、可直接复用的 Skill 目录：

- `SKILL.md` — 精炼的教学与交互指南，按你指定的语言生成
- `chapters/`、`exercises/`、`solutions/`、`playbooks/`、`reference/` — 按内容实际需要生成的分册文件，用到再读，不占多余上下文
- `assets/` — 只在画面信息确实关键时才截取的少量 PNG 关键帧，张张经过校验
- `sources.md`、`source-map.md`、`provenance.json` — 带时间戳的溯源索引，哪个视频漏了、失败了都会写明

查看示例合集 [Ambitious AI Startup Playbook](https://github.com/Lum1104/ambitious-ai-startup-playbook)：一场创业访谈形成四个英文 Skill，每个 Skill 都附有来源时间戳。合集位于 `generated-skills/` 子模块，运行 `git submodule update --init --recursive` 即可获取。

## 安装

```bash
pip install video-to-skill
video-to-skill install
```

`video-to-skill install` 会检测本机的 Claude Code、Codex、GitHub Copilot 和 Cursor，检测到哪个就给哪个装上 Skill。想自己指定，用 `--platform claude`（可重复写多个）；想装到当前项目里，加 `--project`。装完后重开一个新会话即可生效。

**环境要求**：Python 3.11–3.13、FFmpeg（`ffmpeg` + `ffprobe`）。处理 YouTube 视频还需要 `PATH` 上有 Deno 2.3+ 或 Node.js 22+。Skill 就运行在你执行 `pip install` 的那个 Python 环境里。本地语音转写（`faster-whisper`）和 OCR（`rapidocr`）等可选依赖只在视频确实需要时才装进这个环境。

升级用 `pip install -U video-to-skill`，已安装的 Skill 会在下次运行时自动更新。`video-to-skill uninstall` 会移除 Skill，你生成的课程 Skill 不受影响。

如果之前是用 `npx skills add` 装的旧版本，运行一次 `video-to-skill install --force` 替换掉旧的那份即可。

## 快速上手

### 从视频或课程构建 Skill

可以提供 YouTube 视频或播放列表、Bilibili 视频或合集、其他 `yt-dlp` 支持的链接，或者本地视频和音频文件。

执行 `pip install video-to-skill` 即可使用 Bilibili 功能。引擎在同一个 Python 环境中使用 `httpx` 解析链接、读取视频信息和下载字幕，使用与 YouTube 共用的 `yt-dlp` 搜索教程、下载指定分集的音频或视频。分集、合集、登录授权和语音识别配置详见 [Bilibili 使用指南](docs/bilibili.md)。

| 工具 | 调用方式 |
| --- | --- |
| Claude Code | `/video-to-skill https://www.youtube.com/playlist?list=...` |
| Codex | `$video-to-skill https://www.youtube.com/playlist?list=...` |

想用什么语言、侧重什么目标，直接用自然语言交代就行：

```text
/video-to-skill https://... 帮我做成一个中文 Skill，重点放在怎么把这套流程落地到我现在的仓库里。
```

跑起来之后，它会自动清点能拉到的视频、提取语音和关键画面，依次走完 **分析 → 拆分 → 编写 → 评审**（`Analyze → Decompose → Author → Review`）流程，校验通过后直接装好。遇到长视频或多主题课程，它会自动拆成几个更聚焦的 Skill 并行构建，只需确认一次让你选全部构建还是挑其中几个，并附带一份 `pack-manifest.json` 总览清单。中途断了也没关系，重跑会接着上次保存的工作区继续。

#### 使用生成的 Skill

装好之后（比如生成了 `react-performance-course`），像普通 Skill 一样调用就行（Claude Code 用 `/react-performance-course`，Codex 用 `$react-performance-course`）：

| 场景 | 示例 |
| --- | --- |
| 系统学习 | `/react-performance-course start` |
| 刷题巩固 | `/react-performance-course 给我出一道练习题，顺便点评下我的答案。` |
| 项目实战 | `/react-performance-course 照着课程里的方法，帮我审一遍这个仓库。` |
| 随手查阅 | `/react-performance-course 遇到这种故障模式，课程里是怎么建议的？` |

开箱即用，不需要再额外配什么“导师 Skill”。

### 学习具体的软件操作

描述需要使用的软件和具体操作，必要时注明软件版本与操作系统。助手可以搜索 YouTube 或 Bilibili 教程，再通过宿主的原生工具启动 subagent，结合相关证据整理操作步骤，并保留时间戳和来源引用。命令行使用 `--source-platform bilibili` 选择 Bilibili 搜索，也可以通过 `--url` 指定视频和分集。字幕不可用时，需要明确配置语音识别才能继续。

直接调用已经安装的 Skill：

| 工具 | 示例 |
| --- | --- |
| Claude Code | `/video-to-skill 学习 Blender 的倒角工具，并保存为可复用的 Skill。` |
| Codex | `$video-to-skill 学习 Blender 的倒角工具，并保存为可复用的 Skill。` |

引擎会校验 subagent 提交的结果，通过后才能展示操作卡片、安装 Skill 或作为已学操作检索。操作卡片包含时间戳链接、有来源依据的快捷键，以及最多三张视频画面。主助手随后可以把步骤应用到当前任务，并验证实际结果；已经保存的操作可以在后续任务中复用。

整理过程通过宿主的原生 subagent 工具使用现有模型能力。CLI 与 MCP 的任务流程、运行环境要求、本地查找和卡片选项见[操作学习指南](docs/fast-learning.md)。

当助手自行决定学习时，会先查找已保存的操作，然后列出找到的视频（含日期和操作系统），学习前先征求你的同意。搜索优先选择较新且匹配你操作系统的视频，并对过旧或不匹配的视频给出提示。设置 `VIDEO_TO_SKILL_AUTO_LEARN=1` 可跳过询问。

### 通过 MCP 接入助手

Codex、Claude Code 和 Cursor 可以通过 MCP 服务，在执行任务时搜索教程、读取操作证据与视频画面、查找已学操作，并保存 Skill。将宿主的服务命令配置为 `video-to-skill mcp`，具体配置和可选的学习辅助 Skill 见 [MCP 接入说明](docs/fast-learning.md#mcp-setup)。

## 工作原理

视频与课程的处理流程包含五个阶段：

1. **采集（Acquire）**：解析播放列表或本地文件，拉取元数据、字幕、音频，以及控好分辨率的分析视频（默认 720p）。个别视频拉取失败也没关系，会记进 `sources.md`，不影响其他正常内容。
2. **分析（Analyze）**：把字幕、章节、画面切换和 OCR 文字按时间轴对齐；先用宿主自带的视觉能力快速过一遍缩略图拼图（contact sheet），只有在需要看清细节的地方才会按需细抽密集帧。
3. **拆分（Decompose）**：主题集中的视频保持单个 Skill；篇幅长或跨多个主题的视频，则拆成多个专精 Skill 并行生成，并用 `pack-manifest.json` 串起来。
4. **编写（Author）**：为每个 Skill 设计课程结构，产出言之有据的 Markdown 内容，并只挑选真正有助于理解的画面作为配图。
5. **评审与安装（Review & Install）**：给每个 Skill 单独派一名独立评审对着渲染效果挑刺（最多自动返工 2 轮），通过结构和安全校验后自动安装——如果碰到同名但内容不同的已有 Skill，绝不会偷偷覆盖。

## 隐私与权限

- **原始素材全留本地**：音视频文件、逐字稿、抽帧图片、Cookie 和工作区 SQLite 数据库都只留在本地私有目录，绝不会打包进最终的 Skill。
- **默认走原生视觉**：视频画面默认由当前编程助手查看，不发送给额外的视觉服务商；这不代表完全本地分析，仍适用当前编程助手服务商的数据政策。额外的视觉 API 仅在你主动开启时才会启用。
- **仅限合法授权访问**：如果你传入浏览器 Cookie 或 `cookies.txt`，工具只会在私有临时快照里使用，退出即删。本工具不破解 DRM，也不绕过付费墙，请自行确认对源材料拥有合法的处理与分发权限。

## 相关文档

- [操作学习与 MCP 接入](docs/fast-learning.md)
- [操作卡片、演示视频与测量记录](docs/promo/README.md)
- [Generated Skill V2 设计说明](docs/generated-skill-v2.md)
- [架构说明](docs/architecture.md)
- [开发指南](docs/development.md)
- [Provider 扩展说明](docs/providers.md)
- [安全模型](docs/security.md)

项目灵感来自 [book-to-skill](https://github.com/virgiliojr94/book-to-skill) 与 [Youtube2Webpage](https://github.com/obra/Youtube2Webpage)。
