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

    private Window guideWindow;
    private Button guideButton;
    private Expander faqPanel;

    private Button GuideButton()
    {
        guideButton = Action("", ShowGuide);
        guideButton.Margin = new Thickness(8, 0, 0, 0);
        guideButton.Padding = new Thickness(11, 5, 11, 5);
        guideButton.Height = 34;
        var book = HeaderIcon("M9,4 Q6,1 1,2 V15 Q6,14 9,17 Q12,14 17,15 V2 Q12,1 9,4 V17");
        book.Height = book.Width = 15;
        guideButton.Content = Row(book, new Border { Width = 7 }, Label("使用教程", 13, true));
        guideButton.ToolTip = "快速设置、详细教程和免责声明";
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
            Width = Math.Min(560, area.Width), Height = Math.Min(676, area.Height - 16),
            MinWidth = 396, MinHeight = 360, WindowStartupLocation = WindowStartupLocation.CenterOwner,
            Background = Brush("#F2F7F5"), FontFamily = FontFamily, FontSize = FontSize,
            Foreground = Brush("#192A2D"), UseLayoutRounding = true, Icon = Icon
        };
        window.Resources.MergedDictionaries.Add(Resources);
        window.Content = GuideView(window.Close);
        window.Closed += delegate { guideWindow = null; };
        guideWindow = window;
        window.Show();
    }

    private UIElement QuickStep(string number, string title, string detail)
    {
        var digit = Label(number, 14, true, "#0F665C");
        digit.VerticalAlignment = VerticalAlignment.Center;
        digit.TextAlignment = TextAlignment.Center;
        var badge = new Border { Child = digit, Width = 30, Height = 30, CornerRadius = new CornerRadius(10),
            Background = Brush("#E2F2EB"), VerticalAlignment = VerticalAlignment.Top, Margin = new Thickness(0,2,13,0) };
        var line = new DockPanel();
        DockPanel.SetDock(badge, Dock.Left);
        line.Children.Add(badge);
        line.Children.Add(Column(Label(title, 15, true), Gap(4), HelpText(detail)));
        return line;
    }

    private UIElement ManualView()
    {
        var chapters = new List<StackPanel>();
        var topics = new ComboBox { MaxDropDownHeight = 340 };
        AutomationProperties.SetName(topics, "详细教程目录");
        var article = new ScrollViewer { VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled, Padding = new Thickness(0,0,8,0) };
        using (var stream = typeof(WorkspaceWindow).Assembly.GetManifestResourceStream("WeBridge.UserGuide"))
        using (var reader = new StreamReader(stream, Encoding.UTF8))
        {
            string line;
            while ((line = reader.ReadLine()) != null)
            {
                line = line.Trim();
                if (line.StartsWith("## "))
                {
                    topics.Items.Add(line.Substring(3));
                    chapters.Add(Column());
                    continue;
                }
                if (chapters.Count == 0 || line.Length == 0) continue;
                var chapter = chapters[chapters.Count - 1];
                if (line.StartsWith("**检查结果**"))
                    chapter.Children.Add(Card(HelpText(line.Replace("**", ""), "#235F55"), "#E2F2EB"));
                else
                {
                    chapter.Children.Add(HelpText(line, "#192A2D"));
                    chapter.Children.Add(Gap(12));
                }
            }
        }
        topics.SelectionChanged += delegate {
            if (topics.SelectedIndex < 0) return;
            article.Content = chapters[topics.SelectedIndex];
            article.ScrollToTop();
        };
        if (chapters.Count == 0) throw new InvalidDataException("详细教程没有可用的章节。");
        topics.SelectedIndex = 0;
        var heading = Column(Label("详细教程", 21, true), Gap(8), topics, Gap(14));
        DockPanel.SetDock(heading, Dock.Top);
        var body = new DockPanel();
        body.Children.Add(heading);
        body.Children.Add(article);
        return body;
    }

    private UIElement GuideView(Action dismiss)
    {
        var scroll = new ScrollViewer { VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled };
        var steps = Card(Column(
            QuickStep("1", "选择 AI", "跟着对应客户端的示意图登录，打开空白对话。"),
            Gap(10), QuickStep("2", "连接微信", "电脑登录负责回复的小号，对照聊天列表选对账号。"),
            Gap(10), QuickStep("3", "绑定主人", "选择自己的日常号，绑定后从手机发一句“你好”。"),
            Gap(10), QuickStep("4", "设置人设", "选说话风格，把助手名字填成回复小号的微信昵称。"),
            Gap(10), QuickStep("5", "接入聊天", "先给群取个好搜的名字，再单独设置回复方式和权限。")));
        steps.Padding = new Thickness(16,12,16,12);
        steps.Margin = new Thickness(0,0,0,10);
        var focus = Card(Column(Label("自动操作会抢焦点", 14, true, "#9C4542"), Gap(4),
            HelpText("微信、豆包或 WorkBuddy 可能切到前台并自动输入。请先停下打字、复制和切窗。要用电脑时，点「停止桥接」并等操作结束。最小化不会暂停。", "#192A2D")), "#FFFFFF");
        focus.Padding = new Thickness(16,12,16,12);
        focus.Margin = new Thickness(0);
        scroll.Content = Column(Label("让微信自动回复", 23, true), Gap(5),
            HelpText("主人模式需要两个微信号。只有一个号时，先用「工作台 → 本机试聊」。"), Gap(14), steps, focus);
        var start = Action("带我设置", delegate { dismiss(); BeginGuide(); }, "AccentAction");
        start.Margin = new Thickness(0);
        start.MinHeight = 40;
        var body = new DockPanel();
        var container = new Grid { Margin = new Thickness(22,18,22,10) };
        container.Children.Add(body);
        Action<UIElement> read = delegate(UIElement page) {
            var reader = new DockPanel();
            var back = Action("返回快速上手", delegate {
                container.Children.Remove(reader);
                body.Visibility = Visibility.Visible;
            });
            back.Margin = new Thickness(0,10,0,4);
            DockPanel.SetDock(back, Dock.Bottom);
            reader.Children.Add(back);
            reader.Children.Add(page);
            body.Visibility = Visibility.Collapsed;
            container.Children.Add(reader);
            back.Focus();
        };
        var manual = Action("详细教程", delegate { read(ManualView()); });
        manual.Margin = new Thickness(0,8,0,0);
        manual.MinHeight = 36;
        var faq = Action("常见问题", delegate {
            dismiss();
            if (currentPage != "diagnostics") Navigate("diagnostics");
            if (currentPage == "diagnostics" && faqPanel != null)
            {
                faqPanel.IsExpanded = true;
                faqPanel.BringIntoView(new Rect(0, 0, 1, 110));
            }
        });
        var review = Action("免责声明", delegate {
            read(new ScrollViewer { Content = Column(Label("免责声明与使用风险", 20, true), Gap(16), NoticeDetails()),
                VerticalScrollBarVisibility = ScrollBarVisibility.Auto, HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled });
        });
        var links = Row(faq, review);
        links.HorizontalAlignment = HorizontalAlignment.Center;
        foreach (var button in new[] { faq, review })
        {
            button.Background = button.BorderBrush = Brushes.Transparent;
            button.Foreground = Brush("#52686B");
            button.Margin = new Thickness(2,0,2,0);
        }
        var footer = Column(Gap(12), start, manual, Gap(4), links);
        DockPanel.SetDock(footer, Dock.Bottom);
        body.Children.Add(footer);
        body.Children.Add(scroll);
        return container;
    }


    private bool IsGuideContact(Dictionary<string, object> contact)
    {
        string id = Text(contact, "wxid");
        return id.Length > 0 && id != SelectedAccountId && id != "filehelper" &&
               !id.EndsWith("@chatroom") && !Object.Equals(Value(contact, "isGroup"), true);
    }

    private bool HasOwnerChat()
    {
        string id = Text(CurrentApprover(), "id");
        return id.Length > 0 && AccountRoutes().Any(row => Text(row, "id") == id &&
            !Object.Equals(Value(row, "enabled"), false));
    }

    private string BindGuideOwner(string account, string id)
    {
        if (account.Length == 0 || account != SelectedAccountId || bridgeState != "running")
            return "微信账号或连接已变化，请重新选择。";
        var contact = contacts.FirstOrDefault(row => Text(row, "wxid") == id);
        if (contact == null || !IsGuideContact(contact)) return "请选择本人控制的另一个微信号。";
        string existing = Text(CurrentApprover(), "id", Text(settings, "ownerContactId"));
        if (existing.Length > 0 && existing != id)
            return "已设置其他主人。要更换，请退出引导，前往「微信桥接 → 主人与审批」。";
        var rows = Routes();
        var route = rows.FirstOrDefault(row => Text(row, "id") == id && Text(row, "account", account) == account);
        if (route != null && Object.Equals(Value(route, "enabled"), false))
            return "这条私聊已暂停。请先退出引导，在「已接入」中恢复后再绑定。";
        string name = ContactName(contact);
        if (route == null)
            rows.Add(Record("id", id, "name", name, "account", account, "enabled", true, "capability", "chat", "mode", "auto"));
        return SaveOwnerContact(account, id, name, rows) ? "" : "无法保存主人和私聊设置，请检查数据目录权限。";
    }


    // The third field contains alternate terms used in support requests.
    private static readonly string[][] Questions = {
        new[] { "为什么微信会自己抢焦点，打字跑到聊天框里？",
            "自动发送会把微信切到前台，豆包或 WorkBuddy 也可能切换窗口。先暂停打字和复制，等当前操作结束。要继续用电脑，点「工作台 → 停止桥接」并确认已停止。怀疑误发时，先看原聊天的已发气泡和草稿，再查「发送任务」。",
            "抢鼠标 抢键盘 乱跳 抢窗口 误发 焦点 打游戏" },
        new[] { "微信在桌面上，为什么 UIA 仍然是 ×？",
            "先到「微信桥接」核对当前选择与已登录的微信主窗口。保持两边都用普通权限运行，展开微信并点开一条聊天，清空或先保存输入框草稿。回到「诊断」点「UIA 自检」。账号窗口已核验也可能暂时读不到聊天控件，收到新消息后会再检查。仍失败时先暂停桥接，记录微信版本和检查详情。",
            "UIA UA UAA 控件 权限 窗口 微信看不见 读不到 红叉" },
        new[] { "找不到登录账号，或者同一个人出现好几个账号？",
            "账号列表可能包含以前登录留下的数据。先在桌面微信核对当前登录的账号，到「微信桥接 → 管理账号」点「刷新账号」，按账号标识选择。只有昵称相同时不要猜。切换账号可能重启桥接，切换后重新核对主人和已接入列表。",
            "wxid 多开 账号不对 选错 切换" },
        new[] { "联系人或群聊搜索不到，选择框是灰色的？",
            "确认已经选中账号并启动桥接。候选来自当前账号的聊天列表。先在微信里打开该聊天，回到「接入一个聊天」，用备注或群名的一小段搜索，再展开「选择聊天」。列表仍未更新时，等当前任务完成后重启桥接。",
            "搜索不到 没有联系人 名单 空白 群名 下拉框" },
        new[] { "私聊发来消息，为什么没有回复？",
            "在「已接入」找到正确联系人，若显示已暂停就点「恢复」。请对方从另一个账号发一条新消息。在「发送任务」点「刷新」，没任务先查接入账号和触发条件，有任务则展开「处理过程与耗时」。",
            "不理我 不回复 没回复 收不到 监听 没反应 自动回复" },
        new[] { "助手名字填微信昵称还是微信号？群名要改吗？",
            "请填电脑上负责回复的微信昵称，别填主人昵称、微信号或 wxid。选了大肥鱼也可以改名，预设风格不变。如果群还叫「群聊」，在微信打开群右上角「… → 群聊名称」改成好搜索的名字，再回到 WeBridge 核对。群名和助手名字是两个设置。",
            "默认群名 未命名 名字 昵称 微信 ID 大肥鱼 人设" },
        new[] { "群聊没 @ 也回复，或真的 @ 了却没反应？",
            "点「已接入」中该群的「设置」，确认选择「仅被 @ 时回复」。请从微信列表点选桥接账号，一条消息内同时写上问题。单独 @ 后同一人的下一句也可能触发。群内发言人共用会话，补录、记录和文件归档本身不会触发回复。",
            "群聊 乱回 抢答 艾特 @ 触发 回复方式" },
        new[] { "模型已有回答，微信为什么还没发出去？",
            "先查看「发送任务」。「已生成 · 待发送」说明模型已完成，仍要等待微信投递。展开聊天，保留自己的草稿并移到安全位置，核对账号和 UIA。等待期间不要操作鼠标或剪贴板。若没有新任务，先回「本机试聊」确认客户端的回答能被 WeBridge 读回。",
            "豆包 生成了 不发送 发不出 没发 粘贴 卡住 已生成 待发送" },
        new[] { "发送任务显示「待核对」，可以直接再发吗？",
            "不要立即重发。程序还不能确认是否成功，微信可能已经发出。到原聊天核对时间、文字或文件名，也检查输入框。确认未送达后再决定是否补发。点「只看异常」查看同一时段的其他任务。",
            "重复 消息回执 未确认 重发 重试" },
        new[] { "给某个群或群友设了概率，为什么没有生效？",
            "新群先在「接入一个聊天」里选群，点「高级设置 → 群成员」。应用设置后还要点「接入聊天」。老群在「已接入」中点群名或「设置」修改。成员概率只影响普通插话，想完全屏蔽某人请选择「不回复此成员」。",
            "群聊行为 插话 概率 群成员 频率 0% 100% 接话 冷场" },
        new[] { "本机试聊成功，文件传输助手测试却失败？",
            "本机试聊只验证模型。文件传输助手只验证微信发送。确认桥接运行中，在微信打开文件传输助手，保存并移走草稿，再做 UIA 自检。正式测试只点一次，确认后会向自己的微信发送一条带编号的文字。",
            "自测 试发 微信发送 测试失败" },
        new[] { "群里的主人怎样申请电脑任务？",
            "先绑定并接入主人私聊。点群聊的「设置 → 群成员」，核对成员标识，勾选本群主人，再打开「允许申请电脑任务」并保存。在群里用微信 @ 机器人，紧接着写「电脑任务：查看进程数量」。由绑定主人在私聊核对全文，单独回复「确认任务」加空格和 8 位编号，结果只回该私聊。申请两分钟失效，关闭开关可撤销资格。",
            "群内主人 电脑任务 申请 操作电脑 操控 权限 私聊 确认任务 编号" },
        new[] { "DeepSeek Harness 或 Codex 提示未安装、未登录？",
            "打开引擎自己的客户端，手动发一条简单问题，确认账号和额度可用。回「模型与推理」点「重新检测本机引擎」。若未发现，展开「高级设置」选择实际的启动程序，刷新模型后点「保存」，再回「工作台」试聊。",
            "DSH DeepSeek 登录失败 找不到引擎 模型为空 检测不到" },
        new[] { "豆包或 WorkBuddy 窗口卡住，提示已有草稿？",
            "展开客户端，关闭遮挡的弹窗，确认侧栏和输入框可见。先保存自己写的内容，再留一个空白输入框。程序只会尝试清理与上次失败记录完全匹配的草稿。客户端提交期间不要复制、打字或切换任务。出现拒绝访问时检查两边权限是否一致。",
            "卡死 无法输入 最小化 拒绝访问 桌面 剪贴板" },
        new[] { "WorkBuddy 本机能用，接到微信却不提交？",
            "普通私聊和群聊用问答模式。打开 WorkBuddy 的「新建任务」，留空分组、专家和附件。检查「更多操作 → 模式」里是否有「仅问答」，部分版本提供「快速问答」。无法核验时会停止，不会转交自主工作。不要把其他人绑定成主人。",
            "WorkBody Work Buddy 主人 权限 受限" },
        new[] { "PDF、Word、APK 或 ZIP 附件读不到怎么办？",
            "先确认微信已接收完整文件，聊天中可见文件气泡。普通会话在「已接入」选「助手模式」，勾选「处理附件 · 读取与回传」。由同一个人在同一聊天发送原文件和具体问题。扫描件可能没有文字层，加密文件和超出读取范围的内容可能无法预览。APK、ZIP 只读查看目录和部分文本。",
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
            "引擎切换不修改每条聊天的权限。普通聊天的联网搜索选项适用于 DSH 和豆包，豆包还受客户端模式影响。四个引擎都需要单独授权专用文件夹才能查资料库。不要用整个磁盘或个人目录当资料库。",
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
        faqPanel = panel;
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

        bool dismissed = false;
        var guide = GuideView(delegate { dismissed = true; });
        var links = HelpControls<Button>(guide).ToArray();
        Action back = delegate {
            HelpControls<Button>(guide).Single(b => Equals(b.Content, "返回快速上手")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        };
        links.Single(b => Equals(b.Content, "详细教程")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        var topics = HelpControls<ComboBox>(guide).Single();
        if (topics.Items.Count < 15) throw new InvalidDataException("详细教程内容不完整。");
        for (int i = 0; i < topics.Items.Count; i++) topics.SelectedIndex = i;
        back();
        links.Single(b => Equals(b.Content, "免责声明")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        back();
        links.Single(b => Equals(b.Content, "带我设置")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        if (!dismissed || !guiding || currentPage != "engine" || guideStep != GuideStep.Engine)
            throw new InvalidDataException("未能开始快速上手。");
        Action<string> click = delegate(string name) {
            HelpControls<Button>(viewport).Single(b => Equals(b.Content, name)).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        };
        foreach (string id in new[] { "deepseek","codex","doubao","workbuddy" })
        {
            Pick(enginePicker,id);
            click("收到回复");
            click(id == "workbuddy" ? "空白任务" : "空白对话");
            if (settings.ContainsKey("engine")) throw new InvalidDataException("预览不应写入引擎设置。");
        }
        GuideTo(GuideStep.Wechat);
        click("登录确认");
        click("聊天主窗口");
        click("回到 WeBridge");
        if (guideStep != GuideStep.Wechat) throw new InvalidDataException("账号指引缺失。");
        settings["wechatAccount"] = "wxid_guide_abcd";
        bridgeState = "running";
        if (!NeedsGroupName("test@chatroom","群聊（3）") || !NeedsGroupName("test@chatroom","群聊") ||
            !NeedsGroupName("test@chatroom","test@chatroom") || NeedsGroupName("test@chatroom","周末群聊") ||
            NeedsGroupName("friend","群聊")) throw new InvalidDataException("默认群名识别异常。");
        settings["savedPersonas"] = new[] { Record("label","自存示例","name","示例","promptMode","custom","fullPrompt","自定义测试") };
        contacts.Add(Record("wxid", "wxid_test", "name", "本人"));
        contacts.Add(Record("wxid", "test@chatroom", "name", "测试群"));
        contacts.Add(Record("wxid", "filehelper", "name", "文件传输助手"));
        contacts.Add(Record("wxid", "wxid_guide", "name", "回复账号"));
        foreach (var engine in new[] { "deepseek", "codex", "doubao", "workbuddy" })
        {
            settings["engine"] = engine;
            GuideTo(GuideStep.Owner);
            click("核对身份");
            var bind = HelpControls<Button>(viewport).Single(b => Equals(b.Content, "绑定主人并接入私聊"));
            var confirmation = HelpControls<CheckBox>(viewport).Single();
            if (bind.IsEnabled || contactPicker.Items.Count != 1 || guideStep != GuideStep.Owner)
                throw new InvalidDataException("主人选择范围或初始状态错误。");
            contactPicker.SelectedIndex = 0;
            if (bind.IsEnabled) throw new InvalidDataException("未经身份确认即可绑定。");
            confirmation.IsChecked = true;
            if (!bind.IsEnabled) throw new InvalidDataException("确认后未启用绑定按钮。");
            contactPicker.SelectedIndex = -1;
            if (bind.IsEnabled || confirmation.IsChecked == true) throw new InvalidDataException("选择变化后必须重新确认。");
            settings["approvalContact"] = Record("account","wxid_guide","id","wxid_test","name","本人");
            settings["routes"] = new[] { Record("account","wxid_guide","id","wxid_test") };
            GuideTo(GuideStep.Owner);
            click("继续设置人设");
            var presets = HelpControls<ComboBox>(viewport).Single();
            var names = presets.Items.Cast<string>().ToList();
            var editor = HelpControls<TextBox>(viewport).Single();
            if (names.Count != BuiltInPersonas().Count + 2 || !names.Last().Contains("自存示例"))
                throw new InvalidDataException("人设引导缺少预设。");
            if (new[] { "白璃", "大肥鱼", "鲸鲸标准版", "宅女鲸鲸", "鲸鲸有性子版" }.Except(names).Any() ||
                PersonaTitle(Record("label","群友版：白璃（一张白纸）（低攻击力）")) != "白璃")
                throw new InvalidDataException("人设标题或旧版本兼容异常。");
            presets.SelectedIndex = names.IndexOf("大肥鱼");
            if (editor.Text != "大肥鱼") throw new InvalidDataException("预设标题误作助手名字。");
            windowVerified = true;
            liveAccountName = "小鲸";
            Status();
            click("使用微信昵称");
            click("名字对照");
            if (editor.Text != "小鲸") throw new InvalidDataException("未能填入所选账号昵称。");
            editor.Text = "新昵称";
            presets.SelectedIndex = presets.Items.Count - 1;
            if (editor.Text != "新昵称") throw new InvalidDataException("切换风格覆盖了手动输入的名字。");
            windowVerified = false;
            liveAccountName = "";
            Status();
            click("说话风格");
            click("回复示例");
            presets.SelectedIndex = 0;
            click("沿用并继续");
            if (guideStep != GuideStep.Chat || settings.ContainsKey("persona")) throw new InvalidDataException("人设预览异常。");
            if (contactPicker.Items.Count != 1 || HelpControls<CheckBox>(viewport).Any(c => c.IsChecked == true))
                throw new InvalidDataException("可接入的群聊或默认权限异常。");
            click("聊天权限");
            var access = HelpControls<ComboBox>(viewport).Single(c => c.Items.Contains("助手模式 · Agent"));
            contactPicker.SelectedIndex = 0;
            access.SelectedIndex = 1;
            if (!HelpControls<CheckBox>(viewport).Any(c => c.IsChecked == true))
                throw new InvalidDataException("助手权限未生效。");
            contactPicker.SelectedIndex = -1;
            if (access.SelectedIndex != 0 || HelpControls<CheckBox>(viewport).Any(c => c.IsChecked == true))
                throw new InvalidDataException("更换聊天后未重置助手权限。");
            click("以后调整");
            click("暂不添加");
            if (guideStep != GuideStep.Finish || Routes().Count != 1) throw new InvalidDataException("跳过时改变了接入设置。");
            settings.Remove("approvalContact");
            settings.Remove("routes");
        }
        settings.Remove("engine");
        settings.Remove("wechatAccount");
        settings.Remove("savedPersonas");
        contacts.Clear();
        bridgeState = "stopped";
        HelpControls<Button>(guideStrip).Single(b => Equals(b.Content,"退出引导")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        if (guiding || guideStrip.Visibility != Visibility.Collapsed) throw new InvalidDataException("无法退出引导。");
        links.Single(b => Equals(b.Content, "常见问题")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        if (currentPage != "diagnostics" || !faqPanel.IsExpanded) throw new InvalidDataException("常见问题未展开。");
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
