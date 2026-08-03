# 《ドットアビスX》简体中文内置汉化

这是一个可回滚、可审校、可随客户端更新重新生成的本机汉化。最初只覆盖薇斯特莉娅角色页，
目前已安装 Luna 正式全文包、核心 UI 资源补丁、贴图汉化和运行时桥接，用于保证：

- MessagePack 主数据能够安全解包、定点替换和重新封包。
- 人工译文能通过运行时词典命中 UGUI / TextMeshPro 文本。
- 中文字体可以作为 TextMeshPro 回退字体加载。
- 游戏更新或卸载汉化后可以恢复原始文件。

## 边界

- 不修改网络协议、账号、支付、抽卡逻辑或服务端数据。
- 不自动调用在线机翻；运行时翻译端点应使用 `Passthrough`。
- `backups/`、`build/`、下载文件和游戏私有缓存不会提交。
- 安装和恢复操作必须在游戏完全退出后执行。

## 合规与使用声明

- 本项目仅用于本地技术学习、文本工程研究与交流。
- 不提倡、也不提供任何外挂、脚本代打、绕过反作弊或破坏游戏公平性的能力。
- 请遵守官方用户协议与社区规则；若官方禁止任何外挂或未经授权修改，应以官方规则为准并停止相关行为。

## 当前结构

```text
translations/zh-CN.wisteria.json   薇斯特莉娅最小验证译文
translations/zh-CN.partial.json    Luna 阶段验收包（存在时）
translations/zh-CN.full.json       Luna 正式全文包（完成后生成）
scripts/patch_master.py            主数据校验、构建、安装与恢复
scripts/generate_xunity_text.py    生成 XUnity 手工翻译文件
scripts/Invoke-DotAbyssXZh.ps1     Windows 安全入口
runtime/dotabyssx.runtime.zh-CN.txt Luna 审校的运行时现场补译
runtime/dotabyssx.live.zh-CN.txt    游戏运行中可保存的最高优先级热更新词典
build/dotabyssx.runtime-full.zh-CN.txt 运行时现场补译 + 1,240 条 IL2CPP 固定文本
scripts/patch_runtime_assets.py      645 条核心 UI / 821 处 UnityFS 资源补丁
scripts/Invoke-DotAbyssXRuntimeAssets.ps1 资源补丁检查、构建、安装与恢复
scripts/patch_texture_assets.py      58 张已审校贴图、66 个 Texture2D 位置的补丁器
scripts/update_live_dictionary.py   原子写入单条或批量审校译文
scripts/watch_runtime_translation.py 捕获队列与 live 词典同步器
scripts/Start-DotAbyssXTranslationWatcher.ps1 Windows 只读/持续同步入口
tests/test_patch_master.py         合成主数据回归测试
tests/test_patch_runtime_assets.py UnityFS 字段、结构门禁和进程安全测试
```

## 准备环境

```powershell
Set-Location .\游戏翻译研究\ドットアビスX\client-mod
$runtime = Join-Path $env:LOCALAPPDATA 'CodexTools\dotabyss-localization\.venv'
py -3.10 -m venv $runtime
& "$runtime\Scripts\python.exe" -m pip install -r requirements.txt
```

运行环境放在本机 `LocalAppData`，避免 Python 在 NAS/映射盘虚拟环境中触发 Windows 网络路径错误。

## 只读检查

```powershell
.\scripts\Invoke-DotAbyssXZh.ps1 -Mode Inspect
```

## 构建测试副本

这一步不会改游戏：

```powershell
.\scripts\Invoke-DotAbyssXZh.ps1 -Mode Build
```

输出：

- `build/master-data.zh-CN.dat`
- `build/dotabyssx.full.zh-CN.txt`（正式全文包完成后）
- `build/dotabyssx.partial.zh-CN.txt`（阶段验收包）
- `build/wisteria.zh-CN.txt`（最小样兼容名）
- `build/patch-report.json`

> 发布包说明：可将 `dotabyssx.full.zh-CN.txt`、`dotabyssx.partial.zh-CN.txt`、
> `wisteria.zh-CN.txt`、`dotabyssx.runtime-full.zh-CN.txt` 打包为
> `translations/packages/dotabyssx-text-pack.zip`。首次在本地执行安装器时，若
> `build/` 对应文本不存在，安装器会自动从该压缩包解压并继续安装。

## 安装主数据补丁

只有在游戏退出后才允许：

```powershell
.\scripts\Invoke-DotAbyssXZh.ps1 -Mode Install
```

脚本会先把原文件保存到 `backups/<时间戳>/`，再用同目录临时文件原子替换。

## 恢复

```powershell
.\scripts\Invoke-DotAbyssXZh.ps1 -Mode Restore -BackupPath <备份dat路径>
```

## 运行时加载层

运行时使用 MelonLoader 0.7.3 和 XUnity.AutoTranslator 5.6.1 IL2CPP 版本。配置为：

```ini
[Service]
Endpoint=Passthrough
FallbackEndpoint=

[General]
Language=zh-CN
FromLanguage=ja

[TextFrameworks]
EnableUGUI=True
EnableTextMeshPro=True

[Behaviour]
EnableUIResizing=True
ForceUIResizing=False
CopyToClipboard=False
EnableTextPathLogging=True
```

加载器只读取人工审校词典，不调用第三方翻译服务。桥接器 `0.5.2` 直接从 Windows
`C:\Windows\Fonts\msyh.ttc` 创建微软雅黑 TextMeshPro 字体资产，不再依赖 Unity 6000.2
构建、但被 Unity 6000.3.8f1 拒绝的思源黑 AssetBundle。为绕开 Unity 6.3 IL2CPP
动态多图集不能分配第二页的问题，译文字符按每 1200 个拆成多个独立 4096 单图集回退；
热重载后出现的新字会写入末尾分片，装满后自动创建新的回退分片。

实机发现 XUnity 5.6.1 在该 Unity 6 / IL2CPP 组合上没有稳定覆盖全部 TextMeshPro 赋值路径。
自定义桥接器因此还会读取 `AutoTranslator/Translation/zh-CN/Text/*.txt`，接管
TextMeshPro 的精确替换，并把新出现的未知假名文本写入
`_DotAbyssXZhRuntimeCaptured.txt`。捕获文件只供后续审校，不会作为空译文加载。

实机日志确认 XUnity 5.6.1 在 Unity 6.3 上无法加载原字体包：常规路径缺少
`ReadOnlySpan.GetPinnableReference`，兼容路径又无法解析 `LoadFromFile_Internal` ICall。
`0.3.4` 的 `AssetBundle.LoadFromMemory` 在初始化阶段返回空；`0.3.5` 改为游戏循环中以
绝对路径重试，实机连续 60 次仍为空。`0.4.0` 起改为直接调用
`TMP_FontAsset.CreateFontAsset` 读取 `msyh.ttc`；`0.5.2` 进一步使用预热分片和按需扩容，
并只给实际出现中文译文的 TMP 原字体挂载托管的微软雅黑回退。

核心 UI 不再依赖运行时遍历：`patch_runtime_assets.py` 会对 9 个已下载 UnityFS 包中的
本地化表、预制体 `m_text` 和教程文本做定点替换，当前覆盖 645 条唯一源文、821 个实际位置。
每次构建都会重载输出包并逐项核对，安装前保存原包与哈希清单。

桥接器不再使用 Harmony 或补丁 `TMP_Text.OnEnable`；这些方式已在该客户端上证实会触发
类型解析错误或 CoreCLR 原生崩溃。当前采用无 Hook 的被动轮询：
`Resources.FindObjectsOfTypeAll<TMP_Text>()` 只处理已启用且位于活动层级的文字对象，
每 250 毫秒扫描一次，并定期清除已经离开页面的追踪项。

## 微软雅黑、字体热切换与词典热重载

游戏配置使用：

```ini
FallbackFontTextMeshPro=
ReloadTranslationsOnFileChange=True
```

XUnity 的字体项保持为空，避免再次进入已知失败路径。桥接器读取
`AutoTranslator/Fonts/DotAbyssX.font-mode.txt`；`MicrosoftYaHei` 表示微软雅黑，
`Original` 表示移除托管回退并使用游戏原字体。配置连续稳定两次后才应用，切换后重新挂载
当前已追踪 TMP 字体回退，目标生效时间约 2 秒。

桥接器每秒检查一次词典文件的名称、长度和修改时间；变化连续稳定两次后再加载，避免读取
编辑器尚未写完的半份文件。重载后，仍存活且当前显示的对象会用各自原始日文重新计算译文，
并在下一次被动扫描时刷新。

词典优先级为：

```text
正式主词典 < runtime 全文词典 < dotabyssx.live.zh-CN.txt
```

因此游戏启动后只需保存下面的 live 文件，不需要重启：

```text
AutoTranslator/Translation/zh-CN/Text/dotabyssx.live.zh-CN.txt
```

安全写入单条译文：

```powershell
& "$env:LOCALAPPDATA\CodexTools\dotabyss-localization\.venv\Scripts\python.exe" `
  .\scripts\update_live_dictionary.py `
  --dictionary <游戏目录>\AutoTranslator\Translation\zh-CN\Text\dotabyssx.live.zh-CN.txt `
  --source '日文原文' `
  --target '简体中文'
```

新出现的假名文本会写入 `_DotAbyssXZhRuntimeCaptured.txt`。同步器将未知原文放入
`translation-work/runtime-live/queue.jsonl`；把队列行补成 `reviewed` 后，会原子同步到
live 词典，桥接器随后刷新当前画面：

```powershell
.\scripts\Start-DotAbyssXTranslationWatcher.ps1 -GameRoot <X版游戏目录>
.\scripts\Start-DotAbyssXTranslationWatcher.ps1 -GameRoot <X版游戏目录> -Watch
.\scripts\Start-DotAbyssXTranslationWatcher.ps1 -GameRoot <X版游戏目录> -Watch -Execute
.\scripts\Start-DotAbyssXTranslationWatcher.ps1 -GameRoot <X版游戏目录> -Watch -AutoTranslateWithLuna -Execute
```

不带 `-Execute` 的 `-Watch` 只显示预检；真正持续运行必须显式带 `-Execute`。
同一进程还会每 30 秒检查一次 `ドットアビスX_Data/Caches` 的轻量指纹。只有缓存文件集合、
大小或修改时间发生变化时才解析 UnityFS；新下载剧情 TextAsset、UGUI/TMP 预制体、
本地化表和教程对话中的可见文本都会加入同一审校队列。首次运行建立全量基线，后续只解析
新增或发生变化的缓存包。最近一次扫描状态保存在
`translation-work/runtime-live/resource-state.json`。

缓存指纹变化时还会调用增量贴图审计器，把新出现的疑似文字 Texture2D 解出到
`translation-work/texture-audit/incremental/`。这是只读发现流程，不会在游戏运行中改写
UnityFS：普通文本在 Luna 返回并通过校验后会热刷新当前画面；贴图文字会进入下一次会话的
资源覆盖，以免运行中替换纹理引发 Unity 原生崩溃。

UnityFS 以监听器自己持有的字节缓冲读取，解析后立即断开 UnityPy 环境引用；不会把
`fsspec` 文件句柄留到下一轮扫描。句柄回归以同一真实缓存包连续解析 500 次验证，
预热后的 Windows 进程句柄数保持 `238 → 238`。

带 `-AutoTranslateWithLuna` 时，监听器只要发现真正的新增日文，就以互斥锁启动本机
`Codex CLI + gpt-5.6-luna`。Luna 的结构化译文必须完整返回全部 ID，并通过占位符、富文本、
换行和假名残留校验后，才会原子写回队列和 live 词典；原始换行会先转成受保护标记，
翻译完成后再在本地精确恢复。游戏运行中由 XUnity 热重载；
TextAsset 补丁只生成在项目构建目录，下一轮会话覆盖时再注入。中文补丁回灌、单假名和
`<alpha>` 打字机中间帧不会触发 Luna。

当前启动器默认使用 8 路 Luna 低思考并发。剧情批次每路最多 100 条；运行时捕获和 UI
文本每批最多 10 条，避免少量开发占位文拖住整批，同时让新出现的界面文字优先热刷新。
并发写回使用目录锁、原子替换和瞬时拒绝重试；进程中断后未完成租约会重新入队，不会丢文。

已审校的新下载剧情不只写入运行时词典，还会由 `patch_story_textassets.py` 精确替换
TextAsset 中的正文，同时保留 `<br>`、`<user>`、语音编号、演出命令和标签。生成报告
`build/story-textassets-report.json` 后，会自动进入会话资源覆盖清单。若当前会话已经挂载
中文剧情资源，构建器会从会话状态中读取并校验启动前的日文备份作为源，避免在中文覆盖层上
二次打补丁。

会话覆盖在用户手动启动游戏前挂载，退出后恢复本次启动前的精确字节；已有缓存会先备份，
闪退或监视器中断可用 `recover` 幂等恢复：

```powershell
py -3.10 .\scripts\session_resource_overlay.py inspect --game-root <X版游戏目录>
py -3.10 .\scripts\session_resource_overlay.py arm --game-root <X版游戏目录>
py -3.10 .\scripts\session_resource_overlay.py recover --game-root <X版游戏目录>
```

安装器按“正式全文包 → 阶段包 → 最小样”的顺序选择主词典，同时总是安装
`build/dotabyssx.runtime-full.zh-CN.txt`（存在时，否则回退到维护词典），并在安装清单中记录
`dictionaryPackage`、`runtimeDictionaryPackage` 和 `runtimeDictionarySource`。组件暂存完成后，
可先只读检查：

```powershell
.\scripts\Install-DotAbyssXRuntime.ps1 -Mode Inspect -GameRoot <X版游戏目录>
```

游戏退出后安装：

```powershell
.\scripts\Install-DotAbyssXRuntime.ps1 -Mode Install -GameRoot <X版游戏目录>
```

安装结果会生成 `backups/runtime/<时间戳>/install-manifest.json`。按该清单恢复：

```powershell
.\scripts\Install-DotAbyssXRuntime.ps1 -Mode Restore -GameRoot <X版游戏目录> -ManifestPath <install-manifest.json>
```

核心 UI 资源补丁独立安装和恢复：

```powershell
.\scripts\Invoke-DotAbyssXRuntimeAssets.ps1 -Mode Inspect
.\scripts\Invoke-DotAbyssXRuntimeAssets.ps1 -Mode Build
.\scripts\Invoke-DotAbyssXRuntimeAssets.ps1 -Mode Install
.\scripts\Invoke-DotAbyssXRuntimeAssets.ps1 -Mode Restore -ManifestPath <install-manifest.json>
```

已下载贴图的汉化补丁独立构建、安装和恢复：

```powershell
& "$env:LOCALAPPDATA\CodexTools\dotabyss-localization\.venv\Scripts\python.exe" `
  .\scripts\patch_texture_assets.py build `
  --manifest ..\translation-work\texture-audit\localized\localized-manifest.json

& "$env:LOCALAPPDATA\CodexTools\dotabyss-localization\.venv\Scripts\python.exe" `
  .\scripts\patch_texture_assets.py install `
  --manifest ..\translation-work\texture-audit\localized\localized-manifest.json `
  --game-root <X版游戏目录>
```

## 2026-08-02 当前安装状态

- 所有自然语言日文都按正常文本处理；只排除代码占位符、格式标签、演出命令和逐字动画的
  不完整中间帧，不再用 NG / 敏感词规则跳过正文。
- 主数据、核心 UI、贴图与已下载剧情统一进入会话覆盖。当前清单为 46 个目标文件，挂载后
  哈希匹配数 46/46、冲突数 0。
- `mas_1001000501` 的 30 条剧情正文已写入 TextAsset 补丁并通过重新打开验证。
- 字体默认使用 Windows `msyh.ttc`；桥接器 `0.4.0` 创建微软雅黑动态 TMP 字体，按译文
  动态补字并支持多图集材质页，同时支持 `MicrosoftYaHei / Original` 热切换。该版本已通过
  离线构建与 58 项回归测试，等待下一次用户手动启动后的字体创建、动态图集增长、当前画面
  刷新和无闪退实机验收。
- 常驻监听器会在游玩中自动发现新下载文本、触发本机 Codex CLI Luna，并把通过门禁的译文
  原子写入 live 词典；桥接器约 2 秒内重载并刷新仍存活的当前 TMP 文本对象。
- live 词典中的 568 条逐字动画碎片已清除，持续同步不会再把这些历史碎片写回。
