using System;
using System.Collections.Generic;
using System.IO;
using System.Text;

namespace NekoDockHost
{
    /// <summary>
    /// 与 Python 主进程的 stdio 通道：一行一个 JSON，UTF-8，写完立刻 flush（施工单 §4）。
    ///
    /// 用 Win32 句柄直接包 StreamReader/StreamWriter，不走 Console.In/Out——winexe 没有
    /// 控制台，只有在被重定向时才有效，直接拿句柄更稳。
    /// </summary>
    public sealed class JsonPipe
    {
        readonly StreamWriter _out;
        readonly StreamReader _in;
        readonly object _lock = new object();
        readonly Action<string> _log;

        public JsonPipe(Stream stdin, Stream stdout, Action<string> log)
        {
            _log = log;
            _in = new StreamReader(stdin, new UTF8Encoding(false), false, 64 * 1024);
            _out = new StreamWriter(stdout, new UTF8Encoding(false), 64 * 1024);
            _out.AutoFlush = true;
        }

        public StreamReader Reader { get { return _in; } }

        /// <summary>下行流（只给退出前"把已写内容刷出去"用）。</summary>
        public StreamWriter Out { get { return _out; } }

        public bool Send(string evt, Dictionary<string, object> extra)
        {
            var payload = new Dictionary<string, object>(StringComparer.Ordinal);
            payload["evt"] = evt ?? "";
            if (extra != null)
            {
                foreach (KeyValuePair<string, object> kv in extra) payload[kv.Key] = kv.Value;
            }
            string line = Json.Line(payload);
            lock (_lock)
            {
                try
                {
                    if (line.Length > 8000) _log("上行 JSON 超过 8KB（" + line.Length + " 字符）");
                    _out.WriteLine(line);
                    return true;
                }
                catch (Exception ex)
                {
                    _log("上行写入失败: " + ex.Message);
                    return false;
                }
            }
        }

        public void Close()
        {
            try { _out.Flush(); } catch (Exception) { }
            try { _out.Dispose(); } catch (Exception) { }
        }
    }
}
