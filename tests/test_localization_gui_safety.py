from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GUI = ROOT / "scripts" / "Start-DotAbyssXLocalizationGui.ps1"
LAUNCHER = ROOT / "Start-汉化伴侣.cmd"
WATCHER_LAUNCHER = ROOT / "scripts" / "Start-DotAbyssXTranslationWatcher.ps1"


def test_gui_has_probe_and_expected_status_surfaces() -> None:
    source = GUI.read_text(encoding="utf-8")
    assert "[switch]$Probe" in source
    assert "Get-StatusSnapshot" in source
    assert "queue = $queue" in source
    assert "overlay = $script:LastOverlaySummary" in source
    assert "reasoningEffort = 'low'" in source
    assert "batchSize = 100" in source
    assert "interactiveBatchSize = 10" in source
    assert "'--luna-concurrency', '8'" in source
    assert "uiReviewed = $uiReviewed" in source
    assert "uiPending = $uiPending" in source
    assert "uiTranslating = $uiTranslating" in source
    assert "outstanding = $pending + $translating" in source


def test_watcher_launcher_defaults_to_eight_luna_workers() -> None:
    source = WATCHER_LAUNCHER.read_text(encoding="utf-8")

    assert "[ValidateRange(1, 8)]" in source
    assert "[int]$LunaConcurrency = 8" in source
    assert "'--luna-concurrency'" in source
    assert "$LunaConcurrency" in source


def test_gui_never_owns_game_launch() -> None:
    source = GUI.read_text(encoding="utf-8")
    assert "gameLaunchOwnedByUser = $true" in source
    assert "Start-Process -FilePath (Join-Path $resolvedGameRoot" not in source
    assert "ドットアビスX.exe" not in source


def test_resource_mutation_actions_recheck_game_process() -> None:
    source = GUI.read_text(encoding="utf-8")
    start_overlay = source[source.index("function Start-SessionOverlay") :]
    start_overlay = start_overlay[: start_overlay.index("function Restore-SessionOverlay")]
    restore_overlay = source[source.index("function Restore-SessionOverlay") :]
    restore_overlay = restore_overlay[: restore_overlay.index("if ($Probe)")]
    assert "Get-ExactProcess -Kind game" in start_overlay
    assert "游戏仍在运行" in start_overlay
    assert "Get-ExactProcess -Kind game" in restore_overlay
    assert "游戏仍在运行" in restore_overlay


def test_font_and_dictionary_safe_actions_remain_hot_reloadable() -> None:
    source = GUI.read_text(encoding="utf-8")
    assert "Set-GameFontMode" in source
    assert "MicrosoftYaHei" in source
    assert "Original" in source
    assert "约 2 秒后热刷新" in source


def test_launcher_uses_sta_utf8_capable_powershell() -> None:
    source = LAUNCHER.read_text(encoding="utf-8")
    assert "pwsh.exe" in source
    assert "-STA" in source
    assert "Start-DotAbyssXLocalizationGui.ps1" in source
