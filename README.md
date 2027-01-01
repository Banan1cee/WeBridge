# WeBridge

**把微信接到你选的 AI 引擎。**

[官方网站](https://banan1cee.github.io/WeBridge/) · [功能演示](https://banan1cee.github.io/WeBridge/#demo) · [快速上手](https://banan1cee.github.io/WeBridge/#start)

WeBridge 是 Windows 上的微信桥接程序。它把已接入会话里的消息和附件交给选中的引擎，再把回复和任务成果发回微信。可选引擎包括 DeepSeek Harness、Codex、豆包和 WorkBuddy，每条私聊和每个群聊各自保留引擎会话。

> **WeBridge 已迁回 [Banan1cee/WeBridge](https://github.com/Banan1cee/WeBridge)**。请收藏[新官网](https://banan1cee.github.io/WeBridge/)。后续[版本下载](https://github.com/Banan1cee/WeBridge/releases/latest)、[问题反馈](https://github.com/Banan1cee/WeBridge/issues)和代码贡献都在主仓库。

## 下载和使用

下载 [WeBridge 1.4.1 正式版（Windows x64）](https://github.com/Banan1cee/WeBridge/releases/tag/v1.4.1)，选择 `WeBridge-1.4.1-Setup-x64.exe`。首次使用可从顶部「使用教程 → 带我设置」开始。

**第三方模型**　先在 DSH 或 Codex 中配置并试用模型，再到 WeBridge「模型与推理」点击「刷新模型与推理」，选中模型并保存。DSH 会标注提供商，Codex 会列出客户端提供的模型，并补充已配置但未列出的自定义默认模型。切换模型后，推理档位会随模型更新。

> **从 1.3.7 及更早版本升级，请手动覆盖安装一次。** 旧版可能无法检查更新或收到公告。请先在「数据目录」确认位置，等当前任务完成，停止桥接并完全退出 WeBridge。备份数据后运行 [1.4.1 安装包](https://github.com/Banan1cee/WeBridge/releases/download/v1.4.1/WeBridge-1.4.1-Setup-x64.exe)，选择原安装目录，无需卸载。
>
> 1.3.8 及以上版本可在左下角点「检查更新」。如果在线更新失败，也可以使用上面的完整安装包。

## 1.4.1 更新重点

- **首次试聊无需手选工作区。** DSH 优先使用有效的默认项目，没有默认项目时自动建立专用目录。Codex 也可以直接使用自己的专用目录。若之前手选的目录失效，请重选或恢复默认设置，避免误用其他项目。
- **看清当前使用的引擎。** 在「模型与推理」选择引擎后，点「保存」并核对「当前生效」。保存 DSH 或 Codex 设置后自动刷新模型列表，写入失败则保留原设置。
- **修复深层目录的群文件归档。** 支持较长的本地目录和中文文件名，保留按群分类、文件校验和去重。
- **诊断更清楚。** 可以检查工作区状态，脱敏诊断包会保留应用版本、所选引擎和微信回执或失败原因，方便区分试聊失败与微信未发出。

### 群聊与成员设置

- **按群、按成员设置回复概率。** 四个引擎共用同一套规则。可分别设置点名、引用、连续追问、防抢答、静默和插话冷却。冷场开话题需要逐群开启。
- **先设置，再接入。** 在「微信桥接 → 聊天接入」选中群或好友，点「高级设置」预设规则和权限。已接入列表可以搜索、筛选和暂停，点聊天名称即可修改。
- **群内申请电脑任务。** 只对单独授权的群内主人开放，每次都需绑定主人在私聊核对并确认。结果仅回该私聊。操作范围取决于所选引擎和工作区设置，详见[使用手册第 9.2 节](使用手册.md)。

首次打开时请阅读「免责声明与使用风险」。微信自动化存在账号受限或封禁的风险。接入的聊天内容和附件可能交给所选 AI 服务处理。请确认有权处理相关信息，再决定是否使用。确认记录仅保存在当前 Windows 用户的本机目录中。

打开顶部「使用教程 → 带我设置」，左侧按步骤操作，右侧切换示意图对照。示例不会读取聊天、调用模型或发消息。

1. 选一个 AI，看对应的下载入口和空白对话示意图。登录客户端，打开新对话或任务，看到输入框后切回 WeBridge，点「保存并继续」。
2. 电脑微信登录负责回复的小号，看到会话列表和输入框后，在引导里选中同一个号。等桥接开始运行，点「继续绑定主人」。
3. 选择自己用来发指令的另一个微信号，核对昵称和账号标识，点「绑定主人并接入私聊」。用这个号给电脑微信发一句“你好”，检查自动回复。
4. 选择大肥鱼、白璃、鲸鲸等预设或沿用原人设。把「助手名字」填成回复小号的微信昵称，别填主人昵称或 wxid。
5. 先把默认的「群聊」改成好搜索的群名，再按需添加群或好友。每个聊天单独设置权限。群聊默认被 @ 时回复。四个引擎共用下方的三级权限。

**自动操作会抢焦点。** 发送时，微信可能切到前台并自动粘贴、提交。豆包和 WorkBuddy 也可能切换窗口。此时请勿同时打字、复制或切换聊天。需要用电脑时，先点「停止桥接」，等当前操作结束。

「带我设置」下方的「详细教程」可离线查阅[使用手册](使用手册.md)。只有一个微信号时，可以用本机试聊或在完整设置中接入普通私聊，不要把其他人设为主人。

### 使用提示

- 本人私聊可用文件名关键词索取当前引擎工作区内的文档，例如「把月背 打印版 PDF 发我」。只搜索当前目录和下一层普通子目录。多份命中时，在三分钟内回复编号选择。收到文件后十分钟内可以说「把这份转成 PDF 发来」。群聊没有工作区搜索权限。
- Markdown、TXT 和 DOCX 可按正文重新排版为 PDF 或 Word，原文件保留。转换不包含图片和复杂布局。内容与扩展名不符的 PDF、DOCX 不会作为成果发出。
- DSH Desktop 的解包版通过随附的 Node 运行命令行入口，保留 DSH 的工作区沙箱和审批。
- 豆包把侧栏「新对话」误报为禁用时，WeBridge 会核对按钮所在位置、前台焦点和空白会话。入口被遮挡、输入框有用户草稿或仍停在旧会话时不会提交。
- 微信启动后可能暂时只暴露一个窗口外壳。桥接收到新消息时会重查尚未就绪的控件，发送前也会重新获取窗口和输入框。控件仍不可用时停止本次发送，不用截图或 OCR 判断目标，不自动重发。
- 输入框有草稿时会保留内容。上一轮工具仍在处理时，日志会标明新消息已排队。
- 微信已经在桌面、桥接却提示没找到主窗口时，WeBridge 会根据所选账号的数据库文件占用情况核对窗口进程。账号不匹配或没有足够证据时停止发送。

- 群聊和私聊开启「处理附件」后，DSH、Codex 可用文档工具修改 DOCX 正文并另存副本。例如，发来 Word 后说「把标题和结论润色一下，改好的文件发给我」。原件保留，修改时每处原文须在段内且能唯一定位。
- 文件发送只使用绑定窗口的原生控件。切换窗口或发现草稿会中止操作。仅核对到微信发出记录后报告成功，回执不明时请先检查原会话。
- 「UIA 自检」和桥接心跳使用同一套控件判据。微信只提供窗口外壳时，诊断页提示「原生 UIA 未就绪 · 等待聊天控件」。如果能看到微信但点击或粘贴没反应，请检查「微信桥接权限」。低完整性进程可能无法向普通窗口输入，请从正式安装目录启动 WeBridge。

- 普通文字使用微信前台 UIA 核对目标会话和空输入框，粘贴后回读正文。发送时不切换托盘，不调用右键菜单。诊断日志分别记录账号核验、文字提交和回执等待的耗时。

| 权限 | 适用范围 | 可以做什么 |
| --- | --- | --- |
| 聊天模式 | 新接入的普通私聊、群聊 | 问答、看图。WorkBuddy 问答模式只使用图片中的文字。 |
| 助手模式 · Agent | 按聊天选择 | 默认处理附件，可按需开搜索和授权资料库。只向原聊天回传。 |
| 主人模式 | 已核验的主人私聊、本机试聊 | 使用当前引擎的主人工作区、原生任务及审批设置。群内发言仍用群权限。 |

在「微信桥接 → 已接入 → 设置」切换模式，群聊需打开「权限与文件」。已有聊天沿用已勾选的权限，全部关闭即回到聊天模式。切换到助手时默认只勾选处理附件。

- 会话默认可聊天和看图。微信本机已有原图就直接使用，否则优先使用普通清晰版。缺图时最多重试 2 秒，跳过缩略图和预览截图。发送者可追问「再看一下原图」重新取图。「处理附件」和「联网搜索」可分别勾选。
- 看图失败时，WeBridge 不把缩略图或屏幕截图冒充原图交给模型。开启 `folderImage` 后，可把图片保存到「看图文件夹」，再发送「看图」；当前会话中的当天图片也会在限定时间内通过微信「另存」保存到本地读取目录，失败则明确提示未取得画面，不编造内容。该流程会限制图片数量（最多 4 张）、保存窗口和历史滚动范围，并在操作后尝试恢复微信滚动位置。
- 授权处理附件后，四个引擎均可获得 DOCX、PDF、PPTX 的正文节选。扫描 PDF 使用 Windows OCR，可指定「第 21 页」或「第 21 至 23 页」。微信文件须在电脑端完成下载，最大 64 MiB。可在同一聊天引用自己发的文件继续提问。
- DSH、Codex 通过受限工具处理文件。豆包使用普通对话，可上传本轮原件。WorkBuddy 接入群聊或好友时需要「仅问答」或「快速问答」，接收文档节选或图片文字。部分版本可在「新建任务 → 更多操作 → 模式」查看「仅问答」。两款桌面引擎的助手可由 WeBridge 代读文档、生成 Word 或 PDF 并回传。无法核验模式时停止提交。
- 使用 WorkBuddy 时，主人可以在私聊中先提问，再紧接着发送附件。APK 和 ZIP 支持只读预览文件列表和部分文本，不安装或运行包内程序。DSH 也可用文档工具读取这两类附件。
- 明确要求回传图片或文件时，豆包可以从当前请求后的成果卡片取件，WorkBuddy 在主人模式可以从本轮专用目录取件。这两种取件方式都允许只交附件。若检测到多个候选、无法确认来源或返回的是同一份输入原件，WeBridge 会停止回传。普通文字回复仍核验本轮标记。

- 「微信桥接 → 回复偏好」可以设置群聊和私聊的初始历史、合并等待时间、图片重试、单次回复气泡上限和表情识别。底部提供实色面板和减少动画选项。
- 在「微信桥接 → 聊天接入」选中一个群，点「高级设置」调整回复方式、成员概率、接话、静默和文件权限。点「应用设置」暂存，点「接入聊天」才开始回复。已接入的群点群名或「设置」继续调整。全局回复是默认值，单群及成员可分别覆盖。群内主人身份只改变称呼和唤醒。详见[使用手册第 9.1 节](使用手册.md)。
- 可以按群、按成员单独开启「允许申请电脑任务」，默认关闭。群内主人用微信 @ 机器人并发送「电脑任务：查看进程数量」。绑定主人须在私聊逐次核对并确认，结果只回该私聊。普通群消息仍按原权限处理。详见[使用手册第 9.2 节](使用手册.md)。
- 微信接收队列按账号保存在本机，内核确认后移除待处理记录。前台输入前会重新确认权限，可能已经提交的消息不会直接重发。聊天记录会区分排队、生成、发送成功与结果待核对。
- 主人私聊和本机试聊按当前引擎可用的功能查询公开资料。普通私聊和群聊勾选「联网搜索」后，DSH 可用搜索工具，豆包会收到按需使用客户端搜索的提示。WeBridge 不替客户端打开搜索开关。Codex 和 WorkBuddy 的普通会话不开放联网搜索工具。
- 四个引擎都可以在已授权的聊天搜索并按明确要求发送普通文档和图片。每个聊天需要单独选定资料目录并确认授权。切换引擎不会改写会话权限。
- 群内非 @ 来信记录、启动补录和文件归档均默认关闭。启用前请确认群成员知情并选择专用目录。补录的记录不传给模型，归档只按本地文件名规则分类和内容摘要去重。详见[使用说明](使用说明.txt)。

初次配置、会话权限、主人审批、语音和诊断说明见 [使用说明](使用说明.txt)。各会话使用「模型与推理」中选定的引擎，并沿用各自的权限。普通会话默认可聊天和看图。开放会话附件后，可处理该会话提交的文件。桌面客户端任务依赖应用版本暴露的 Windows 无障碍控件和可核验的权限。

使用 Anywhere Labs DSH Desktop 时，在 WeBridge 里选「DeepSeek Harness」引擎。WeBridge 会尝试通过开始菜单发现自定义目录里的安装，也可在「模型与推理 → 高级设置 → 选择引擎程序」手动选择 `DSH Desktop.exe`。

桌面端左下角有「检查更新」和「赞助」。顶部的铃铛用于查看公告，月亮和太阳用于手动切换深色和浅色主题，WeBridge 会记住选择。发现新版本或新公告时，弹窗出现在顶部栏下方。点「立即更新」会下载并校验官方安装包，然后打开安装向导。「赞助」会打开项目作者的爱发电页面。

维护者可以在主分支的 [announcements.json](announcements.json) 设置一条公告。填写唯一的 `id`、标题 `title` 和纯文本正文 `body`。发新公告时更换 `id`，撤下公告时将文件内容改为 `{}`。

## 从源码构建

在 Windows x64 上准备 Inno Setup、.NET 10 SDK、Node.js 24.22.3，以及带有微信桥接依赖的 Python 3.12 x64 运行目录。Python 依赖清单见 [requirements.txt](transport-source/bridge/requirements.txt)，WeChat Auto 的固定源码与哈希在 vendor 目录内。

    .\build.ps1 -Output .\artifacts -InnoCompiler 'C:\Tools\Inno Setup\ISCC.exe' -PythonRuntime 'C:\Tools\WeBridgePython' -NodeRuntime 'C:\Tools\Node24\node.exe' -StageDirectory stage-release

构建产物在 artifacts 目录中。要单独验证暂存目录，可运行 `WeBridge.exe --self-test`，再将 `WEBRIDGE_TEST_STAGE` 指向同一目录，用随包的 Python 执行 `verify.py`。

桌面入口是 [WeBridge.cs](WeBridge.cs)，本地服务入口是 [webridge.py](webridge.py)，语音组件工程是 [WeBridgeVoice.csproj](voice-worker/WeBridgeVoice.csproj)。

## 贡献与致谢

WeBridge 的微信桥接、人设、语音和朋友圈功能复用了鲸鲸 / Whale Girl 的代码。感谢共同打造和维护原项目的作者与社区。 [鲸鱼女孩团队分工](https://github.com/Banan1cee/whale_girl/blob/main/website/content/team.json) · [原项目署名与许可](https://github.com/Banan1cee/whale_girl/blob/main/docs/NOTICE.md)

### 鲸鱼女孩共同作者

- **Banan1cee** 发起鲸鱼女孩，开发语音功能和插件系统，并发起 WeBridge。 [GitHub](https://github.com/Banan1cee)
- **Muzi0336** 参与鲸鱼女孩的内核架构、桌面启动器、自动化构建与测试，推动人设模块化和预设管理。 [GitHub](https://github.com/Muzi0336) · [人设与预设改动](https://github.com/Banan1cee/whale_girl/pull/159)
- **xmuzhou** 参与鲸鱼女孩的记忆系统、对话预算和视觉模型接入，并改进微信桥接的异常处理和执行回执。 [GitHub](https://github.com/xmuzhou) · [微信桥接修复](https://github.com/Banan1cee/whale_girl/commit/c548f4d)

也感谢 **lx-1203** 为原项目贡献代码，和 **Xiaokun2233** 为原项目实现群聊连续消息合并。 [原项目社区致谢](https://github.com/Banan1cee/whale_girl/blob/main/website/content/team.json) · [群聊消息合并](https://github.com/Banan1cee/whale_girl/pull/157)

### 微信自动化上游

- **fanyuantaier 和 WeChat Auto 社区** 维护了 WeBridge 随包使用的 `wechatauto-replica 1.3.0.2`，提供微信消息监听、图片和文件读取、窗口定位及桌面自动化。 [项目源码](https://github.com/fanyuantaier/wechatauto-replica) · [版本记录](https://pypi.org/project/wechatauto-replica/#description)
- **cluic 和 wxauto 社区** 开发了 Windows 微信自动化项目 wxauto，WeChat Auto 沿用了其自动化思路。 [项目源码](https://github.com/cluic/wxauto)
- **WeChat Auto 的测试与修复贡献者** 包括 vesio（UIA 控件树）、nanshanjack（窗口锁问题）、maozhitao12450（图片下载问题）、uiharukazari0105 和 WrenZephyrSol（语音及消息分片问题）、wenjiavv（布局和发送验证）、tryqylz（发送者识别），以及 dhz1145（窗口定位、多账号安全与发送验证）。 [随包上游致谢与版本记录](vendor/wechatauto/dist-info/METADATA)

### 运行时、开源依赖和外部服务

| 项目 | 在 WeBridge 中的用途 |
| --- | --- |
| Python、Node.js、Microsoft .NET / WPF | Python 运行桥接和本地服务，Node.js 运行人设逻辑，.NET / WPF 提供 Windows 界面和语音组件。 |
| pywin32、uiautomation、comtypes、winsdk | 连接 Windows API、读写微信界面控件，以及使用系统 OCR。 |
| pyperclip、PyAutoGUI、MouseInfo、PyGetWindow、PyMsgBox、PyRect、PyScreeze、PyTweening、Colorama | 提供剪贴板、窗口与输入、截图及诊断输出能力。 |
| Pillow、NumPy、OpenCV、FFmpeg 和 imageio-ffmpeg | 处理微信图片、预览截图，以及媒体格式转换。 |
| NAudio、silk-python、VB-Audio Cable | NAudio 负责 Windows 音频设备和播放，SILK 解码库用于微信语音转写，可选的 VB-CABLE 提供录制微信语音时所需的虚拟声卡。 |
| pypdf | 读取 PDF、选页另存和填写表单。 |
| Requests、urllib3、certifi、charset-normalizer、idna | 支持 HTTP 请求、证书验证及字符和域名处理。 |
| cryptography、cffi、pycparser、zstandard、psutil | 支持加密数据读取、原生接口、压缩数据处理和 Windows 进程检测。 |
| Inno Setup、pip、setuptools、wheel | 构建 Windows 安装程序及管理 Python 依赖。 |
| DeepSeek Harness、Agent Client Protocol（ACP） | WeBridge 通过 ACP 与用户单独安装的 Harness 交换会话消息、附件和工具结果。 |
| DeepSeek、阿里云百炼、BreezeBlue、MiniMax、硅基流动 | 提供可配置的语音识别或合成服务。 |

[微信桥接依赖清单](transport-source/bridge/requirements.txt) · [NAudio](https://github.com/naudio/NAudio) · [pypdf](https://github.com/py-pdf/pypdf) · [VB-Audio Cable](https://vb-audio.com/Cable/) · [DeepSeek Harness ACP](https://github.com/deepseek-ai/deepseek-harness/tree/master/packages/acp/acp)

## 许可证

WeBridge 使用 [AGPL-3.0-only](LICENSE)。上游声明与组件许可证见 [NOTICE.txt](NOTICE.txt) 和各组件目录。
