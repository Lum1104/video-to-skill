(() => {
  const zh = {
    "skip": "跳到正文",
    "nav.ways": "两种用法",
    "nav.what": "产出内容",
    "nav.how": "工作原理",
    "nav.privacy": "隐私",
    "nav.docs": "文档",
    "hero.title": "把看过的视频，<br>变成 AI 助手<u>用得上</u>的<u>技能</u>。",
    "hero.lead": "课程、合集和教程里有值得留下来的方法。video-to-skill 把它们整理成 Claude Code 和 Codex 可以直接调用的 Agent Skills，每一步都能追溯到视频里的时间点。",
    "hero.install": "安装",
    "hero.example": "看一个示例 Skill",
    "feature.eyebrow": "开源 · MIT",
    "feature.title": "一条命令安装，一个链接开始。",
    "feature.body": "把它装成一个 Skill，新开一个会话，然后给它一个视频。Python 运行环境由 Skill 自己隔离维护，不用建虚拟环境，也不用敲 pip。",
    "feature.step1": "安装",
    "feature.step2": "在 Claude Code 中运行",
    "feature.note": "需要 Python 3.11–3.13 和 FFmpeg。在 Codex 中请使用 <code>$video-to-skill</code>。",
    "copy": "复制",
    "copied": "已复制",
    "trace.s1": "在左侧快捷工具栏中选择倒角工具",
    "trace.s2": "按下 <kbd>Control</kbd> <kbd>B</kbd>",
    "trace.s3": "修改宽度类型",
    "trace.saved": "已保存为 Skill",
    "ways.title": "两种用法",
    "ways.sub": "可以从手头已有的课程开始，也可以从眼前卡住的问题开始。",
    "ways.a.eyebrow": "课程 → Skill",
    "ways.a.title": "把整门课留在手边",
    "ways.a.body": "支持 YouTube 视频和播放列表、B 站视频和合集、其他 yt-dlp 支持的链接，以及本地视频或音频文件。长视频和多主题课程会拆成几个聚焦的 Skill 并行构建，中途中断后可以从保存的工作区继续。",
    "use.learn": "学习",
    "use.practice": "练习",
    "use.practice.cmd": "给我出一道练习题，然后批改我的答案。",
    "use.apply": "应用",
    "use.apply.cmd": "用这门课的方法审查当前仓库。",
    "use.ref": "查阅",
    "use.ref.cmd": "遇到这种故障，课程里是怎么建议的？",
    "ways.b.eyebrow": "问题 → 操作",
    "ways.b.title": "用到的时候，学会一个操作",
    "ways.b.body": "告诉助手你用的是什么软件、想完成什么操作。它会在 YouTube 上查找带公开字幕的教程，把相关步骤存成一张操作卡，附上时间戳链接、快捷键和最多三张视频画面。以后遇到同样的任务可以直接调用。",
    "ways.b.link": "操作学习与 MCP 配置",
    "ways.b.alt": "一张操作卡：第 2 步，00:44，按下 Control B，附原视频画面和字幕片段",
    "what.title": "产出内容",
    "what.sub": "一个可移植的 Skill 目录，由 AI 助手按需加载。只生成原始内容确实需要的文件。",
    "what.r1": "精炼的教学与交互指南，按你指定的语言生成。",
    "what.r2": "课程正文，拆成多个文件，任务用到时才读取。",
    "what.r3": "少量经过校验的截图，只在画面信息确实关键时保留。",
    "what.r4": "带时间戳的出处索引。哪个视频缺失或处理失败，也会明确记录。",
    "how.title": "工作原理",
    "how.sub": "从一个链接到一个装好的 Skill，中间有五个阶段，每个阶段都留有可以检查的记录。",
    "how.link": "阅读架构文档",
    "how.s1.t": "获取",
    "how.s1.b": "解析播放列表和本地文件，收集元数据、字幕、音频和分析用视频。单个条目失败会记入 <code>sources.md</code>，其余条目照常处理。",
    "how.s2.t": "分析",
    "how.s2.b": "对齐字幕、章节、场景切换和 OCR 结果。助手用自带的视觉能力查看画面缩略总览，只在需要的地方抽取更密集的帧。",
    "how.s3.t": "拆分",
    "how.s3.b": "主题集中的视频保持为一个 Skill。长视频和多主题课程拆成几个聚焦的 Skill，共用一份 <code>pack-manifest.json</code>。",
    "how.s4.t": "编写",
    "how.s4.b": "为每个 Skill 规划课程结构，依据证据撰写 Markdown 文件，只挑选有教学价值的画面。",
    "how.s5.t": "评审与安装",
    "how.s5.b": "每个 Skill 由一个独立的评审者检查，最多修复两轮。安装前校验结构与安全性，不会悄悄覆盖已有的同名 Skill。",
    "m.title": "在真实教程上实测",
    "m.sub": "一次完整记录的运行，测量数据一并公开。",
    "m.a.label": "首次提取",
    "m.a.body": "从空缓存开始，包含搜索、候选视频筛选、字幕下载和片段提取。",
    "m.b.label": "本地再次读取",
    "m.b.body": "对已保存的操作连续读取 50 次的中位数。算上命令启动时间为 1.14 秒。",
    "m.note": "测试视频为 Blender 官方的《Bevel Tool — Blender 2.80 Fundamentals》。以上耗时不含子代理的撰写步骤，画面截取另需 17.7 秒。单次成功运行不代表对延迟的保证。<a href=\"https://github.com/Lum1104/video-to-skill/blob/main/docs/promo/measurement.json\">测量记录</a>",
    "p.title": "隐私与访问",
    "p.a.t": "工作区留在本地",
    "p.a.b": "原始媒体、字幕、画面、Cookie 和工作区数据库都不会进入生成的 Skill。",
    "p.b.t": "优先使用原生视觉",
    "p.b.b": "画面默认只交给你正在使用的 AI 助手。云端视觉服务需要你主动开启。",
    "p.c.t": "只访问你有权访问的内容",
    "p.c.b": "不绕过 DRM 和付费墙。可选的 Cookie 以私有快照方式使用，退出时删除。处理和分发原始内容的授权由你自己负责。",
    "p.link": "阅读安全模型",
    "f.mission": "看过一遍的内容，应该一直用得上。video-to-skill 是开源项目，生成的每个 Skill 都带着出处。",
    "f.docs": "文档",
    "f.d1": "操作学习与 MCP",
    "f.d2": "生成 Skill 的设计",
    "f.d3": "架构",
    "f.d4": "服务提供方",
    "f.d5": "安全模型",
    "f.project": "项目",
    "f.p1": "示例 Skill",
    "f.p2": "参与贡献",
    "f.p3": "开发指南",
    "f.p4": "MIT 许可证",
    "f.credit": "灵感来自 <a href=\"https://github.com/virgiliojr94/book-to-skill\">book-to-skill</a> 和 <a href=\"https://github.com/obra/Youtube2Webpage\">Youtube2Webpage</a>。",
    "title": "video-to-skill — 把视频变成 Agent Skills",
  };

  const en = { copied: "Copied", title: document.title };
  const nodes = document.querySelectorAll("[data-i18n]");
  const alts = document.querySelectorAll("[data-i18n-alt]");
  nodes.forEach((n) => { en[n.dataset.i18n] = n.innerHTML; });
  alts.forEach((n) => { en[n.dataset.i18nAlt] = n.alt; });

  const toggle = document.getElementById("lang-toggle");
  let lang = "en";

  const apply = (next) => {
    lang = next;
    const dict = lang === "zh" ? zh : en;
    nodes.forEach((n) => { n.innerHTML = dict[n.dataset.i18n] ?? en[n.dataset.i18n]; });
    alts.forEach((n) => { n.alt = dict[n.dataset.i18nAlt] ?? en[n.dataset.i18nAlt]; });
    document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
    document.title = dict.title;
    toggle.textContent = lang === "zh" ? "English" : "中文";
  };

  const param = new URLSearchParams(location.search).get("lang");
  let saved = null;
  try { saved = localStorage.getItem("lang"); } catch {}
  const initial = ["en", "zh"].includes(param)
    ? param
    : saved || ((navigator.language || "").toLowerCase().startsWith("zh") ? "zh" : "en");
  if (initial === "zh") apply("zh");

  toggle.addEventListener("click", () => {
    apply(lang === "zh" ? "en" : "zh");
    try { localStorage.setItem("lang", lang); } catch {}
  });

  document.querySelectorAll("[data-copy]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const dict = lang === "zh" ? zh : en;
      try {
        await navigator.clipboard.writeText(document.getElementById(btn.dataset.copy).textContent);
        btn.textContent = dict.copied;
        setTimeout(() => { btn.textContent = (lang === "zh" ? zh : en).copy; }, 1600);
      } catch {}
    });
  });

  const nav = document.querySelector(".nav");
  const onScroll = () => nav.classList.toggle("scrolled", window.scrollY > 8);
  window.addEventListener("scroll", onScroll, { passive: true });
  onScroll();

  if ("IntersectionObserver" in window) {
    document.documentElement.classList.add("js");
    const io = new IntersectionObserver((entries) => {
      entries.forEach((e) => {
        if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); }
      });
    }, { threshold: 0.05 });
    document.querySelectorAll(".reveal").forEach((el) => io.observe(el));
  }
})();
