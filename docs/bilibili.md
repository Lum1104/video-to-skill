# Bilibili 使用指南

## 安装与使用

准备 Python 3.11–3.13，并将 `ffmpeg` 和 `ffprobe` 加入 `PATH`。Bilibili 支持随主程序一起安装。

```bash
pip install video-to-skill
video-to-skill doctor
video-to-skill inspect 'https://www.bilibili.com/video/BV1vL411G7N7/' --json
video-to-skill search 'Blender 倒角工具' --source-platform bilibili --language zh
video-to-skill learn 'Blender 入门' --url 'https://www.bilibili.com/video/BV1qW411b7tz?p=2' --language zh --json
```

引擎在同一个 Python 环境中使用 `httpx` 解析链接、读取清单和下载字幕，使用与 YouTube 共用的 `yt-dlp` 搜索教程和下载媒体。FFmpeg 负责合并音视频流，并从本地视频提取指定时间的画面。

## 选择视频与分集

- 单个视频支持 BV 编号、`av` 加数字、视频链接和 `b23.tv` 短链接。引擎最多处理三次短链接跳转，并保留 `?p=N`。如果跳转前后的分集选择冲突，解析会停止。
- 课程处理默认保留全部分集和平台顺序。快速学习默认选择第一分集。两种流程都可以使用 `?p=2` 指定第二分集。
- 合集使用 `https://space.bilibili.com/{mid}/lists/{id}?type=season`，视频列表使用 `type=series`。也可以使用同时包含 `sid` 和 `type` 的空间列表链接，或者 `https://www.bilibili.com/list/{mid}?sid={series_id}`。适配器支持明确指定的合集和列表，不支持个人空间首页、收藏夹、番剧和付费课程入口。

引擎通过 `/x/polymer/web-space/seasons_archives_list` 或 `/x/series/archives` 分页读取清单，检查总数、页码、顺序和重复项。随后通过 `/x/web-interface/view` 读取每个视频的 BV 编号、作者、发布时间、分集编号、CID 和时长。清单不完整、视频身份不符、清单总数或展开后的分集数量超过 `max_course_items` 时，采集会停止。

同一分集的 BV、AV 和短链接共用 CID 缓存。课程使用 `bilibili-cid{cid}`，快速学习使用 `["bilibili", cid]`。各个分集单独保存字幕、音频、视频和截图。来源链接保留分集和时间参数，例如 `?p=2&t=207`。

## 字幕、登录与语音识别

引擎通过 `/x/player/wbi/v2` 查询分集字幕，只下载符合语言要求的语音字幕。字幕地址必须使用 HTTPS，域名限于 `bilibili.com`、`hdslb.com` 及其子域名。字幕下载禁止自动跳转，每份 JSON 最多 2 MiB。引擎检查字幕文本和起止时间，再使用 `srt` 写入本地 SRT 文件。弹幕不能作为语音字幕。

使用 `--language zh-CN` 或 `--language zh-Hans` 可以选择 `ai-zh` 和 `zh` 轨道。明确标注地区的 `zh-TW` 轨道无法匹配 `zh-CN` 请求。如果现有字幕均不符合请求，引擎会列出可用语言。省略语言参数时，命令行和 MCP 沿用配置文件中的语言。显式传入 `auto` 可以启用自动选择。

- `login_required` 表示平台要求登录后查看字幕。匿名请求无法据此判断视频是否具有字幕。
- `unavailable` 表示当前访问条件下没有可用字幕。
- `authentication_failed` 表示授权凭据无效或已经过期。登录失败、接口错误和 HTTP 412/429 都会停止采集，禁止自动转写或重试。

获得用户授权后，使用 `cookies_file` 或 `cookies_from_browser` 配置登录。每次调用最多解密一次浏览器 Cookie。快速学习直接命中已有结果时无需读取 Cookie。引擎从授权快照中提取有效的 `.bilibili.com` 域名下的 `SESSDATA` 和可选的 `bili_jct`，写入私有临时目录中的 Netscape 文件。`httpx` 仅加载 `SESSDATA`，`yt-dlp` 使用临时文件下载媒体。退出时引擎清空并删除临时文件。

匿名访问遇到登录要求，或者字幕缺失、质量不足时，只有明确启用语音识别才能转写可访问的媒体。使用本地 Whisper 时，运行 `video-to-skill ensure-capability asr`，然后通过 `--asr-provider faster-whisper` 或配置文件启用转写。

```toml
[video_to_skill]
language = "zh"
asr_provider = "faster-whisper"
asr_model = "small"
```

引擎在下载音频前检查转写程序和语言。命令行使用 `--config` 指定配置文件。MCP 仅在启动服务器时接受 `--config`。操作卡片、Markdown 和导出的 `provenance.json` 保留 `manual-caption`、`auto-caption`、`asr` 或 `imported-caption` 来源。刷新时优先采用用户导入的字幕。

## 搜索与下载

`bilisearch8` 最多返回八个候选视频。引擎使用 `jieba` 处理中文关键词，核对视频标题和分集标题，并检查排名靠前的候选视频是否具有带时间戳的操作证据。只有需要处理媒体时，才会调用 `yt-dlp --no-playlist` 下载规范链接指定的分集。引擎检查下载目录中的文件数量、类型和大小，失败时清理本次下载目录。

课程采集遇到访问限制或接口错误时会停止排队任务，保留已完成分集的证据并同步清单。解决访问问题后，使用 `video-to-skill run --workspace WORKSPACE` 恢复原工作区。

## 验收门槛

本地测试覆盖链接校验、分页、分集身份、凭据隔离、字幕转换、下载参数、文件检查、缓存、来源记录和课程恢复。公开接口检查需要显式启用，使用匿名访问。

```bash
mkdir -p .video-to-skill/bilibili-check/temp
export TMPDIR="$PWD/.video-to-skill/bilibili-check/temp"
export TEMP="$TMPDIR" TMP="$TMPDIR"
pytest -q tests/test_bilibili_*.py --basetemp=.video-to-skill/bilibili-check/local
VIDEO_TO_SKILL_TEST_BILIBILI_NETWORK=1 pytest -q -x tests/test_bilibili_backend.py \
  -k real_bilibili --basetemp=.video-to-skill/bilibili-check/public
```

公开接口检查核对单视频 `BV1vL411G7N7` 的别名和字幕访问状态、多分集视频 `BV1qW411b7tz` 的完整顺序和第二分集 CID、合集 `95081` 的视频顺序及超限合集的处理。

实际媒体和登录验收仅使用用户有权处理的非音乐教程，使用登录状态前必须取得授权。分别核对人工字幕、自动字幕、语音识别、导入字幕、所选分集的媒体时长与本地截图时间。快速学习需要验证宿主完成原生编写任务、提交通过、保存和召回。记录各项命令、退出状态、产物路径和访问限制，区分通过、失败、受阻和未执行。
