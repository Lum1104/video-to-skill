# Bilibili 支持与验收

## 采集路径

Bilibili 的视频清单、分集、字幕、音频和视频由独立的 yutto 进程处理。引擎通过本机 WebSocket JSON-RPC 调用服务；服务只监听回环地址，使用每次运行生成的认证令牌。搜索使用 `yt-dlp` 的 `bilisearch`，候选视频随后交给相同的 Bilibili 来源适配器处理。

引擎同时读取 Bilibili 的视频详情、清单和字幕元数据接口，严格核对完整性、分集时长、字幕访问状态、原始语言及自动字幕标记，再关联 yutto 返回的实际文件。固定 HTTPS 接口使用正常访问条件，不自行实现签名。HTTP/API 错误、响应超限或分集身份不符都会停止当前采集。

安装固定的采集运行环境：

```bash
video-to-skill ensure-capability bilibili
video-to-skill doctor
```

运行环境固定到 yutto 提交 `704f245fad7bcafcc4d8284ee9691c4c0806485e`。安装会构建该提交，需要 Rust 工具链和平台 C/C++ 编译器。yutto 安装在独立 Python 环境，不会修改引擎的依赖版本。`VIDEO_TO_SKILL_YUTTO_ROOT` 可以指定安装目录；安装日志和构建临时文件保存在当前目录的 `.video-to-skill/runtime-install/`。

yutto 的服务接口目前属于实验性接口。升级必须修改固定提交，并重新通过本页的协议检查、回归检查和真实平台验收。引擎不会自动跟随上游主分支，也不会在采集失败后切换下载器。

## 使用方式

```bash
video-to-skill inspect 'https://www.bilibili.com/video/BV1vL411G7N7/' --json
video-to-skill search 'Blender 倒角工具' --source-platform bilibili --language zh
video-to-skill learn 'Blender 入门' --url 'https://www.bilibili.com/video/BV1qW411b7tz/?p=2' --language zh --json
```

BV、AV、短链接和指定分集都进入同一个来源适配器。课程处理保留完整分集清单和顺序；快速学习选择一个分集。字幕、视频和截图缓存使用真实分集身份隔离，时间戳链接保留分集参数。

合集入口使用 `https://space.bilibili.com/{mid}/lists/{id}?type=season`；视频列表将 `type` 设置为 `series`。也接受明确包含 `sid` 和 `type` 的空间列表链接，以及 `https://www.bilibili.com/list/{mid}?sid={series_id}`。引擎先核对平台报告的总数、顺序和各视频分集，再接受 yutto 返回的清单；超过 `max_course_items` 或清单不一致都会停止。短链接的最终目标必须属于这些支持范围。未指定类型的个人空间、收藏夹、番剧和付费课程入口不在本适配器的支持范围内。

字幕先通过 yutto 获取，再验证实际文件、语言和时间范围。弹幕不作为字幕。没有返回字幕只能说明当前访问条件下没有可用轨道，不能据此判定视频没有字幕。需要语音识别时显式配置：

```toml
[video_to_skill]
language = "zh"
asr_provider = "faster-whisper"
asr_model = "small"
```

将配置传给 `--config`，或者使用 `--asr-provider faster-whisper`。未指定 `--language` 或 MCP 的 `language` 时继承配置文件；显式传入 `auto` 则使用自动语言选择。语音识别需要 `video-to-skill ensure-capability asr`。匿名字幕登录要求会保留明确状态；已经显式授权的语音识别流程可以转写正常可访问的公开媒体。账号登录失败、服务错误和限流不会触发语音识别。请求的字幕语言不存在时必须报告实际可用语言。

操作卡片、Markdown 和导出 Skill 的 `provenance.json` 保留 `manual-caption`、`auto-caption`、`asr` 或 `imported-caption` 来源，不能把语音识别结果标为平台字幕。

身份验证沿用 `cookies_file` 或 `cookies_from_browser` 配置，只能在用户授权后使用。凭据只进入私有运行目录，不进入来源元数据、缓存身份、错误详情和生成的 Skill。运行退出后删除临时凭据。

## 验收门槛

每项验收必须保存命令、退出状态和实际产物路径。输出目录使用当前工作目录内已被 Git 忽略的 `.video-to-skill/` 专用子目录，例如 `.video-to-skill/bilibili-acceptance/`。状态分为通过、失败、受阻和未执行；受阻与未执行不能计为通过。

普通回归检查不会访问 Bilibili。真实服务和只读网络检查需要分别明确开启：

```bash
VIDEO_TO_SKILL_TEST_YUTTO=1 pytest tests/test_bilibili_backend.py
VIDEO_TO_SKILL_TEST_YUTTO=1 VIDEO_TO_SKILL_TEST_BILIBILI_NETWORK=1 pytest tests/test_bilibili_backend.py
```

设置 `TMPDIR`、`TEMP`、`TMP` 和 pytest `--basetemp` 到验收目录内部，以保留受控的临时文件边界。使用自定义安装目录时还需设置 `VIDEO_TO_SKILL_YUTTO_ROOT`。

### 本地协议与数据检查

- 启动真实的固定版本 yutto 服务，完成鉴权和能力检查；退出后没有残留服务或下载子进程。
- 拒绝服务协议不匹配、解析结果中的失败项、越界路径、缺失产物和超出大小限制的文件。
- 使用真实 SRT/WebVTT 解析库检查时间戳、语言和字幕来源；拒绝弹幕和损坏字幕。
- BV 与 AV 别名引用同一分集时复用原子分集缓存；不同分集的字幕、截图和学习结果不能混用。
- Markdown、操作卡片与课程引用保留分集参数和时间戳。
- 保持原有 YouTube、课程编排和字幕导入行为。更正字幕必须更新所有已保存请求映射，保留历史，并在刷新时保持导入优先级。

### 真实平台检查

1. **单视频与别名**：同一公开视频分别使用 BV、AV 和短链接解析，核对标题、时长和分集身份。
2. **指定分集**：明确传入第二个分集，只获取该分集，字幕和时间戳链接均指向该分集。
3. **多分集与合集**：核对完整清单数量、顺序、重复项和每个分集的身份。任何解析失败都不能报告完整。
4. **字幕**：分别验证人工字幕、自动字幕和指定语言；检查实际文本、来源标记及起止时间。无权限读取的轨道记为受阻。
5. **无可用字幕**：未配置语音识别时明确停止；显式配置后完成音频下载与实际转写，并标记 ASR 来源。
6. **快速学习**：中文搜索获得实际候选，选中视频后产生真实证据包；宿主原生子代理根据证据完成编写，提交通过后保存并检索同一操作。
7. **视频与截图**：下载所选分集，使用 FFmpeg 从本地视频提取时间点，检查图片文件和来源记录，不重复请求远程片段。
8. **中断与访问限制**：HTTP 412、429、登录失败或任务取消后停止新任务，取消尚未开始的任务并保留已完成证据；已经运行的课程任务完成清理后返回错误，不强行中断 Python 内部的语音识别或视觉处理线程。不输出令牌、Cookie 或带凭据的地址。

真实检查只使用用户有权处理的非音乐教程，不下载付费或受访问控制限制的内容。网络阻断、字幕登录要求和缺少宿主原生编写结果必须记录为验收限制，不使用替代文本或伪造响应补齐。

## 2026-12-26 验收记录

执行环境为 macOS arm64、Python 3.11.14，使用上述固定 yutto 提交。产物根目录为 `.video-to-skill/bilibili-implementation/`，不纳入 Git。登录字幕验收经用户明确授权，临时使用 Chrome 的 Bilibili 登录态；会话结束后已确认删除临时 Cookie 和 yutto 认证文件。其余记录中的采集使用匿名访问。没有调用视觉工具或安装用户 Skill。媒体验收显式启用 `faster-whisper`，模型为 `tiny`；这些结果只证明转写流程及证据关联有效，不证明逐字识别准确。

| 验收项目 | 状态 | 实际结果与产物 |
| --- | --- | --- |
| 本地服务与协议 | 通过 | 固定版本安装、鉴权、能力检查及真实进程清理通过。协议和网络测试共 72 项通过、1 项 Windows 测试跳过；`backend-final-live.log`。 |
| 单视频、BV/AV 和短链接 | 通过 | `BV1vL411G7N7` 的别名解析为同一 CID `427178148`；时长 670 秒。指定第二分集的短链接与 BV/AV 结果一致；`inspect.json`、`backend-final-live.log`。 |
| 多分集与合集清单 | 通过 | `BV1qW411b7tz` 完整返回 41 个有序分集；公开 Blender 合集 `95081` 完整返回 16 个有序视频并核对 CID。仅获取清单，没有下载整套课程；`collection-sample/report.json`、`backend-final-live.log`。 |
| 集合数量限制 | 通过 | 平台报告 890 项的集合在进入 yutto 解析任务前因超过 500 项限制而停止；`backend-final-live.log`。 |
| 指定第二分集 | 通过 | `BV1qW411b7tz?p=2` 只产生 CID `29068076`，实际转写 188 段，时间 0–424.78 秒，处于该分集 426 秒范围内；`acceptance-part2/report.json`。 |
| 登录态平台自动字幕 | 通过 | 使用一次授权 Chrome Cookie 会话，`BV1vL411G7N7?p=1` 获取 223 段平台字幕，时间 0.7–666.92 秒；`BV1qW411b7tz?p=2` 获取 196 段，时间 0.12–425.94 秒。均为 `ai-zh`、`auto-caption`，处于对应分集时长内。关闭 ASR 且未下载媒体，退出码为 0，耗时 10.46 秒；`acceptance-auth/report.json`、`acceptance-auth/acceptance.exit`。 |
| 平台人工字幕和指定语言选择 | 未执行 | 登录实测样本提供中文自动字幕，使用 `language=auto`；没有将这些结果计为人工字幕或显式语言选择验收通过。 |
| 明确授权的语音识别与课程恢复 | 通过 | 公开教程完成音频下载、实际转写和课程提取；同一工作区再次提取完成恢复，保留 `asr` 来源；`course.json`、`course-resume.json`。 |
| 直接链接快速学习 | 通过 | 真实转写证据由宿主原生子代理编写并提交，生成 8 个带证据引用的步骤；导出 Skill 通过校验并成功召回。结果保留识别歧义、教程年代和保存操作证据缺失等限制；`evidence.json`。 |
| 中文搜索，匿名且未配置语音识别 | 受阻 | `Blender 倒角工具` 获得真实候选后在字幕登录要求处停止，退出码为 2，没有生成成功结果；`chinese-search.log`、`chinese-search.exit`。 |
| 中文搜索，显式配置语音识别 | 通过 | 一次搜索返回真实教程 `BV1eAcuzKE99`，退出码为 0，耗时 13.61 秒，新缓存未命中。保留 15 段实际转写，时间 1.33–69.27 秒，标记 `asr`；`acceptance-search-asr/command.json`、`acceptance-search-asr/report.json`。 |
| 分集媒体与截图 | 通过 | 第二分集视频实测时长 426.016077 秒，在 207.15 秒提取 852×480 PNG；单视频重复截图复用缓存。仅检查文件和来源，不进行视觉判读；`acceptance-part2/frame-evidence.json`、`evidence.json`。 |
| 字幕导入与请求映射 | 通过 | 使用真实转写的 80 段原文及时间戳导入 WebVTT；BV/AV、重复导入和刷新保持同一任务身份、导入来源及历史记录；`acceptance-import/report.json`。 |
| 真实平台限流、登录失败和下载取消 | 未执行 | 本地错误分类、任务取消与进程清理测试通过；未主动触发平台 412/429，也未使用无效账号测试。 |
| Windows 与 series 视频列表 | 未执行 | Windows 类型检查通过；实际进程测试需要 Windows 环境。series 入口有本地契约检查，未执行真实列表验收。 |

全量本地回归在 Python 3.11 环境中通过 768 项、跳过 14 项，耗时 28.01 秒；日志为 `pytest-acceptance-final.log`。其中 5 项真实服务和网络检查另行开启并通过，9 项需要 Windows。Python 3.13.11 的未安装 ASR 扩展环境通过 758 项、跳过 24 项，耗时 27.67 秒；日志为 `pytest-base-acceptance-final.log`，增加的 10 项跳过对应可选 ASR 依赖。CLI/MCP 语言配置继承、显式 `auto` 和缓存请求身份均包含在回归检查中。Ruff、格式检查、默认及 Windows 类型检查、依赖锁文件检查均通过。

可复用的真实检查入口：

```bash
export TMPDIR="$PWD/.video-to-skill/bilibili-implementation/runtime-tmp"
export TEMP="$TMPDIR" TMP="$TMPDIR"
export VIDEO_TO_SKILL_YUTTO_ROOT="$PWD/.video-to-skill/bilibili-implementation/runtime"
VIDEO_TO_SKILL_TEST_YUTTO=1 VIDEO_TO_SKILL_TEST_BILIBILI_NETWORK=1 \
  pytest tests/test_bilibili_backend.py tests/test_managed_process.py \
  --basetemp="$PWD/.video-to-skill/bilibili-implementation/pytest-live-recheck"

video-to-skill learn '为B站视频添加进度条分段' \
  --url 'https://www.bilibili.com/video/BV1vL411G7N7/?p=1' --language zh \
  --config .video-to-skill/bilibili-implementation/acceptance.toml \
  --cache .video-to-skill/bilibili-implementation/acceptance-fast --json
```

`learn` 的 `actions-required` 不是编写验收通过；必须由宿主执行返回的原生子代理任务并提交通过，才能计为就绪。验收产物中的 `verify_evidence.py`、`acceptance-part2/verify_part2.py` 和 `acceptance-import/verify_import.py` 分别记录截图及导出、指定分集、字幕导入检查。

登录字幕的实际检查命令为 `python .video-to-skill/bilibili-implementation/acceptance-auth/verify_captions.py`，仅在获得本次用户授权后执行。该脚本使用生产代码的 `browser_cookie_session`、`BilibiliSourceAdapter.inspect` 和 `materialize`，关闭语音识别，核对真实 SRT、分集身份、字幕来源和时间范围，并检查退出后的凭据清理。命令输出与退出码保存在 `acceptance-auth/acceptance.log` 和 `acceptance-auth/acceptance.exit`，报告不包含 Cookie、账号标识或字幕签名地址。

## 上游接口依据

- [固定提交的服务协议](https://github.com/yutto-dev/yutto/blob/704f245fad7bcafcc4d8284ee9691c4c0806485e/docs/guide/server.md)
- [固定提交的资源选项](https://github.com/yutto-dev/yutto/blob/704f245fad7bcafcc4d8284ee9691c4c0806485e/docs/guide/cli/resource.md)
- [支持的链接](https://github.com/yutto-dev/yutto/blob/704f245fad7bcafcc4d8284ee9691c4c0806485e/docs/guide/supported-links.md)
