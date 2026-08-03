using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text;
using Il2CppTMPro;
using MelonLoader;
using MelonLoader.Utils;
using UnityEngine;
using UnityEngine.TextCore.LowLevel;

[assembly: MelonInfo(typeof(DotAbyssXZhFontBridge.FontBridgeMod), "Dot Abyss X Zh Runtime Bridge", "0.5.2", "NightRain")]
[assembly: MelonGame(null, "ドットアビスX")]

namespace DotAbyssXZhFontBridge;

public sealed class FontBridgeMod : MelonMod
{
    private static DateTime _nextWindowTitleCheckAtUtc = DateTime.MinValue;
    private static bool _windowTitleLogged;
    private const string LocalizedWindowTitle = "点阵深渊X";

    public override void OnLateInitializeMelon()
    {
        TranslationBridge.Initialize();
        RuntimeFontBridge.Prepare();
        Melon<FontBridgeMod>.Logger.Msg(
            "Initialized hook-free TextMeshPro polling translation, hot reload, and "
            + "hot-switchable Microsoft YaHei prewarmed sharded fallback.");
    }

    public override void OnUpdate()
    {
        TranslationBridge.ScanVisibleTextsIfDue();
        RuntimeFontBridge.ReloadIfChanged();
        EnsureLocalizedWindowTitle();
        TranslationBridge.ReloadIfChanged();
        TranslationBridge.FlushCapturedSourcesIfDue();
    }

    public override void OnApplicationQuit()
    {
        TranslationBridge.FlushCapturedSources(force: true);
    }

    private static void EnsureLocalizedWindowTitle()
    {
        DateTime now = DateTime.UtcNow;
        if (now < _nextWindowTitleCheckAtUtc)
        {
            return;
        }

        _nextWindowTitleCheckAtUtc = now.AddSeconds(2);

        try
        {
            IntPtr windowHandle = System.Diagnostics.Process.GetCurrentProcess().MainWindowHandle;
            if (windowHandle == IntPtr.Zero)
            {
                return;
            }

            StringBuilder currentTitle = new(256);
            GetWindowTextW(windowHandle, currentTitle, currentTitle.Capacity);
            if (string.Equals(currentTitle.ToString(), LocalizedWindowTitle, StringComparison.Ordinal))
            {
                return;
            }

            if (SetWindowTextW(windowHandle, LocalizedWindowTitle) && !_windowTitleLogged)
            {
                _windowTitleLogged = true;
                Melon<FontBridgeMod>.Logger.Msg($"Localized game window title to '{LocalizedWindowTitle}'.");
            }
        }
        catch (Exception exception)
        {
            Melon<FontBridgeMod>.Logger.Warning(
                $"Could not localize the game window title: {exception.Message}");
        }
    }

    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern int GetWindowTextW(IntPtr windowHandle, StringBuilder text, int maxCount);

    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool SetWindowTextW(IntPtr windowHandle, string text);
}

internal static class RuntimePaths
{
    internal static string ResolveGameRoot()
    {
        string gameRoot = MelonEnvironment.GameRootDirectory;
        if (string.IsNullOrWhiteSpace(gameRoot))
        {
            string executablePath = MelonEnvironment.GameExecutablePath;
            if (!string.IsNullOrWhiteSpace(executablePath))
            {
                gameRoot = Path.GetDirectoryName(executablePath);
            }
        }

        if (string.IsNullOrWhiteSpace(gameRoot))
        {
            string executablePath =
                System.Diagnostics.Process.GetCurrentProcess().MainModule?.FileName;
            if (!string.IsNullOrWhiteSpace(executablePath))
            {
                gameRoot = Path.GetDirectoryName(executablePath);
            }
        }

        if (string.IsNullOrWhiteSpace(gameRoot))
        {
            gameRoot = Directory.GetCurrentDirectory();
        }

        return Path.GetFullPath(gameRoot);
    }
}

internal enum FontMode
{
    MicrosoftYaHei,
    Original,
}

internal static class RuntimeFontBridge
{
    private const string FontModeConfigRelativePath =
        @"AutoTranslator\Fonts\DotAbyssX.font-mode.txt";
    private const string MicrosoftYaHeiFileName = "msyh.ttc";
    private const string MicrosoftYaHeiDisplayName = "Microsoft YaHei";
    private const int PrewarmGlyphShardSize = 1200;
    private static readonly Dictionary<int, TMP_FontAsset> PrimaryFonts = new();
    private static readonly List<TMP_FontAsset> MicrosoftYaHeiFontAssets = new();
    private static readonly HashSet<char> KnownUnavailableGlyphs = new();
    private static readonly HashSet<string> LoggedMissingGlyphSets =
        new(StringComparer.Ordinal);
    private static bool _microsoftYaHeiActive;
    private static string _microsoftYaHeiFontPath;
    private static string _configPath;
    private static string _configStamp = "";
    private static string _pendingConfigStamp = "";
    private static FontMode _requestedMode = FontMode.Original;
    private static DateTime _nextConfigCheckAtUtc = DateTime.MaxValue;
    private static int _lastLoggedAtlasCount;
    private static int _creationAttemptCount;

    internal static void Prepare()
    {
        if (!string.IsNullOrEmpty(_configPath))
        {
            return;
        }

        _configPath = Path.Combine(
            RuntimePaths.ResolveGameRoot(),
            FontModeConfigRelativePath);
        _nextConfigCheckAtUtc = DateTime.UtcNow.AddSeconds(2);
        Melon<FontBridgeMod>.Logger.Msg(
            $"Scheduled hot-switchable font mode load from '{_configPath}'.");
    }

    internal static void ReloadIfChanged()
    {
        if (DateTime.UtcNow < _nextConfigCheckAtUtc)
        {
            return;
        }

        _nextConfigCheckAtUtc = DateTime.UtcNow.AddSeconds(1);
        try
        {
            string stamp = ComputeConfigStamp();
            if (stamp != _configStamp)
            {
                if (stamp != _pendingConfigStamp)
                {
                    _pendingConfigStamp = stamp;
                    return;
                }

                _requestedMode = ParseFontMode(File.ReadAllText(_configPath, Encoding.UTF8));
                _configStamp = stamp;
                _pendingConfigStamp = "";
            }

            ApplyRequestedMode();
        }
        catch (Exception exception)
        {
            if (_creationAttemptCount == 0 || _creationAttemptCount % 5 == 0)
            {
                Melon<FontBridgeMod>.Logger.Warning(
                    $"Could not apply runtime font mode: {exception.Message}");
            }
        }
    }

    private static string ComputeConfigStamp()
    {
        FileInfo info = new(_configPath);
        if (!info.Exists)
        {
            throw new FileNotFoundException("Font mode config is missing.", _configPath);
        }

        return $"{info.Length}|{info.LastWriteTimeUtc.Ticks}";
    }

    private static FontMode ParseFontMode(string value)
    {
        string normalized = value.Trim().Replace("-", "").Replace("_", "");
        if (normalized.Equals("MicrosoftYaHei", StringComparison.OrdinalIgnoreCase)
            || normalized.Equals("YaHei", StringComparison.OrdinalIgnoreCase)
            || normalized.Equals("微软雅黑", StringComparison.Ordinal))
        {
            return FontMode.MicrosoftYaHei;
        }

        if (normalized.Equals("Original", StringComparison.OrdinalIgnoreCase)
            || normalized.Equals("Game", StringComparison.OrdinalIgnoreCase)
            || normalized.Equals("原字体", StringComparison.Ordinal))
        {
            return FontMode.Original;
        }

        throw new InvalidDataException(
            $"Unsupported font mode '{value.Trim()}'. Use MicrosoftYaHei or Original.");
    }

    private static void ApplyRequestedMode()
    {
        bool requestedActive = _requestedMode == FontMode.MicrosoftYaHei;
        if (requestedActive)
        {
            EnsureMicrosoftYaHeiFonts();
            if (MicrosoftYaHeiFontAssets.Count == 0)
            {
                return;
            }
        }

        if (_microsoftYaHeiActive == requestedActive)
        {
            return;
        }

        _microsoftYaHeiActive = requestedActive;
        foreach (KeyValuePair<int, TMP_FontAsset> pair in PrimaryFonts.ToArray())
        {
            TMP_FontAsset primaryFont = pair.Value;
            if (!primaryFont)
            {
                PrimaryFonts.Remove(pair.Key);
                continue;
            }

            ApplyManagedFallback(primaryFont);
        }

        string activeName = _requestedMode == FontMode.Original
            ? "Original"
            : MicrosoftYaHeiDisplayName;
        Melon<FontBridgeMod>.Logger.Msg(
            $"Hot-switched TMP font mode to '{activeName}'; "
            + "visible text objects will refresh on the next passive scan.");
    }

    private static void EnsureMicrosoftYaHeiFonts()
    {
        if (MicrosoftYaHeiFontAssets.Count > 0)
        {
            return;
        }

        _creationAttemptCount++;
        _microsoftYaHeiFontPath = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.Fonts),
            MicrosoftYaHeiFileName);
        if (!File.Exists(_microsoftYaHeiFontPath))
        {
            throw new FileNotFoundException(
                $"{MicrosoftYaHeiDisplayName} font file is missing.",
                _microsoftYaHeiFontPath);
        }

        string prewarmGlyphs = TranslationBridge.FontPrewarmCharacters();
        if (prewarmGlyphs.Length == 0)
        {
            CreateMicrosoftYaHeiFontShard("", out _);
        }
        else
        {
            for (int offset = 0; offset < prewarmGlyphs.Length; offset += PrewarmGlyphShardSize)
            {
                int length = Math.Min(PrewarmGlyphShardSize, prewarmGlyphs.Length - offset);
                string shardGlyphs = prewarmGlyphs.Substring(offset, length);
                CreateMicrosoftYaHeiFontShard(
                    shardGlyphs,
                    out string missingCharacters);
                if (!string.IsNullOrEmpty(missingCharacters))
                {
                    CreateMicrosoftYaHeiFontShard(
                        missingCharacters,
                        out string unresolvedCharacters);
                    RememberUnavailableGlyphs(unresolvedCharacters);
                }
            }
        }

        _lastLoggedAtlasCount = TotalManagedAtlasCount();
        Melon<FontBridgeMod>.Logger.Msg(
            $"Created {MicrosoftYaHeiFontAssets.Count} {MicrosoftYaHeiDisplayName} "
            + $"fallback shard(s) from '{_microsoftYaHeiFontPath}': "
            + $"atlasPages={_lastLoggedAtlasCount}, "
            + $"prewarmedGlyphs={prewarmGlyphs.Length}, "
            + $"unavailableGlyphs={KnownUnavailableGlyphs.Count}.");
    }

    private static TMP_FontAsset CreateMicrosoftYaHeiFontShard(
        string initialGlyphs,
        out string missingCharacters)
    {
        TMP_FontAsset fontAsset = TMP_FontAsset.CreateFontAsset(
            _microsoftYaHeiFontPath,
            0,
            48,
            4,
            GlyphRenderMode.SDFAA,
            4096,
            4096);
        if (!fontAsset)
        {
            throw new InvalidOperationException(
                $"TMP_FontAsset.CreateFontAsset returned null for '{_microsoftYaHeiFontPath}'.");
        }

        int shardNumber = MicrosoftYaHeiFontAssets.Count + 1;
        fontAsset.name = $"Microsoft YaHei Dynamic SDF {shardNumber}";
        fontAsset.atlasPopulationMode = AtlasPopulationMode.Dynamic;
        // Unity 6000.3 IL2CPP accepted the multi-atlas flag but never allocated a
        // second page. We therefore use several independent 4096 single-atlas
        // fallback shards instead of relying on TMP's broken dynamic page path.
        fontAsset.isMultiAtlasTexturesEnabled = false;
        missingCharacters = "";
        bool complete = string.IsNullOrEmpty(initialGlyphs)
            || fontAsset.TryAddCharacters(
                initialGlyphs,
                out missingCharacters,
                false);
        missingCharacters ??= "";
        MicrosoftYaHeiFontAssets.Add(fontAsset);
        Melon<FontBridgeMod>.Logger.Msg(
            $"Created {MicrosoftYaHeiDisplayName} fallback shard #{shardNumber}: "
            + $"population={fontAsset.atlasPopulationMode}, "
            + $"multiAtlas={fontAsset.isMultiAtlasTexturesEnabled}, "
            + $"atlasPages={fontAsset.atlasTextureCount}, "
            + $"prewarmedGlyphs={initialGlyphs.Length}, complete={complete}, "
            + $"missingGlyphs={missingCharacters.Length}.");
        return fontAsset;
    }

    internal static void EnsureForText(TMP_Text text, string value)
    {
        if (!_microsoftYaHeiActive || !text || string.IsNullOrEmpty(value))
        {
            return;
        }

        string requiredGlyphs = RequiredCjkGlyphs(value);
        if (requiredGlyphs.Length == 0)
        {
            return;
        }

        try
        {
            TMP_FontAsset primaryFont = text.font;
            if (primaryFont && !MicrosoftYaHeiFontAssets.Contains(primaryFont))
            {
                int primaryFontId = primaryFont.GetInstanceID();
                PrimaryFonts[primaryFontId] = primaryFont;
                ApplyManagedFallback(primaryFont);
            }

            string missingGlyphs = MissingManagedGlyphs(requiredGlyphs);
            if (missingGlyphs.Length > 0)
            {
                TMP_FontAsset writableShard = MicrosoftYaHeiFontAssets[^1];
                writableShard.TryAddCharacters(
                    missingGlyphs,
                    out string remainingGlyphs,
                    false);
                remainingGlyphs ??= "";
                if (remainingGlyphs.Length > 0)
                {
                    CreateMicrosoftYaHeiFontShard(
                        remainingGlyphs,
                        out string unresolvedGlyphs);
                    RememberUnavailableGlyphs(unresolvedGlyphs);
                    foreach (TMP_FontAsset trackedPrimary in PrimaryFonts.Values.ToArray())
                    {
                        if (trackedPrimary)
                        {
                            ApplyManagedFallback(trackedPrimary);
                        }
                    }
                }
            }

            int atlasCount = TotalManagedAtlasCount();
            if (atlasCount != _lastLoggedAtlasCount)
            {
                _lastLoggedAtlasCount = atlasCount;
                Melon<FontBridgeMod>.Logger.Msg(
                    $"{MicrosoftYaHeiDisplayName} fallback shards now use "
                    + $"{atlasCount} single-atlas page(s).");
            }
        }
        catch (Exception exception)
        {
            Melon<FontBridgeMod>.Logger.Warning(
                $"Could not prepare runtime font glyphs for a TMP text object: {exception.Message}");
        }
    }

    private static void ApplyManagedFallback(TMP_FontAsset primaryFont)
    {
        Il2CppSystem.Collections.Generic.List<TMP_FontAsset> fallbacks =
            primaryFont.fallbackFontAssetTable;
        if (fallbacks == null)
        {
            fallbacks = new Il2CppSystem.Collections.Generic.List<TMP_FontAsset>();
            primaryFont.fallbackFontAssetTable = fallbacks;
        }

        RemoveManagedFallbacks(fallbacks);
        if (!_microsoftYaHeiActive)
        {
            return;
        }

        foreach (TMP_FontAsset fontAsset in MicrosoftYaHeiFontAssets)
        {
            if (fontAsset && !fallbacks.Contains(fontAsset))
            {
                fallbacks.Add(fontAsset);
            }
        }
    }

    private static void RemoveManagedFallbacks(
        Il2CppSystem.Collections.Generic.List<TMP_FontAsset> fallbacks)
    {
        foreach (TMP_FontAsset fontAsset in MicrosoftYaHeiFontAssets)
        {
            if (fontAsset)
            {
                fallbacks.Remove(fontAsset);
            }
        }
    }

    private static string MissingManagedGlyphs(string requiredGlyphs)
    {
        StringBuilder missing = new();
        foreach (char character in requiredGlyphs)
        {
            if (KnownUnavailableGlyphs.Contains(character))
            {
                continue;
            }

            bool found = MicrosoftYaHeiFontAssets.Any(
                fontAsset => fontAsset
                    && fontAsset.HasCharacter(character, false, false));
            if (!found)
            {
                missing.Append(character);
            }
        }

        return missing.ToString();
    }

    private static void RememberUnavailableGlyphs(string characters)
    {
        if (string.IsNullOrEmpty(characters))
        {
            return;
        }

        foreach (char character in characters)
        {
            KnownUnavailableGlyphs.Add(character);
        }

        if (LoggedMissingGlyphSets.Add(characters))
        {
            Melon<FontBridgeMod>.Logger.Warning(
                $"{MicrosoftYaHeiDisplayName} does not contain "
                + $"{characters.Length} requested glyph(s): {characters}");
        }
    }

    private static int TotalManagedAtlasCount()
    {
        int total = 0;
        foreach (TMP_FontAsset fontAsset in MicrosoftYaHeiFontAssets)
        {
            if (fontAsset)
            {
                total += fontAsset.atlasTextureCount;
            }
        }

        return total;
    }

    internal static string RequiredCjkGlyphs(string value)
    {
        HashSet<char> seen = new();
        StringBuilder result = new();
        foreach (char character in value)
        {
            bool isCjkUnified = character >= '\u3400' && character <= '\u9fff';
            bool isCjkCompatibility = character >= '\uf900' && character <= '\ufaff';
            bool isKana = (character >= '\u3040' && character <= '\u30ff');
            bool isFullWidth = character >= '\uff00' && character <= '\uffef';
            if ((isCjkUnified || isCjkCompatibility || isKana || isFullWidth)
                && seen.Add(character))
            {
                result.Append(character);
            }
        }

        return result.ToString();
    }
}

internal static class TranslationBridge
{
    private sealed class TrackedText
    {
        internal TMP_Text Text { get; set; }
        internal string Source { get; set; }
        internal string LastApplied { get; set; }
    }

    private static Dictionary<string, string> Translations = new(StringComparer.Ordinal);
    private static Dictionary<string, string> NormalizedTranslations = new(StringComparer.Ordinal);
    private static HashSet<string> TranslationTargets = new(StringComparer.Ordinal);
    private static readonly HashSet<string> SeenCapturedSources = new(StringComparer.Ordinal);
    private static readonly Queue<string> PendingCapturedSources = new();
    private static readonly Dictionary<int, TrackedText> TrackedTexts = new();
    private static readonly UTF8Encoding Utf8WithoutBom = new(false);
    private static string _dictionaryRoot;
    private static string _capturePath;
    private static string _dictionaryStamp = "";
    private static string _pendingDictionaryStamp = "";
    private static DateTime _nextFlushAtUtc = DateTime.MinValue;
    private static DateTime _nextReloadCheckAtUtc = DateTime.MinValue;
    private static DateTime _nextPassiveScanAtUtc = DateTime.MinValue;
    private static bool _isRefreshing;
    private static int _passiveScanCount;
    private static bool _initialized;

    internal static string FontPrewarmCharacters()
    {
        StringBuilder corpus = new();
        foreach (string target in TranslationTargets)
        {
            corpus.Append(target);
        }

        return RuntimeFontBridge.RequiredCjkGlyphs(corpus.ToString());
    }

    internal static void Initialize()
    {
        if (_initialized)
        {
            return;
        }

        _initialized = true;
        string gameRoot = RuntimePaths.ResolveGameRoot();
        _dictionaryRoot = Path.Combine(
            gameRoot,
            "AutoTranslator",
            "Translation",
            "zh-CN",
            "Text");
        _capturePath = Path.Combine(_dictionaryRoot, "_DotAbyssXZhRuntimeCaptured.txt");

        if (!Directory.Exists(_dictionaryRoot))
        {
            Melon<FontBridgeMod>.Logger.Warning($"Translation directory does not exist: {_dictionaryRoot}");
            return;
        }

        if (File.Exists(_capturePath))
        {
            LoadExistingCapturedSources(_capturePath);
        }

        ReloadDictionaries(force: true);
    }

    internal static string TranslateForText(TMP_Text text, string source)
    {
        if (_isRefreshing)
        {
            return source;
        }

        string translated = TranslateOrCapture(source);
        if (text != null && ShouldTrackSource(source))
        {
            TrackText(text, source, translated);
        }

        RuntimeFontBridge.EnsureForText(text, translated);
        return translated;
    }

    internal static void ScanVisibleTextsIfDue()
    {
        if (!_initialized || _isRefreshing || DateTime.UtcNow < _nextPassiveScanAtUtc)
        {
            return;
        }

        _nextPassiveScanAtUtc = DateTime.UtcNow.AddMilliseconds(250);
        _isRefreshing = true;
        try
        {
            var objects = Resources.FindObjectsOfTypeAll<TMP_Text>();
            HashSet<int> visibleInstanceIds = new();
            int translatedCount = 0;
            int visitedCount = 0;
            foreach (TMP_Text text in objects)
            {
                if (!text || !text.enabled || !text.gameObject.activeInHierarchy)
                {
                    continue;
                }

                visitedCount++;
                int instanceId = text.GetInstanceID();
                visibleInstanceIds.Add(instanceId);
                if (RefreshVisibleText(text, instanceId))
                {
                    translatedCount++;
                }
            }

            _passiveScanCount++;
            if (_passiveScanCount % 40 == 0)
            {
                RemoveStaleTrackedTexts(visibleInstanceIds);
            }

            if (translatedCount > 0)
            {
                Melon<FontBridgeMod>.Logger.Msg(
                    $"Passively refreshed {translatedCount} translated TMP text object(s) "
                    + $"out of {visitedCount} visible object(s).");
            }
        }
        catch (Exception exception)
        {
            Melon<FontBridgeMod>.Logger.Warning(
                $"Passive TMP text scan was skipped: {exception.Message}");
            _nextPassiveScanAtUtc = DateTime.UtcNow.AddSeconds(2);
        }
        finally
        {
            _isRefreshing = false;
        }
    }

    private static bool RefreshVisibleText(TMP_Text text, int instanceId)
    {
        string current = text.text ?? "";
        string source = current;
        if (TrackedTexts.TryGetValue(instanceId, out TrackedText tracked)
            && string.Equals(current, tracked.LastApplied, StringComparison.Ordinal))
        {
            source = tracked.Source;
        }

        if (!ShouldTrackSource(source))
        {
            TrackedTexts.Remove(instanceId);
            RuntimeFontBridge.EnsureForText(text, current);
            return false;
        }

        string translated = TranslateOrCapture(source);
        TrackText(text, source, translated);
        RuntimeFontBridge.EnsureForText(text, translated);
        if (string.Equals(current, translated, StringComparison.Ordinal))
        {
            return false;
        }

        text.text = translated;
        text.SetVerticesDirty();
        return true;
    }

    private static void RemoveStaleTrackedTexts(HashSet<int> visibleInstanceIds)
    {
        List<int> stale = new();
        foreach (int instanceId in TrackedTexts.Keys)
        {
            if (!visibleInstanceIds.Contains(instanceId))
            {
                stale.Add(instanceId);
            }
        }

        foreach (int instanceId in stale)
        {
            TrackedTexts.Remove(instanceId);
        }
    }

    internal static string TranslateOrCapture(string source)
    {
        if (string.IsNullOrEmpty(source))
        {
            return source;
        }

        if (Translations.TryGetValue(source, out string translated))
        {
            return translated;
        }

        string normalizedSource = RichTextNormalization.Normalize(source);
        if (normalizedSource.Length > 0
            && NormalizedTranslations.TryGetValue(normalizedSource, out translated))
        {
            return translated;
        }

        int start = 0;
        while (start < source.Length && char.IsWhiteSpace(source[start]))
        {
            start++;
        }

        int end = source.Length;
        while (end > start && char.IsWhiteSpace(source[end - 1]))
        {
            end--;
        }

        if (start > 0 || end < source.Length)
        {
            string core = source.Substring(start, end - start);
            if (Translations.TryGetValue(core, out translated))
            {
                return source.Substring(0, start) + translated + source.Substring(end);
            }

            string normalizedCore = RichTextNormalization.Normalize(core);
            if (normalizedCore.Length > 0
                && NormalizedTranslations.TryGetValue(normalizedCore, out translated))
            {
                return source.Substring(0, start) + translated + source.Substring(end);
            }
        }

        CaptureUnknownSource(source);
        return source;
    }

    internal static void ReloadIfChanged()
    {
        if (!_initialized || string.IsNullOrEmpty(_dictionaryRoot) || DateTime.UtcNow < _nextReloadCheckAtUtc)
        {
            return;
        }

        _nextReloadCheckAtUtc = DateTime.UtcNow.AddSeconds(1);
        ReloadDictionaries(force: false);
    }

    private static void ReloadDictionaries(bool force)
    {
        try
        {
            string stamp = ComputeDictionaryStamp();
            if (!force)
            {
                if (stamp == _dictionaryStamp)
                {
                    _pendingDictionaryStamp = "";
                    return;
                }

                // Require the same changed stamp in two consecutive polls. This avoids
                // loading a dictionary while an editor is still replacing the file.
                if (stamp != _pendingDictionaryStamp)
                {
                    _pendingDictionaryStamp = stamp;
                    return;
                }
            }

            Dictionary<string, string> loaded = new(StringComparer.Ordinal);
            HashSet<string> targets = new(StringComparer.Ordinal);
            int fileCount = 0;
            foreach (string path in DictionaryPaths())
            {
                LoadDictionaryFile(path, loaded, targets);
                fileCount++;
            }

            Dictionary<string, string> normalized = RichTextNormalization.BuildIndex(loaded);
            Translations = loaded;
            NormalizedTranslations = normalized;
            TranslationTargets = targets;
            _dictionaryStamp = stamp;
            _pendingDictionaryStamp = "";
            Melon<FontBridgeMod>.Logger.Msg(
                $"{(force ? "Loaded" : "Hot-reloaded")} {Translations.Count} exact TextMeshPro translations " +
                $"and {NormalizedTranslations.Count} normalized rich-text translations " +
                $"from {fileCount} offline dictionary file(s); "
                + "visible text objects will refresh on the next passive scan.");
        }
        catch (Exception exception)
        {
            Melon<FontBridgeMod>.Logger.Warning(
                $"Dictionary hot reload was skipped; the previous translations remain active: {exception.Message}");
        }
    }

    private static IEnumerable<string> DictionaryPaths()
    {
        return Directory
            .EnumerateFiles(_dictionaryRoot, "*.txt", SearchOption.TopDirectoryOnly)
            .Where(path => !string.Equals(path, _capturePath, StringComparison.OrdinalIgnoreCase))
            .OrderBy(DictionaryPriority)
            .ThenBy(path => Path.GetFileName(path), StringComparer.OrdinalIgnoreCase);
    }

    private static int DictionaryPriority(string path)
    {
        string name = Path.GetFileName(path);
        if (name.Contains("live", StringComparison.OrdinalIgnoreCase))
        {
            return 2;
        }

        return name.Contains("runtime", StringComparison.OrdinalIgnoreCase) ? 1 : 0;
    }

    private static string ComputeDictionaryStamp()
    {
        StringBuilder builder = new();
        foreach (string path in DictionaryPaths())
        {
            FileInfo info = new(path);
            builder
                .Append(info.Name)
                .Append('|')
                .Append(info.Length)
                .Append('|')
                .Append(info.LastWriteTimeUtc.Ticks)
                .Append('\n');
        }

        return builder.ToString();
    }

    private static bool ShouldTrackSource(string source)
    {
        if (string.IsNullOrEmpty(source) || TranslationTargets.Contains(source))
        {
            return false;
        }

        if (Translations.ContainsKey(source) || ContainsJapaneseText(source))
        {
            return true;
        }

        string core = source.Trim();
        return core.Length != source.Length && Translations.ContainsKey(core);
    }

    private static void TrackText(TMP_Text text, string source, string lastApplied)
    {
        try
        {
            int instanceId = text.GetInstanceID();
            if (TrackedTexts.TryGetValue(instanceId, out TrackedText tracked))
            {
                tracked.Text = text;
                tracked.Source = source;
                tracked.LastApplied = lastApplied;
                return;
            }

            TrackedTexts[instanceId] = new TrackedText
            {
                Text = text,
                Source = source,
                LastApplied = lastApplied,
            };
        }
        catch (Exception exception)
        {
            Melon<FontBridgeMod>.Logger.Warning(
                $"Could not track a TMP text object for hot reload: {exception.Message}");
        }
    }

    internal static void FlushCapturedSourcesIfDue()
    {
        if (PendingCapturedSources.Count == 0 || DateTime.UtcNow < _nextFlushAtUtc)
        {
            return;
        }

        FlushCapturedSources(force: false);
    }

    internal static void FlushCapturedSources(bool force)
    {
        if (PendingCapturedSources.Count == 0 || string.IsNullOrEmpty(_capturePath))
        {
            return;
        }

        if (!force && DateTime.UtcNow < _nextFlushAtUtc)
        {
            return;
        }

        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(_capturePath)!);
            bool needsHeader = !File.Exists(_capturePath) || new FileInfo(_capturePath).Length == 0;
            using StreamWriter writer = new(_capturePath, append: true, Utf8WithoutBom);
            if (needsHeader)
            {
                writer.WriteLine("# Captured untranslated TextMeshPro sources. Review before adding translations.");
            }

            while (PendingCapturedSources.Count > 0)
            {
                writer.Write(Escape(PendingCapturedSources.Dequeue()));
                writer.WriteLine("=");
            }

            _nextFlushAtUtc = DateTime.UtcNow.AddSeconds(1);
        }
        catch (Exception exception)
        {
            Melon<FontBridgeMod>.Logger.Warning($"Could not flush captured TMP sources: {exception.Message}");
            _nextFlushAtUtc = DateTime.UtcNow.AddSeconds(5);
        }
    }

    private static void LoadDictionaryFile(
        string path,
        Dictionary<string, string> translations,
        HashSet<string> targets)
    {
        try
        {
            foreach (string rawLine in File.ReadLines(path, Encoding.UTF8))
            {
                if (string.IsNullOrWhiteSpace(rawLine) || rawLine[0] == '#')
                {
                    continue;
                }

                int separator = FindUnescapedSeparator(rawLine);
                if (separator <= 0)
                {
                    continue;
                }

                string source = Unescape(rawLine.Substring(0, separator));
                string target = Unescape(rawLine.Substring(separator + 1));
                if (source.Length == 0 || target.Length == 0)
                {
                    continue;
                }

                translations[source] = target;
                targets.Add(target);
            }
        }
        catch (Exception exception)
        {
            Melon<FontBridgeMod>.Logger.Warning(
                $"Could not load TMP translation dictionary '{Path.GetFileName(path)}': {exception.Message}");
        }
    }

    private static void LoadExistingCapturedSources(string path)
    {
        try
        {
            foreach (string rawLine in File.ReadLines(path, Encoding.UTF8))
            {
                if (string.IsNullOrWhiteSpace(rawLine) || rawLine[0] == '#')
                {
                    continue;
                }

                int separator = FindUnescapedSeparator(rawLine);
                string encodedSource = separator >= 0 ? rawLine.Substring(0, separator) : rawLine;
                string source = Unescape(encodedSource);
                if (source.Length > 0)
                {
                    SeenCapturedSources.Add(source);
                }
            }
        }
        catch (Exception exception)
        {
            Melon<FontBridgeMod>.Logger.Warning(
                $"Could not read existing TMP source capture: {exception.Message}");
        }
    }

    private static void CaptureUnknownSource(string source)
    {
        if (TranslationTargets.Contains(source) || !ContainsJapaneseText(source) || !SeenCapturedSources.Add(source))
        {
            return;
        }

        PendingCapturedSources.Enqueue(source);
        _nextFlushAtUtc = DateTime.UtcNow;
    }

    private static bool ContainsJapaneseText(string value)
    {
        foreach (char character in value)
        {
            bool isHiragana = character >= '\u3041' && character <= '\u3096';
            bool isKatakana = character >= '\u30a1' && character <= '\u30fa';
            bool isLongVowelMark = character == '\u30fc';
            bool isHalfWidthKatakana = character >= '\uff66' && character <= '\uff9d';
            if (isHiragana || isKatakana || isLongVowelMark || isHalfWidthKatakana)
            {
                return true;
            }
        }

        return false;
    }

    private static int FindUnescapedSeparator(string value)
    {
        for (int index = 0; index < value.Length; index++)
        {
            if (value[index] != '=')
            {
                continue;
            }

            int slashCount = 0;
            for (int cursor = index - 1; cursor >= 0 && value[cursor] == '\\'; cursor--)
            {
                slashCount++;
            }

            if (slashCount % 2 == 0)
            {
                return index;
            }
        }

        return -1;
    }

    private static string Unescape(string value)
    {
        StringBuilder result = new(value.Length);
        for (int index = 0; index < value.Length; index++)
        {
            char character = value[index];
            if (character != '\\' || index + 1 >= value.Length)
            {
                result.Append(character);
                continue;
            }

            char escaped = value[++index];
            result.Append(escaped switch
            {
                'n' => '\n',
                'r' => '\r',
                '=' => '=',
                '\\' => '\\',
                _ => escaped,
            });
        }

        return result.ToString();
    }

    private static string Escape(string value)
    {
        StringBuilder result = new(value.Length);
        foreach (char character in value)
        {
            result.Append(character switch
            {
                '\\' => "\\\\",
                '\n' => "\\n",
                '\r' => "\\r",
                '=' => "\\=",
                _ => character.ToString(),
            });
        }

        return result.ToString();
    }
}
