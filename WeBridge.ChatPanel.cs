using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Media;
using Forms = System.Windows.Forms;
using RowData = System.Collections.Generic.Dictionary<string,object>;

internal sealed partial class WorkspaceWindow
{
    private const string PersonMark="M16 8 A4 4 0 1 1 8 8 A4 4 0 1 1 16 8 M4 21 C4 12 20 12 20 21";
    private const string GroupMark="M13 8 A3.7 3.7 0 1 1 5.6 8 A3.7 3.7 0 1 1 13 8 M2 20 C2 12 16.6 12 16.6 20 M16 4.4 C20.4 5 20.4 11 16 11.6 M18.5 14.6 Q22 15.8 22 20";
    private const string OwnerMark="M3 6 L8 11 12 4 16 11 21 6 19 17 H5 Z M6 20 H18";
    private const string ChatMark="M4 16 C-1 12 2 4 10 4 C16 4 19 8 17 13 C15.8 16.2 12 17.6 7 17 L3.5 19 Z M18.5 10 Q23 11.5 22 16 Q21.8 17.5 20 19 L20.8 21 17.5 20 Q13 20 11.5 17.4";
    private const string TuneMark="M3 7 H6 M11 7 H21 M3 17 H13 M18 17 H21 M11 7 A2.5 2.5 0 1 1 6 7 A2.5 2.5 0 1 1 11 7 M18 17 A2.5 2.5 0 1 1 13 17 A2.5 2.5 0 1 1 18 17";
    private const string ClockMark="M3 5 V10 H8 M3 10 A9 9 0 1 1 4.4 16.6 M12 7 V12 L15 14";
    private const string SearchMark="M17 10 A7 7 0 1 0 3 10 A7 7 0 1 0 17 10 M15.5 15.5 L21.5 21.5";
    private const string PauseMark="M8 5 V19 M16 5 V19";
    private const string PlayMark="M6 4 L20 12 6 20 Z";
    private const string PlusMark="M12 4 V20 M4 12 H20";
    private const string EngineMark="M6 5 H18 Q19 5 19 6 V18 Q19 19 18 19 H6 Q5 19 5 18 V6 Q5 5 6 5 M9 9 H15 V15 H9 Z M9 2 V5 M15 2 V5 M9 19 V22 M15 19 V22 M2 9 H5 M2 15 H5 M19 9 H22 M19 15 H22";
    private const string SwitchMark="M3 8 H20 L16 4 M21 16 H4 L8 20";
    private const string RefreshMark="M3 4 V10 H9 M21 20 V14 H15 M3 10 A9 9 0 0 1 20 8 M21 14 A9 9 0 0 1 4 16";
    private const string ChatColor="#0A8273";
    private const string MutedInk="#617080";

    private Action refreshWeChatStrip, refreshJoinChoice, refreshJoinedRows;
    private bool changingCandidates;
    private int weChatSection;
    private RowData joinDraft;

    private UIElement Mark(string geometry, double size, string color, double weight=1.8)
    {
        var path = new System.Windows.Shapes.Path {
            Data=Geometry.Parse(geometry), Stroke=Brush(color), StrokeThickness=weight,
            StrokeLineJoin=PenLineJoin.Round, StrokeStartLineCap=PenLineCap.Round, StrokeEndLineCap=PenLineCap.Round
        };
        var stage = new Grid { Width=24, Height=24, IsHitTestVisible=false };
        stage.Children.Add(path);
        return new Viewbox { Width=size, Height=size, Child=stage, VerticalAlignment=VerticalAlignment.Center };
    }

    private TextBlock ShortLine(string text, double size=13, bool bold=false, string color="#192A2D")
    {
        var line=Label(text,size,bold,color);
        line.TextWrapping=TextWrapping.NoWrap;
        line.TextTrimming=TextTrimming.CharacterEllipsis;
        line.VerticalAlignment=VerticalAlignment.Center;
        return line;
    }

    private static Border Space(double width) { return new Border { Width=width }; }

    private static DockPanel Ends(UIElement left, UIElement right)
    {
        var line=new DockPanel { LastChildFill=true };
        DockPanel.SetDock(right,Dock.Right);
        line.Children.Add(right); line.Children.Add(left);
        return line;
    }

    private Button IconText(string name,string glyph,Action action,string style="Quiet",string color="#52686B")
    {
        var button=Action("",action,style);
        if(style=="AccentAction") color="#F6FFFC";
        var label=ShortLine(name,12.5,true,color);
        var icon=Mark(glyph,15.5,color,glyph==PauseMark?2.5:1.9);
        button.Content=Row(icon,Space(5),label);
        button.VerticalAlignment=VerticalAlignment.Center;
        button.Margin=new Thickness(0);
        button.MinHeight=31;
        button.Padding=new Thickness(10,5,10,5);
        button.Height=32;
        AutomationProperties.SetName(button,name);
        return button;
    }

    private Border Pictogram(string glyph,string ink,string background,double size=36)
    {
        return new Border { Width=size,Height=size,Background=Brush(background), CornerRadius=new CornerRadius(size*.31),
            Child=Mark(glyph,size*.54,ink), VerticalAlignment=VerticalAlignment.Center };
    }

    private Border SmallTag(string text,string ink,string bg)
    {
        return new Border { Background=Brush(bg), CornerRadius=new CornerRadius(6),Padding=new Thickness(8,3,8,3),
            Child=ShortLine(text,11.5,true,ink),HorizontalAlignment=HorizontalAlignment.Left,VerticalAlignment=VerticalAlignment.Center };
    }

    private FrameworkElement HintField(Control input,string hint,bool search=false)
    {
        var panel=new Grid { MinHeight=36 };
        var box=input as TextBox;
        var picker=input as ComboBox;
        panel.Children.Add(input);
        AutomationProperties.SetName(input,hint);
        if(search){
            input.Padding=new Thickness(33,7,8,7);
            var icon=new Border { Child=Mark(SearchMark,16,MutedInk),Margin=new Thickness(11,0,0,0),
                                  HorizontalAlignment=HorizontalAlignment.Left,IsHitTestVisible=false };
            panel.Children.Add(icon);
        }
        var ghost=ShortLine(hint,12.5,false,MutedInk);
        ghost.Margin=new Thickness(search?34:12,0,picker==null?8:30,0);
        ghost.IsHitTestVisible=false;
        panel.Children.Add(ghost);
        Action update=delegate {
            bool empty=box!=null ? box.Text.Length==0 : picker.SelectedIndex<0;
            ghost.Visibility=empty?Visibility.Visible:Visibility.Collapsed;
        };
        if(box!=null)box.TextChanged+=delegate { update(); };
        if(picker!=null)picker.SelectionChanged+=delegate { update(); };
        update();
        return panel;
    }

    private Button SectionTab(string text, Action action)
    {
        var b=Action(text,action,"TabAction");
        b.Margin=new Thickness(0,0,2,0);
        b.VerticalAlignment=VerticalAlignment.Center;
        return b;
    }

    private void PaintTabs(IList<Button> tabs,int index)
    {
        for(int i=0;i<tabs.Count;i++){
            tabs[i].Style=(Style)FindResource(i==index?"SelectedTab":"TabAction");
            tabs[i].FontWeight=i==index?FontWeights.SemiBold:FontWeights.Normal;
        }
    }

    private Border TabRail(UIElement buttons)
    {
        return new Border { Background=Brush("#E8EFEE"), CornerRadius=new CornerRadius(10),
            Padding=new Thickness(3,3,1,3), Child=buttons,HorizontalAlignment=HorizontalAlignment.Left,
            VerticalAlignment=VerticalAlignment.Center };
    }

    private static string ChatTier(RowData route,bool owner)
    {
        if(owner)return "主人";
        return Text(route,"capability").Split('+').Any(x=>x=="attachments" || x=="library" || x=="research")
            ? "助手" : "聊天";
    }

    private bool OwnerRoute(RowData r)
    {
        return Text(r,"account")==SelectedAccountId && Text(r,"id")==Text(CurrentApprover(),"id") &&
               !Text(r,"id").EndsWith("@chatroom");
    }

    private string RuleCaption(RowData r)
    {
        if(!Text(r,"id").EndsWith("@chatroom"))return OwnerRoute(r)?"主人私聊":"自动回复";
        return GroupModeIndex(r)==2 ? GroupSummary(r) : GroupModes[GroupModeIndex(r)];
    }

    private UIElement WeChatPage()
    {
        if (!accountCatalogLoaded) ScanWechatAccounts();
        bridgeValue=Label(bridgeStatus,14,true);
        bridgeStart=Action("启动桥接",Attach,"AccentAction");
        bridgeStop=Action("停止桥接",delegate {BridgeCommand("detach");});
        bridgeRestart=Action("重启桥接",delegate {BridgeCommand("restart_bridge");});
        if(guiding)return GuideWechatPage();
        var page=Column();
        page.Children.Add(ConnectionStrip());
        var pages=new[]{Column(), Column(ApprovalCard(),InteractionSettings()), Column(ReplySettings())};
        var buttons=new List<Button>();
        var rail=Row();
        Action<int> select=delegate(int n) {
            weChatSection=n;
            for(int i=0;i<pages.Length;i++) pages[i].Visibility=i==n?Visibility.Visible:Visibility.Collapsed;
            PaintTabs(buttons,n);
        };
        foreach(string title in new[]{"聊天接入","主人与审批","回复偏好"}){
            int n=buttons.Count;
            var button=SectionTab(title,delegate { select(n); });
            buttons.Add(button);rail.Children.Add(button);
        }
        var globals=IconText("全局回复",TuneMark,delegate {
            if(EditGroup(null)) { if(refreshJoinedRows!=null)refreshJoinedRows(); if(refreshJoinChoice!=null)refreshJoinChoice(); }
        },"Action","#235F55");
        globals.ToolTip="为使用群聊规则的会话设置默认回复方式和概率";
        var switcher=Ends(TabRail(rail),globals);
        switcher.Margin=new Thickness(0,0,0,13);
        page.Children.Add(switcher);
        pages[0].Children.Add(JoinChatCard());
        pages[0].Children.Add(JoinedChatCard());
        foreach(var p in pages)page.Children.Add(p);
        select(weChatSection);
        FilterContacts();
        return page;
    }

    private UIElement ConnectionStrip()
    {
        var accountName=ShortLine("",16,true);
        var accountId=ShortLine("",12,false,MutedInk);
        uiaStatus=ShortLine("",12,false,MutedInk);
        var icon=Pictogram(ChatMark,"#F6FFFC","#078978",43);
        var manageBody=Column();
        var more=new Border {BorderBrush=panelLine, BorderThickness=new Thickness(0,1,0,0),
            Margin=new Thickness(0,13,0,0),Padding=new Thickness(0,13,0,0),Child=manageBody};
        more.Visibility=SelectedAccount.Length==0?Visibility.Visible:Visibility.Collapsed;
        var switcher=IconText("管理账号",SwitchMark,delegate {
            more.Visibility=more.Visibility==Visibility.Visible?Visibility.Collapsed:Visibility.Visible;
        },"Quiet",ChatColor);
        switcher.ToolTip="展开或收起账号列表、刷新账号和界面自检";
        var accountChoices = AccountOptions();
        manageBody.Children.Add(accountChoices);
        var names=new Grid();
        names.ColumnDefinitions.Add(new ColumnDefinition {Width=GridLength.Auto, MaxWidth=180});
        names.ColumnDefinitions.Add(new ColumnDefinition());
        names.Children.Add(accountName);
        accountId.Margin=new Thickness(10,1,0,0);
        Grid.SetColumn(accountId,1); names.Children.Add(accountId);
        var lead=Column(names,Gap(4),uiaStatus);
        lead.VerticalAlignment=VerticalAlignment.Center;
        lead.Margin=new Thickness(13,0,8,0);
        var controls=Row(switcher,Space(5),bridgeRestart,bridgeStart,bridgeStop);
        controls.VerticalAlignment=VerticalAlignment.Center;
        bridgeRestart.Margin=new Thickness(0,0,7,0);
        bridgeStop.Margin=bridgeStart.Margin=new Thickness(0);
        foreach(var button in new[]{bridgeStart,bridgeStop,bridgeRestart}){
            button.Height=34;button.MinHeight=32;button.Padding=new Thickness(11,5,11,5);
        }
        var bar=new DockPanel { LastChildFill=true };
        DockPanel.SetDock(controls,Dock.Right);bar.Children.Add(controls);bar.Children.Add(icon);bar.Children.Add(lead);
        refreshWeChatStrip=delegate {
            var row=wechatAccounts.FirstOrDefault(r=>Text(r,"account")==SelectedAccount);
            string title=liveAccountName.Length>0?liveAccountName:Text(row,"name");
            accountName.Text=SelectedAccount.Length==0?"选择微信账号":title.Length>0?title:SelectedAccountId;
            accountId.Text=title.Length==0?"":SelectedAccountId;
            names.ToolTip=SelectedAccountId;
            uiaStatus.ToolTip=uiaStatus.Text;
            bool stopped=bridgeState=="stopped" || bridgeState=="stopping";
            bridgeStart.Visibility=stopped?Visibility.Visible:Visibility.Collapsed;
            bridgeStop.Visibility=stopped?Visibility.Collapsed:Visibility.Visible;
            bridgeRestart.Visibility=bridgeState=="running"?Visibility.Visible:Visibility.Collapsed;
        };
        var card=Card(Column(bar,more));
        card.Padding=new Thickness(18,15,18,15);
        return card;
    }

    private Border InteractionSettings()
    {
        var moments=Toggle("允许主人在私聊中发布文字朋友圈", Preference(settings,"momentsEnabled"));
        moments.Click+=delegate { if(!TrySaveSetting("momentsEnabled",moments.IsChecked==true)) moments.IsChecked=Preference(settings,"momentsEnabled"); };
        var pat=Toggle("启用微信拍一拍（私聊可自动回拍）",Preference(settings,"patEnabled"));
        pat.Click+=delegate { if(!TrySaveSetting("patEnabled",pat.IsChecked==true)) pat.IsChecked=Preference(settings,"patEnabled"); };
        return Card(Column(Label("微信互动",16,true),Gap(12),pat,Gap(7),moments,Gap(3),
            Label("朋友圈指令只接受已绑定的主人私聊，发送结果在微信和诊断中显示。",12,false,MutedInk)));
    }

    private void VerifyChatPanel()
    {
        // Test data only. Preparing a group must never make it an active route.
        string account=SelectedAccountId, room="preview@chatroom";
        contacts.Add(Record("wxid",room,"name","群聊预览"));
        contacts.Add(Record("wxid","other@chatroom","name","第二个群"));
        FilterContacts();
        Pick(contactPicker,room);
        if(joinDraft==null || GroupModeIndex(joinDraft)!=0 ||
           !HelpControls<Button>(viewport).Any(b=>AutomationProperties.GetName(b)=="高级设置" && b.IsEnabled))
            throw new InvalidDataException("接入前的高级设置不可用。");
        var original=joinDraft;
        var edited=new RowData(original);
        edited["capability"]="attachments";
        edited["mode"]="group";
        edited["group"]=Record("mode","chance","chance",15,"members",
            Record("fixture",Record("mode","chance","chance",83)));
        if(!StoreChatDraft(original,edited,true))throw new InvalidDataException("无法暂存群设置。");
        contacts.Reverse();
        FilterContacts();
        if(!Object.ReferenceEquals(joinDraft,edited) || Selected(contactPicker)!=room ||
           AccountRoutes().Any(r=>Text(r,"id")==room))
            throw new InvalidDataException("同步联系人丢失了草稿或提前接入。");
        Pick(contactPicker,"other@chatroom");
        if(joinDraft==null || joinDraft.ContainsKey("group") || Text(joinDraft,"capability")!="chat" ||
           StoreChatDraft(original,edited,true))
            throw new InvalidDataException("跨群错误复用了旧的权限或群聊规则。");
        var row=JoinedRow(edited,true,true);
        row.Measure(new Size(580,Double.PositiveInfinity));
        row.Arrange(new Rect(0,0,580,row.DesiredSize.Height));
        foreach(string title in new[]{"记录","暂停","设置"})
        {
            var button=HelpControls<Button>(row).Single(b=>AutomationProperties.GetName(b)==title);
            if(button.Height!=32 || button.VerticalAlignment!=VerticalAlignment.Center || row.DesiredSize.Height>66)
                throw new InvalidDataException("已接入操作必须保持一行。");
        }
        if(account!=SelectedAccountId)throw new InvalidDataException("群聊设置意外更换了账号。");
    }

    private RowData FreshRoute(string id)
    {
        var contact=contacts.FirstOrDefault(row=>Text(row,"wxid")==id);
        if(SelectedAccountId.Length==0 || contact==null || id.Length==0)return null;
        return Record("id",id,"name",ContactName(contact),"account",SelectedAccountId,"enabled",true,
                      "capability","chat","mode",id.EndsWith("@chatroom")?"at":"auto");
    }

    private string CommitNewRoute(RowData proposed)
    {
        string id=Text(proposed,"id");
        if(id.Length==0 || SelectedAccountId.Length==0 || Text(proposed,"account")!=SelectedAccountId)
            return "请先选登录账号，再选择该账号的会话。";
        var contact=contacts.FirstOrDefault(row=>Text(row,"wxid")==id);
        if(contact==null) return "列表已变化，请重新选择聊天。";
        var rows=Routes();
        if(rows.Any(row=>Text(row,"id")==id && Text(row,"account",SelectedAccountId)==SelectedAccountId))
            return "该聊天已接入。可以在下方打开设置。";
        var added=new RowData(proposed);
        added["name"]=ContactName(contact);
        rows.Add(added);
        if(!TrySaveSetting("routes",rows))return "接入未保存，请检查设置目录。";
        Log("已接入「"+ContactName(contact)+"」。");
        return "";
    }

    private bool StoreChatDraft(RowData target,RowData draft,bool beforeJoin)
    {
        string id=Text(target,"id"), account=Text(target,"account");
        if(id.Length==0 || account.Length==0 || account!=SelectedAccountId ||
           Text(draft,"id")!=id || Text(draft,"account")!=account)return false;
        var existing=AccountRoutes().FirstOrDefault(row=>Text(row,"id")==id);
        if(beforeJoin)
        {
            if(existing!=null || !Object.ReferenceEquals(joinDraft,target) ||
               Selected(contactPicker)!=id || !contacts.Any(c=>Text(c,"wxid")==id))return false;
            joinDraft=draft;
            return true;
        }
        if(!Object.ReferenceEquals(existing,target))return false;
        var rows=Routes();
        int index=rows.IndexOf(target);
        if(index<0)return false;
        rows[index]=draft;
        return TrySaveSetting("routes",rows);
    }

    private Border JoinChatCard()
    {
        var heading=ShortLine("接入一个聊天",16,true);
        var selectedRule=ShortLine("",12,false,MutedInk);
        selectedRule.HorizontalAlignment=HorizontalAlignment.Right;
        var titleRow=new DockPanel {LastChildFill=true};
        DockPanel.SetDock(heading,Dock.Left);titleRow.Children.Add(heading);
        selectedRule.Margin=new Thickness(10,0,0,0);titleRow.Children.Add(selectedRule);
        contactSearch=Editor("",false);
        contactPicker=new ComboBox { MaxDropDownHeight=330 };
        var search=HintField(contactSearch,"搜索群名或联系人",true);
        var picker=HintField(contactPicker,"选择聊天");
        var hint=Label("",12,false,"#9C4542"); hint.Visibility=Visibility.Collapsed;
        Action<string,bool> note=delegate(string message,bool warn) {
            hint.Text=message;hint.Foreground=Brush(warn?"#9C4542":ChatColor);
            hint.Margin=new Thickness(0,9,0,0);
            hint.Visibility=message==""?Visibility.Collapsed:Visibility.Visible;
        };
        var advanced=IconText("高级设置",TuneMark,delegate {
            string id=Selected(contactPicker);
            var active=AccountRoutes().FirstOrDefault(r=>Text(r,"id")==id);
            var target=active ?? joinDraft;
            contactPicker.ToolTip=target==null?"先在电脑微信中打开目标聊天":Text(target,"name")+"  ·  "+id;
            if(target==null || id!=Text(target,"id"))return;
            if(EditChat(target,active==null)) {
                refreshJoinChoice();refreshJoinedRows();
                note(active==null?"已暂存本次设置，点击「接入聊天」后生效。":"已更新此聊天的设置。",false);
            }
        },"Action","#192A2D");
        advanced.ToolTip="为当前聊天设置回复模式、群成员概率和工具权限";
        var add=IconText("接入聊天",PlusMark,delegate {
            string id=Selected(contactPicker);
            if(joinDraft==null || Text(joinDraft,"id")!=id)return;
            string name=Text(joinDraft,"name");
            string error=CommitNewRoute(joinDraft);
            if(error!=""){note(error,true);return;}
            contactPicker.SelectedIndex=-1;
            contactSearch.Clear();
            joinDraft=null;refreshJoinChoice();refreshJoinedRows();
            note("已接入「"+name+"」，可在下方继续调整。",false);
        },"AccentAction");
        advanced.Height=add.Height=36;
        var actions=Row(advanced,Space(8),add);
        actions.VerticalAlignment=VerticalAlignment.Center;
        var form=new Grid();
        form.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(1,GridUnitType.Star) });
        form.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(1.17,GridUnitType.Star) });
        form.ColumnDefinitions.Add(new ColumnDefinition { Width=GridLength.Auto });
        search.Margin=picker.Margin=new Thickness(0,0,9,0);
        Grid.SetColumn(picker,1);Grid.SetColumn(actions,2);
        form.Children.Add(search);form.Children.Add(picker);form.Children.Add(actions);
        refreshJoinChoice=delegate {
            if(changingCandidates)return;
            string id=Selected(contactPicker);
            var active=AccountRoutes().FirstOrDefault(r=>Text(r,"id")==id);
            if(id=="" || active!=null)joinDraft=null;
            else if(joinDraft==null || Text(joinDraft,"id")!=id || Text(joinDraft,"account")!=SelectedAccountId)
                joinDraft=FreshRoute(id);
            var target=active ?? joinDraft;
            add.IsEnabled=active==null && target!=null;
            advanced.IsEnabled=target!=null;
            selectedRule.Text=target==null?(contactPicker.Items.Count==0 && contactSearch.Text.Length==0?
                "启动桥接后同步微信聊天列表":"选中后可先设置规则和权限"):
                ChatTier(target,OwnerRoute(target))+"模式  ·  "+RuleCaption(target);
            selectedRule.ToolTip=selectedRule.Text;
            note(active!=null?"已接入，可直接打开高级设置。":
                contactSearch.Text.Length>0 && contactPicker.Items.Count==0?"没有匹配的聊天，试试昵称、备注或群名。":"",false);
        };
        contactPicker.SelectionChanged+=delegate {if(refreshJoinChoice!=null)refreshJoinChoice();};
        contactSearch.TextChanged+=delegate {FilterContacts();};
        var card=Card(Column(titleRow,Gap(12),form,GroupNameHint(contactPicker),hint));
        card.Padding=new Thickness(18,15,18,17);
        return card;
    }

    private StackPanel NoItems(string glyph,string title,string detail,int margin)
    {
        var empty=Column(Pictogram(glyph,ChatColor,"#E2F2EB",40),Gap(10),
                         ShortLine(title,14,true),Gap(5),Label(detail,12,false,MutedInk));
        foreach(FrameworkElement child in empty.Children)child.HorizontalAlignment=HorizontalAlignment.Center;
        empty.Margin=new Thickness(8,margin,8,margin);
        return empty;
    }

    private Border JoinedChatCard()
    {
        var count=ShortLine("",12,true,ChatColor);
        var heading=Row(ShortLine("已接入",16,true),Space(8),
            new Border {CornerRadius=new CornerRadius(7),Padding=new Thickness(7,2,7,2),Background=Brush("#E2F2EB"),
                        VerticalAlignment=VerticalAlignment.Center,Child=count});
        var term=Editor("",false);term.MinHeight=30;term.Height=32;
        var search=HintField(term,"查找已接入",true);
        search.Width=165;
        var filter=Row();
        var buttons=new List<Button>();
        var list=Column();
        int selected=0;
        refreshJoinedRows=delegate {
            var current=AccountRoutes();
            count.Text=current.Count.ToString(CultureInfo.InvariantCulture);
            var query=term.Text.Trim();
            list.Children.Clear();
            foreach(var row in current) {
                string id=Text(row,"id");
                bool group=id.EndsWith("@chatroom"), active=Preference(row,"enabled",true);
                if((selected==1 && !group)||(selected==2 && group)||(selected==3 && active))continue;
                if((Text(row,"name")+" "+id).IndexOf(query,StringComparison.CurrentCultureIgnoreCase)<0)continue;
                list.Children.Add(JoinedRow(row,group,active));
            }
            if(list.Children.Count==0)
            {
                list.Children.Add(NoItems(ChatMark,current.Count==0?"还没有接入聊天":"没有匹配的聊天",
                    current.Count==0?"在上方选择一个群聊或好友。":"试试其他关键词或切换筛选。",22));
            }
            PaintTabs(buttons,selected);
        };
        foreach(var name in new[]{"全部","群聊","私聊","已暂停"})
        {
            int n=buttons.Count;
            var button=SectionTab(name,delegate {selected=n;refreshJoinedRows();});
            button.FontSize=12;button.Padding=new Thickness(10,4,10,4);
            button.MinHeight=27;
            filter.Children.Add(button);buttons.Add(button);
        }
        term.TextChanged+=delegate {if(refreshJoinedRows!=null)refreshJoinedRows();};
        var tools=Row(TabRail(filter),Space(12),search);
        var header=Ends(heading,tools);
        header.Margin=new Thickness(18,13,18,12);
        var card=Card(Column(header,list));
        card.Padding=new Thickness(0,0,0,5);
        card.SizeChanged+=delegate { search.Width=card.ActualWidth<695?132:185; };
        refreshJoinedRows();
        return card;
    }

    private Border JoinedRow(RowData r,bool group,bool active)
    {
        string id=Text(r,"id"), name=Text(r,"name","微信会话"),account=Text(r,"account");
        bool owner=OwnerRoute(r);
        string tier=ChatTier(r,owner);
        string ink=owner?"#A56712":group?ChatColor:"#5067B3";
        string tint=owner?"#FFF1D7":group?"#E2F2EB":"#EAF0FF";
        var avatar=Pictogram(owner?OwnerMark:group?GroupMark:PersonMark,ink,tint,36);
        var caption=ShortLine(name,14,true);
        var info=ShortLine(owner?"主人私聊":(group?"群聊":"私聊")+"  ·  "+RuleCaption(r),12,false,MutedInk);
        var label=Column(caption,Gap(3),info);
        label.VerticalAlignment=VerticalAlignment.Center;
        label.Margin=new Thickness(11,0,8,0);
        var line=new DockPanel { LastChildFill=true };
        line.Children.Add(avatar);line.Children.Add(label);
        var badge=SmallTag(tier+"模式",owner?"#A56712":tier=="助手"?"#5067B3":MutedInk,
                           owner?"#FFF1D7":tier=="助手"?"#EAF0FF":"#F2F5F7");
        var stateDot=new Border {Width=7,Height=7,CornerRadius=new CornerRadius(4),Background=Brush(active?"#12AB86":"#94A0B1")};
        var status=Row(stateDot,Space(6),ShortLine(active?"已启用":"已暂停",12,false,active?"#126D4D":MutedInk));
        status.VerticalAlignment=VerticalAlignment.Center;
        Action edit=delegate {
            if(SelectedAccountId==account && EditChat(r,false)) { refreshJoinChoice();refreshJoinedRows(); }
        };
        var open=Action("",edit,"Quiet");
        open.Padding=new Thickness(4,0,0,0);open.Height=51;
        open.Margin=new Thickness(0,0,8,0);open.HorizontalContentAlignment=HorizontalAlignment.Stretch;
        open.Content=line;
        open.ToolTip=name+"  ·  "+id+"\n"+RuleCaption(r);
        AutomationProperties.SetName(open,"打开设置 · "+name);
        var pause=IconText(active?"暂停":"恢复",active?PauseMark:PlayMark,delegate {
            if(SelectedAccountId!=account)return;
            var row=AccountRoutes().FirstOrDefault(item=>Text(item,"id")==id);
            if(row==null)return;
            var changed=new RowData(row);
            changed["enabled"]=!active;
            if(StoreChatDraft(row,changed,false))refreshJoinedRows();
        },"Quiet",active?"#52686B":ChatColor);
        var log=IconText("记录",ClockMark,delegate {
            if(SelectedAccountId==account){historyChat=id;Navigate("history");}
        });
        var settingsButton=IconText("设置",TuneMark,edit,"SoftAction",ChatColor);
        foreach(var button in new[]{pause,log,settingsButton}){
            button.Width=65;button.Padding=new Thickness(6,4,6,4);
            button.ToolTip=Convert.ToString(AutomationProperties.GetName(button))+" · "+name;
        }
        var actions=Row(pause,Space(3),log,Space(7),settingsButton);
        actions.VerticalAlignment=VerticalAlignment.Center;
        var grid=new Grid {Height=62};
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(1,GridUnitType.Star) });
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(.30,GridUnitType.Star), MinWidth=82,MaxWidth=158});
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width=new GridLength(.25,GridUnitType.Star), MinWidth=78,MaxWidth=138});
        grid.ColumnDefinitions.Add(new ColumnDefinition { Width=GridLength.Auto });
        Grid.SetColumn(badge,1);Grid.SetColumn(status,2);Grid.SetColumn(actions,3);
        grid.Children.Add(open);grid.Children.Add(badge);grid.Children.Add(status);grid.Children.Add(actions);
        return new Border { BorderBrush=Brush("#E0EBE7"), BorderThickness=new Thickness(0,1,0,0),
            Margin=new Thickness(14,0,18,0), Child=grid };
    }

    private bool EditChat(RowData source,bool beforeJoin)
    {
        if(source==null || Text(source,"account")!=SelectedAccountId)return false;
        if(Text(source,"id").EndsWith("@chatroom"))return EditGroup(source,false,beforeJoin);
        var draft=new RowData(source);
        var window=ChatWindow("高级设置 · "+Text(source,"name"));
        window.Owner=this;
        window.Height=Math.Min(560,SystemParameters.WorkArea.Height-12);
        var root=new DockPanel { LastChildFill=true, Margin=new Thickness(22,19,22,18) };
        var header=DialogIdentity(draft,beforeJoin);
        DockPanel.SetDock(header,Dock.Top);root.Children.Add(header);
        var feedback=Label("",12,false,"#9C4542");
        var apply=Action(beforeJoin?"应用设置":"保存设置",delegate {
            if(StoreChatDraft(source,draft,beforeJoin))window.DialogResult=true;
            else feedback.Text="账号或会话已变化，请重新选择。";
        },"AccentAction");
        var actions=Row(Action("取消",delegate {window.Close();}),apply);
        actions.HorizontalAlignment=HorizontalAlignment.Right;
        var footer=Column(feedback,Gap(7),actions);
        DockPanel.SetDock(footer,Dock.Bottom);root.Children.Add(footer);
        root.Children.Add(new ScrollViewer{Content=ChatPermissions(draft,window),
            VerticalScrollBarVisibility=ScrollBarVisibility.Auto, HorizontalScrollBarVisibility=ScrollBarVisibility.Disabled});
        window.Content=root;
        return window.ShowDialog()==true;
    }

    private Window ChatWindow(string title)
    {
        var area=SystemParameters.WorkArea;
        var win=new Window {
            Title=title,Width=Math.Min(690,area.Width),Height=Math.Min(756,area.Height-16),
            MinWidth=510,MinHeight=410,ShowInTaskbar=false,WindowStartupLocation=WindowStartupLocation.CenterOwner,
            Background=Brush("#F2F7F5"),Foreground=Brush("#192A2D"),Icon=Icon,FontFamily=FontFamily,
            FontSize=FontSize,UseLayoutRounding=true
        };
        win.Resources.MergedDictionaries.Add(Resources);
        return win;
    }

    private UIElement DialogIdentity(RowData target,bool beforeJoin)
    {
        string id=Text(target,"id");
        bool group=id.EndsWith("@chatroom");
        var title=ShortLine(Text(target,"name"),19,true);
        title.ToolTip=id;
        var identity=Column(title,Gap(3),ShortLine((group?"群聊":"私聊")+"  ·  "+id,12,false,MutedInk));
        identity.Margin=new Thickness(12,0,6,0);
        var row=new DockPanel { LastChildFill=true,Margin=new Thickness(0,0,0,15) };
        var tag=SmallTag(beforeJoin?"待接入":Preference(target,"enabled",true)?"已接入":"已暂停","#235F55","#E2F2EB");
        DockPanel.SetDock(tag,Dock.Right);row.Children.Add(tag);
        row.Children.Add(Pictogram(group?GroupMark:PersonMark,ChatColor,"#E2F2EB",42));
        row.Children.Add(identity);
        return row;
    }

    private StackPanel ChatPermissions(RowData target,Window parent)
    {
        bool owner=OwnerRoute(target);
        string name=Text(target,"name");
        var auth=new Border();
        var folders=new StackPanel();
        bool group=Text(target,"id").EndsWith("@chatroom");
        var rules=Editor(Text(target,"archiveRules"),true,66);
        var rulesCard=Card(Column(Label("按文件名自动分类",14,true),Gap(5),
            HelpText("每行一条，例如「周报=周报,月报」。未匹配项会归入其他。"),Gap(9),rules));
        rules.TextChanged+=delegate { target["archiveRules"]=rules.Text; };
        Action render=null;
        render=delegate {
            auth.Child=owner?Card(Column(Label("主人模式",15,true),Gap(5),
                HelpText("当前会话是已绑定的主人私聊，工具权限跟随引擎设置。"))):Card(CapabilityOptions(target));
            folders.Children.Clear();
            foreach(string field in group?new[]{"libraryFolder","archiveFolder"}:new[]{"libraryFolder"})
            {
                string key=field;
                bool library=key=="libraryFolder";
                string title=library?"授权资料库":"群文件归档";
                string path=Text(target,key);
                var change=Action(path.Length>0?"更改目录":"选择目录",delegate {
                    using(var picker=new Forms.FolderBrowserDialog { Description=title+" · "+name,SelectedPath=path })
                    {
                        if(picker.ShowDialog()!=Forms.DialogResult.OK)return;
                        string picked=picker.SelectedPath;
                        if(String.Equals(Path.GetPathRoot(picked),picked,StringComparison.OrdinalIgnoreCase))
                        { MessageBox.Show(parent,"请选择专用子文件夹。");return; }
                        string prompt=library?"允许「"+name+"」检索并请求发送这个目录下的普通文档和图片？请确认没有私密文件。":
                            "自动归档「"+name+"」中的普通文档？没有 @ 的文件也会归档。";
                        if(MessageBox.Show(parent,prompt+"\n"+picked,title,MessageBoxButton.YesNo,MessageBoxImage.Question,
                            MessageBoxResult.No)!=MessageBoxResult.Yes)return;
                        target[key]=picked;
                        if(library && !owner)SetFeature(target,"library",true);
                        render();
                    }
                });
                var actions=Row(change);
                if(path.Length>0)actions.Children.Add(Action("移除",delegate {
                    target.Remove(key);
                    if(library)SetFeature(target,"library",false);
                    render();
                }));
                var info=ShortLine(path.Length>0?path:library?"仅限你选中的文件夹":"未 @ 的文件也会归档",12,false,MutedInk);
                info.ToolTip=path;
                folders.Children.Add(Card(Ends(Column(Label(title,14,true),Gap(4),info),actions)));
            }
            rulesCard.Visibility=group && Text(target,"archiveFolder").Length>0?Visibility.Visible:Visibility.Collapsed;
        };
        render();
        var block=Column(auth,folders,rulesCard);
        if(group)
        {
            var record=Toggle("保留未 @ 的群消息（30 天）",Preference(target,"recordGroup"));
            var history=Toggle("启动时补录最近 100 条群消息中的来信",Preference(target,"backfillGroup"));
            history.IsEnabled=record.IsChecked==true;
            record.Click+=delegate { target["recordGroup"]=record.IsChecked==true;history.IsEnabled=record.IsChecked==true; };
            history.Click+=delegate { target["backfillGroup"]=history.IsChecked==true; };
            block.Children.Add(Card(Column(Label("群消息记录",14,true),Gap(10),record,Gap(5),history)));
        }
        return block;
    }
}
