using System;
using System.Collections.Generic;
using System.IO;
using System.Text;

namespace NekoDockHost
{
    /// <summary>
    /// 一个 provider 的描述（providers/&lt;id&gt;/manifest.json，施工单 §7）。
    /// 只认列出的字段，多写的键忽略——后期加 AI 只要新建目录，不改代码。
    /// </summary>
    public sealed class ProviderInfo
    {
        public string Id = "";
        public string Name = "";
        public string IconPath = "";
        public string UrlTemplate = "";
        public string UserData = "";
        public double Zoom = 1.0;
        public string InjectCssPath = "";
        public string InjectJsPath = "";
        public bool AllowMic = false;
        public bool AllowCamera = false;
        public bool HideOfficialWindow = false;
        public string Requires = "";
        public string Dir = "";

        public ProviderInfo Clone()
        {
            return (ProviderInfo)MemberwiseClone();
        }

        /// <summary>URL 里的 {port} 换成真实端口；没有占位符就当静态地址。</summary>
        public string ResolveUrl(int port)
        {
            if (string.IsNullOrEmpty(UrlTemplate)) return "about:blank";
            int value = port > 0 ? port : 48911;
            return UrlTemplate.Replace("{port}", value.ToString(System.Globalization.CultureInfo.InvariantCulture));
        }
    }

    /// <summary>
    /// 从 providers 目录读 manifest。读不了的目录直接跳过并记日志，
    /// 绝不让一个坏 manifest 把宿主拖死。
    /// </summary>
    public static class ProviderLoader
    {
        public static List<ProviderInfo> LoadAll(string providerDir, Action<string> log)
        {
            var list = new List<ProviderInfo>();
            if (string.IsNullOrEmpty(providerDir) || !Directory.Exists(providerDir))
            {
                log("provider 目录不存在: " + providerDir);
                return list;
            }
            foreach (string dir in Directory.GetDirectories(providerDir))
            {
                string manifest = Path.Combine(dir, "manifest.json");
                if (!File.Exists(manifest)) continue;
                try
                {
                    list.Add(Parse(manifest, dir));
                }
                catch (Exception ex)
                {
                    log("provider 解析失败 " + manifest + ": " + ex.Message);
                }
            }
            list.Sort(delegate (ProviderInfo a, ProviderInfo b)
            {
                return string.CompareOrdinal(a.Id, b.Id);
            });
            return list;
        }

        public static ProviderInfo Parse(string manifestPath, string dir)
        {
            Dictionary<string, object> root = Json.Parse(File.ReadAllText(manifestPath, Encoding.UTF8));
            var info = new ProviderInfo();
            info.Dir = dir;
            info.Id = Json.Str(root, "id", Path.GetFileName(dir));
            info.Name = Json.Str(root, "name", info.Id);
            info.UrlTemplate = Json.Str(root, "url", "");
            info.UserData = Json.Str(root, "user_data", info.Id);
            info.Requires = Json.Str(root, "requires", "");
            info.Zoom = Json.Double(root, "zoom", 1.0);
            info.IconPath = Combine(dir, Json.Str(root, "icon", "icon.png"));
            info.InjectCssPath = Combine(dir, Json.Str(root, "inject_css", ""));
            info.InjectJsPath = Combine(dir, Json.Str(root, "inject_js", ""));
            info.HideOfficialWindow = Json.Bool(root, "hide_official_window", false);
            object permissions;
            if (root.TryGetValue("permissions", out permissions))
            {
                var map = permissions as Dictionary<string, object>;
                if (map != null)
                {
                    info.AllowMic = Json.Bool(map, "media_stream_mic", false);
                    info.AllowCamera = Json.Bool(map, "media_stream_camera", false);
                }
            }
            if (string.IsNullOrEmpty(info.Id) || string.IsNullOrEmpty(info.UrlTemplate))
                throw new InvalidDataException("manifest 缺 id 或 url");
            return info;
        }

        static string Combine(string dir, string name)
        {
            if (string.IsNullOrEmpty(name)) return "";
            return Path.IsPathRooted(name) ? name : Path.Combine(dir, name);
        }
    }
}
