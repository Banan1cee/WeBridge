using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;

internal sealed partial class WorkspaceWindow
{
    // Bump only when the substance of the notice changes, independently of app updates.
    private const string NoticeRevision = "webridge-notice-1";
    private static string NoticeFile
    {
        get { return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "WeBridge", "acknowledgement.txt"); }
    }

    private static bool HasAcknowledgedNotice(string path)
    {
        try { return File.Exists(path) && File.ReadAllText(path, Encoding.UTF8) == NoticeRevision; }
        catch (IOException) { return false; }
        catch (UnauthorizedAccessException) { return false; }
    }

    private static bool RememberNotice(string path)
    {
        string temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(path));
            try
            {
                File.WriteAllText(temp, NoticeRevision, new UTF8Encoding(false));
                if (File.Exists(path)) File.Replace(temp, path, null);
                else File.Move(temp, path);
            }
            finally { if (File.Exists(temp)) File.Delete(temp); }
            return HasAcknowledgedNotice(path);
        }
        catch (IOException) { return false; }
        catch (UnauthorizedAccessException) { return false; }
    }

    private static readonly string[][] NoticeItems = {
        new[] { "微信账号可能被限制使用或封禁",
            "WeBridge 是第三方工具。为读取界面控件，桥接可能访问或修改微信进程内存。使用第三方工具自动收发消息可能违反微信平台规则，导致安全验证、限制登录或封号。低频使用也有风险，开发者无法保证账号安全。请先阅读微信现行协议和账号使用规范。" },
        new[] { "消息和文件可能交给第三方服务",
            "启用桥接后，程序会访问所选微信账号的本地数据和窗口。接入的消息、图片、文件及必要的上下文可能发给你选择的 AI 或语音服务，本机也可能保存聊天记录、附件和日志。请先取得必要授权，不要接入含敏感资料的聊天。" },
        new[] { "自动回复和电脑操作可能出错",
            "AI 可能误解消息、被恶意指令诱导，或发出错误内容。获准使用工具的引擎还可能读取或修改文件。请核对主人身份和工作区，只开放必要权限，备份重要文件。发现异常请立即停止桥接并检查微信发出记录。" },
        new[] { "使用边界与责任",
            "请遵守法律和平台规则，不得用于骚扰、群发营销或侵害他人权益。请根据自身情况决定是否使用，并依法承担个人操作产生的相应责任。各方责任依法确定，本声明不排除或限制法律规定不得免除的责任。" }
    };

    private TextBlock HelpText(string text, string color = "#52686B")
    {
        var block = Label(text, 13, false, color);
        block.LineHeight = 22;
        return block;
    }

    private StackPanel NoticeDetails()
    {
        var details = Column();
        foreach (var item in NoticeItems)
        {
            bool warning = item == NoticeItems[0];
            details.Children.Add(Label(item[0], 15, true, warning ? "#BA343B" : "#192A2D"));
            details.Children.Add(Gap(4));
            details.Children.Add(HelpText(item[1], warning ? "#192A2D" : "#52686B"));
            details.Children.Add(Gap(14));
        }
        return details;
    }

    private UIElement WelcomeNotice()
    {
        return NoticeView(delegate { return RememberNotice(NoticeFile); },
            delegate { OpenWorkspace(false); }, Close);
    }

    private UIElement NoticeView(Func<bool> remember, Action enter, Action exit)
    {
        var header = Column(Label("WeBridge    /    首次使用", 13, true, "#0F665C"), Gap(6),
            Label("免责声明与使用风险", 25, true), Gap(6),
            Label("请先阅读以下内容，不接受可直接退出。进入后，可在顶部「使用教程」查看配置步骤和本声明。", 13, false, "#52686B"), Gap(18));
        var read = Toggle("我已阅读并理解以上内容，知悉微信账号受限或封禁等风险", false);
        read.Content = Label((string)read.Content, 13, true);
        var error = Label("", 12, true, "#BA343B");
        error.Visibility = Visibility.Collapsed;
        var proceed = Action("同意并进入", delegate {
            if (read.IsChecked != true) return;
            if (!remember())
            {
                error.Text = "无法保存确认记录。请检查本机用户目录的可写权限后重试。";
                error.Visibility = Visibility.Visible;
                return;
            }
            enter();
        }, "AccentAction");
        proceed.IsEnabled = false;
        read.Checked += delegate { proceed.IsEnabled = true; };
        read.Unchecked += delegate { proceed.IsEnabled = false; };
        var buttons = Row(Action("不同意，退出", exit), proceed);
        buttons.HorizontalAlignment = HorizontalAlignment.Right;
        var footer = Column(new Border { Background = Brush("#DCE8E5"), Height = 1 }, Gap(13), read, error, Gap(10), buttons);
        var view = new DockPanel();
        DockPanel.SetDock(header, Dock.Top);
        DockPanel.SetDock(footer, Dock.Bottom);
        view.Children.Add(header);
        view.Children.Add(footer);
        view.Children.Add(new ScrollViewer { Content = NoticeDetails(), VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, Focusable = true, Padding = new Thickness(0,0,10,0) });
        var panel = Card(view);
        panel.Padding = new Thickness(30,24,30,22);
        panel.Margin = new Thickness(24,18,24,18);
        panel.MaxWidth = 780;
        panel.MaxHeight = 724;
        panel.VerticalAlignment = VerticalAlignment.Center;
        var screen = new Grid { Background = canvasTint };
        screen.Children.Add(panel);
        return screen;
    }

    private sealed class Lesson
    {
        internal readonly string Page, Title, Check;
        internal readonly string[] Steps;
        internal Lesson(string page, string title, string check, params string[] steps)
        {
            Page = page;
            Title = title;
            Check = check;
            Steps = steps;
        }
    }

    private static readonly Lesson[] Lessons = {
        new Lesson("home", "开始前，准备好两个客户端", "你能在微信看到聊天列表，也能在选定的 AI 客户端手动得到回复。此时无需接入任何人。",
            "先确认用途。只想体验 AI 时，完成前四节，在「本机试聊」测试即可。要让微信自动回复，再继续设置账号、测试发送和接入聊天。",
            "打开 Windows 版微信，登录负责发消息的账号。进入主窗口，确认能打开「文件传输助手」。如果你同时登录了几个微信，先记下目标账号的昵称和微信号。",
            "选一个已安装的引擎。DeepSeek Harness（DSH）或 Codex 适合工作区任务，豆包可用于日常对话。WorkBuddy 目前只支持本机试聊和主人私聊。无需同时安装四个。",
            "打开对应客户端，完成登录和首次授权。手动问一句「请回复收到」，确认账号、网络和额度可用。关掉弹出的升级窗口，保存自己的草稿。",
            "保持桌面可用，尽量用同一 Windows 用户的普通权限运行这些程序。先退出其他控制微信的桥接工具，避免争抢鼠标、键盘和剪贴板。",
            "本窗口可拖到屏幕一侧。用上方目录跳节，或点底部按钮打开对应页面。关掉教程后，再点主界面顶部「使用教程」即可回到刚才那一节。"),

        new Lesson("engine", "选择引擎，确认能被识别", "「引擎」显示你要使用的客户端。只需跟着对应的那一项操作，然后继续下一节。",
            "点左侧「模型与推理」，在「当前引擎」下展开「引擎」。这里控制所有已接入聊天的后续消息，切换不会把某个聊天的额外权限带给其他聊天。",
            "DeepSeek Harness 用户选「DeepSeek Harness」。使用 DSH Desktop 时先启动并登录，再点「重新检测本机引擎」。找不到时，展开「高级设置」，点「选择引擎程序」，选安装目录里的 DSH Desktop.exe。",
            "Codex 用户先在客户端完成登录，选「Codex」后重新检测。若仍未发现，在「高级设置」里选择实际的 Codex 程序，别选下载的安装包或快捷方式。",
            "豆包用户选豆包 Windows 客户端。展开左侧会话栏，确保能看到新对话入口，输入框空白。普通对话模式与工作任务模型在下一节分别设置。",
            "WorkBuddy 用户选 WorkBuddy 客户端，展开主窗口，确认最近任务列表和新建任务输入框可以使用。已有输入请先自行保存。要接群聊或普通私聊，请改选支持该场景的引擎。",
            "豆包和 WorkBuddy 通过桌面客户端工作，不显示上面两个引擎的程序路径设置。若显示未检测到，先打开相应客户端，再点「重新检测本机引擎」。"),

        new Lesson("engine", "设置模型、推理和文件权限", "点击「保存」后，页面显示「已保存，下次对话时使用」。先试聊，再修改高级选项。",
            "在「模型与推理」点「刷新模型与推理」。等待列表刷新，期间不要在桌面引擎中切换任务。首次使用可让模型跟随客户端默认值。",
            "选择「模型」和「推理程度」。想先验证速度可选较低的档位。Codex 没有指定时默认使用低档。可选项取决于客户端和账号。",
            "使用豆包时，「豆包普通对话模式」先选「跟随豆包客户端」。下面的「豆包工作任务模型」和「豆包工作推理强度」用于工作任务，改动它们不会替你更换普通对话模式。",
            "在「工作区」或「附件与成果工作区」保留专用目录，或点「选择目录」新建一个空文件夹。别选整个磁盘、桌面、微信数据目录或包含密钥的项目。",
            "DSH 和 Codex 的「主人工作区权限」建议先选「只读查阅」。确实需要生成或修改工作区文件时，再切换为「允许在工作区编辑」。桌面引擎还受各自客户端权限控制。",
            "点「保存」。离开页面前先看保存提示。仅刷新或选中一项并不代表已保存。"),

        new Lesson("home", "用本机试聊验证模型", "两条回复都出现在工作台，第二条能接上第一条。这里不会向微信发送消息，但可能使用模型额度。",
            "点左侧「工作台」，找到「本机试聊」。如果窗口较小，向下滚动到输入框。这个测试无需先启动微信桥接。",
            "输入「记住代号蓝鲸，只回复收到」，点「发送」。等到模型回答后再继续。豆包或 WorkBuddy 可能切到前台，请暂时不要打字。",
            "接着发送「刚才的代号是什么」。回答中应出现「蓝鲸」。这是本机试聊的上下文，不会复制到你的群聊或私聊。",
            "若没有回复，先在原客户端手动测试。再回「模型与推理」核对保存的引擎、模型、工作区，最后到「诊断」点「重新自检」。此时先不用排查微信。",
            "若只想在电脑上使用，可以停在本节。准备接微信时先读下一节，尤其注意选账号可能启动桥接。"),

        new Lesson("wechat", "选择微信账号，核验窗口", "「当前选择」与目标账号一致，桥接运行中，登录账号下显示「已核验账号窗口 · UIA 可用」。",
            "注意，首次点选账号会尝试启动桥接，切换账号会尝试重启桥接。旧用户先检查原来接入的会话，必要时暂停。只在愿意让程序接收消息时继续。",
            "打开「微信桥接」，在「登录账号」点「刷新账号」。有账号按钮只表示电脑上有对应数据，不能证明它当前已登录。对照昵称和账号标识，别凭列表顺序选择。",
            "点对应账号，核对「当前选择」。如果已经选中且显示「已停止」，点「启动桥接」。若已在启动中，请等待状态变化，不要连续点击。",
            "UIA 指 Windows 界面自动化。它让程序核对聊天列表、收件人和输入框。将电脑版微信切到「文件传输助手」，确保窗口已展开、输入框为空，回到 WeBridge 点「UIA 自检」。",
            "若显示等待开放聊天控件，保持登录，收到新消息后再检查。若账号不对或出现安全警告，先停止桥接。不要靠重复发送测试来判断账号是否正确。"),

        new Lesson("tasks", "只给文件传输助手发一条测试", "在微信「文件传输助手」看到带编号的测试文字，发送任务也显示已确认。此步骤只验证微信发送，不调用 AI。",
            "先在微信打开「文件传输助手」。检查输入框没有文字、图片或待发文件，保存好其他未完成的操作。确认 WeBridge 顶部桥接状态为运行中。",
            "点左侧「发送任务」→「测试文件传输助手」。再次核对当前账号和弹窗中的发送对象，再点「是」。这会真实发送一条带随机编号的文字。",
            "暂时别切换微信聊天、复制内容或按回车。等程序核对目标、输入并提交，然后点「刷新」。切回微信，按编号核对发出记录。",
            "若显示「待核对」，先看微信里是否已经有这条文字，再看输入框有没有草稿。展开「处理过程与耗时」查看卡在哪一步。不要立刻重试，以免重复发送。",
            "本机试聊成功但本项失败时，排查微信窗口和桌面权限。本项成功但本机试聊失败时，回第 2 至 4 节检查引擎。"),

        new Lesson("wechat", "接入第一条私聊", "「已接入」出现正确的私聊，收到对方的新消息后，微信中能看到一条对应回复。",
            "先征得测试联系人的同意。在「微信桥接 → 接入一个聊天」的「搜索联系人或群名」输入备注名或昵称的一部分。候选来自当前账号的微信聊天列表。",
            "展开「选择聊天」，确认前缀是「私聊」且姓名正确。重名时先在微信中核实身份。只输入搜索词还没有选中聊天。",
            "普通私聊先保留默认聊天与看图，暂不开放附件、联网搜索或资料库。点「接入聊天」后向下找到「已接入」。私聊会自动回复，无需 @。",
            "WorkBuddy 用户应接入自己掌控的另一微信号，并按下一节完成主人绑定后再测。普通私聊不会提交 WorkBuddy 任务。",
            "请对方从另一账号发「请只回复测试收到」。在「发送任务」检查最新一轮，再到微信核对。自己从桥接账号发出的文字不能代替对方来信。",
            "只想停掉这个聊天时，到「已接入」找到它并点「暂停」。需要再次接收时点「恢复」。要停止全部收发，点「停止桥接」。"),

        new Lesson("wechat", "可选 · 绑定主人与审批", "「当前主人」显示你本人控制的联系人，并且这条私聊已接入。无需远程操作电脑时，可跳过本节。",
            "分清两个身份。登录账号是运行自动回复的微信，主人是从另一微信账号发指令、接收审批的联系人。主人权限高，不要绑定群聊、陌生人或多人共用的账号。",
            "先按上一节接入自己的私聊。打开同页「主人与微信审批」，在「搜索联系人」输入本人的备注名，再从「主人微信」下拉列表选中准确的联系人。",
            "核对联系人后点「绑定主人」，看「当前主人」是否更新。接入私聊和绑定主人是两个独立操作，切换微信账号后请重新核对。",
            "先从主人账号发一个无敏感信息的简短问题。遇到权限申请，请逐项核对请求来源、操作、路径及编号。确认无误才按提示回复「同意 编号」，将编号换成消息里的实际数字。",
            "不认识的请求请拒绝，不要复制群友提供的批准指令。发错对象时先「停止桥接」，点「解除绑定」，再核对「已接入」中的范围。"),

        new Lesson("wechat", "可选 · 群聊只在被 @ 时回复", "测试群里，普通闲聊不触发回复。用微信真实 @ 桥接账号并提问后，能收到对应回复。",
            "先向群成员说明用途并取得必要授权。选一个小范围的测试群，确认所选引擎支持普通群聊。WorkBuddy 目前请改用主人私聊。",
            "在「接入一个聊天」搜索群名，展开「选择聊天」，核对「群聊」前缀。将「群聊回复方式」设为「被 @ 时回复」，再点「接入聊天」。",
            "在「已接入」检查该群自己的回复方式。如果群已经接入，直接在这里调整。选「收到消息就回复」会扩大触发范围，容易打扰群成员。",
            "请一位群成员先发一句普通聊天，再从微信的 @ 列表点选桥接账号，并在同一条消息中提问。手打昵称不一定会产生真正的 @。",
            "单独 @ 后，默认等待同一人接下来的 15 秒。需要调整时到「回复偏好」修改「单独 @ 后等待」，点「保存回复偏好」。同群不同成员共用一段对话，不要在群中输入私人信息。",
            "暂不勾选保留未 @ 的群消息、补录来信或文件归档。文件归档开启后，没被 @ 的普通文件也可能被保存。"),

        new Lesson("wechat", "附件、联网和资料库怎么选", "在「已接入」逐条复核，确认每个聊天只拥有需要的能力。资料库里只放允许该聊天取用的文件。",
            "在「已接入」找到具体聊天。只需要聊天与看图时，保持默认。以下几项可以分别开启，并不要求全部勾选。主人私聊已含附件权限，搜索跟随所选引擎。",
            "要处理该聊天发来的 PDF、Word 等文件，勾选「处理附件 · 读取与回传」。对方发送一份无隐私的测试文件，等微信接收完成，再问「这份文件的标题是什么」。",
            "要拿到修改后的文件，直接提出格式和交付要求，例如「把这份 Word 的第一段润色，另存为 Word 发给我」。确认微信出现新的文件气泡，再检查文件内容。只读工作区可能不允许写入。",
            "WorkBuddy 主人私聊也可先提问后紧接着发送附件。APK、ZIP 可以预览目录和部分文本，不代表可以读取全部二进制内容、安装软件或执行程序。",
            "需要查询公开信息时才勾选「联网搜索 · DSH / 豆包」。豆包还取决于当前客户端模式。此选项不会让其他人获得电脑文件权限。",
            "要让 DSH 或 Codex 在指定目录查资料，点「设置资料库」，选专用子文件夹，读完范围再确认，核对「检索资料库」选项。撤销时点「移除资料库」。群文件归档是将收到的文件存到本机，方向不同。"),

        new Lesson("persona", "设置人设与回复习惯", "保存后，工作台显示正确的助理名称。在本机试聊用同一句话比较语气，再决定是否接入更多聊天。",
            "打开「人设」，先选预设或在表单中填写名字，再描述性格、背景和说话方式。例如「先用两句话回答，必要时再列步骤」。",
            "用完整自定义提示词时，填写完整内容再保存。不要在提示词里放密钥、账号口令或个人联系方式。人设只描述回复风格，不能替代工具权限设置。",
            "点「保存人设」，看到保存提示后再离开页面。回「工作台」核对当前助理，并在「本机试聊」提问测试。",
            "打开「微信桥接」，滚到底部「回复偏好」。同一人连发的消息默认等 1500 毫秒再合并。希望合并多条短句可以适当加长，希望更快可以缩短。",
            "「每条回复」控制气泡数量上限。私聊、群聊历史轮数影响新建会话带入的记录。改完点「保存回复偏好」，不要把历史轮数当成清空记忆的按钮。"),

        new Lesson("history", "核对任务与恢复上下文", "先确认微信里实际发出了什么，再决定是否需要重试。只重连有问题的那条聊天。",
            "在「发送任务」点「刷新」，根据聊天名和时间找到对应一轮。「只看异常」可以缩小范围。页面只展示当前账号最近 40 轮。",
            "展开「处理过程与耗时」。如果还在处理模型请求，先等这一轮完成。若已生成但微信未确认，检查目标聊天、输入框和实际气泡，避免二次发送。",
            "点「查看记录」，或在「聊天记录」上方下拉框选择对应私聊、群聊或本机试聊。每个聊天有独立的上下文，两个群不会共用同一个任务。",
            "若客户端原会话已被删除或无法恢复，先确认选择正确，再点「重连引擎会话」。下条消息会建立新的引擎会话，WeBridge 中已有的聊天记录和会话备注仍保留。",
            "不要为了重连点「清空此处聊天记录」。该操作会清除所选聊天在 WeBridge 中的历史，并开始新的引擎会话。"),

        new Lesson("voice", "可选 · 接收与发送语音", "先通过本机 WAV 测试和音色试听，再在取得同意的私聊里验证实际录音。只要文字聊天可以跳过。",
            "进入「语音 → 接收语音」，勾选「把微信语音转成文字」。选择服务商，按服务商要求填写地址、模型和密钥，设置时长上限。外部语音服务可能产生费用。",
            "点「保存识别设置」，再点「选 WAV 测试已保存设置」，使用一段不含隐私的清晰短语音。确认转写正确后再试微信来信。",
            "在「发送语音」勾选「允许语音回复」，选择服务、语音模型和音色。先把自动语音概率设为 0，避免普通聊天频繁切换语音。",
            "核对虚拟声卡和「微信发语音快捷键」。点「保存语音发送设置」再点「试听已保存音色」。能试听只表示合成成功，微信发送还需要录音设备和快捷键都正确。",
            "在测试私聊明确要求「请用语音回复你好」，检查微信收到的是语音且有声音。若录到环境声或没有声音，先关闭语音回复，检查设备选择。"),

        new Lesson("stickers", "可选 · 导入和发送表情包", "能在表情包库看到导入的图片，发送范围只包含你选中的聊天类型。",
            "打开「表情包」，在「表情包库」的「导入到分类」选已有分类或填写新名称。点「导入图片」，选几张可分享的图片。",
            "回到「发送设置」，勾选「启用表情包回复」。先只勾选「私聊」，确认效果合适再考虑群聊。",
            "选择「发送分类」，按需要调整「自动发送概率」。概率控制符合条件时的发送机会，不代表隔一段时间自动发一张。点「保存发送设置」。",
            "「收集已接入会话里缓存的表情包」会涉及其他人的内容，确认有权限再开。只想识别收到的表情，可在「微信桥接 → 回复偏好」单独设置。"),

        new Lesson("diagnostics", "排查问题、备份与更新", "报告问题时附上版本号、出错时间、所选引擎和排查结果。请先去掉账号、密钥、路径和聊天原文。",
            "打开「诊断」，点「重新自检」。看失败项目旁的具体原因。账号窗口失败时先核对账号，UIA 失败时再检查微信界面。展开「常见问题」可以搜索关键词。",
            "在「内核和桥接日志」勾选「仅异常」，按刚才出错的时间查看记录。排查前先保留现场，别急着清屏或重置。",
            "需要反馈时，保持「包含日志原文」未勾选，再点「导出日志」。分享前检查压缩包，即使是摘要也可能含敏感信息。不要直接发送整个数据目录。",
            "「备份记忆」用于保存会话备注。需要完整备份时，先点「数据目录」确认位置，停止桥接并退出程序，再把目录复制到自己保管的安全位置。",
            "左下角「检查更新」可以查看正式版。升级前等当前任务结束并保存设置。出现平台警告时，停止桥接并按微信官方提示处理，不要反复重试。")
    };

    private Window guideWindow;
    private Button guideButton;
    private int lastLesson;

    private Button GuideButton()
    {
        guideButton = Action("", ShowGuide);
        guideButton.Margin = new Thickness(8, 0, 0, 0);
        guideButton.Padding = new Thickness(11, 5, 11, 5);
        guideButton.Height = 34;
        var book = HeaderIcon("M9,4 Q6,1 1,2 V15 Q6,14 9,17 Q12,14 17,15 V2 Q12,1 9,4 V17");
        book.Height = book.Width = 15;
        guideButton.Content = Row(book, new Border { Width = 7 }, Label("使用教程", 13, true));
        guideButton.ToolTip = "查看逐步配置教程和免责声明";
        AutomationProperties.SetName(guideButton, "使用教程");
        return guideButton;
    }

    private void ShowGuide()
    {
        if (guideWindow != null)
        {
            guideWindow.WindowState = WindowState.Normal;
            guideWindow.Activate();
            return;
        }
        var area = SystemParameters.WorkArea;
        var window = new Window {
            Owner = this, ShowInTaskbar = false, Title = "WeBridge  ·  使用教程",
            Width = Math.Min(600, area.Width), Height = Math.Min(744, area.Height - 16),
            MinWidth = 456, MinHeight = 410, WindowStartupLocation = WindowStartupLocation.CenterOwner,
            Background = Brush("#F2F7F5"), FontFamily = FontFamily, FontSize = FontSize,
            Foreground = Brush("#192A2D"), UseLayoutRounding = true, Icon = Icon
        };
        window.Resources.MergedDictionaries.Add(Resources);
        window.Content = GuideView(window.Close);
        window.Closed += delegate { guideWindow = null; };
        guideWindow = window;
        window.Show();
    }

    private UIElement LessonView(Lesson lesson)
    {
        var content = Column(Label(lesson.Title, 21, true), Gap(14));
        for (int i = 0; i < lesson.Steps.Length; i++)
        {
            var number = Label((i + 1).ToString(), 12, true, "#0F665C");
            number.VerticalAlignment = VerticalAlignment.Center;
            number.TextAlignment = TextAlignment.Center;
            var badge = new Border { Child = number, Width = 24, Height = 24, CornerRadius = new CornerRadius(8),
                Background = Brush("#E2F2EB"), VerticalAlignment = VerticalAlignment.Top, Margin = new Thickness(0,0,10,0) };
            var line = new DockPanel { Margin = new Thickness(0,0,0,12) };
            DockPanel.SetDock(badge, Dock.Left);
            line.Children.Add(badge);
            line.Children.Add(HelpText(lesson.Steps[i], "#192A2D"));
            content.Children.Add(line);
        }
        content.Children.Add(Card(Column(Label("完成后检查", 13, true, "#0F665C"), Gap(3),
            HelpText(lesson.Check, "#235F55")), "#E2F2EB"));
        return content;
    }

    private UIElement GuideView(Action dismiss)
    {
        var contents = new ComboBox { MaxDropDownHeight = 480, MinHeight = 34 };
        AutomationProperties.SetName(contents, "教程目录");
        for (int i = 0; i < Lessons.Length; i++)
            contents.Items.Add((i + 1).ToString("00") + "    " + Lessons[i].Title);
        contents.Items.Add("附录    免责声明与使用风险");
        var scroll = new ScrollViewer { VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, Padding = new Thickness(0,0,9,0) };
        var count = Label("", 12, true, "#0F665C");
        var heading = new DockPanel();
        var review = Action("免责声明", delegate {
            contents.SelectedIndex = contents.SelectedIndex == Lessons.Length ? lastLesson : Lessons.Length;
        });
        review.Margin = new Thickness(8,0,0,0);
        DockPanel.SetDock(review, Dock.Right);
        heading.Children.Add(review);
        heading.Children.Add(Column(Label("使用教程", 18, true), Gap(3), count));
        var header = Column(heading, Gap(12), contents, Gap(14));
        var previous = Action("上一节", delegate { if (contents.SelectedIndex > 0) contents.SelectedIndex--; });
        var open = Action("", delegate {
            string page = Lessons[lastLesson].Page;
            dismiss();
            if (currentPage != page) Navigate(page);
            Activate();
        });
        var next = Action("下一节", delegate {
            if (contents.SelectedIndex == Lessons.Length) contents.SelectedIndex = lastLesson;
            else if (lastLesson + 1 == Lessons.Length) dismiss();
            else contents.SelectedIndex++;
        }, "AccentAction");
        next.Margin = new Thickness(0);
        var bar = new DockPanel();
        DockPanel.SetDock(next, Dock.Right);
        bar.Children.Add(next);
        bar.Children.Add(Row(previous, open));
        var footer = Column(Gap(12), bar);
        contents.SelectionChanged += delegate {
            int index = contents.SelectedIndex;
            if (index < 0) return;
            bool appendix = index == Lessons.Length;
            if (!appendix) lastLesson = index;
            count.Text = appendix ? "附录" : "第 " + (index + 1) + " 节  /  共 " + Lessons.Length + " 节";
            review.Content = appendix ? "返回教程" : "免责声明";
            previous.Visibility = open.Visibility = appendix ? Visibility.Collapsed : Visibility.Visible;
            previous.IsEnabled = index > 0;
            open.Content = "前往" + pages[Lessons[lastLesson].Page][0];
            next.Content = appendix ? "返回教程" : index == Lessons.Length - 1 ? "完成" : "下一节";
            scroll.Content = appendix ? Column(Label("免责声明与使用风险", 21, true), Gap(16), NoticeDetails())
                : LessonView(Lessons[index]);
            scroll.ScrollToTop();
        };
        contents.SelectedIndex = lastLesson;
        var body = new DockPanel { Margin = new Thickness(18) };
        DockPanel.SetDock(header, Dock.Top);
        DockPanel.SetDock(footer, Dock.Bottom);
        body.Children.Add(header);
        body.Children.Add(footer);
        body.Children.Add(new Border { Child = scroll, Background = Brush("#FFFFFF"), CornerRadius = new CornerRadius(14),
            Padding = new Thickness(17,15,5,8) });
        return body;
    }

    // The third field contains alternate terms used in support requests.
    private static readonly string[][] Questions = {
        new[] { "微信在桌面上，为什么 UIA 仍然是 ×？",
            "先到「微信桥接」核对当前选择与已登录的微信主窗口。保持两边都用普通权限运行，展开微信并点开一条聊天，清空或先保存输入框草稿。回到「诊断」点「UIA 自检」。账号窗口已核验也可能暂时读不到聊天控件，收到新消息后会再检查。仍失败时先暂停桥接，记录微信版本和检查详情。",
            "UIA UA UAA 控件 权限 窗口 微信看不见 读不到 红叉" },
        new[] { "找不到登录账号，或者同一个人出现好几个账号？",
            "账号列表可能包含以前登录留下的数据。先在桌面微信核对当前登录的账号，回「微信桥接」点「刷新账号」，按账号标识选择。只有昵称相同时不要猜。切换账号可能重启桥接，切换后重新核对主人和已接入列表。",
            "wxid 多开 账号不对 选错 切换" },
        new[] { "联系人或群聊搜索不到，选择框是灰色的？",
            "确认已经选中账号并启动桥接。候选来自当前账号的聊天列表。先在微信里打开该聊天，回到「接入一个聊天」，用备注或群名的一小段搜索，再展开「选择聊天」。列表仍未更新时，等当前任务完成后重启桥接。",
            "搜索不到 没有联系人 名单 空白 群名 下拉框" },
        new[] { "私聊发来消息，为什么没有回复？",
            "在「已接入」找到正确联系人，若显示已暂停就点「恢复」。请对方从另一个账号发一条新消息。在「发送任务」点「刷新」，没任务先查接入账号和触发条件，有任务则展开「处理过程与耗时」。WorkBuddy 仅支持主人私聊和本机试聊。",
            "不理我 不回复 没回复 收不到 监听 没反应 自动回复" },
        new[] { "群聊没 @ 也回复，或真的 @ 了却没反应？",
            "到「已接入」找到该群，确认选择「被 @ 时回复」。请从微信列表点选桥接账号，一条消息内同时写上问题。单独 @ 后同一人的下一句也可能触发。群内发言人共用会话，补录、记录和文件归档本身不会触发回复。WorkBuddy 不接普通群聊。",
            "群聊 乱回 抢答 艾特 @ 触发 回复方式" },
        new[] { "模型已有回答，微信为什么还没发出去？",
            "先查看「发送任务」。「已生成 · 待发送」说明模型已完成，仍要等待微信投递。展开聊天，保留自己的草稿并移到安全位置，核对账号和 UIA。等待期间不要操作鼠标或剪贴板。若没有新任务，先回「本机试聊」确认客户端的回答能被 WeBridge 读回。",
            "豆包 生成了 不发送 发不出 没发 粘贴 卡住 已生成 待发送" },
        new[] { "发送任务显示「待核对」，可以直接再发吗？",
            "不要立即重发。程序还不能确认是否成功，微信可能已经发出。到原聊天核对时间、文字或文件名，也检查输入框。确认未送达后再决定是否补发。点「只看异常」查看同一时段的其他任务。",
            "重复 消息回执 未确认 重发 重试" },
        new[] { "本机试聊成功，文件传输助手测试却失败？",
            "本机试聊只验证模型。文件传输助手只验证微信发送。确认桥接运行中，在微信打开文件传输助手，保存并移走草稿，再做 UIA 自检。正式测试只点一次，确认后会向自己的微信发送一条带编号的文字。",
            "自测 试发 微信发送 测试失败" },
        new[] { "DeepSeek Harness 或 Codex 提示未安装、未登录？",
            "打开引擎自己的客户端，手动发一条简单问题，确认账号和额度可用。回「模型与推理」点「重新检测本机引擎」。若未发现，展开「高级设置」选择实际的启动程序，刷新模型后点「保存」，再回「工作台」试聊。",
            "DSH DeepSeek 登录失败 找不到引擎 模型为空 检测不到" },
        new[] { "豆包或 WorkBuddy 窗口卡住，提示已有草稿？",
            "展开客户端，关闭遮挡的弹窗，确认侧栏和输入框可见。先保存自己写的内容，再留一个空白输入框。程序只会尝试清理与上次失败记录完全匹配的草稿。客户端提交期间不要复制、打字或切换任务。出现拒绝访问时检查两边权限是否一致。",
            "卡死 无法输入 最小化 拒绝访问 桌面 剪贴板" },
        new[] { "WorkBuddy 本机能用，接到微信却不提交？",
            "当前只向 WorkBuddy 提交本机试聊和主人私聊。检查「已接入」中有本人的私聊，「主人与微信审批」也绑定了同一人。普通私聊和群聊无法核验受限权限，不能靠打开附件权限解决。不要为此把其他人绑定成主人。",
            "WorkBody Work Buddy 主人 权限 受限" },
        new[] { "PDF、Word、APK 或 ZIP 附件读不到怎么办？",
            "先确认微信已接收完整文件，聊天中可见文件气泡。普通会话在「已接入」勾选「处理附件 · 读取与回传」。由同一个人在同一聊天发送原文件和具体问题。扫描件可能没有文字层，加密文件和超出读取范围的内容可能无法预览。APK、ZIP 只读查看目录和部分文本。",
            "DOC DOCX 文件看不了 文档 压缩包 识图 收不到附件" },
        new[] { "已经生成文件，微信只回了文字？",
            "在同一条聊天明确写出需要的格式和动作，例如「把修改后的 Word 发给我」。回传需要能确认文件属于本轮。存在多个候选、成果不完整或不能确认来源时，请看「发送任务」的说明。如果要的是输入原件，请说「把这个文件原样发给我」。",
            "发文件 回传 没发图片 生成图 发不出来 下载" },
        new[] { "切换聊天后不记得上一条，怎么恢复？",
            "先核对微信账号、聊天和所选引擎是否一致。每条私聊、每个群、本机试聊分别保留上下文。原客户端任务丢失时，在「聊天记录」选中对应会话，点「重连引擎会话」。这会在下一轮建立新会话，不保证恢复客户端已删除的内容。",
            "上下文 失忆 历史 记忆 新窗口 续聊 重连" },
        new[] { "回复很慢，或者连续几句话只回一次？",
            "先展开「发送任务 → 处理过程与耗时」。同一人连发默认等待 1500 毫秒合并，可在「微信桥接 → 回复偏好」缩短后保存。推理慢时试较低档位。若上一轮还在调用工具或等待主人审批，请先处理上一轮。",
            "延迟 排队 合并 高推理 超时" },
        new[] { "为什么切换引擎后还是不能联网或查电脑文件？",
            "引擎切换不修改每条聊天的权限。普通聊天的联网搜索选项适用于 DSH 和豆包，豆包还受客户端模式影响。检索资料库需要 DSH 或 Codex，并单独授权专用文件夹。不要用整个磁盘或个人目录当资料库。",
            "搜索工具 授权 资料库 权限" },
        new[] { "担心封号、发错消息或收到可疑审批怎么办？",
            "立即在工作台点「停止桥接」，检查微信已发内容和未发草稿。不要同意来源不明的申请。核对主人、工作区和已接入聊天，撤销不必要的权限。遇到平台警告请按微信官方提示处理。顶部「使用教程」可重看免责声明。",
            "账号安全 风控 限制登录 骚扰 误发 提示词注入" },
        new[] { "怎么导出诊断信息，避免泄露聊天内容？",
            "记下版本、出错时间和所选引擎。在本页点「重新自检」，从「仅异常」找到对应时间。保持「包含日志原文」未勾选再导出。分享前检查文件，遮盖账号、路径、密钥和聊天内容，不要发送整个数据目录。",
            "日志 报错 隐私 反馈" }
    };

    private static bool MatchesQuestion(string[] item, string query)
    {
        var haystack = String.Join(" ", item);
        return query.Split(new[] { ' ', '　' }, StringSplitOptions.RemoveEmptyEntries)
            .All(word => haystack.IndexOf(word, StringComparison.OrdinalIgnoreCase) >= 0);
    }

    private UIElement FrequentlyAskedQuestions()
    {
        var results = Column();
        var search = Editor("", false);
        search.MaxLength = 100;
        search.TextWrapping = TextWrapping.NoWrap;
        search.ToolTip = "可输入多个关键词，用空格分隔";
        AutomationProperties.SetName(search, "搜索常见问题");
        var tools = new DockPanel();
        var clear = Action("清空", delegate { search.Clear(); search.Focus(); });
        clear.Margin = new Thickness(8,0,0,0);
        DockPanel.SetDock(clear, Dock.Right);
        tools.Children.Add(clear);
        tools.Children.Add(search);
        var count = Label("", 12, false, "#52686B");
        var panel = new Expander {
            Foreground = Brush("#192A2D"),
            Header = Row(Label("常见问题", 16, true), new Border { Width = 14 },
                Label("微信收发、模型、附件与权限", 12, false, "#52686B")),
            Content = Column(Gap(12), Label("搜索问题或答案，例如 UIA、没回复、PDF、WorkBuddy", 12, false, "#52686B"),
                Gap(5), tools, Gap(8), count, Gap(6), results)
        };
        Action filter = delegate {
            results.Children.Clear();
            foreach (var item in Questions.Where(q => MatchesQuestion(q, search.Text)))
            {
                var answer = HelpText(item[1]);
                answer.Margin = new Thickness(25,5,8,7);
                results.Children.Add(new Expander { Header = Label(item[0], 13, true),
                    Foreground = Brush("#0F665C"), Content = answer, Margin = new Thickness(0,5,0,5) });
            }
            int found = results.Children.Count;
            count.Text = found == 0 ? "未找到匹配项。请缩短关键词，或查看下方的自检项目和日志。" :
                "找到 " + found + " 个问题，点击标题查看处理步骤。";
        };
        panel.Expanded += delegate(object sender, RoutedEventArgs e) {
            if (e.OriginalSource == panel && results.Children.Count == 0) filter();
        };
        search.TextChanged += delegate { filter(); };
        var card = Card(panel);
        card.Padding = new Thickness(16,13,16,13);
        return card;
    }

    private static IEnumerable<T> HelpControls<T>(DependencyObject root) where T : DependencyObject
    {
        if (root is T) yield return (T)root;
        foreach (var child in LogicalTreeHelper.GetChildren(root).OfType<DependencyObject>())
            foreach (var found in HelpControls<T>(child)) yield return found;
    }

    private void VerifyOnboarding()
    {
        if (guideButton == null || AutomationProperties.GetName(guideButton) != "使用教程")
            throw new InvalidDataException("缺少顶部教程入口。");
        string path = Path.Combine(Path.GetTempPath(), "WeBridge-ack-" + Guid.NewGuid().ToString("N") + ".txt");
        try
        {
            if (HasAcknowledgedNotice(path)) throw new InvalidDataException("新用户未显示风险提示。");
            File.WriteAllText(path, "outdated");
            if (HasAcknowledgedNotice(path) || !RememberNotice(path) || !HasAcknowledgedNotice(path))
                throw new InvalidDataException("无法更新或读取风险确认记录。");
        }
        finally { if (File.Exists(path)) File.Delete(path); }
        bool entered = false, exited = false, writable = false;
        var notice = NoticeView(delegate { return writable; }, delegate { entered = true; }, delegate { exited = true; });
        var check = HelpControls<CheckBox>(notice).Single();
        var buttons = HelpControls<Button>(notice).ToArray();
        var accept = buttons.Single(b => Equals(b.Content, "同意并进入"));
        var decline = buttons.Single(b => Equals(b.Content, "不同意，退出"));
        if (accept.IsEnabled || check.IsChecked != false) throw new InvalidDataException("不能默认同意声明。");
        decline.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        if (!exited || entered) throw new InvalidDataException("退出未阻止进入工作台。");
        check.IsChecked = true;
        if (!accept.IsEnabled) throw new InvalidDataException("无法确认声明。");
        accept.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        if (entered) throw new InvalidDataException("确认记录写入失败仍进入工作台。");
        writable = true;
        accept.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        if (!entered) throw new InvalidDataException("未能进入工作台。");

        var guide = GuideView(delegate { });
        var menu = HelpControls<ComboBox>(guide).Single();
        for (int i = 0; i <= Lessons.Length; ++i)
        {
            menu.SelectedIndex = i;
            if (i < Lessons.Length && (!pages.ContainsKey(Lessons[i].Page) || lastLesson != i))
                throw new InvalidDataException("教程跳转有误。");
        }
        lastLesson = 0;
        var faq = (Expander)((Border)FrequentlyAskedQuestions()).Child;
        faq.IsExpanded = true;
        var search = HelpControls<TextBox>(faq).Single();
        if (HelpControls<Expander>(faq).Count() != Questions.Length + 1)
            throw new InvalidDataException("常见问题列表不完整。");
        search.Text = "pdf 附件";
        int found = HelpControls<Expander>(faq).Count() - 1;
        if (found <= 0 || found >= Questions.Length) throw new InvalidDataException("常见问题搜索结果异常。");
        search.Text = "no-match-test";
        if (HelpControls<Expander>(faq).Count() != 1) throw new InvalidDataException("常见问题残留过期结果。");
    }
}
