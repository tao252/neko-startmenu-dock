using System;
using System.Collections.Generic;
using System.IO;
using System.Text;

namespace NekoDockHost
{
    /// <summary>
    /// host 自己的小设置：选中项、缩放、尺寸。
    ///
    /// 只写自己的 settings.json（红线：不写系统注册表、不装服务）。读坏了就回默认值，
    /// 绝不因为一个坏文件让宿主起不来。
    /// </summary>
    public sealed class Settings
    {
        public string Provider = "";
        public double Zoom = 1.0;
        public int Width = 648;
        public int Height = 730;

        readonly string _path;

        public Settings(string path)
        {
            _path = path;
        }

        public string Path { get { return _path; } }

        public static Settings Load(string path)
        {
            var settings = new Settings(path);
            try
            {
                if (!string.IsNullOrEmpty(path) && File.Exists(path))
                {
                    Dictionary<string, object> root = Json.Parse(File.ReadAllText(path, Encoding.UTF8));
                    settings.Provider = Json.Str(root, "provider", "");
                    settings.Zoom = Json.Double(root, "zoom", 1.0);
                    settings.Width = Json.Int(root, "width", 648);
                    settings.Height = Json.Int(root, "height", 730);
                }
            }
            catch (Exception ex)
            {
                // 坏文件不致命：用默认值继续，下次保存会覆盖
                Console.Error.WriteLine("settings 读取失败: " + ex.Message);
            }
            if (settings.Width < 320) settings.Width = 648;
            if (settings.Height < 320) settings.Height = 730;
            if (settings.Zoom < 0.5 || settings.Zoom > 2.0) settings.Zoom = 1.0;
            return settings;
        }

        public void Save()
        {
            if (string.IsNullOrEmpty(_path)) return;
            try
            {
                string dir = System.IO.Path.GetDirectoryName(_path);
                if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
                var root = new Dictionary<string, object>(StringComparer.Ordinal);
                root["provider"] = Provider ?? "";
                root["zoom"] = Zoom;
                root["width"] = Width;
                root["height"] = Height;
                string tmp = _path + ".tmp";
                File.WriteAllText(tmp, Json.Line(root), new UTF8Encoding(false));
                File.Copy(tmp, _path, true);
                File.Delete(tmp);
            }
            catch (Exception ex)
            {
                Console.Error.WriteLine("settings 保存失败: " + ex.Message);
            }
        }
    }
}
