using System;
using System.Collections.Generic;
using System.Text;

namespace DotAbyssXZhFontBridge;

internal static class RichTextNormalization
{
    internal static Dictionary<string, string> BuildIndex(
        Dictionary<string, string> translations)
    {
        Dictionary<string, string> normalized = new(StringComparer.Ordinal);
        HashSet<string> ambiguous = new(StringComparer.Ordinal);
        foreach (KeyValuePair<string, string> pair in translations)
        {
            string key = Normalize(pair.Key);
            if (key.Length == 0 || string.Equals(key, pair.Key, StringComparison.Ordinal))
            {
                continue;
            }

            if (normalized.TryGetValue(key, out string existing)
                && !string.Equals(existing, pair.Value, StringComparison.Ordinal))
            {
                normalized.Remove(key);
                ambiguous.Add(key);
                continue;
            }

            if (!ambiguous.Contains(key))
            {
                normalized[key] = pair.Value;
            }
        }

        return normalized;
    }

    internal static string Normalize(string value)
    {
        if (string.IsNullOrEmpty(value))
        {
            return "";
        }

        StringBuilder result = new(value.Length);
        for (int index = 0; index < value.Length;)
        {
            if (value[index] != '<')
            {
                result.Append(value[index]);
                index++;
                continue;
            }

            int close = value.IndexOf('>', index + 1);
            if (close < 0)
            {
                result.Append(value[index]);
                index++;
                continue;
            }

            string tag = value.Substring(index + 1, close - index - 1).Trim();
            if (tag.Equals("br", StringComparison.OrdinalIgnoreCase)
                || tag.Equals("br/", StringComparison.OrdinalIgnoreCase))
            {
                result.Append('\n');
            }

            index = close + 1;
        }

        return result
            .ToString()
            .Replace("\r\n", "\n")
            .Replace('\r', '\n')
            .Trim();
    }
}
