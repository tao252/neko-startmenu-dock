using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;

namespace NekoDockHost
{
    /// <summary>
    /// 官方客户端窗口的临时让位（2026-12-12）。
    ///
    /// 背景：客户端重启后，它的主窗口标题从 "YUI Terminal - Project N.E.K.O."
    /// 变成了 "Project N.E.K.O."，原来按标题找窗口的隐藏逻辑全部失效，
    /// 结果坞面板里一只猫、桌面上官方还有一只猫，变成"两个猫娘"。
    ///
    /// 这里改成不看标题、只看进程：坞面板显示期间，把这个进程所有可见的
    /// 顶层窗口都临时藏起来；坞面板收起时原样放回。桌宠本身没有任何修改，
    /// 只是"坞打开的那几秒让位"。
    /// </summary>
    internal static class ClientWindows
    {
        const int SW_HIDE = 0;
        const int SW_SHOWNOACTIVATE = 4;

        delegate bool EnumProc(IntPtr hwnd, IntPtr lParam);

        [DllImport("user32.dll")]
        static extern bool EnumWindows(EnumProc cb, IntPtr lParam);

        [DllImport("user32.dll")]
        static extern int GetWindowThreadProcessId(IntPtr hwnd, out int pid);

        [DllImport("user32.dll")]
        static extern bool IsWindowVisible(IntPtr hwnd);

        [DllImport("user32.dll")]
        static extern bool IsWindow(IntPtr hwnd);

        [DllImport("user32.dll")]
        static extern bool ShowWindow(IntPtr hwnd, int cmd);

        [DllImport("user32.dll")]
        static extern IntPtr GetWindow(IntPtr hwnd, uint cmd);

        [DllImport("user32.dll")]
        static extern IntPtr GetAncestor(IntPtr hwnd, uint flags);

        const uint GW_OWNER = 4;
        const uint GA_ROOT = 2;

        /// <summary>被我们藏起来的窗口，收起面板时按这个表恢复。</summary>
        static readonly List<IntPtr> _hidden = new List<IntPtr>();
        static readonly object _gate = new object();

        /// <summary>默认匹配的进程名（不带 .exe）。</summary>
        public const string DefaultProcessName = "N.E.K.O";

        /// <summary>把官方客户端所有可见顶层窗口藏起来（我们自己的窗口除外）。</summary>
        public static int HideAll(string processName, IntPtr ownHwnd, Action<string> log)
        {
            HashSet<int> pids = PidsOf(processName);
            if (pids.Count == 0) return 0;

            int count = 0;
            EnumWindows(delegate (IntPtr hwnd, IntPtr lParam)
            {
                try
                {
                    int pid;
                    GetWindowThreadProcessId(hwnd, out pid);
                    if (!pids.Contains(pid)) return true;
                    if (hwnd == ownHwnd) return true;
                    // 只处理顶层窗口：有 owner 的窗口跳过，否则会把客户端自己的子窗/弹出窗搞乱
                    if (GetWindow(hwnd, GW_OWNER) != IntPtr.Zero) return true;
                    if (GetAncestor(hwnd, GA_ROOT) != hwnd) return true;
                    if (!IsWindowVisible(hwnd)) return true;
                    ShowWindow(hwnd, SW_HIDE);
                    lock (_gate)
                    {
                        if (!_hidden.Contains(hwnd)) _hidden.Add(hwnd);
                    }
                    count++;
                }
                catch (Exception) { }
                return true;
            }, IntPtr.Zero);

            if (count > 0 && log != null) log("官方客户端窗口已让位: " + count + " 个");
            return count;
        }

        /// <summary>把之前藏起来的窗口原样放回（不抢焦点）。</summary>
        public static int RestoreAll(Action<string> log)
        {
            int count = 0;
            lock (_gate)
            {
                foreach (IntPtr hwnd in _hidden)
                {
                    try
                    {
                        if (IsWindow(hwnd))
                        {
                            ShowWindow(hwnd, SW_SHOWNOACTIVATE);
                            count++;
                        }
                    }
                    catch (Exception) { }
                }
                _hidden.Clear();
            }
            if (count > 0 && log != null) log("官方客户端窗口已恢复: " + count + " 个");
            return count;
        }

        static HashSet<int> PidsOf(string processName)
        {
            var set = new HashSet<int>();
            try
            {
                foreach (Process p in Process.GetProcessesByName(processName))
                {
                    try { set.Add(p.Id); } catch (Exception) { }
                }
            }
            catch (Exception) { }
            return set;
        }
    }
}