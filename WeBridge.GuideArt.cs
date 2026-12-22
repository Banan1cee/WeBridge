using System;
using System.Collections.Generic;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;

internal sealed partial class WorkspaceWindow
{
    // The example area is a local illustration. Only the tabs are interactive.
    // Never populate these windows from chat history or call a client when changing a tab.
    private Border Example(string title, string[] labels, string[] notes, Func<int,UIElement> render, int initial = 0)
    {
        var scene = new Border { IsHitTestVisible = false };
        var caption = HelpText("", "#235F55");
        var tabs = new WrapPanel();
        var buttons = new List<Button>();
        Action<int> select = delegate(int index) {
            for (int k = 0; k < buttons.Count; k++)
            {
                bool selected = index == k;
                buttons[k].Background = Brush(selected ? "#FFFFFF" : "#E2F2EB");
                buttons[k].BorderBrush = Brush(selected ? "#3C8E81" : "#E2F2EB");
                buttons[k].Foreground = Brush(selected ? "#0F665C" : "#52686B");
                AutomationProperties.SetItemStatus(buttons[k], selected ? "当前示例" : "");
            }
            scene.Child = render(index);
            caption.Text = notes[index];
            EnterPage(scene.Child);
        };
        for (int i = 0; i < labels.Length; i++)
        {
            int index = i;
            var tab = Action(labels[i],delegate { select(index); });
            tab.Padding = new Thickness(9,4,9,4);
            tab.Margin = new Thickness(0,0,5,5);
            tab.MinHeight = 29;
            tab.FontSize = 12;
            buttons.Add(tab);
            tabs.Children.Add(tab);
        }
        select(initial);
        var tag = Label("界面示意  ·  不会发送",11,false,"#52686B");
        tag.VerticalAlignment = VerticalAlignment.Center;
        var heading = Flow(Label(title + "   ",15,true),tag);
        var panel = GuideCard(Column(heading,Gap(10),tabs,Gap(6),scene,Gap(11),caption));
        panel.Background = Brush("#F2F7F5");
        panel.BorderBrush = Brush("#DCE8E5");
        return panel;
    }

    private Border Sketch(UIElement item, string fill = "#FFFFFF", bool mark = false, int inset = 9)
    {
        return new Border { Background = Brush(fill), BorderThickness = new Thickness(mark ? 2 : 1),
            BorderBrush = Brush(mark ? "#3C8E81" : "#DCE8E5"), CornerRadius = new CornerRadius(10),
            Padding = new Thickness(inset), Child = item };
    }

    private TextBlock Middle(string title, int size = 15)
    {
        var label = Label(title,size,true);
        label.TextAlignment = TextAlignment.Center;
        label.VerticalAlignment = VerticalAlignment.Center;
        return label;
    }

    private Border Balloon(string text, bool right, bool mark = false)
    {
        var box = Sketch(Label(text,13,false,right ? "#235F55" : "#192A2D"),right ? "#E2F2EB" : "#FFFFFF",mark);
        box.HorizontalAlignment = right ? HorizontalAlignment.Right : HorizontalAlignment.Left;
        box.Margin = new Thickness(right ? 24 : 0,0,right ? 0 : 24,0);
        return box;
    }

    private Border ExampleWindow(string app, UIElement content, UIElement rail = null)
    {
        var bar = new DockPanel();
        var buttons = Label("─    □    ×",12,false,"#617A75");
        DockPanel.SetDock(buttons,Dock.Right);
        bar.Children.Add(buttons);
        bar.Children.Add(Label(app,12,true));
        bar.Margin = new Thickness(12,8,12,8);
        var area = new DockPanel { MinHeight = 200 };
        if (rail != null)
        {
            var side = new Border { Child = rail, Width = 106, Background = Brush("#F2F5F7"),
                Padding = new Thickness(7,12,7,12),Margin = new Thickness(2,0,0,2) };
            DockPanel.SetDock(side,Dock.Left);
            area.Children.Add(side);
        }
        area.Children.Add(new Border { Padding = new Thickness(12,14,12,12), Child = content, VerticalAlignment = VerticalAlignment.Center });
        return Sketch(Column(bar,new Border { Height = 1,Background = Brush("#DCE8E5") },area),"#FFFFFF",false,1);
    }

    private UIElement MockEditor(string placeholder, string mode, bool marked)
    {
        var footer = new DockPanel();
        var send = Sketch(Middle("↑",13),"#E2F2EB",false,3);
        send.Width = 25;
        DockPanel.SetDock(send,Dock.Right);
        footer.Children.Add(send);
        var label = Label("＋  " + mode,11,false,"#52686B");
        label.VerticalAlignment = VerticalAlignment.Center;
        footer.Children.Add(label);
        return Sketch(Column(Label(placeholder,12,false,"#52686B"),Gap(18),footer),"#FBFDFC",marked);
    }

    private UIElement EngineExample(string engine, string app)
    {
        bool buddy = engine == "workbuddy", doubao = engine == "doubao", codex = engine == "codex";
        string create = buddy ? "新建任务" : codex || doubao ? "新对话" : "新会话";
        string nav = buddy ? "最近任务" : doubao ? "历史对话" : codex ? "项目" : "工作区";
        string recent = buddy ? "我的任务" : doubao ? "对话记录" : codex ? "我的项目" : "默认工作区";
        string headline = buddy ? "今天要做什么？" : doubao ? "你好，我是豆包" : codex ? "我们来做点什么？" : "探索未至之境";
        string text = buddy ? "描述你想完成的任务" : doubao ? "发消息，或输入 /" : codex ? "向 Codex 提问" : "描述你想要构建的内容，/ 调用指令";
        string mode = buddy ? "工作目录" : doubao ? "对话" : codex ? "本地" : "DeepSeek";
        string first = buddy ? "最近任务" : doubao ? "对话入口" : codex ? "选择项目" : "选择工作区";
        return Example(app,new[] { first, buddy ? "空白任务" : "空白对话", "收到回复" },
            new[] {
                buddy || doubao ? "侧栏不见了？先展开侧栏，在最近记录上方找「" + create + "」。" :
                    "如果客户端要求选择目录，先选一个专用空文件夹，再点左侧的「" + create + "」。",
                "在你电脑上的 " + app + " 找到绿框里的入口和输入框。能打字就可以继续。想验证登录，可手动问一句“你好”。",
                "收到真实回答才说明客户端能回复。这里是示例，不会连接模型。若要求登录，请先在客户端完成。"
            }, delegate(int index) {
                var rail = Column(Sketch(Middle("＋ " + create,12),"#FFFFFF",index != 2,6),Gap(18),
                    Label(nav,11,false,"#617A75"),Gap(10),Label(recent,12,true),Gap(8),
                    Label(index == 2 ? "你好" : create,12,false,"#52686B"),Gap(26),Label("设置",11,false,"#617A75"));
                UIElement body;
                if (index == 2)
                    body = Column(Balloon("你好",true),Gap(12),Balloon("你好，有什么可以帮你？",false,true),Gap(16),
                        Sketch(Label("继续对话…",12,false,"#617A75"),"#FBFDFC"));
                else if (index == 0 && !buddy && !doubao)
                    body = Column(Middle(first),Gap(14),Sketch(Label("▸  " + recent,13,true),"#E2F2EB",true),
                        Gap(10),Label("＋  添加文件夹",12,false,"#52686B"));
                else
                    body = Column(Middle(headline,16),Gap(16),MockEditor(text,mode,index == 1));
                return ExampleWindow(app,body,rail);
            },1);
    }

    private UIElement WechatExample()
    {
        return Example("电脑微信",new[] { "登录确认","聊天主窗口","回到 WeBridge" },
            new[] { "还停在登录提示时，按微信提示用手机确认。请在真实微信里操作。",
                "左侧能看到会话，右侧能输入文字，说明已进入微信主界面。切回 WeBridge，核对左侧的登录账号。",
                "运行中说明桥接已启动。若仍在等待聊天控件，先用日常号发来一条新消息，再看状态。" },
            delegate(int index) {
                if (index == 0) return ExampleWindow("微信",Column(Middle("微信登录",18),Gap(16),
                    Sketch(Middle("请在手机上确认登录",14),"#E2F2EB",true), Gap(16),Middle("切换账号",12)));
                if (index == 2) return ExampleWindow("WeBridge   /   微信桥接",Column(Label("登录账号",14,true),Gap(10),
                    Sketch(Label("回复小号  ·  wxid_demo",13,true),"#E2F2EB",true),Gap(12),
                    Label("已核验账号窗口 · UIA 可用",12,false,"#0F665C"),Gap(10),Label("桥接状态    运行中",13,true)));
                return ExampleWindow("微信", Column(Label("我的日常号",14,true),Gap(19),Balloon("在吗",false),Gap(24),
                    Sketch(Column(Label("＋    …",12),Gap(16),Label("│",14,true,"#0F665C")),"#FBFDFC",true,6)),
                    Column(Label("搜索",12,false,"#52686B"),Gap(14),Sketch(Label("我的日常号",12,true),"#E2F2EB",true,6),
                        Gap(12),Label("文件传输助手",12),Gap(14),Label("周末小队",12)));
            },1);
    }

    private UIElement OwnerExample(bool bound)
    {
        return Example("主人与小号",new[] { "账号分工","核对身份","私聊测试" },
            new[] { "需要两个不同的微信号。电脑上的小号负责回复，手机上的日常号负责发指令。",
                "同名时不要猜。找不到日常号时，先确认电脑小号已经收到私聊，再重新搜索。",
                "这是从手机上看到的样子。右边是你刚发的问题，左边是小号的回复。示意图不会读取你的微信。" },
            delegate(int index) {
                if (index == 0) return ExampleWindow("两个微信号怎么用",Column(
                    Sketch(Column(Label("手机  ·  我的日常号",14,true),Gap(4),HelpText("设为主人，发消息、收回复")),"#E2F2EB",true),
                    Gap(6),Middle("↓    发一条私聊",12),Gap(6),
                    Sketch(Column(Label("电脑  ·  回复小号",14,true),Gap(4),HelpText("登录微信，由 WeBridge 操作")))));
                if (index == 1) return ExampleWindow("WeBridge   /   绑定主人",Column(Label("选择主人微信",13,true),Gap(8),
                    Sketch(Label("我的日常号  ·  wxid_me",13,true),"#FBFDFC",true),Gap(12),
                    Label("☑  我确认这是我本人的微信号",12),Gap(14),Sketch(Middle("绑定主人并接入私聊",13),"#E2F2EB")));
                return ExampleWindow("手机微信   /   回复小号",Column(Balloon("你好，介绍一下你自己",true),Gap(14),
                    Balloon("你好，我是小澄。今天想聊点什么？",false,true)));
            },bound ? 2 : 0);
    }

    private static string SampleReply(string title)
    {
        switch (title)
        {
            case "鲸鲸标准版": return "今天辛苦啦。先歇一会儿，想聊聊吗？";
            case "白璃": return "那就先休息一下吧。我在听。";
            case "宅女鲸鲸": return "我也想躺平了。来，挑部番放松一下？";
            case "大肥鱼": return "今天这难度谁调的……先歇会儿，别硬撑。";
            case "鲸鲸有性子版": return "还硬扛啥，今天到这儿就行。吃饭没？";
            case "自在聊天": return "辛苦啦。今天有什么特别想吐槽的事吗？";
            case "冷静搭档": return "先歇一会儿。要一起理理剩下的事吗？";
            case "活泼一点": return "今天的电量见底了？快去充个电，歇会儿～";
            case "技术搭档": return "先休息一下。哪件事最费劲？咱们可以拆开来看。";
            case "温柔陪伴": return "今天辛苦了，慢慢来。我在这儿听着。";
            case "群聊熟人": return "懂，今天先收工，明天再战！";
            default: return "";
        }
    }

    private UIElement PersonaExample(Dictionary<string,object> person, TextBox name, bool builtIn)
    {
        string label = PersonaTitle(person);
        string reply = builtIn ? SampleReply(label) : "";
        return Example("人设预览",new[] { "说话风格","回复示例","名字对照" },
            new[] { "这里是人设摘要。可以先比较多个预设，点保存才会替换。",
                reply.Length == 0 ? "自定义人设可在工作台试聊，查看真实回复。" : "示例按预设编写。改名只影响助手称呼，不会改变预设风格。",
                "例如回复小号的微信昵称是「小鲸」，即使选择大肥鱼，助手名字也填「小鲸」。改这里不会修改你的微信资料。" },
            delegate(int tab) {
                if (tab == 0) return ExampleWindow("WeBridge   /   人设",Column(
                    Sketch(Label(label,14,true),"#E2F2EB",true), Gap(14),Label("说话方式",13,true), Gap(6),
                    HelpText(Text(person,"promptMode") == "custom" ? "使用你保存的完整自定义提示词。" : Text(person,"style","沿用当前人设"))));
                if (tab == 1)
                {
                    var speaker = Label("",12,true,"#0F665C");
                    speaker.SetBinding(TextBlock.TextProperty,new System.Windows.Data.Binding("Text") { Source = name });
                    return ExampleWindow(label,Column(Balloon("今天有点累。",true),Gap(12),speaker,Gap(5),
                        reply.Length == 0 ? (UIElement)HelpText("试聊时可以用这句开场，看看你的助手会怎么接话。") : Balloon(reply,false,true)));
                }
                return ExampleWindow("微信昵称和助手名字   /   示例",Column(
                    Sketch(Label("微信 → 我 → 昵称     小鲸",13,true)),Gap(10),
                    Label("WeBridge → 选择人设     大肥鱼",13),Gap(8),
                    Sketch(Label("助手名字     小鲸",14,true),"#E2F2EB",true)));
            },reply.Length == 0 ? 0 : 1);
    }

    private UIElement ChatExample(string engine, bool group, bool at)
    {
        if (engine == "workbuddy") return Example("当前可用范围",new[] { "主人私聊","群聊" },
            new[] { "从另一个已绑定的微信号给小号发消息。", "WeBridge 暂时无法核验 WorkBuddy 普通会话的权限范围，群聊无需重复试发。" },
            delegate(int tab) { return ExampleWindow("WeBridge   /   WorkBuddy",Column(
                Sketch(Label("主人私聊、本机试聊    可用",13,true),"#E2F2EB",tab == 0),Gap(12),
                Sketch(Label("群聊、普通私聊    暂未适配",13,true),"#FFFFFF",tab == 1))); });
        bool library = engine != "doubao";
        return Example(group ? "群聊回复" : "好友私聊",new[] { "触发方式","聊天权限","以后调整" },
            new[] { at ? "请用微信的 @ 功能选中小号。主人在群里发言，也只使用这个群的权限。" :
                    group ? "现在选了「收到消息就回复」。即使没有 @，也可能触发回复。" : "好友不用 @。每条私聊和每个群各自保存对话。",
                "勾选「处理附件」后才能处理这段聊天里的文件。" + (engine == "codex" ? "Codex 的普通会话不开放联网搜索。" :
                    engine == "doubao" ? "豆包能否搜索还取决于客户端模式。" : "勾选「联网搜索」可让 DSH 查公开资料。"),
                library ? "需要查本机资料时，只授权专用文件夹。确认授权会开启该聊天的资料库检索。" :
                    "可在「微信桥接 → 已接入」随时调整权限或暂停这段聊天。" },
            delegate(int tab) {
                string chat = group ? "周末小队" : "小林";
                if (tab == 0) return ExampleWindow("电脑微信   /   " + chat,Column(
                    group ? Label("小林",11,false,"#617A75") : Gap(2), Gap(4), Balloon("周末几点出发？",false),
                    Gap(10),at ? (UIElement)Balloon("@回复小号  帮我列个清单",false,true) : Gap(2),
                    Gap(10),Balloon(at ? "水、防晒霜，还有充电宝。" : "大家觉得九点怎么样？",true)));
                if (tab == 1) return ExampleWindow("WeBridge   /   聊天权限",Column(
                    Sketch(Label("默认    聊天与看图",13,true),"#E2F2EB",true),Gap(12),
                    Label("□  处理附件 · 读取与回传",13),Gap(10),
                    Label(engine == "codex" ? "资料库需要单独授权文件夹" : "□  联网搜索 · DSH / 豆包",13)));
                return ExampleWindow("WeBridge   /   微信桥接",Column(Label("已接入",15,true),Gap(10),
                    Sketch(Column(Label(chat,14,true),Gap(5),HelpText(at ? "被 @ 时回复" : "收到消息就回复"),
                        Gap(10),Label(library ? "设置资料库     暂停     记录" : "暂停     记录",12,true,"#0F665C")),"#FBFDFC",true)));
            });
    }
}
