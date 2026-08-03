using System;
using System.Collections.Generic;
using DotAbyssXZhFontBridge;

static void Require(bool condition, string message)
{
    if (!condition)
    {
        throw new InvalidOperationException(message);
    }
}

string animated =
    "<size=48>ペルディオン皇国代表　フェ<alpha=#00>リシオーネ<alpha=#FF>";
string canonical =
    "<br><size=48>ペルディオン皇国代表　フェリシオーネ</size>";
string normalizedAnimated = RichTextNormalization.Normalize(animated);
string normalizedCanonical = RichTextNormalization.Normalize(canonical);
Require(
    normalizedAnimated == normalizedCanonical,
    "Animated alpha markup must normalize to the canonical story source.");

Dictionary<string, string> translations = new(StringComparer.Ordinal)
{
    [canonical] = "<br><size=48>佩尔迪昂皇国代表　菲莉希奥涅</size>",
};
Dictionary<string, string> index = RichTextNormalization.BuildIndex(translations);
Require(
    index.TryGetValue(normalizedAnimated, out string target)
        && target.Contains("菲莉希奥涅", StringComparison.Ordinal),
    "Normalized animated text must resolve to the reviewed canonical translation.");

translations["<color=red>同文</color>"] = "译文甲";
translations["<b>同文</b>"] = "译文乙";
index = RichTextNormalization.BuildIndex(translations);
Require(
    !index.ContainsKey("同文"),
    "Conflicting normalized sources must remain ambiguous instead of choosing one.");

Console.WriteLine("Rich-text normalization probe passed.");
