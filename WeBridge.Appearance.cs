using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;
using System.Windows.Interop;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Shapes;

internal sealed partial class WorkspaceWindow
{
    private const string ThemeSetting = "appearanceTheme";
    private const string MoonIcon = "M15,12 A7,7 0 0 1 6,3 A7.2,7.2 0 1 0 15,12 Z";
    private const string SunIcon = "M9,1 V3 M9,15 V17 M1,9 H3 M15,9 H17 M3,3 L4.5,4.5 M13.5,13.5 L15,15 M15,3 L13.5,4.5 M4.5,13.5 L3,15 M9,5.5 A3.5,3.5 0 1 0 9,12.5 A3.5,3.5 0 1 0 9,5.5";
    private static readonly Dictionary<string, string> DarkColors = new Dictionary<string, string>
    {
        { "#192A2D", "#EDF1F2" }, { "#52686B", "#B6C3C6" }, { "#617A75", "#9EAFB3" },
        { "#FFFFFF", "#23292F" }, { "#F2F7F5", "#191E23" }, { "#F9FCFA", "#20262C" },
        { "#FBFEFC", "#293239" }, { "#FBFDFC", "#1B2126" }, { "#DCE8E5", "#3A464E" },
        { "#E0EBE7", "#343E46" }, { "#E2F2EB", "#263E3A" }, { "#235F55", "#AFF1DC" },
        { "#0F665C", "#81DCC9" }, { "#237568", "#70CDBA" }, { "#3C8E81", "#7ED5C3" },
        { "#39766D", "#A0D0C6" }, { "#E4F2EC", "#2B433E" }, { "#F2F5F7", "#29343D" },
        { "#123330", "#172328" }, { "#24554F", "#2A4543" }, { "#214640", "#22373A" },
        { "#426865", "#466166" }, { "#355B55", "#354D51" },
        { "#126D4D", "#83DAB1" }, { "#BA343B", "#FF858A" }, { "#9C4542", "#FFA3A0" },
        { "#A9BCB7", "#586970" }, { "#617080", "#A7B9CB" }, { "#0A8273","#6AE5CB" },
        { "#E8EFEE", "#151F29" }, { "#A56712", "#F7CA7C" }, { "#FFF1D7","#493823" },
        { "#5067B3","#ABBFFB" }, { "#EAF0FF","#293953" }, { "#94A0B1", "#889AA9" },
        { "#F3F6F7","#131E28" }, { "#ECF3F7","#182431" },
        { "#D7F3E8","#1F4138" }, { "#285A55","#24544E" }
    };
    private static readonly Dictionary<string, string> ThemeResources = new Dictionary<string, string>
    {
        { "Ink", "#192A2D" }, { "Secondary", "#52686B" }, { "Line", "#DCE8E5" }, { "Page", "#F2F7F5" },
        { "Focus", "#237568" }, { "Surface", "#FFFFFF" }, { "InputSurface", "#FBFDFC" },
        { "FocusBorder", "#3C8E81" }, { "InputGlyph", "#39766D" }, { "SelectionSurface", "#E2F2EB" },
        { "ScrollThumb", "#A9BCB7" }
    };
    private readonly Dictionary<string, SolidColorBrush> appearanceBrushes = new Dictionary<string, SolidColorBrush>();
    private bool darkTheme;
    private Button themeButton;
    private Path themeIcon;
    private bool testingAppearance;
    private bool Motion
    {
        get { return !testingAppearance && SystemParameters.ClientAreaAnimation && !SystemParameters.HighContrast
            && !Object.Equals(Value(settings, "reduceMotion"), true); }
    }
    private bool Glass
    {
        get { return !SystemParameters.HighContrast && !Object.Equals(Value(settings, "solidPanels"), true); }
    }
    private readonly LinearGradientBrush canvasTint = new LinearGradientBrush { StartPoint = new Point(0,0), EndPoint = new Point(1,1) };
    private readonly SolidColorBrush panelTint = new SolidColorBrush();
    private readonly SolidColorBrush panelLine = new SolidColorBrush();
    private readonly SolidColorBrush chromeTint = new SolidColorBrush();
    private bool acrylic;

    private void RefreshGlass()
    {
        var alpha = (byte)(Glass && acrylic ? 174 : 255);
        canvasTint.GradientStops.Clear();
        canvasTint.GradientStops.Add(new GradientStop(darkTheme ? Color.FromArgb(alpha, 20, 39, 45) : Color.FromArgb(alpha, 232, 246, 243), 0));
        canvasTint.GradientStops.Add(new GradientStop(darkTheme ? Color.FromArgb(alpha, 16, 24, 34) : Color.FromArgb(alpha, 245, 247, 250), .52));
        canvasTint.GradientStops.Add(new GradientStop(darkTheme ? Color.FromArgb(alpha, 22, 30, 46) : Color.FromArgb(alpha, 236, 241, 250), 1));
        panelTint.Color = ThemeColor("#FFFFFF");
        panelTint.Opacity = Glass ? (darkTheme ? .88 : .94) : 1;
        chromeTint.Color = ThemeColor("#F9FCFA");
        chromeTint.Opacity = Glass ? .72 : 1;
        panelLine.Color = darkTheme ? Color.FromArgb(29, 182, 231, 230) : Color.FromArgb(135, 205, 220, 223);
    }

    private void EnterPage(UIElement body)
    {
        if (!Motion || !IsLoaded) return;
        var shift = new TranslateTransform();
        body.RenderTransform = shift;
        var ease = new CubicEase { EasingMode = EasingMode.EaseOut };
        shift.BeginAnimation(TranslateTransform.YProperty, new DoubleAnimation(9, 0, TimeSpan.FromMilliseconds(210))
            { EasingFunction = ease, FillBehavior = FillBehavior.Stop });
        body.BeginAnimation(OpacityProperty, new DoubleAnimation(.24, 1, TimeSpan.FromMilliseconds(170))
            { FillBehavior = FillBehavior.Stop });
    }

    private void ButtonFeedback(Button button)
    {
        var transform = new TranslateTransform();
        button.RenderTransform = transform;
        Action<double> move = delegate(double y)
        {
            if (Motion) transform.BeginAnimation(TranslateTransform.YProperty, new DoubleAnimation(y, TimeSpan.FromMilliseconds(115))
                { EasingFunction = new QuadraticEase { EasingMode = EasingMode.EaseOut } });
            else transform.BeginAnimation(TranslateTransform.YProperty, null);
        };
        button.MouseEnter += delegate { move(-1); };
        button.MouseLeave += delegate { move(0); };
        button.PreviewMouseLeftButtonDown += delegate { move(1); };
        button.PreviewMouseLeftButtonUp += delegate { move(0); };
    }

    // A vector illustration kept separate from the foreground so labels stay crisp.
    private UIElement Aurora()
    {
        var scene = new Canvas { Width = 900, Height = 132, ClipToBounds = true, IsHitTestVisible = false };
        var glow = new RadialGradientBrush(Color.FromArgb(145, 118, 240, 217), Color.FromArgb(0, 18, 159, 171));
        var light = new Ellipse { Width = 520, Height = 230, Fill = glow };
        Canvas.SetLeft(light, 375); Canvas.SetTop(light, -88); scene.Children.Add(light);
        for (int i = 0; i < 26; i++)
        {
            double k = (double)i / 25;
            var curve = new PathFigure { StartPoint = new Point(108, 150 + 36 * k) };
            curve.Segments.Add(new BezierSegment(new Point(318, 145 - 178 * k), new Point(429, 198 - 60 * k),
                                                new Point(600, 54 + 55 * k), true));
            curve.Segments.Add(new BezierSegment(new Point(711, -45 + 158 * k), new Point(781, 96 + 72 * k),
                                                new Point(934, 18 + 37 * k), true));
            scene.Children.Add(new Path { Data = new PathGeometry(new[] { curve }), StrokeThickness = .85,
                Stroke = new SolidColorBrush(Color.FromArgb((byte)(36 + 72 * k), 168, 255, 236)) });
        }
        foreach (var pt in new[] { new Point(560, 44), new Point(627, 69), new Point(719, 24), new Point(516, 85) })
        {
            var star = new Path { Fill = Brushes.White, Opacity = .86, Data = Geometry.Parse("M0,-5 Q0,0 5,0 Q0,0 0,5 Q0,0 -5,0 Q0,0 0,-5Z") };
            Canvas.SetLeft(star, pt.X); Canvas.SetTop(star, pt.Y); scene.Children.Add(star);
        }
        return new Viewbox { Stretch = Stretch.Fill, Child = scene, IsHitTestVisible = false };
    }

    private Color ThemeColor(string lightColor)
    {
        string darkColor;
        return (Color)ColorConverter.ConvertFromString(
            darkTheme && DarkColors.TryGetValue(lightColor, out darkColor) ? darkColor : lightColor);
    }

    private SolidColorBrush Brush(string color)
    {
        SolidColorBrush brush;
        if (!appearanceBrushes.TryGetValue(color, out brush))
        {
            brush = new SolidColorBrush(ThemeColor(color));
            appearanceBrushes[color] = brush;
        }
        return brush;
    }

    private void ApplyAppearance(bool dark)
    {
        darkTheme = dark;
        RefreshGlass();
        foreach (var item in appearanceBrushes) item.Value.Color = ThemeColor(item.Key);
        foreach (var item in ThemeResources) Resources[item.Key] = new SolidColorBrush(ThemeColor(item.Value));
        Resources["Accent"] = new SolidColorBrush((Color)ColorConverter.ConvertFromString(dark ? "#157A6E" : "#087C6F"));
        if (themeButton != null) UpdateThemeButton();
        ApplyTitleBarTheme();
    }

    private Button ThemeButton()
    {
        themeIcon = HeaderIcon(MoonIcon);
        themeButton = HeaderIconButton("切换深色模式", themeIcon, delegate
        {
            ApplyAppearance(!darkTheme);
            EnterPage(viewport);
            settings[ThemeSetting] = darkTheme ? "dark" : "light";
            Save();
        });
        UpdateThemeButton();
        return themeButton;
    }

    private void UpdateThemeButton()
    {
        themeIcon.Data = Geometry.Parse(darkTheme ? SunIcon : MoonIcon);
        string instruction = darkTheme ? "切换浅色模式" : "切换深色模式";
        themeButton.ToolTip = instruction;
        AutomationProperties.SetName(themeButton, instruction);
    }

    private Path HeaderIcon(string geometry)
    {
        return new Path { Data = Geometry.Parse(geometry), Width = 17, Height = 17, Stretch = Stretch.Uniform,
                          Stroke = Brush("#192A2D"), StrokeThickness = 1.6, StrokeStartLineCap = PenLineCap.Round,
                          StrokeEndLineCap = PenLineCap.Round, StrokeLineJoin = PenLineJoin.Round };
    }

    private Button HeaderIconButton(string label, UIElement icon, Action callback)
    {
        var button = Action("", callback);
        button.Content = icon;
        button.Width = 34;
        button.Height = 34;
        button.Padding = new Thickness(0);
        button.Margin = new Thickness(8, 0, 0, 0);
        button.ToolTip = label;
        AutomationProperties.SetName(button, label);
        return button;
    }

    protected override void OnSourceInitialized(EventArgs args)
    {
        base.OnSourceInitialized(args);
        ApplyTitleBarTheme();
        ApplyBackdrop();
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct FrameMargins { public int Left, Right, Top, Bottom; }

    [DllImport("dwmapi.dll")]
    private static extern int DwmExtendFrameIntoClientArea(IntPtr handle, ref FrameMargins margins);

    private void ApplyBackdrop()
    {
        IntPtr handle = new WindowInteropHelper(this).Handle;
        if (handle == IntPtr.Zero) return;
        var source = HwndSource.FromHwnd(handle);
        if (source == null || source.CompositionTarget == null) return;
        int kind = Glass && RenderCapability.Tier >= 0x10000 ? 3 : 1;
        int result = DwmSetWindowAttribute(handle, 38, ref kind, sizeof(int));
        var margins = new FrameMargins { Left = result == 0 && kind == 3 ? -1 : 0 };
        acrylic = DwmExtendFrameIntoClientArea(handle, ref margins) == 0 && margins.Left == -1;
        source.CompositionTarget.BackgroundColor = acrylic ? Colors.Transparent : ThemeColor("#F2F7F5");
        Background = acrylic ? Brushes.Transparent : Brush("#F2F7F5");
        RefreshGlass();
    }

    private void ApplyTitleBarTheme()
    {
        IntPtr handle = new WindowInteropHelper(this).Handle;
        if (handle == IntPtr.Zero) return;
        const int useImmersiveDarkMode = 20;
        int enabled = darkTheme ? 1 : 0;
        DwmSetWindowAttribute(handle, useImmersiveDarkMode, ref enabled, sizeof(int));
    }

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr window, int attribute, ref int value, int size);

    private void VerifyAppearance()
    {
        var surface = Brush("#FFFFFF");
        var original = surface.Color;
        ApplyAppearance(true);
        if (themeButton == null || surface.Color == original ||
            ((SolidColorBrush)FindResource("Surface")).Color != surface.Color ||
            AutomationProperties.GetName(themeButton) != "切换浅色模式")
            throw new InvalidOperationException("深色主题或切换按钮有误。");
        ApplyAppearance(false);
        if (surface.Color != original || AutomationProperties.GetName(themeButton) != "切换深色模式")
            throw new InvalidOperationException("浅色主题未恢复。");
        if (Environment.GetEnvironmentVariable("WEBRIGE_UI_RENDER_DARK") == "1") ApplyAppearance(true);
    }
}
