using System;
using System.Collections;
using System.Collections.Generic;
using System.Globalization;
using System.Text;

namespace NekoDockHost
{
    /// <summary>
    /// 极简 JSON：只够 stdio 协议用（每行一个扁平对象，值可能是 string / number /
    /// bool / null / 数组）。不引第三方库，也不用 System.Text.Json——4.8 的 csc
    /// 不认它（那是 .NET Core 的）。
    ///
    /// 写：Json.Line(new Dictionary&lt;string, object&gt;{ ... }) 直接产出待发送的一行；
    /// 读：Json.Parse(line) 得到 Dictionary&lt;string, object&gt;。
    /// </summary>
    public static class Json
    {
        public static Dictionary<string, object> Parse(string text)
        {
            int index = 0;
            SkipWhitespace(text, ref index);
            Dictionary<string, object> result = ParseObject(text, ref index);
            SkipWhitespace(text, ref index);
            return result;
        }

        public static string Line(Dictionary<string, object> payload)
        {
            var sb = new StringBuilder();
            WriteValue(sb, payload);
            return sb.ToString();
        }

        public static string Str(Dictionary<string, object> data, string key, string fallback = "")
        {
            if (data == null) return fallback;
            object value;
            if (!data.TryGetValue(key, out value) || value == null) return fallback;
            if (value is string) return (string)value;
            if (value is bool) return ((bool)value) ? "true" : "false";
            return Convert.ToString(value, CultureInfo.InvariantCulture);
        }

        public static int Int(Dictionary<string, object> data, string key, int fallback = 0)
        {
            if (data == null) return fallback;
            object value;
            if (!data.TryGetValue(key, out value) || value == null) return fallback;
            try { return Convert.ToInt32(value, CultureInfo.InvariantCulture); }
            catch (Exception) { return fallback; }
        }

        public static double Double(Dictionary<string, object> data, string key, double fallback = 0.0)
        {
            if (data == null) return fallback;
            object value;
            if (!data.TryGetValue(key, out value) || value == null) return fallback;
            try { return Convert.ToDouble(value, CultureInfo.InvariantCulture); }
            catch (Exception) { return fallback; }
        }

        public static bool Bool(Dictionary<string, object> data, string key, bool fallback = false)
        {
            if (data == null) return fallback;
            object value;
            if (!data.TryGetValue(key, out value) || value == null) return fallback;
            if (value is bool) return (bool)value;
            string text = Convert.ToString(value, CultureInfo.InvariantCulture);
            if (text == null) return fallback;
            text = text.Trim().ToLowerInvariant();
            return text == "true" || text == "1" || text == "yes" || text == "dark";
        }

        static void WriteValue(StringBuilder sb, object value)
        {
            if (value == null) { sb.Append("null"); return; }
            if (value is string) { WriteString(sb, (string)value); return; }
            if (value is bool) { sb.Append(((bool)value) ? "true" : "false"); return; }
            if (value is int || value is long) { sb.Append(Convert.ToString(value, CultureInfo.InvariantCulture)); return; }
            if (value is double || value is float)
            {
                sb.Append(Convert.ToDouble(value, CultureInfo.InvariantCulture)
                          .ToString("R", CultureInfo.InvariantCulture));
                return;
            }
            var map = value as IDictionary<string, object>;
            if (map != null)
            {
                sb.Append('{');
                bool first = true;
                foreach (KeyValuePair<string, object> kv in map)
                {
                    if (!first) sb.Append(',');
                    first = false;
                    WriteString(sb, kv.Key);
                    sb.Append(':');
                    WriteValue(sb, kv.Value);
                }
                sb.Append('}');
                return;
            }
            var list = value as IEnumerable;
            if (list != null)
            {
                sb.Append('[');
                bool first = true;
                foreach (object item in list)
                {
                    if (!first) sb.Append(',');
                    first = false;
                    WriteValue(sb, item);
                }
                sb.Append(']');
                return;
            }
            WriteString(sb, Convert.ToString(value, CultureInfo.InvariantCulture));
        }

        public static void WriteString(StringBuilder sb, string value)
        {
            sb.Append('"');
            if (value != null)
            {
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
            }
            sb.Append('"');
        }

        static void SkipWhitespace(string text, ref int index)
        {
            while (index < text.Length && char.IsWhiteSpace(text[index])) index++;
        }

        static Dictionary<string, object> ParseObject(string text, ref int index)
        {
            var result = new Dictionary<string, object>(StringComparer.Ordinal);
            if (index >= text.Length || text[index] != '{') throw new FormatException("期望 '{'");
            index++;
            SkipWhitespace(text, ref index);
            if (index < text.Length && text[index] == '}') { index++; return result; }
            while (true)
            {
                SkipWhitespace(text, ref index);
                string key = ParseString(text, ref index);
                SkipWhitespace(text, ref index);
                if (index >= text.Length || text[index] != ':') throw new FormatException("期望 ':'");
                index++;
                SkipWhitespace(text, ref index);
                result[key] = ParseValue(text, ref index);
                SkipWhitespace(text, ref index);
                if (index < text.Length && text[index] == ',') { index++; continue; }
                if (index < text.Length && text[index] == '}') { index++; return result; }
                throw new FormatException("期望 ',' 或 '}'");
            }
        }

        static object ParseValue(string text, ref int index)
        {
            if (index >= text.Length) throw new FormatException("意外结束");
            char c = text[index];
            if (c == '"') return ParseString(text, ref index);
            if (c == '{') return ParseObject(text, ref index);
            if (c == '[')
            {
                var items = new List<object>();
                index++;
                SkipWhitespace(text, ref index);
                if (index < text.Length && text[index] == ']') { index++; return items; }
                while (true)
                {
                    SkipWhitespace(text, ref index);
                    items.Add(ParseValue(text, ref index));
                    SkipWhitespace(text, ref index);
                    if (index < text.Length && text[index] == ',') { index++; continue; }
                    if (index < text.Length && text[index] == ']') { index++; return items; }
                    throw new FormatException("期望 ',' 或 ']'");
                }
            }
            int start = index;
            while (index < text.Length && ",}] \t\r\n".IndexOf(text[index]) < 0) index++;
            string token = text.Substring(start, index - start);
            if (token == "true") return true;
            if (token == "false") return false;
            if (token == "null") return null;
            double number;
            if (double.TryParse(token, NumberStyles.Float, CultureInfo.InvariantCulture, out number))
            {
                if (Math.Abs(number - Math.Floor(number)) < double.Epsilon && Math.Abs(number) < 1e15)
                    return (int)number;
                return number;
            }
            return token;
        }

        static string ParseString(string text, ref int index)
        {
            if (text[index] != '"') throw new FormatException("期望 '\"'");
            index++;
            var sb = new StringBuilder();
            while (index < text.Length)
            {
                char c = text[index++];
                if (c == '"') return sb.ToString();
                if (c != '\\') { sb.Append(c); continue; }
                if (index >= text.Length) break;
                char esc = text[index++];
                switch (esc)
                {
                    case '"': sb.Append('"'); break;
                    case '\\': sb.Append('\\'); break;
                    case '/': sb.Append('/'); break;
                    case 'b': sb.Append('\b'); break;
                    case 'f': sb.Append('\f'); break;
                    case 'n': sb.Append('\n'); break;
                    case 'r': sb.Append('\r'); break;
                    case 't': sb.Append('\t'); break;
                    case 'u':
                        if (index + 4 <= text.Length)
                        {
                            sb.Append((char)Convert.ToInt32(text.Substring(index, 4), 16));
                            index += 4;
                        }
                        break;
                    default: sb.Append(esc); break;
                }
            }
            throw new FormatException("字符串未结束");
        }
    }
}
