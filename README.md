<p align="center">
  <img src="docs/images/icon_256.png" width="112" alt="LocalLiveSub icon">
</p>

<h1 align="center">LocalLiveSub</h1>

<p align="center">
  <b>本地 AI 实时字幕 / 实时翻译</b><br>
  系统声音或麦克风 → 本地语音识别 → 本地翻译 → 桌面悬浮字幕条
</p>

<p align="center">
  <a href="https://github.com/wioponsen/LocalLiveSub"><img src="https://img.shields.io/badge/GitHub-wioponsen%2FLocalLiveSub-181717.svg" alt="GitHub"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-3FB6A8.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/platform-Windows%2010%2F11-1B2E3B.svg" alt="Platform">
  <img src="https://img.shields.io/badge/python-3.10%2B-3776AB.svg" alt="Python">
  <img src="https://img.shields.io/badge/offline-100%25-2E8F84.svg" alt="Offline">
  <img src="https://img.shields.io/badge/version-v0.5.1-3FB6A8.svg" alt="Version">
</p>

---

LocalLiveSub 是一款 Windows 桌面工具：实时采集**系统声音**（WASAPI loopback）或**麦克风**，用本地模型完成语音识别（faster-whisper）与翻译（可选 NLLB-200 多语种或 OPUS-MT 中英快速），在桌面顶部以歌词式悬浮字幕条显示原文与译文；同时支持字幕记录、SRT/TXT/Markdown/JSON 导出、分段录音与全局快捷键。除首次下载模型外，全程离线运行，不上传任何音频或文本。

## 功能特性

- **实时字幕**：说话时原文即时刷新（「半句刷新」间隔可调）；句末先显示原文，译文完成后自动补上
- **本地识别与翻译**：faster-whisper（`small` / `medium` / `large-v3-turbo`）+ 可选翻译后端：NLLB-200 600M（多语种）或 OPUS-MT 中英快速模式（en↔zh，模型约 80MB/方向、CPU 更快）；NVIDIA 显卡自动加速，失败自动回退 CPU
- **悬浮字幕条**：无边框、置顶、半透明；默认点击穿透（锁定）；解锁后可拖动并调整字号、原文颜色、译文颜色（各 13 种预设）；位置自动记忆
- **实时翻译开关**：关闭后仅显示识别原文（不加载翻译模型）；运行中切换立即生效
- **翻译侧优化**：说话中的半句（partial）只翻译最新一版，旧结果自动丢弃；最终句（final）始终完整翻译。源语言与目标语言相同或纯数字/符号等无需翻译时跳过翻译模型，直接把原文作为译文显示（字幕一条不少）
- **音源开关与设备**：「系统音源」「麦克风音源」各带独立开关（默认开系统音源、关麦克风音源），下拉框实时枚举系统的输出/输入设备；运行中可随时切换
- **字幕记录与导出**：SQLite 落库；导出 SRT / TXT / Markdown / JSON；双时间戳（系统时间 | 相对开始时间）
- **分段录音**：手动「开始录音 / 结束录音」，按来源保存 16k WAV 与对应字幕；支持多来源混音
- **全局快捷键**：开始/停止、开始录音/结束录音、显示字幕条、实时翻译，默认不绑定，可一键填充推荐组合
- **系统托盘**：点击最小化按钮缩到托盘继续后台运行；点击窗口关闭按钮（✕）停止引擎并正常退出；右键菜单含全部常用操作，并显示已设置的快捷键
- **模型下载进度与镜像回退**：日志区显示下载进度条（模型名、网址、大小、百分比），可随时 ✕ 中断；官方站不可达时自动回退 HuggingFace 镜像

## 界面预览

### 主界面（运行中）

实时字幕预览、字幕记录（双语 + 双时间戳）、左侧全部设置与运行日志，顶部一行可切换「实时翻译」与开始/停止。

![主界面运行中](docs/images/main_running.png)

### 桌面悬浮字幕条

无边框置顶的半透明字幕条：原文与译文分行显示，像歌词一样底边固定；锁定后点击穿透，解锁后顶部出现字号/颜色/锁定/关闭操作栏（下图）。

| 锁定状态（点击穿透） | 解锁状态（可拖动 + 操作栏） |
|---|---|
| ![悬浮字幕条锁定](docs/images/ov_locked.png) | ![悬浮字幕条解锁](docs/images/ov_unlocked.png) |

### 首次使用：模型下载进度与镜像回退

下载模型时在左下角日志区显示模型名、网址、大小与进度条；无法访问官方站时自动改用镜像；点 ✕ 立即中断并停止本次开始流程。

![模型下载进度](docs/images/download_progress.png)

### 其他窗口

| 快捷键设置（可一键填充推荐快捷键） | 托盘右键菜单（显示已设快捷键） |
|---|---|
| ![快捷键设置](docs/images/hotkey_dialog_recommended.png) | ![托盘菜单](docs/images/tray_menu.png) |

![关于](docs/images/about.png)

<details>
<summary>启动初始界面</summary>

![初始界面](docs/images/main_log.png)

</details>

## 快速开始

### 方式一：下载 Release（推荐）

1. 前往 Releases 页面下载最新的 `LocalLiveSub.zip`，解压到任意目录（例如 `D:\LocalLiveSub\`）。
2. 双击 `LocalLiveSub.exe` 启动。
3. 首次点击「开始」时会自动下载模型（约 2.2 GB，存放于 exe 同级的 `models\` 目录）。也可以把已下载好的 `models\` 文件夹直接拷到 exe 同级目录离线使用。
4. 如果官方 HuggingFace 站点无法访问，程序会自动改用镜像 `https://hf-mirror.com`；也可在 `huggingface_mirrors.txt` 中追加镜像地址。

### 方式二：从源码运行

环境要求：Windows 10/11、Python 3.10+（推荐 3.11）。GPU 可选：NVIDIA 显卡（≥ 8GB 显存）可启用 CUDA 加速；没有 GPU 时使用 `small` 模型也能用 CPU 实时运行。

```powershell
git clone https://github.com/wioponsen/LocalLiveSub.git
cd APP
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python run.py
```

> GPU 加速需要额外安装 CUDA 运行时：`pip install nvidia-cublas-cu12 nvidia-cudnn-cu12`（已安装 NVIDIA 驱动即可）。
> 若 `pip install PyAudioWPatch` 失败，可先安装其 [wheel](https://github.com/s0d3s/PyAudioWPatch/releases)。

## 使用方法

1. **打开音源**：看视频/网课打开「系统音源」；面对面/自己说话打开「麦克风音源」；会议双方都说话则两个都打开。下拉框可选具体设备（「↻」重新枚举设备），默认跟随系统当前输出/输入。
2. **选择语言与翻译引擎**：源语言（默认自动检测）、「翻译为」以及「翻译引擎」（默认 NLLB-200 多语种；中英互译可改选 OPUS-MT 快速模式）。
3. **调整识别参数**：按需拉动「断句静音」「句子合并窗口」「半句刷新」滑块，或在右侧数值框直接输入数值（默认 600 / 0 / 900 ms 适合多数场景；长句（超过 12s）会在下一个 ≥300ms 的自然停顿处收尾，最长硬切 25s）。
4. **点击「开始」**：状态变为「正在运行」后开始识别；顶部「实时翻译」可随时开关。
5. **显示字幕条**：打开「悬浮字幕条」卡片标题右侧的「显示字幕条」开关。
   - 默认**锁定**：点击穿透、不挡鼠标，不显示操作栏。
   - 在面板取消勾选「锁定字幕条」后可拖动字幕条（位置会记住），顶部出现操作栏：字号 A− / A+、原文/译文颜色、锁定、关闭；滚轮也可调字号，Esc 隐藏。
6. **导出字幕**：点击「字幕记录」卡片右下角的「导出字幕」保存为 SRT / TXT / Markdown / JSON。
7. **录音**：点击「开始录音」/「结束录音」，每段录音保存在 `record/<时间戳>/`（WAV + 字幕副本）；「混音…」可把多来源 WAV 合成一个文件。
8. **全局快捷键**：点顶部「快捷键设置」，为 4 个功能录入组合键（默认全部未设置）；点「推荐快捷键」可一键填入推荐组合：

   | 功能 | 推荐快捷键 |
   |---|---|
   | 开始 / 停止 | `Ctrl+Alt+S` |
   | 开始录音 / 结束录音 | `Ctrl+Alt+R` |
   | 实时翻译 | `Ctrl+Alt+T` |
   | 显示/隐藏字幕条 | `Ctrl+Alt+O` |

9. **启动等待**：首次使用或模型未下载时，点「开始」后需等待所需模型（语音识别 + 开启翻译时的翻译模型）全部下载并加载完成，状态才会变为「正在运行」；期间可点进度条右侧 ✕ 中断。
10. **托盘与退出**：点窗口最小化（—）会缩到托盘继续运行（点击托盘图标可重新打开）；点窗口关闭（✕）会停止识别/翻译引擎并正常退出程序。

## 界面参数说明

界面里的每个滑块右侧都配有一个数值框：拖动滑块或直接在数值框中输入数值，两者会实时同步并立即保存设置（运行中修改也立即生效，除非特别注明「下次启动生效」）。

### 顶部控制栏

| 控件 | 说明 |
|---|---|
| 快捷键设置 | 打开全局快捷键设置弹窗（开始/停止、开始录音/结束录音、显示字幕条、实时翻译） |
| 语音转文字（ASR） | 始终开启（不可取消），是识别与翻译的基础 |
| 实时翻译 | 实时翻译开关：关闭后仅显示识别原文、不加载翻译模型；运行中切换立即生效（打开时后台加载翻译模型） |
| 状态 | 就绪 / 正在启动… / 正在运行 / 正在停止… / 已停止 / 启动失败（见日志） |
| 开始 / 停止 | 启动或停止识别与翻译；首次会等待所需模型全部下载/加载完成才进入「正在运行」 |

### 「音频与模型」卡片

| 参数 | 默认 | 说明与用法 |
|---|---|---|
| 系统音源（开关 + 下拉） | 开 | 采集电脑正在播放的声音（WASAPI loopback）。下拉只列出系统的**声音输出设备**，默认「跟随系统」；选错输出设备会导致录不到声音（12 秒无信号会在日志警告） |
| 麦克风音源（开关 + 下拉） | 关 | 采集麦克风输入。下拉只列出**输入设备**（优先 WASAPI），默认「跟随系统」 |
| 刷新设备（↻） | — | 重新枚举当前的输入/输出设备（插拔耳机、麦克风后点一下即可刷新列表） |
| 语音识别模型 | `large-v3-turbo` | `large-v3-turbo` 精度速度最平衡（约 1.6GB）；`medium` 显存更省；`small` CPU 也能实时（约 0.5GB）。**仅启动时生效**，运行中下拉框锁定 |
| 运行设备 | 自动（优先 GPU） | `自动` 优先用 NVIDIA 显卡（CUDA int8_float16），不可用自动回退 CPU；也可强制 `CPU`。**仅启动时生效** |
| 断句静音 (ms) | 600 | VAD 静音容忍：连续静音超过该时长才判定「一句结束」。调小出句快但长句易被切碎；调大更稳但出句慢。滑动/输入范围 300–2000，步进 50 |
| 长句收尾（内置） | 12 s → 300 ms | 连续说话超过 12s 后改用 300ms 静音阈值，在自然短停顿处收尾（避免 20s 硬切）；最长单句 25s 兜底 |
| 句子合并窗口 (ms) | 0 | 一句话中途换气/短暂停顿不超过该窗口就拼回同一句；0 = 不合并。总被切成几段时调到 800–1500。范围 0–3000，步进 100 |
| 半句刷新 (ms) | 900 | 说话过程中「正在说的半句」重新识别并刷新预览的间隔。调小预览更新更勤但更耗 CPU/GPU；调大更省资源但半句刷新更慢。**不影响句子结束后的最终结果**。范围 300–3000，步进 100 |

### 「语言」卡片

| 参数 | 默认 | 说明与用法 |
|---|---|---|
| 源语言 | 自动检测 | 音频语言；不确定就选「自动检测」，已知语言时可指定以提升准确率 |
| 翻译为 | 中文（简体） | 目标语言；关闭「实时翻译」时不可选。与源语言相同时不会加载翻译模型，直接把原文作为译文显示（改选其他语言后立即生效） |
| 翻译引擎 | NLLB-200（多语种） | `NLLB-200（多语种）`：支持 200 种语言（模型约 650MB）；`OPUS-MT（中英快速）`：仅中英互译（en↔zh，模型约 80MB/方向、CPU 更快），其他语言组合会跳过翻译并显示原文。**仅启动时生效**（运行中锁定） |

### 「悬浮字幕条」卡片

| 参数 | 默认 | 说明与用法 |
|---|---|---|
| 显示字幕条（标题右侧开关） | 关 | 显示/隐藏桌面悬浮字幕条（等同托盘菜单「显示/隐藏字幕条」） |
| 字号 | 26 px | 字幕条文字大小（14–72 px）；解锁后滚轮也能调。原文/半句行按语言自适应：英文等拉丁文字比中文（CJK）自动放大约 22%，避免英文显得过小；**候选译文与上一句译文同字号、加粗并带投影**，候选原文加粗并带投影 |
| 背景不透明度 | 72 % | 字幕条底色面板的不透明度（0–100%）；调到 0 为纯透明背景（只显示文字）；调低只让背景更透，不影响文字清晰度；调整只改样式不移动字幕位置 |
| 文字不透明度 | 100 % | 原文/译文文字的不透明度（20–100%）；默认 100% 保证可读性，可单独调淡文字 |
| 原文颜色 | 灰 | 字幕条中原文行颜色，13 种预设可选（黑/白/红/蓝/绿/黄 + 暖黄/琥珀橙/天蓝/草绿/浅紫/薄荷/柔粉） |
| 译文颜色 | 白 | 字幕条中译文行颜色，13 种预设可选（黑/白/红/蓝/绿/黄 + 暖黄/琥珀橙/天蓝/草绿/浅紫/薄荷/柔粉） |
| 锁定字幕条 | 勾选 | 勾选 = 点击穿透、不可拖动、不显示操作栏；取消勾选后可拖动字幕条（位置自动记住），顶部出现操作栏（A−/A+、颜色圆点、锁定、关闭） |
| 字幕条显示原文 | 勾选 | 取消勾选后字幕条只显示译文（隐藏原文行） |

### 「字幕记录」卡片

| 控件 | 说明 |
|---|---|
| 开始录音 / 结束录音 | 需先点「开始」；每段录音保存在 `record/<时间戳>/`（各来源 WAV + 对齐后的 `subtitles.srt/txt/md/json` + `session.json`），可多次开始/结束。WAV 实时追加写入（每帧），`subtitles.*` 在每句识别/翻译完成时重写（不是固定定时器），`session.json` 在停止录音时写入 |
| 混音… | 选择某次录音目录，把多来源 WAV 合成 `audio_mix.wav` |
| 录音目录 | 打开 `record/` 目录 |
| 导出字幕 | 把当前字幕记录导出为 SRT / TXT / Markdown / JSON |
| 清空当前记录 | 清空界面列表并删除当前会话的数据库记录 |

### 「运行日志」与底部

- **运行日志**：显示模型加载进度、下载进度条（模型名、网址、已下载/总大小、百分比，右侧 ✕ 可中断）、迁移/导出/警告/错误信息。普通警告只写日志，不弹窗。
- **模型目录**：显示当前模型目录（可用「打开目录」打开，或用「迁移模型…」迁移到其他磁盘并切换模型目录；当前目录没有模型文件时也可直接切换目录）。
- **程序目录**：显示 `livesub.db`、`settings.json` 所在目录（固定保存在程序目录，不参与模型迁移）。

## 模型说明

| 模型 | 大小 | 说明 |
|---|---|---|
| `large-v3-turbo`（默认） | ~1.6 GB | 精度与速度平衡最好 |
| `medium` | ~1.5 GB | 显存更省 |
| `small` | ~0.5 GB | CPU 也能实时 |
| NLLB-200 600M ct2 int8 | ~0.65 GB | 翻译模型（多语种），引擎选 NLLB-200 且开启翻译时自动下载 |
| OPUS-MT en↔zh ct2 int8 | ~80 MB/方向 | 中英快速翻译模型，引擎选 OPUS-MT 且开启翻译时自动下载 |

模型首次使用自动从 HuggingFace 下载到程序目录 `models\`（也可在界面底部用「迁移模型…」迁移到其他磁盘）。可手动下载 `mobiuslabsgmbh/faster-whisper-large-v3-turbo`、`JustFrederik/nllb-200-distilled-600M-ct2-int8` 或 OPUS-MT 模型（`Zoowr/opus-mt-en-zh-ct2-int8` 放入 `models\opus-mt-en-zh-ct2\`、`jiangzhuo9357/opus-mt-zh-en-ct2` 放入 `models\opus-mt-zh-en-ct2\`）离线使用。

## 常见问题

| 现象 | 处理 |
|---|---|
| 首次下载很慢 / 官网无法访问 | 程序会自动回退镜像 `https://hf-mirror.com`（可在程序目录 `huggingface_mirrors.txt` 追加镜像；一旦某镜像成功，后续模型下载会优先使用该镜像，除非它也失效）；进度条右侧的 ✕ 可立即中断下载并停止本次开始流程 |
| GPU 未启用 / 报 cuDNN 错误 | 安装 `nvidia-cublas-cu12 nvidia-cudnn-cu12`；程序会自动回退 CPU，也可在面板把「运行设备」设为 CPU 并使用 `small` 模型 |
| 提示找不到 WASAPI loopback 设备 | 确认系统有可用的扬声器/耳机，或改用「麦克风」 |
| 字幕有延迟 | 使用 GPU + `large-v3-turbo` 通常 1–2 秒；调小「断句静音」可更快出句 |
| 一句话被切成几段 | 把「句子合并窗口」调到 800–1500 ms，或增大「断句静音」；长句（>12s）现在会在自然短停顿处收尾 |
| 外放时麦克风重复识别 | 外放时选「系统声音」；使用麦克风时建议戴耳机 |
| 翻译为空 | 翻译模型可能仍在后台加载，稍等即可；查看左下角运行日志 |
| 源语言与目标语言相同 | 不会加载翻译模型，字幕直接以原文显示；若要翻译请把「翻译为」改成其他语言 |
| 选择了 OPUS-MT，但目标语言不是中文/英文 | OPUS-MT 仅支持中英互译，其他语言组合会跳过翻译并显示原文；请把翻译引擎改回 NLLB-200（多语种） |

更多问题、打包说明与开发细节见 [docs/开发文档.md](docs/开发文档.md)，架构设计见 [docs/方案设计.md](docs/方案设计.md)。

## 打包（开发者）

```powershell
pip install pyinstaller
pyinstaller LocalLiveSub.spec --noconfirm
```

产物为 `dist\LocalLiveSub\LocalLiveSub.exe`（单目录 onedir），已带应用图标、VAD 模型与镜像配置；`livesub.db`、`settings.json`、`models\`、`record\` 均位于 exe 同级目录。详见 [docs/开发文档.md](docs/开发文档.md)。

## 更新记录

### v0.5.1
- 长句断句优化：连续说话超过 12s 后改用更短的 300ms 静音阈值，在自然短停顿处收尾（不再等到 20s 硬切）；最长单句默认 25s 兜底（旧版默认 20s 自动迁移）
- 悬浮字幕条：候选中文译文与上一句译文同字号（不再 0.74× 缩小），候选原文/译文加粗并带投影，更醒目
- 主窗口「实时字幕」预览：候选原文/译文加粗并使用青色高亮，与上一句区分
- 录音说明：WAV 实时写入；`subtitles.*` 在每句 ASR/翻译完成时重写（非固定间隔）

### v0.5.0
- 新增「翻译引擎」选择：NLLB-200（多语种）或 OPUS-MT（中英快速，仅 en↔zh，模型约 80MB/方向，CPU 更快；支持 GPU 优先/CPU 回退）
- OPUS-MT 复用下载进度/镜像回退/中断取消；不支持的语种组合自动跳过翻译并显示原文
- 界面截图/关于页版本更新为 v0.5.0

### v0.4.0
- 悬浮字幕条：背景不透明度与文字不透明度分开设置（背景可调至 0，即纯透明背景）
- 原文/译文颜色预设扩展到 13 种（新增黑、白、红、蓝、绿、黄等高对比颜色）
- 英文等拉丁文字在原文/半句行按语言自动放大约 22%，显示更清晰
- 翻译侧优化：半句（partial）只翻译最新一版，最终句（final）始终完整翻译；同语种/纯数字符号跳过不必要的翻译但字幕照常显示
- 修复解锁字幕条后拖动位置可能水平偏移的问题

## 技术栈

- **界面**：PySide6（Qt 6）
- **语音识别**：faster-whisper / CTranslate2
- **翻译**：NLLB-200 distilled 600M（CTranslate2 int8，多语种）或 OPUS-MT（CTranslate2 int8，中英互译）+ SentencePiece
- **语音活动检测**：Silero VAD（ONNX Runtime）
- **音频采集**：PyAudioWPatch（WASAPI loopback）+ python-sounddevice
- **模型下载**：Hugging Face Hub
- **存储**：SQLite

## 项目主页

- GitHub：https://github.com/wioponsen/LocalLiveSub

## 作者

- **wioponsen**
- 邮箱：wioponsen@gmail.com
- GitHub：https://github.com/wioponsen/LocalLiveSub

## 致谢

感谢以下开源项目与模型（详见程序内「关于」页面）：

- [faster-whisper](https://github.com/SYSTRAN/faster-whisper) / [CTranslate2](https://github.com/OpenNMT/CTranslate2)（MIT）
- [OpenAI Whisper](https://github.com/openai/whisper) 语音识别模型（MIT）
- [NLLB-200](https://huggingface.co/facebook/nllb-200-distilled-600M)（Meta AI，CC-BY-NC 4.0）
- [OPUS-MT](https://huggingface.co/Helsinki-NLP)（Helsinki-NLP，Apache-2.0）
- [Silero VAD](https://github.com/snakers4/silero-vad)（MIT）
- [ONNX Runtime](https://onnxruntime.ai/)（MIT）
- [PySide6 / Qt for Python](https://doc.qt.io/qtforpython-6/)（LGPL-3.0）
- [PyAudioWPatch](https://github.com/s0d3s/PyAudioWPatch)（MIT）、[python-sounddevice](https://github.com/spatialaudio/python-sounddevice)（MIT）
- [SentencePiece](https://github.com/google/sentencepiece)（Apache-2.0）、[Hugging Face Hub](https://github.com/huggingface/huggingface_hub)（Apache-2.0）
- NumPy（BSD-3-Clause）、SQLite（Public Domain）

## 许可证

本项目代码以 [MIT License](LICENSE) 开源。

> 说明：软件会下载并加载第三方模型，模型本身遵循各自许可（例如 NLLB-200 为 CC-BY-NC 4.0，仅限非商业用途；Whisper 为 MIT）。使用时请遵守对应模型许可。程序图标（`livesub/assets/icon.*`）为本项目原创设计，可随项目一并使用。
