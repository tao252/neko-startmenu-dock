using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Windows.Forms;

namespace NekoDockHost
{
    /// <summary>
    /// 宿主进程本体（施工单 v2 §4）：单实例、参数解析、stdin/stdout 主循环、退出清理。
    ///
    /// 启动参数：
    ///   --provider-dir &lt;providers 绝对路径&gt; --settings &lt;settings.json&gt;
    ///   [--mutex/--no-mutex] [--scale 1.25] [--data-dir &lt;数据目录&gt;]
    ///
    /// 硬要求：一行一个 JSON、UTF-8、flush；host 不做"该不该显示"的判断，
    /// 只执行 Python 给的命令；退出后不留进程。
    ///
    /// 重要实现约束（都是本机实测踩出来的）：
    /// - WinForms 消息泵里做**任何阻塞的文件/目录操作**都可能卡十几秒（本机装了什么
    ///   扫盘的东西），所以启动阶段的目录探测、vendor 目录准备全部改到主线程之前，
    ///   而且只做最少的几次调用；
    /// - 退出阶段一律"先记日志、再强制结束"，不等 WebView2 收摊。
    /// </summary>
    public static class Program
    {
        const string MutexName = @"Local\NekoDockHost_Singleton";
        const string HostTitle = "NekoDockHost Message Window";
        const byte VK_LWIN = 0x5B;
        const uint KEYEVENTF_KEYUP = 0x0002;

        static JsonPipe _pipe;
        static DockForm _form;
        static Settings _settings;

        [DllImport("kernel32.dll")]
        static extern IntPtr GetConsoleWindow();

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        static extern IntPtr FindWindow(string cls, string title);

        [DllImport("user32.dll")]
        static extern bool PostMessage(IntPtr hwnd, uint msg, IntPtr wParam, IntPtr lParam);

        [DllImport("user32.dll")]
        static extern void keybd_event(byte vk, byte scan, uint flags, UIntPtr extra);

        [DllImport("user32.dll")]
        static extern IntPtr SetProcessDpiAwarenessContext(IntPtr value);

        [DllImport("user32.dll", CharSet = CharSet.Unicode)]
        static extern bool SetWindowText(IntPtr hwnd, string text);

        [STAThread]
        public static int Main(string[] args)
        {
            try { SetProcessDpiAwarenessContext(new IntPtr(-4)); }   // PerMonitorV2
            catch (Exception) { }

            string providerDir = ArgValue(args, "--provider-dir", "");
            string settingsPath = ArgValue(args, "--settings", DefaultSettingsPath());
            bool takeMutex = !ContainsArg(args, "--no-mutex");

            if (ContainsArg(args, "--selftest"))
                return SelfTest(args);

            if (ContainsArg(args, "--wvtest"))
                return WvTest(args);

            if (takeMutex)
            {
                bool created;
                System.Threading.Mutex mutex = new System.Threading.Mutex(true, MutexName, out created);
                if (!created)
                {
                    // 单实例：把首实例 hwnd 报给 Python 后退出，绝不抢窗口
                    IntPtr first = FindWindow(null, HostTitle);
                    if (first != IntPtr.Zero) PostMessage(first, 0x8000, IntPtr.Zero, IntPtr.Zero);
                    ReportDup(first);
                    return 0;
                }
                GC.KeepAlive(mutex);
            }

            Log("host 启动 provider-dir=" + providerDir + " settings=" + settingsPath);

            var stdin = Console.OpenStandardInput();
            var stdout = Console.OpenStandardOutput();
            _pipe = new JsonPipe(stdin, stdout, Log);

            _settings = Settings.Load(settingsPath);
            string dataRoot = ResolveDataRoot(args);
            DataRoot = dataRoot;
            Log("数据目录：" + dataRoot);
            string profileRoot = Path.Combine(dataRoot, "profiles");
            string iconCache = Path.Combine(dataRoot, "icons");
            try
            {
                Directory.CreateDirectory(profileRoot);
                Directory.CreateDirectory(iconCache);
            }
            catch (Exception ex) { Log("创建缓存目录失败: " + ex.Message); }

            double scale = 1.0;
            string scaleArg = ArgValue(args, "--scale", "");
            if (!string.IsNullOrEmpty(scaleArg))
            {
                double parsed;
                if (double.TryParse(scaleArg, System.Globalization.NumberStyles.Float,
                        System.Globalization.CultureInfo.InvariantCulture, out parsed)) scale = parsed;
            }
            if (scale <= 0.25 || scale > 4.0) scale = 1.0;

            List<ProviderInfo> providers = ProviderLoader.LoadAll(providerDir, Log);
            Log("provider 数量: " + providers.Count);

            _form = new DockForm(scale, _settings, profileRoot, iconCache, Log);
            // 点击进入聊天的关键：WebView2 的点击落在它自己的子窗口上，
            // 只有消息过滤器能抢先把它改成"允许激活"，否则键盘焦点永远留在开始菜单搜索框
            Application.AddMessageFilter(new DockForm.ClickFilter(_form));
            Log("窗口已创建，开始挂 provider 图标");
            _form.LoadProviders(providers);
            Log("provider 图标已就绪");

            var pump = new Timer();
            pump.Interval = 20;
            pump.Tick += delegate
            {
                pump.Stop();
                bool keep;
                try { keep = PumpStdin(); }
                catch (Exception ex) { Log("stdin 循环异常: " + ex.Message); keep = true; }
                if (!keep)
                {
                    TryQuit();
                    return;
                }
                if (_form != null && !_form.IsDisposed) pump.Start();
            };
            StartStdinThread();

            // 关键改动（2026-12-11 实测）：**绝不能在 Application.Run 之前碰 Handle**。
            // 只要先 CreateControl/取 Handle，之后再建 WebView2 controller 就一律 0x8000FFFF；
            // 改成进消息循环之后（第一次 Tick）才建句柄并报 ready，就正常了。
            var boot = new Timer();
            boot.Interval = 60;
            boot.Tick += delegate
            {
                boot.Stop();
                long hostHwnd = _form.Handle.ToInt64();
                Log("句柄已建 hwnd=" + hostHwnd);
                _form.NotifyReady();
                var extra = new Dictionary<string, object>(StringComparer.Ordinal);
                extra["hwnd"] = hostHwnd;
                extra["webview"] = "";
                var ids = new List<object>();
                foreach (ProviderInfo info in providers) ids.Add(info.Id);
                extra["providers"] = ids;
                extra["scale"] = scale;
                _pipe.Send("ready", extra);
                Log("ready 已发送，开始消息循环");
                pump.Start();
            };
            boot.Start();

            string saved = _settings.Provider;
            if (saved.Length > 0)
            {
                ProviderInfo info = _form.FindProvider(saved);
                if (info != null)
                {
                    ProviderInfo clone = info.Clone();
                    clone.UrlTemplate = info.ResolveUrl(0);
                    _form.ActivateProvider(clone);
                }
            }
            // 用 Application.Run(_form)：实测"先 CreateControl 再 Application.Run() 空循环"的启动方式，
// WebView2 建 controller 一律 0x8000FFFF；换成带窗体跑消息循环就正常（自检 2026-12-11）。
            // 窗体在 DockForm.SetVisibleCore 里被压住，Run 不会真的把它显示出来。
            Application.Run(_form);
            Log("消息循环结束，开始收尾");
            try { _settings.Save(); } catch (Exception) { }
            try { if (_pipe != null) _pipe.Send("closed", null); } catch (Exception) { }
            // 不在这里等 WebView2 收摊，也不 Close 管道：这两步实测各能卡十秒以上。
            // 先把要写的东西写完，然后立刻强制结束本进程；浏览器子进程由运行时回收。
            try { if (_pipe != null) _pipe.Out.Flush(); } catch (Exception) { }
            Log("host 退出（强制结束）");
            Environment.Exit(0);
            return 0;
        }

        /// <summary>诊断用：在宿主进程里起一个最朴素的窗口 + WebView2，看是不是进程层面的问题。</summary>
        /// <summary>
        /// 诊断用：只做"无边框窗口 + WebView2 controller"，结果写文件后立刻退出。
        /// 用途：把"启动上下文有问题（例如被 CREATE_NO_WINDOW / 管道拉起）"和
        /// "我们自己的窗体代码有问题"彻底分开。
        /// </summary>
        static int WvTest(string[] args)
        {
            string logPath = ArgValue(args, "--wvlog", Path.Combine(Path.GetTempPath(), "wvtest_host.log"));
            StreamWriter w = null;
            try { w = new StreamWriter(logPath, false, new UTF8Encoding(false)); w.AutoFlush = true; }
            catch (Exception) { }
            Action<string> say = delegate (string m)
            {
                string line = DateTime.Now.ToString("HH:mm:ss.fff") + " " + m;
                try { if (w != null) w.WriteLine(line); }
                catch (Exception) { }
                // 日志文件本身写不出时（本机某些目录组合会静默失败），至少还能从 stderr 拿到
                try { Console.Error.WriteLine(line); Console.Error.Flush(); }
                catch (Exception) { }
            };

            say("wvtest 启动 有控制台=" + (GetConsoleWindow() != IntPtr.Zero));

            string userData = ArgValue(args, "--wvdata",
                Path.Combine(Path.GetTempPath(), "wvtest_host_data", "EBWebView"));
            try { Directory.CreateDirectory(userData); } catch (Exception ex) { say("建目录失败 " + ex.Message); }
            say("userData=" + userData);

            var form = new Form();
            form.FormBorderStyle = FormBorderStyle.None;
            form.ShowInTaskbar = false;
            form.StartPosition = FormStartPosition.Manual;
            form.Bounds = new System.Drawing.Rectangle(648, 310, 648, 730);
            form.TopMost = true;
            var panel = new Panel();
            panel.Dock = DockStyle.Fill;
            panel.BackColor = System.Drawing.Color.White;
            form.Controls.Add(panel);

            bool envDone = false, envOk = false, ctlDone = false, ctlOk = false;
            Microsoft.Web.WebView2.Core.CoreWebView2Environment env = null;
            Exception envError = null, ctlError = null;
            int ticks = 0;

            var timer = new Timer();
            timer.Interval = 800;
            timer.Tick += delegate
            {
                ticks++;
                if (ticks == 1)
                {
                    say("窗口 Visible=" + form.Visible + " formHwnd=" + form.Handle.ToInt64()
                        + " panelHwnd=" + panel.Handle.ToInt64());
                    try
                    {
                        Microsoft.Web.WebView2.Core.CoreWebView2Environment.CreateAsync(null, userData, null)
                            .ContinueWith(delegate (System.Threading.Tasks.Task<Microsoft.Web.WebView2.Core.CoreWebView2Environment> x)
                            {
                                form.BeginInvoke((Action)delegate
                                {
                                    if (x.IsFaulted || x.Result == null)
                                        envError = x.Exception != null ? x.Exception.GetBaseException() : new Exception("env 为 null");
                                    else { env = x.Result; envOk = true; }
                                    envDone = true;
                                });
                            });
                    }
                    catch (Exception ex) { envError = ex; envDone = true; }
                    return;
                }

                if (envDone && !envOk)
                {
                    say("环境失败: " + (envError != null ? envError.Message : "?"));
                    say("结果 FAIL(env)");
                    timer.Stop(); form.Close(); return;
                }

                if (envDone && !ctlDone)
                {
                    say("环境已建 " + env.BrowserVersionString);
                    try
                    {
                        env.CreateCoreWebView2ControllerAsync(panel.Handle)
                            .ContinueWith(delegate (System.Threading.Tasks.Task<Microsoft.Web.WebView2.Core.CoreWebView2Controller> x)
                            {
                                form.BeginInvoke((Action)delegate
                                {
                                    if (x.IsFaulted || x.Result == null)
                                        ctlError = x.Exception != null ? x.Exception.GetBaseException() : new Exception("controller 为 null");
                                    else ctlOk = true;
                                    ctlDone = true;
                                });
                            });
                    }
                    catch (Exception ex) { ctlError = ex; ctlDone = true; }
                    return;
                }

                if (ctlDone)
                {
                    if (ctlOk) { say("controller OK"); say("结果 OK"); }
                    else { say("controller 失败: " + (ctlError != null ? ctlError.Message : "?")); say("结果 FAIL(ctl)"); }
                    timer.Stop(); form.Close();
                    return;
                }

                if (ticks > 60)
                {
                    say("超时");
                    timer.Stop(); form.Close();
                }
            };

            form.Shown += delegate { timer.Start(); };
            Application.Run(form);
            say("wvtest 退出");
            try { if (w != null) w.Flush(); } catch (Exception) { }
            return 0;
        }

        static int SelfTest(string[] args)
        {
            string dataRoot = ResolveDataRoot(args);
            DataRoot = dataRoot;
            Log("=== selftest 开始 dataRoot=" + dataRoot + " ===");
            var form = new Form();
            form.FormBorderStyle = FormBorderStyle.None;
            form.StartPosition = FormStartPosition.Manual;
            form.Bounds = new System.Drawing.Rectangle(700, 320, 480, 480);
            form.TopMost = true;
            var wv = new Microsoft.Web.WebView2.WinForms.WebView2();
            wv.Dock = DockStyle.Fill;
            // 变体 B：不预先 CreateControl，直接 Application.Run(form)，弹出后再加 WebView2
            Log("selftest 准备完成");
            string ud = System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "NekoDockHost", "selftest", "EBWebView");
            try { System.IO.Directory.CreateDirectory(ud); } catch (Exception ex) { Log("selftest 建目录失败: " + ex.Message); }

            var kick = new Timer();
            _selftestKick = kick;
            kick.Interval = 3000;
            kick.Tick += delegate
            {
                kick.Stop();
                Log("selftest 窗口可见=" + (IsWindowVisiblePublic(form.Handle) ? "1" : "0") + "，开始加 WebView2");
                form.Controls.Add(wv);

                var envTask = Microsoft.Web.WebView2.Core.CoreWebView2Environment.CreateAsync(null, ud, null);
                Log("selftest CreateAsync 状态=" + envTask.Status);
                if (!envTask.IsCompleted) { Log("selftest 环境没同步完成，放弃"); return; }
                var env = envTask.Result;
                Log("selftest 环境 OK " + env.BrowserVersionString);
                try
                {
                    wv.EnsureCoreWebView2Async(env).ContinueWith(u =>
                    {
                        string msg = u.IsFaulted
                            ? "selftest Ensure(env) 失败: " + u.Exception.GetBaseException().Message
                            : "selftest Ensure(env) 成功";
                        try { form.BeginInvoke((Action)(() => Log(msg))); } catch (Exception) { }
                    });
                }
                catch (Exception ex)
                {
                    Log("selftest Ensure 抛异常: " + ex.GetType().Name + " " + ex.Message);
                }
            };
            kick.Start();
            var timer = new Timer();
            timer.Interval = 12000;
            timer.Tick += delegate { timer.Stop(); Log("=== selftest 结束 ==="); Application.Exit(); };
            timer.Start();
            // 变体 B：带窗体跑消息循环
            Application.Run(form);
            Environment.Exit(0);
            return 0;
        }

        [System.Runtime.InteropServices.DllImport("user32.dll")]
        static extern bool IsWindowVisiblePublicImpl(IntPtr hWnd);
        static bool IsWindowVisiblePublic(IntPtr h) { return IsWindowVisiblePublicImpl(h); }
        static Timer _selftestKick;

        /// <summary>
        /// 拿一个**能写**的数据根目录。
        ///
        /// 实测坑（2026-12-10）：这台机器上只要进程一进 WinForms 消息循环，
        /// 在 ``%LOCALAPPDATA%`` 下建目录就会被拒绝（UnauthorizedAccessException，
        /// 目录 ACL 明明是 FullControl；控制台程序和 PowerShell 都正常）。
        ///
        /// 另一个更狠的坑：**启动阶段的任何一次文件系统探测都可能卡十几秒到几十秒**
        /// （杀软在扫这个 exe）。所以顺序是：
        ///   1. 显式 ``--data-dir``（Python 侧保证建好），先看目录在不在，不再做写探测；
        ///   2. ``%LOCALAPPDATA%\\NekoDockHost``；
        ///   3. exe 同目录 ``data``；
        ///   4. 临时目录。
        /// 前两个只做"存在性"检查（很便宜），建目录失败就换下一个。
        /// </summary>
        static string ResolveDataRoot(string[] args)
        {
            var candidates = new System.Collections.Generic.List<string>();
            string explicitDir = ArgValue(args, "--data-dir", "");
            if (!string.IsNullOrEmpty(explicitDir))
            {
                if (Directory.Exists(explicitDir))
                {
                    Log("数据目录（显式）：" + explicitDir);
                    return explicitDir;
                }
                candidates.Add(explicitDir);
            }
            candidates.Add(Path.Combine(
                Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "NekoDockHost"));
            try
            {
                string exeDir = Path.GetDirectoryName(
                    System.Reflection.Assembly.GetExecutingAssembly().Location);
                if (!string.IsNullOrEmpty(exeDir)) candidates.Add(Path.Combine(exeDir, "data"));
            }
            catch (Exception) { }
            foreach (string candidate in candidates)
            {
                if (string.IsNullOrEmpty(candidate)) continue;
                try
                {
                    Directory.CreateDirectory(candidate);
                    Log("数据目录：" + candidate);
                    return candidate;
                }
                catch (Exception ex)
                {
                    Log("数据目录不可写，跳过 " + candidate + "：" + ex.Message);
                }
            }
            Log("没有可写的数据目录，退回临时目录");
            return Path.Combine(Path.GetTempPath(), "NekoDockHost");
        }

        static string DefaultSettingsPath()
        {
            return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                "NekoDockHost", "settings.json");
        }

        static void ReportDup(IntPtr first)
        {
            try
            {
                var extra = new Dictionary<string, object>(StringComparer.Ordinal);
                extra["hwnd"] = first.ToInt64();
                Console.Out.WriteLine(Json.Line(WithEvt("dup_instance", extra)));
                Console.Out.Flush();
            }
            catch (Exception) { }
        }

        static Dictionary<string, object> WithEvt(string evt, Dictionary<string, object> extra)
        {
            var payload = new Dictionary<string, object>(StringComparer.Ordinal);
            payload["evt"] = evt;
            if (extra != null)
            {
                foreach (KeyValuePair<string, object> kv in extra) payload[kv.Key] = kv.Value;
            }
            return payload;
        }

        /// <summary>
        /// 读命令并执行；返回 false 表示要退出（EOF 或 quit）。
        ///
        /// **不能用 Peek()/阻塞 ReadLine**：Python 那边是一个常开的管道，没有数据时
        /// ReadLine 会一直阻塞，整个轮询就卡死在这里（实测 hide 命令要等 25 秒才生效）。
        /// 这里改用后台读线程 + 队列，UI 线程只做非阻塞的 TryDequeue。
        /// </summary>
        static readonly System.Collections.Generic.Queue<string> Pending =
            new System.Collections.Generic.Queue<string>();
        static volatile bool _stdinClosed;

        static void StartStdinThread()
        {
            var reader = _pipe.Reader;
            var worker = new System.Threading.Thread(delegate ()
            {
                try
                {
                    string line;
                    while ((line = reader.ReadLine()) != null)
                    {
                        lock (Pending) Pending.Enqueue(line);
                    }
                }
                catch (Exception ex)
                {
                    Log("stdin 读取失败（Python 可能已退出）: " + ex.Message);
                }
                finally
                {
                    _stdinClosed = true;
                }
            });
            worker.IsBackground = true;
            worker.Name = "host-stdin";
            worker.Start();
        }

        static bool PumpStdin()
        {
            if (_pipe == null) return true;
            for (int i = 0; i < 8; i++)
            {
                string line = null;
                lock (Pending)
                {
                    if (Pending.Count > 0) line = Pending.Dequeue();
                }
                if (line == null)
                {
                    // 队列空：Python 已经关了管道就退出，否则下一 tick 再看
                    return !_stdinClosed;
                }
                if (line.Length == 0) continue;
                if (!HandleCommand(line)) return false;
            }
            return !_stdinClosed;
        }

        static bool HandleCommand(string line)
        {
            Dictionary<string, object> cmdData;
            try { cmdData = Json.Parse(line); }
            catch (Exception ex)
            {
                Log("坏 JSON（忽略）: " + ex.Message);
                return true;
            }
            if (cmdData == null) return true;
            string cmd = Json.Str(cmdData, "cmd");
            switch (cmd)
            {
                case "show":
                    _form.ShowNoActivate();
                    return true;
                case "hide":
                    _form.HideToDock();
                    return true;
                case "move":
                    _form.MoveTo(Json.Int(cmdData, "x", 648), Json.Int(cmdData, "y", 310),
                        Json.Int(cmdData, "w", _settings.Width), Json.Int(cmdData, "h", _settings.Height));
                    return true;
                case "theme":
                    _form.ApplyTheme(Json.Bool(cmdData, "dark", true));
                    return true;
                case "select_provider":
                    _form.SelectById(Json.Str(cmdData, "id"), Json.Int(cmdData, "port", 0));
                    return true;
                case "zoom":
                    _form.ApplyZoom(Json.Double(cmdData, "factor", 1.0));
                    return true;
                case "reload":
                    _form.ReloadCurrent();
                    return true;
                case "quit":
                    return false;
                default:
                    Log("未知命令: " + cmd);
                    return true;
            }
        }

        static void TryQuit()
        {
            try
            {
                if (_form != null && !_form.IsDisposed)
                    _form.BeginInvoke(new Action(delegate { _form.CloseForQuit(); }));
            }
            catch (Exception) { }
        }

        public static void OnNavDone(string id, string title)
        {
            var extra = new Dictionary<string, object>(StringComparer.Ordinal);
            extra["id"] = id ?? "";
            extra["title"] = title ?? "";
            if (_pipe != null) _pipe.Send("nav_done", extra);
        }

        public static void OnPermission(string id, string kind)
        {
            var extra = new Dictionary<string, object>(StringComparer.Ordinal);
            extra["id"] = id ?? "";
            extra["kind"] = kind ?? "";
            if (_pipe != null) _pipe.Send("permission", extra);
        }

        public static void OnCrashed(string why)
        {
            var extra = new Dictionary<string, object>(StringComparer.Ordinal);
            extra["why"] = why ?? "";
            if (_pipe != null) _pipe.Send("crashed", extra);
        }

        public static void OnProviderSelected(string id)
        {
            if (_settings != null)
            {
                string value = id ?? "";
                if (_settings.Provider != value)
                {
                    _settings.Provider = value;
                    _settings.Save();
                }
            }
            var extra = new Dictionary<string, object>(StringComparer.Ordinal);
            extra["id"] = id ?? "";
            if (_pipe != null) _pipe.Send("provider_selected", extra);
        }

        public static void SetHostTitle(IntPtr hwnd)
        {
            try { SetWindowText(hwnd, HostTitle); } catch (Exception) { }
        }

        public static void PressWindowsKey()
        {
            try
            {
                keybd_event(VK_LWIN, 0, 0, UIntPtr.Zero);
                keybd_event(VK_LWIN, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
            }
            catch (Exception) { }
        }

        public static void Log(string message)
        {
            // host 是 winexe：stderr 没人读就丢弃。所以日志只写文件，
            // 位置放在"当前可写的数据目录"里（见 ResolveDataRoot）。
            try
            {
                string dir = string.IsNullOrEmpty(DataRoot) ? Path.GetTempPath() : DataRoot;
                Directory.CreateDirectory(dir);
                string path = Path.Combine(dir, "host.log");
                if (File.Exists(path) && new FileInfo(path).Length > 1024 * 1024)
                    File.Delete(path);
                File.AppendAllText(path,
                    DateTime.Now.ToString("HH:mm:ss.fff") + " " + message + Environment.NewLine);
            }
            catch (Exception) { }
        }

        public static string DataRoot = "";

        static string ArgValue(string[] args, string name, string fallback)
        {
            for (int i = 0; i < args.Length - 1; i++)
            {
                if (string.Equals(args[i], name, StringComparison.OrdinalIgnoreCase)) return args[i + 1];
            }
            return fallback;
        }

        static bool ContainsArg(string[] args, string name)
        {
            foreach (string a in args)
            {
                if (string.Equals(a, name, StringComparison.OrdinalIgnoreCase)) return true;
            }
            return false;
        }
    }
}
