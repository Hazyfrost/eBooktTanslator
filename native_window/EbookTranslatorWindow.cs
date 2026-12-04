// 电子书翻译台 · native window host (WinForms + WebView2)
//
// A frameless window that hosts the local workbench. The page itself draws the
// title bar (title + tabs) and the three window buttons; this host only answers
// the bridge messages: drag / minimize / maximize / close, plus edge resizing.
using System;
using System.Diagnostics;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal static class Program
{
    internal static readonly string LogPath =
        Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "host.log");

    internal static void Log(string text)
    {
        try { File.AppendAllText(LogPath, DateTime.Now.ToString("HH:mm:ss.fff ") + text + "\r\n"); }
        catch { }
    }

    [DllImport("user32.dll")]
    private static extern bool SetProcessDPIAware();

    [STAThread]
    private static void Main(string[] args)
    {
        SetProcessDPIAware();
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Program.Log("start args=" + string.Join(" | ", args));
        string url = args.Length > 0 ? args[0] : "http://127.0.0.1:8765/";
        string shot = "";
        foreach (string arg in args)
        {
            if (arg.StartsWith("--screenshot=", StringComparison.OrdinalIgnoreCase))
                shot = arg.Substring("--screenshot=".Length);
        }
        Application.Run(new MainForm(url, shot));
    }
}

internal sealed class MainForm : Form
{
    private const int WM_NCCALCSIZE = 0x0083;
    private const int WM_NCHITTEST = 0x0084;
    private const int WM_NCLBUTTONDOWN = 0x00A1;
    private const int HTCLIENT = 1;
    private const int HTCAPTION = 2;
    private const int HTLEFT = 10;
    private const int HTRIGHT = 11;
    private const int HTTOP = 12;
    private const int HTTOPLEFT = 13;
    private const int HTTOPRIGHT = 14;
    private const int HTBOTTOM = 15;
    private const int HTBOTTOMLEFT = 16;
    private const int HTBOTTOMRIGHT = 17;

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr,
        ref int value, int size);

    [DllImport("user32.dll")]
    private static extern bool ReleaseCapture();

    [DllImport("user32.dll")]
    private static extern IntPtr SendMessage(IntPtr hWnd, int msg, IntPtr wParam, IntPtr lParam);

    private readonly WebView2 _web;
    private readonly string _startUrl;
    private readonly string _screenshot;
    private NotifyIcon _tray;
    private Rectangle _normalBounds;
    private bool _allowClose;
    private bool _closing;
    private bool _exitRequested;
    private bool _startupFadeDone;
    private Timer _retryTimer;
    private int _retryAttempts;

    [DllImport("user32.dll")]
    private static extern bool AnimateWindow(IntPtr hwnd, int time, int flags);

    [DllImport("user32.dll")]
    private static extern bool SystemParametersInfo(uint action, uint param,
        ref int value, uint winIni);

    private const int AW_HIDE = 0x00010000;
    private const int AW_BLEND = 0x00080000;

    public MainForm(string url, string screenshot)
    {
        _startUrl = url;
        _screenshot = screenshot;
        Text = "电子书翻译台";
        try { Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath); } catch { }
        EnsureTray();
        AutoScaleMode = AutoScaleMode.None;
        FormBorderStyle = FormBorderStyle.Sizable;
        StartPosition = FormStartPosition.CenterScreen;
        Size = new Size(1440, 900);
        MinimumSize = new Size(1100, 700);
        BackColor = Color.FromArgb(247, 247, 245);
        Padding = new Padding(1);
        DoubleBuffered = true;
        try { MaximizedBounds = Screen.FromControl(this).WorkingArea; } catch { }

        _web = new WebView2
        {
            Dock = DockStyle.Fill,
            DefaultBackgroundColor = Color.Transparent,
        };
        Controls.Add(_web);
        Load += OnLoaded;
        Shown += (s, e) => BeginInvoke((Action)FadeInWindow);
        HandleCreated += (s, e) => ApplyWindowChrome();
        FormClosed += (s, e) =>
        {
            try { if (_tray != null) _tray.Dispose(); } catch { }
        };
    }

    private void ApplyWindowChrome()
    {
        try
        {
            // Windows 11: rounded corners, a pale cool border and the system
            // backdrop material (Mica on 22621+) so the page background can be
            // slightly translucent without any per-frame work.
            int round = 2;
            DwmSetWindowAttribute(Handle, 33, ref round, sizeof(int));
            int border = 0x00EFE7DC;
            DwmSetWindowAttribute(Handle, 34, ref border, sizeof(int));
            int backdrop = 2; // DWMSBT_MAINWINDOW
            DwmSetWindowAttribute(Handle, 38, ref backdrop, sizeof(int));
        }
        catch { }
    }

    private static bool SystemAnimationsEnabled()
    {
        int value = 1;
        try
        {
            return SystemParametersInfo(0x1042, 0, ref value, 0) && value != 0;
        }
        catch { return true; }
    }

    private void ApplyRoundedRegion()
    {
        try
        {
            if (WindowState != FormWindowState.Normal || Width < 40 || Height < 40)
            {
                Region = null;
                return;
            }
            int radius = 12;
            using (var path = new GraphicsPath())
            {
                int d = radius * 2;
                path.AddArc(0, 0, d, d, 180, 90);
                path.AddArc(Width - d, 0, d, d, 270, 90);
                path.AddArc(Width - d, Height - d, d, d, 0, 90);
                path.AddArc(0, Height - d, d, d, 90, 90);
                path.CloseFigure();
                Region = new Region(path);
            }
        }
        catch { Region = null; }
    }

    private void FadeInWindow()
    {
        if (_startupFadeDone) return;
        _startupFadeDone = true;
        // Make sure the window is really visible before any native show
        // transition; hiding it here would leave a minimized taskbar entry.
        Show();
        Opacity = 1.0;
        if (SystemAnimationsEnabled())
        {
            try { AnimateWindow(Handle, 160, AW_BLEND); }
            catch { }
        }
    }

    private void EnsureTray()
    {
        if (_tray != null) return;
        var menu = new ContextMenuStrip
        {
            ShowImageMargin = false,
            DropShadowEnabled = true,
            BackColor = Color.FromArgb(250, 253, 255),
            ForeColor = Color.FromArgb(49, 75, 94),
            Font = new Font("Microsoft YaHei UI", 9.5f),
            Padding = new Padding(6, 7, 6, 7),
            Renderer = new AppMenuRenderer(),
        };
        var open = new ToolStripMenuItem("打开电子书翻译台")
        {
            Padding = new Padding(10, 6, 26, 6),
        };
        open.Click += (s, e) => RestoreFromTray();
        var quit = new ToolStripMenuItem("退出")
        {
            Padding = new Padding(10, 6, 26, 6),
        };
        quit.Click += (s, e) => QuitApplication();
        menu.Items.Add(open);
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add(quit);
        menu.Opening += (s, e) =>
        {
            try
            {
                menu.PerformLayout();
                using (var path = RoundPath(menu.Width, menu.Height, 10))
                    menu.Region = new Region(path);
            }
            catch { }
        };
        _tray = new NotifyIcon
        {
            Icon = Icon ?? SystemIcons.Application,
            Text = "电子书翻译台",
            Visible = true,
            ContextMenuStrip = menu,
        };
        _tray.DoubleClick += (s, e) => RestoreFromTray();
        _tray.MouseClick += (s, e) =>
        {
            if (e.Button == MouseButtons.Left) RestoreFromTray();
        };
    }

    private static GraphicsPath RoundPath(int width, int height, int radius)
    {
        var path = new GraphicsPath();
        int d = Math.Max(2, radius * 2);
        if (width <= d || height <= d)
        {
            path.AddRectangle(new Rectangle(0, 0, Math.Max(1, width), Math.Max(1, height)));
            return path;
        }
        path.AddArc(0, 0, d, d, 180, 90);
        path.AddArc(width - d, 0, d, d, 270, 90);
        path.AddArc(width - d, height - d, d, d, 0, 90);
        path.AddArc(0, height - d, d, d, 90, 90);
        path.CloseFigure();
        return path;
    }

    private void RestoreFromTray()
    {
        try
        {
            if (WindowState == FormWindowState.Minimized)
                WindowState = FormWindowState.Normal;
            if (!Visible) Show();
            Activate();
            BringToFront();
        }
        catch (Exception exc)
        {
            Program.Log("tray restore failed: " + exc.Message);
        }
    }

    private sealed class AppMenuColorTable : ProfessionalColorTable
    {
        private static readonly Color Bg = Color.FromArgb(250, 253, 255);
        private static readonly Color Hover = Color.FromArgb(235, 246, 252);
        private static readonly Color Border = Color.FromArgb(201, 220, 233);
        public override Color ToolStripDropDownBackground { get { return Bg; } }
        public override Color ImageMarginGradientBegin { get { return Bg; } }
        public override Color ImageMarginGradientMiddle { get { return Bg; } }
        public override Color ImageMarginGradientEnd { get { return Bg; } }
        public override Color MenuBorder { get { return Border; } }
        public override Color MenuItemBorder { get { return Border; } }
        public override Color MenuItemSelected { get { return Hover; } }
        public override Color MenuItemSelectedGradientBegin { get { return Hover; } }
        public override Color MenuItemSelectedGradientEnd { get { return Hover; } }
        public override Color SeparatorDark { get { return Color.FromArgb(225, 236, 243); } }
        public override Color SeparatorLight { get { return Color.White; } }
    }

    private sealed class AppMenuRenderer : ToolStripProfessionalRenderer
    {
        public AppMenuRenderer() : base(new AppMenuColorTable()) { RoundedEdges = false; }
        protected override void OnRenderToolStripBackground(ToolStripRenderEventArgs e)
        {
            using (var brush = new SolidBrush(Color.FromArgb(250, 253, 255)))
                e.Graphics.FillRectangle(brush, e.AffectedBounds);
        }
        protected override void OnRenderToolStripBorder(ToolStripRenderEventArgs e)
        {
            using (var pen = new Pen(Color.FromArgb(201, 220, 233)))
                e.Graphics.DrawRectangle(pen, 0, 0, e.ToolStrip.Width - 1, e.ToolStrip.Height - 1);
        }
    }

    private void MinimizeToTaskbar()
    {
        if (WindowState == FormWindowState.Minimized) return;
        // Let DWM animate the real window to/from its taskbar button.
        WindowState = FormWindowState.Minimized;
    }

    private void QuitApplication()
    {
        try
        {
            var request = (System.Net.HttpWebRequest)System.Net.WebRequest.Create(
                "http://127.0.0.1:8765/api/quit");
            request.Method = "POST";
            request.ContentLength = 0;
            request.Timeout = 1200;
            using (request.GetResponse()) { }
        }
        catch { }
        _exitRequested = true;
        Close();
    }

    private void AnimateClose()
    {
        if (_closing || _allowClose) return;
        _closing = true;
        if (SystemAnimationsEnabled())
        {
            try { AnimateWindow(Handle, 150, AW_BLEND | AW_HIDE); }
            catch { Hide(); }
        }
        else
        {
            Hide();
        }
        if (_exitRequested)
        {
            _allowClose = true;
            Close();
            return;
        }
        // Closing the window only hides it in the notification area.
        Hide();
        Opacity = 1.0;
        _closing = false;
        _normalBounds = Bounds;
    }

    private async void OnLoaded(object sender, EventArgs e)
    {
        try
        {
            ApplyWindowChrome();
            ApplyRoundedRegion();
            Program.Log("loading webview2");
            string dataDir = Environment.GetEnvironmentVariable("ET_WEBVIEW_DATA") ?? "";
            if (string.IsNullOrEmpty(dataDir))
                dataDir = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "data", "webview2");
            try
            {
                Directory.CreateDirectory(dataDir);
            }
            catch (UnauthorizedAccessException)
            {
                dataDir = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "ebook-translator", "webview2");
                Directory.CreateDirectory(dataDir);
            }
            CoreWebView2Environment env =
                await CoreWebView2Environment.CreateAsync(null, dataDir, null);
            await _web.EnsureCoreWebView2Async(env);
            _web.CoreWebView2.Settings.AreDevToolsEnabled = false;
            _web.CoreWebView2.Settings.AreDefaultContextMenusEnabled = false;
            _web.CoreWebView2.Settings.IsStatusBarEnabled = false;
            _web.CoreWebView2.WebMessageReceived += OnWebMessage;
            try
            {
                string origin = new Uri(_startUrl).GetLeftPart(UriPartial.Authority) + "/";
                await _web.CoreWebView2.Profile.SetPermissionStateAsync(
                    CoreWebView2PermissionKind.Notifications, origin,
                    CoreWebView2PermissionState.Allow);
                Program.Log("notification permission allowed for " + origin);
            }
            catch (Exception exc)
            {
                Program.Log("notification permission failed: " + exc.Message);
            }
            _web.CoreWebView2.PermissionRequested += (s, args) =>
            {
                if (args.PermissionKind == CoreWebView2PermissionKind.Notifications)
                {
                    args.State = CoreWebView2PermissionState.Allow;
                    args.Handled = true;
                }
            };
            _web.CoreWebView2.NotificationReceived += (s, args) =>
            {
                try
                {
                    EnsureTray();
                    var notification = args.Notification;
                    _tray.BalloonTipTitle = string.IsNullOrEmpty(notification.Title)
                        ? "电子书翻译台" : notification.Title;
                    _tray.BalloonTipText = notification.Body ?? "";
                    _tray.ShowBalloonTip(8000);
                    args.Handled = true;
                }
                catch (Exception exc)
                {
                    Program.Log("notification display failed: " + exc.Message);
                }
            };
            _web.CoreWebView2.NewWindowRequested += (s, args) =>
            {
                args.Handled = true;
                try { Process.Start(args.Uri); } catch { }
            };
            _web.CoreWebView2.NavigationCompleted += async (s, args) =>
            {
                Program.Log("navigation completed success=" + args.IsSuccess);
                if (!args.IsSuccess)
                {
                    ScheduleNavigationRetry();
                    return;
                }
                _retryAttempts = 0;
                if (_retryTimer != null) _retryTimer.Stop();
                PostState();
                if (!string.IsNullOrEmpty(_screenshot) && args.IsSuccess)
                {
                    await System.Threading.Tasks.Task.Delay(1200);
                    try
                    {
                        using (var stream = new MemoryStream())
                        {
                            await _web.CoreWebView2.CapturePreviewAsync(
                                CoreWebView2CapturePreviewImageFormat.Png, stream);
                            File.WriteAllBytes(_screenshot, stream.ToArray());
                            Program.Log("screenshot " + _screenshot);
                        }
                    }
                    catch { }
                    Close();
                }
            };
            NavigateApp();
        }
        catch (Exception exc)
        {
            Program.Log("ERROR " + exc);
            MessageBox.Show(
                "无法启动 WebView2 窗口。请确认已安装 Microsoft Edge WebView2 Runtime。\n\n" + exc.Message,
                "电子书翻译台", MessageBoxButtons.OK, MessageBoxIcon.Error);
            Close();
        }
    }

    private void NavigateApp()
    {
        try
        {
            if (_web == null || _web.CoreWebView2 == null || _closing) return;
            string target = _startUrl;
            target += (target.IndexOf('?') >= 0 ? "&" : "?") + "t=" + DateTime.UtcNow.Ticks;
            Program.Log("navigate " + target);
            _web.CoreWebView2.Navigate(target);
        }
        catch (Exception exc)
        {
            Program.Log("navigate failed: " + exc.Message);
            ScheduleNavigationRetry();
        }
    }

    private void ScheduleNavigationRetry()
    {
        if (_closing) return;
        _retryAttempts++;
        if (_retryTimer == null)
        {
            _retryTimer = new Timer();
            _retryTimer.Interval = 700;
            _retryTimer.Tick += (s, e) =>
            {
                _retryTimer.Stop();
                NavigateApp();
            };
        }
        // Retry quickly at first, then back off to 5 seconds. The local server
        // may still be starting when the native window is opened, and WebView2
        // otherwise leaves the user on its chrome-error page until manual reload.
        int delay = Math.Min(5000, 450 + _retryAttempts * 250);
        _retryTimer.Interval = delay;
        _retryTimer.Start();
        Program.Log("navigation retry #" + _retryAttempts + " in " + delay + "ms");
    }

    private void OnWebMessage(object sender, CoreWebView2WebMessageReceivedEventArgs e)
    {
        string json = e.WebMessageAsJson ?? "";
        try
        {
            if (json.IndexOf("\"drag\"", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                ReleaseCapture();
                SendMessage(Handle, WM_NCLBUTTONDOWN, (IntPtr)HTCAPTION, IntPtr.Zero);
            }
            else if (json.IndexOf("\"minimize\"", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                MinimizeToTaskbar();
            }
            else if (json.IndexOf("\"maximize\"", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                WindowState = WindowState == FormWindowState.Maximized
                    ? FormWindowState.Normal : FormWindowState.Maximized;
                PostState();
            }
            else if (json.IndexOf("\"close\"", StringComparison.OrdinalIgnoreCase) >= 0)
            {
                Close();
            }
        }
        catch { }
    }

    private void PostState()
    {
        try
        {
            if (_web.CoreWebView2 != null)
            {
                _web.CoreWebView2.PostWebMessageAsJson(
                    "{\"type\":\"state\",\"maximized\":" +
                    (WindowState == FormWindowState.Maximized ? "true" : "false") + "}");
            }
        }
        catch { }
    }

    protected override void OnFormClosing(FormClosingEventArgs e)
    {
        if (_retryTimer != null) _retryTimer.Stop();
        Program.Log("FormClosing reason=" + e.CloseReason + " allow=" + _allowClose + " closing=" + _closing);
        if (!_allowClose)
        {
            if (e.CloseReason == CloseReason.WindowsShutDown ||
                e.CloseReason == CloseReason.TaskManagerClosing)
            {
                _allowClose = true;
                base.OnFormClosing(e);
                return;
            }
            e.Cancel = true;
            AnimateClose();
            return;
        }
        base.OnFormClosing(e);
    }

    protected override void OnResize(EventArgs e)
    {
        base.OnResize(e);
        try { MaximizedBounds = Screen.FromControl(this).WorkingArea; } catch { }
        ApplyRoundedRegion();
        PostState();
    }

    protected override void WndProc(ref Message m)
    {
        if (m.Msg == WM_NCCALCSIZE && m.WParam != IntPtr.Zero)
        {
            // Keep the native caption/thick-frame styles (needed for DWM
            // minimize/restore animations and taskbar activation), but remove
            // the entire non-client area so the custom title bar still fills it.
            m.Result = IntPtr.Zero;
            return;
        }
        if (m.Msg == WM_NCHITTEST && WindowState == FormWindowState.Normal)
        {
            base.WndProc(ref m);
            if ((int)m.Result == HTCLIENT)
            {
                int x = m.LParam.ToInt32() & 0xffff;
                int y = (m.LParam.ToInt32() >> 16) & 0xffff;
                Point p = PointToClient(new Point(x, y));
                int edge = 6;
                bool left = p.X <= edge, right = p.X >= ClientSize.Width - edge;
                bool top = p.Y <= edge, bottom = p.Y >= ClientSize.Height - edge;
                int hit = 0;
                if (left && top) hit = HTTOPLEFT;
                else if (right && top) hit = HTTOPRIGHT;
                else if (left && bottom) hit = HTBOTTOMLEFT;
                else if (right && bottom) hit = HTBOTTOMRIGHT;
                else if (left) hit = HTLEFT;
                else if (right) hit = HTRIGHT;
                else if (top) hit = HTTOP;
                else if (bottom) hit = HTBOTTOM;
                if (hit != 0) m.Result = (IntPtr)hit;
            }
            return;
        }
        base.WndProc(ref m);
    }
}
