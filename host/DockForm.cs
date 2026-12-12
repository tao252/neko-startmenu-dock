using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Windows.Forms;

namespace NekoDockHost
{
    /// <summary>
    /// 无边框停靠宿主窗口（施工单 §5）：
    ///
    /// - FormBorderStyle=None / ShowInTaskbar=false / TopMost=true / WS_EX_NOACTIVATE；
    /// - 重写 ShowWithoutActivation，`show` 命令只做 SWP_SHOWWINDOW，**绝不抢焦点**
    ///   （一抢焦点，Windows 立刻把开始菜单关掉，这是最容易踩的一条）；
    /// - `hide` 走 SW_HIDE 而不是 Close()——重建 WebView2 太慢；
    /// - 位置尺寸全部按物理像素传，DPI 由 Program 声明 PerMonitorV2；
    /// - 左边是 Switcher 图标条，右边是 WebView2 宿主。
    /// </summary>
    public sealed class DockForm : Form
    {
        const int WS_EX_NOACTIVATE = 0x08000000;
        const int WS_EX_TOOLWINDOW = 0x00000080;
        const int SWP_NOSIZE = 0x0001;
        const int SWP_NOMOVE = 0x0002;
        const int SWP_NOZORDER = 0x0004;
        const int SWP_NOACTIVATE = 0x0010;
        const int SWP_SHOWWINDOW = 0x0040;
        const int SWP_FRAMECHANGED = 0x0020;
        const int WS_CAPTION = 0x00C00000;
        const int WS_THICKFRAME = 0x00040000;
        const int WS_MINIMIZEBOX = 0x00020000;
        const int WS_MAXIMIZEBOX = 0x00010000;
        const int WS_SYSMENU = 0x00080000;
        const int GWL_STYLE = -16;
        const int GWL_EXSTYLE = -20;
        const int WM_SETTINGCHANGE = 0x001A;
        const int WM_ACTIVATE = 0x0006;
        const int WA_INACTIVE = 0;

        [DllImport("user32.dll")]
        static extern bool SetWindowPos(IntPtr hwnd, IntPtr after, int x, int y, int cx, int cy, uint flags);

        [DllImport("user32.dll", EntryPoint = "GetWindowLongW")]
        static extern int GetWindowLong(IntPtr hwnd, int index);

        [DllImport("user32.dll", EntryPoint = "SetWindowLongW")]
        static extern int SetWindowLong(IntPtr hwnd, int index, int value);

        [DllImport("dwmapi.dll")]
        static extern int DwmSetWindowAttribute(IntPtr hwnd, int attr, ref int value, int size);

        [DllImport("user32.dll")]
        static extern bool InvalidateRect(IntPtr hwnd, IntPtr rect, bool erase);

        [DllImport("user32.dll")]
        static extern bool ShowWindow(IntPtr hwnd, int cmd);

        [DllImport("user32.dll")]
        static extern bool SetForegroundWindow(IntPtr hwnd);

        [DllImport("user32.dll")]
        static extern IntPtr GetAncestor(IntPtr hwnd, uint flags);

        const uint GA_ROOT = 2;

        [StructLayout(LayoutKind.Sequential)]
        public struct POINT { public int X; public int Y; }

        [DllImport("user32.dll")]
        static extern bool GetCursorPos(out POINT p);

        [DllImport("user32.dll")]
        static extern IntPtr WindowFromPoint(POINT p);

        [DllImport("user32.dll")]
        static extern short GetAsyncKeyState(int vk);

        [DllImport("user32.dll")]
        static extern IntPtr GetForegroundWindow();

        [DllImport("user32.dll")]
        static extern uint GetWindowThreadProcessId(IntPtr hwnd, IntPtr pid);

        [DllImport("kernel32.dll")]
        static extern uint GetCurrentThreadId();

        [DllImport("user32.dll")]
        static extern bool AttachThreadInput(uint attachTo, uint attachFrom, bool attach);

        [DllImport("user32.dll")]
        static extern IntPtr SetFocus(IntPtr hwnd);

        [DllImport("user32.dll")]
        static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);

        const byte VK_ESCAPE = 0x1B;
        const uint KEYEVENTF_KEYUP = 0x0002;

        const int VK_LBUTTON = 0x01;

        // ▍进入聊天用的系统热键：Ctrl+Alt+空格
        // 为什么非得有一个热键：开始菜单打开时，键盘焦点归开始菜单的搜索框，我们在那个瞬间
        // 是"不抢焦点"状态，敲的字全进 Cortana。热键是系统级派发的，不受焦点归属影响，
        // 所以它是"打开菜单 → 直接开始打字"唯一稳定的入口（不是钩子，也不吞别的输入）。
        const int HOTKEY_ID = 0xC0DE;
        const uint MOD_ALT = 0x0001;
        const uint MOD_CONTROL = 0x0002;
        const uint MOD_NOREPEAT = 0x4000;
        const int VK_SPACE = 0x20;

        [DllImport("user32.dll")]
        static extern bool RegisterHotKey(IntPtr hwnd, int id, uint mods, uint vk);

        [DllImport("user32.dll")]
        static extern bool UnregisterHotKey(IntPtr hwnd, int id);

        bool _hotkeyOn;

        const int SW_HIDE = 0;
        const int SW_SHOWNOACTIVATE = 4;

        [DllImport("advapi32.dll", CharSet = CharSet.Unicode)]
        static extern int RegGetValue(IntPtr key, string subKey, string value, int flags,
                                      IntPtr type, IntPtr data, ref int size);

        readonly double _scale;
        readonly Settings _settings;
        readonly Action<string> _log;

        readonly Panel _bar;
        readonly Switcher _switcher;
        readonly BrowserHost _browser;

        readonly List<ProviderInfo> _providers = new List<ProviderInfo>();
        ProviderInfo _current;
        bool _dark;
        bool _ready;
        bool _quitting;
        // WS_EX_NOACTIVATE 的开关：只在"面板刚弹出"这一刻需要它（不抢开始菜单的焦点）。
        // 用户一旦点进面板，必须放开——否则窗口永远拿不到键盘焦点，聊天框一个字都打不进去。
        bool _allowActivate;
        // 钉住状态：用户点了面板（准备打字聊天）之后，开始菜单会随之收起，
        // 但面板必须留在原地继续可用，所以这段时间要忽略 Python 发来的 hide。
        bool _pinned;
        /// <summary>点面板是否要抢焦点进聊天模式。默认关闭：抢焦点会把开始菜单一起顶掉。</summary>
        const bool ClickActivate = false;
        System.Windows.Forms.Timer _clickWatch;

        public DockForm(double scale, Settings settings, string profileRoot, string iconCacheDir, Action<string> log)
        {
            _scale = scale <= 0 ? 1.0 : scale;
            _settings = settings;
            _log = log;

            FormBorderStyle = FormBorderStyle.None;
            ShowInTaskbar = false;
            TopMost = true;
            MinimizeBox = false;
            MaximizeBox = false;
            ControlBox = false;
            AutoScaleMode = AutoScaleMode.None;
            StartPosition = FormStartPosition.Manual;
            Text = "NekoDockHost";
            Size = new Size(settings.Width, settings.Height);
            SetStyle(ControlStyles.OptimizedDoubleBuffer, true);

            _dark = ReadSystemDark();
            ApplyFormColors();

            _bar = new Panel();
            _bar.Dock = DockStyle.Left;
            _bar.Width = (int)Math.Round(Switcher.BarWidth * _scale);
            _bar.BackColor = BackColor;
            SetStyle(ControlStyles.OptimizedDoubleBuffer, true);
            Controls.Add(_bar);

            _browser = new BrowserHost(this, profileRoot, iconCacheDir, log);
            Controls.Add(_browser);

            var tip = new ToolTip();
            _switcher = new Switcher(_bar, iconCacheDir, _scale, _dark, PickProvider, log, tip);
            _bar.Paint += delegate(object sender, PaintEventArgs e)
            {
                _switcher.Paint(e.Graphics, _bar.ClientRectangle);
            };

            // 点击检测看门狗：WebView2 的鼠标消息到不了我们的消息过滤器（实测 WM_MOUSEACTIVATE
            // 和 WM_LBUTTONDOWN 都拦不到），所以改成轮询"左键按下瞬间 + 光标是否在本窗口上"。
            // 40ms 一次，只读两个 user32 状态，开销可以忽略；这不是全局钩子，也不吞任何输入。
            _clickWatch = new System.Windows.Forms.Timer();
            _clickWatch.Interval = 40;
            _clickWatch.Tick += delegate { WatchClick(); KeepClientHidden(); };
            _clickWatch.Start();
        }

        int _hideSweep;
        bool _sweepBusy;

        /// <summary>
        /// 官方客户端在会话加载完后还会新开窗口（例如 "… Terminal" 那个浮窗），
        /// 只在显示那一刻藏一次会漏掉它。这里借 40ms 的点击看门狗做一次廉价节流：
        /// 每 2 秒扫一遍，把新冒出来的官方窗口继续按住，收起时统一还原。
        /// </summary>
        void KeepClientHidden()
        {
            if (_sweepBusy) return;
            if (++_hideSweep % 5 != 0) return;   // 200ms 一趟：官方窗口冒头后最多 0.2 秒就被按住
            _sweepBusy = true;
            try
            {
                ClientWindows.HideAll(ClientWindows.DefaultProcessName, Handle, _log);
            }
            catch (Exception)
            {
            }
            finally
            {
                _sweepBusy = false;
            }
        }

        public string SelectedProviderId { get { return _switcher.SelectedId; } }

        public static string WebViewRuntimeVersion()
        {
            // 注意：这里**不**调 CreateAsync / GetAvailableBrowserVersionString。
            // 实测本机这份 WebView2 封装在"仓库中文路径 + WinForms 进程"里调这两样，
            // 会让启动/退出各卡十秒以上；版本号由 BrowserHost 初始化成功后自己上报。
            return "";
        }

        /// <summary>宿主自己记一笔：WebView2 真正起来以后才有版本号。</summary>
        public static void NoteWebViewVersion(string version)
        {
            WebViewVersion = version ?? "";
        }

        public static string WebViewVersion = "";

        public void NotifyReady()
        {
            _ready = true;
            ApplyChromeStyle();
            // 聊天模式的全局入口：注册一次就一直留着（组合键冷门，不打扰正常使用）
            if (!_hotkeyOn)
            {
                try
                {
                    _hotkeyOn = RegisterHotKey(Handle, HOTKEY_ID, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, VK_SPACE);
                    _log("聊天热键 Ctrl+Alt+空格 注册: " + _hotkeyOn);
                }
                catch (Exception ex) { _log("热键注册失败: " + ex.Message); }
            }
        }

        public void LoadProviders(List<ProviderInfo> providers)
        {
            _providers.Clear();
            _providers.AddRange(providers);
            _switcher.SetProviders(_providers);
            _switcher.Select(_settings.Provider);
        }

        public ProviderInfo FindProvider(string id)
        {
            foreach (ProviderInfo p in _providers)
            {
                if (string.Equals(p.Id, id, StringComparison.OrdinalIgnoreCase)) return p;
            }
            return null;
        }

        /// <summary>Python 的 select_provider：{port} 已经替换好。</summary>
        public void SelectById(string id, int port)
        {
            ProviderInfo found = FindProvider(id);
            if (found == null)
            {
                _log("select_provider：没有 " + id);
                return;
            }
            ProviderInfo clone = found.Clone();
            clone.UrlTemplate = found.ResolveUrl(port);
            ActivateProvider(clone);
        }

        public void ActivateProvider(ProviderInfo info)
        {
            if (info == null) return;
            _current = info;
            if (_settings.Provider != info.Id)
            {
                _settings.Provider = info.Id;
                _settings.Save();
            }
            _switcher.Select(info.Id);
            try
            {
                _browser.ShowProvider(info, _dark, _settings.Zoom > 0 ? _settings.Zoom : info.Zoom);
                Program.OnNavDone(info.Id, "");
            }
            catch (Exception ex)
            {
                _log("加载 provider 失败 " + info.Id + ": " + ex.Message);
                Program.OnCrashed(ex.Message);
            }
        }

        public void PickProvider(int index)
        {
            if (index < 0 || index >= _providers.Count) return;
            ActivateProvider(_providers[index].Clone());
        }

        public void ShowNoActivate()
        {
            if (!_ready || _quitting) return;
            // 钉住期间（用户正在打字），Python 每个 tick 都会因为"开始菜单已收起"发一次 show，
            // 这里必须早退，否则会把 _allowActivate 重置成 false，正在打字的窗口当场失去焦点。
            if (_pinned && Visible) return;
            ApplyFormColors();
            // 每次重新弹出都回到"不抢焦点"状态，等用户点了再放开
            _allowActivate = false;
            // 用真正的 Show()（ShowWithoutActivation 已重写返回 true，不会抢焦点）：
            // 光靠 SetWindowPos(SWP_SHOWWINDOW) 是骗过 WinForms 的，控件树仍认为窗口隐藏，
            // WebView2 初始化会抛 0x8000FFFF。
            _allowVisible = true;
            if (!Visible) Show();
            // 必须显式带上"上一次 move 给的 x/y/w/h"，否则 WinForms 会按 Location/Size
            // 把窗口重置回初始位置（实测：move 到位后再 show，窗口会跳回 (0,0)）。
            SetWindowPos(Handle, new IntPtr(-1), Location.X, Location.Y, Width, Height,
                SWP_NOACTIVATE | SWP_SHOWWINDOW);
            ApplyChromeStyle();
            InvalidateRect(Handle, IntPtr.Zero, true);
            // 窗口真的显示出来之后，才允许建 WebView2（隐藏状态下会 0x8000FFFF）
            try { _browser.OnFormShown(); } catch (Exception ex) { _log("补建 WebView2 失败: " + ex.Message); }
            // 坞窗口刚被抬成 TOPMOST，会把独立的浏览器窗口压下去（表现：面板一片白），这里抢回来
            try { _browser.RaiseViews(); } catch (Exception) { }
            // 正式面板出来了，让官方客户端（含桌宠）临时让位，避免"屏幕上一只猫、面板里一只猫"
            try { ClientWindows.HideAll(ClientWindows.DefaultProcessName, Handle, _log); } catch (Exception) { }
        }

        /// <summary>点击进入聊天：轮询实现。见构造函数里的说明。</summary>
        void WatchClick()
        {
            // 2026-12-12 晚：键盘焦点全系统唯一，只要不激活自己，用户敲的字就会进
            // 开始菜单的搜索框（"打字跳到 Windows 搜索"）。但整块面板一激活，开始菜单
            // 就会因为失焦收起，用户又嫌"点一下菜就没了"。
            // 折中：只有点在底部输入条那一条（高 140px）才激活并钉住面板，
            // 点猫、点卡片这些"看看"的操作完全不碰焦点，菜单不动。
            try
            {
                if (Visible && !_quitting && !_pinned)
                {
                    bool down = (GetAsyncKeyState(VK_LBUTTON) & 0x8000) != 0;
                    if (down && !_wasMouseDown)
                    {
                        POINT p;
                        if (GetCursorPos(out p))
                        {
                            Point client = PointToClient(new Point(p.X, p.Y));
                            bool nearInput = client.Y >= ClientSize.Height - 140
                                             && client.X >= 0 && client.X <= ClientSize.Width;
                            if (nearInput && OwnsWindow(WindowFromPoint(p))) OnPanelClicked();
                        }
                    }
                    _wasMouseDown = down;
                }
            }
            catch (Exception) { }
        }

        bool _wasMouseDown;

        /// <summary>
        /// 用户点到了坞窗口（或它内部的 WebView2 子窗口）。
        ///
        /// 这里的取舍是硬性的：键盘焦点全系统唯一，只要开始菜单的搜索框还占着焦点，
        /// 用户敲的每个字都会进 Cortana 搜索。所以一旦用户点面板，我们就必须
        /// ① 放开 WS_EX_NOACTIVATE ② 主动把自己设成前台窗口
        /// ③ 把面板钉住（开始菜单会因为失焦而收起，但面板要留下来继续用）。
        /// </summary>
        public void OnPanelClicked()
        {
            if (_quitting || !Visible) return;
            if (_pinned) return;
            _pinned = true;
            _allowActivate = true;
            ApplyChromeStyle();                       // 真正去掉 WS_EX_NOACTIVATE

            // 关键：前台锁。开始菜单（SearchApp）正握着前台，直接 SetForegroundWindow 会被系统
            // 静默拒绝（实测调用后前台还是 SearchApp）。先把本线程输入队列临时附加到它的前台线程上，
            // 拿一次"我是当前输入线程"的身份，抢完立刻解开，这也是各种窗口管理器的通用做法。
            // 但仍然抢不过——开始菜单打开期间 shell 会压制前台切换。所以先发一个 Esc 把开始菜单关掉，
            // 关掉之后再抢（用户按下热键就是要聊天，菜单留着也没用了）。
            bool needEsc = false;
            try
            {
                IntPtr fg = GetForegroundWindow();
                if (fg != IntPtr.Zero && fg != Handle)
                {
                    uint tid = GetWindowThreadProcessId(fg, IntPtr.Zero);
                    needEsc = (tid != GetCurrentThreadId());
                }
            }
            catch (Exception) { }

            if (needEsc)
            {
                try
                {
                    keybd_event(VK_ESCAPE, 0, 0, UIntPtr.Zero);
                    keybd_event(VK_ESCAPE, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
                }
                catch (Exception) { }
                // 菜单收起有自己的动画和消息节奏，给它 ~180ms 再抢，抢早了照样被拒
                var once = new System.Windows.Forms.Timer();
                once.Interval = 180;
                once.Tick += delegate
                {
                    once.Stop();
                    once.Dispose();
                    StealForeground();
                };
                once.Start();
            }
            else
            {
                StealForeground();
            }

            // 顺手把自己抬到最前，别再被别的置顶窗口压住
            try
            {
                SetWindowPos(Handle, new IntPtr(-1), 0, 0, 0, 0,
                    SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE);
            }
            catch (Exception) { }
            _log("进入聊天：钉住面板（开始菜单会收起，点别处或再按 Win 自动收起）");
        }

        /// <summary>
        /// 聊天模式开关（全局热键 Ctrl+Alt+空格）。
        ///
        /// 为什么不走"打开开始菜单再打字"：开始菜单打开期间，键盘焦点归 shell 的搜索框，
        /// 而且 shell 会压制前台切换（实测即使 AttachThreadInput + SetForegroundWindow 成功，
        /// 也立刻被抢回去），所以那条路在系统层面就是死路。聊天必须是一个"普通可激活窗口"，
        /// 于是把它和开始菜单解耦：热键随时把面板叫出来并拿到焦点，再按时收回去。
        /// </summary>
        public void ToggleChatMode()
        {
            if (_quitting) return;
            if (Visible && _pinned)
            {
                HideToDock(true);
                _log("聊天模式：收起");
                return;
            }
            if (!_ready)
            {
                _log("聊天模式：宿主还没就绪，忽略");
                return;
            }
            _pinned = true;
            _allowActivate = true;
            if (!Visible)
            {
                // 2026-12-12：刚开机、还没按过 Win 时 Location 还是默认值，
                // 直接 Show() 会跑到屏幕左上角（实测踩过）。这里兜一下：
                // 位置不合理就居中偏下，看起来是"特意摆的"，不像是坏了。
                Point at = ChatFallbackPoint();
                Bounds = new Rectangle(at.X, at.Y, Width, Height);
                _allowVisible = true;
                try { Show(); } catch (Exception) { }
                SetWindowPos(Handle, new IntPtr(-1), at.X, at.Y, Width, Height,
                    SWP_NOACTIVATE | SWP_SHOWWINDOW);
                ApplyChromeStyle();
                try { _browser.OnFormShown(); } catch (Exception) { }
            }
            ApplyChromeStyle();                       // 去掉 WS_EX_NOACTIVATE
            try { ClientWindows.HideAll(ClientWindows.DefaultProcessName, Handle, _log); } catch (Exception) { }
            StealForeground();
            _log("聊天模式：打开（点别处不收起，再按一次热键收起）");
        }

        /// <summary>聊天模式的显示位置：原先的位置合理就沿用，否则居中偏下。</summary>
        Point ChatFallbackPoint()
        {
            Rectangle wa = Screen.PrimaryScreen.WorkingArea;
            Rectangle cur = new Rectangle(Location.X, Location.Y, Width, Height);
            bool sane = Location.X > 0 && Location.Y > 0
                        && wa.Contains(new Point(Location.X + 8, Location.Y + 8))
                        && wa.Contains(new Point(Right - 8, Bottom - 8));
            if (sane) return Location;
            int x = wa.Left + (wa.Width - Width) / 2;
            int y = wa.Bottom - Height - 24;
            if (y < wa.Top + 24) y = wa.Top + 24;
            _log("聊天模式：位置无效，改居中 " + x + "," + y);
            return new Point(x, y);
        }

        /// <summary>真正的"抢前台 + 抢键盘焦点"，返回是否成功。</summary>
        bool StealForeground()
        {
            uint fgTid = 0, myTid = GetCurrentThreadId();
            bool attached = false;
            try
            {
                IntPtr fg = GetForegroundWindow();
                if (fg != IntPtr.Zero) fgTid = GetWindowThreadProcessId(fg, IntPtr.Zero);
                if (fgTid != 0 && fgTid != myTid) attached = AttachThreadInput(myTid, fgTid, true);
                bool ok = SetForegroundWindow(Handle);
                SetFocus(Handle);
                IntPtr now = GetForegroundWindow();
                _log("抢焦点: SetForegroundWindow=" + ok + " 现在前台=" + now.ToInt64() + " dock=" + Handle.ToInt64());
                if (now == Handle)
                {
                    // 焦点已经在本窗口，先把键盘交给 WebView2，再把光标送进页面的输入框
                    try { _browser.FocusView(); } catch (Exception) { }
                    try { _browser.FocusChatInput(); } catch (Exception) { }
                    return true;
                }
                return false;
            }
            catch (Exception ex)
            {
                _log("抢焦点异常: " + ex.Message);
                return false;
            }
            finally
            {
                if (attached)
                {
                    try { AttachThreadInput(myTid, fgTid, false); } catch (Exception) { }
                }
            }
        }

        /// <summary>这个 HWND 是不是坞窗口自己或者它的子窗口（WebView2 的几层 HWND 都算）。</summary>
        public bool OwnsWindow(IntPtr hwnd)
        {
            if (hwnd == IntPtr.Zero || !IsHandleCreated) return false;
            if (hwnd == Handle) return true;
            try { return GetAncestor(hwnd, GA_ROOT) == Handle; }
            catch (Exception) { return false; }
        }

        /// <summary>点击落到了本进程的别的窗口上（排查用，限流）。</summary>
        DateTime _lastForeignLog = DateTime.MinValue;
        public void NoteForeignClick(IntPtr hwnd)
        {
            if ((DateTime.Now - _lastForeignLog).TotalSeconds < 2) return;
            _lastForeignLog = DateTime.Now;
            IntPtr root = IntPtr.Zero;
            try { root = GetAncestor(hwnd, GA_ROOT); } catch (Exception) { }
            _log("点击未命中坞窗口: hwnd=" + hwnd.ToInt64() + " root=" + root.ToInt64() + " dock=" + (IsHandleCreated ? Handle.ToInt64() : 0));
        }

        /// <summary>
        /// WebView2 的内容画在独立的 Chrome_WidgetWin_1 子窗口里，点击的 WM_MOUSEACTIVATE
        /// 送到的是那个子窗口而不是 DockForm，所以只能在消息泵层面拦。
        /// 拦下来直接把结果改成 MA_ACTIVATE，不让 Chromium 自己回 MA_NOACTIVATE。
        /// </summary>
        public sealed class ClickFilter : IMessageFilter
        {
            readonly DockForm _form;
            public ClickFilter(DockForm form) { _form = form; }

            public bool PreFilterMessage(ref Message m)
            {
                // 优先认鼠标左键按下：这条一定送到子窗口，比 WM_MOUSEACTIVATE 可靠得多。
                // 注意**不吞**这条消息（return false），页面该收到的点击照收，输入框才会正常获得光标。
                if (m.Msg == 0x0201 || m.Msg == 0x0021)
                {
                    try
                    {
                        if (_form == null || _form.IsDisposed) return false;
                        if (!_form.OwnsWindow(m.HWnd))
                        {
                            if (m.Msg == 0x0201) _form.NoteForeignClick(m.HWnd);
                            return false;
                        }
                        if (!ClickActivate) return false;     // 点击不抢焦点（见 ClickActivate 说明）
                        if (m.Msg == 0x0201)
                        {
                            _form.OnPanelClicked();
                            return false;                     // 放行，让页面处理这次点击
                        }
                        _form.OnPanelClicked();
                        m.Result = new IntPtr(1);             // MA_ACTIVATE
                        return true;
                    }
                    catch (Exception) { return false; }
                }
                return false;
            }
        }

        public void HideToDock()
        {
            HideToDock(false);
        }

        /// <param name="force">true 时无视钉住状态强行收起（用户点到别处、或主动按 Win）。</param>
        public void HideToDock(bool force)
        {
            if (_quitting) return;
            if (_pinned && !force)
            {
                // 钉住中：开始菜单收起是"用户点进面板"的必然结果，面板不能跟着消失
                return;
            }
            _pinned = false;
            // 热键保持注册（聊天模式的入口，面板收起时也要能用），这里不再注销
            // 收起时把激活位收回去，下次弹出才不会抢开始菜单的焦点
            _allowActivate = false;
            ApplyChromeStyle();
            // 只 Hide，不 Close：重建 WebView2 太慢（施工单 §5）。
            // 用 SW_HIDE 而不是 Visible=false：这个窗口是 WS_EX_NOACTIVATE + 不进任务栏，
            // 交给 WinForms 的可见性逻辑容易被"顶层窗口栈"挡回去（实测 hide 不生效）。
            ShowWindow(Handle, SW_HIDE);
            // 面板收起：把刚才让位的官方窗口放回来
            try { ClientWindows.RestoreAll(_log); } catch (Exception) { }
            // WebView2 现在是独立的顶层窗口，得跟着一起藏
            try { _browser.OnFormHidden(); } catch (Exception ex) { _log("隐藏 WebView 窗口失败: " + ex.Message); }
            InvalidateRect(Handle, IntPtr.Zero, true);
        }

        public void MoveTo(int x, int y, int w, int h)
        {
            if (!_ready) return;
            w = Math.Max(320, w);
            h = Math.Max(320, h);
            if (Location.X == x && Location.Y == y && Width == w && Height == h) return;   // 幂等
            _settings.Width = w;
            _settings.Height = h;
            SetWindowPos(Handle, IntPtr.Zero, x, y, w, h,
                SWP_NOZORDER | SWP_NOACTIVATE | 0x0200 /*SWP_NOOWNERZORDER*/);
        }

        public void ApplyZoom(double factor)
        {
            if (factor <= 0.1 || factor > 5) return;
            _settings.Zoom = factor;
            _browser.SetZoom(factor);
        }

        public void ApplyTheme(bool dark)
        {
            _dark = dark;
            _browser.SetTheme(dark);
            _switcher.SetDark(dark);
            ApplyFormColors();
            InvalidateRect(Handle, IntPtr.Zero, true);
            _bar.Invalidate();
        }

        public void ReloadCurrent()
        {
            _browser.Reload();
        }

        public void CloseForQuit()
        {
            _quitting = true;
            try { ClientWindows.RestoreAll(_log); } catch (Exception) { }
            try
            {
                // DisposeBrowser 里要等所有 WebView2 的 Dispose 完成；实测直接同步等
                // 会把 UI 线程卡住 20 秒以上（宿主的 dispose 会等浏览器进程收摊）。
                // 这里起一个后台线程收摊，2.5 秒后无论如何让主界面退出，剩下的交给
                // Application.Exit 之后的强退。
                var worker = new System.Threading.Thread(delegate ()
                {
                    try { _browser.DisposeBrowser(); }
                    catch (Exception ex) { _log("释放 WebView2 异常: " + ex.Message); }
                    try { _settings.Save(); } catch (Exception) { }
                    try { BeginInvoke(new Action(delegate { Close(); })); } catch (Exception) { }
                });
                worker.IsBackground = true;
                worker.Start();
                worker.Join(2500);
                if (!IsDisposed) Close();
            }
            catch (Exception ex)
            {
                _log("退出清理异常: " + ex.Message);
                try { Close(); } catch (Exception) { }
            }
        }

        protected override bool ShowWithoutActivation
        {
            get { return true; }
        }

        /// <summary>
        /// 压住 WinForms 自己的显示逻辑：Application.Run(form) 会调 Visible=true，
        /// 但坞面板必须等到"开始菜单打开"才出现，所以第一次真正 Show 之前一律强制隐藏。
        /// </summary>
        protected override void SetVisibleCore(bool value)
        {
            if (!_allowVisible && value)
            {
                base.SetVisibleCore(false);
                return;
            }
            base.SetVisibleCore(value);
        }
        bool _allowVisible;

        protected override CreateParams CreateParams
        {
            get
            {
                CreateParams cp = base.CreateParams;
                // WS_EX_NOACTIVATE：点它也不抢焦点，开始菜单才不会被自己点关
                cp.ExStyle |= WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW;
                return cp;
            }
        }

        protected override void OnHandleCreated(EventArgs e)
        {
            base.OnHandleCreated(e);
            Program.SetHostTitle(Handle);
        }

        protected override void OnShown(EventArgs e)
        {
            base.OnShown(e);
            Program.SetHostTitle(Handle);
            ApplyChromeStyle();
        }

        protected override void WndProc(ref Message m)
        {
            if (m.Msg == 0x0021)          // WM_MOUSEACTIVATE：用户点了面板
            {
                if (ClickActivate) OnPanelClicked();
                m.Result = new IntPtr(ClickActivate ? 1 : 3);  // 1=MA_ACTIVATE，3=MA_NOACTIVATE（不顶掉开始菜单）
                return;
            }
            if (m.Msg == 0x0312)          // WM_HOTKEY
            {
                if (m.WParam.ToInt32() == HOTKEY_ID)
                {
                    _log("热键 Ctrl+Alt+空格：切换聊天模式");
                    ToggleChatMode();
                }
                m.Result = IntPtr.Zero;
                return;
            }
            if (m.Msg == WM_ACTIVATE)     // 0x0006
            {
                // 聊天模式下不因为失焦就收起（用户可能切出去复制东西再回来打字），
                // 只由热键或 Python 的 hide（菜单模式）负责收起。
            }
            if (m.Msg == 0x8000)          // 第二个实例请求：打开开始菜单
            {
                Program.PressWindowsKey();
                m.Result = IntPtr.Zero;
                return;
            }
            if (m.Msg == WM_SETTINGCHANGE)
            {
                // 主题实时跟随：只认 ImmersiveColorSet，不轮询注册表（施工单 §8）
                try
                {
                    string area = m.LParam != IntPtr.Zero ? Marshal.PtrToStringUni(m.LParam) : "";
                    if (string.Equals(area, "ImmersiveColorSet", StringComparison.OrdinalIgnoreCase))
                    {
                        bool dark = ReadSystemDark();
                        if (dark != _dark) ApplyTheme(dark);
                    }
                }
                catch (Exception) { }
            }
            base.WndProc(ref m);
        }

        /// <summary>摘掉 Win32 边框样式、关 DWM 非客户区渲染与圆角。</summary>
        void ApplyChromeStyle()
        {
            if (!_ready) return;
            try
            {
                int style = GetWindowLong(Handle, GWL_STYLE);
                style &= ~(WS_CAPTION | WS_THICKFRAME | WS_MINIMIZEBOX | WS_MAXIMIZEBOX | WS_SYSMENU);
                SetWindowLong(Handle, GWL_STYLE, style);
                int ex = GetWindowLong(Handle, GWL_EXSTYLE);
                if (_allowActivate) ex &= ~WS_EX_NOACTIVATE;
                else ex |= WS_EX_NOACTIVATE;
                ex |= WS_EX_TOOLWINDOW;
                SetWindowLong(Handle, GWL_EXSTYLE, ex);
                SetWindowPos(Handle, new IntPtr(-1), 0, 0, 0, 0,
                    SWP_NOSIZE | SWP_NOMOVE | SWP_FRAMECHANGED | SWP_NOACTIVATE);
                int one = 1;
                DwmSetWindowAttribute(Handle, 1, ref one, sizeof(int));    // NCRENDERING：不画非客户区
                DwmSetWindowAttribute(Handle, 2, ref one, sizeof(int));    // NCRENDERING_POLICY：强制
                int doNotRound = 1;                                        // DWMWCP_DONOTROUND
                DwmSetWindowAttribute(Handle, 33, ref doNotRound, sizeof(int));
            }
            catch (Exception ex)
            {
                _log("应用窗口样式失败: " + ex.Message);
            }
        }

        void ApplyFormColors()
        {
            Color back = ColorTranslator.FromHtml(_dark ? "#1F1F1F" : "#F2F2F2");
            BackColor = back;
            if (_bar != null) _bar.BackColor = back;
        }

        /// <summary>读 HKCU 的 AppsUseLightTheme（1=浅色）。失败按浅色处理。</summary>
        public static bool ReadSystemDark()
        {
            try
            {
                const int HKEY_CURRENT_USER = unchecked((int)0x80000001);
                const int RRF_RT_REG_DWORD = 0x00000010;
                int size = 4;
                IntPtr buffer = Marshal.AllocHGlobal(4);
                try
                {
                    int status = RegGetValue(new IntPtr(HKEY_CURRENT_USER),
                        @"SOFTWARE\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                        "AppsUseLightTheme", RRF_RT_REG_DWORD, IntPtr.Zero, buffer, ref size);
                    if (status != 0) return false;
                    return Marshal.ReadInt32(buffer) == 0;
                }
                finally
                {
                    Marshal.FreeHGlobal(buffer);
                }
            }
            catch (Exception)
            {
                return false;
            }
        }
    }
}
