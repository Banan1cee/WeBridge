using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;

internal sealed partial class WorkspaceWindow
{
    private static readonly string[] GroupModes = { "被 @ 时回复", "收到消息就回复", "使用群聊规则" };
    private static readonly string[] PolicyModes = { "点名与连续追问", "允许偶尔插话", "积极参与（防抢答）" };
    private static readonly string[] PolicyKeys = { "named", "chance", "all" };
    private Action<Dictionary<string, object>> receiveGroupMembers;

    private static Dictionary<string, object> GroupMap(object value)
    {
        return value as Dictionary<string, object> ?? Record();
    }

    private static string GroupRouteMode(int index)
    {
        return index == 2 ? "group" : index == 1 ? "auto" : "at";
    }

    private static int GroupModeIndex(Dictionary<string, object> row)
    {
        return Text(row, "mode") == "group" ? 2 : Text(row, "mode") == "auto" ? 1 : 0;
    }

    private string GroupSummary(Dictionary<string, object> route)
    {
        var defaults = GroupMap(Value(settings, "groupDefaults"));
        var local = GroupMap(Value(route, "group"));
        int index = Math.Max(0, Array.IndexOf(PolicyKeys, Text(local, "mode", Text(defaults, "mode", "named"))));
        string mode = PolicyModes[index];
        if (index == 1) mode += " " + Convert.ToString(Value(local,"chance") ?? Value(defaults,"chance") ?? 6) + "%";
        if (route != null)
        {
            var members = GroupMap(Value(local,"members"));
            int count = members.Count;
            if(members.Any(pair=>GroupMap(pair.Value).ContainsKey("computerGrant"))) mode += "  ·  电脑任务需确认";
            if (count > 0) mode += "  ·  " + count + " 位成员单独设置";
            if (Preference(local,"idleEnabled")) mode += "  ·  冷场开话题";
        }
        return mode;
    }

    private UIElement GroupSettingsCard()
    {
        var caption=ShortLine("群聊默认 · "+GroupSummary(null),12,false,MutedInk);
        var edit=IconText("全局回复",TuneMark,delegate {
            if(EditGroup(null))caption.Text="群聊默认 · "+GroupSummary(null);
        },"SoftAction",ChatColor);
        return Row(caption,Space(12),edit);
    }
    private class ChanceControl
    {
        internal readonly Slider Bar;
        internal readonly TextBox Box;
        internal readonly UIElement View;
        internal Action Changed;
        private bool updating;

        internal ChanceControl(WorkspaceWindow parent, object value)
        {
            Bar = new Slider { Minimum=0, Maximum=100, TickFrequency=0.1, IsSnapToTickEnabled=true,
                               IsMoveToPointEnabled=true, VerticalAlignment=VerticalAlignment.Center, Margin=new Thickness(0,0,14,0) };
            Bar.Style=(Style)parent.FindResource("ChanceBar");
            Box = Editor("", false);
            Box.Width = 76;
            var line = new DockPanel { LastChildFill = true };
            var unit = parent.Label("%",14,true);
            unit.VerticalAlignment = VerticalAlignment.Center;
            unit.Margin = new Thickness(6,0,0,0);
            DockPanel.SetDock(unit,Dock.Right); line.Children.Add(unit);
            DockPanel.SetDock(Box,Dock.Right); line.Children.Add(Box); line.Children.Add(Bar);
            View = line;
            Bar.ValueChanged += delegate
            {
                if (!updating) Set(Bar.Value, true);
            };
            Box.TextChanged += delegate
            {
                if (updating) return;
                double n;
                if (Read(out n)) { updating = true; Bar.Value = n; updating = false; }
                if (Changed != null) Changed();
            };
            Set(value,false);
        }

        internal bool Read(out double n)
        {
            return Double.TryParse(Box.Text.Trim().Replace(',', '.'), NumberStyles.AllowDecimalPoint,
                                   CultureInfo.InvariantCulture, out n) && n >= 0 && n <= 100;
        }

        internal void Set(object value, bool notify)
        {
            double n;
            if (!Double.TryParse(Convert.ToString(value,CultureInfo.InvariantCulture), NumberStyles.Float,
                                 CultureInfo.InvariantCulture, out n) || !(n >= 0 && n <= 100)) n=6;
            updating = true;
            Box.Text = n.ToString("0.###", CultureInfo.InvariantCulture); Bar.Value = n;
            updating = false;
            if (notify && Changed != null) Changed();
        }
    }

    private bool EditGroup(Dictionary<string, object> route, bool verify=false, bool beforeJoin=false)
    {
        bool individual = route != null;
        string account = SelectedAccountId, chat = Text(route, "id");
        if (individual && !verify && (account.Length == 0 || Text(route,"account") != account || !chat.EndsWith("@chatroom")))
            return false;
        var working=individual?new Dictionary<string, object>(route):null;
        var dialog=ChatWindow(individual?"高级设置 · "+Text(route,"name"):"群聊 · 全局回复");
        if(!verify) dialog.Owner=this;
        var root = new DockPanel { LastChildFill=true, Margin=new Thickness(22,18,22,15) };
        dialog.Content = root;
        var tabs = new WrapPanel();
        var header=Column(individual?DialogIdentity(working,beforeJoin):
            Column(Label("全局回复",21,true),Gap(4),HelpText("供使用群聊规则的会话继承。单群设置和成员设置优先。"),Gap(14)),
            TabRail(tabs),Gap(14));
        DockPanel.SetDock(header,Dock.Top);root.Children.Add(header);
        var body = new ScrollViewer { VerticalScrollBarVisibility=ScrollBarVisibility.Auto,
                                     HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled };
        var feedback = Label("",12,false,"#9C4542");
        var notice = Label(beforeJoin ? "点击「应用设置」暂存，回到主页面后再接入聊天。" : "",12,false,MutedInk);
        feedback.Visibility=Visibility.Collapsed;
        Action<string> explain=delegate(string message) {
            feedback.Text=message;
            feedback.Visibility=message.Length==0?Visibility.Collapsed:Visibility.Visible;
            notice.Visibility=message.Length==0?Visibility.Visible:Visibility.Collapsed;
        };
        var global = GroupMap(Value(settings, "groupDefaults"));
        var original = individual ? GroupMap(Value(route,"group")) : global;
        var draft = new Dictionary<string, object>(original);
        var effective = new Dictionary<string, object>(global);
        foreach(var pair in draft) effective[pair.Key]=pair.Value;
        var write = new List<Func<bool>>();
        var pages = new List<StackPanel>();
        var buttons = new List<Button>();
        bool membersOpened=false;
        Action request = delegate
        {
            if (!Send(Record("type","group_members","account",account,"chat",chat),false))
                explain("请先启动本地服务，再刷新群名单。");
        };
        Action<int> choose = delegate(int index)
        {
            PaintTabs(buttons,index);
            body.Content=pages[index]; body.ScrollToTop();
            if(individual && index==1 && !membersOpened) { membersOpened=true; request(); }
        };
        Func<string, StackPanel> page = delegate(string name)
        {
            int index = pages.Count;
            var container=Column();
            var button=SectionTab(name,delegate { choose(index); });
            buttons.Add(button); tabs.Children.Add(button); pages.Add(container);
            return container;
        };
        var rules=page("回复规则");
        var people=individual ? page("群成员") : null;
        var rhythm=page("节奏与静默");
        var idle=page("冷场开话题");
        if(individual)page("权限与文件").Children.Add(ChatPermissions(working,dialog));
        Action useRules=delegate { };
        Action<string,object> put = delegate(string key,object value)
        {
            // An untouched per-group field inherits future global changes.
            if(individual && !original.ContainsKey(key) && Object.Equals(value,Value(effective,key))) return;
            draft[key]=value;
        };
        Func<string,string,bool,CheckBox> flag = delegate(string key,string label,bool fallback)
        {
            bool before=Preference(effective,key,fallback);
            var field=Toggle(label,before);
            field.Style=(Style)FindResource("RuleSwitch");
            field.Margin=new Thickness(0,3,0,4);
            field.Click+=delegate {useRules();};
            write.Add(delegate
            {
                bool value=field.IsChecked==true;
                if (!individual || original.ContainsKey(key) || value!=before) put(key,value);
                return true;
            });
            return field;
        };
        Func<string,string,int,int,int,UIElement> number = delegate(string key,string title,int fallback,int min,int max)
        {
            string before=Convert.ToString(Value(effective,key) ?? fallback);
            var field=Editor(before,false);
            field.TextChanged+=delegate {useRules();};
            field.Width=90;
            var line=new DockPanel { LastChildFill=true, Margin=new Thickness(0,4,0,7) };
            DockPanel.SetDock(field,Dock.Right); line.Children.Add(field);
            var label=Label(title); label.VerticalAlignment=VerticalAlignment.Center;
            line.Children.Add(label);
            write.Add(delegate
            {
                int value;
                if(!Int32.TryParse(field.Text.Trim(),out value) || value<min || value>max)
                {
                    explain(title+"  请填写 "+min+" 至 "+max+" 的整数。");
                    choose(individual && key.StartsWith("idle") ? 3 : key.StartsWith("idle") ? 2 : (individual ? 2 : 1));
                    field.Focus();field.SelectAll();return false;
                }
                if(!individual || original.ContainsKey(key) || field.Text.Trim()!=before) put(key,value);
                return true;
            });
            return line;
        };
        var mode=new ComboBox();
        if(individual) {
            mode.Items.Add(Choice("at","仅被 @ 时回复"));
            mode.Items.Add(Choice("auto","收到消息就回复"));
            mode.Items.Add(Choice("", "跟随全局 · " + GroupSummary(null)));
        }
        for(int i=0;i<PolicyKeys.Length;i++) mode.Items.Add(Choice(PolicyKeys[i],PolicyModes[i]));
        Pick(mode,individual && GroupModeIndex(route)!=2?GroupRouteMode(GroupModeIndex(route)):Text(draft,"mode",individual ? "" : "named"));
        useRules=delegate {
            if(individual && (Selected(mode)=="at" || Selected(mode)=="auto")){
                Pick(mode,Text(original,"mode",""));
                notice.Text=beforeJoin?"已切换到群聊规则。应用后，点击「接入聊天」生效。":"已切换为群聊规则，保存后生效。";
            }
        };
        var chance=new ChanceControl(this,Value(effective,"chance") ?? 6);
        var chancePanel=Column(Gap(10),Label("普通消息插话概率",13,true),Gap(5),chance.View,Gap(3),
            Label("例如填 6，表示每条符合条件的闲聊有 6% 的机会触发。0% 仍会接点名和追问。",12,false,"#52686B"));
        var modeInfo=Label("",12,false,"#52686B");
        Action updateMode=delegate
        {
            string value=Selected(mode);
            chancePanel.Visibility=value=="chance" ? Visibility.Visible : Visibility.Collapsed;
            modeInfo.Text=value=="at" || value=="auto" ? "基础模式下不应用成员规则。修改触发条件、成员或节奏后会启用群聊规则。" :
                value=="named" ? "只参与点名、主人发言和符合规则的接话。" :
                value=="all" ? "普通消息也会参与，仍受防抢答、静默和频率限制。" :
                value=="" ? "想单独设本群概率，选择「允许偶尔插话」。" : "点名与普通插话分开判断。";
        };
        mode.SelectionChanged+=delegate{updateMode();}; updateMode();
        write.Add(delegate
        {
            double n;
            if(individual) {
                string key=Selected(mode);
                working["mode"]=key=="at" || key=="auto"? key : "group";
                if(key=="at" || key=="auto") return true;
            }
            if(Selected(mode)=="chance" && !chance.Read(out n))
            { choose(0); explain("插话概率请填 0 至 100。"); chance.Box.Focus(); return false; }
            if(Selected(mode)=="") { draft.Remove("mode"); draft.Remove("chance"); }
            else {
                draft["mode"]=Selected(mode);
                if(Selected(mode)=="chance" && chance.Read(out n)) draft["chance"]=n;
            }
            return true;
        });
        rules.Children.Add(Card(Column(Label("群聊回复方式",15,true),Gap(8),mode,Gap(6),modeInfo,chancePanel)));
        var extraNames=Editor(Text(effective,"aliases"),false);
        extraNames.TextChanged+=delegate {useRules();};
        extraNames.MaxLength=500;
        string oldNames=extraNames.Text;
        write.Add(delegate {
            if(!individual || oldNames!=extraNames.Text) put("aliases",extraNames.Text.Trim());
            return true;
        });
        var atReplies=flag("atReplies","被 @ 时回复",true);
        rules.Children.Add(Card(Column(Label("触发与防抢答",15,true),Gap(8),
            atReplies,
            flag("quoteReplies","有人引用我的消息时回复",true),
            flag("masterAlwaysReply","主人在群里说话就回",true),
            flag("addressGuard","群友在和别人说话时不抢答",true),
            flag("guardOwner","主人在和别人说话时也不抢答",true),
            flag("names","有人直接喊我的名字或外号时回复",true),Gap(6),
            Label("其他外号，用逗号分开",12,false,"#52686B"),Gap(5),extraNames)));
        var applyAll=Toggle("让当前账号已接入的所有群使用群聊规则",false);
        if(!individual && AccountRoutes().Any(r=>Text(r,"id").EndsWith("@chatroom")))
            rules.Children.Add(Card(Column(applyAll,Label("不会恢复已暂停的群，也不会覆盖已单独设置的规则。",12,false,"#52686B"))));
        rhythm.Children.Add(Card(Column(Label("连续接话",15,true),Gap(6),
            flag("followups","被点名后，允许同一位群友连续追问",true),
            number("engagedMinutes","接话窗口（分钟）",6,1,1440),
            number("silentMinutes","被请离后静默（分钟）",10,1,10080),
            Label("静默时只有主人 @ 或引用能提前叫回。暂停群聊后，所有人都无法唤醒。",12,false,"#52686B"))));
        int settle;
        if(!Int32.TryParse(Convert.ToString(Value(settings,"replyDelayMs")),out settle)) settle=1500;
        rhythm.Children.Add(Card(Column(Label("消息节奏",15,true),Gap(7),
            number("cooldownSec","普通插话冷却（秒）",0,0,3600),
            number("maxPerMinute","单群每分钟最多回复（5–30 轮）",15,5,30),
            number("settleMs","连续消息合并等待（毫秒）",settle,0,10000),
            number("maxBatchMs","单轮合并最长等待（毫秒）",5000,0,60000),
            Label("只合并同一人的消息。每个账号的群聊行为还受 30 轮／分钟总量保护。",12,false,"#52686B"))));
        var start=Editor(Text(effective,"idleStart","09:00"),false);
        var end=Editor(Text(effective,"idleEnd","23:00"),false);
        string oldStart=start.Text,oldEnd=end.Text;
        start.TextChanged+=delegate {useRules();};
        end.TextChanged+=delegate {useRules();};
        start.Width=end.Width=92;
        write.Add(delegate
        {
            DateTime parsed;
            foreach(var field in new[]{start,end})
            {
                if(!DateTime.TryParseExact(field.Text.Trim(),"HH:mm",CultureInfo.InvariantCulture,DateTimeStyles.None,out parsed))
                {choose(pages.IndexOf(idle));explain("时间请按 09:00 的格式填写。");field.Focus();return false;}
            }
            if(!individual || start.Text!=oldStart) put("idleStart",start.Text.Trim());
            if(!individual || end.Text!=oldEnd) put("idleEnd",end.Text.Trim());
            return true;
        });
        idle.Children.Add(Card(Column(Label("冷场后主动说一句",15,true),Gap(8),
            individual ? (UIElement)flag("idleEnabled","仅在本群开启",false) :
                Label("这里只设置默认节奏。必须在具体群的「冷场开话题」中单独开启。",13,false,"#0F665C"),
            Label("等群里有人说过话才计时。一次冷场只尝试一次，有新消息就撤销未发出的开场。",12,false,"#52686B"),Gap(12),
            number("idleMinutes","群里安静多久后参与（分钟）",60,5,1440),
            number("idleCooldown","两次开话题间隔（分钟）",120,5,1440),
            number("idleMax","每天最多几次",2,1,20),Gap(8),
            Label("允许时间段 · 电脑本地时间",13,true),Gap(7),Row(start,Label("   至   "),end),
            Gap(7),Label("可以跨午夜，起止时间相同表示全天。",12,false,"#52686B"))));
        if(individual)
        {
            // Keep the member draft separate from settings until the whole dialog is saved.
            var members=new Dictionary<string,object>(GroupMap(Value(original,"members")),StringComparer.Ordinal);
            var roster=new Dictionary<string,string>(StringComparer.Ordinal);
            foreach(var pair in members) roster[pair.Key]=Text(GroupMap(pair.Value),"name",pair.Key);
            var search=Editor("",false);
            var only=Toggle("只看已单独设置的成员",false);
            var list=new ComboBox {MaxDropDownHeight=260};
            var summary=Label("",12,false,"#52686B");
            var source=Label("正在读取名单…",12,false,"#52686B");
            var activeLabel=Label("",14,true);
            var identity=Label("",12,false,"#52686B");
            var memberMode=new ComboBox();
            string[] modes={"","chance","always","direct","mute"};
            string[] modeNames={"跟随本群","单独设置插话概率","普通发言必回","仅被 @ 或引用时回复","不回复此成员"};
            for(int i=0;i<modes.Length;i++) memberMode.Items.Add(Choice(modes[i],modeNames[i]));
            var special=Toggle("作为本群主人 · 称呼和唤醒",false);
            var computer=Toggle("允许申请电脑任务",false);
            computer.Style=(Style)FindResource("RuleSwitch");
            computer.Margin=new Thickness(0,0,0,5);
            var pcHint=Label("",12,false,MutedInk);
            var pcNotice=new Border {Background=Brush("#F2F5F7"),CornerRadius=new CornerRadius(10),
                Padding=new Thickness(13,10,13,10),Child=Column(computer,pcHint)};
            var slider=new ChanceControl(this,6);
            var percent=Column(Gap(8),slider.View,Gap(6),
                Label("只覆盖此人的普通插话概率。0% 仍可点名或追问。需要完全屏蔽请选择「不回复此成员」。",12,false,"#52686B"));
            var form=Column(activeLabel,Gap(4),identity,Gap(9),memberMode,percent,Gap(12),special,
                Gap(5),pcNotice,Gap(8),summary);
            var here=Card(form);
            string boundOwner=Text(CurrentApprover(),"id");
            bool ownerReady=boundOwner.Length>0 && boundOwner!=account && boundOwner!="filehelper"
                && !boundOwner.EndsWith("@chatroom") && AccountRoutes().Any(r=>Text(r,"id")==boundOwner
                    && Preference(r,"enabled",true) && (Text(r,"sender")=="" || Text(r,"sender")==boundOwner));
            Func<string,Dictionary<string,object>,bool> matchesGrant=delegate(string memberId, Dictionary<string,object> entry)
            {
                var grant=GroupMap(Value(entry,"computerGrant"));
                return boundOwner.Length>0 && Text(grant,"account")==account && Text(grant,"chat")==chat &&
                    Text(grant,"sender")==memberId && Text(grant,"approver")==boundOwner && Text(grant,"id").Length>0;
            };
            string selected="";
            bool filling=false;
            var invalid=new HashSet<string>();
            Action reflect=delegate
            {
                string key=Selected(memberMode);
                percent.Visibility=key=="chance"?Visibility.Visible:Visibility.Collapsed;
                special.IsEnabled=selected!=boundOwner && key!="mute";
                if(selected==boundOwner)
                    special.Content="已绑定的主人 · 普通消息仍按本群权限处理";
                else special.Content="作为本群主人 · 称呼和唤醒";
                bool eligible=selected!="" && key!="mute" && (selected==boundOwner || special.IsChecked==true);
                computer.IsEnabled=eligible && ((ownerReady && atReplies.IsChecked==true) || computer.IsChecked==true);
                pcHint.Text=key=="mute" ? "已屏蔽的成员无法申请电脑任务。" :
                    !ownerReady ? "请先在「主人与审批」绑定主人，并接入、启用该主人的私聊。" :
                    atReplies.IsChecked!=true ? "本群已关闭 @ 回复，电脑任务申请暂停。请先打开「回复规则 → 被 @ 时回复」。" :
                    !eligible ? "仅群内主人可申请。普通群消息不会获得电脑权限。" :
                    computer.IsChecked==true ? "群里发「@助手 电脑任务：查看进程数量」。绑定主人须在私聊逐次确认，结果只回主人私聊。" :
                    "开启后，这位成员可申请使用主人工作区和引擎工具。每次均须绑定主人在私聊确认。";
                summary.Text=invalid.Count>0 ? "存在无效概率，请填写 0 至 100。" :
                    "已有 "+members.Count+" 位成员单独设置。选择其他成员可以继续编辑。";
            };
            Action change=delegate
            {
                if(filling || selected=="")return;
                useRules();
                string key=Selected(memberMode);
                bool master=special.IsChecked==true && selected!=boundOwner && key!="mute";
                if(key=="mute" || (!master && selected!=boundOwner))computer.IsChecked=false;
                var old=GroupMap(Value(members,selected));
                bool allow=computer.IsChecked==true && (ownerReady || matchesGrant(selected,old));
                invalid.Remove(selected);
                if(key=="" && !master && !allow) members.Remove(selected);
                else
                {
                    var entry=Record("name",roster[selected],"mode",key,"master",master);
                    if(allow)
                        entry["computerGrant"]=matchesGrant(selected,old) ? old["computerGrant"] :
                            Record("account",account,"chat",chat,"sender",selected,"approver",boundOwner,
                                   "id",Guid.NewGuid().ToString("N"));
                    if(key=="chance")
                    {
                        double n;
                        if(slider.Read(out n)) entry["chance"]=n;
                        else invalid.Add(selected);
                    }
                    members[selected]=entry;
                }
                reflect();
            };
            Action load=delegate
            {
                filling=true;
                selected=Selected(list);
                here.Visibility=selected==""?Visibility.Collapsed:Visibility.Visible;
                if(selected!="")
                {
                    var entry=GroupMap(Value(members,selected));
                    activeLabel.Text=roster[selected];
                    identity.Text=selected;
                    Pick(memberMode,Text(entry,"mode"));
                    double initial;
                    if(!chance.Read(out initial)) initial=6;
                    slider.Set(Value(entry,"chance") ?? initial,false);
                    if(invalid.Contains(selected)) slider.Box.Text="";
                    special.IsChecked=selected==boundOwner || Preference(entry,"master");
                    computer.IsChecked=special.IsChecked==true && Selected(memberMode)!="mute" && matchesGrant(selected,entry);
                }
                reflect();filling=false;
            };
            Action filter=delegate
            {
                string before=selected, term=search.Text.Trim();
                filling=true;
                list.Items.Clear();
                foreach(var pair in roster.OrderByDescending(k=>members.ContainsKey(k.Key)).ThenBy(k=>k.Value))
                {
                    if(only.IsChecked==true && !members.ContainsKey(pair.Key)) continue;
                    if(term.Length>0 && (pair.Value+" "+pair.Key).IndexOf(term,StringComparison.OrdinalIgnoreCase)<0) continue;
                    string suffix=pair.Key.Length>9?"…"+pair.Key.Substring(pair.Key.Length-8):pair.Key;
                    list.Items.Add(Choice(pair.Key,pair.Value+"  ·  "+suffix,pair.Key));
                }
                Pick(list,before); filling=false; load();
            };
            memberMode.SelectionChanged+=delegate {change();};
            slider.Changed=change;
            special.Click+=delegate {change();};
            computer.Click+=delegate {change();};
            atReplies.Click+=delegate {reflect();};
            list.SelectionChanged+=delegate { if(!filling)load(); };
            only.Click+=delegate {filter();};
            search.TextChanged+=delegate {filter();};
            receiveGroupMembers=delegate(Dictionary<string,object> item)
            {
                if(Text(item,"account")!=account || Text(item,"chat")!=chat || account!=SelectedAccountId) return;
                int received=0;
                foreach(var member in Items(Value(item,"items")))
                {
                    string id=Text(member,"id");
                    if(id=="" || id==account || id.EndsWith("@chatroom"))continue;
                    roster[id]=Text(member,"name",id);
                    received++;
                }
                string kind=Text(item,"source");
                if(feedback.Text=="请先启动本地服务，再刷新群名单。")explain("");
                source.Text=kind=="waiting" ? "正在从微信读取群名单，先显示最近回复过的成员…" :
                    kind=="wechat" && received>0 ? "微信已返回 "+received+" 名成员。单独设置过的成员会保留在列表里。" :
                    "暂时只显示最近回复过和已设置的成员。启动对应账号的桥接后可刷新名单。";
                filter();
            };
            filter();
            var searchRow=new DockPanel {LastChildFill=true};
            var refresh=Action("刷新名单",request);
            DockPanel.SetDock(refresh,Dock.Right);refresh.Margin=new Thickness(10,0,0,0);
            searchRow.Children.Add(refresh);searchRow.Children.Add(search);
            people.Children.Add(Card(Column(Label("按昵称、备注或内部标识搜索",14,true),Gap(8),
                searchRow,Gap(8),source,Gap(10),only,Gap(3),list)));
            people.Children.Add(here);
            write.Add(delegate
            {
                if(invalid.Count>0){
                    choose(1);only.IsChecked=false;search.Text="";filter();Pick(list,invalid.First());
                    explain("请改正成员的插话概率。");slider.Box.Focus();return false;
                }
                if(members.Count>0) draft["members"]=members;
                else draft.Remove("members");
                return true;
            });
        }
        Func<Dictionary<string,object>,bool> commit=delegate(Dictionary<string,object> options){
            if(!individual)return StoreGroupDefaults(account,options,applyAll.IsChecked==true);
            if(options.Count>0)working["group"]=options;else working.Remove("group");
            return StoreChatDraft(route,working,beforeJoin);
        };
        Action save=delegate
        {
            explain("");
            foreach(var check in write) if(!check()) return;
            if(!commit(draft))
            {explain("未保存，请检查账号、聊天和设置目录。");return;}
            dialog.DialogResult=true;
        };
        var buttonsBottom=Row(Action("取消",delegate {dialog.Close();}),
            Action(beforeJoin?"应用设置":individual?"保存设置":"保存全局设置",save,"AccentAction"));
        var resetButton=Action("恢复跟随全局",delegate
        {
            if(MessageBox.Show(dialog,"回复与节奏将恢复全局默认。保留成员规则（含电脑任务申请资格），关闭本群冷场开话题。","恢复跟随全局",
                MessageBoxButton.OKCancel,MessageBoxImage.Question)!=MessageBoxResult.OK) return;
            if(!write.Last()())return;
            var reset=Record();
            if(draft.ContainsKey("members")) reset["members"]=draft["members"];
            working["mode"]="group";
            if(commit(reset))dialog.DialogResult=true;
            else explain("保存失败，请检查当前账号。");
        },"Quiet");
        resetButton.HorizontalAlignment=HorizontalAlignment.Left;
        resetButton.Visibility=individual?Visibility.Visible:Visibility.Collapsed;
        var footer=Column(Gap(8),notice,feedback,Gap(7),Ends(resetButton,buttonsBottom));
        DockPanel.SetDock(footer,Dock.Bottom); root.Children.Add(footer); root.Children.Add(body);
        choose(0);
        try
        {
            if(verify)
            {
                for(int i=0;i<pages.Count;i++)
                {
                    body.Content=pages[i];root.Measure(new Size(610,640));root.Arrange(new Rect(0,0,610,640));
                }
                foreach(var check in write) if(!check())throw new InvalidOperationException("群聊设置默认值检查失败。");
                return true;
            }
            return dialog.ShowDialog()==true;
        }
        finally {receiveGroupMembers=null;}
    }

    private bool StoreGroupDefaults(string account,Dictionary<string,object> draft,bool all)
    {
        if(SelectedAccountId!=account)return false;
        if(!all)return TrySaveSetting("groupDefaults",draft);
        var touched=AccountRoutes().Where(r=>Text(r,"id").EndsWith("@chatroom")).ToList();
        var oldModes=touched.Select(r=>Text(r,"mode","at")).ToList();
        foreach(var r in touched)r["mode"]="group";
        if(TrySaveSetting("groupDefaults",draft))return true;
        for(int i=0;i<touched.Count;i++)touched[i]["mode"]=oldModes[i];
        return false;
    }
    private void CheckGroupControls()
    {
        var sample=Record("id","example@chatroom","account",SelectedAccountId,"name","群聊自检","mode","group",
            "group",Record("mode","chance","chance",12.5,"members",Record("test-one",Record("name","同名","mode","chance","chance",27),
                "test-two",Record("name","同名","mode","direct"))));
        EditGroup(null,true);
        EditGroup(sample,true);
    }
}
