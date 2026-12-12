using System;
using System.Collections.Generic;
using System.Drawing;
using System.Drawing.Drawing2D;
using System.IO;
using System.Text;
using System.Windows.Forms;

namespace NekoDockHost
{
    /// <summary>
    /// 多 AI 切换器（施工单 §6）：左侧 48px 竖条，Win10 磁贴风格。
    ///
    /// - 每个 provider 一个 32×32 图标；选中项底色 #00000014 + 左侧 2px 高亮竖条；
    /// - 切换：点图标 / Ctrl+Tab 循环 / Ctrl+1..9 直达；
    /// - 记住上次选中：写 settings.json 的 provider 字段。
    ///
    /// 图标一律先复制到 %LOCALAPPDATA%\NekoDockHost\icons（纯 ASCII）再加载——
    /// 仓库路径含中文，直接交给 GDI+ / Chromium 会出问题（v1 踩过）。
    /// </summary>
    public sealed class Switcher
    {
        public const int BarWidth = 48;
        public const int IconSize = 32;

        readonly Panel _bar;
        readonly Dictionary<string, ProviderButton> _buttons = new Dictionary<string, ProviderButton>(StringComparer.OrdinalIgnoreCase);
        readonly List<ProviderInfo> _providers = new List<ProviderInfo>();
        readonly Dictionary<string, Bitmap> _iconCache = new Dictionary<string, Bitmap>(StringComparer.OrdinalIgnoreCase);
        readonly string _iconCacheDir;
        readonly Action<string> _log;
        readonly Action<int> _onPick;
        readonly PictureBox _logo;
        readonly ToolTip _tip;

        double _scale;
        bool _dark = true;
        string _selectedId = "";

        public Switcher(Panel bar, string iconCacheDir, double scale, bool dark,
                        Action<int> onPick, Action<string> log, ToolTip tip)
        {
            _bar = bar;
            _iconCacheDir = iconCacheDir;
            _scale = scale <= 0 ? 1.0 : scale;
            _dark = dark;
            _onPick = onPick;
            _log = log;
            _tip = tip;

            _logo = new PictureBox();
            _logo.SizeMode = PictureBoxSizeMode.CenterImage;
            _logo.BackColor = Color.Transparent;
            _logo.Cursor = Cursors.Hand;
            _logo.Image = DrawWindowsLogo();
            _logo.Click += delegate { Program.PressWindowsKey(); };
            _tip.SetToolTip(_logo, "打开开始菜单");
        }

        public string SelectedId { get { return _selectedId; } }

        /// <summary>重排：Logo 占一格，往下每个 provider 一格。</summary>
        public void SetProviders(List<ProviderInfo> providers)
        {
            _providers.Clear();
            _providers.AddRange(providers);
            foreach (ProviderButton b in _buttons.Values) b.Dispose();
            _buttons.Clear();
            _bar.Controls.Clear();
            _bar.Controls.Add(_logo);

            int slot = SlotSize();
            _logo.Location = new Point(0, 0);
            _logo.Size = new Size(slot, slot);

            int top = slot;
            foreach (ProviderInfo p in _providers)
            {
                var button = new ProviderButton();
                button.Tag = p;
                button.Location = new Point(0, top);
                button.Size = new Size(slot, slot);
                button.BackColor = Color.Transparent;
                button.Cursor = Cursors.Hand;
                button.Image = LoadIcon(p);
                button.SizeMode = PictureBoxSizeMode.CenterImage;
                button.HoveredChanged += delegate { _bar.Invalidate(); };
                ProviderInfo captured = p;
                button.Click += delegate { Pick(_providers.IndexOf(captured)); };
                _tip.SetToolTip(button, p.Name);
                _bar.Controls.Add(button);
                _buttons[p.Id] = button;
                top += slot;
            }
            _bar.Invalidate();
        }

        public void SetDark(bool dark)
        {
            _dark = dark;
            _logo.Image = DrawWindowsLogo();
            _bar.Invalidate();
        }

        public void Select(string id)
        {
            _selectedId = id ?? "";
            _bar.Invalidate();
        }

        public void Pick(int index)
        {
            if (index < 0 || index >= _providers.Count) return;
            if (_onPick != null) _onPick(index);
        }

        public void Cycle(int delta)
        {
            if (_providers.Count == 0) return;
            int current = 0;
            for (int i = 0; i < _providers.Count; i++)
            {
                if (string.Equals(_providers[i].Id, _selectedId, StringComparison.OrdinalIgnoreCase))
                {
                    current = i;
                    break;
                }
            }
            int next = (current + delta) % _providers.Count;
            if (next < 0) next += _providers.Count;
            Pick(next);
        }

        public void PickNumber(int number)
        {
            if (number >= 1 && number <= _providers.Count) Pick(number - 1);
        }

        /// <summary>竖条自绘：底色 + 选中高亮 + 2px 竖条 + 右侧分隔线。</summary>
        public void Paint(Graphics g, Rectangle bounds)
        {
            Color background = ColorTranslator.FromHtml(_dark ? "#1F1F1F" : "#F2F2F2");
            Color divider = ColorTranslator.FromHtml(_dark ? "#2E2E2E" : "#E0E0E0");
            Color selected = Color.FromArgb(0x14, 0, 0, 0);
            Color hover = Color.FromArgb(0x0E, 0, 0, 0);
            Color accent = ColorTranslator.FromHtml("#0078D7");

            using (SolidBrush b = new SolidBrush(background)) g.FillRectangle(b, bounds);
            int slot = SlotSize();
            int index = 0;
            foreach (ProviderInfo p in _providers)
            {
                int y = slot * (index + 1);
                bool isSelected = string.Equals(p.Id, _selectedId, StringComparison.OrdinalIgnoreCase);
                ProviderButton button;
                bool isHover = _buttons.TryGetValue(p.Id, out button) && button.HoveredNow;
                if (isSelected || isHover)
                {
                    using (SolidBrush sb = new SolidBrush(isSelected ? selected : hover))
                        g.FillRectangle(sb, 0, y, _bar.Width - 1, slot - 1);
                }
                if (isSelected)
                {
                    using (SolidBrush ab = new SolidBrush(accent))
                        g.FillRectangle(ab, 0, y + 6, 2, slot - 12);
                }
                index++;
            }
            using (Pen pen = new Pen(divider, 1))
                g.DrawLine(pen, _bar.Width - 1, 0, _bar.Width - 1, bounds.Height);
        }

        int SlotSize()
        {
            return (int)Math.Round(BarWidth * _scale);
        }

        Bitmap LoadIcon(ProviderInfo provider)
        {
            string key = provider.Id + "|" + provider.IconPath;
            Bitmap cached;
            if (_iconCache.TryGetValue(key, out cached) && cached != null) return cached;

            int size = (int)Math.Round(IconSize * _scale);
            string extension = provider.IconPath.EndsWith(".jpg", StringComparison.OrdinalIgnoreCase)
                || provider.IconPath.EndsWith(".jpeg", StringComparison.OrdinalIgnoreCase) ? ".jpg" : ".png";
            string cacheFile = Path.Combine(_iconCacheDir, Sanitize(provider.Id) + extension);
            try
            {
                if (!File.Exists(provider.IconPath))
                    return Remember(key, DrawPlaceholder(provider.Name, size));
                Directory.CreateDirectory(_iconCacheDir);
                if (!File.Exists(cacheFile)
                    || File.GetLastWriteTimeUtc(cacheFile) < File.GetLastWriteTimeUtc(provider.IconPath))
                {
                    File.Copy(provider.IconPath, cacheFile, true);
                }
                using (var stream = new FileStream(cacheFile, FileMode.Open, FileAccess.Read, FileShare.ReadWrite))
                using (Image src = Image.FromStream(stream))
                {
                    var scaled = new Bitmap(size, size);
                    using (Graphics g = Graphics.FromImage(scaled))
                    {
                        g.SmoothingMode = SmoothingMode.AntiAlias;
                        g.InterpolationMode = InterpolationMode.HighQualityBicubic;
                        g.DrawImage(src, 0, 0, size, size);
                    }
                    return Remember(key, scaled);
                }
            }
            catch (Exception ex)
            {
                _log("图标加载失败 " + provider.IconPath + ": " + ex.Message);
                return Remember(key, DrawPlaceholder(provider.Name, size));
            }
        }

        Bitmap Remember(string key, Bitmap bitmap)
        {
            _iconCache[key] = bitmap;
            return bitmap;
        }

        static Bitmap DrawPlaceholder(string name, int size)
        {
            var bmp = new Bitmap(size, size);
            using (Graphics g = Graphics.FromImage(bmp))
            {
                g.Clear(Color.Transparent);
                g.SmoothingMode = SmoothingMode.AntiAlias;
                using (SolidBrush b = new SolidBrush(ColorTranslator.FromHtml("#0078D7")))
                    g.FillEllipse(b, 0, 0, size - 1, size - 1);
                string letter = string.IsNullOrEmpty(name) ? "?" : name.Substring(0, 1);
                using (Font f = new Font("Microsoft YaHei UI", Math.Max(9f, size * 0.4f), FontStyle.Bold))
                using (SolidBrush w = new SolidBrush(Color.White))
                {
                    SizeF measured = g.MeasureString(letter, f);
                    g.DrawString(letter, f, w, (size - measured.Width) / 2f, (size - measured.Height) / 2f);
                }
            }
            return bmp;
        }

        Bitmap DrawWindowsLogo()
        {
            int size = SlotSize();
            var bmp = new Bitmap(size, size);
            using (Graphics g = Graphics.FromImage(bmp))
            {
                g.Clear(Color.Transparent);
                Color fg = ColorTranslator.FromHtml(_dark ? "#E6E6E6" : "#1F1F1F");
                using (SolidBrush b = new SolidBrush(fg))
                {
                    int cell = (int)Math.Round(size * 0.22);
                    int gap = Math.Max(1, (int)Math.Round(size * 0.04));
                    int total = cell * 2 + gap;
                    int x = (size - total) / 2;
                    int y = (size - total) / 2;
                    g.FillRectangle(b, x, y, cell, cell);
                    g.FillRectangle(b, x + cell + gap, y, cell, cell);
                    g.FillRectangle(b, x, y + cell + gap, cell, cell);
                    g.FillRectangle(b, x + cell + gap, y + cell + gap, cell, cell);
                }
            }
            return bmp;
        }

        static string Sanitize(string id)
        {
            var sb = new StringBuilder();
            foreach (char c in (id ?? ""))
                sb.Append(char.IsLetterOrDigit(c) || c == '_' || c == '-' ? c : '_');
            return sb.Length > 0 ? sb.ToString() : "default";
        }

        /// <summary>带 HoveredNow 的按钮：悬停底色由 Switcher 统一画在 Panel 上。</summary>
        sealed class ProviderButton : PictureBox
        {
            public bool HoveredNow;
            public event EventHandler HoveredChanged;

            protected override void OnMouseEnter(EventArgs e)
            {
                base.OnMouseEnter(e);
                HoveredNow = true;
                EventHandler handler = HoveredChanged;
                if (handler != null) handler(this, EventArgs.Empty);
            }

            protected override void OnMouseLeave(EventArgs e)
            {
                base.OnMouseLeave(e);
                HoveredNow = false;
                EventHandler handler = HoveredChanged;
                if (handler != null) handler(this, EventArgs.Empty);
            }
        }
    }
}
