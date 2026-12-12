using System;
using System.Collections.Generic;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;

namespace NekoDockHost
{
    /// <summary>
    /// WebView2 宿主。
    ///
    /// 实测结论（2026-12-11，本机 Win10 19045 + WebView2 157）：
    /// 只要把 WebView2 controller 挂在 DockForm 的子控件上，无论用控件包装器还是
    /// CreateCoreWebView2ControllerAsync，一律 0x8000FFFF；同一个进程里换成**独立顶层窗口**
    /// 就一次成功。所以这里每个 provider 一个自己的无边框置顶窗口，坞面板只负责显隐。
    /// </summary>
    public sealed class BrowserHost : UserControl
    {
        const int WS_EX_NOACTIVATE = 0x08000000;
        const int WS_EX_TOOLWINDOW = 0x00000080;
        const int GWL_EXSTYLE = -20;
        const int WM_MOUSEACTIVATE = 0x0021;
        const int SW_HIDE = 0;
        const int SWP_NOACTIVATE = 0x0010;
        const int SWP_SHOWWINDOW = 0x0040;
        const int SWP_NOSIZE = 0x0001;
        const int SWP_NOMOVE = 0x0002;

        [DllImport("user32.dll")] static extern int GetWindowLong(IntPtr h, int i);
        [DllImport("user32.dll")] static extern int SetWindowLong(IntPtr h, int i, int v);
        [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int w, int t, int flags);
        [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr h, int cmd);
        [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
        static readonly IntPtr HWND_TOPMOST = new IntPtr(-1);

        /// <summary>一个 provider 的浏览器窗口：无边框、不进任务栏、置顶、默认不抢焦点。</summary>
        sealed class ViewWindow : Form
        {
            public Panel Host;
            bool _allowActivate;

            public ViewWindow()
            {
                FormBorderStyle = FormBorderStyle.None;
                ShowInTaskbar = false;
                StartPosition = FormStartPosition.Manual;
                TopMost = true;
                Host = new Panel();
                Host.Dock = DockStyle.Fill;
                Host.BackColor = ColorTranslator.FromHtml("#F2F2F2");
                Controls.Add(Host);
            }

            protected override bool ShowWithoutActivation { get { return true; } }

            protected override CreateParams CreateParams
            {
                get
                {
                    CreateParams cp = base.CreateParams;
                    cp.ExStyle |= WS_EX_TOOLWINDOW;
                    if (!_allowActivate) cp.ExStyle |= WS_EX_NOACTIVATE;
                    return cp;
                }
            }

            protected override void WndProc(ref Message m)
            {
                if (m.Msg == WM_MOUSEACTIVATE)
                {
                    // 弹出时不抢开始菜单的焦点；用户第一次点进来才放开，键盘才能打进聊天框
                    if (!_allowActivate)
                    {
                        _allowActivate = true;
                        ApplyStyle();
                    }
                    m.Result = new IntPtr(1);   // MA_ACTIVATE
                    return;
                }
                base.WndProc(ref m);
            }

            public void ResetNoActivate()
            {
                _allowActivate = false;
                if (IsHandleCreated) ApplyStyle();
            }

            void ApplyStyle()
            {
                int ex = GetWindowLong(Handle, GWL_EXSTYLE);
                if (_allowActivate) ex &= ~WS_EX_NOACTIVATE;
                else ex |= WS_EX_NOACTIVATE;
                ex |= WS_EX_TOOLWINDOW;
                SetWindowLong(Handle, GWL_EXSTYLE, ex);
            }

            public void PlaceAndShow(Rectangle r)
            {
                if (!IsHandleCreated) { var _ = Handle; }
                // 必须走 WinForms 的 Bounds，让 Dock=Fill 的子面板真正参与布局；
                // 只用 SetWindowPos 改窗口位置，Host 面板会一直是 0x0，WebView2 就被裁没了
                Bounds = r;
                PerformLayout();
                Host.Bounds = new Rectangle(0, 0, Math.Max(1, ClientSize.Width), Math.Max(1, ClientSize.Height));
                SetWindowPos(Handle, HWND_TOPMOST, r.X, r.Y, r.Width, r.Height,
                    SWP_NOACTIVATE | SWP_SHOWWINDOW);
            }

            public void HideIt()
            {
                if (IsHandleCreated) ShowWindow(Handle, SW_HIDE);
            }
        }

        sealed class Slot
        {
            public Panel Panel;                 // 嵌在坞窗口里的容器
            public CoreWebView2Controller Controller;
            public CoreWebView2 Core;
            public bool Dark;
            public double Zoom;
        }

        readonly DockForm _form;
        readonly string _profileRoot;
        readonly string _iconCacheDir;
        readonly Action<string> _log;
        readonly Panel _stage;
        readonly Label _status;
        readonly Dictionary<string, Slot> _views = new Dictionary<string, Slot>(StringComparer.OrdinalIgnoreCase);
        readonly HashSet<string> _creating = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        readonly HashSet<string> _hooked = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        readonly HashSet<string> _injected = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        string _currentId = "";
        bool _dark;
        string _webViewVersion = "";

        ProviderInfo _pendingProvider;
        bool _pendingDark;
        double _pendingZoom;
        bool _hasPending;

        // 坞窗口每次弹出都会把自己抬成 TOPMOST，把浏览器窗口压下去（画面表现为一片白），
        // 所以面板可见期间用一个轻量定时器持续把浏览器窗口抬回最上层。
        System.Windows.Forms.Timer _raiseTimer;

        public BrowserHost(DockForm form, string profileRoot, string iconCacheDir, Action<string> log)
        {
            _form = form;
            _profileRoot = profileRoot;
            _iconCacheDir = iconCacheDir;
            _log = log;

            Dock = DockStyle.Fill;
            BackColor = ColorTranslator.FromHtml("#F2F2F2");

            _stage = new Panel();
            _stage.Dock = DockStyle.Fill;
            _stage.BackColor = BackColor;
            Controls.Add(_stage);

            _status = new Label();
            _status.Dock = DockStyle.Fill;
            _status.TextAlign = ContentAlignment.MiddleCenter;
            _status.Font = new Font("Microsoft YaHei UI", 10f);
            _status.ForeColor = ColorTranslator.FromHtml("#7B8494");
            _status.Text = "正在准备 WebView2…";
            Controls.Add(_status);
            _status.BringToFront();
        }

        /// <summary>坞面板在屏幕上的矩形（不含左侧 48px 图标条）。</summary>
        Rectangle ScreenArea()
        {
            return RectangleToScreen(ClientRectangle);
        }

        public void ShowProvider(ProviderInfo provider, bool dark, double zoom)
        {
            _dark = dark;
            if (!string.Equals(_currentId, provider.Id, StringComparison.OrdinalIgnoreCase))
            {
                Slot old;
                if (_currentId.Length > 0 && _views.TryGetValue(_currentId, out old)) HideSlot(old);
                _currentId = provider.Id;
                _hooked.Remove(provider.Id);
            }

            Slot slot;
            if (_views.TryGetValue(provider.Id, out slot) && slot.Core != null)
            {
                ShowSlot(slot);
                if (zoom > 0 && Math.Abs(slot.Zoom - zoom) > 0.001) ApplyZoom(slot, zoom);
                return;
            }

            // 2026-12-12：原来这里还要求"面板必须已经显示"，导致坞每次重启后第一次按 Win
            // 都是空白，要收起来再开一次才有内容。改成只要面板窗体已经建好就提前把
            // WebView2 拉起来（看不见也没关系），按 Win 的第一下就是现成的。
            if (_form == null)
            {
                _pendingProvider = provider;
                _pendingDark = dark;
                _pendingZoom = zoom;
                _hasPending = true;
                _log("坞面板窗体还没建好，暂缓建 WebView2：" + provider.Id);
                return;
            }

            _status.Visible = true;
            _status.Text = "正在加载 " + provider.Name + " …";
            _status.BringToFront();
            CreateView(provider, dark, zoom);
        }

        public void OnFormShown()
        {
            StartRaiseTimer();

            // 已经建好过的视图：面板每次重新弹出都要把 controller 恢复成可见。
            // （收起时 OnFormHidden 会把它设成不可见，之前这里没有反过来，表现就是"面板一片白"）
            Slot current;
            if (_currentId.Length > 0 && _views.TryGetValue(_currentId, out current) && current.Core != null)
                ShowSlot(current);
            if (!_hasPending || _pendingProvider == null) return;
            ProviderInfo provider = _pendingProvider;
            bool dark = _pendingDark;
            double zoom = _pendingZoom;
            _hasPending = false;
            _pendingProvider = null;

            Slot slot;
            if (_views.TryGetValue(provider.Id, out slot) && slot.Core != null)
            {
                ShowSlot(slot);
                return;
            }
            if (!IsWindowVisible(_form.Handle))
            {
                _pendingProvider = provider;
                _pendingDark = dark;
                _pendingZoom = zoom;
                _hasPending = true;
                _log("坞面板仍不可见，继续暂缓：" + provider.Id);
                return;
            }
            _status.Visible = true;
            _status.Text = "正在加载 " + provider.Name + " …";
            _status.BringToFront();
            CreateView(provider, dark, zoom);
        }

        /// <summary>坞面板收起：把所有浏览器窗口一起藏起来，controller 保留（下次秒开）。</summary>
        /// <summary>
        /// 把所有可见的浏览器窗口重新抬到最上层。
        /// 坞窗口每次弹都会把自己抬成 TOPMOST，会把浏览器窗口压到下面（实测表现为"面板一片白"）。
        /// </summary>
        void StartRaiseTimer()
        {
            if (_raiseTimer == null)
            {
                _raiseTimer = new System.Windows.Forms.Timer();
                _raiseTimer.Interval = 400;
                _raiseTimer.Tick += delegate { RaiseViews(); };
            }
            if (!_raiseTimer.Enabled) _raiseTimer.Start();
        }

        void StopRaiseTimer()
        {
            if (_raiseTimer != null) _raiseTimer.Stop();
        }

        public void RaiseViews()
        {
            // 嵌入模式：WebView2 就在坞窗口里，没有独立顶层窗口需要抢 Z 序
            foreach (Slot slot in _views.Values)
            {
                try
                {
                    if (slot.Panel != null) slot.Panel.BringToFront();
                }
                catch (Exception) { }
            }
        }

        public void OnFormHidden()
        {
            StopRaiseTimer();
            // 2026-12-12：原来这里把 controller.IsVisible 设成 false，结果面板一收起来
            // WebView2 就停止合成，下次按 Win 要等它重新排版绘制，实测 3 秒才出画面。
            // 现在只把承载它的 Panel 藏掉，controller 留在"可见"状态继续合成，
            // 再按 Win 时直接就有帧。
            foreach (Slot slot in _views.Values)
            {
                try { if (slot.Panel != null) slot.Panel.Visible = false; } catch (Exception) { }
            }
        }

        void ShowSlot(Slot slot)
        {
            try
            {
                if (slot.Panel != null)
                {
                    slot.Panel.Visible = true;
                    slot.Panel.BringToFront();
                }
                if (slot.Controller != null)
                {
                    slot.Controller.Bounds = new Rectangle(0, 0,
                        Math.Max(1, slot.Panel.ClientSize.Width), Math.Max(1, slot.Panel.ClientSize.Height));
                    slot.Controller.IsVisible = true;
                }
                _log("显示视图 " + slot.Panel.ClientSize.Width + "x" + slot.Panel.ClientSize.Height);
            }
            catch (Exception ex) { _log("显示视图失败: " + ex.Message); }
            _status.Visible = false;
        }

        void HideSlot(Slot slot)
        {
            try
            {
                if (slot.Controller != null) slot.Controller.IsVisible = false;
                if (slot.Panel != null) slot.Panel.Visible = false;
            }
            catch (Exception) { }
        }

        void CreateView(ProviderInfo provider, bool dark, double zoom)
        {
            // 2026-12-12：改成"提前建"以后，预建和面板显示可能几乎同时进来，
            // CreateView 是异步的，第二次进来时 _views 里还没有东西，就会重复建一套
            // WebView2（实测内存翻倍、页面导航两次）。这里用一张在途表挡住。
            if (!_creating.Add(provider.Id)) return;
            try
            {
                CreateViewCore(provider, dark, zoom);
            }
            catch (Exception ex)
            {
                _log("建视图失败 " + provider.Id + ": " + ex.Message);
                _creating.Remove(provider.Id);
            }
        }

        void CreateViewCore(ProviderInfo provider, bool dark, double zoom)
        {
            string sub = provider.UserData.Length > 0 ? provider.UserData : provider.Id;
            string userData = Path.Combine(_profileRoot, Sanitize(sub), "EBWebView");
            if (!IsAscii(userData))
            {
                // user data 目录必须纯 ASCII（中文路径会让 Chromium 起不来）
                string asciiRoot = Path.Combine(
                    Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                    "NekoDockHost", "profiles");
                if (!IsAscii(asciiRoot))
                    asciiRoot = Path.Combine(Path.GetPathRoot(Environment.SystemDirectory), "NekoDockHost", "profiles");
                userData = Path.Combine(asciiRoot, Sanitize(sub), "EBWebView");
            }
            try { Directory.CreateDirectory(userData); }
            catch (Exception ex) { _log("创建 user data 目录失败: " + ex.Message); }
            // 不要在这里查 RuntimeVersion：GetAvailableBrowserVersionString 在中文路径+
            // WinForms 下实测会卡十秒以上。版本等 CreateAsync 完成后从 env 直接取。
            _log("CreateView " + provider.Id + " userData=" + userData);

            var slot = new Slot();
            slot.Dark = dark;
            slot.Zoom = zoom > 0 ? zoom : provider.Zoom;
            slot.Panel = new Panel();
            slot.Panel.Dock = DockStyle.Fill;
            slot.Panel.BackColor = ColorTranslator.FromHtml(dark ? "#1F1F1F" : "#F2F2F2");
            Controls.Add(slot.Panel);
            slot.Panel.Visible = true;
            slot.Panel.BringToFront();
            _views[provider.Id] = slot;
            // 注意：这里**不**把 provider 从 _creating 里去掉。视图登记时 controller 还在
            // 异步创建中，此刻 slot.Core 仍是 null，去掉的话另一条调用链会判定"没建过"
            // 再建一套（实测内存翻倍、页面导航两次）。只有创建失败时才清掉。

            // WebView2 controller 要挂在一个已经建好句柄的子控件上
            IntPtr parent = slot.Panel.Handle;
            _log("浏览器容器句柄 " + provider.Id + " hwnd=" + parent.ToInt64()
                + " 尺寸=" + slot.Panel.ClientSize.Width + "x" + slot.Panel.ClientSize.Height);

            var ui = SynchronizationContext.Current;
            // 面板收起来时窗口只是隐藏，Chromium 会把它判成"被遮挡"然后节流渲染、
            // 冻结定时器。官方页的 WebSocket 心跳就停在那儿，再打开就显示"服务器已断开"，
            // 还得整页重连、重绘 Live2D（这就是那十来秒的卡顿）。三个开关一起关掉这条逻辑。
            // 注意 --disable-features 只能写一次，Translate 和遮挡判定合并到一个参数里。
            var options = new CoreWebView2EnvironmentOptions(
                "--disable-features=Translate,CalculateNativeWinOcclusion"
                + " --disable-background-timer-throttling"
                + " --disable-renderer-backgrounding"
                + " --disable-backgrounding-occluded-windows");
            Task<CoreWebView2Environment> envTask;
            try
            {
                envTask = CoreWebView2Environment.CreateAsync(null, userData, options);
            }
            catch (Exception ex)
            {
                _log("CreateAsync 抛异常 " + provider.Id + ": " + ex.Message);
                OnFailed(provider, ex);
                return;
            }
            if (envTask.IsCompleted) OnEnvironment(provider, slot, envTask);
            else envTask.ContinueWith(t => Post(ui, delegate { OnEnvironment(provider, slot, t); }));
        }

        void OnEnvironment(ProviderInfo provider, Slot slot, Task<CoreWebView2Environment> envTask)
        {
            try
            {
                if (IsDisposed) return;
                if (envTask.IsFaulted || envTask.Result == null)
                {
                    string why = envTask.Exception != null
                        ? envTask.Exception.GetBaseException().Message : "环境创建失败";
                    _log("CreateAsync 失败 " + provider.Id + ": " + why);
                    OnFailed(provider, new InvalidOperationException(why));
                    return;
                }
                CoreWebView2Environment env = envTask.Result;
                _webViewVersion = env.BrowserVersionString;
                _log("环境已建 " + provider.Id + " " + env.BrowserVersionString);
                IntPtr parent = slot.Panel.Handle;
                var ui = SynchronizationContext.Current;
                env.CreateCoreWebView2ControllerAsync(parent).ContinueWith(t =>
                {
                    if (t.IsFaulted || t.Result == null)
                    {
                        string why = t.Exception != null
                            ? t.Exception.GetBaseException().Message : "controller 创建失败";
                        Post(ui, delegate
                        {
                            _log("controller 失败 " + provider.Id + ": " + why);
                            OnFailed(provider, new InvalidOperationException(why));
                        });
                        return;
                    }
                    CoreWebView2Controller controller = t.Result;
                    Post(ui, delegate { OnController(provider, slot, controller); });
                });
            }
            catch (Exception ex)
            {
                _log("环境回调异常 " + provider.Id + ": " + ex.GetType().Name + " " + ex.Message);
                OnFailed(provider, ex);
            }
        }

        void OnController(ProviderInfo provider, Slot slot, CoreWebView2Controller controller)
        {
            try
            {
                if (IsDisposed) { try { controller.Close(); } catch (Exception) { } return; }
                slot.Controller = controller;
                slot.Core = controller.CoreWebView2;
                _log("controller 就绪 " + provider.Id);

                CoreWebView2 core = slot.Core;
                core.Settings.AreDevToolsEnabled = false;
                core.Settings.IsStatusBarEnabled = false;
                core.Settings.AreDefaultContextMenusEnabled = false;
                core.Settings.IsZoomControlEnabled = true;
                core.Settings.IsSwipeNavigationEnabled = false;
                ApplyColorScheme(core, slot.Dark, _log);

                core.PermissionRequested += (s, e) =>
                {
                    bool mic = provider.AllowMic && e.PermissionKind == CoreWebView2PermissionKind.Microphone;
                    bool cam = provider.AllowCamera && e.PermissionKind == CoreWebView2PermissionKind.Camera;
                    if (!mic && !cam) return;
                    e.State = CoreWebView2PermissionState.Allow;
                    e.Handled = true;
                    Program.OnPermission(provider.Id, mic ? "mic" : "camera");
                };

                core.ProcessFailed += (s, e) =>
                {
                    _log("WebView2 进程失败 " + provider.Id + ": " + e.ProcessFailedKind);
                    Program.OnCrashed(e.ProcessFailedKind.ToString());
                };

                core.NavigationCompleted += async (s, e) =>
                {
                    _log("导航完成 " + provider.Id + " 成功=" + e.IsSuccess
                        + " 状态=" + e.WebErrorStatus + " 标题=" + (core.DocumentTitle ?? ""));
                    if (!e.IsSuccess || slot.Core == null)
                    {
                        if (string.Equals(_currentId, provider.Id, StringComparison.OrdinalIgnoreCase))
                        {
                            _status.Visible = true;
                            _status.Text = provider.Name + " 加载失败：" + e.WebErrorStatus + "（客户端可能还没起来）";
                            _status.BringToFront();
                        }
                        return;
                    }
                    if (_injected.Contains(provider.Id)) return;
                    _injected.Add(provider.Id);
                    try
                    {
                        // 页面探针：确认 DOM 真的渲染了（白屏时靠它判断是"没内容"还是"内容被藏了"）
                        string probe = await core.ExecuteScriptAsync(
                            "(function(){try{var b=document.body;var r=document.getElementById('root')||document.querySelector('#app');"
                            + "return JSON.stringify({ready:document.readyState,"
                            + "len:b?b.innerHTML.length:-1,"
                            + "txt:b?(b.textContent||'').replace(/\\s+/g,' ').slice(0,120):'',"
                            + "bg:getComputedStyle(document.documentElement).backgroundColor,"
                            + "kids:document.body?document.body.children.length:-1,"
                            + "root:r?(r.innerHTML.length+'/'+getComputedStyle(r).display):'无',"
                            + "box:(function(){var c=document.getElementById('chat-container');if(!c)return '无容器';"
                            + "var s=getComputedStyle(c);var q=c.getBoundingClientRect();"
                            + "return s.display+'/'+s.visibility+'/'+s.opacity+' '+Math.round(q.width)+'x'+Math.round(q.height)+'@'+Math.round(q.left)+','+Math.round(q.top);})(),"
                            + "size:window.innerWidth+'x'+window.innerHeight,"
                            + "vis:(function(){var out=[];var all=document.querySelectorAll('body > *');"
                            + "for(var i=0;i<all.length;i++){var el=all[i];var r=el.getBoundingClientRect();"
                            + "var s=getComputedStyle(el);"
                            + "if(r.width>4&&r.height>4&&s.display!=='none')out.push((el.id||el.className||el.tagName)+' '+Math.round(r.width)+'x'+Math.round(r.height));}"
                            + "return out.slice(0,8);})(),"
                            + "errs:(window.__dockErr||[]).slice(0,4)});}catch(e){return 'ERR '+e;}})()");
                        _log("页面探针 " + provider.Id + " " + probe);
                    }
                    catch (Exception ex) { _log("探针失败（忽略）: " + ex.Message); }
                    await CapturePreviewAsync(provider.Id, slot.Core);
                    try
                    {
                        Program.OnNavDone(provider.Id, core.DocumentTitle);
                        await InjectAsync(provider, core, slot.Dark);
                        if (string.Equals(_currentId, provider.Id, StringComparison.OrdinalIgnoreCase)) ShowSlot(slot);
                    }
                    catch (Exception ex)
                    {
                        _log("导航后注入失败 " + provider.Id + ": " + ex.Message);
                    }
                };

                try { controller.ZoomFactor = slot.Zoom; } catch (Exception) { }
                // 前置错误收集：页面脚本一报错就来这里，白屏时靠它定位
                try
                {
                    core.AddScriptToExecuteOnDocumentCreatedAsync(
                        "window.__dockErr=[];"
                        + "window.addEventListener('error',function(e){try{window.__dockErr.push((e.message||'err')+' @ '+(e.filename||'')+':'+(e.lineno||0));}catch(_){}},true);"
                        + "window.addEventListener('unhandledrejection',function(e){try{window.__dockErr.push('rej '+e.reason);}catch(_){}});");
                }
                catch (Exception) { }
                Size hostSize = slot.Panel.ClientSize;
                controller.Bounds = new Rectangle(0, 0, Math.Max(1, hostSize.Width), Math.Max(1, hostSize.Height));

                _log("导航 " + provider.Id + " -> " + provider.UrlTemplate);
                Program.OnNavDone(provider.Id, "…");
                core.Navigate(provider.UrlTemplate);
                // 立刻把浏览器窗口摆上来：不等导航完成，否则客户端没起来时会只剩坞窗口的白底
                ShowSlot(slot);
                DockForm.NoteWebViewVersion(_webViewVersion);
            }
            catch (Exception ex)
            {
                _log("controller 配置失败 " + provider.Id + ": " + ex.GetType().Name + " " + ex.Message);
                OnFailed(provider, ex);
            }
        }

        async Task CapturePreviewAsync(string id, CoreWebView2 core)
        {
            try
            {
                string root = Path.GetDirectoryName(_profileRoot);
                if (string.IsNullOrEmpty(root)) return;
                string dir = Path.Combine(root, "shots");
                Directory.CreateDirectory(dir);
                string path = Path.Combine(dir, "preview_" + Sanitize(id) + ".png");
                using (var fs = new FileStream(path, FileMode.Create, FileAccess.Write))
                {
                    await core.CapturePreviewAsync(CoreWebView2CapturePreviewImageFormat.Png, fs);
                    await fs.FlushAsync();
                }
                _log("预览已存 " + path);
            }
            catch (Exception ex) { _log("预览失败（忽略）: " + ex.Message); }
        }

        void OnFailed(ProviderInfo provider, Exception error)
        {
            _log("WebView2 初始化失败 " + provider.Id + ": " + error.Message);
            Program.OnCrashed(error.Message);
            if (IsDisposed) return;
            if (!string.Equals(_currentId, provider.Id, StringComparison.OrdinalIgnoreCase)) return;
            _status.Visible = true;
            _status.Text = "WebView2 起不来：" + error.Message;
            _status.BringToFront();
        }

        async Task InjectAsync(ProviderInfo provider, CoreWebView2 core, bool dark)
        {
            ApplyColorScheme(core, dark, _log);
            string css = ReadText(provider.InjectCssPath);
            string js = ReadText(provider.InjectJsPath);

            if (!_hooked.Contains(provider.Id))
            {
                _hooked.Add(provider.Id);
                if (css.Length > 0)
                    await core.AddScriptToExecuteOnDocumentCreatedAsync(BuildCssScript(css, dark));
                if (js.Length > 0)
                    await core.AddScriptToExecuteOnDocumentCreatedAsync(js);
            }

            if (css.Length > 0) await core.ExecuteScriptAsync(BuildCssScript(css, dark));
            if (js.Length > 0)
            {
                try { await core.ExecuteScriptAsync(js); }
                catch (Exception ex) { _log("注入 JS 失败（忽略）: " + ex.Message); }
            }
        }

        static void ApplyColorScheme(CoreWebView2 core, bool dark, Action<string> log)
        {
            try
            {
                core.Profile.PreferredColorScheme = dark
                    ? CoreWebView2PreferredColorScheme.Dark
                    : CoreWebView2PreferredColorScheme.Light;
            }
            catch (Exception ex)
            {
                if (log != null) log("主题设置失败（忽略）: " + ex.Message);
            }
        }

        static string BuildCssScript(string userCss, bool dark)
        {
            string background = dark ? "#1F1F1F" : "#F2F2F2";
            string text = dark ? "#E6E6E6" : "#1F1F1F";
            string divider = dark ? "#2E2E2E" : "#E0E0E0";
            var sb = new StringBuilder();
            sb.Append("(function(){try{var r=document.documentElement;");
            sb.Append("r.style.setProperty('--dock-bg','").Append(background).Append("');");
            sb.Append("r.style.setProperty('--dock-fg','").Append(text).Append("');");
            sb.Append("r.style.setProperty('--dock-divider','").Append(divider).Append("');");
            sb.Append("r.style.setProperty('--dock-accent','#0078D7');");
            sb.Append("r.dataset.dockTheme='").Append(dark ? "dark" : "light").Append("';");
            sb.Append("r.dataset.dockInjected='1';");
            if (!string.IsNullOrEmpty(userCss))
            {
                sb.Append("var id='neko-dock-skin';var old=document.getElementById(id);if(old){old.remove();}");
                sb.Append("var s=document.createElement('style');s.id=id;s.textContent=");
                sb.Append(JsonString(userCss));
                sb.Append(";(document.head||document.documentElement).appendChild(s);");
            }
            sb.Append("}catch(e){console.error('neko-dock-skin',e);}})();");
            return sb.ToString();
        }

        public void SetTheme(bool dark)
        {
            _dark = dark;
            Color back = ColorTranslator.FromHtml(dark ? "#1F1F1F" : "#F2F2F2");
            BackColor = back;
            _stage.BackColor = back;
            foreach (KeyValuePair<string, Slot> kv in _views)
            {
                Slot slot = kv.Value;
                slot.Dark = dark;
                try { slot.Panel.BackColor = back; } catch (Exception) { }
                if (slot.Core == null) continue;
                ApplyColorScheme(slot.Core, dark, null);
                ProviderInfo provider = _form.FindProvider(kv.Key);
                string css = provider != null ? ReadText(provider.InjectCssPath) : "";
                try { slot.Core.ExecuteScriptAsync(BuildCssScript(css, dark)); }
                catch (Exception) { }
            }
        }

        public void SetZoom(double factor)
        {
            foreach (Slot slot in _views.Values) ApplyZoom(slot, factor);
        }

        void ApplyZoom(Slot slot, double factor)
        {
            try
            {
                if (slot.Controller == null) return;
                slot.Controller.ZoomFactor = factor;
                slot.Zoom = factor;
            }
            catch (Exception) { }
        }

        /// <summary>
        /// 把键盘焦点交给 WebView2。只 SetForegroundWindow 是不够的：窗口拿到了前台，
        /// 但键盘消息会落到 WinForms 窗体本身（它不处理），必须显式 MoveFocus 给浏览器控件。
        /// </summary>
        public void FocusView()
        {
            Slot slot;
            if (_currentId.Length == 0 || !_views.TryGetValue(_currentId, out slot)) return;
            try
            {
                if (slot.Controller != null)
                    slot.Controller.MoveFocus(Microsoft.Web.WebView2.Core.CoreWebView2MoveFocusReason.Programmatic);
            }
            catch (Exception ex) { _log("聚焦视图失败: " + ex.Message); }
        }

        /// <summary>
        /// 用热键进入聊天时没有"点击"这个动作，页面里的输入框不会自己获得光标。
        ///
        /// 2026-12-12 实测：官方那个页面的输入条是 React 覆盖层，JS 里 focus() / click()
        /// 都不算"可信事件"，焦点进不去，敲键盘仍然没有反应（必须手动点一下才行）。
        /// 所以改成两步：
        ///   1) 用 JS 量出输入条在页面里的坐标；
        ///   2) 通过 CDP 的 Input.dispatchMouseEvent 在页面内真点一下 —— 这是浏览器
        ///      自己产生的输入事件，React 认，光标就落到输入条里了。
        /// 全程不动系统鼠标，也不发全局按键。
        /// </summary>
        public void FocusChatInput()
        {
            Slot slot;
            if (_currentId.Length == 0 || !_views.TryGetValue(_currentId, out slot)) return;
            if (slot.Core == null) return;
            const string js =
                "(function(){try{" +
                "function rectOf(el){return el.getBoundingClientRect();}" +
                "var best=null,bestScore=-1;" +
                // 1) 优先找"像输入条"的元素：页面底部、宽度适中、高度不大
                "var cand=document.querySelectorAll('textarea,input[type=text],[contenteditable=\"true\"]');" +
                "for(var i=0;i<cand.length;i++){var r=rectOf(cand[i]);" +
                "if(r.width<80||r.height<8||r.height>160)continue;" +
                "var s=r.top;" +
                "if(s>bestScore){bestScore=s;best=r;}}" +
                // 2) 找不到就按占位文字定位（同样取最靠下的那个）
                "if(!best){var all=document.querySelectorAll('div,span,p');" +
                "for(var j=0;j<all.length;j++){var t=(all[j].textContent||'').trim();" +
                "if(t.length>0&&t.length<40&&t.indexOf('聊天')>=0){var r=rectOf(all[j]);" +
                "if(r.width<80||r.height<8||r.height>160)continue;" +
                "var s=r.top;if(s>bestScore){bestScore=s;best=r;}}}}" +
                "if(!best)return 'none';" +
                "return [Math.round(best.left+best.width/2),Math.round(best.top+best.height/2)," +
                "Math.round(best.width),Math.round(best.height)].join(',');" +
                "}catch(e){return 'err:'+e.message;}})();";
            try
            {
                slot.Core.ExecuteScriptAsync(js).ContinueWith(delegate (System.Threading.Tasks.Task<string> t)
                {
                    string raw = null;
                    try { raw = t.Result; } catch (Exception) { }
                    if (string.IsNullOrEmpty(raw)) { _log("聚焦输入框：无返回"); return; }
                    string inner = raw.Trim();
                    if (inner.Length > 1 && inner[0] == '"' && inner[inner.Length - 1] == '"')
                        inner = inner.Substring(1, inner.Length - 2);
                    if (inner == "none" || inner.StartsWith("err"))
                    {
                        _log("聚焦输入框：没找到输入条 (" + inner + ")");
                        return;
                    }
                    string[] xy = inner.Split(',');
                    int x, y;
                    if (xy.Length < 2 || !int.TryParse(xy[0], out x) || !int.TryParse(xy[1], out y))
                    {
                        _log("聚焦输入框：坐标解析失败 " + inner);
                        return;
                    }
                    if (xy.Length >= 4) _log("聚焦输入框：输入条 " + xy[2] + "x" + xy[3]);
                    // CoreWebView2 只能在 UI 线程上访问；ExecuteScriptAsync 的回调在线程池线程，
                    // 必须回主线程再发点击，否则报 E_NOINTERFACE（实测踩过）
                    int cx = x, cy = y;
                    try { _form.BeginInvoke((Action)delegate { ClickInPage(slot, cx, cy); }); }
                    catch (Exception ex) { _log("聚焦输入框：回主线程失败 " + ex.Message); }
                });
            }
            catch (Exception ex) { _log("聚焦输入框失败: " + ex.Message); }
        }

        /// <summary>在页面坐标 (x,y) 上做一次真鼠标点击（CDP，触发可信事件）。</summary>
        void ClickInPage(Slot slot, int x, int y)
        {
            string move = "{\"type\":\"mouseMoved\",\"x\":" + x + ",\"y\":" + y + ",\"button\":\"none\"}";
            string down = "{\"type\":\"mousePressed\",\"x\":" + x + ",\"y\":" + y
                          + ",\"button\":\"left\",\"clickCount\":1}";
            string up = "{\"type\":\"mouseReleased\",\"x\":" + x + ",\"y\":" + y
                        + ",\"button\":\"left\",\"clickCount\":1}";
            CdpStep(slot, move, delegate
            {
                CdpStep(slot, down, delegate
                {
                    CdpStep(slot, up, delegate
                    {
                        _log("聚焦输入框：页面内点击 (" + x + "," + y + ") 已发出");
                    });
                });
            });
        }

        /// <summary>
        /// 发一个 CDP 命令，完成后回主线程执行 next。
        /// CoreWebView2 只能在 UI 线程访问，而 ContinueWith 默认跑在线程池，
        /// 所以每一步都得 BeginInvoke 回来（不回来就 E_NOINTERFACE，实测踩过两遍）。
        /// </summary>
        void CdpStep(Slot slot, string json, Action next)
        {
            try
            {
                slot.Core.CallDevToolsProtocolMethodAsync("Input.dispatchMouseEvent", json)
                    .ContinueWith(delegate (System.Threading.Tasks.Task<string> t)
                    {
                        if (t.Status != System.Threading.Tasks.TaskStatus.RanToCompletion)
                            _log("CDP 失败: " + t.Exception);
                        if (next == null) return;
                        try { _form.BeginInvoke(next); } catch (Exception) { }
                    });
            }
            catch (Exception ex) { _log("CDP 异常: " + ex.Message); }
        }

        public void Reload()
        {
            Slot slot;
            if (_currentId.Length == 0 || !_views.TryGetValue(_currentId, out slot)) return;
            try
            {
                if (slot.Core != null) slot.Core.Reload();
            }
            catch (Exception ex)
            {
                _log("重载失败: " + ex.Message);
            }
        }

        public void DisposeBrowser()
        {
            foreach (Slot slot in _views.Values)
            {
                Slot captured = slot;
                var worker = new Thread(delegate ()
                {
                    try { if (captured.Controller != null) captured.Controller.Close(); } catch (Exception) { }
                });
                worker.IsBackground = true;
                worker.Start();
                worker.Join(1500);
                try
                {
                    if (captured.Panel != null) captured.Panel.Visible = false;
                }
                catch (Exception) { }
            }
            _views.Clear();
        }

        static void Post(SynchronizationContext ui, SendOrPostCallback action)
        {
            if (ui != null) ui.Post(action, null);
            else action(null);
        }

        static string ReadText(string path)
        {
            try
            {
                if (string.IsNullOrEmpty(path)) return "";
                if (!File.Exists(path)) return "";
                return File.ReadAllText(path, Encoding.UTF8);
            }
            catch (Exception) { return ""; }
        }

        static string JsonString(string value)
        {
            var sb = new StringBuilder("\"");
            foreach (char c in value)
            {
                switch (c)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < 32) sb.Append("\\u").Append(((int)c).ToString("x4"));
                        else sb.Append(c);
                        break;
                }
            }
            sb.Append('"');
            return sb.ToString();
        }

        static bool IsAscii(string text)
        {
            foreach (char c in text) if (c < 32 || c >= 127) return false;
            return true;
        }

        static string Sanitize(string id)
        {
            var sb = new StringBuilder();
            foreach (char c in (id ?? ""))
                sb.Append(char.IsLetterOrDigit(c) || c == '_' || c == '-' ? c : '_');
            return sb.Length > 0 ? sb.ToString() : "default";
        }
    }
}
