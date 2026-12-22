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
    private Border guideStrip;
    private TextBlock guideTip;
    private Button endGuide;
    private bool guiding;
    private string guidedChat, guidedAccount;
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
        guideButton.ToolTip = "快速上手与免责声明";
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
            Width = Math.Min(494, area.Width), Height = Math.Min(468, area.Height - 16),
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

    private UIElement GuideView(Action dismiss)
    {
        var scroll = new ScrollViewer { VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled };
        var steps = Card(Column(
            QuickStep("1", "选好 AI", "选择已登录的引擎，保存后继续。"),
            Gap(18), QuickStep("2", "连接微信", "选中要用的微信账号，等桥接开始运行。"),
            Gap(18), QuickStep("3", "接入一个私聊", Text(settings, "engine") == "workbuddy"
                ? "接入自己的另一个微信号，绑定为主人后发句“你好”。"
                : "选好联系人，点「接入聊天」，请对方发句“你好”。")));
        steps.Margin = new Thickness(0);
        scroll.Content = Column(Label("让微信自动回复", 23, true), Gap(5),
            HelpText("先在电脑上登录微信和你要用的 AI 客户端。"), Gap(16), steps);
        var start = Action("带我设置", delegate {
            dismiss();
            BeginGuide();
        }, "AccentAction");
        start.Margin = new Thickness(0);
        start.MinHeight = 40;
        var faq = Action("常见问题", delegate {
            dismiss();
            if (currentPage != "diagnostics") Navigate("diagnostics");
            if (currentPage == "diagnostics" && faqPanel != null)
            {
                faqPanel.IsExpanded = true;
                faqPanel.BringIntoView(new Rect(0, 0, 1, 110));
            }
        });
        var review = new Button { Content = "免责声明", Style = (Style)FindResource("Action") };
        var links = Row(faq, review);
        links.HorizontalAlignment = HorizontalAlignment.Center;
        foreach (var button in new[] { faq, review })
        {
            button.Background = button.BorderBrush = Brushes.Transparent;
            button.Foreground = Brush("#52686B");
            button.Margin = new Thickness(2,0,2,0);
        }
        var footer = Column(Gap(16), start, Gap(6), links);
        var body = new DockPanel { Margin = new Thickness(22,20,22,10) };
        DockPanel.SetDock(footer, Dock.Bottom);
        body.Children.Add(footer);
        body.Children.Add(scroll);
        var main = scroll.Content;
        review.Click += delegate {
            bool showNotice = scroll.Content == main;
            scroll.Content = showNotice ? Column(Label("免责声明与使用风险", 20, true), Gap(16), NoticeDetails()) : main;
            scroll.ScrollToTop();
            review.Content = showNotice ? "返回快速上手" : "免责声明";
            start.Visibility = faq.Visibility = showNotice ? Visibility.Collapsed : Visibility.Visible;
        };
        return body;
    }

    // Keep the instruction on the real settings page. Only explicit user actions change settings.
    private Border GuideStrip()
    {
        guideTip = HelpText("", "#235F55");
        guideTip.VerticalAlignment = VerticalAlignment.Center;
        endGuide = Action("退出引导", delegate {
            EndGuide();
            if (currentPage != "engine" || modelPicker == null) Navigate(currentPage);
        });
        endGuide.Margin = new Thickness(12,0,0,0);
        var line = new DockPanel();
        DockPanel.SetDock(endGuide, Dock.Right);
        line.Children.Add(endGuide);
        line.Children.Add(guideTip);
        guideStrip = new Border { Child = line, Visibility = Visibility.Collapsed, Background = Brush("#E2F2EB"),
            Margin = new Thickness(23,10,23,0), Padding = new Thickness(16,8,10,8), CornerRadius = new CornerRadius(12) };
        return guideStrip;
    }

    private UIElement guideConnection, guideConnected, guideContacts, guideOwner, guideResult;

    private void BeginGuide()
    {
        // Keep edits intact when opening help from an already open engine form.
        guiding = true;
        guidedChat = guidedAccount = "";
        if (currentPage != "engine") Navigate("engine");
        if (currentPage != "engine") { EndGuide(); return; }
        UpdateGuide();
        if (enginePicker != null) enginePicker.BringIntoView();
    }

    private void EndGuide()
    {
        guiding = false;
        guidedChat = guidedAccount = "";
        guideStrip.Visibility = Visibility.Collapsed;
    }

    private UIElement GuideEnginePage()
    {
        var message = Label("", 13, false, "#9C4542");
        var save = Action("保存并继续", delegate {
            object previous;
            bool hadEngine = settings.TryGetValue("engine", out previous);
            settings["engine"] = Selected(enginePicker);
            if (Save()) { Navigate("wechat"); return; }
            if (hadEngine) settings["engine"] = previous;
            else settings.Remove("engine");
            message.Text = "设置未保存，请检查数据目录权限。";
        }, "AccentAction");
        var note = HelpText("");
        Action describe = delegate {
            note.Text = Selected(enginePicker) == "workbuddy" ? "WorkBuddy 只支持主人私聊，请准备你自己的另一个微信号。"
                : "所有已接入聊天都会使用这个引擎，原有权限不变。";
        };
        enginePicker.SelectionChanged += delegate { describe(); };
        describe();
        return Column(Card(Column(Label("你在电脑上用哪个 AI？", 18, true), Gap(14), enginePicker, Gap(10),
            note, Gap(18), Row(save), message)));
    }

    private bool IsGuideContact(Dictionary<string, object> contact)
    {
        string id = Text(contact, "wxid");
        return id.Length > 0 && id != SelectedAccountId && id != "filehelper" &&
               !id.EndsWith("@chatroom") && !Object.Equals(Value(contact, "isGroup"), true);
    }

    private void AddGuideChat(StackPanel page, StackPanel controls)
    {
        guideContacts = Card(controls);
        guideOwner = Text(settings, "engine") == "workbuddy" ? ApprovalCard() : null;
        guideResult = Card(Column(Label("试试第一条消息", 18, true), Gap(8),
            HelpText("请对方发一句“你好”。在微信里看到自动回复，就设置好了。"),
            Gap(10), HelpText("没收到回复？打开「发送任务」，按聊天名称查看处理结果。")));
        var account = Label("当前微信  ·  " + SelectedAccountId, 13, true);
        account.VerticalAlignment = VerticalAlignment.Center;
        var status = new DockPanel();
        DockPanel.SetDock(bridgeStop, Dock.Right);
        status.Children.Add(bridgeStop);
        status.Children.Add(account);
        var connected = Column(Card(status));
        connected.Children.Add(guideContacts);
        if (guideOwner != null) connected.Children.Add(guideOwner);
        connected.Children.Add(guideResult);
        guideConnected = connected;
        page.Children.Add(connected);
    }

    private void UpdateGuide()
    {
        if (!guiding) return;
        guideStrip.Visibility = Visibility.Visible;
        endGuide.Content = "退出引导";
        if (currentPage == "engine")
        {
            guideTip.Text = "1 / 3　选一个已登录的 AI，保存后继续。";
            return;
        }
        if (currentPage != "wechat" || guideConnection == null) return;
        if (guidedAccount != SelectedAccount) guidedChat = "";
        bool connected = SelectedAccount.Length > 0 && bridgeState == "running";
        guideConnection.Visibility = connected ? Visibility.Collapsed : Visibility.Visible;
        guideConnected.Visibility = connected ? Visibility.Visible : Visibility.Collapsed;
        if (!connected)
        {
            guideTip.Text = SelectedAccount.Length == 0
                ? "2 / 3　点选已登录的微信账号。选中后会尝试启动桥接。"
                : bridgeState == "stopped" ? "2 / 3　核对当前微信账号，点「启动桥接」。"
                : "2 / 3　正在连接微信，请稍等。";
            bridgeStart.Visibility = SelectedAccount.Length > 0 && bridgeState == "stopped" ? Visibility.Visible : Visibility.Collapsed;
            return;
        }
        bool added = !String.IsNullOrEmpty(guidedChat);
        bool bind = added && guideOwner != null && Text(CurrentApprover(), "id") != guidedChat;
        guideContacts.Visibility = added ? Visibility.Collapsed : Visibility.Visible;
        if (guideOwner != null) guideOwner.Visibility = bind ? Visibility.Visible : Visibility.Collapsed;
        guideResult.Visibility = added && !bind ? Visibility.Visible : Visibility.Collapsed;
        if (!added)
            guideTip.Text = guideOwner != null ? "3 / 3　选择你自己的另一个微信号，点「接入聊天」。"
                                              : "3 / 3　选一位同意测试的好友，点「接入聊天」。";
        else if (bind)
            guideTip.Text = "3 / 3　核对刚接入的账号是你本人，再点「绑定主人」。";
        else
        {
            guideTip.Text = "3 / 3　已接入私聊，等待对方发来消息。";
            endGuide.Content = "完成引导";
        }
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
        var review = links.Single(b => Equals(b.Content, "免责声明"));
        review.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        if (!Equals(review.Content, "返回快速上手")) throw new InvalidDataException("无法重看声明。");
        review.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        links.Single(b => Equals(b.Content, "带我设置")).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        if (!dismissed || !guiding || currentPage != "engine" || !guideTip.Text.StartsWith("1 / 3"))
            throw new InvalidDataException("未能开始快速上手。");
        Navigate("wechat");
        if (!guideTip.Text.StartsWith("2 / 3")) throw new InvalidDataException("账号指引缺失。");
        settings["wechatAccount"] = "wxid_guide_abcd";
        bridgeState = "running";
        UpdateGuide();
        if (!guideTip.Text.StartsWith("3 / 3")) throw new InvalidDataException("接入指引缺失。");
        contacts.Add(Record("wxid", "wxid_test", "name", "好友"));
        contacts.Add(Record("wxid", "test@chatroom", "name", "测试群"));
        contacts.Add(Record("wxid", "filehelper", "name", "文件传输助手"));
        FilterContacts();
        if (contactPicker.Items.Count != 1) throw new InvalidDataException("新手引导应只展示好友。");
        guidedAccount = SelectedAccount;
        guidedChat = "wxid_test";
        settings["engine"] = "workbuddy";
        Navigate("wechat");
        if (!guideTip.Text.Contains("绑定主人") || approvalPicker.Items.Count != 1 ||
            guideOwner.Visibility != Visibility.Visible) throw new InvalidDataException("主人权限提示缺失。");
        settings.Remove("engine");
        Navigate("wechat");
        if (guideResult.Visibility != Visibility.Visible) throw new InvalidDataException("缺少测试提示。");
        settings.Remove("wechatAccount");
        contacts.Clear();
        bridgeState = "stopped";
        endGuide.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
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
