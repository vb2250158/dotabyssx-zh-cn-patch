from pathlib import Path
import unittest


CLIENT_MOD_ROOT = Path(__file__).resolve().parents[1]
BRIDGE_SOURCE = (
    CLIENT_MOD_ROOT
    / "src"
    / "DotAbyssZhFontBridge"
    / "DotAbyssZhFontBridge.cs"
)
BRIDGE_PROJECT = (
    CLIENT_MOD_ROOT
    / "src"
    / "DotAbyssZhFontBridge"
    / "DotAbyssZhFontBridge.csproj"
)
XUNITY_CONFIG = CLIENT_MOD_ROOT / "runtime" / "AutoTranslator.Config.ini"
FONT_MODE_CONFIG = CLIENT_MOD_ROOT / "runtime" / "DotAbyssX.font-mode.txt"
INSTALLER = CLIENT_MOD_ROOT / "scripts" / "Install-DotAbyssXRuntime.ps1"
FONT_MODE_SWITCHER = CLIENT_MOD_ROOT / "scripts" / "Set-DotAbyssXFontMode.ps1"
FONT_BRIDGE_UPDATER = (
    CLIENT_MOD_ROOT / "scripts" / "Update-DotAbyssXFontBridge.ps1"
)


class FontBridgeSafetyTests(unittest.TestCase):
    def test_bridge_creates_sharded_microsoft_yahei_single_atlas_fallbacks(self) -> None:
        source = BRIDGE_SOURCE.read_text(encoding="utf-8")
        config = XUNITY_CONFIG.read_text(encoding="utf-8")

        self.assertIn("Microsoft YaHei", source)
        self.assertIn("msyh.ttc", source)
        self.assertIn("TMP_FontAsset.CreateFontAsset", source)
        self.assertNotIn("AssetBundle.LoadFromMemory", source)
        self.assertIn("AtlasPopulationMode.Dynamic", source)
        self.assertIn("4096,\n            4096", source)
        self.assertIn("isMultiAtlasTexturesEnabled = false", source)
        self.assertIn("PrewarmGlyphShardSize = 1200", source)
        self.assertIn("List<TMP_FontAsset> MicrosoftYaHeiFontAssets", source)
        self.assertIn("CreateMicrosoftYaHeiFontShard", source)
        self.assertIn("MissingManagedGlyphs", source)
        self.assertIn("out string missingCharacters", source)
        self.assertIn("fallback shard #{shardNumber}", source)
        self.assertIn("TranslationBridge.FontPrewarmCharacters()", source)
        self.assertIn("prewarmedGlyphs=", source)
        self.assertIn("TryAddCharacters", source)
        self.assertIn("fallbackFontAssetTable", source)
        self.assertIn("FallbackFontTextMeshPro=", config)
        self.assertNotIn(
            "FallbackFontTextMeshPro=AutoTranslator\\Fonts\\sourcehansanscn_u6000",
            config,
        )

    def test_bridge_keeps_exact_translation_and_hot_reload_without_hooks(self) -> None:
        source = BRIDGE_SOURCE.read_text(encoding="utf-8")
        project = BRIDGE_PROJECT.read_text(encoding="utf-8")

        self.assertNotIn("HarmonyLib", source)
        self.assertNotIn("HarmonyPatch", source)
        self.assertNotIn("PatchAll", source)
        self.assertNotIn('Reference Include="0Harmony"', project)
        self.assertNotIn("TmpTextSetterPatch", source)
        self.assertNotIn("TmpSetTextPatch", source)
        self.assertNotIn("TmpSetTextInternalPatch", source)
        self.assertIn("TranslationBridge.ReloadIfChanged();", source)
        self.assertIn("TranslationBridge.ScanVisibleTextsIfDue();", source)
        self.assertIn("Resources.FindObjectsOfTypeAll<TMP_Text>()", source)
        self.assertIn("RefreshVisibleText", source)
        self.assertIn("LastApplied", source)
        self.assertIn("DateTime.UtcNow.AddMilliseconds(250)", source)
        self.assertNotIn("ProcessPendingRefresh", source)
        self.assertNotIn("RequestTrackedTextRefresh", source)
        self.assertNotIn("PendingRefreshIds", source)
        self.assertNotIn("FindObjectsByType", source)
        self.assertNotIn("TMP_Text.OnEnable", source)

    def test_font_mode_hot_switch_refreshes_current_page(self) -> None:
        source = BRIDGE_SOURCE.read_text(encoding="utf-8")

        self.assertIn("RuntimeFontBridge.Prepare();", source)
        self.assertIn("RuntimeFontBridge.ReloadIfChanged();", source)
        self.assertIn("MelonEnvironment.GameRootDirectory", source)
        self.assertIn("MelonEnvironment.GameExecutablePath", source)
        self.assertIn("DotAbyssX.font-mode.txt", source)
        self.assertIn("FontMode.MicrosoftYaHei", source)
        self.assertIn("FontMode.Original", source)
        self.assertIn("_requestedMode = FontMode.Original", source)
        self.assertIn("RemoveManagedFallbacks", source)
        self.assertIn("ScanVisibleTextsIfDue", source)
        self.assertIn("visible text objects will refresh on the next passive scan", source)
        self.assertNotIn("Completed deferred refresh", source)

    def test_original_font_is_the_safe_installed_default_and_switch_is_atomic(self) -> None:
        installer = INSTALLER.read_text(encoding="utf-8")
        switcher = FONT_MODE_SWITCHER.read_text(encoding="utf-8")

        self.assertEqual(FONT_MODE_CONFIG.read_text(encoding="utf-8").strip(), "Original")
        self.assertIn("DotAbyssX.font-mode.txt", installer)
        self.assertIn("DotAbyssX.font-mode.txt", switcher)
        self.assertIn("[System.IO.File]::Move($temporaryPath, $configPath, $true)", switcher)
        self.assertIn("hook-free TMP bridge; Original default", installer)
        self.assertIn("preserved-existing", installer)

    def test_bridge_hotfix_updater_is_atomic_and_refuses_live_game(self) -> None:
        updater = FONT_BRIDGE_UPDATER.read_text(encoding="utf-8")

        self.assertIn("Get-Process -Name 'ドットアビスX'", updater)
        self.assertIn("[System.IO.File]::Move($temporary, $destination, $true)", updater)
        self.assertIn("Get-FileHash -Algorithm SHA256", updater)
