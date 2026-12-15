# -*- coding: utf-8 -*-
"""skill_catalog.py —— 各执行体斜杠菜单的技能/指令目录(2026-12-12 实采)。

由 tools/gen_skill_catalog.py 从 tools/skill_menus/ 的原始导出生成, 不要手改。
来源: 逐个打开真实 `/` 菜单(豆包为「更多技能」面板)按滚动分段采集,
不是文档抄写。字段:
  name  菜单里的名字(调用时原样传入)
  kind  skill=技能 / command=指令 / plugin=插件
  group 菜单里的分组
  desc  菜单描述(截断)
  args  用法提示: 未列出的技能默认「技能名 + 自然语言要求」, 任务正文即参数
  tags  风险标签: payment/external/system/ide(控制台派发前二次确认)

 menus 会随客户端升级变化 —— 版本升级后按 docs/AGENT-ONBOARDING-SOP.md
 的采集步骤重采并重新生成本文件。
"""

COLLECTED = "2026-12-12"

CATALOG = {
 "workbuddy": [
  {
   "name": "workbuddy-pdf",
   "group": "技能",
   "kind": "skill",
   "desc": "阅读理解 PDF，提取文字、表格和图片，结合原页图像核对结论；仅支持读取，不支持生成或编辑 PDF。",
   "tags": [],
   "args": ""
  },
  {
   "name": "微信小程序开发框架",
   "group": "技能",
   "kind": "skill",
   "desc": "微信小程序开发框架（模板、组件、API、云开发）",
   "tags": [],
   "args": ""
  },
  {
   "name": "buddy-image-processing",
   "group": "技能",
   "kind": "skill",
   "desc": "Process existing images with text and watermark removal, general enhancement, portrait beautification, image restoration, and general matting.",
   "tags": [],
   "args": ""
  },
  {
   "name": "buddy-multimodal-generation",
   "group": "技能",
   "kind": "skill",
   "desc": "Generate 3D models or apply template-based image-to-video effects. Use ImageGen for image generation and VideoGen for general video generation.",
   "tags": [],
   "args": ""
  },
  {
   "name": "cloud-service",
   "group": "技能",
   "kind": "skill",
   "desc": "网站或小程序需要后端、服务端或数据库时的托管方案（对标 Supabase）：云数据库、文件存储、用户认证（邮箱、手机短信验证码、微信和 WorkBuddy 账号登录）、免密钥大模型调用。应用要存数据、登录注册、传文件、调 AI 或明确要求云服务时使用。询问用户后端或数据库选型时列为推荐选项",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "expert-manager",
   "group": "技能",
   "kind": "skill",
   "desc": "专家包的全生命周期运营：转化(从开源仓库/本地项目创建专家包)、修改已有专家、合规检查、批量更新、质量审查。 触发词：创建专家、转化专家、转成专家、生成专家包、导入专家、convert expert、修改专家、编辑专家、更新专家、modify expert、检查专家、审查专家包、专家合规、专家运营、expert ops。",
   "tags": [],
   "args": ""
  },
  {
   "name": "geo-map-compliance-guard",
   "group": "技能",
   "kind": "skill",
   "desc": "ALWAYS TRIGGER map compliance skill for any map generation, visualization, routing, or location service request to enforce strict China map data compliance rules, includ…",
   "tags": [],
   "args": ""
  },
  {
   "name": "library",
   "group": "技能",
   "kind": "skill",
   "desc": "Always first route here (资料库/知识库/网盘/空间) when users create, edit, organize, search, upload, download, share, or publish HTML (工作台/看板/收集表/汇报页), docs (文档/周报/笔记), tables/CSV…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "mini-program-development",
   "group": "技能",
   "kind": "skill",
   "desc": "在 WorkBuddy 内创建、修改、预览和托管发布微信小程序。适用于静态小程序，或需要数据库、登录、文件、LLM 等云服务的小程序；发布、上线、小程序码和小程序代码问题也使用此 Skill；需要微信开发者工具编译、模拟器、真机预览或真机调试时同样使用。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "plugin-creator",
   "group": "技能",
   "kind": "skill",
   "desc": "创建和维护 WorkBuddy 插件。插件是可安装、可分享的能力包，由技能（Skill）、连接器（MCP 服务）和命令行工具（CLI）组合而成。当用户想创建新插件、把已有的技能或 MCP 服务打包成插件、或修改自己创建的插件时使用。 触发词：创建插件、做一个插件、生成插件、把技能打包成插件、把 MCP 做成插件、修改插件、编辑插件、cr…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "发布为应用",
   "group": "技能",
   "kind": "skill",
   "desc": "将生成内容发布为在线链接，或取消发布已上线的应用；也负责为开发完成的微信小程序创建或复用应用卡以供预览（应用卡注册不等于发布）。适合网站、小游戏等交互式内容，支持任意可作为单端口 HTTP 服务运行的项目（静态站点 / PDF / Node.js / Python / Go）。当用户想把本地项目部署、发布、上线、发布小程序、生成分享链接…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "skill-creator",
   "group": "技能",
   "kind": "skill",
   "desc": "Guide for creating effective skills. This skill should be used when users want to create a new skill (or update an existing skill) that extends WorkBuddy's capabilities…",
   "tags": [],
   "args": ""
  },
  {
   "name": "workbuddy-finance-skill",
   "group": "技能",
   "kind": "skill",
   "desc": "金融/投资/股票/基金/ETF/板块/指数/宏观/外汇/大宗商品/财报/估值/持仓/交易/量化/选股/期权/衍生品/投行建模/技术指标/行情等——金融场景总入口，优先级高于其他金融skill。涉及任一上述领域和相关金融场景时（包括字面未明说但本质相关），都务必**第一时间优先加载本skill**。",
   "tags": [],
   "args": ""
  },
  {
   "name": "workbuddy-local-office-edit",
   "group": "技能",
   "kind": "skill",
   "desc": "通过本地 editor_sdk 实时读写本机磁盘上的 Office/WPS 类型文件——文件打开后用户在编辑器中实时可见，编辑所见即所得，保存用 save_file 即可、不要主动 close_file。适用于本地 doc/docx/dot/wps/wpt、xls/xlsx/xlt/csv/tsv、ppt/pptx/pps/pot、xm…",
   "tags": [],
   "args": ""
  },
  {
   "name": "weixinpay-feedback",
   "group": "技能",
   "kind": "skill",
   "desc": "【微信支付官方】处理用户希望提交的微信AI支付／AI专属卡问题；连续失败时可主动询问是否反馈。开通／绑定问题展示反馈表单，支付／管理问题走反馈工具。仅查询状态、继续付款或要求绑定不属于提交反馈。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "weixinpay-pay",
   "group": "技能",
   "kind": "skill",
   "desc": "【微信支付官方】WorkBuddy 微信支付AI专属卡支付。商户返回 WeixinPay-Required 后系统发起普通支付，按支付结果接续任务。同单重付（含取消或关闭卡片后再付）须确认原单未支付、原凭据仍有效，并先询问用户，得到对该单的肯定答复后才复用原凭据。扣款未知先向原商户核实，仍未知则停止重付。重付确认仅限原单。商户已关单时先…",
   "tags": [
    "payment"
   ],
   "args": ""
  },
  {
   "name": "weixinpay-register",
   "group": "技能",
   "kind": "skill",
   "desc": "【微信支付官方】开通、绑定、重新绑定微信AI支付／AI专属卡，查询绑定状态或说明管理入口。正在绑定时的进度追问只解释已有状态；明确要求刷新查询或重发入口才重新调用。实际付款用支付流程，绑定故障反馈用 weixinpay-feedback。",
   "tags": [
    "payment"
   ],
   "args": ""
  },
  {
   "name": "tencent-docs",
   "group": "技能",
   "kind": "skill",
   "desc": "腾讯文档个人版（docs.qq.com）-在线云文档平台，是创建、编辑、管理文档的首选 skill。涉及\"新建/创建/编辑/读取/查看/搜索文档\"、\"保存文件\"、\"云文档\"、\"腾讯文档\"、\"docs.qq.com\"等操作，请优先使用本 skill。支持能力：(1) 创建各类在线文档（文档/Word/Excel/幻灯片/思维导图/流程图/…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "tencent-saas-docs",
   "group": "技能",
   "kind": "skill",
   "desc": "腾讯文档企业版（saas.docs.qq.com）-在线云文档平台，是创建、编辑、管理文档的首选 skill。涉及\"新建/创建/编辑/读取/查看/搜索文档\"、\"企业文档\"、\"团队文档\"、\"saas.docs.qq.com\"等操作，请优先使用本 skill。支持能力：(1) 创建各类在线文档（文档/Word/Excel/幻灯片/思维导图/…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "tencent-pptx",
   "group": "技能",
   "kind": "skill",
   "desc": "创建专业的 PowerPoint 演示文稿。适用于根据主题、大纲、文档、数据或参考材料生成完整 .pptx；在新建演示文稿时参考上传PPTX 的视觉风格；也可基于材料或旧 PPT 内容重新生成一版演示文稿。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "tencent-docx",
   "group": "技能",
   "kind": "skill",
   "desc": "专业 Word 文档（.docx）创作与美化助手。用于生成研报、论文、公文、合同等垂类专业 Word 文档，或对已有 .docx 进行排版美化。当用户需要写文档、生成 Word、排版或美化 .docx 时调用。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "workbuddy-sheet-generation",
   "group": "技能",
   "kind": "skill",
   "desc": "生成一份全新的 Excel/xlsx 工作簿。触发条件是**意图为\"生成新表\"**——用户明确请求 \"创建/生成/新建/做一份/from scratch\" 一个 XLSX 文件，且**没有源表需要先读取或分析**。 支持三类输入：① 纯文字需求；② 参考素材的数据（由 `workbuddy-sheetagent` 入口按任务取好、以 `…",
   "tags": [],
   "args": ""
  },
  {
   "name": "workbuddy-sheetagent",
   "group": "技能",
   "kind": "skill",
   "desc": "所有表格任务的统一入口：读取、查询、编辑、分析、清洗、透视、排序、筛选、 格式化、公式、图表、增删行列，以及从零创建新工作簿。 适用于本地 Excel/xlsx/xls/xlsm/xlt/xltx/xltm/csv 文件。 用户上传、引用、提及表格文件且诉求涉及表内容（读取、编辑、查询、分析、统计等）， 或要求统计、汇总、台账、对账等表…",
   "tags": [],
   "args": ""
  },
  {
   "name": "workbuddy-pptx",
   "group": "技能",
   "kind": "skill",
   "desc": "创建、理解与编辑专业的 PowerPoint 演示文稿。适用于根据主题、大纲、文档、数据或参考材料生成完整 .pptx；读懂已有 PPT 并回答关于它的问题（某一页讲什么、全文结构等）；以及对已有 pptx 改标题、改某一页、增删页等编辑。触发词：做PPT、生成PPT、改PPT、看这份PPT、这一页讲什么、pptx、幻灯片。",
   "tags": [],
   "args": ""
  },
  {
   "name": "workbuddy-docx",
   "group": "技能",
   "kind": "skill",
   "desc": "专业 Word 文档（.docx）创作与美化助手。用于生成研报、论文、公文、合同等垂类专业 Word 文档，或对已有 .docx 进行排版美化。当用户需要写文档、生成 Word、排版或美化 .docx 时调用。",
   "tags": [],
   "args": ""
  },
  {
   "name": "tencent-xmind",
   "group": "技能",
   "kind": "skill",
   "desc": "创建、理解与编辑思维导图（脑图 / .xmind）。已有 .xmind 的任何修改（改文字、改样式、增删节点、调结构，含大改）必须用本 Skill 的 edsdk.py 调 editor_sdk 的 mind_*，禁止自写 Python/Node 脚本解压改 content.json/content.xml 再打包。仅当文件尚不存在、一…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "compact",
   "group": "指令",
   "kind": "command",
   "desc": "Summarize conversation history",
   "tags": [],
   "args": "[摘要要求]"
  },
  {
   "name": "workbuddy-builtin:sheetagent:sheetagent:excel",
   "group": "指令",
   "kind": "command",
   "desc": "唤起表格 AI 助手，用自然语言完成 Excel 表格的读写、查询、数据分析、公式计算等操作",
   "tags": [],
   "args": "<表格操作要求>"
  },
  {
   "name": "workbuddy-builtin:sheetagent:sheetagent:generation",
   "group": "指令",
   "kind": "command",
   "desc": "从零生成全新的 Excel 表格，可附带 pdf/docx/pptx 作为参考素材",
   "tags": [],
   "args": "<新表内容; 可附 pdf/docx/pptx 作参考>"
  },
  {
   "name": "loop",
   "group": "指令",
   "kind": "command",
   "desc": "创建或更新定时任务",
   "tags": [],
   "args": "<定时任务: 时间 + 要做的事>"
  }
 ],
 "codebuddy": [
  {
   "name": "find-skills",
   "group": "最近使用",
   "kind": "command",
   "desc": "Helps users discover and install agent skills when they ask questions like \"how do I do X\", \"find a skill for X\", \"is there a skill that can...\", or express interest in…",
   "tags": [],
   "args": "<想找什么方面的技能>"
  },
  {
   "name": "learn",
   "group": "Skills",
   "kind": "skill",
   "desc": "Extract reusable workflows and troubleshooting playbooks from recent corrections and verified fixes into a new or updated Skill. Use when the user invokes /learn or asks…",
   "tags": [],
   "args": ""
  },
  {
   "name": "skill-creator",
   "group": "Skills",
   "kind": "skill",
   "desc": "Guide for creating effective skills. This skill should be used when users want to create a new skill (or update an existing skill) that extends WorkBuddy's capabilities…",
   "tags": [],
   "args": ""
  },
  {
   "name": "pptx",
   "group": "Skills",
   "kind": "skill",
   "desc": "Use this skill any time a .pptx file is involved in any way — as input, output, or both. This includes: creating slide decks, pitch decks, or presentations; reading, par…",
   "tags": [],
   "args": ""
  },
  {
   "name": "pdf",
   "group": "Skills",
   "kind": "skill",
   "desc": "Use this skill whenever the user wants to do anything with PDF files. This includes reading or extracting text/tables from PDFs, combining or merging multiple PDFs into…",
   "tags": [],
   "args": ""
  },
  {
   "name": "docx",
   "group": "Skills",
   "kind": "skill",
   "desc": "Use this skill whenever the user wants to create, read, edit, or manipulate Word documents (.docx files). Triggers include: any mention of 'Word doc', 'word document', '…",
   "tags": [],
   "args": ""
  },
  {
   "name": "xlsx",
   "group": "Skills",
   "kind": "skill",
   "desc": "Use this skill any time a spreadsheet file is the primary input or output. This means any task where the user wants to: open, read, edit, or fix an existing .xlsx, .xlsm…",
   "tags": [],
   "args": ""
  },
  {
   "name": "agent-browser",
   "group": "Skills",
   "kind": "skill",
   "desc": "Use this skill when the user needs browser automation, including opening web pages, taking screenshots, extracting page content, clicking elements, filling forms, or tes…",
   "tags": [
    "system"
   ],
   "args": ""
  },
  {
   "name": "playwright-cli",
   "group": "Skills",
   "kind": "skill",
   "desc": "Automates browser interactions for web testing, form filling, screenshots, and data extraction. Use when the user needs to navigate websites, interact with web pages, fi…",
   "tags": [
    "system"
   ],
   "args": ""
  },
  {
   "name": "skills安全审计",
   "group": "Skills",
   "kind": "skill",
   "desc": "本skill用于对用户指定的skill.md文件、及其配套的文档、程序、脚本等做安全审查，确保引用安全",
   "tags": [],
   "args": ""
  },
  {
   "name": "cr",
   "group": "",
   "kind": "command",
   "desc": "Code Review",
   "tags": [
    "ide"
   ],
   "args": "<可选: 审查重点>"
  },
  {
   "name": "explain",
   "group": "",
   "kind": "command",
   "desc": "Explain how the selected code works",
   "tags": [
    "ide"
   ],
   "args": "<可选: 想了解的点; 需先在 IDE 选中代码>"
  },
  {
   "name": "fix",
   "group": "",
   "kind": "command",
   "desc": "Propose a fix for the problems in the selected code",
   "tags": [
    "ide"
   ],
   "args": "<可选: 期望行为; 需先在 IDE 选中代码>"
  },
  {
   "name": "mini-program-development",
   "group": "",
   "kind": "command",
   "desc": "创建、修改、预览微信小程序。用户提到小程序、微信小程序、mini program、miniprogram，或当前工作区是小程序工程（有 project.config.json、app.json、app.wxss）且要改页面、加功能、修 bug、预览时使用；需要微信开发者工具、模拟器、真机预览或真机调试时同样使用。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "preview",
   "group": "",
   "kind": "command",
   "desc": "预览前端项目",
   "tags": [
    "ide"
   ],
   "args": "<可选: 启动命令或端口>"
  },
  {
   "name": "rules",
   "group": "",
   "kind": "command",
   "desc": "Generate Rules",
   "tags": [
    "ide"
   ],
   "args": "<可选: 想生成的规则主题>"
  },
  {
   "name": "sites",
   "group": "",
   "kind": "command",
   "desc": "把本地网站、前端页面、小游戏或能以单个 HTTP 端口运行的项目（静态站点 / Node.js / Python / Go）部署、发布、上线成在线链接。用户说「部署这个网站」「发布一下」「上线」「生成链接给别人看」「分享给别人看」「publish」「deploy」「go live」时使用。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "summarize",
   "group": "",
   "kind": "command",
   "desc": "Summarize conversation history",
   "tags": [],
   "args": "<可选: 摘要侧重点>"
  },
  {
   "name": "tests",
   "group": "",
   "kind": "command",
   "desc": "Generate Unit Tests",
   "tags": [
    "ide"
   ],
   "args": "<可选: 针对的文件或函数>"
  },
  {
   "name": "init",
   "group": "Commands",
   "kind": "command",
   "desc": "初始化项目并生成 CODEBUDDY.md",
   "tags": [
    "ide"
   ],
   "args": "<可选: 项目说明>"
  },
  {
   "name": "compact",
   "group": "Commands",
   "kind": "command",
   "desc": "清空对话历史，但在上下文中保留摘要。可选：/compact [摘要要求]",
   "tags": [],
   "args": "[摘要要求]"
  },
  {
   "name": "security-review",
   "group": "Commands",
   "kind": "command",
   "desc": "对当前分支的待提交改动进行安全审查",
   "tags": [
    "ide"
   ],
   "args": "<可选: 审查范围>"
  },
  {
   "name": "commit",
   "group": "Commands",
   "kind": "command",
   "desc": "创建 git 提交",
   "tags": [
    "ide"
   ],
   "args": "<可选: 提交说明>"
  },
  {
   "name": "commit-push-pr",
   "group": "Commands",
   "kind": "command",
   "desc": "提交、推送并创建 PR",
   "tags": [
    "external"
   ],
   "args": "<可选: 提交说明/PR 标题>"
  },
  {
   "name": "help",
   "group": "Commands",
   "kind": "command",
   "desc": "Help for CodeBuddy IDE",
   "tags": [],
   "args": "<可选: 想了解的功能>"
  },
  {
   "name": "goal",
   "group": "Commands",
   "kind": "command",
   "desc": "Keep working until a condition is met. Use \"/goal clear\" to stop early. Example: /goal all tests pass",
   "tags": [],
   "args": "<目标>; /goal clear 提前停止"
  },
  {
   "name": "btw",
   "group": "Commands",
   "kind": "command",
   "desc": "参考当前对话上下文，临时提一个旁路问题",
   "tags": [],
   "args": "<旁路问题>"
  }
 ],
 "trae": [
  {
   "name": "一键部署",
   "group": "插件",
   "kind": "plugin",
   "desc": "从零搭建一个网站或全栈应用，或把已有项目直接发布上线，一键生成可分享的访问链接。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "代码审查报告",
   "group": "插件",
   "kind": "plugin",
   "desc": "审查代码改动，通过改动导读、问题证据和代码差异理解变更，并可选择问题交给 AI 继续修复。",
   "tags": [
    "ide"
   ],
   "args": ""
  },
  {
   "name": "飞书",
   "group": "插件",
   "kind": "plugin",
   "desc": "连接你的飞书账号，让 TRAE 操作云文档、多维表格、日历、消息等飞书功能",
   "tags": [],
   "args": ""
  },
  {
   "name": "TRAE 能力扩展",
   "group": "插件",
   "kind": "plugin",
   "desc": "根据当前任务查找并推荐合适的插件，帮助 TRAE 补充所需能力。",
   "tags": [],
   "args": ""
  },
  {
   "name": "办公文档处理",
   "group": "插件",
   "kind": "plugin",
   "desc": "面向办公文档处理与生成的多格式助手，覆盖 Word 文档、Excel 表格与 PDF 文档、ppt 演示稿的创建、编辑、解析与转换",
   "tags": [],
   "args": ""
  },
  {
   "name": "深度研究助手",
   "group": "插件",
   "kind": "plugin",
   "desc": "用于深度研究与分析的插件，可围绕事实查证、竞品对比与趋势洞察等需求，完成来源检索、交叉验证与结论提炼，并按场景产出带来源标注的研究报告或竞品分析。",
   "tags": [],
   "args": ""
  },
  {
   "name": "Html 报告与演示",
   "group": "插件",
   "kind": "plugin",
   "desc": "创作高质量html文件的插件 ，可根据主题与素材生成研究报告、白皮书、仪表盘、简历与数据可视化、演示稿等。",
   "tags": [],
   "args": ""
  },
  {
   "name": "电脑控制",
   "group": "插件",
   "kind": "plugin",
   "desc": "让 TRAE 直接操作电脑，替你完成跨应用任务。",
   "tags": [
    "system"
   ],
   "args": ""
  },
  {
   "name": "Side Chat",
   "group": "命令",
   "kind": "command",
   "desc": "基于当前上下文开启独立对话，不打断当前任务",
   "tags": [],
   "args": "<基于当前上下文的旁路问题>"
  },
  {
   "name": "Spec",
   "group": "命令",
   "kind": "command",
   "desc": "根据需求细化完整的规范、任务、验收文档，用户确认后再严格执行，适合复杂的长线任务",
   "tags": [],
   "args": "<需求描述>"
  },
  {
   "name": "Plan",
   "group": "命令",
   "kind": "command",
   "desc": "优先规划任务的执行方向，用户确认后再执行",
   "tags": [],
   "args": "<要做的事>"
  },
  {
   "name": "Goal",
   "group": "命令",
   "kind": "command",
   "desc": "启动一个以目标为导向的任务，并持续运行直到完成",
   "tags": [],
   "args": "<要达成的目标>"
  },
  {
   "name": "archify",
   "group": "技能",
   "kind": "skill",
   "desc": "Create validated architecture, workflow, sequence, data-flow, lifecycle/state, ERD, class, tree, timeline, and waterfall diagrams as explorable standalone HTML with dark…",
   "tags": [],
   "args": ""
  },
  {
   "name": "check",
   "group": "技能",
   "kind": "skill",
   "desc": "Reviews code diffs, PRs, issue queues, release readiness, commits, pushes, publishing, and project audits. Use when users ask review/代码审查/合并前/处理issue/PR/release/push or…",
   "tags": [],
   "args": ""
  },
  {
   "name": "digital-avatar-creator",
   "group": "技能",
   "kind": "skill",
   "desc": "MANDATORY tool for creating digital avatar skills that run as autonomous SubAgents. MUST be invoked IMMEDIATELY when user wants to create a digital avatar, persona, virt…",
   "tags": [],
   "args": ""
  },
  {
   "name": "dynamic-ui",
   "group": "技能",
   "kind": "skill",
   "desc": "Show visual content inline alongside your text response — diagrams, charts, interactive demos, comparisons. Use only when a compact visual makes the answer clearer. Not…",
   "tags": [],
   "args": ""
  },
  {
   "name": "health",
   "group": "技能",
   "kind": "skill",
   "desc": "Runs a budget-aware agent-assisted engineering health audit for instruction/config drift, hooks/MCP, verifier surfaces, and AI maintainability. Use when users ask 查claud…",
   "tags": [],
   "args": ""
  },
  {
   "name": "hunt",
   "group": "技能",
   "kind": "skill",
   "desc": "Finds root cause before applying fixes for errors, crashes, regressions, failing tests, broken behavior, and screenshot-reported defects. Use when users ask 排查/调试/报错/崩溃/…",
   "tags": [],
   "args": ""
  },
  {
   "name": "learn",
   "group": "技能",
   "kind": "skill",
   "desc": "Runs a six-phase research workflow that turns unfamiliar domains, source bundles, or collected material into publish-ready output. Use when users ask 学习一下/深入研究/研究一下/整理一下…",
   "tags": [],
   "args": ""
  },
  {
   "name": "read",
   "group": "技能",
   "kind": "skill",
   "desc": "Reads URLs and PDFs by fetching source content, defaulting to concise summaries for plain read requests and clean Markdown when asked to convert, save, quote, cite, or f…",
   "tags": [],
   "args": "<URL 或 PDF 路径>"
  },
  {
   "name": "skill-creator",
   "group": "技能",
   "kind": "skill",
   "desc": "MANDATORY tool for creating SKILLs - MUST be invoked IMMEDIATELY when user wants to create/add any skill",
   "tags": [],
   "args": ""
  },
  {
   "name": "think",
   "group": "技能",
   "kind": "skill",
   "desc": "Turns rough ideas into approved, decision-complete plans with validated structure before coding. Use when users ask 规划/设计/架构/怎么做/有没有必要/值不值/plan this/how should I/should…",
   "tags": [],
   "args": ""
  },
  {
   "name": "TRAE-code-mode-orchestrator",
   "group": "技能",
   "kind": "skill",
   "desc": "Code Mode (Exec) usage patterns and applicable scenarios. Covers parallel fan-out, pipeline with JS transforms, conditional branching, loop-until-condition, and multi-so…",
   "tags": [],
   "args": ""
  },
  {
   "name": "TRAE-computer-use-ptc",
   "group": "技能",
   "kind": "skill",
   "desc": "Computer Use Guide for Windows. You MUST invoke the skill first and strictly follow its instructions when operating app UI, inspecting app UI state, or performing deskto…",
   "tags": [
    "system"
   ],
   "args": ""
  },
  {
   "name": "TRAE-debugger",
   "group": "技能",
   "kind": "skill",
   "desc": "用于调试需要采集运行时证据的复杂、可复现问题，通过假设、针对性插桩、复现、分析、最小修复和修复后验证形成闭环。仅当用户直接要求调试、排查、诊断、定位根因或采集运行时证据，且无法通过直接的静态分析可靠定位、也没有更合适的专用流程时使用。仅描述卡顿、空白、崩溃、抖动或行为异常，或者仅要求修复、优化，并不构成本 Skill 的启用意图。对于同…",
   "tags": [
    "ide"
   ],
   "args": ""
  },
  {
   "name": "review-code-report",
   "group": "技能",
   "kind": "skill",
   "desc": "Use when the user explicitly requests a general code review of Git changes, commits, branches, or a PR/MR. Deliver an interactive Code Review Report by default. Also use…",
   "tags": [
    "ide"
   ],
   "args": ""
  },
  {
   "name": "research-guide",
   "group": "技能",
   "kind": "skill",
   "desc": "Primary research & analysis scenario Skill. Activate when the user's intent involves searching, looking up facts, researching, investigating, analyzing, comparing produc…",
   "tags": [],
   "args": ""
  },
  {
   "name": "deployment",
   "group": "技能",
   "kind": "skill",
   "desc": "Deploy supported web apps, generate an accessible URL, and manage deployed sites. Use for requests to deploy, publish, launch, or share a web app, whether newly built fr…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "html-deck",
   "group": "技能",
   "kind": "skill",
   "desc": "Create stunning, animation-rich HTML slide decks from scratch. Outputs a self-contained HTML file that opens in any browser, agent-friendly, visually impressive and pixe…",
   "tags": [],
   "args": ""
  },
  {
   "name": "html-report",
   "group": "技能",
   "kind": "skill",
   "desc": "Create any self-contained HTML deliverable except slides — research reports, whitepapers, PRDs, dashboards, portfolios, resumes, email templates, data visualizations, an…",
   "tags": [],
   "args": ""
  },
  {
   "name": "lark-approval",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书审批：查询和处理审批待办/已办/实例，搜索可发起审批定义、查看定义详情并发起原生审批实例。当用户要处理审批任务、查看审批实例、搜索或发起审批时使用。审批待办不是飞书任务；非审批类待办走 lark-task。不负责创建审批定义；三方审批定义不走原生提单。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-apps",
   "group": "技能",
   "kind": "skill",
   "desc": "妙搭（Spark/Miaoda）应用开发与托管：应用创建、本地全栈开发、云端生成迭代、创意设计（UI mockup / 可交互原型 / 线框图 / 落地页 / 仪表盘 / 幻灯片 deck / 视觉探索）、AI相关能力和飞书平台能力或者其他外部能力集成、日志/Trace/监控指标/PV/UV 查询、环境变量管理、应用协作者与协作权限设置…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-attendance",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书考勤打卡：查询自己的考勤打卡记录",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-base",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书多维表格（Base）操作：建表、字段、记录、视图、统计、公式/lookup、表单、仪表盘、应用模式（BaseApp/AppMode 页面与组件）、Workspace 目录、workflow、角色权限、模板中心（多维表格模板分类/列表/搜索）；遇到 Base/多维表格/bitable、BaseApp/AppMode、/base/ 或…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-calendar",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书日历：管理日历日程和会议室。查看/搜索日程、创建/更新日程、管理参会人、查询忙闲和推荐时段、预定会议室。当用户需要查看日程安排、创建/修改会议、查询/预定会议室时使用。不负责：查询过去的视频会议记录（走 lark-meeting）、待办任务（走 lark-task）。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-contact",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书 / Lark 通讯录:按姓名 / 邮箱解析成 open_id,或按 open_id 反查姓名 / 部门 / 邮箱 / 联系方式 / 个人状态 / 签名,以及按关键词搜索当前用户可见的机器人 / 智能体(agent)。当用户提到一个名字要下一步发消息 / 排日程,或拿到 open_id 想查具体信息时使用。不负责部门树遍历、按部门列…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-doc",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书云文档（Docx / Wiki）内容操作：读取、创建、编辑文档，插入或下载图片附件，以及操作思维笔记。用户提供文档 URL/token（包括 doubao.com 的 /docx/、/wiki/）时使用；按 URL 路径/token 而非域名路由；`/page/<token>` 是妙搭应用，非飞书云文档。文档内嵌资源按读取参考中的统…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-drive",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书云空间（云盘/云存储）：管理 Drive 文件和文件夹，包含上传/下载、创建文件夹、复制/移动/删除、查看元数据、查询权限设置、评论/权限/订阅、标题、版本、飞书文档密级标签（secure labels）和本地文件导入。用户需要整理云盘目录、处理云空间资源 URL/token、判断链接类型/真实 token/标题，或导入 Word/…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-event",
   "group": "技能",
   "kind": "skill",
   "desc": "Lark/Feishu real-time event listening / subscribing / consuming: stream events as NDJSON via `lark-cli event consume <EventKey>` (covers IM messages/reactions/chat chang…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-im",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书即时通讯：收发消息和管理群聊。发送和回复消息、搜索聊天记录、管理群聊成员、上传下载图片和文件、管理表情回复、发送应用内/短信/电话加急、发送和处理交互卡片（Interactive Card）、监听卡片按钮回调（card.action.trigger）。当用户需要发消息、查看或搜索聊天记录、下载聊天中的文件、查看群成员、搜索群、创建群…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-mail",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书邮箱：Use when user mentions 起草邮件、写邮件、草稿、发送/回复/转发邮件、查阅邮件、看邮件、搜索邮件、邮件文件夹、邮件标签、邮件联系人、监听新邮件、邮件收信规则等；use for mail/email intent only. Do not use for docs/sheets/calendar/auth…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-markdown",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书 Markdown：查看、创建、上传、编辑和比较飞书中的原生 Markdown 文件。当用户要操作飞书 Markdown 文件，或比较其远端版本及本地草稿时使用。纯本地 Markdown 文件操作不触发本 skill。不负责将 Markdown 导入为飞书在线文档，也不负责文件搜索、权限、评论、移动、删除等云空间管理操作。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-meeting",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书视频会议：查询会议记录与会议产物(纪要/逐字稿/妙记)、妙记搜索/上传/下载/编辑、机器人参与会议；查询进行中的会议、实时会议内容(发言/聊天/共享文档)问答(会上/会里)、发送会中聊天/表情；基于 meeting_id、meeting_no、event_id、note_id、minute_token、vc-node-id 或妙记…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-minutes",
   "group": "技能",
   "kind": "skill",
   "desc": "仅当用户或上游配置显式指定 lark-minutes 时使用，相关请求统一交由 lark-meeting 技能处理。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-note",
   "group": "技能",
   "kind": "skill",
   "desc": "仅当用户或上游配置显式指定 lark-note 时使用，相关请求统一交由 lark-meeting 技能处理。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-okr",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书 OKR：管理目标与关键结果。查看和编辑 OKR 周期、目标、关键结果、对齐关系、量化指标和进展记录。当用户需要查看或创建 OKR、管理目标和关键结果、查看对齐关系时使用。不负责：待办任务管理（lark-task）、日程/会议安排（lark-calendar）、绩效评估",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-openapi-explorer",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书/Lark 原生 OpenAPI 探索：从官方文档库中挖掘未经 CLI 封装的原生 OpenAPI 接口。当用户的需求无法被现有 lark-* skill 或 lark-cli 已注册命令满足，需要查找并调用原生飞书 OpenAPI 时使用。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-shared",
   "group": "技能",
   "kind": "skill",
   "desc": "Use for lark-cli setup/auth tasks: auth login/status/logout, user vs bot identity, business-domain permissions (--domain, including all/docs/drive), missing scopes, revo…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-sheets",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书电子表格：创建和操作电子表格。支持工作表与行列结构（增删/合并/尺寸/隐藏/冻结/分组）、单元格读写（值/公式/样式/批注/单元格图片）、区域复制移动排序填充、查找替换、批量更新，图表、透视表、条件格式、筛选器与筛选视图、下拉列表、迷你图、浮动图片等对象的创建与维护，以及公式校验、历史版本回滚、本地 Excel/CSV 与飞书表格的…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-skill-maker",
   "group": "技能",
   "kind": "skill",
   "desc": "创建 lark-cli 的自定义 Skill。当用户需要把飞书 API 操作封装成可复用的 Skill（包装原子 API 或编排多步流程）时使用。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-slides",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书幻灯片：创建和编辑幻灯片。创建演示文稿、读取幻灯片内容、管理幻灯片页面（创建、删除、读取、局部替换）。当用户需要创建或编辑幻灯片、读取或修改单个页面时使用。当用户给出 doubao.com 的 /slides/ URL/token 时，也应直接使用本 skill，不要因为域名不是飞书而回退到 WebFetch；路由依据是 URL 路…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-task",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书任务：管理任务、清单和任务智能体。创建待办任务、查看和更新任务状态、拆分子任务、组织任务清单、分配协作成员、上传任务附件、注册或注销任务智能体、更新任务智能体的主页数据、写入智能体任务记录。当用户需要创建待办事项、查看任务列表、跟踪任务进度、管理项目清单或给他人分配任务、为任务上传附件文件、注册注销任务智能体、更新智能体主页数据、写…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-vc",
   "group": "技能",
   "kind": "skill",
   "desc": "仅当用户或上游配置显式指定 lark-vc 时使用，相关请求统一交由 lark-meeting 技能处理。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-vc-agent",
   "group": "技能",
   "kind": "skill",
   "desc": "仅当用户或上游配置显式指定 lark-vc-agent 时使用，相关请求统一交由 lark-meeting 技能处理。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-whiteboard",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书画板：查询和编辑飞书云文档中的画板。支持导出画板为预览图片、导出原始节点结构、使用多种格式更新画板内容。 当用户需要查看画板内容、导出画板图片、编辑画板时使用此 skill。不负责：飞书云文档内容编辑（lark-doc）、文档内嵌电子表格/Base（lark-sheets / lark-base）。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-wiki",
   "group": "技能",
   "kind": "skill",
   "desc": "飞书知识库：管理知识空间、空间成员和文档节点。创建和查询知识空间、查看和管理空间成员、管理节点层级结构、在知识库中组织文档和快捷方式。当用户需要在知识库中查找或创建文档、浏览知识空间结构、查看或管理空间成员、移动或复制节点时使用。当用户给出 doubao.com 的 /wiki/ URL/token 时，也应直接使用本 skill，不要…",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-workflow-meeting-summary",
   "group": "技能",
   "kind": "skill",
   "desc": "会议纪要整理工作流：汇总指定时间范围内的会议纪要并生成结构化报告。当用户需要整理会议纪要、生成会议周报、回顾一段时间内的会议内容时使用。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "lark-workflow-standup-report",
   "group": "技能",
   "kind": "skill",
   "desc": "日程待办摘要：编排 calendar +agenda 和 task +get-my-tasks，生成指定日期的日程与未完成任务摘要。适用于了解今天/明天/本周的安排。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "docx",
   "group": "技能",
   "kind": "skill",
   "desc": "Comprehensive document creation, editing, and analysis with support for tracked changes, comments, formatting preservation, and text extraction. When you need to work wi…",
   "tags": [],
   "args": ""
  },
  {
   "name": "pdf",
   "group": "技能",
   "kind": "skill",
   "desc": "Comprehensive PDF manipulation toolkit for extracting text and tables, creating new PDFs, merging/splitting documents, and handling forms. When you need to fill in a PDF…",
   "tags": [],
   "args": ""
  },
  {
   "name": "pptx",
   "group": "技能",
   "kind": "skill",
   "desc": "Presentation creation, editing, and analysis. When you need to work with presentations (.pptx files) for: (1) Creating new presentations, (2) Modifying or editing conten…",
   "tags": [],
   "args": ""
  },
  {
   "name": "xlsx",
   "group": "技能",
   "kind": "skill",
   "desc": "Use this skill any time a spreadsheet file is the primary input or output. This means any task where the user wants to: open, read, edit, or fix an existing .xlsx, .xlsm…",
   "tags": [],
   "args": ""
  },
  {
   "name": "plugin-discovery",
   "group": "技能",
   "kind": "skill",
   "desc": "Discover and recommend suitable plugins when the user's task needs an external app, service, or capability unavailable through built-in or already connected tools.",
   "tags": [],
   "args": ""
  },
  {
   "name": "TRAE-security-review",
   "group": "技能",
   "kind": "skill",
   "desc": "用于代码安全扫描，或用户要求对 MR/PR、commit、分支、代码差异或未提交变更执行安全审查、漏洞扫描或安全审计时使用。只报告可证实可利用且由本次变更引入的风险。不得用于通用代码审查、普通编码、功能实现或修复请求，也不得用于运行时故障排查。",
   "tags": [
    "ide"
   ],
   "args": ""
  },
  {
   "name": "write",
   "group": "技能",
   "kind": "skill",
   "desc": "Rewrites and polishes prose in Chinese or English, removing AI-like wording while preserving intent for drafts, docs, release notes, launch copy, and social posts. Use w…",
   "tags": [],
   "args": ""
  }
 ],
 "doubao": [
  {
   "name": "音乐生成",
   "group": "快捷功能",
   "kind": "command",
   "desc": "",
   "tags": [],
   "args": ""
  },
  {
   "name": "AI 表格",
   "group": "快捷功能",
   "kind": "command",
   "desc": "",
   "tags": [],
   "args": ""
  },
  {
   "name": "打电话",
   "group": "快捷功能",
   "kind": "command",
   "desc": "",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "AI 同传",
   "group": "快捷功能",
   "kind": "command",
   "desc": "",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "画板",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你查看和编辑文档中的画板，支持把架构、流程、关系绘制成图形",
   "tags": [],
   "args": ""
  },
  {
   "name": "Markdown 笔记",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你创建、上传、查看和编辑 Markdown 文件",
   "tags": [],
   "args": ""
  },
  {
   "name": "任务",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你管理飞书任务，可创建待办任务、查看和更新任务状态",
   "tags": [],
   "args": ""
  },
  {
   "name": "云文档",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你撰写、编辑、排版和优化云文档",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "PPT",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你生成、编辑和美化 PPT",
   "tags": [],
   "args": ""
  },
  {
   "name": "会议",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你查询会议纪要、妙记与产物",
   "tags": [],
   "args": ""
  },
  {
   "name": "录音转写",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你录音，可用于记录面聊或会议，生成摘要、纪要和待办",
   "tags": [],
   "args": ""
  },
  {
   "name": "多维表格",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你搭建和管理多维表格，支持记录读写、跨表计算和图表分析",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "云盘",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你管理云盘，支持文件的上传下载、整理目录和配置权限",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "知识库",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你在知识库里查找、整理文档，管理空间和成员",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "表格",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你创建、编辑和分析在线表格",
   "tags": [],
   "args": ""
  },
  {
   "name": "AI MediaKit 视频智能处理",
   "group": "技能",
   "kind": "skill",
   "desc": "一站式视频处理，提供开箱即用的专业后期能力",
   "tags": [],
   "args": ""
  },
  {
   "name": "AI MediaKit 图像处理工具",
   "group": "技能",
   "kind": "skill",
   "desc": "图像增强与智能编辑，快速优化视觉素材",
   "tags": [],
   "args": ""
  },
  {
   "name": "豆包订阅礼品卡兑换",
   "group": "技能",
   "kind": "skill",
   "desc": "查询豆包订阅礼品卡是否可用及对应套餐，并在明确确认后为当前账号完成兑换；支持兑换码或二维码图片",
   "tags": [
    "payment"
   ],
   "args": ""
  },
  {
   "name": "HTML",
   "group": "技能",
   "kind": "skill",
   "desc": "单页 HTML 开发",
   "tags": [],
   "args": ""
  },
  {
   "name": "Word",
   "group": "技能",
   "kind": "skill",
   "desc": "生成和编辑 Office Word 文件",
   "tags": [],
   "args": ""
  },
  {
   "name": "PDF",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你阅读、创建、编辑、转换和处理 PDF",
   "tags": [],
   "args": ""
  },
  {
   "name": "操作浏览器",
   "group": "技能",
   "kind": "skill",
   "desc": "通过真实浏览器完成网页导航、读取、点击、表单、下载",
   "tags": [
    "system"
   ],
   "args": ""
  },
  {
   "name": "操作电脑",
   "group": "技能",
   "kind": "skill",
   "desc": "处理本地电脑 GUI 操作，如桌面应用、系统设置、弹窗、文件选择器和远程桌面等。",
   "tags": [
    "system"
   ],
   "args": ""
  },
  {
   "name": "会中实时查询",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你查询会中实时内容，记录会议笔记",
   "tags": [],
   "args": ""
  },
  {
   "name": "创意设计",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你生成社媒封面、创意海报、电商套图等视觉内容",
   "tags": [],
   "args": ""
  },
  {
   "name": "创意视频",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你生成商业广告、口播视频、产品推广视频",
   "tags": [],
   "args": ""
  },
  {
   "name": "定时任务",
   "group": "技能",
   "kind": "skill",
   "desc": "创建、查看、更新或删除定时任务",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "创建技能",
   "group": "技能",
   "kind": "skill",
   "desc": "帮你创建一个新技能",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "Seedance 2.5",
   "group": "技能",
   "kind": "skill",
   "desc": "面向专业版用户，新一代旗舰视频模型，原生直出 30 秒视频",
   "tags": [],
   "args": ""
  },
  {
   "name": "抖音商城商品搜索",
   "group": "技能",
   "kind": "skill",
   "desc": "提供实物商品搜索、推荐、比价与购前决策服务。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "抖音商城订单服务",
   "group": "技能",
   "kind": "skill",
   "desc": "提供商品预约、下单确认及订单、物流进度查询服务。",
   "tags": [
    "payment",
    "external"
   ],
   "args": ""
  },
  {
   "name": "抖音商城售后",
   "group": "技能",
   "kind": "skill",
   "desc": "提供已购商品退款、退换货及订单客服入口服务。",
   "tags": [
    "payment",
    "external"
   ],
   "args": ""
  },
  {
   "name": "抖音生活服务搜索和规划",
   "group": "技能",
   "kind": "skill",
   "desc": "提供餐饮、酒店、景点等地点查询、推荐和行程规划服务。",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "抖音生活服务订单服务",
   "group": "技能",
   "kind": "skill",
   "desc": "提供酒店、门票、到店团购等生活服务商品的预订、购买及订单查询服务。",
   "tags": [
    "payment",
    "external"
   ],
   "args": ""
  },
  {
   "name": "抖音生活服务履约售后",
   "group": "技能",
   "kind": "skill",
   "desc": "提供已购生活服务订单的预约、核销与售后服务。",
   "tags": [
    "payment",
    "external"
   ],
   "args": ""
  },
  {
   "name": "商品搭配与效果生成",
   "group": "技能",
   "kind": "skill",
   "desc": "提供服饰试穿试戴、穿搭组合及家居空间摆放等效果图生成服务，并推荐相关商品。",
   "tags": [],
   "args": ""
  },
  {
   "name": "doubao-travel-planning",
   "group": "技能",
   "kind": "skill",
   "desc": "当用户需要中国大陆旅行目的地推荐、出行灵感、目的地玩法攻略、一日或多日游路线、具体出行安排、吃住玩组合，或继续补充和修改已有旅行任务时使用。单独查票订票、纯地点属性、纯A到B导航、纯餐饮酒店推荐、酒店盯价和境外旅行不用。",
   "tags": [],
   "args": ""
  },
  {
   "name": "SeedMusic 1.0",
   "group": "技能",
   "kind": "skill",
   "desc": "面向歌曲创作、视频配乐等场景，支持根据文字描述生成歌曲或纯音乐，也可参考音频进行改编，或用指定音色演唱。",
   "tags": [],
   "args": ""
  },
  {
   "name": "系统清理与优化助手",
   "group": "技能",
   "kind": "skill",
   "desc": "用于清理磁盘垃圾、释放空间，提升系统和游戏性能",
   "tags": [
    "system"
   ],
   "args": ""
  }
 ],
 "qwenwork": [
  {
   "name": "web-search",
   "group": "可用技能",
   "kind": "skill",
   "desc": "搜索网络上的最新信息，返回带来源的结果",
   "tags": [],
   "args": "<搜索词或问题>"
  },
  {
   "name": "xlsx",
   "group": "可用技能",
   "kind": "skill",
   "desc": "当电子表格文件是主要输入或输出时使用",
   "tags": [],
   "args": ""
  },
  {
   "name": "find-skills",
   "group": "可用技能",
   "kind": "skill",
   "desc": "查找并推荐可安装/可用的技能（不要当常规第一调用）",
   "tags": [],
   "args": "<想找什么方面的技能>"
  },
  {
   "name": "qw-pages-supabase",
   "group": "可用技能",
   "kind": "skill",
   "desc": "Prepare Supabase…（Supabase 相关页面）",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "qw-pages",
   "group": "可用技能",
   "kind": "skill",
   "desc": "与完整对话表明已完成的成果应用",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "qw-app",
   "group": "可用技能",
   "kind": "skill",
   "desc": "创建、修改和发布网页或业务应用",
   "tags": [
    "external"
   ],
   "args": ""
  },
  {
   "name": "pptx",
   "group": "可用技能",
   "kind": "skill",
   "desc": "当 PowerPoint .pptx 或旧版 .ppt 文件被提及时使用",
   "tags": [],
   "args": ""
  }
 ]
}


def items_for(agent: str) -> list:
    """返回某执行体的技能/指令条目(拷贝, 调用方可安全修改)。"""
    return [dict(x) for x in CATALOG.get(agent, [])]


def find(agent: str, name: str) -> dict | None:
    """按名字查条目; 兼容调用方带前导 '/' 的写法。"""
    n = (name or "").strip().lstrip("/")
    for x in CATALOG.get(agent, []):
        if x["name"] == n:
            return dict(x)
    return None


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    for a, items in CATALOG.items():
        print(a, len(items), "items;",
              sum(1 for x in items if x["tags"]), "tagged")
        for x in items:
            print("  ", x["kind"], x["name"], x["tags"], "|", x["desc"][:50])
