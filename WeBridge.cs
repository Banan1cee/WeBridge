using System;
using System.Collections;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using Forms = System.Windows.Forms;

[assembly: System.Reflection.AssemblyTitle("WeBridge")]
[assembly: System.Reflection.AssemblyProduct("WeBridge")]
[assembly: System.Reflection.AssemblyVersion("1.4.1.0")]

internal static class Program
{
    [STAThread]
    private static int Main(string[] args)
    {
        var app = new Application();
        bool selfTest = args.Contains("--self-test");
        bool preview = args.Contains("--ui-preview");
        bool acquired;
        using (var instance = new Mutex(true, @"Local\Webrige", out acquired))
        {
            if (!acquired && !selfTest && !preview)
            {
                MessageBox.Show("WeBridge 已在运行。", "WeBridge");
                return 1;
            }
            var window = new WorkspaceWindow(selfTest || preview);
            if (selfTest)
            {
                window.VerifyPages();
                return WorkspaceWindow.VerifyRuntime(true) ? 0 : 1;
            }
            return app.Run(window);
        }
    }
}

internal sealed partial class WorkspaceWindow : Window
{
    private const string PreviewId = "@webrige-preview";
    private readonly string root = AppDomain.CurrentDomain.BaseDirectory;
    private readonly string state = ResolveState();

    private static string ResolveState()
    {
        string fromEnvironment = Environment.GetEnvironmentVariable("WEBRIDGE_STATE")
            ?? Environment.GetEnvironmentVariable("WEBRIGE_STATE");
        if (!string.IsNullOrEmpty(fromEnvironment))
        {
            string full = Path.GetFullPath(fromEnvironment);
            if (IsAscii(full)) return full;
        }
        string install = AppDomain.CurrentDomain.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar);
        string preferred = Path.Combine(install, "state");
        if (IsAscii(preferred)) return preferred;
        string drive = Path.GetPathRoot(install);
        string legacyDriveState = Path.Combine(drive, "WebrigeData");
        string appData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string legacyAppData = Path.Combine(appData, "Webrige");
        if (IsAscii(legacyDriveState) && Directory.Exists(legacyDriveState)) return legacyDriveState;
        if (Directory.Exists(legacyAppData)) return legacyAppData;
        string fallback = Path.Combine(drive, "WeBridgeData");
        return IsAscii(fallback) ? fallback : Path.Combine(appData, "WeBridge");
    }

    private static bool IsAscii(string value)
    {
        foreach (char ch in value) if (ch > 127) return false;
        return true;
    }
    private readonly JavaScriptSerializer json = new JavaScriptSerializer { MaxJsonLength = 4000000 };
    private readonly Dictionary<string, object> settings = new Dictionary<string, object>();
    private readonly Dictionary<string, List<Dictionary<string, object>>> histories = new Dictionary<string, List<Dictionary<string, object>>>();
    private readonly List<Dictionary<string, object>> contacts = new List<Dictionary<string, object>>();
    private readonly List<Dictionary<string, object>> projects = new List<Dictionary<string, object>>();
    private readonly List<string> activity = new List<string>();
    private readonly Dictionary<string, Button> navigation = new Dictionary<string, Button>();
    private readonly Dictionary<string, string[]> pages = new Dictionary<string, string[]>
    {
        {"home", new[]{"工作台", "\uE80F"}}, {"persona", new[]{"人设", "\uE77B"}},
        {"wechat", new[]{"微信桥接", "\uE8BD"}}, {"history", new[]{"聊天记录", "\uE81C"}},
        {"tasks", new[]{"发送任务", "\uE9D5"}},
        {"engine", new[]{"模型与推理", "\uE7F4"}}, {"voice", new[]{"语音", "\uE720"}},
        {"stickers", new[]{"表情包", "\uE76E"}}, {"diagnostics", new[]{"诊断", "\uE9D9"}}
    };
    private readonly Grid viewport = new Grid();
    private Func<bool> personaDraftDirty;
    private readonly TextBlock pageTitle = new TextBlock();
    private readonly TextBlock topState = new TextBlock();
    private string currentPage = "home";
    private string harnessPath = "";
    private string codexPath = "";
    private readonly List<Dictionary<string, object>> wechatAccounts = new List<Dictionary<string, object>>();
    private string SelectedAccount { get { return Text(settings, "wechatAccount"); } }
    private string SelectedAccountId { get { return System.Text.RegularExpressions.Regex.Replace(SelectedAccount, @"_\w{4}$", ""); } }
    private bool accountScanRequested, accountCatalogLoaded, windowVerified, uiaReady;
    private string accountWindowReason = "";
    private string liveAccountName = "";
    private string bridgeStatus = "已停止";
    private string bridgeState = "stopped";
    private string engineStatus = "待启动";
    private string historyChat = "";
    private List<Dictionary<string, object>> recentTasks = new List<Dictionary<string, object>>();
    private TextBlock taskSummary;
    private StackPanel taskRows;
    private bool onlyIssues;
    private TextBlock sessionNotice;
    private TextBlock bridgeValue, engineValue, accountStatus, uiaStatus;
    private ScrollViewer conversationScroll;
    private StackPanel conversationPanel;
    private ComboBox contactPicker;
    private TextBox contactSearch;
    private TextBox previewDraft;
    private ComboBox approvalPicker;
    private TextBox approvalSearch;
    private Process service;
    private bool attachPending;
    private bool closing;
    private System.Media.SoundPlayer voiceSample;

    internal WorkspaceWindow(bool testing)
    {
        testingAppearance = testing;
        using (var file = File.OpenRead(Path.Combine(root, "Theme.xaml")))
            Resources.MergedDictionaries.Add((ResourceDictionary)XamlReader.Load(file));
        Title = "WeBridge";
        Width = 1140;
        Height = Math.Min(790, SystemParameters.WorkArea.Height);
        MinWidth = 900;
        MinHeight = Math.Min(650, SystemParameters.WorkArea.Height);
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        FontFamily = new FontFamily("Microsoft YaHei UI, Segoe UI");
        FontSize = 13;
        UseLayoutRounding = true;
        string icon = Path.Combine(root, "WeBridge.ico");
        if (File.Exists(icon)) Icon = BitmapFrame.Create(new Uri(icon));
        if (!testing) LoadSettings();
        ApplyAppearance(Text(settings, ThemeSetting) == "dark");
        Background = Brush("#F2F7F5");
        if (testing || HasAcknowledgedNotice(NoticeFile))
            OpenWorkspace(testing);
        else
            Content = WelcomeNotice();
        Closing += delegate(object sender, System.ComponentModel.CancelEventArgs args)
        {
            if (!handingOffUpdate && currentPage == "persona" && !ConfirmDiscardPersona())
            {
                args.Cancel = true;
                return;
            }
            if (updateDownload != null) updateDownload.Cancel();
            StopService();
        };
    }

    private void OpenWorkspace(bool testing)
    {
        Content = Shell();
        string selected = Environment.GetEnvironmentVariable("WEBRIGE_UI_RENDER_PAGE");
        Navigate(selected != null && pages.ContainsKey(selected) ? selected : "home");
        if (testing) return;
        if (IsLoaded) StartWorkspace();
        else Loaded += delegate { StartWorkspace(); };
    }

    private void StartWorkspace()
    {
        StartService();
        CheckReleaseInformation();
    }

    internal static bool VerifyRuntime(bool runPython)
    {
        string folder = AppDomain.CurrentDomain.BaseDirectory;
        foreach (string name in new[] { "python\\python.exe", "python\\python312.dll", "python\\python312.zip", "webridge.py", "media_features.py", "persona-runtime\\node.exe", "persona-runtime\\persona.cjs", "voice\\WeBridgeVoice.exe", "WeBridge.ico" })
            if (!File.Exists(Path.Combine(folder, name))) return false;
        if (!runPython) return true;
        try
        {
            using (var proc = Process.Start(new ProcessStartInfo(Path.Combine(folder, "python", "python.exe"), "-B -c \"import sqlite3; import ssl; print('OK')\"")
            { UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true, WorkingDirectory = folder }))
                return proc.WaitForExit(8000) && proc.ExitCode == 0 && proc.StandardOutput.ReadToEnd().Trim() == "OK";
        }
        catch (Exception) { return false; }
    }

    internal void VerifyPages()
    {
        foreach (string page in pages.Keys) Navigate(page);
        Navigate("home");
        if (bridgeStart == null || bridgeStop == null || bridgeRestart == null)
            throw new InvalidDataException("工作台缺少桥接控制。");
        if (ReplyAuthor(Record("state", "failed", "reply_kind", "file_feedback", "receipt", "  ·  发送结果待核对")) != "文件回传  ·  发送结果待核对" ||
            ReplyAuthor(Record("state", "failed")) != "引擎状态")
            throw new InvalidDataException("聊天记录未区分文件回传和引擎错误。");
        Navigate("engine");
        Pick(enginePicker, "codex");
        if (!EditingCodex || ModelKey != "codexModelChoice")
            throw new InvalidDataException("无法选择 Codex 引擎。");
        ApplyModelCatalog(Record("engine", "codex", "generation", modelGeneration,
            "models", new[] { Record("id", "local-a", "name", "Local A"), Record("id", "local-b", "name", "Local B") },
            "currentModel", "local-a", "currentReasoning", "low",
            "reasoning", new[] { Record("id", "low", "name", "low"), Record("id", "high", "name", "high") }));
        var defaultReasoning = reasoningPicker.Items[0] as ComboBoxItem;
        if (defaultReasoning == null || Convert.ToString(defaultReasoning.Content) != "默认 · 低")
            throw new InvalidDataException("Codex 默认推理档位显示有误。");
        Pick(reasoningPicker, "high");
        Pick(modelPicker, "local-b");
        if (reasoningPicker.IsEnabled || Selected(reasoningPicker) != "")
            throw new InvalidDataException("切换模型后保留了上一模型的推理档位。");
        ApplyModelCatalog(Record("engine", "codex", "generation", modelGeneration,
            "models", new[] { Record("id", "local-b", "name", "Local B") },
            "currentModel", "local-b", "currentReasoning", "", "reasoning", new object[0]));
        if (reasoningPicker.IsEnabled || Selected(modelPicker) != "local-b" || Selected(reasoningPicker) != "")
            throw new InvalidDataException("没有推理档位的模型不应附加推理设置。");
        PersonaPage(true);
        CheckGroupControls();
        settings["wechatAccount"] = "wxid_first_abcd";
        settings["routes"] = new[] { Record("id", "shared", "account", "wxid_first", "name", "当前账号"),
                                      Record("id", "shared", "account", "wxid_second", "name", "另一个账号") };
        Navigate("wechat");
        ReadEvent(json.Serialize(Record("event", "contacts", "accountDir", "wxid_second_ef01", "account", "wxid_second",
                                        "items", new[] { Record("wxid", "wrong", "name", "其他账号联系人") })));
        if (contactPicker.Items.Count != 0 || AccountRoutes().Count != 1 ||
            Text(AccountRoutes()[0], "name") != "当前账号")
            throw new InvalidDataException("微信桥接混入了其他账号的会话。");
        ReadEvent(json.Serialize(Record("event", "contacts", "accountDir", "wxid_first_abcd", "account", "wxid_first",
                                        "items", new[] { Record("wxid", "right", "name", "当前账号联系人") })));
        if (contactPicker.Items.Count != 1)
            throw new InvalidDataException("微信桥接未显示所选账号的联系人。");
        VerifyChatPanel();
        settings.Remove("wechatAccount");
        settings.Remove("routes");
        contacts.Clear();
        Navigate("diagnostics");
        ReadEvent(json.Serialize(Record("event", "diagnostic_report", "items", new[] {
            Record("name", "本地内核", "ok", true, "detail", "运行中"),
            Record("name", "UIA 可用", "ok", false, "detail", "控件树未就绪") })));
        if (diagnosticCheckList.Children.Count != 2 ||
            ((TextBlock)((DockPanel)diagnosticCheckList.Children[1]).Children[0]).Text != "✕")
            throw new InvalidDataException("诊断未标出失败检查。");
        diagnosticChecks.Clear();
        diagnosticHint = "";
        VerifyReleaseFeatures();
        VerifyAppearance();
        VerifyOnboarding();
        string selected = Environment.GetEnvironmentVariable("WEBRIGE_UI_RENDER_PAGE");
        Navigate(selected != null && pages.ContainsKey(selected) ? selected : "home");
        var visual = (UIElement)Content;
        visual.Measure(new Size(1140, 750));
        visual.Arrange(new Rect(0, 0, 1140, 750));
        visual.UpdateLayout();
        string capture = Environment.GetEnvironmentVariable("WEBRIGE_UI_RENDER");
        if (!String.IsNullOrWhiteSpace(capture))
        {
            var image = new RenderTargetBitmap(1140, 750, 96, 96, PixelFormats.Pbgra32);
            image.Render(visual);
            var encoder = new PngBitmapEncoder();
            encoder.Frames.Add(BitmapFrame.Create(image));
            using (var stream = File.Create(capture)) encoder.Save(stream);
        }
    }

    private static Dictionary<string, object> Record(params object[] args)
    {
        var result = new Dictionary<string, object>();
        for (int i = 0; i < args.Length; i += 2) result[(string)args[i]] = args[i + 1];
        return result;
    }

    private static object Value(Dictionary<string, object> row, string key)
    {
        object value;
        return row != null && row.TryGetValue(key, out value) ? value : null;
    }

    private static string Text(Dictionary<string, object> row, string key, string fallback = "")
    {
        return (Value(row, key) as string) ?? fallback;
    }

    private static List<Dictionary<string, object>> Items(object value)
    {
        var rows = value as IEnumerable;
        return rows == null || value is string ? new List<Dictionary<string, object>>() : rows.Cast<object>().OfType<Dictionary<string, object>>().ToList();
    }

    private Dictionary<string, object> Persona()
    {
        return Value(settings, "persona") as Dictionary<string, object> ?? Presets()[0];
    }

    private static Dictionary<string, object>[] Presets()
    {
        return new[] {
            Record("label", "自在聊天", "name", "小澄", "job", "自由撰稿人",
                "appearance", "栗色短发，常穿浅色衬衫和帆布鞋。", "background", "爱收集路上听到的故事，空闲时常逛书店和咖啡馆。",
                "personality", "亲切、好奇，有自己的想法。愿意接梗，也会认真听人说话。", "style", "像微信里熟悉的朋友。短句自然，少用套路和长段大道理。",
                "relationship", "是熟悉的朋友，叫我时用上下文里约定的称呼。", "instruction", ""),
            Record("label", "冷静搭档", "name", "青岚", "job", "项目协调员",
                "appearance", "黑色短发，常穿深色夹克，习惯带一本小记事本。", "background", "习惯把复杂项目的分工和时间理顺，喜欢用清单跟进。",
                "personality", "冷静、直接、靠谱。会指出不确定性。", "style", "先给结论，必要时补短步骤。可以有简短的冷幽默。",
                "relationship", "平等协作的搭档。", "instruction", ""),
            Record("label", "活泼一点", "name", "桃气", "job", "插画师",
                "appearance", "齐肩棕发，常戴一对不对称耳饰，喜欢亮色针织衫。", "background", "做插画时爱从日常小事里找灵感，经常和朋友分享好笑的片段。",
                "personality", "活泼、机灵，偶尔会调侃，但能分辨严肃场合。", "style", "像在微信发消息，短句，有节奏。适度使用表情和口语。",
                "relationship", "认识很久的朋友。", "instruction", ""),
            Record("label", "技术搭档", "name", "知行", "job", "软件工程师",
                "appearance", "黑框眼镜，常穿深灰色连帽衫。", "background", "做过桌面工具，遇到故障习惯先重现和检查日志，再决定改哪里。",
                "personality", "稳重、讲证据。", "style", "先说结论，再说明检查结果。", "relationship", "结对解决问题的同事。",
                "instruction", "处理代码问题时先看实际文件和运行结果，能验证的就验证。遇到不确定的地方说清依据。"),
            Record("label", "温柔陪伴", "name", "晚禾", "job", "书店店员",
                "appearance", "长发松松束起，常穿米色开衫。", "background", "喜欢安静的书店和散步，熟悉和朋友安静聊一会儿的节奏。",
                "personality", "温柔，有耐心，尊重界限。", "style", "短句，先回应对方的感受。", "relationship", "聊得来的朋友。",
                "instruction", "日常陪伴时以倾听为主。只有对方开口求助时，才给具体建议。"),
            Record("label", "群聊熟人", "name", "阿松", "job", "视频剪辑师",
                "appearance", "深色短发，常穿格子衬衫，背包里总有耳机。", "background", "混熟了几个兴趣群，喜欢看短片、接群友的梗，也乐于帮忙。",
                "personality", "轻松、会接梗，知道什么时候该认真。", "style", "自然口语，通常一两句。", "relationship", "熟悉的群友。",
                "instruction", "先辨认谁在说话和回复对象。被点名时直接答，认真问题给实质回答，避开固定口头禅。")
        };
    }

    private List<Dictionary<string, object>> Routes()
    {
        return Items(Value(settings, "routes"));
    }

    private List<Dictionary<string, object>> AccountRoutes()
    {
        string current = SelectedAccountId;
        return Routes().Where(row => current.Length > 0 && Text(row, "account") == current).ToList();
    }

    private void LoadSettings()
    {
        try
        {
            string path = Path.Combine(state, "settings.json");
            if (File.Exists(path))
                foreach (var pair in json.Deserialize<Dictionary<string, object>>(File.ReadAllText(path, Encoding.UTF8))) settings[pair.Key] = pair.Value;
            if (Text(settings, "engine") == "workbody") settings["engine"] = "workbuddy";
            else if (Text(settings, "engine") == "qwen") settings["engine"] = "deepseek";
            if (!settings.ContainsKey("routes") && Text(settings, "chatId").Length != 0 && Text(settings, "senderId").Length != 0)
            {
                string id = Text(settings, "chatId");
                settings["routes"] = new[] { Record("id", id, "name", "原有会话", "sender", Text(settings, "senderId"),
                                                     "mode", id.EndsWith("@chatroom") ? "at" : "auto", "enabled", true) };
            }
        }
        catch (Exception) { activity.Add("无法读取旧设置，已加载默认人设。"); }
    }

    private bool TrySaveSetting(string key, object value)
    {
        object previous;
        bool hadValue = settings.TryGetValue(key, out previous);
        settings[key] = value;
        if (Save()) return true;
        if (hadValue) settings[key] = previous;
        else settings.Remove(key);
        return false;
    }

    private bool Save()
    {
        try
        {
            Directory.CreateDirectory(state);
            string path = Path.Combine(state, "settings.json");
            string temp = Path.Combine(state, "settings.new");
            File.WriteAllText(temp, json.Serialize(settings), new UTF8Encoding(false));
            if (File.Exists(path)) File.Replace(temp, path, null);
            else File.Move(temp, path);
            return true;
        }
        catch (Exception) { Log("无法保存设置。请检查 WeBridge 的本地目录权限。"); return false; }
    }

    private TextBlock Label(string text, double size = 13, bool strong = false, string color = "#192A2D")
    {
        return new TextBlock { Text = text, FontSize = size, Foreground = Brush(color),
                               FontWeight = strong ? FontWeights.SemiBold : FontWeights.Normal, TextWrapping = TextWrapping.Wrap };
    }

    private Button Action(string text, Action callback, string style = "Action")
    {
        var button = new Button { Content = text, Style = (Style)FindResource(style), Margin = new Thickness(0, 0, 8, 0) };
        ButtonFeedback(button);
        button.Click += delegate { callback(); };
        return button;
    }

    private Border Card(UIElement body, string color = "#FFFFFF")
    {
        return new Border { Child = body, Background = color == "#FFFFFF" ? panelTint : Brush(color),
            BorderBrush = color == "#FFFFFF" ? panelLine : Brush("#DCE8E5"),
            BorderThickness = new Thickness(1), CornerRadius = new CornerRadius(14), Padding = new Thickness(18), Margin = new Thickness(0, 0, 0, 14) };
    }

    private static StackPanel Column(params UIElement[] items)
    {
        var panel = new StackPanel();
        foreach (var item in items) panel.Children.Add(item);
        return panel;
    }

    private static StackPanel Row(params UIElement[] items)
    {
        var panel = new StackPanel { Orientation = Orientation.Horizontal };
        foreach (var item in items) panel.Children.Add(item);
        return panel;
    }

    private static UIElement Gap(double height) { return new Border { Height = height }; }

    private readonly TextBlock pageSubtitle = new TextBlock();
    private readonly Border serviceBadge = new Border();
    private readonly Border serviceLight = new Border();
    private readonly Dictionary<string, Border> navDots=new Dictionary<string,Border>();

    private Grid Shell()
    {
        var shell=new Grid { Background=canvasTint };
        shell.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(196) });
        shell.ColumnDefinitions.Add(new ColumnDefinition());
        var sidebar=new DockPanel { Margin=new Thickness(13,22,13,18), LastChildFill=true };
        var logo=Mark("M2 6 L7.5 18 12 8 16.5 18 22 6",27,"#F6FFFC",2.85);
        var emblem=new Border { Width=37, Height=37, CornerRadius=new CornerRadius(11), Child=logo,
            Background=new LinearGradientBrush(Color.FromRgb(39,208,169),Color.FromRgb(7,135,135),57) };
        var word=ShortLine("WeBridge",20,true,"#F2F8F6");
        word.FontFamily=new FontFamily("Segoe UI");
        var brand=Row(emblem,Space(11),word);
        brand.Margin=new Thickness(8,0,0,22);
        DockPanel.SetDock(brand,Dock.Top);sidebar.Children.Add(brand);
        int versionParts=RunningVersion.Revision>0?4:3;
        var version=ShortLine("v"+RunningVersion.ToString(versionParts)+"   ·   正式版",11,false,"#94B7B9");
        version.Margin=new Thickness(11,8,0,0);
        DockPanel.SetDock(version,Dock.Bottom);sidebar.Children.Add(version);
        var footer=ReleaseFooter();
        DockPanel.SetDock(footer,Dock.Bottom);sidebar.Children.Add(footer);
        var entries=new StackPanel();
        var labels=new List<TextBlock>();
        var navIcons=new Dictionary<string,string> {
            {"home","M3 3 H10 V11 H3 Z M14 3 H21 V7 H14 Z M3 15 H10 V21 H3 Z M14 11 H21 V21 H14 Z"},
            {"wechat",ChatMark}, {"history",ClockMark},
            {"tasks","M4 5 H13 M4 11 H10 M4 17 H10 M13 15 L16 18 22 10"},
            {"persona",PersonMark}, {"engine",EngineMark},
            {"voice","M3 10 V14 M7.5 6 V18 M12 2 V22 M16.5 6 V18 M21 10 V14"},
            {"stickers","M21 11 V6 Q21 3 18 3 H6 Q3 3 3 6 V18 Q3 21 6 21 H13 L21 13 Z M13 21 V16 Q13 13 16 13 H21 M8 8 H8.2 M15 8 H15.2 M8 12 Q10 14 12 12"},
            {"diagnostics","M3 12 H7 L10 4 14 20 17 12 H21"}
        };
        foreach(string name in new[]{"home","wechat","history","tasks","persona","engine","voice","stickers","diagnostics"})
        {
            string key=name;
            if(name=="home" || name=="persona" || name=="diagnostics"){
                var group=ShortLine(name=="home"?"工作空间":name=="persona"?"助理配置":"系统",11.5,true,"#8CA9B4");
                group.Margin=new Thickness(13,name=="home"?4:19,0,9);
                labels.Add(group);entries.Children.Add(group);
            }
            var icon=Mark(navIcons[name],18.5,"#B5D6D6",1.8);
            var label=ShortLine(pages[name][0],13.5,true,"#EBF5F6");
            var nav=Action("",delegate{ Navigate(key); },"Nav");
            var indicator=new Border { Width=3, Height=15, Background=Brush("#54E4C1"),
                CornerRadius=new CornerRadius(2),VerticalAlignment=VerticalAlignment.Center };
            navDots[key]=indicator;
            nav.Content=Row(indicator,Space(11),icon,Space(12),label);
            nav.Padding=new Thickness(0,6,5,6);
            nav.MinHeight=40;
            nav.Margin=new Thickness(0,0,0,3);
            AutomationProperties.SetName(nav,pages[name][0]);
            navigation[key]=nav;
            entries.Children.Add(nav);
        }
        var menu=new ScrollViewer { Content=entries, VerticalScrollBarVisibility=ScrollBarVisibility.Auto,
                                      HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled };
        menu.SizeChanged+=delegate {
            bool compact=menu.ActualHeight<494;
            foreach(var nav in navigation.Values) {
                nav.MinHeight=compact?35:40;
                nav.Margin=new Thickness(0,0,0,compact?1:3);
            }
            foreach(var group in labels) group.Margin=new Thickness(13,group==labels[0]?4:compact?8:19,0,compact?5:9);
        };
        sidebar.Children.Add(menu);
        var rail=new LinearGradientBrush(Color.FromRgb(16,50,54),Color.FromRgb(15,29,46),81);
        rail.GradientStops.Add(new GradientStop(Color.FromRgb(17,37,49),.64));
        var brandPanel=new Grid { Background=rail,ClipToBounds=true };
        brandPanel.Children.Add(new Border{Height=230,Width=250,HorizontalAlignment=HorizontalAlignment.Left,
            VerticalAlignment=VerticalAlignment.Top, Margin=new Thickness(-70,-96,0,0),IsHitTestVisible=false,
            Background=new RadialGradientBrush(Color.FromArgb(70,34,167,152),Color.FromArgb(0,34,167,152)) });
        brandPanel.Children.Add(sidebar);
        shell.Children.Add(brandPanel);
        var work=new DockPanel { LastChildFill=true };
        Grid.SetColumn(work,1);
        var header=new DockPanel {Margin=new Thickness(25,13,25,0),LastChildFill=true};
        topState.FontSize=12;
        topState.VerticalAlignment=VerticalAlignment.Center;
        serviceLight.Width=serviceLight.Height=7;
        serviceLight.CornerRadius=new CornerRadius(4);
        serviceLight.VerticalAlignment=VerticalAlignment.Center;
        serviceBadge.CornerRadius=new CornerRadius(14);
        serviceBadge.Padding=new Thickness(11,5,11,5);
        serviceBadge.Child=Row(serviceLight,Space(7),topState);
        serviceBadge.Margin=new Thickness(0,0,6,0);
        serviceBadge.VerticalAlignment=VerticalAlignment.Center;
        var topActions=Row(serviceBadge,GuideButton(),AnnouncementButton(),ThemeButton());
        topActions.VerticalAlignment=VerticalAlignment.Center;
        DockPanel.SetDock(topActions,Dock.Right);
        header.Children.Add(topActions);
        pageTitle.FontSize=22;pageTitle.FontWeight=FontWeights.Bold;
        pageTitle.Foreground=Brush("#192A2D");
        pageSubtitle.FontSize=12;pageSubtitle.Foreground=Brush(MutedInk);
        pageSubtitle.TextWrapping=TextWrapping.NoWrap;pageSubtitle.TextTrimming=TextTrimming.CharacterEllipsis;
        pageSubtitle.Margin=new Thickness(0,3,12,0);
        var heading=Column(pageTitle,pageSubtitle);
        heading.VerticalAlignment=VerticalAlignment.Center;
        header.Children.Add(heading);
        header.MinHeight=44;
        DockPanel.SetDock(header,Dock.Top);
        work.Children.Add(header);
        var guide=GuideStrip();
        DockPanel.SetDock(guide,Dock.Top);
        work.Children.Add(guide);
        work.Children.Add(viewport);
        shell.Children.Add(work);
        var popups=ReleasePopups();
        Grid.SetColumn(popups,1);
        shell.Children.Add(popups);
        return shell;
    }
    private void Navigate(string key)
    {
        ShowPage(key, GuideStep.None);
    }

    private void ShowPage(string key, GuideStep step)
    {
        if (currentPage == "persona" && !ConfirmDiscardPersona()) return;
        if (key != "wechat" || guiding || step != GuideStep.None) weChatSection = 0;
        refreshWeChatStrip = refreshJoinChoice = refreshJoinedRows = null;
        joinDraft = null;
        guideStep = step;
        guideStatus = null;
        refreshNickname = null;
        ShowGuideProgress();
        personaDraftDirty = null;
        currentPage = key;
        pageTitle.Text = pages[key][0];
        pageSubtitle.Visibility=Visibility.Collapsed;
        foreach(var nav in navigation)
        {
            bool active=nav.Key==key;
            nav.Value.Background=Brush(active?"#285A55":"#00FFFFFF");
            navDots[nav.Key].Opacity=active?1:0;
        }
        viewport.Children.Clear();
        contactPicker = null;
        contactSearch = null;
        approvalPicker = null;
        approvalSearch = null;
        conversationPanel = null;
        taskSummary = null;
        taskRows = null;
        bridgeValue = engineValue = null;
        if (diagnosticTimer != null) { diagnosticTimer.Stop(); diagnosticTimer = null; }
        bridgeStart = bridgeStop = bridgeRestart = null;
        refreshEngineWorkspaceChoices = null;
        accountStatus = uiaStatus = null;
        enginePicker = modelPicker = reasoningPicker = null;
        voiceDevicePicker = null;
        UIElement body;
        switch (key)
        {
            case "persona": body = guiding ? GuidePersonaPage() : PersonaPage(); break;
            case "wechat": body = WeChatPage(); break;
            case "tasks": body = TasksPage(); break;
            case "history": body = HistoryPage(); break;
            case "engine": body = EnginePage(); break;
            case "voice": body = VoicePage(); break;
            case "stickers": body = StickersPage(); break;
            case "diagnostics": body = DiagnosticPage(); break;
            default: body = HomePage(); break;
        }
        if (key == "persona" && !guiding) viewport.Children.Add(body);
        else viewport.Children.Add(new ScrollViewer { Content = body, VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
                                                     Padding = new Thickness(23, 16, 23, 12), HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled });
        EnterPage(viewport.Children[0]);
        Status();
    }

    private bool ConfirmDiscardPersona()
    {
        return personaDraftDirty == null || !personaDraftDirty() ||
            MessageBox.Show(this, "人设有未保存的修改。要放弃这些修改吗？", "未保存的人设",
                            MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No) == MessageBoxResult.Yes;
    }

    private StackPanel Page(string title, string subtitle)
    {
        pageTitle.Text=title;
        pageSubtitle.Text=subtitle;
        pageSubtitle.ToolTip=subtitle;
        pageSubtitle.Visibility=Visibility.Visible;
        return Column();
    }

    private void Status()
    {
        if (guideStatus != null) guideStatus();
        if (refreshNickname != null) refreshNickname();
        topState.Text = "桥接" + bridgeStatus;
        bool live=bridgeState=="running";
        serviceBadge.Background=Brush(live?"#D7F3E8":"#E8EFEE");
        serviceLight.Background=Brush(live?"#12AB86":"#94A0B1");
        topState.Foreground=Brush(live?"#126D4D":"#52686B");
        if (bridgeValue != null) bridgeValue.Text = bridgeStatus;
        if (engineValue != null) engineValue.Text = engineStatus;
        if (bridgeStart != null) bridgeStart.IsEnabled = bridgeState == "stopped";
        if (accountStatus != null)
        {
            var row = wechatAccounts.FirstOrDefault(item => Text(item, "account") == SelectedAccount);
            string display = liveAccountName.Length > 0 ? liveAccountName : Text(row, "name");
            accountStatus.Text = SelectedAccount.Length == 0 ? "请选择用来收发消息的微信账号" :
                "当前选择 · " + (display.Length > 0 ? display + " · " + SelectedAccountId : SelectedAccountId);
        }
        if (uiaStatus != null)
            uiaStatus.Text = windowVerified ? (uiaReady ? "已核验账号窗口 · UIA 可用" : "账号已核验 · 等待微信开放聊天控件，来消息时自动重查") :
                (bridgeState == "stopped" ? "启动桥接后核验账号窗口" :
                 (accountWindowReason.Length > 0 ? accountWindowReason : "正在核验所选账号的窗口"));
        if (bridgeStop != null) bridgeStop.IsEnabled = bridgeState == "starting" || bridgeState == "running";
        if (bridgeRestart != null) bridgeRestart.IsEnabled = bridgeState == "running" ||
            (bridgeState == "stopped" && SelectedAccount.Length > 0);
        if(refreshWeChatStrip!=null)refreshWeChatStrip();
    }

    private UIElement HomePage()
    {
        var wrap = new StackPanel();
        var identity = Persona();
        var hero = new Grid();
        hero.ColumnDefinitions.Add(new ColumnDefinition());
        hero.ColumnDefinitions.Add(new ColumnDefinition { Width = GridLength.Auto });
        var title = ShortLine(Text(identity, "name", "小澄"), 28, true, "#F6FFFC");
        var description = ShortLine(Text(identity, "personality", "亲切、好奇，有自己的想法。"), 13, false, "#D2F0E7");
        description.ToolTip = description.Text;
        var profile = Column(Label("当前助理", 12, true, "#A6E9D6"), Gap(4), title, Gap(6), description);
        profile.Margin = new Thickness(26, 21, 28, 21);
        profile.VerticalAlignment = VerticalAlignment.Center;
        hero.Children.Add(profile);
        var personaButton = IconText("调整人设",PersonMark,delegate { Navigate("persona"); },"Action","#F6FFFC");
        personaButton.VerticalAlignment = VerticalAlignment.Center;
        personaButton.Margin = new Thickness(0, 0, 24, 0);
        personaButton.Foreground = Brushes.White;
        personaButton.Background = Brush("#2920FAD6");
        personaButton.BorderBrush = Brush("#82FFFFFF");
        Grid.SetColumn(personaButton, 1);
        hero.Children.Add(personaButton);
        var layers = new Grid { MinHeight = 132 };
        layers.Children.Add(Aurora());
        layers.Children.Add(hero);
        layers.SizeChanged += delegate { layers.Clip = new RectangleGeometry(new Rect(layers.RenderSize), 17, 17); };
        var heroCard = Card(layers, "#14574F");
        var gradient = new LinearGradientBrush(Color.FromRgb(12, 54, 60), Color.FromRgb(27, 67, 105), 10);
        gradient.GradientStops.Add(new GradientStop(Color.FromRgb(12, 108, 104), .55));
        heroCard.Background = gradient;
        heroCard.Padding = new Thickness(0);
        heroCard.BorderThickness = new Thickness(0);
        wrap.Children.Add(heroCard);
        bridgeValue = ShortLine(bridgeStatus, 17, true);
        engineValue = ShortLine(engineStatus, 17, true);
        var row = new Grid();
        row.ColumnDefinitions.Add(new ColumnDefinition());
        row.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(13) });
        row.ColumnDefinitions.Add(new ColumnDefinition());
        bridgeStart = Action("启动桥接", Attach, "AccentAction");
        bridgeStop = Action("停止桥接", delegate { BridgeCommand("detach"); });
        bridgeRestart = Action("重启桥接", delegate { BridgeCommand("restart_bridge"); });
        var bridgeActions = new WrapPanel();
        foreach (var button in new[] { bridgeStart, bridgeStop, bridgeRestart,
            IconText("管理会话",TuneMark,delegate { Navigate("wechat"); },"SoftAction",ChatColor) })
        {
            button.Padding = new Thickness(10, 6, 10, 6);
            button.Margin = new Thickness(0, 2, 6, 2);
            bridgeActions.Children.Add(button);
        }
        refreshWeChatStrip=delegate {
            bool stopped=bridgeState=="stopped" || bridgeState=="stopping";
            bridgeStart.Visibility=stopped?Visibility.Visible:Visibility.Collapsed;
            bridgeStop.Visibility=stopped?Visibility.Collapsed:Visibility.Visible;
            bridgeRestart.Visibility=bridgeState=="running"?Visibility.Visible:Visibility.Collapsed;
            engineValue.ToolTip=engineStatus;
        };
        var engineButton=IconText("选择模型与推理",TuneMark,delegate { Navigate("engine"); },"SoftAction",ChatColor);
        engineButton.HorizontalAlignment=HorizontalAlignment.Left;
        var left = Card(Column(Ends(Column(Label("微信桥接  ·  已接入 "+AccountRoutes().Count+" 个聊天",12,true,MutedInk), Gap(3),
                    bridgeValue),Pictogram(ChatMark,ChatColor,"#E2F2EB",39)),Gap(11),bridgeActions));
        var right = Card(Column(Ends(Column(Label(EngineLabel(Text(settings,"engine")),12,true,MutedInk), Gap(3),
                    engineValue),Pictogram(EngineMark,"#5067B3","#EAF0FF",39)),Gap(13),engineButton));
        Grid.SetColumn(right, 2);
        row.Children.Add(left);
        row.Children.Add(right);
        wrap.Children.Add(row);
        taskSummary = Label("", 12, true, "#52686B");
        taskSummary.VerticalAlignment = VerticalAlignment.Center;
        var strip = new DockPanel { LastChildFill = true, Margin = new Thickness(3, 0, 0, 12) };
        var openTasks = Action("查看发送任务", delegate { onlyIssues = false; Navigate("tasks"); });
        DockPanel.SetDock(openTasks, Dock.Right);
        strip.Children.Add(openTasks);
        strip.Children.Add(taskSummary);
        wrap.Children.Add(strip);
        RenderTasks();
        Send(Record("type", "tasks"), false);
        var draft = Editor("", false);
        previewDraft = draft;
        draft.ToolTip = "输入一句话，试聊内容只显示在这里";
        var composer = new DockPanel { LastChildFill = true };
        Action send = delegate { if (!String.IsNullOrWhiteSpace(draft.Text) && Send(Record("type", "preview", "text", draft.Text.Trim()))) draft.Clear(); };
        var sendButton = Action("发送", send, "AccentAction");
        sendButton.Margin = new Thickness(10, 0, 0, 0);
        DockPanel.SetDock(sendButton, Dock.Right);
        composer.Children.Add(sendButton);
        composer.Children.Add(HintField(draft,"输入消息，按 Enter 试聊"));
        draft.KeyDown += delegate(object sender, KeyEventArgs args) { if (args.Key == Key.Enter) { args.Handled = true; send(); } };
        wrap.Children.Add(Card(Column(Label("本机试聊", 16, true), Gap(3), Label("试聊不会发到微信。", 12, false, "#52686B"), Gap(8),
                                      ConversationArea(132), Gap(10), composer)));
        RenderHistory(PreviewId);
        Send(Record("type", "history", "chat", PreviewId), false);
        return wrap;
    }

    private static TextBox Editor(string text, bool multi, double height = 70)
    {
        return new TextBox { Text = text, AcceptsReturn = multi, Height = multi ? height : Double.NaN,
                             VerticalScrollBarVisibility = multi ? ScrollBarVisibility.Auto : ScrollBarVisibility.Disabled };
    }

    private void Field(StackPanel page, string label, Control input)
    {
        page.Children.Add(Label(label, 13, true));
        page.Children.Add(Gap(5));
        page.Children.Add(input);
        page.Children.Add(Gap(12));
    }

    private Grid Pair(UIElement first, UIElement second, double ratio=1)
    {
        var row=new Grid();
        row.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(ratio,GridUnitType.Star) });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(14) });
        row.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(1,GridUnitType.Star) });
        Grid.SetColumn(second,2);
        row.Children.Add(first);
        row.Children.Add(second);
        return row;
    }

    private Grid Fields(string label,Control first,string other,Control second)
    {
        var left=Column();var right=Column();
        Field(left,label,first); Field(right,other,second);
        return Pair(left,right);
    }

    private List<Dictionary<string,object>> BuiltInPersonas()
    {
        return OriginalPresets().Concat(Presets()).ToList();
    }

    private List<Dictionary<string,object>> PersonaChoices(List<Dictionary<string,object>> builtIn)
    {
        return builtIn.Concat(Items(Value(settings, "savedPersonas"))).ToList();
    }

    private Action refreshNickname;

    private string ReplyNickname()
    {
        string nickname = liveAccountName.Trim();
        if (bridgeState != "running" || !windowVerified || SelectedAccountId.Length == 0 ||
            nickname == SelectedAccount || nickname == SelectedAccountId ||
            nickname.StartsWith("wxid_", StringComparison.OrdinalIgnoreCase)) return "";
        return nickname;
    }

    private UIElement PersonaNameField(TextBox name, bool verify = false)
    {
        AutomationProperties.SetName(name, "助手名字");
        var use = Action("使用微信昵称", delegate {
            string nickname = ReplyNickname();
            if (nickname.Length > 0) name.Text = nickname;
        });
        use.Margin = new Thickness(8,0,0,0);
        use.Padding = new Thickness(9,5,9,5);
        var line = new DockPanel();
        DockPanel.SetDock(use, Dock.Right);
        line.Children.Add(use);
        line.Children.Add(name);
        var hint = HelpText("");
        Action refresh = delegate {
            string nickname = ReplyNickname();
            bool known = nickname.Length != 0;
            bool same = known && name.Text.Trim() == nickname;
            use.Visibility = known ? Visibility.Visible : Visibility.Collapsed;
            use.IsEnabled = !same;
            hint.Foreground = Brush(same ? "#0F665C" : "#9C4542");
            hint.Text = same ? "已与回复账号的微信昵称一致。若群里另设了昵称，也请核对。"
                : (known ? "当前回复账号的微信昵称是「" + nickname + "」。" : "") +
                  "请与电脑上负责回复的微信昵称保持一致，避免群聊漏回 @。不要填主人名字或 wxid。";
        };
        if (!verify) refreshNickname = refresh;
        name.TextChanged += delegate { refresh(); };
        refresh();
        return Column(Label("助手名字",13,true),Gap(5),line,Gap(5),hint,Gap(12));
    }

    private UIElement PersonaPage(bool verifyPresets = false)
    {
        var wrap = Page("人设", "同一套人设用于微信聊天、工具任务和本机试聊。");
        var current = Persona();
        var card = new StackPanel();
        const string customTitle = "完全自定义提示词";
        bool startsCustom = Text(current, "promptMode") == "custom";
        var mode = new ComboBox { ItemsSource = new[] { "预设和字段", customTitle }, SelectedIndex = startsCustom ? 1 : 0 };
        var builtIn = BuiltInPersonas();
        var choices = PersonaChoices(builtIn);
        var presets = new ComboBox { ItemsSource = choices.Select(PersonaTitle).ToList(), SelectedIndex = -1 };
        card.Children.Add(Fields("编辑方式",mode,"从预设载入",presets));
        var name = Editor(Text(current, "name"), false);
        card.Children.Add(PersonaNameField(name, verifyPresets));
        var standardPanel = new StackPanel();
        var customPanel = new StackPanel();
        card.Children.Add(standardPanel);
        card.Children.Add(customPanel);
        var fullPrompt = Editor(Text(current, "fullPrompt"), true, 260);
        var customName = Editor(Text(current, "fullPromptLabel", startsCustom ? Text(current, "label") : ""), false);
        customPanel.Children.Add(Label("完整自定义模式下，模型按下方提示词扮演角色。改助手名字后，请同步修改提示词里的称呼。", 12, false, "#617A75"));
        Field(customPanel, "自定义提示词", fullPrompt);
        Field(customPanel, "预设名称（可选）", customName);
        System.Action updateMode = delegate
        {
            bool custom = mode.SelectedIndex == 1;
            standardPanel.Visibility = custom ? Visibility.Collapsed : Visibility.Visible;
            customPanel.Visibility = custom ? Visibility.Visible : Visibility.Collapsed;
        };
        mode.SelectionChanged += delegate { updateMode(); };
        updateMode();
        var personality = Editor(Text(current, "personality"), true, 72);
        var style = Editor(Text(current, "style"), true, 66);
        var relationship = Editor(Text(current, "relationship"), true, 60);
        var instructions = Editor(Text(current, "instruction"), true, 82);
        var age = Editor(Convert.ToString(Value(current, "age") ?? 23), false);
        var job = Editor(Text(current, "job"), false);
        var looks = Editor(Text(current, "appearance"), true, 62);
        var background = Editor(Text(current, "background"), true, 62);
        var owner = Editor(Text(current, "ownerName", "主人"), false);
        var privateLimit = Editor(Convert.ToString(Value(current, "privateMaxChars") ?? 280), false);
        var groupLimit = Editor(Convert.ToString(Value(current, "groupMaxChars") ?? 100), false);
        var emoji = new ComboBox { ItemsSource = new[] { "关", "少", "正常", "多" }, SelectedItem = Text(current, "emoji", "正常") };
        var proactive = Toggle("主动延伸话题", Preference(current, "proactive", true));
        var opinions = Toggle("主动表达观点", Preference(current, "opinions", true));
        var roast = Toggle("对本人使用顶嘴人格", Preference(current, "masterRoast"));
        var preserved = current;
        var identityLeft = new StackPanel();
        Field(identityLeft, "职业", job);
        Field(identityLeft, "外观", looks);
        Field(identityLeft, "性格", personality);
        var identityRight = new StackPanel();
        Field(identityRight, "年龄", age);
        Field(identityRight, "背景", background);
        Field(identityRight, "说话方式", style);
        var identity = new Grid();
        identity.ColumnDefinitions.Add(new ColumnDefinition());
        identity.ColumnDefinitions.Add(new ColumnDefinition { Width = new GridLength(16) });
        identity.ColumnDefinitions.Add(new ColumnDefinition());
        Grid.SetColumn(identityRight, 2);
        identity.Children.Add(identityLeft);
        identity.Children.Add(identityRight);
        standardPanel.Children.Add(identity);
        Field(standardPanel, "你们的关系和称呼", relationship);
        Field(standardPanel, "对本人的称呼", owner);
        Field(standardPanel, "私聊回复字数", privateLimit);
        Field(standardPanel, "群聊回复字数", groupLimit);
        Field(standardPanel, "颜文字用量", emoji);
        standardPanel.Children.Add(Row(proactive, opinions, roast));
        standardPanel.Children.Add(Gap(8));
        standardPanel.Children.Add(new Expander { Header = "补充提示词", Content = instructions });
        int loadedPreset = -1;
        bool changingPreset = false;
        System.Action presetLoaded = delegate { };
        presets.SelectionChanged += delegate
        {
            int index = presets.SelectedIndex;
            if (changingPreset || index < 0) return;
            if (!verifyPresets && !ConfirmDiscardPersona())
            {
                changingPreset = true;
                presets.SelectedIndex = loadedPreset;
                changingPreset = false;
                return;
            }
            loadedPreset = index;
            var row = choices[index];
            preserved = row;
            name.Text = Text(row, "name"); personality.Text = Text(row, "personality"); style.Text = Text(row, "style");
            relationship.Text = Text(row, "relationship"); instructions.Text = Text(row, "instruction");
            age.Text = Convert.ToString(Value(row, "age") ?? 23);
            job.Text = Text(row, "job"); looks.Text = Text(row, "appearance"); background.Text = Text(row, "background");
            owner.Text = Text(row, "ownerName", "主人");
            privateLimit.Text = Convert.ToString(Value(row, "privateMaxChars") ?? 280);
            groupLimit.Text = Convert.ToString(Value(row, "groupMaxChars") ?? 100);
            emoji.SelectedItem = Text(row, "emoji", "正常");
            proactive.IsChecked = Preference(row, "proactive", true);
            opinions.IsChecked = Preference(row, "opinions", true); roast.IsChecked = Preference(row, "masterRoast");
            bool custom = Text(row, "promptMode") == "custom";
            if (custom)
            {
                fullPrompt.Text = Text(row, "fullPrompt");
                customName.Text = Text(row, "label");
            }
            mode.SelectedIndex = custom ? 1 : 0;
            presetLoaded();
        };
        Func<Dictionary<string, object>> currentFields = delegate
        {
            bool custom = mode.SelectedIndex == 1;
            string title = custom ? customName.Text.Trim() : name.Text.Trim();
            if (custom && title.Length == 0) title = customTitle;
            var fields = NormalizePersona(preserved, name.Text.Trim());
            foreach (var kv in Record("label", title, "name", name.Text.Trim(), "personality", personality.Text.Trim(),
                          "style", style.Text.Trim(), "relationship", relationship.Text.Trim(), "instruction", instructions.Text.Trim(),
                          "promptMode", custom ? "custom" : "preset", "fullPrompt", fullPrompt.Text.Trim(), "fullPromptLabel", customName.Text.Trim(),
                          "age", BoundedInteger(age.Text, 23, 1, 120), "job", job.Text.Trim(), "appearance", looks.Text.Trim(),
                          "background", background.Text.Trim(), "ownerName", owner.Text.Trim(), "emoji", emoji.SelectedItem as string ?? "正常",
                          "privateMaxChars", BoundedInteger(privateLimit.Text, 280, 40, 800),
                          "groupMaxChars", BoundedInteger(groupLimit.Text, 100, 20, 300),
                          "proactive", proactive.IsChecked == true, "opinions", opinions.IsChecked == true, "masterRoast", roast.IsChecked == true))
                fields[kv.Key] = kv.Value;
            return fields;
        };
        if (verifyPresets)
        {
            if (!builtIn.Any(p => Text(p,"name") == "大肥鱼")) throw new InvalidDataException("缺少随包的人设预设。");
            for (int index = 0; index < builtIn.Count; index++)
            {
                presets.SelectedIndex = index;
                var fields = currentFields();
                foreach (string key in new[] { "job", "appearance", "personality", "background", "style" })
                {
                    string actual = Text(fields, key);
                    if (String.IsNullOrWhiteSpace(actual) || actual != Text(builtIn[index], key))
                        throw new InvalidDataException("人设预设载入失败：" + Text(builtIn[index], "label") + "/" + key);
                }
            }
            mode.SelectedIndex = 1;
            fullPrompt.Text = "自定义人物设定。";
            var custom = NormalizePersona(currentFields(), customTitle);
            if (Text(custom, "promptMode") != "custom" || Text(custom, "fullPrompt") != fullPrompt.Text ||
                customPanel.Visibility != Visibility.Visible || standardPanel.Visibility != Visibility.Collapsed)
                throw new InvalidDataException("完全自定义提示词载入失败。");
            return wrap;
        }
        var feedback = Label("", 12, false, "#0F665C");
        var activePersona = Label("", 13, true);
        var draftState = Label("", 12, false, "#52686B");
        string savedDraft = json.Serialize(currentFields());
        Func<bool> isDirty = delegate { return json.Serialize(currentFields()) != savedDraft; };
        personaDraftDirty = isDirty;
        System.Action updateDraftState = delegate
        {
            var applied = Persona();
            string modeLabel = Text(applied, "promptMode") == "custom" ? "完全自定义" : "预设和字段";
            activePersona.Text = "已保存的人设 · " + PersonaTitle(applied) + " · " + modeLabel;
            draftState.Text = isDirty() ? "有未保存的修改" : "修改保存后在下一轮生效";
            feedback.Text = "";
        };
        presetLoaded = updateDraftState;
        foreach (var field in new[] { name, personality, style, relationship, instructions, age, job, looks, background,
                                      owner, privateLimit, groupLimit, fullPrompt, customName })
            field.TextChanged += delegate { updateDraftState(); };
        mode.SelectionChanged += delegate { updateDraftState(); };
        emoji.SelectionChanged += delegate { updateDraftState(); };
        foreach (var field in new[] { proactive, opinions, roast })
        {
            field.Checked += delegate { updateDraftState(); };
            field.Unchecked += delegate { updateDraftState(); };
        }
        updateDraftState();
        Func<bool> validPersona = delegate
        {
            bool custom = mode.SelectedIndex == 1;
            if (custom && String.IsNullOrWhiteSpace(fullPrompt.Text)) { feedback.Text = "请填写完整的自定义提示词。"; return false; }
            if (!custom && String.IsNullOrWhiteSpace(name.Text)) { feedback.Text = "请给助手填写一个名字。"; return false; }
            return true;
        };
        var save = Action("保存人设", delegate
        {
            if (!validPersona()) return;
            var fields = currentFields();
            if (!TrySaveSetting("persona", fields))
            {
                feedback.Text = "保存失败，请检查 WeBridge 的本地目录权限。";
                return;
            }
            savedDraft = json.Serialize(fields);
            updateDraftState();
            feedback.Text = "已保存，从下一轮开始使用。";
        }, "AccentAction");
        System.Action reloadPresets = delegate
        {
            choices = PersonaChoices(builtIn);
            changingPreset = true;
            presets.ItemsSource = choices.Select(PersonaTitle).ToList();
            presets.SelectedIndex = -1;
            loadedPreset = -1;
            changingPreset = false;
        };
        var actions = Row(Action("导入预设 / 提示词", delegate { ImportPersonaPresets(reloadPresets); }), Action("存为我的预设", delegate
        {
            if (!validPersona()) return;
            var fields = currentFields();
            var rows = Items(Value(settings, "savedPersonas"));
            rows.RemoveAll(item => Text(item, "label") == Text(fields, "label"));
            rows.Add(fields);
            var previous = Value(settings, "savedPersonas");
            settings["savedPersonas"] = rows;
            if (!Save())
            {
                settings["savedPersonas"] = previous;
                feedback.Text = "预设保存失败。";
                return;
            }
            reloadPresets();
            feedback.Text = "已存为预设。";
        }), Action("导出人设", delegate { if (validPersona()) ExportPersona(currentFields()); }));
        card.Children.Add(actions);
        wrap.Children.Insert(0, Card(Ends(Column(activePersona,Gap(5),draftState),GroupSettingsCard())));
        wrap.Children.Add(Card(card));
        var footer = Card(Column(Row(save, Action("到工作台试聊", delegate { Navigate("home"); })), feedback));
        var layout = new DockPanel { Margin = new Thickness(25, 23, 25, 0) };
        DockPanel.SetDock(footer, Dock.Bottom);
        layout.Children.Add(footer);
        layout.Children.Add(new ScrollViewer { Content = wrap, VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
                                               HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled });
        return layout;
    }

    private static string ContactName(Dictionary<string, object> row)
    {
        string remark = Text(row, "remark");
        return remark.Length == 0 ? Text(row, "name", "微信会话") : remark;
    }

    private const string GroupRenameTip = "请先在微信打开群右上角「… → 群聊名称」，把默认的「群聊」改成好辨认的名字，例如「周末小队」，再回来重新选择。";

    private static bool NeedsGroupName(string id, string name)
    {
        if (!id.EndsWith("@chatroom")) return false;
        name = name.Trim();
        return name.Length == 0 || name == id || name == "微信会话" ||
            System.Text.RegularExpressions.Regex.IsMatch(name, @"^(群聊|聊群|未命名群聊)\s*([（(]\s*\d+\s*人?\s*[)）])?$");
    }

    private TextBlock GroupNameHint(ComboBox picker)
    {
        var hint = HelpText("");
        hint.Margin = new Thickness(0,0,0,9);
        Action refresh = delegate {
            string id = Selected(picker);
            var entry = contacts.FirstOrDefault(row => Text(row,"wxid") == id);
            bool warn = NeedsGroupName(id,Text(entry,"name"));
            hint.Text = warn ? GroupRenameTip : "接群前，请先把默认的「群聊」改成一个明确、好搜索的群名。";
            hint.Foreground = Brush(warn ? "#9C4542" : "#52686B");
            hint.Visibility = (guiding && id.Length == 0) || warn ? Visibility.Visible : Visibility.Collapsed;
            if(!guiding) hint.Margin=new Thickness(0,9,0,0);
        };
        picker.SelectionChanged += delegate { refresh(); };
        refresh();
        return hint;
    }

    private void FilterContacts()
    {
        if (contactPicker == null || contactSearch == null) return;
        string term = contactSearch.Text.Trim();
        string selected = Selected(contactPicker);
        var available = new List<Dictionary<string, object>>();
        if (SelectedAccountId.Length > 0)
        {
            var matches = contacts.Where(row => (!guiding || GuideCandidate(row)) &&
                (ContactName(row).IndexOf(term, StringComparison.CurrentCultureIgnoreCase) >= 0 ||
                 Text(row,"name").IndexOf(term,StringComparison.CurrentCultureIgnoreCase)>=0 ||
                 Text(row,"wxid").IndexOf(term,StringComparison.OrdinalIgnoreCase)>=0)).ToList();
            available.AddRange(matches.Take(250));
            if (selected.Length>0 && available.Count==250 && !available.Any(row=>Text(row,"wxid")==selected))
            {
                var keep=matches.FirstOrDefault(row=>Text(row,"wxid")==selected);
                if(keep!=null)available.Add(keep);
            }
        }
        // A session sync can reorder the list every 15 s. A temporary empty
        // selection must not reset the pending chat's advanced settings.
        changingCandidates=true;
        try
        {
            var duplicates=new HashSet<string>(available.GroupBy(r=>(Text(r,"wxid").EndsWith("@chatroom")?"g:":"p:")+ContactName(r))
                .Where(g=>g.Count()>1).Select(g=>g.Key));
            contactPicker.Items.Clear();
            foreach (var entry in available)
            {
                string id = Text(entry, "wxid");
                string label = guiding ? (id.EndsWith("@chatroom") ? "群聊 · " : "") + ContactName(entry) + "  ·  " + id
                    : (id.EndsWith("@chatroom") ? "群聊  ·  " : "私聊  ·  ") + ContactName(entry);
                if(!guiding && duplicates.Contains((id.EndsWith("@chatroom")?"g:":"p:")+ContactName(entry)))
                    label+="  ·  "+id.Replace("@chatroom","");
                var item = new ComboBoxItem { Content=label, Tag=id, ToolTip=ContactName(entry)+"  ·  "+id };
                contactPicker.Items.Add(item);
                if(selected==id)contactPicker.SelectedItem=item;
            }
        }
        finally { changingCandidates=false; }
        contactPicker.IsEnabled=contactPicker.Items.Count>0;
        if(refreshJoinChoice!=null)refreshJoinChoice();
    }
    private Dictionary<string, object> ApprovalContacts()
    {
        return Value(settings, "approvalContacts") as Dictionary<string, object> ?? new Dictionary<string, object>();
    }

    private Dictionary<string, object> CurrentApprover()
    {
        var approvals = ApprovalContacts();
        var scoped = Value(approvals, SelectedAccountId) as Dictionary<string, object>;
        var legacy = Value(settings, "approvalContact") as Dictionary<string, object>;
        var saved = scoped ?? Value(settings, "approvalContact") as Dictionary<string, object>;
        string id = Text(saved, "id"), owner = Text(settings, "ownerContactId");
        if (owner.Length == 0 && !settings.ContainsKey("ownerContactId"))
        {
            var ids = approvals.Values.Select(item => Text(item as Dictionary<string, object>, "id"))
                .Concat(new[] { Text(legacy, "id") }).Where(value => value.Length > 0).Distinct().ToArray();
            if (ids.Length == 1) owner = ids[0];
        }
        return id.Length > 0 && id == owner && Text(saved, "account") == SelectedAccountId ? saved : null;
    }

    private void FilterApprovers()
    {
        if (approvalPicker == null || approvalSearch == null) return;
        var selected = approvalPicker.SelectedItem as ComboBoxItem;
        var saved = CurrentApprover();
        string identifier = selected == null ? Text(saved, "id") : selected.Tag as string;
        string query = approvalSearch.Text.Trim();
        approvalPicker.Items.Clear();
        foreach (var contact in contacts.Where(row =>
        {
            string id = Text(row, "wxid");
            return SelectedAccountId.Length > 0 && id.Length > 0 && id != SelectedAccountId && id != "filehelper" &&
                !id.EndsWith("@chatroom") && !Object.Equals(Value(row, "isGroup"), true) &&
                ContactName(row).IndexOf(query, StringComparison.CurrentCultureIgnoreCase) >= 0;
        }).Take(250))
        {
            string id = Text(contact, "wxid");
            var item = new ComboBoxItem { Content = ContactName(contact), Tag = id };
            approvalPicker.Items.Add(item);
            if (identifier == id) approvalPicker.SelectedItem = item;
        }
        approvalPicker.IsEnabled = approvalPicker.Items.Count > 0;
    }

    private bool SaveOwnerContact(string account, string id, string name, List<Dictionary<string, object>> routes = null)
    {
        if (account.Length == 0 || account != SelectedAccountId || String.IsNullOrWhiteSpace(id) ||
            id == account || id == "filehelper" || id.EndsWith("@chatroom")) return false;
        var before = new Dictionary<string, object>(settings);
        var approvals = new Dictionary<string, object>(ApprovalContacts());
        approvals[account] = Record("id", id, "name", name, "account", account);
        settings["approvalContacts"] = approvals;
        settings["ownerContactId"] = id;
        if (routes != null) settings["routes"] = routes;
        if (Save()) return true;
        settings.Clear();
        foreach (var pair in before) settings[pair.Key] = pair.Value;
        return false;
    }

    private UIElement ApprovalCard()
    {
        var saved = CurrentApprover();
        string label = Text(saved, "name", "尚未设置");
        var card = Column(Label("主人与微信审批", 16, true), Gap(5),
            Label("绑定你的个人微信号。主人私聊可在工作区办事，额外权限会在私聊列明范围与编号。", 12, false, "#52686B"),
            Gap(10), Label("当前主人 · " + label, 13, true), Gap(8));
        approvalSearch = Editor("", false);
        approvalPicker = new ComboBox();
        approvalSearch.TextChanged += delegate { FilterApprovers(); };
        card.Children.Add(Fields("搜索联系人",approvalSearch,"主人微信",approvalPicker));
        card.Children.Add(Row(Action("绑定主人", delegate
        {
            var item = approvalPicker.SelectedItem as ComboBoxItem;
            if (item == null || SelectedAccountId.Length == 0) { Log("请在已选账号下选择一个私聊联系人。"); return; }
            if (SaveOwnerContact(SelectedAccountId, item.Tag as string, Convert.ToString(item.Content))) Navigate("wechat");
        }, "AccentAction"), Action("解除绑定", delegate
        {
            var approvals = ApprovalContacts();
            approvals.Remove(SelectedAccountId);
            settings["approvalContacts"] = approvals;
            var legacy = Value(settings, "approvalContact") as Dictionary<string, object>;
            if (Text(legacy, "account") == SelectedAccountId) settings.Remove("approvalContact");
            if (Save()) Navigate("wechat");
        })));
        FilterApprovers();
        return Card(card);
    }

    private void ScanWechatAccounts()
    {
        if (accountScanRequested) return;
        if (Send(Record("type", "wechat_accounts"), false)) accountScanRequested = true;
    }

    private void SelectWechatAccount(Dictionary<string, object> item)
    {
        string directory = Text(item, "account");
        if (directory.Length == 0 || directory == SelectedAccount) return;
        string previousAccount = SelectedAccount, previousDirectory = Text(settings, "wechatDirectory");
        settings["wechatAccount"] = directory;
        settings["wechatDirectory"] = Text(item, "directory");
        if (!Save())
        {
            settings["wechatAccount"] = previousAccount;
            settings["wechatDirectory"] = previousDirectory;
            return;
        }
        bool launched = bridgeState != "stopped";
        contacts.Clear();
        histories.Clear();
        recentTasks.Clear();
        historyChat = PreviewId;
        liveAccountName = "";
        windowVerified = uiaReady = false;
        accountWindowReason = "";
        ShowPage("wechat", guideStep);
        if (launched) BridgeCommand("restart_bridge"); else Attach();
    }

    private UIElement AccountCard()
    {
        accountStatus = Label("", 13, true);
        uiaStatus = Label("", 12, false, "#52686B");
        var card = Column(Label("登录账号", 16, true), Gap(6), accountStatus, Gap(4), uiaStatus, Gap(10), AccountOptions());
        return Card(card);
    }

    private UIElement AccountOptions()
    {
        var card = Column();
        var choices = new WrapPanel();
        foreach (var row in wechatAccounts)
        {
            string id = Text(row, "id");
            string name = Text(row, "name");
            bool selected = Text(row, "account") == SelectedAccount;
            string caption = name.Length == 0 ? id : name + " · " + id;
            var tile = Action("", delegate { SelectWechatAccount(row); },
                              selected ? "AccentAction" : "Action");
            tile.Content = new TextBlock { Text = caption, Foreground = selected ? Brushes.White : Brush("#192A2D"),
                TextWrapping = TextWrapping.Wrap, MaxWidth = guiding ? 185 : 420 };
            AutomationProperties.SetName(tile, caption);
            tile.Margin = new Thickness(0, 0, 8, 8);
            tile.ToolTip = Object.Equals(Value(row, "live"), true) ? "已检测到这个账号正在登录" : "本机有这个账号的数据";
            choices.Children.Add(tile);
        }
        if (wechatAccounts.Count == 0)
            card.Children.Add(Column(Label("请登录桌面微信，再刷新账号。",12,false,"#52686B"),Gap(8)));
        card.Children.Add(choices);
        var refresh = Action("刷新账号", ScanWechatAccounts);
        card.Children.Add(guiding ? Row(refresh) : Row(refresh, Action("UIA 自检", delegate { Send(Record("type", "uia_check")); })));
        return card;
    }

    private UIElement ReplySettings()
    {
        var form = new System.Windows.Controls.Primitives.UniformGrid { Columns = 3 };
        var commit = new List<Action>();
        Action<string,string,int,int,int> add = delegate(string key, string title, int fallback, int lo, int hi)
        {
            var box = Editor(BoundedInteger(Convert.ToString(Value(settings, key) ?? fallback), fallback, lo, hi).ToString(), false);
            var entry = Column(Label(title, 12, true, "#52686B"), Gap(5), box);
            entry.Margin = new Thickness(0, 0, 14, 12);
            form.Children.Add(entry);
            commit.Add(delegate { settings[key] = BoundedInteger(box.Text, fallback, lo, hi); box.Text = settings[key].ToString(); });
        };
        add("privateHistory", "私聊历史 · 0–200 轮", 20, 0, 200);
        add("groupHistory", "群聊历史 · 0–200 轮", 12, 0, 200);
        add("replyBubbleLimit", "每条回复 · 1–10 个气泡", 3, 1, 10);
        add("replyDelayMs", "合并等待 · 0–10000 毫秒", 1500, 0, 10000);
        add("imageWait", "图片重试 · 0–2 秒", 2, 0, 2);
        add("mentionWait", "单独 @ 后等待 · 0–60 秒", 15, 0, 60);
        var stickers = Toggle("尝试识别本地可读的微信表情", Preference(settings, "recognizeStickers"));
        var status = Label("", 12, true, "#0F665C");
        var save = Action("保存回复偏好", delegate
        {
            foreach (var apply in commit) apply();
            settings["recognizeStickers"] = stickers.IsChecked == true;
            status.Text = Save() ? "已保存" : "保存失败";
        }, "AccentAction");
        var solid = Toggle("使用实色面板", Preference(settings, "solidPanels"));
        var reduce = Toggle("减少动态效果", Preference(settings, "reduceMotion"));
        solid.Click += delegate { settings["solidPanels"] = solid.IsChecked == true; ApplyBackdrop(); Save(); };
        reduce.Click += delegate { settings["reduceMotion"] = reduce.IsChecked == true; Save(); };
        return Card(Column(Label("回复偏好", 16, true), Gap(5),
            Label("历史条数只影响新建会话时带入的记录，已有模型会话继续沿用。", 12, false, "#52686B"),
            Gap(14), form, stickers, Gap(10), Row(save, status), Gap(16),
            Label("界面效果", 14, true), Gap(8), Row(solid, new Border { Width = 20 }, reduce)));
    }

    private string AddChatRoute(string account, string id, string capability, int groupMode)
    {
        if (account != SelectedAccountId) return "微信账号已切换，请重新选择。";
        var proposed = FreshRoute(id);
        if (proposed == null) return "请选择当前账号的聊天。";
        proposed["capability"] = capability;
        if (id.EndsWith("@chatroom")) proposed["mode"] = GroupRouteMode(groupMode);
        return CommitNewRoute(proposed);
    }
    private static void SetFeature(Dictionary<string, object> row, string key, bool enabled)
    {
        var keys = new[] { "attachments", "library", "research" };
        var old = Text(row, "capability").Split('+');
        var current = String.Join("+", keys.Where(k => k == key ? enabled : old.Contains(k)));
        row["capability"] = current.Length == 0 ? "chat" : current;
    }

    private StackPanel CapabilityOptions(Dictionary<string, object> row)
    {
        string engine = Text(settings, "engine");
        var tier = new ComboBox { ItemsSource = new[] { "聊天模式", "助手模式 · Agent" } };
        var details = HelpText("");
        var tools = Column();
        var panel = Column(Gap(5), Label("会话权限", 12, true, "#52686B"), Gap(5), tier, Gap(5), details, tools);
        var options = new Dictionary<string, CheckBox>();
        bool updating = false;
        Action refresh = delegate {
            updating = true;
            var keys = Text(row, "capability").Split('+');
            bool assistant = keys.Any(k => k == "attachments" || k == "research" || k == "library");
            tier.SelectedIndex = assistant ? 1 : 0;
            tools.Visibility = assistant ? Visibility.Visible : Visibility.Collapsed;
            foreach (var pair in options) pair.Value.IsChecked = keys.Contains(pair.Key);
            details.Text = assistant ? "只用下方授权的工具，成果回到原聊天。"
                : engine == "workbuddy" ? "使用问答模式，图片只识别文字。不开文件工具。" : "可聊天、看图，不开放文件工具。";
            if (assistant && engine == "workbuddy") details.Text += " 通过问答模式处理文档和图片文字。";
            if (assistant && keys.Contains("research") && engine != "deepseek" && engine != "doubao")
                details.Text += " 联网选项已保留，当前引擎不启用。";
            updating = false;
        };
        tier.SelectionChanged += delegate {
            if (updating) return;
            row["capability"] = tier.SelectedIndex == 1 ? "attachments" : "chat";
            refresh();
        };
        Action<string, string> add = delegate(string key, string label) {
            var box = Toggle(label, false);
            options[key] = box;
            box.Click += delegate {
                SetFeature(row, key, box.IsChecked == true);
                refresh();
            };
            tools.Children.Add(box);
        };
        add("attachments", "处理附件 · 读取与回传");
        if (engine == "deepseek" || engine == "doubao" || Text(row,"capability").Split('+').Contains("research"))
            add("research", "联网搜索 · DSH / 豆包");
        if (Text(row, "libraryFolder").Length > 0) add("library", "检索与回传授权资料");
        refresh();
        return panel;
    }

    private UIElement ConversationArea(double height)
    {
        conversationPanel = new StackPanel();
        conversationScroll = new ScrollViewer { Content = conversationPanel, VerticalScrollBarVisibility = ScrollBarVisibility.Auto, Height = height };
        return conversationScroll;
    }

    private void RenderHistory(string chat)
    {
        if (conversationPanel == null) return;
        conversationPanel.Children.Clear();
        List<Dictionary<string, object>> items;
        if (!histories.TryGetValue(chat, out items) || items.Count == 0)
        {
            if (chat == PreviewId && currentPage == "home")
            {
                var options = new WrapPanel { HorizontalAlignment = HorizontalAlignment.Center };
                foreach (var example in new[] { "介绍一下你自己", "今天有点累，陪我聊聊", "周末去哪里玩？" })
                {
                    string prompt = example;
                    var chip = Action(prompt, delegate
                    {
                        previewDraft.Text = prompt;
                        previewDraft.CaretIndex = prompt.Length;
                        previewDraft.Focus();
                    });
                    chip.Foreground = Brush("#235F55");
                    chip.FontSize = 12;
                    chip.Background = Brush("#E2F2EB");
                    options.Children.Add(chip);
                }
                var hint = Label("选一句开场白，试试助理的语气", 13, false, "#52686B");
                hint.HorizontalAlignment = HorizontalAlignment.Center;
                conversationPanel.Children.Add(Column(Gap(47), hint, Gap(14), options));
            }
            else conversationPanel.Children.Add(NoItems(ClockMark,"还没有聊天记录",
                chat==PreviewId?"到工作台试聊一句，对话会显示在这里。":"这条会话收到新消息后，记录会显示在这里。",78));
            return;
        }
        foreach (var row in items)
        {
            string text = Text(row, "text");
            string reply = Text(row, "reply");
            bool preview = chat == PreviewId;
            string timestamp = "";
            long seconds;
            if (Int64.TryParse(Convert.ToString(Value(row, "created")), out seconds) && seconds > 0 && seconds < 253402300799)
                timestamp = "    " + new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddSeconds(seconds).ToLocalTime().ToString("MM-dd HH:mm");
            conversationPanel.Children.Add(Bubble(Text(row, "sender", "微信联系人") + timestamp, text, preview ? "#E4F2EC" : "#F2F5F7", preview));
            if (reply.Length != 0)
                conversationPanel.Children.Add(Bubble(ReplyAuthor(row), reply, preview ? "#F2F5F7" : "#E4F2EC", !preview));
            else if (Text(row, "state") == "queued" || Text(row, "state") == "running")
                conversationPanel.Children.Add(Label(TaskTitle(row), 12, false, "#52686B"));
            else if (Text(row, "state") == "interrupted" || Text(row, "state") == "cancelled")
                conversationPanel.Children.Add(Label("处理已中断或取消", 12, false, "#9C4542"));
            if (!preview && Text(row, "task_detail").Length > 0)
            {
                string issue = Text(row, "task_issue");
                string retry = Text(row, "retry_id");
                var info = new Expander { Header = Label("处理过程与耗时", 12, false, "#52686B"),
                    Content = Label(Text(row, "task_detail"), 12, false, "#52686B"),
                    Margin = new Thickness(5, 2, 10, 9) };
                if (issue.Length > 0) conversationPanel.Children.Add(Label(issue, 12, false, "#9C4542"));
                if (retry.Length > 0)
                {
                    string owner = SelectedAccountId;
                    var button = Action("重试未发文字", delegate {
                        if (owner != SelectedAccountId || chat != historyChat) return;
                        Send(Record("type", "retry_reply", "id", retry, "chat", chat, "account", owner));
                    });
                    button.ToolTip = "只重试未输入的文字。已发出的段落不会再次提交。";
                    button.HorizontalAlignment = HorizontalAlignment.Left;
                    conversationPanel.Children.Add(button);
                }
                conversationPanel.Children.Add(info);
            }
        }
        conversationScroll.ScrollToEnd();
    }

    private string ReplyAuthor(Dictionary<string, object> row)
    {
        if (Text(row, "reply_kind") == "file_feedback") return "文件回传" + Text(row, "receipt");
        if (Text(row, "state") == "failed") return "引擎状态";
        return Text(Persona(), "name", "助理") + Text(row, "receipt");
    }

    private Border Bubble(string author, string text, string color, bool right)
    {
        var bubble = new Border { Background = Brush(color), CornerRadius = new CornerRadius(10), Padding = new Thickness(11, 7, 11, 8),
                                  Margin = new Thickness(2, 2, 13, 7), MaxWidth = 530,
                                  HorizontalAlignment = right ? HorizontalAlignment.Right : HorizontalAlignment.Left };
        bubble.Child = Column(Label(author, 11, true, "#52686B"), Label(text));
        return bubble;
    }

    private static string TaskTitle(Dictionary<string, object> row)
    {
        switch (Text(row, "task_status", Text(row, "state")))
        {
            case "queued": return "已接收 · 等待处理";
            case "running": return "正在处理…";
            case "waiting": return "已生成 · 待发送";
            case "sending": return Text(row, "progress", "正在发送");
            case "sent": return "微信已确认";
            case "uncertain": return "待核对 · 请先查看原聊天";
            case "failed": return Object.Equals(Value(row, "delivery_failed"), true) ? "发送失败" : "引擎处理失败";
            case "interrupted": return "处理已中断";
            case "cancelled": return "已取消";
            default: return "处理完成";
        }
    }

    private static bool NeedsReview(Dictionary<string, object> task)
    {
        string state = Text(task, "task_status");
        return state == "failed" || state == "uncertain" || state == "interrupted" || Text(task, "task_issue").Length > 0;
    }

    private UIElement TasksPage()
    {
        var page = Page("发送任务", "当前账号最近 40 轮处理记录。待核对的消息不会自动重发。");
        taskSummary = Label("", 14, true);
        taskRows = new StackPanel();
        var filters=new List<Button>();
        Action<bool> apply=delegate(bool issues) {onlyIssues=issues; PaintTabs(filters,issues?1:0);RenderTasks();};
        filters.Add(SectionTab("全部任务",delegate {apply(false);}));
        filters.Add(SectionTab("只看异常",delegate {apply(true);}));
        PaintTabs(filters,onlyIssues?1:0);
        var test=Action("测试文件传输助手", delegate {
                if (bridgeState != "running")
                {
                    MessageBox.Show(this, "请先在工作台启动微信桥接。", "发送测试");
                    return;
                }
                if (MessageBox.Show(this, "向当前账号的文件传输助手发送一条带随机编号的测试文字？不会调用模型或发送聊天记录。",
                                    "微信发送测试", MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No) != MessageBoxResult.Yes) return;
                apply(false);
                Send(Record("type", "filehelper_check", "account", SelectedAccountId));
            });
        var refresh=IconText("刷新",RefreshMark,delegate {Send(Record("type", "tasks"));},"Quiet",ChatColor);
        var tools=Ends(TabRail(Row(filters.ToArray())),Row(refresh,Space(8),test));
        page.Children.Add(Card(Column(tools,Gap(13),taskSummary)));
        page.Children.Add(taskRows);
        RenderTasks();
        Send(Record("type", "tasks"), false);
        return page;
    }

    private void RenderTasks()
    {
        if (taskSummary == null) return;
        int sent = recentTasks.Count(t => Text(t, "task_status") == "sent");
        int active = recentTasks.Count(t => new[] { "queued", "running", "waiting", "sending" }.Contains(Text(t, "task_status")));
        taskSummary.Text = recentTasks.Count == 0 ? "微信发送  ·  暂无任务" :
            "最近 " + recentTasks.Count + " 轮     进行中 " + active + "     已确认 " + sent + "     需查看 " + recentTasks.Count(NeedsReview);
        if (taskRows == null) return;
        taskRows.Children.Clear();
        foreach (var task in recentTasks)
        {
            bool review = NeedsReview(task);
            if (onlyIssues && !review) continue;
            string chat = Text(task, "chat");
            var route = AccountRoutes().FirstOrDefault(r => Text(r, "id") == chat);
            string name = chat == "filehelper" ? "文件传输助手" : route == null ? "未接入的会话" : Text(route, "name", "微信会话");
            long seconds;
            string stamp = "";
            if (Int64.TryParse(Convert.ToString(Value(task, "created")), out seconds) && seconds > 0 && seconds < 253402300799)
                stamp = new DateTime(1970, 1, 1, 0, 0, 0, DateTimeKind.Utc).AddSeconds(seconds).ToLocalTime().ToString("MM-dd HH:mm:ss");
            var row = new DockPanel { LastChildFill = true };
            if (route != null)
            {
                var open = Action("查看记录", delegate { historyChat = chat; Navigate("history"); });
                open.VerticalAlignment = VerticalAlignment.Center;
                DockPanel.SetDock(open, Dock.Right);
                row.Children.Add(open);
            }
            var info = Column(Label(name + "     " + stamp, 12, false, "#52686B"), Gap(5),
                              Label(TaskTitle(task), 14, true, review ? "#9C4542" : "#235F55"));
            if (Text(task, "task_issue").Length > 0) info.Children.Add(Label(Text(task, "task_issue"), 12, false, "#52686B"));
            if (Text(task, "task_detail").Length > 0) info.Children.Add(new Expander {
                Header = Label("处理过程与耗时", 12, false, "#52686B"),
                Content = Label(Text(task, "task_detail"), 12, false, "#52686B") });
            row.Children.Add(info);
            taskRows.Children.Add(Card(row));
        }
        if(taskRows.Children.Count==0) taskRows.Children.Add(Card(NoItems(onlyIssues?ClockMark:ChatMark,
            onlyIssues?"没有待处理的异常":"还没有发送任务",
            onlyIssues?"最近的任务都无需核对。":"接入的聊天收到新消息后，可以在这里查看处理进度和回执。",54)));
    }

    private UIElement HistoryPage()
    {
        var page = Page("聊天记录", "查看绑定后的对话，为不同会话记住不同的信息。");
        var choices = new ComboBox();
        choices.Items.Add(new ComboBoxItem { Content = "本机试聊", Tag = PreviewId });
        foreach (var route in AccountRoutes()) choices.Items.Add(new ComboBoxItem { Content = Text(route, "name", "微信会话"), Tag = Text(route, "id") });
        choices.SelectedItem = choices.Items.Cast<ComboBoxItem>().FirstOrDefault(item => (string)item.Tag == historyChat) ?? choices.Items[0];
        historyChat = (string)((ComboBoxItem)choices.SelectedItem).Tag;
        sessionNotice = Label("", 12, false, "#52686B");
        var reconnect = IconText("重连引擎会话", RefreshMark, delegate
        {
            if (Send(Record("type", "reconnect", "chat", historyChat, "account",
                            historyChat == PreviewId ? "local" : SelectedAccountId)))
                sessionNotice.Text = "正在重连这条聊天…";
            else sessionNotice.Text = "本地内核当前不可用。";
        },"SoftAction",ChatColor);
        reconnect.Margin=new Thickness(12,0,0,0);
        var panel=Column(Ends(choices,reconnect),sessionNotice,Gap(8),ConversationArea(288));
        page.Children.Add(Card(panel));
        var memories = Value(settings, "accountMemory") as Dictionary<string, object> ?? new Dictionary<string, object>();
        var legacy = Value(settings, "memory") as Dictionary<string, object>;
        Func<string, string> readNote = delegate(string chat)
        {
            string owner = chat == PreviewId ? "local" : SelectedAccountId;
            var memory = Value(memories, owner) as Dictionary<string, object>;
            var accounts = Routes().Where(row => Text(row, "id") == chat).Select(row => Text(row, "account")).Distinct();
            return Text(memory, chat, chat == PreviewId || accounts.SequenceEqual(new[] { owner }) ? Text(legacy, chat) : "");
        };
        var notes = Editor(readNote(historyChat), true, 82);
        choices.SelectionChanged += delegate
        {
            historyChat = ((ComboBoxItem)choices.SelectedItem).Tag as string;
            sessionNotice.Text = "";
            notes.Text = readNote(historyChat);
            RenderHistory(historyChat);
            Send(Record("type", "history", "chat", historyChat), false);
        };
        var marker = Label("", 12, false, "#0F665C");
        page.Children.Add(Card(Column(Label("这个会话要记住的事", 16, true), Gap(8), notes, Gap(10), Row(Action("保存记忆", delegate
        {
            string owner = historyChat == PreviewId ? "local" : SelectedAccountId;
            var memory = Value(memories, owner) as Dictionary<string, object> ?? new Dictionary<string, object>();
            memory[historyChat] = notes.Text.Trim();
            memories[owner] = memory;
            settings["accountMemory"] = memories;
            if (Save()) marker.Text = "已更新该会话的长期记忆。";
        }, "AccentAction"), Action("清空此处聊天记录", delegate
        {
            if (MessageBox.Show(this, "清空 WeBridge 中这个会话的历史，并从新的 Harness 会话继续？", "清空聊天记录", MessageBoxButton.YesNo) == MessageBoxResult.Yes)
                Send(Record("type", "forget", "chat", historyChat));
        })), Gap(6), marker)));
        RenderHistory(historyChat);
        Send(Record("type", "history", "chat", historyChat), false);
        return page;
    }

    private static bool IsDesktopEngine(string engine) { return engine == "doubao" || engine == "workbuddy"; }

    private static string EngineLabel(string engine)
    {
        switch (engine)
        {
            case "codex": return "Codex";
            case "doubao": return "豆包 Windows 客户端";
            case "workbuddy": return "WorkBuddy Windows 客户端";
            default: return "DeepSeek Harness";
        }
    }

    private ComboBox EngineChoices(string engine)
    {
        var picker = new ComboBox();
        foreach (string key in new[] { "deepseek", "codex", "doubao", "workbuddy" })
            picker.Items.Add(Choice(key, EngineLabel(key)));
        Pick(picker, engine);
        return picker;
    }

    private UIElement EnginePage()
    {
        var page = Page("模型与推理", "选择本机引擎、模型、推理程度和工作区。");
        var profile = Column();
        enginePicker = EngineChoices(Text(settings, "engine", "deepseek"));
        if (guiding) return GuideEnginePage(enginePicker);
        engineValue = ShortLine(engineStatus, 12, false, ChatColor);
        profile.Children.Add(Ends(Label("选择引擎", 16, true),engineValue));
        profile.Children.Add(Gap(11));
        profile.Children.Add(enginePicker);
        var activeEngine = Label("", 12, false, "#52686B");
        profile.Children.Add(Gap(5));
        profile.Children.Add(activeEngine);
        profile.Children.Add(Gap(15));
        modelCatalogs.TryGetValue(Selected(enginePicker), out modelCatalog);
        var harnessOptions = Column();
        AddModelControls(harnessOptions);
        var workspaces = new ComboBox();
        var workspaceLabel = Label("工作区", 13, true);
        Action fillWorkspaces = delegate
        {
            workspaces.Items.Clear();
            string engine = Selected(enginePicker);
            workspaces.Items.Add(Choice("", engine == "workbuddy" ? "WeBridge 专用 WorkBuddy 工作区"
                : engine == "doubao" ? "WeBridge 专用豆包工作区"
                : EditingCodex ? "WeBridge 专用 Codex 工作区" : "自动 · DSH 默认项目或 WeBridge 专用工作区"));
            workspaceLabel.Text = EditingDesktopApp ? "附件与成果工作区" : "工作区";
            string saved = Text(settings, WorkspaceKey);
            if (String.IsNullOrWhiteSpace(saved)) saved = "";
            if (!EditingDesktopApp && !EditingCodex)
                foreach (var project in projects) workspaces.Items.Add(Choice(Text(project, "path"), Text(project, "title"), Text(project, "path")));
            if (saved.Length > 0 && !workspaces.Items.Cast<ComboBoxItem>().Any(item => (string)item.Tag == saved))
                workspaces.Items.Add(Choice(saved, saved, saved));
            Pick(workspaces, saved);
        };
        fillWorkspaces();
        refreshEngineWorkspaceChoices = delegate
        {
            if (EditingDesktopApp || EditingCodex) return;
            foreach (var project in projects)
            {
                string path = Text(project, "path");
                if (!workspaces.Items.Cast<ComboBoxItem>().Any(item => (string)item.Tag == path))
                    workspaces.Items.Add(Choice(path, Text(project, "title"), path));
            }
        };
        harnessOptions.Children.Add(workspaceLabel);
        harnessOptions.Children.Add(Gap(4));
        var workspaceRow = new DockPanel { LastChildFill = true };
        var chooseWorkspace = Action("选择目录", delegate
        {
            using (var dialog = new Forms.FolderBrowserDialog { ShowNewFolderButton = true, Description = workspaceLabel.Text })
                if (dialog.ShowDialog() == Forms.DialogResult.OK)
                {
                    if (!workspaces.Items.Cast<ComboBoxItem>().Any(item => (string)item.Tag == dialog.SelectedPath))
                        workspaces.Items.Add(Choice(dialog.SelectedPath, new DirectoryInfo(dialog.SelectedPath).Name, dialog.SelectedPath));
                    Pick(workspaces, dialog.SelectedPath);
                }
        });
        chooseWorkspace.Margin = new Thickness(8, 0, 0, 0);
        DockPanel.SetDock(chooseWorkspace, Dock.Right);
        workspaceRow.Children.Add(chooseWorkspace);
        workspaceRow.Children.Add(workspaces);
        harnessOptions.Children.Add(workspaceRow);
        harnessOptions.Children.Add(Gap(12));
        var mode = new ComboBox { ItemsSource = new[] { "只读查阅", "允许在工作区编辑" }, SelectedIndex = Text(settings, "permission") == "read-only" ? 0 : 1 };
        var permissionOptions = Column();
        Field(permissionOptions, "主人工作区权限", mode);
        harnessOptions.Children.Add(permissionOptions);
        profile.Children.Add(harnessOptions);
        var appHint = Label("", 13, false, "#52686B");
        profile.Children.Add(appHint);
        var hint = Label("", 12, false, "#0F665C");
        Action showActive = delegate
        {
            string current = Text(settings, "engine", "deepseek");
            string saved = Text(settings, WorkspaceKey);
            bool changed = Selected(enginePicker) != current ||
                Selected(workspaces) != (String.IsNullOrWhiteSpace(saved) ? "" : saved);
            activeEngine.Text = "当前生效 · " + EngineLabel(current) + (changed
                ? "　更改尚未生效，请点下方「保存」。"
                : EditingDesktopApp ? "" : "　默认工作区可直接使用，也可以指定目录。");
            hint.Text = changed ? "引擎或工作区尚未保存。" : "";
        };
        showActive();
        workspaces.SelectionChanged += delegate { showActive(); };
        profile.Children.Add(Row(Action("保存", delegate
        {
            string picked = Selected(workspaces);
            if (!EditingDesktopApp && picked.Length > 0 && !Directory.Exists(picked))
            {
                hint.Text = "所选目录不可用，请选工作区列表第一项或重新选目录，再点「保存」。";
                return;
            }
            var previous = new Dictionary<string, object>(settings);
            settings["engine"] = Selected(enginePicker);
            settings[WorkspaceKey] = picked;
            SaveModelChoice();
            if (!EditingDesktopApp)
                settings["permission"] = mode.SelectedIndex == 1 ? "workspace-write" : "read-only";
            if (Save())
            {
                showActive();
                if (Text(previous, "engine", "deepseek") != Selected(enginePicker) ||
                    Text(previous, WorkspaceKey) != picked)
                {
                    engineStatus = "已保存，等待连接";
                    Status();
                }
                hint.Text = "已保存，下一条消息将使用 " + EngineLabel(Selected(enginePicker)) + "。";
                if (!EditingDesktopApp) LoadModels(Selected(modelPicker), true);
            }
            else
            {
                settings.Clear();
                foreach (var pair in previous) settings[pair.Key] = pair.Value;
                showActive();
                hint.Text = "保存失败，仍使用原设置。请检查 WeBridge 数据目录的写入权限。";
            }
        }, "AccentAction"), Action("重新检测本机引擎", delegate { Send(Record("type", "catalog")); })));
        profile.Children.Add(Gap(7));
        profile.Children.Add(hint);
        page.Children.Add(Card(profile));
        var advanced = new Expander { Header = "高级设置", Padding = new Thickness(3) };
        var advancedCard = Card(advanced);
        var pathLabel = Label("", 12, false, "#52686B");
        Action fillPath = delegate
        {
            string path = EditingCodex ? Text(settings, "codexPath", codexPath) : Text(settings, "harness", harnessPath);
            pathLabel.Text = path.Length > 0 ? path : "尚未检测到所选引擎。";
        };
        Action updateVisibility = delegate
        {
            permissionOptions.Visibility = EditingDesktopApp ? Visibility.Collapsed : Visibility.Visible;
            advancedCard.Visibility = EditingDesktopApp ? Visibility.Collapsed : Visibility.Visible;
            appHint.Visibility = EditingDesktopApp ? Visibility.Visible : Visibility.Collapsed;
            appHint.Text = Selected(enginePicker) == "doubao" ? "对话和文件任务可分别选择豆包模式。工作区用于微信附件和成果，豆包项目在客户端内管理。"
                : "群聊和好友使用「仅问答」或「快速问答」，助手工具由 WeBridge 执行。主人私聊和本机试聊使用工作任务。";
        };
        fillPath();
        updateVisibility();
        var values = Column(Gap(10), pathLabel, Gap(10));
        values.Children.Add(Row(Action("选择引擎程序", delegate
        {
            var dialog = new Microsoft.Win32.OpenFileDialog { Filter = EditingCodex ? "Codex|codex.exe" : "DeepSeek Harness / DSH Desktop|DeepSeek Harness.exe;DSH Desktop.exe", CheckFileExists = true };
            if (dialog.ShowDialog(this) == true)
            {
                settings[EditingCodex ? "codexPath" : "harness"] = dialog.FileName;
                if (Save()) { fillPath(); LoadModels(Selected(modelPicker)); }
            }
        })));
        enginePicker.SelectionChanged += delegate
        {
            modelCatalogs.TryGetValue(Selected(enginePicker), out modelCatalog);
            chatModePicker.Items.Clear();
            fillWorkspaces();
            showActive();
            fillPath();
            updateVisibility();
            FillModels(Text(settings, ModelKey), Text(settings, ReasoningKey));
            LoadModels(Text(settings, ModelKey));
        };
        advanced.Content = values;
        page.Children.Add(advancedCard);
        return page;
    }

    private void Log(string text)
    {
        activity.Add(DateTime.Now.ToString("HH:mm:ss") + "  " + text);
        if (activity.Count > 160) activity.RemoveAt(0);
    }

    private void Attach()
    {
        if (bridgeState != "stopped") return;
        if (SelectedAccount.Length == 0)
        {
            Navigate("wechat");
            Log("请先选择用于收发消息的微信账号。");
            return;
        }
        if (!Save()) return;
        if (service == null) { attachPending = true; StartService(); }
        if (service == null || !Send(Record("type", "attach"))) return;
        attachPending = false;
        SetBridgeState("starting");
        Status();
    }

    private static string Quoted(string value) { return "\"" + value.TrimEnd('\\') + "\""; }

    private void StartService()
    {
        if (testingAppearance || service != null) return;
        if (!VerifyRuntime(false))
        {
            Log("Python 运行库不完整。请从完整的 WeBridge 安装目录启动，或重新安装。");
            engineStatus = "运行库不完整";
            Status();
            return;
        }
        try
        {
            var start = new ProcessStartInfo(Path.Combine(root, "python", "python.exe"), "-B -u " + Quoted(Path.Combine(root, "webridge.py")) + " --state " + Quoted(state));
            start.WorkingDirectory = root;
            start.UseShellExecute = false;
            start.CreateNoWindow = true;
            start.RedirectStandardInput = start.RedirectStandardOutput = start.RedirectStandardError = true;
            start.StandardOutputEncoding = start.StandardErrorEncoding = Encoding.UTF8;
            start.EnvironmentVariables["PYTHONUTF8"] = "1";
            var child = new Process { StartInfo = start, EnableRaisingEvents = true };
            child.OutputDataReceived += delegate(object sender, DataReceivedEventArgs args)
            {
                if (!String.IsNullOrEmpty(args.Data)) Dispatcher.BeginInvoke(new Action(delegate { ReadEvent(args.Data); }));
            };
            child.ErrorDataReceived += delegate(object sender, DataReceivedEventArgs args)
            {
                if (!String.IsNullOrEmpty(args.Data)) Dispatcher.BeginInvoke(new Action(delegate { Log("本地服务输出诊断。请检查安装和运行权限。"); }));
            };
            child.Exited += delegate { Dispatcher.BeginInvoke(new Action(delegate
            {
                if (service != child) return;
                service = null; child.Dispose(); SetBridgeState("stopped"); Status();
                if (!closing) Log("WeBridge 本地服务已停止。");
            })); };
            child.Start();
            service = child;
            child.BeginOutputReadLine();
            child.BeginErrorReadLine();
        }
        catch (Exception) { Log("无法启动本地服务，请重新安装 WeBridge。"); }
    }

    private bool Send(Dictionary<string, object> command, bool showError = true)
    {
        try
        {
            if (service == null || service.HasExited) return false;
            var bytes = Encoding.UTF8.GetBytes(json.Serialize(command) + "\n");
            service.StandardInput.BaseStream.Write(bytes, 0, bytes.Length);
            service.StandardInput.BaseStream.Flush();
            return true;
        }
        catch (Exception)
        {
            if (showError) Log("本地服务暂时不可用。");
            return false;
        }
    }

    private void ReadEvent(string data)
    {
        try
        {
            var item = json.Deserialize<Dictionary<string, object>>(data);
            switch (Text(item, "event"))
            {
                case "catalog":
                    harnessPath = Text(item, "harness");
                    codexPath = Text(item, "codex");
                    string engineName = Text(settings, "engine");
                    bool useCodex = engineName == "codex";
                    if (IsDesktopEngine(engineName))
                        engineStatus = Object.Equals(Value(item, engineName), true) ? "已检测到 " + EngineLabel(engineName)
                            : "尚未检测到 " + EngineLabel(engineName);
                    else
                        engineStatus = (useCodex ? codexPath : harnessPath).Length > 0
                            ? (useCodex ? "已检测到 Codex" : "已检测到 Harness") : "尚未检测到";
                    projects.Clear(); projects.AddRange(Items(Value(item, "workspaces")));
                    if (currentPage == "engine" && modelPicker != null)
                    {
                        if (refreshEngineWorkspaceChoices != null) refreshEngineWorkspaceChoices();
                        LoadModels(Selected(modelPicker));
                    }
                    if (currentPage == "diagnostics" && diagnosticTimer == null) Navigate("diagnostics");
                    if (currentPage == "wechat" && !accountCatalogLoaded) ScanWechatAccounts();
                    if (attachPending) Attach();
                    Status();
                    Send(Record("type", "history", "chat", PreviewId), false);
                    break;
                case "engine":
                    engineStatus = "已连接"; Status(); Log(Text(item, "message")); break;
                case "bridge":
                    string directory = Text(item, "accountDir");
                    if (directory.Length > 0 && directory != SelectedAccount) break;
                    liveAccountName = Text(item, "accountName");
                    windowVerified = Object.Equals(Value(item, "windowVerified"), true);
                    accountWindowReason = Text(item, "accountReason");
                    uiaReady = Object.Equals(Value(item, "uiaReady"), true);
                    SetBridgeState(Text(item, "state", Object.Equals(Value(item, "ready"), true) ? "running" : "stopped"));
                    Status(); Log(Text(item, "message"));
                    if (currentPage == "history") Send(Record("type", "history", "chat", historyChat), false);
                    break;
                case "model_catalog": ApplyModelCatalog(item); break;
                case "voice_catalog": ApplyVoiceCatalog(item); break;
                case "uia_check":
                    if (Text(item, "accountDir", SelectedAccount) != SelectedAccount) break;
                    uiaReady = windowVerified && Object.Equals(Value(item, "ok"), true);
                    Status();
                    string detail = Text(item, "detail");
                    SetDiagnosticHint(detail);
                    var uiaCheck = diagnosticChecks.FirstOrDefault(row => Text(row, "name") == "UIA 可用");
                    if (uiaCheck != null)
                    {
                        uiaCheck["ok"] = Value(item, "ok");
                        uiaCheck["fallback"] = Value(item, "fallback");
                        uiaCheck["detail"] = detail;
                        RenderDiagnosticChecks();
                    }
                    MessageBox.Show(this, detail, "UIA 自检");
                    break;
                case "diagnostic_report":
                    diagnosticChecks = Items(Value(item, "items"));
                    diagnosticPaths = Items(Value(item, "paths"));
                    diagnosticRuntime = Text(item, "runtime");
                    SetDiagnosticHint("自检完成。");
                    RenderDiagnosticChecks();
                    break;
                case "diagnostic_logs":
                    diagnosticLines = Items(Value(item, "items"));
                    RenderDiagnosticLogs();
                    break;
                case "diagnostics_feedback":
                    SetDiagnosticHint(Text(item, "message"));
                    string exported = Text(item, "path");
                    if (exported.Length > 0) OpenDiagnosticPath(exported, true);
                    break;
                case "asr_test": MessageBox.Show(this, Text(item, "message"), "语音识别测试"); break;
                case "voice_preview":
                    string sample = Text(item, "path");
                    if (sample.Length == 0) { MessageBox.Show(this, Text(item, "error"), "音色试听"); break; }
                    if (voiceSample != null) voiceSample.Dispose();
                    voiceSample = new System.Media.SoundPlayer(new MemoryStream(File.ReadAllBytes(sample)));
                    try { voiceSample.Load(); File.Delete(sample); voiceSample.Play(); }
                    catch (Exception) { MessageBox.Show(this, "无法播放试听音频。", "音色试听"); }
                    break;
                case "wechat_accounts":
                    accountScanRequested = false;
                    accountCatalogLoaded = true;
                    wechatAccounts.Clear();
                    wechatAccounts.AddRange(Items(Value(item, "items")));
                    if (currentPage == "wechat" && (!guiding || guideStep == GuideStep.Wechat))
                        ShowPage("wechat", guideStep);
                    if (Text(item, "error").Length > 0) Log(Text(item, "error"));
                    break;
                case "group_members":
                    if(receiveGroupMembers!=null) receiveGroupMembers(item);
                    break;
                case "contacts":
                    if (SelectedAccount.Length == 0 || Text(item, "accountDir") != SelectedAccount ||
                        Text(item, "account") != SelectedAccountId) break;
                    contacts.Clear(); contacts.AddRange(Items(Value(item, "items")));
                    FilterContacts();
                    FilterApprovers();
                    break;
                case "history":
                    string chat = Text(item, "chat");
                    if (Text(item, "account") != (chat == PreviewId ? "local" : SelectedAccountId)) break;
                    histories[chat] = Items(Value(item, "items"));
                    if ((currentPage == "home" && chat == PreviewId) || (currentPage == "history" && chat == historyChat)) RenderHistory(chat);
                    break;
                case "tasks":
                    if (Text(item, "account") != SelectedAccountId) break;
                    recentTasks = Items(Value(item, "items"));
                    RenderTasks();
                    break;
                case "retry_status":
                case "session_reset":
                    string resetNote = Text(item, "message");
                    Log(resetNote);
                    if (currentPage == "history" && sessionNotice != null && Text(item, "chat") == historyChat &&
                        Text(item, "account") == (historyChat == PreviewId ? "local" : SelectedAccountId))
                        sessionNotice.Text = resetNote;
                    break;
                case "error":
                    engineStatus = "等待检查"; Status();
                    Log(Text(item, "message"));
                    if (conversationPanel != null && Text(item, "message").Length > 0)
                        conversationPanel.Children.Add(Label(Text(item, "message"), 12, false, "#9C4542"));
                    break;
                case "log": case "tool": Log(Text(item, "message")); break;
            }
        }
        catch (Exception) { Log("无法读取这条本地状态更新。"); }
    }

    private void StopService()
    {
        closing = true;
        if (service == null) return;
        Send(Record("type", "stop"), false);
        try
        {
            service.StandardInput.Close();
            if (!service.WaitForExit(12000)) service.Kill();
        }
        catch (InvalidOperationException) { }
        catch (IOException) { }
        service.Dispose();
        service = null;
    }
}
