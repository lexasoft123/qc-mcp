# Patchbay 中文上手指南

Patchbay 是 [qc-mcp](../README.md) 的启动器：它安装 qc-mcp（自带 Python），把服务器
注册到你的 AI 客户端，启动守护进程，还可以在桥接模式下与 Cortex Control 共享一台设备 ——
之后你只需要对 Claude（或 Codex、Cursor……）说"给我一个 Plexi 的音色"，它就会在你的
Quad Cortex 上搭出来。

这份指南只讲上手：安装、连接、把 AI 客户端接上，以及界面里每一页是干什么的。
完整的英文说明（设计、打包、守护进程的细节）在 [README.md](README.md)。

> **界面语言**：Patchbay 会跟随系统语言。系统是简体中文，第一次打开就是中文。
> 如果不是，点右上角的齿轮 → 偏好设置 → 第一组"语言"里切换。整个界面立刻切换，
> 包括安装检查、进度提示和更新消息。

## MIDI 设置与帮助

按 ⌘6（macOS）或 Ctrl+6（Windows）进入 **MIDI**。DAW 指南涵盖 REAPER、
Ableton Live 和 Logic Pro。预设计算器与 CorOS 4.2 CC 速查可离线使用。
Mini 每组有四个预设位置。复制事件不会发送 MIDI。

连接 CorOS 4.2 设备后，可检查 USB 双向端口，播放时刷新可查看输入时钟的 BPM。
修改全局设置后，先点“查看更改”，再点“应用到设备”。Patchbay 会回读验证，
这些更改无需保存预设即可保留。Windows 安装程序使用 Python 3.12 x64，安装并验证 MIDI 扩展。macOS 在扩展不可用时仍可修改硬件设置。

## MIDI 实时监视器

打开 **MIDI → 实时监视器**。macOS 用户可在 DAW 路由中安装 QC 监听驱动，然后注销并重新登录。
连接一台 QC，确认显示 **Mac → QC ✓**，保留 DAW 原有的 Quad Cortex 硬件输出。
该驱动显示所有应用向 QC 发送的消息，包括 Patchbay 自身的消息，无法区分发送应用。
停止监视或应用意外退出后，驱动会停用监听。切换设备后请重新启动监视器。
如需卸载，退出 Patchbay，仅删除 `~/Library/Audio/MIDI Drivers/PatchbayQC.plugin`，再注销并登录。

若使用手动路由，macOS 在监视期间创建虚拟端口。
支持 Windows MIDI Services 的 Windows 11 可自动创建 **Patchbay In** 和 **Patchbay Out**。
Windows 10 需要先创建同名回环端口。请先打开监视器，再启动 DAW，将带 Link 的端口留给 Patchbay。
如需直接监听，安装 [USBPcap](https://github.com/desowin/usbpcap/releases)，重启 Windows，
连接一台 QC，点击“通过 USB 监听 QC”并允许 Windows 授权。看到“电脑 → QC ✓”后，
保持 REAPER 的硬件输出为 Quad Cortex。驱动读取该设备的 USB 传输，Patchbay 只解析 MIDI
端点，不保存 USB 数据。停止监视器即可结束采集。

- 将 DAW 轨道的 MIDI 消息同时发送至 **Patchbay In**，即可查看消息。
- 要测试反向传输，请另建轨道，选择 **Patchbay Out** 作为输入，开启录音准备和监听，
  不分配硬件输出。选择通道 1–16，发送 CC 或程序变更消息（数值 0–127）。
- **场景** 通过 CC 43 直接切换已连接的 4.2 QC 的当前场景，不保存预设。再次选择原场景即可恢复。

Patchbay 不会自动转发消息。冻结显示时仍会继续接收。清空可重置最近 500 条
事件的记录。开启「显示时钟」可捕获时钟和主动感应消息。

## 脚踏开关与 QC 动态

连接 4.2 设备后，**QC 动态** 定期读取场景和模块旁路状态。此类记录没有 MIDI 字节。
两次读取之间的快速操作、状态未变化的踩踏或次要功能可能不会显示。标签表示当前绑定，
无法确定触发来源。

在 **MIDI → 脚踏开关** 查看模式、USB MIDI 和消息分配。选择 A–H 和槽位 1–12，可设置
CC 绝对值、CC 切换、CC 相对值或程序变更。相对值由旋转编码器触发。音色库或程序留空表示关闭。
应用时会核对设备会话、预设和原始槽位，再写入并回读验证。选择“无”并清除槽位即可移除消息。
Patchbay 不会自动保存预设。

## 安装

从 [Releases](https://github.com/lexasoft123/qc-mcp/releases) 下载对应平台的安装包：

- **macOS 13 及以上版本**：`.dmg`（Apple 芯片和 Intel 各一个）。已用 Developer ID 签名并经过 Apple
  公证，双击即可打开，不会有警告。
- **Windows**：`.exe`。**尚未签名**，SmartScreen 会拦一下：点"更多信息"→"仍要运行"。
  之后自动更新下载的安装包也是如此。

不需要预先安装任何东西，连 Python 都不用：Patchbay 自带 `uv`，第一次运行时它会
下载 Python（Windows 为 3.12 x64，macOS 为 3.15）并搭好环境。

## 第一次连接

1. 先用 USB 线接一台 Quad Cortex 或 Mini。如果已接入多台，请先按下方「选择设备」操作。
2. 打开 Patchbay，主页会显示一条信号路径：**Claude → Patchbay → Quad Cortex**。
   每一段只有在真正连通时才会亮。
3. 按 **安装并连接**（之后就只是 **连接**）。Patchbay 会按连接模式准备环境、注册客户端并启动守护进程。首次在 macOS 上准备桥接副本可能需要几分钟。
4. 看到"已连接 —— Claude 可以访问你的 Quad Cortex 了"就好了。

全程 **不会向你要密码**。想看每一步做了什么，去"安装"页面。

### 选择设备

只接一台且没有保存过选择时，Patchbay 会自动使用这台设备。接入多台时，先退出
Cortex Control，点击窗口顶部的 **设备** 或当前型号。根据图标、型号和序列号（如有）
选择目标，勾号表示当前选择。如果还没连接，点击 **连接**。修改前可以让 AI 调用
`device_info()` 确认设备，再读取当前预设。

- **切换设备**：先完成正在进行的操作，再从顶部菜单选择另一台。Patchbay 会重新连接
  自己启动的会话，共用此会话的客户端也会切换。外部启动的守护进程需要先断开。
- **找不到设备**：Patchbay 会记住选择并使用 USB 直连。重新插拔后设备 ID 可能改变，
  请重新选择。要恢复桥接，请只保留一台，打开 **偏好设置 → 连接 → 忘记已保存的设备**，
  再用桥接模式连接。此操作只清除选择，不会删除预设。
- **工作台**：每台设备分别保留工作台列表。切换前请保存预设修改。
- **录音或自动平衡电平**：只连接一台设备。顶部菜单无法选择 USB 音频流。
- **复制预设**：切换设备不会复制预设。先断开 Patchbay，在源设备上选好预设，
  在目标设备上保存未保存的修改，再用 [USB 传输命令](../README.md#transfer-a-preset-directly-over-usb)
  写入空位并验证。位置编号从 0 开始。中断后先检查目标位置，再决定是否重试。

### 相位

用**相位**检查并联音箱是否在混音中相互抵消。按 **⌘5**（macOS）或 **Ctrl+5**（Windows）
打开。首次进入时，操作演示会以 **Squid Vs Vixen** 的实测数据为例，逐步高亮相关控件。
演示可离线使用，不会播放音频。点击**指南**即可重看。

1. 通过 USB 连接一台 Quad Cortex。可试用出厂预设 **Squid Vs Vixen** 的 **H** 场景，
   或选择从输入 1 分成两路、每路都有音箱头和箱体的预设。留出 Send 1 和第 4 行第 8 列，调低监听音量。
2. 从**来源**选择乐句，点击**录**录制，或点击 **＋** 添加 WAV。试听干声或当前预设的音色后，点击**测量相位**。测量期间请勿切换或编辑预设和场景。
3. 有合适空位时，点击**测试并应用**，用最终立体声混音对比 Phase Doctor 设置。
   切换试听**调整前**和**调整后**。通过测试的设置会影响所有场景，仍处于未保存状态。
4. 如需移除，请在编辑网格或关闭对比前点击**撤销更改**。确认**结束对比**后无法再撤销。相位工具不会保存预设。

[查看相位图文指南](../docs/PHASING.zh-CN.md)，了解网格要求、频谱读法、立体声判定标准和故障排查。

### 云端

点击 **云端** 登录 Cortex Cloud，无需连接设备即可浏览预设和 Neural Capture。
可以让 AI 查询详情或加入账户下载队列。加入队列不会直接写入顶部选中的设备。
参见[云端指南](../docs/CORTEX-CLOUD.md)和[工具清单](../README.md#mcp-tools)。

### 桥接模式下 macOS 和 Windows 的区别

- **macOS**：IOKit 只把设备交给一个程序，所以 Patchbay 会复制一份 Cortex Control
  到本地、重新签名并注入一个小的拦截层（这就是"插桩副本"），让守护进程搭上
  Cortex Control 自己的会话。**你已安装的 Cortex Control 不会被动过。**
- **Windows**：不需要复制任何东西。守护进程在 Cortex Control 旁边打开第二个
  非独占的 HID 句柄，两边同时读写同一台设备。

两种情况下你都可以一边用 Cortex Control，一边让 AI 改预设。

## 把 AI 客户端接上

第一次运行安装时，Patchbay 会把 `quad-cortex` 注册到这台电脑上 **已安装** 的所有
客户端。之后在 **控制台 → 管理客户端…** 里增减。每个客户端写入的都是同一个条目：
`qc-mcp` 可执行文件、`--attach`、守护进程的套接字路径 —— 写进各自的配置文件，
文件的其余内容保持原样。按下 **应用** 后，对话框会告诉你每个客户端接下来怎么生效。

| 客户端 | 配置文件 | 写入方式 | 然后 |
|---|---|---|---|
| Claude Code | `~/.claude.json` | 有 `claude` 命令时用 `claude mcp add --scope user`，否则合并 JSON | 新会话立即可用；`claude mcp list` 可确认 |
| Claude Desktop | `~/Library/Application Support/Claude/claude_desktop_config.json`（Windows：`%APPDATA%\Claude\…`） | 合并到 `mcpServers` | 退出并重新打开 —— 它启动时读取该文件 |
| Cursor | `~/.cursor/mcp.json` | 合并到 `mcpServers` | 设置 → MCP 里会列出；关着就打开 |
| VS Code | `~/Library/Application Support/Code/User/mcp.json`（Windows：`%APPDATA%\Code\User\…`） | 合并到 `servers` | 命令面板 **MCP: List Servers**，启动它 |
| Zed | `~/.config/zed/settings.json`（Windows：`%APPDATA%\Zed\…`） | 合并到 `context_servers` | 重启 Zed；Agent 面板的设置里会列出 |
| **Codex** | `~/.codex/config.toml` | 单独一张 `[mcp_servers.quad-cortex]` 表，其余不动 | 新会话立即可用；`codex mcp list` 可确认 |

### Codex 用户请注意

Codex 的配置是 **TOML** 而不是 JSON，之前的版本没有把它列进来，所以"注册"这一步
对 Codex 用户来说是不完整的 —— 这就是那种"有点摸不着头脑"的感觉的来源。现在
Patchbay 会直接写 `~/.codex/config.toml`，并且只碰属于自己的那一张表。

如果你想手动检查或手动写，条目长这样（把路径换成 **管理客户端…** 对话框里显示的
真实路径）：

```toml
[mcp_servers.quad-cortex]
command = "/绝对路径/qc-mcp/.venv/bin/qc-mcp"
args = ["--attach", "--socket", "/绝对路径/daemon.sock"]
```

Windows 上路径里的反斜杠要写两个：`"C:\\Users\\你\\…\\qc-mcp.exe"`。

### 其他客户端

不在列表里的客户端，手动加同一个条目即可（JSON）：

```json
{ "mcpServers": { "quad-cortex": {
    "command": "/绝对路径/qc-mcp/.venv/bin/qc-mcp",
    "args": ["--attach", "--socket", "/绝对路径/daemon.sock"] } } }
```

真实路径在 **管理客户端…** 对话框底部，已经替你填好。仓库位置在 偏好设置 → 位置；
套接字在 macOS 的 `~/Library/Application Support/qc-mcp/`、Windows 的
`%LOCALAPPDATA%\qc-mcp\` 下。

`--attach` 很重要：它让多个客户端共用一台设备。没有它的条目（旧版 `install.sh`
写的那种）会自己去打开设备，在守护进程占用设备时就会失败 —— 控制台里琥珀色的
"自行打开设备"就是这个意思，点 **重新指向** 即可改写。

## 界面里的每一页

- **主页** —— 信号路径和一个大按钮。按钮的文字随状态变：连接、安装并连接、
  打开 Cortex Control、断开。
- **控制台** —— 三个独立模块：MCP 注册（哪些客户端有条目）、qc-mcp 守护进程
  （模式、pid、套接字、实测的每秒报告数）、Cortex Control（macOS 上还有插桩副本的
  签名状态和重新构建按钮）。模式选择器可以在运行中的守护进程上切换 自动 / 桥接 / 直连。
- **电平平衡** —— 把几个预设放到一个工作台上，Patchbay 逐个加载到设备，用方向键
  A/B 对比，用旋钮调整 **通道输出** 的电平（这个值保存在预设里，所以保存后是永久的）。
  内置四组吉他干声，每组都有 Strat（第 2 遍）和 Les Paul 两个版本。开放和弦、闷音、
  力度对比和单音均使用琴桥拾音器，以 0 dB 输入增益录制，保留原始电平。另有五段合成
  乐句。可离线试听，连接后在“来源”中选择乐句。比较场景时请使用同一段录音。
  `⌘S` 保存；"自动保存"默认关闭，因为它会直接改真实的预设文件。
- **安装** —— 七项检查（Windows 五项），每一项都是实际测量而不是存下来的标记，
  能修的旁边有"修复"。
- **日志** —— 将 HID 报告合并为设备消息，按时间从新到旧排列，可筛选发送、接收和错误。
  “发送”会标明命令来源（**MCP**、**Patchbay** 或 **Cortex Control**）。接收的消息标为 **Quad Cortex**。
  新版桥接会记录完整报告用于解码，旧日志中无法确定来源的注入消息标为 **Bridge**。
  在 macOS 上，每次启动插桩版 Cortex Control 都会开始一次新会话。在**偏好设置 → 诊断 → 保留的会话数**
  中选择 1、3（默认）、5 或 10，包含当前会话。每个会话最多保留 16 MiB。下次开启日志并启动桥接时，
  超出数量的旧会话会被删除。在访达中可以查看原始日志，`hid_log.txt.session-1` 是上一次会话。
  “清空所有日志”会清空当前日志并删除归档。
- **[相位](#相位)** —— 检查并联音箱的相位和频谱，试听 Phase Doctor 调整前后的立体声混音。

### 三种连接模式

手动选择的设备始终使用直连。忘记已保存的设备后，以下设置才会生效。

- **自动**（默认）：Cortex Control 开着就共享它的会话，没开就直接接管设备。
- **桥接**：只走 Cortex Control 的会话。macOS 上需要插桩副本运行。
- **直连**：守护进程独占设备。macOS 上必须先退出 Cortex Control。

## 更新

Patchbay 每六小时（以及启动三秒后）问一次 GitHub 有没有新版本。有的话底栏右下角会
出现一个按钮。Windows 会在后台下载并在你下次退出时安装（或者按"重启以更新"）；
macOS 会打开发布页面，由你自己安装 dmg。无论哪个平台，没有你按下按钮什么都不会装。
偏好设置里可以关掉自动检查，也可以"立即检查"。

## 常见问题

- **"USB 上没有找到 Quad Cortex"** —— 检查线缆；换一个 USB 口；确认设备已开机。
  安装页面的最后一项会告诉你它在等哪一个 USB ID。
- **macOS 上"等待 Cortex Control —— 桥接模式需要插桩副本运行"** —— 桥接模式需要插桩
  副本打开着。按主页的"打开 Cortex Control"，或者把模式切成 自动 / 直连。
- **Cortex Control 更新后桥接不工作了** —— 插桩副本和源应用版本不一致，主页和控制台
  都会提示；点"重新构建"。偏好设置里可以让它自动重建。
- **Claude 里看不到 quad-cortex** —— 控制台 → MCP 注册 看那个客户端是不是"已安装"；
  是"自行打开设备"就点"重新指向"；不在列表里就在"管理客户端…"里勾上。
- **想提交问题** —— 在偏好设置里打开“写入帧日志”，重启桥接并复现问题。分享前请检查日志中的账户和预设数据。

## 反馈

翻译和引导流程都欢迎指正：在 [GitHub Issues](https://github.com/lexasoft123/qc-mcp/issues)
开一个 issue，中文英文都可以。
