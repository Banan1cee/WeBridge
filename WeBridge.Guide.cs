using System;
using System.Collections.Generic;
using System.Linq;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;

internal sealed partial class WorkspaceWindow
{
    private enum GuideStep { None, Engine, Wechat, Owner, Persona, Chat, Finish }
    private GuideStep guideStep;
    private bool guiding { get { return guideStep != GuideStep.None; } }
    private Border guideStrip;
    private Action guideStatus;
    private string lastGuideChat;

    private Border GuideStrip()
    {
        guideStrip = new Border { Visibility = Visibility.Collapsed, Background = panelTint,
            Margin = new Thickness(23,10,23,0), Padding = new Thickness(12,7,8,7), CornerRadius = new CornerRadius(13) };
        return guideStrip;
    }

    private void BeginGuide()
    {
        if (guiding) return;
        lastGuideChat = null;
        // Keep the original model editor, including its unsaved fields, behind the tutorial until leaving this page.
        if (currentPage == "engine" && modelPicker != null)
        {
            guideStep = GuideStep.Engine;
            ShowGuideProgress();
            viewport.Children[0].Visibility = Visibility.Collapsed;
            viewport.Children.Add(new ScrollViewer { Content = GuideEnginePage(EngineChoices(Selected(enginePicker))),
                Padding = new Thickness(23,16,23,12), VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
                HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled });
        }
        else GuideTo(GuideStep.Engine);
    }

    private bool GuideRunning { get { return SelectedAccountId.Length != 0 && bridgeState == "running"; } }

    private void GuideTo(GuideStep step)
    {
        if (step >= GuideStep.Owner && step < GuideStep.Finish && !GuideRunning) step = GuideStep.Wechat;
        if ((step == GuideStep.Persona || step == GuideStep.Chat) && !HasOwnerChat()) step = GuideStep.Owner;
        ShowPage(step == GuideStep.Engine ? "engine" : step == GuideStep.Persona ? "persona" : "wechat", step);
    }

    private void ShowGuideProgress()
    {
        guideStrip.Visibility = guiding ? Visibility.Visible : Visibility.Collapsed;
        guideStrip.Child = null;
        if (!guiding) return;
        var row = new DockPanel();
        var exit = Action("退出引导", delegate {
            if (currentPage == "engine" && viewport.Children.Count == 2)
            {
                viewport.Children.RemoveAt(1);
                viewport.Children[0].Visibility = Visibility.Visible;
                guideStep = GuideStep.None;
                ShowGuideProgress();
            }
            else Navigate(currentPage);
        });
        exit.Margin = new Thickness(6,0,0,0);
        DockPanel.SetDock(exit, Dock.Right);
        row.Children.Add(exit);
        var rail = new System.Windows.Controls.Primitives.UniformGrid { Rows = 1 };
        int index = 0;
        foreach (string label in new[] { "选择 AI", "连接微信", "绑定主人", "设置人设", "接入聊天" })
        {
            index++;
            var step = (GuideStep)index;
            bool active = step == guideStep;
            var button = Action((step < guideStep ? "✓" : index.ToString()) + "  " + label,
                delegate { if (step < guideStep) GuideTo(step); }, active ? "AccentAction" : "Action");
            button.Padding = new Thickness(2,4,2,4);
            button.Margin = new Thickness(0,0,4,0);
            button.FontSize = 12;
            if (!active)
            {
                button.Background = step < guideStep ? Brush("#E2F2EB") : Brushes.Transparent;
                button.BorderThickness = new Thickness(0);
                button.Foreground = Brush(step < guideStep ? "#0F665C" : "#52686B");
            }
            button.IsHitTestVisible = button.Focusable = step < guideStep;
            if (step < guideStep) button.ToolTip = "返回「" + label + "」，未保存的选择不会生效";
            rail.Children.Add(button);
        }
        row.Children.Add(rail);
        guideStrip.Child = row;
    }

    private Grid GuideColumns(UIElement form, UIElement illustration)
    {
        var grid = new Grid { VerticalAlignment = VerticalAlignment.Top };
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(45,GridUnitType.Star) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(14) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(55,GridUnitType.Star) });
        Grid.SetColumn(illustration, 2);
        grid.Children.Add(form);
        grid.Children.Add(illustration);
        return grid;
    }

    private Border GuideCard(UIElement content)
    {
        var card = Card(content);
        card.Padding = new Thickness(16);
        card.Margin = new Thickness(0,0,0,10);
        return card;
    }

    private UIElement GuideEnginePage(ComboBox picker)
    {
        var advice = new Border();
        var preview = new Border();
        var message = Label("", 12, false, "#9C4542");
        var effect = HelpText("");
        var save = Action("保存并继续", delegate {
            if (Selected(picker).Length == 0) return;
            if (TrySaveSetting("engine", Selected(picker))) GuideTo(GuideStep.Wechat);
            else message.Text = "引擎未保存，请检查数据目录的写入权限。";
        }, "AccentAction");
        AutomationProperties.SetName(picker, "选择已安装的 AI 客户端");
        Action refresh = delegate {
            var engine = Selected(picker);
            string app, url, create, step, finish;
            switch (engine)
            {
                case "codex":
                    app = "Codex"; url = "https://openai.com/codex/";
                    create = "打开一个新对话";
                    step = "在侧栏点新对话或新线程。若提示选择项目，选一个专用空文件夹，别选整个桌面。";
                    finish = "能点进提问框就可切回 WeBridge。以后可在「模型与推理」单独设置工作区。";
                    break;
                case "doubao":
                    app = "豆包"; url = "https://www.doubao.com/download";
                    create = "点侧栏的「新对话」";
                    step = "展开左侧会话栏，选择普通对话。若停在工作任务里，先回到对话页。";
                    finish = "看到空白消息框后，保持窗口展开，切回 WeBridge。已有草稿请先另存。";
                    break;
                case "workbuddy":
                    app = "WorkBuddy"; url = "https://www.workbuddy.cn/";
                    create = "点左侧「新建任务」";
                    step = "展开最近任务列表。需要指定工作目录时，选择单独的空文件夹。";
                    finish = "任务输入框空白、没有任务正在生成时，保持窗口展开，切回 WeBridge。";
                    break;
                default:
                    app = "DSH Desktop"; url = "https://www.dshdesktop.cn/";
                    create = "点左上角的「新会话」";
                    step = "已看到空白对话框就不用再点。若提示选择工作区，可以新建一个空文件夹并选中它。";
                    finish = "点一下输入框。看到光标闪烁后，保持 DSH 开着，切回 WeBridge。";
                    break;
            }
            var download = Action("前往 " + app + " 下载页  ↗", delegate { OpenReleaseLink(url, "无法打开下载页，请访问 " + url); });
            download.Background = download.BorderBrush = Brushes.Transparent;
            download.Foreground = Brush("#0F665C");
            download.HorizontalAlignment = HorizontalAlignment.Left;
            download.Margin = new Thickness(40,0,0,0);
            download.Padding = new Thickness(0,2,0,2);
            download.MinHeight = 27;
            download.ToolTip = url;
            advice.Child = Column(QuickStep("1", "安装并登录 " + app, "打开 Windows 客户端，按提示登录。点任务栏里的应用图标，把窗口切到最前面。"),
                download, Gap(10), QuickStep("2", create, step), Gap(14), QuickStep("3", "找到空白输入框", finish));
            effect.Text = engine == "workbuddy" ? "WeBridge 目前只将主人私聊和本机试聊提交给 WorkBuddy。已有群设置会保留。"
                : "保存后，所有已接入聊天都用这个引擎，各聊天的权限保持不变。";
            preview.Child = EngineExample(engine, app);
        };
        picker.SelectionChanged += delegate { refresh(); };
        refresh();
        return GuideColumns(GuideCard(Column(Label("你准备使用哪个 AI？",19,true), Gap(12), picker, Gap(18), advice)),
            Column(preview, GuideCard(Column(effect, Gap(9), Row(save), message))));
    }

    private UIElement GuideWechatPage()
    {
        switch (guideStep)
        {
            case GuideStep.Owner: return GuideOwnerPage();
            case GuideStep.Chat: return GuideChatPage();
            case GuideStep.Finish: return GuideFinishPage();
        }
        var next = Action("继续绑定主人", delegate { if (GuideRunning) GuideTo(GuideStep.Owner); }, "AccentAction");
        var explain = HelpText("");
        guideStatus = delegate {
            next.IsEnabled = GuideRunning;
            bridgeStart.Visibility = bridgeState == "stopped" && SelectedAccount.Length > 0 ? Visibility.Visible : Visibility.Collapsed;
            bridgeStop.Visibility = bridgeState == "stopped" ? Visibility.Collapsed : Visibility.Visible;
            explain.Text = GuideRunning ? "核对左边的账号，再继续绑定主人。" :
                SelectedAccount.Length == 0 ? "还没有选择回复账号。" : bridgeState == "stopped" ?
                "确认是电脑上的小号，再点「启动桥接」。" : "等待桥接状态变为「运行中」。";
        };
        var intro = GuideCard(Column(Label("让电脑上的小号负责回复",18,true), Gap(12),
            QuickStep("1", "在电脑微信登录小号", "用小号扫码或确认登录。看到会话列表后，点开一条聊天，确认下方能输入。"),
            Gap(12), QuickStep("2", "在下方选中同一个账号", "这里可能列出以前登录过的账号。看清昵称和标识，找不到就点「刷新账号」。"),
            Gap(10), HelpText("点选新账号会尝试启动或重启桥接。已接入的聊天可能开始回复，切窗时请暂停打字。","#9C4542")));
        return GuideColumns(Column(intro, AccountCard()), Column(WechatExample(),
            GuideCard(Column(bridgeValue, Gap(5), explain, Gap(10), Flow(bridgeStart, bridgeStop, next)))));
    }

    private static WrapPanel Flow(params UIElement[] children)
    {
        var wrap = new WrapPanel();
        foreach (var child in children) wrap.Children.Add(child);
        return wrap;
    }

    private UIElement WithLiveAccount(UIElement content)
    {
        if (bridgeStop == null) bridgeStop = Action("停止桥接", delegate { BridgeCommand("detach"); });
        var status = HelpText("");
        var resume = Action("返回连接微信", delegate { GuideTo(GuideStep.Wechat); });
        guideStatus = delegate {
            content.IsEnabled = GuideRunning;
            resume.Visibility = GuideRunning ? Visibility.Collapsed : Visibility.Visible;
            bridgeStop.Visibility = GuideRunning ? Visibility.Visible : Visibility.Collapsed;
            status.Text = GuideRunning ? "回复账号  ·  " + liveAccountName + "  " + SelectedAccountId
                + (windowVerified && uiaReady ? "    ·    UIA 可用" : "    ·    等待微信聊天控件，来信时重查") : "桥接未运行，请重新连接微信。";
        };
        var top = new DockPanel();
        var tools = Row(resume,bridgeStop);
        DockPanel.SetDock(tools,Dock.Right);
        top.Children.Add(tools);
        status.VerticalAlignment = VerticalAlignment.Center;
        top.Children.Add(status);
        return Column(top,Gap(10),content);
    }

    private UIElement GuideOwnerPage()
    {
        if (HasOwnerChat())
        {
            var owner = CurrentApprover();
            return WithLiveAccount(GuideColumns(GuideCard(Column(Label("主人私聊已接入",19,true), Gap(8),
                Label(Text(owner,"name") + "  ·  " + Text(owner,"id"),13,true,"#0F665C"),Gap(18),
                QuickStep("1","用日常号再发一句话","从手机给小号发“你好，介绍一下你自己”。绑定前的消息不会触发这次测试。"),
                Gap(14),QuickStep("2","等小号发回新消息","发送时不要打字或切窗。没收到时，可在「发送任务」看进度，或去「诊断」检查微信控件。"),
                Gap(12), HelpText("接下来可以调整说话风格，再为群聊和其他好友分别设置回复方式和权限。"),Gap(14),
                Flow(Action("继续设置人设", delegate { GuideTo(GuideStep.Persona); }, "AccentAction"),
                    Action("发送任务",delegate { Navigate("tasks"); })))), OwnerExample(true)));
        }
        string accountId = SelectedAccountId;
        var form = Column(Label("哪个微信是你自己？",19,true),Gap(8),
            HelpText("用手机上的日常号加小号为好友，先发一句“在吗”。电脑微信看到这条私聊后，在这里找日常号。"),Gap(12));
        contactSearch = Editor("", false);
        contactPicker = new ComboBox();
        Field(form,"搜索昵称、备注或账号标识",contactSearch);
        Field(form,"选择主人微信",contactPicker);
        form.Children.Add(GuideSelectionLabel());
        form.Children.Add(HelpText("主人可以发起电脑任务和审批额外权限。请核对账号标识，别把同名好友设为主人。","#9C4542"));
        var confirm = Toggle("我确认这是我本人的微信号", false);
        confirm.IsEnabled = false;
        var error = Label("", 12, false, "#9C4542");
        var bind = Action("绑定主人并接入私聊", delegate {
            var selected = contactPicker.SelectedItem as ComboBoxItem;
            if (selected == null || confirm.IsChecked != true) return;
            error.Text = BindGuideOwner(accountId, selected.Tag as string);
            if (error.Text.Length == 0) GuideTo(GuideStep.Owner);
        }, "AccentAction");
        bind.IsEnabled = false;
        contactSearch.TextChanged += delegate { FilterContacts(); };
        contactPicker.SelectionChanged += delegate {
            confirm.IsChecked = false;
            confirm.IsEnabled = contactPicker.SelectedItem != null;
            error.Text = "";
        };
        confirm.Checked += delegate { bind.IsEnabled = confirm.IsEnabled; };
        confirm.Unchecked += delegate { bind.IsEnabled = false; };
        form.Children.Add(Gap(12));
        form.Children.Add(confirm);
        form.Children.Add(Gap(10));
        form.Children.Add(Row(bind));
        form.Children.Add(error);
        FilterContacts();
        return WithLiveAccount(GuideColumns(GuideCard(form), OwnerExample(false)));
    }

    private TextBlock GuideSelectionLabel()
    {
        // A closed combo can clip the identifier. Always show the full selection before committing.
        var picker = contactPicker;
        var selection = Label("",12,true,"#0F665C");
        selection.Visibility = Visibility.Collapsed;
        selection.Margin = new Thickness(0,0,0,8);
        picker.SelectionChanged += delegate {
            var item = picker.SelectedItem as ComboBoxItem;
            selection.Text = item == null ? "" : Convert.ToString(item.Content);
            selection.Visibility = item == null ? Visibility.Collapsed : Visibility.Visible;
        };
        return selection;
    }

    private UIElement GuidePersonaPage()
    {
        var current = Persona();
        var builtIn = BuiltInPersonas();
        var choices = PersonaChoices(builtIn);
        var picker = new ComboBox();
        AutomationProperties.SetName(picker, "选择人设");
        picker.Items.Add("沿用当前 · " + PersonaTitle(current));
        for (int i = 0; i < choices.Count; i++)
        {
            string title = PersonaTitle(choices[i]);
            picker.Items.Add((i < builtIn.Count ? "" : "我的预设 · ") + title);
        }
        var name = Editor(Text(current,"name"),false);
        var nameField = PersonaNameField(name);
        var preview = new Border();
        var hint = HelpText("");
        var error = Label("",12,false,"#9C4542");
        bool edited = false, loading = false;
        var next = Action("沿用并继续", delegate {
            int index = picker.SelectedIndex - 1;
            string value = name.Text.Trim();
            if (value.Length == 0) { error.Text = "请填写助手名字。"; name.Focus(); return; }
            if (index >= 0 || value != Text(current,"name"))
            {
                // Edit a copy. Changing only the name must preserve even a full custom prompt.
                var updated = new Dictionary<string,object>(current);
                if (index >= 0)
                {
                    var selected = choices[index];
                    foreach (var pair in selected) updated[pair.Key] = pair.Value;
                    updated["promptMode"] = Text(selected,"promptMode","preset");
                    if (Text(selected,"promptMode") == "custom")
                        updated["fullPromptLabel"] = Text(selected,"label");
                }
                updated["name"] = value;
                if (updated.ContainsKey("personaName")) updated["personaName"] = value;
                if (!TrySaveSetting("persona",updated)) { error.Text = "人设保存失败，请检查目录写入权限。"; return; }
            }
            GuideTo(GuideStep.Chat);
        },"AccentAction");
        Action update = delegate {
            bool save = picker.SelectedIndex > 0 || name.Text.Trim() != Text(current,"name");
            next.Content = save ? "保存人设并继续" : "沿用并继续";
            var choice = picker.SelectedIndex > 0 ? choices[picker.SelectedIndex - 1] : current;
            hint.Text = Text(choice,"promptMode") == "custom" ? "模型按完整自定义提示词扮演角色。若里面写了旧名字，请在「人设」里同步修改。" :
                picker.SelectedIndex > 0 ? "保存后，所有聊天从下一轮使用这个人设。原预设不会被改名。" :
                save ? "本次只修改助手名字，原有说话风格和提示词保留。" : "继续会保留现有人设。下一步可以接入群或好友，分别设置权限。";
            error.Text = "";
        };
        name.TextChanged += delegate {
            if (!loading) edited = true;
            update();
        };
        picker.SelectionChanged += delegate {
            int index = picker.SelectedIndex - 1;
            var choice = index < 0 ? current : choices[index];
            // Keep a manually chosen WeChat nickname when comparing styles.
            if (index < 0) edited = false;
            loading = true;
            if (!edited) name.Text = Text(choice,"name");
            loading = false;
            update();
            bool sample = index < 0 ? !settings.ContainsKey("persona") : index < builtIn.Count;
            preview.Child = PersonaExample(choice,name,sample);
        };
        picker.SelectedIndex = 0;
        var form = Column(Label("名字和说话风格",19,true),Gap(8),
            HelpText("选好人设，再核对名字。每个聊天各自记住上下文。"),Gap(12));
        Field(form,"选择人设",picker);
        form.Children.Add(Column(nameField,hint, Gap(10), Row(next), error, Gap(8),
            HelpText("在左侧「人设」可编辑称呼和提示词。「微信桥接」里可以管理群和好友。","#235F55")));
        return WithLiveAccount(GuideColumns(GuideCard(form),preview));
    }

    private bool GuideCandidate(Dictionary<string,object> row)
    {
        if (guideStep == GuideStep.Owner) return IsGuideContact(row);
        string id = Text(row,"wxid");
        return guideStep == GuideStep.Chat && id != Text(CurrentApprover(),"id") &&
            (id.EndsWith("@chatroom") || IsGuideContact(row));
    }

    private UIElement GuideChatPage()
    {
        string engine = Text(settings,"engine");
        if (engine == "workbuddy")
            return WithLiveAccount(GuideColumns(GuideCard(Column(Label("继续用主人私聊",19,true),Gap(12),
                HelpText("WeBridge 暂未适配 WorkBuddy 的群聊和普通好友权限。现有群设置会保留，这个引擎下群消息不会提交给 WorkBuddy。"),
                Gap(14), HelpText("先用日常号私聊小号，或在工作台试聊。想接群时，回到第一步换引擎，保存后所有聊天都会使用新引擎。"),
                Gap(16),Flow(Action("完成设置",delegate { GuideTo(GuideStep.Finish); },"AccentAction"),
                    Action("返回选择 AI",delegate { GuideTo(GuideStep.Engine); })))), ChatExample(engine,true,true)));
        string account = SelectedAccountId;
        var form = Column(Label("还要回复哪个聊天？",18,true),Gap(6),
            HelpText("先让小号加入群，或与好友聊一句。对照群名和标识选择，接入后就会按规则回复。"), Gap(10));
        contactSearch = Editor("",false);
        contactPicker = new ComboBox();
        Field(form,"搜索群名、好友或账号标识",contactSearch);
        Field(form,"选择聊天",contactPicker);
        form.Children.Add(GuideSelectionLabel());
        form.Children.Add(GroupNameHint(contactPicker));
        var mode = new ComboBox { ItemsSource = new[] { "被 @ 时回复", "收到消息就回复" }, SelectedIndex = 0 };
        var groupForm = Column();
        Field(groupForm,"群聊回复方式",mode);
        form.Children.Add(groupForm);
        var options = Record("capability","chat");
        var capabilities = CapabilityOptions(options,false, true);
        var description = HelpText("");
        var error = Label("",12,false,"#9C4542");
        var preview = new Border();
        var add = Action("接入聊天",delegate {
            string id = Selected(contactPicker);
            if (!GuideRunning || !HasOwnerChat() || id.Length == 0 || Text(settings,"engine") != engine) return;
            var selected = contacts.FirstOrDefault(r => Text(r,"wxid") == id);
            if (selected == null || !GuideCandidate(selected)) return;
            error.Text = AddChatRoute(account,id,Text(options,"capability"),mode.SelectedIndex == 0);
            if (error.Text.Length != 0) return;
            lastGuideChat = id;
            GuideTo(GuideStep.Finish);
        },"AccentAction");
        Action refresh = delegate {
            string id = Selected(contactPicker);
            bool group = id.Length == 0 || id.EndsWith("@chatroom");
            bool at = group && mode.SelectedIndex == 0;
            groupForm.Visibility = group ? Visibility.Visible : Visibility.Collapsed;
            description.Text = !group ? "好友发来新消息就会回复。普通私聊没有主人权限。" :
                at ? "推荐先用 @。群里其他人闲聊时，它不会主动接话。" :
                     "群里每条来信都可能触发回复，消息多时容易打扰群友。";
            var selected = contacts.FirstOrDefault(c => Text(c,"wxid") == id);
            bool rename = NeedsGroupName(id,Text(selected,"name"));
            preview.Child = rename ? Example("修改默认群名",new[] { "找到群设置","确认新群名" },
                new[] { "请在真实微信里操作。改群名会影响群成员，请先和大家确认。", "改好后在电脑微信打开这个群，列表更新后重新选择。如果仍是旧名，请停止后重新启动桥接。" },
                delegate(int tab) { return ExampleWindow("电脑微信   /   群设置",Column(
                    Label("群聊   →   右上角「…」",14,true),Gap(14),Sketch(Label("群聊名称",14,true),"#E2F2EB",tab == 0),
                    Gap(8),Sketch(Label(tab == 0 ? "群聊" : "周末小队",14,true),"#FBFDFC",tab == 1))); })
                : ChatExample(engine,group,at);
            bool exists = AccountRoutes().Any(r => Text(r,"id") == id);
            error.Text = exists ? "已经接入。请到「微信桥接 → 已接入」修改权限或恢复。" : "";
            add.IsEnabled = id.Length != 0 && !exists;
            capabilities.IsEnabled = add.IsEnabled;
        };
        contactSearch.TextChanged += delegate { FilterContacts(); };
        contactPicker.SelectionChanged += delegate {
            // Never transfer extra permissions or automatic group replies to another selection.
            foreach (var box in HelpControls<CheckBox>(capabilities)) box.IsChecked = false;
            options["capability"] = "chat";
            mode.SelectedIndex = 0;
            refresh();
        };
        mode.SelectionChanged += delegate { refresh(); };
        form.Children.Add(Column(description, Gap(7), capabilities, Gap(10),
            Flow(add, Action("暂不添加",delegate { GuideTo(GuideStep.Finish); })), Gap(4),error));
        FilterContacts();
        refresh();
        return WithLiveAccount(GuideColumns(GuideCard(form),preview));
    }

    private UIElement GuideFinishPage()
    {
        var owner = CurrentApprover();
        string nickname = Text(Persona(),"name","小澄"), style = PersonaTitle(Persona());
        var last = Text(settings,"engine") == "workbuddy" ? null :
            AccountRoutes().FirstOrDefault(row => Text(row,"id") == lastGuideChat);
        var list = Column(Label("设置已保存",21,true),Gap(18),
            QuickStep("1","当前引擎",EngineLabel(Text(settings,"engine"))), Gap(14),
            QuickStep("2","主人私聊",Text(owner,"name") + "  ·  " + Text(owner,"id")), Gap(14),
            QuickStep("3","当前人设",nickname == style ? nickname : nickname + "  ·  " + style));
        if (last != null)
            list.Children.Add(Column(Gap(14),QuickStep("4", "刚接入的聊天",Text(last,"name") +
                (Text(last,"mode") == "at" ? "  ·  被 @ 时回复" : "  ·  收到消息就回复"))));
        list.Children.Add(Gap(18));
        var actions = Flow(Action("完成引导",delegate { Navigate("home"); },"AccentAction"));
        if (Text(settings,"engine") != "workbuddy") actions.Children.Add(Action("再加一个聊天",delegate { GuideTo(GuideStep.Chat); }));
        list.Children.Add(actions);
        bool group = last != null && Text(last,"id").EndsWith("@chatroom");
        return GuideColumns(GuideCard(list),Column(GuideCard(Column(Label("发一条新消息试试",18,true),Gap(8),
            HelpText(group ? "在刚接入的群里，用微信的 @ 功能选中小号，再发“你好”。请先确认群友同意测试。"
                : "从手机上的日常号给小号发“你好”。收到新回复，才说明收发都通了。"),
            Gap(12),HelpText("没收到时，请先检查顶部桥接是否运行，再到「发送任务」查看状态。要调整每个群的权限或暂停回复，打开「微信桥接 → 已接入」。"),
            Gap(12),Flow(Action("管理聊天",delegate { Navigate("wechat"); }),Action("查看发送任务",delegate { Navigate("tasks"); })))),
            GuideCard(Column(Label("需要用电脑时",15,true),Gap(6),HelpText("自动发送会抢焦点。先停止桥接，等当前操作结束再打字。最小化不会暂停。","#9C4542"),Gap(10),Row(bridgeStop)))));
    }
}
