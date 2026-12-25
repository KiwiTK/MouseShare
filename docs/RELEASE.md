MouseShare v0.8.57 · 共享麦克风上线：Opus 压缩、按需采集门控与虚拟声卡一键安装加固 / Microphone sharing: Opus compression, demand-gated capture and hardened virtual-cable setup

本版在 v0.8.56 基础上正式加入跨机共享麦克风，并把 oink 思路里的三处关键体验补齐：

- **共享麦克风**：「共享音频」页新增独立的「共享麦克风」区块（独立开关与角色：麦克风源 / 麦克风端，角色会同步给对端；与扬声器共享互不影响）。接收端优先把对端麦克风灌入虚拟声卡（Windows：VB-CABLE 的 `CABLE Input`，macOS：BlackHole 2ch），未安装时自动回退本机扬声器「仅监听」；设备下拉框可选「自动（虚拟声卡优先）」「本机扬声器（仅监听）」或指定设备。协议与数据通道新增 `microphone` / `mic_role` / `mic_demand`；采集走 soundcard（48 kHz / 16 bit，双声道麦克风可协商为单声道）。
- **Opus 压缩**：新增 `mic_codec`（PyAV 19.1.0 + libopus，48 kHz / 20 ms 帧、VOIP 模式，单包不超过 960 字节，wire v2 header + 2 字节长度前缀）；发送端优先 v2，缺少解码组件或初始化失败时自动回退 v1 裸 PCM，接收端两种都能收，缺 Opus 组件时给出明确拒绝原因。
- **按需采集门控**：接收端探测本机「会议/录音软件是否真的在用虚拟麦克风」（macOS 14.4+ 用 CoreAudio 进程级输入运行状态，老系统回退 `gone`；Windows 枚举 `CABLE Output` 的 WASAPI 会话是否有 Active 会话），状态变化即通过 `mic_demand` 上报，8 秒 TTL、6 秒心跳；麦克风源仅在对端有消费者时才采集并占用麦克风，否则完全释放麦克风（本机麦克风指示灯不常亮）；探测结果未知或走「仅监听」回退时不门控。状态栏会分别提示「等待对端的会议/录音软件使用虚拟麦克风」「请把麦克风选为 CABLE Input 后才会接收对端麦克风」。
- **虚拟声卡一键安装加固**：Windows 提权前先校验 `VBCABLE_Setup_x64.exe` 的 SHA-256 与 Authenticode 签名者指纹；通过 C#（`IMMDeviceEnumerator` + `IPolicyConfig.SetDefaultEndpoint`）对安装前 6 组默认播放/录音设备快照，安装后恢复被安装程序改动的默认设备；安装后轮询 `Get-PnpDevice` 的 `VBAUDIOVACWDM*`，仅当驱动状态非 OK 且问题码为 10/14 或退出码 3010 才提示需要重启，否则「驱动已生效，无需重启」。新增归属回执 `mic_driver_receipt.json`：只有 MouseShare 自己安装的驱动才会显示「卸载由 MouseShare 安装的虚拟声卡」按钮并可应用内卸载（`-u -h`）；系统里已有的他人安装版本只使用、不接管、不可卸载。
- **打包与依赖**：新增依赖 `av==19.1.0`（PyAV，内含 libopus，仅 Windows/macOS）；Windows 安装包与 macOS `.app` 由 `scripts/build.py` 自动收集 `av` 的二进制/子模块/数据；`THIRD_PARTY.md` 补充 PyAV / FFmpeg / libopus 许可说明。
- 验证：全量 605 passed / 30 skipped，ruff 全绿；新增 `test_mic_codec.py`、`test_mic_demand.py` 并扩充 `test_microphone.py` / `test_audio_driver.py`（麦克风与驱动相关测试共 79 项）。**Windows 侧的 UAC 提权、默认设备恢复、驱动状态判定与卸载流程建议在 Windows 真机实测一轮**；Opus 与按需门控需两端都升级到 v0.8.57 才生效（v1 PCM 仍可互通）。

**English** — v0.8.57 adds microphone sharing between computers along with three hardening pieces: Opus compression, demand-gated capture, and a hardened one-click virtual-cable setup. The audio tab gains an independent microphone section (separate toggle and source/sink roles synced to the peer, independent of speaker sharing); the receiving side routes the peer's mic into a virtual cable (VB-CABLE `CABLE Input` on Windows, BlackHole 2ch on macOS) and falls back to local speakers for monitoring. Streams are compressed with Opus (PyAV 19.1.0 + libopus, 48 kHz / 20 ms, at most 960 bytes per packet, length-prefixed v2 framing) with automatic fallback to v1 PCM; a sink missing the Opus component refuses with an explicit reason. Sinks probe whether a local meeting/recorder app is actually consuming the virtual mic (per-process CoreAudio input state on macOS 14.4+, WASAPI session enumeration for `CABLE Output` on Windows) and report `mic_demand`; the source only captures and holds the microphone while a consumer exists, releasing it otherwise. On Windows the installer verifies the VB-CABLE setup's SHA-256 and Authenticode signer before elevation, snapshots and restores the six default playback/recording endpoints the vendor setup would change, detects whether a reboot is really needed from the PnP device status/problem code, and records ownership so only a MouseShare-installed driver can be uninstalled in-app. Adds `av==19.1.0` (PyAV with bundled libopus) for Windows/macOS and collects its binaries in the build. Verified with 605 passed / 30 skipped and ruff clean; the Windows UAC, default-device restore and uninstall paths deserve a real-machine pass, and both ends need v0.8.57 for Opus and demand gating (v1 PCM remains compatible).

---

MouseShare v0.8.56 · 打通副 Mac / 副 Win 往主 Win 拖拽的完整跨屏闭环 / Complete the secondary-to-hub cross-screen drag handoff

v0.8.51～v0.8.55 一直在修「按键状态判活」，但真实日志表明副机武装成功、光标也到达边缘，文件仍过不去。本版定位到真正的结构性根因：收发两侧的边缘路由不对称——主 Win 作为 controller 时靠本地 `Engine.physical()` 过屏，副机处于 `receiving` 状态时却走 `Engine.flush_remote_move()`，其中的 `not injected_buttons` 门槛会在主 Win 注入左键启动 Finder / Explorer 原生拖拽后永久拦住 `route` / `return`，指针再也回不到主 Win，自然也就没有后续的松手与投递。

- **引擎边缘路由**：已武装跨屏拖拽时，允许注入的左键不阻断 `receiving` 侧边缘路由；`route` 与 `return` 两条交接路径都会发出 `drag_crossed_out`；主 Win 恢复 `local` 后物理松手发出 `local_button_up`。
- **源端跨屏交接**：`EdgePortal` 在 `receiving` 状态可用 `injected_buttons` 兜底武装；跨回主 Win 后立即发布定向 offer 并发送 `drag_enter(external=True)`；收到 `drag_end` 后清理会话，跨出后不再因按键失真误取消。
- **目标端投递**：`CrossScreenDrop` 在主 Win 显示对端文件预览，等**本机物理松手**时按当前光标落点投递，并回发 `drag_end` 让副机结束 OS 拖拽会话；协议白名单新增 `drag_end`，`drag_enter` 支持可选 `offer` / `external`。
- 验证：全量 526 passed / 30 skipped，ruff 全绿；新增 `tests/test_receiving_drag_to_controller.py`，用两台真实 TLS 引擎端到端跑通 `return` 与 `route` 两条交接路径。**需两端同时升级本版生效**。共享麦克风排下一版本。

**English** — Releases v0.8.51–v0.8.55 kept chasing button-state detection, but real logs showed that even after arming succeeded and the cursor reached the screen edge, files still failed to arrive. The actual root cause is a structural asymmetry in edge routing: when the hub Windows PC is the controller, crossing is decided by local `Engine.physical()`, whereas a secondary machine in `receiving` state goes through `Engine.flush_remote_move()`, whose `not injected_buttons` gate permanently blocks `route`/`return` once the hub injects button 1 to start a native Finder/Explorer drag. The pointer can never return to the hub, so no release or drop ever follows.

- **Engine**: while an armed cross-screen drag is active, an injected left button no longer blocks `receiving`-side edge routing; both `route` and `return` handoffs emit `drag_crossed_out`, and a physical button-up in `local` state emits `local_button_up`.
- **Source**: `EdgePortal` can arm using `injected_buttons` while `receiving`, publishes a targeted offer and sends `drag_enter(external=True)` as soon as the pointer crosses back to the hub, and clears on `drag_end`; after crossing out it no longer cancels on unreliable button readings.
- **Target**: `CrossScreenDrop` shows a preview of the incoming files on the hub and delivers them at the current cursor on **local physical release**, replying with `drag_end` so the secondary ends its OS drag session. Protocol now allows `drag_end` and optional `offer`/`external` on `drag_enter`.
- Verified with 526 passed / 30 skipped, ruff clean, plus two new end-to-end tests over real dual TLS engines covering both `return` and `route` handoffs. **Both ends must run v0.8.56.** Microphone sharing is planned for the next release.

---

MouseShare v0.8.55 · 修复副 Mac Finder 拖拽期按键状态失真导致武装被静默取消 / Keep macOS armed drags alive through Finder's drag session

v0.8.54 的日志显示副 Mac 的 `NSDragPboard` 兜底武装已成功，但 0.3 秒后 `armed-move` 打点出现 `buttons=[] native=0`，`refresh()` 误判鼠标已松手并在 0.18 秒后静默 `cancel()` 武装；此后光标采样与引擎跨屏判定全部停止，文件始终过不去。本版修复按键状态来源并补全取消诊断。

- **按键状态多源兜底**：macOS `native_button_held()` 在 `CGEventSourceStateHIDSystemState` 之外，依次查询 `CGEventSourceStateCombinedSessionState` 与 `NSEvent.pressedMouseButtons() & 1`，任一为真即认为左键按住，覆盖 Finder `NSDraggingSession` 隐藏原始 HID 按键的情况。
- **取消原因可见**：新增 `drag arm hold lost`（含 `physical/qt/native` 三个按键源分量）与 `drag arm canceled reason=button_not_held` 诊断打点，消除「武装成功却没有后续」的日志盲区。
- 验证：全量 521 passed / 30 skipped，ruff 全绿，模拟 Linux 平台原生拖拽测试通过。共享麦克风列为下一版本计划。

**English** — v0.8.54 logs showed that `NSDragPboard` fallback arming succeeded on the secondary Mac, but 0.3 s later `armed-move` reported `buttons=[] native=0`: `refresh()` mistook this for a mouse release and silently cancelled the arm after 0.18 s, stopping both cursor sampling and the engine's edge crossing. macOS `native_button_held()` now also checks `CGEventSourceStateCombinedSessionState` and `NSEvent.pressedMouseButtons() & 1` so a Finder `NSDraggingSession` cannot hide the held button. New `drag arm hold lost` and `drag arm canceled` diagnostics expose all three button sources and the cancellation reason. 521 passed / 30 skipped, ruff clean. Microphone sharing remains planned for the next release.

---

MouseShare v0.8.54 · 修复副 Mac / 副 Win 武装后仍拖不到主 Win / Fix armed drags stalling on secondary macOS and Windows hosts

v0.8.53 中两台副机的 `NSDragPboard` / `sensor dragEnter` 兜底武装均已生效（`native drag arm {"armed": true}` / `source begin_drag`），但之后始终没有 `source drag_enter`：新的诊断日志显示两次武装都发生在 `state=receiving`，而引擎在 `receiving` 分支会丢弃本地移动采样，导致指针永远到不了跨屏边缘判定。本版针对这一共同根因修复，同时补强 macOS 拖拽期光标采样与跨平台 CI 测试。

- **共同根因（副 Mac + 副 Win）**：`Engine.physical()` 在 `state in {'receiving', 'standby'}` 下遇到已武装的跨屏拖拽时，立即 `release(True)` 收回控制权并让当前移动采样直接进入边缘判定；不再把本地 Finder / Explorer 拖拽移动当作远端注入事件吞掉。
- **副 Mac 专属**：`NSDragPboard` 兜底武装限定本机 `local` 状态，避免远端注入按键触发残留拖拽板误武装；HID tap 静默时用 Quartz `CGEventGetLocation` 读取系统光标位置合成 move 采样，驱动跨屏交接；交接期松手判定认系统级按键状态，避免误判已松手。
- **跨平台 CI 与诊断**：`arm_from_native_drag` 的平台门槛收敛到 `mac_drag_board()`，Windows/Linux 上测试可真正执行兜底逻辑、生产行为不变；新增 `armed-move` / `native drag cursor sample` / `drag arm canceled` 打点，便于下一版若仍复现时一次定位。
- 验证：全量 519 passed / 30 skipped，ruff 全绿，模拟 Linux 平台原生拖拽测试通过。共享麦克风列为下一版本计划。

**English** — In v0.8.53 the fallback arming on both secondary macOS and Windows succeeded (`native drag arm` / `source begin_drag`), yet no `source drag_enter` followed: diagnostics show arming happened while `state=receiving`, where the engine discarded local move samples so the pointer could never reach the cross-screen edge check. This release fixes that shared root cause: an armed drag in `receiving`/`standby` now immediately reclaims control and feeds the current sample into edge detection. On macOS, `NSDragPboard` arming is restricted to `local` state, Quartz `CGEventGetLocation` samples the cursor when the HID tap goes quiet during a Finder drag, and release detection also consults system-level button state. The platform gate for native-drag tests now lives in `mac_drag_board()` so Windows/Linux CI exercises them properly with unchanged production behavior. Extra `armed-move` / `native drag cursor sample` diagnostics were added. 519 passed / 30 skipped, ruff clean. Microphone sharing is planned for the next release.

---

MouseShare v0.8.53 · 副 Mac / 副 Win 往主 Win 拖拽源端兜底武装 / Arm cross-screen drags on secondary macOS and Windows hosts

本版针对 v0.8.52 实测仍存在的「副往主拖不过去」：诊断日志显示副 Mac 的 Finder 原生拖拽从未触发 Qt `Tool` 感应带、副 Win 在 `receiving` 状态下建立的武装被引擎状态变化立刻取消。两处都在源端修复，接收端与 Mac 落点逻辑保持不变。

- **副 Mac → 主 Win（NSDragPboard 兜底武装）**：感应带没有收到 `dragEnterEvent` 时，主动从 `NSDragPboard` 读取 Finder 正在拖拽的文件路径，结合系统级鼠标按键状态和边缘区域主动 `begin_drag()`；用 `changeCount` 识别拖拽板内容代次，避免把上一次拖拽的残留内容误武装。
- **副 Win → 主 Win（保住武装 + HID 按键兜底）**：已武装的跨屏拖拽不再被 hub 进入导致的 `flow` / `control_context` 变化提前 `cancel()`；Windows OLE 拖拽期间用 `GetAsyncKeyState(0x01)` 兜底上报左键，避免 raw-input 间歇漏报导致感应带消失或拖拽被拒。
- **诊断补全**：新增 `native drag arm` / `sensor dragEnter` / `begin_drag refused` / `drag arm canceled` 等打点，下一版若仍复现可直接从 `drag-diagnostics.txt` 定位拦截点。
- 验证：新增 5 项源端兜底与状态容忍测试；全量 514 passed / 30 skipped，ruff 全绿。共享麦克风仍按计划后置。

**English** — Fixes the remaining "drag from a secondary machine to the hub Windows PC" failure in v0.8.52. Diagnostics showed that Finder's native drag on a secondary Mac never reaches the Qt `Tool` sensor, while on a secondary Windows PC a drag armed during `receiving` was immediately cancelled as the engine's `flow` changed. On macOS, the source now falls back to `NSDragPboard` plus system-level button state to arm the drag, guarded by `changeCount` so stale pasteboard contents cannot trigger it. On Windows, armed drags survive engine `flow` changes and `GetAsyncKeyState(0x01)` keeps the left button reported throughout an OLE drag. Extra diagnostic lines pinpoint arming and refusal reasons. 514 passed / 30 skipped, ruff clean. Microphone sharing stays deferred.

---

MouseShare v0.8.52 · 跨屏拖拽落点在松手瞬间锁定、副往主 offer 抗剪贴板抖动 / Capture the drop target at release, keep drag offers alive

本版继续修 v0.8.51 实测仍失败的两处：副设备往主 Win 拖不过去、Mac 上落点始终在桌面（即使松手时指针在访达文件夹窗口上方）。

- **Mac 落点永远回退桌面（时序根因）**：旧实现在**文件字节传输完成之后**才解析指针落点，此时远端注入光标早已移动、引擎也可能退出 `receiving`，再读指针自然指向桌面；且原生粘贴要过 `unchanged()` 的焦点/活动计数快照，远端持续注入事件时必然失效，最后只能走桌面兜底。现在在**松手瞬间**（`drag_release` 帧）用 Quartz 窗口几何 ↔ Accessibility `AXPosition`/`AXSize` 捕获指针下的访达窗口/文件夹快照（`capture_drop_target`），随 `file_request` 的 pending 一起传递；字节到达后按快照**直投该文件夹**，或按窗口号重新 `AXRaise` 置前并强制访达原生粘贴，完全绕开 `unchanged()`。
- **副往主静默失败（源端脆弱点）**：Windows OLE 拖拽结束会把 `CF_HDROP` 写进本地剪贴板，改变剪贴板序列号，导致刚发布的**定向 offer 被 `tick()`/`content_changed()` 回收**，接收端索取时源端回「源剪贴板已变化」。现在拖拽 offer 带 `drag` 标记被 pin 住，不受剪贴板抖动影响；`file_request` 不再误判 `sequence_changed`，接收端短等 `drag_drop` 的精确 offer（150 ms）再投递。
- **可导出诊断**：源端武装/帧/offer、接收端帧/落点/共享开关状态/`choose_offer` 结果、`file_request` 拒绝原因、传输 pending 匹配结果，全部写入配置目录 `drag-diagnostics.txt`（Mac：`~/Library/Application Support/MouseShare/`，Windows：`%LOCALAPPDATA%\MouseShare\`）；状态栏直接给出「共享文件开关未开启」「未收到文件 offer」等明确原因。若复现时仍失败，把该文件发来即可一次定位。
- 验证：新增落点快照、按快照直投、AX 置前强制粘贴、offer 抗剪贴板抖动、release/drop 帧顺序等测试；全量 509 passed / 30 skipped，ruff 全绿。共享麦克风仍按计划后置。

**English** — Two remaining failures after v0.8.51: dragging from a secondary machine toward the hub Windows PC, and Mac drops always landing on the desktop even when released over a Finder folder window. The root cause of the latter is timing: the destination was resolved *after* the file transfer finished, when the injected cursor had already moved and `unchanged()`'s focus/activity snapshot was stale, so the desktop fallback always won. The receiver now snapshots the Finder window/folder under the pointer at the release frame (Quartz geometry matched against Accessibility `AXPosition`/`AXSize`) and either copies straight into that folder or re-raises the exact window and forces a native Finder paste. On the source, Windows OLE writes `CF_HDROP` at the end of a drag, changing the clipboard sequence and retracting the just-published targeted offer; drag offers are now pinned, and the receiver briefly waits for the exact offer from `drag_drop`. A `drag-diagnostics.txt` file in the config directory records the whole chain for one-shot diagnosis. 509 passed / 30 skipped, ruff clean. Microphone sharing stays deferred.

---

MouseShare v0.8.51 · 拖拽落点精确到访达窗口、屏幕录制权限并入系统权限向导 / Precise Finder drop targets and one-time permission setup

本版在 v0.8.50 的「副设备 → 主 Win 拖拽」修复（精确 offer 绑定、全 peer 文件共享判定）基础上，继续修好两处实测问题：

- **Win → Mac 拖拽时访达文件夹窗口变成桌面、文件落到桌面（本次核心）**：接收端的半透明拖拽预览是置顶 Qt 窗口，既会被当成鼠标落点窗口，显示时还可能让 MouseShare 抢前台、把访达文件夹挤到后面；而旧落点解析依赖「访达 front window」的 AppleScript，实测未获自动化授权（-1743），访达窗口也不提供 `AXDocument`，必然回退桌面 —— 所以在文件夹里松手也进桌面。现在预览窗口加 `WindowDoesNotAcceptFocus`、显示前后恢复原前台应用，落点判定跳过 MouseShare 自身窗口；用 Quartz 窗口几何 ↔ Accessibility `AXPosition/AXSize` 精确匹配**指针下那个访达窗口**（已在本机 Finder 实测命中），`AXRaise` 把它置前，交由访达原生粘贴落进该窗口；桌面 / Dock / 其他应用下仍直投桌面，若合成粘贴被拒则兜底投桌面，文件不会丢。也不再触发 AppleScript 的自动化授权弹窗。Win → Win 走资源管理器 COM 路径，本来就不受影响。
- **屏幕录制权限并入「系统权限」**：权限向导现在是三项（辅助功能、输入监控、**屏幕录制**），各自显示真实状态并打开对应系统设置页，提供「重启 MouseShare」按钮 —— 安装后一次开完三项、重启即生效；软件安装后首启按三项权限判定自动弹向导（原来只看两项键鼠权限）。音频页那个单独的「打开屏幕录制权限设置」按钮已删除，音频自检只报告状态、不申请权限，提示改为指向「系统权限」；README / 安装说明 / 共享说明 / 验收清单同步更新。
- 验证：新增覆盖「预览窗口不是落点」「访达窗口不误投桌面」「AXRaise 命中正确窗口」「三项权限向导与重启按钮」等测试；全量 501 passed / 30 skipped，ruff 全绿。这轮访达窗口粘贴路径建议安装新版后实机验证一次；共享麦克风仍按计划后置。

**English** — Builds on v0.8.50's fix for dragging from a secondary machine toward the hub Windows PC. Win → Mac drag now lands in the Finder folder window under the pointer instead of always the desktop: the drag preview no longer steals focus or counts as a drop target, Quartz window geometry is matched against Accessibility `AXPosition`/`AXSize` to find the exact Finder window (verified on a real Finder), and `AXRaise` brings it forward for the native paste, with a desktop fallback if paste is refused. The old AppleScript front-window lookup needed Automation approval (-1743) and is no longer used. Screen Recording permission joins Accessibility and Input Monitoring in the single System Permissions guide with a Restart MouseShare button; the first launch after install prompts based on all three, the audio page's separate permission button is gone, and the audio self-test only reports status. 501 passed / 30 skipped, ruff clean. Microphone sharing stays deferred.

---

MouseShare v0.8.50 · 跨屏拖拽反向修复（主 Win 作为接收端）/ Fix drag & drop toward the hub machine

- **副设备 → 主 Win 拖不过去（本次核心）**：0.8.49 的拖拽在「主 Win 作源端」双向成功、但任何副设备往主 Win 拖都没有效果。根因在 hub 的多会话环境：源端 `deliver_cross_screen()` 用 `offer_files()` **广播**文件 offer，接收端 `CrossScreenDrop` 只调 `control.action('paste')`，由 `choose_offer()` 挑「时间戳最新的 offer」。副设备只有一个对端（主 Win），永远选中正确的；主 Win 有多个对端，剪贴板复制粘贴会持续留下别的设备的 offer，于是 `file_request` 发给了错误的机器，拖放源收不到请求，文件自然不出现。同时 `sharing_allowed('files')` 仍按旧的 `network.session`（单个选中对端）判定，而剪贴板早已改为全 peer 判定。
- 按 oink 的 `DragKey` 思路改为精确投递：`offer_files(paths, sessions=[目标])` 只向拖拽目标发布 offer 并返回 offer id；`drag_drop` 帧携带该 id（协议校验为 32 位 hex，可选以兼容旧端）；接收端记住 `drag_enter` 的源 session 与 offer id，60 ms 的粘贴跳板按 `action('paste', offer=..., session=...)` 精确 claim，找不到精确 id 时至少限定在同一台源机内挑选。`sharing_allowed('files')` 改为 `clipboard_peers()` 全 peer 判定。
- 验证：新增精确 offer 绑定、定向发布、多 peer 接收端、释放帧先于 drop 帧到达、协议畸形 offer 等测试；全量 494 passed / 30 skipped，ruff 全绿。复制粘贴（双向）与共享扬声器已实测通过；共享麦克风按计划在扬声器稳定、拖拽确认后实现。

**English** — Drag & drop toward the hub: 0.8.49 worked when the main Windows PC was the source but failed for every drag from a secondary machine. The source broadcast its file offer and the receiver claimed "the newest offer"; a hub with several peers keeps live offers from other machines, so the file request went to the wrong peer. `sharing_allowed('files')` also still used the legacy single `network.session` check. Now the offer is targeted at the drag destination, `drag_drop` carries its exact id (oink's DragKey), and the receiver claims that offer from the announcing session; the files capability is peer-wide like clipboard. 494 passed / 30 skipped, ruff clean.

---

MouseShare v0.8.49 · 按 oink 重构跨屏拖拽（预览 + 显式松手 + 落点投递）、Windows 图标缓存彻底失效 / oink-style cross-screen drag with a live preview and explicit release, versioned Windows icons

- **跨屏拖拽（本次核心）**：0.8.48 用 `QApplication.mouseButtons()` 修好了感应带，但 Windows OLE 拖拽期间 Qt 一直报告左键按下，40 ms 定时器因此永远等不到「松手」，状态栏停在「已进入 XXX，松手即投递」，本机拖拽样式也不消失。参照 oink 的 `DndPreview` / `DndSourceButton` / `PrepareDrop` 设计重写为协议级状态机：指针跨屏时源端发 `drag_enter`，**对端立刻显示跟随光标的半透明拖拽预览卡片**（鼠标穿透，不影响落点）；物理左键释放由 `Engine.physical()` 经 `auxiliary` 发出显式 `drag_release` 事件，源端再发 `drag_release` + `drag_drop` 控制帧并按需提供文件；对端收到后取回字节并粘贴/直投到当时鼠标位置。取消时发 `drag_cancel` 收起预览。源端在投递时注入合成 mouse-up 结束本地 OLE 拖拽，回到原屏不再残留拖拽样式。
- **Windows 桌面图标**：相同的安装包在另一台 Win 上正常、只有升级过的机器仍「小一圈」，根因是 Windows 按 `(exe, 图标路径, 索引)` 缓存快捷方式图标，而 `MouseShare.ico` 路径每版不变，shell 一直返回旧缓存。现在安装目录附带版本化的 `MouseShare-0.8.49.ico`，`[Icons]` 全部指向它，每次升级必然 cache miss；安装器额外尝试清理 `%LOCALAPPDATA%\IconCache.db`、删除当前用户桌面的重复旧快捷方式，并在安装结束刷新 shell。**这台机器需要重新运行一次 Setup 覆盖安装**。
- 验证：新增跨屏预览、显式松手事件、取消预览、协议帧校验、engine 物理释放等测试；全量 486 passed / 30 skipped，ruff 全绿。复制粘贴（双向）与共享扬声器均已实测通过；共享麦克风仍按计划在扬声器稳定后再实现。

**English** — Cross-screen drag: 0.8.48 consulted `QApplication.mouseButtons()` to arm the edge sensors, but Windows OLE owns the drag loop so Qt never clears the left button — the 40 ms timer could never see a release and the drag stayed stuck. Rebuilt as a protocol-level state machine following oink's DndPreview / DndSourceButton / PrepareDrop: `drag_enter` on crossing makes the peer show an input-transparent ghost card that follows the injected cursor; a physical button-up becomes an explicit `drag_release` event from `Engine.physical()`, then `drag_release`/`drag_drop` frames plus an on-demand file offer; the peer fetches bytes and pastes at the pointer. `drag_cancel` dismisses the preview and a synthetic mouse-up ends the source OLE drag. Windows icons: shortcuts are cached by icon path, so the unchanged `MouseShare.ico` kept serving old artwork on upgraded machines; a versioned `.ico` is now shipped and referenced by `[Icons]`, with a best-effort icon-cache cleanup — reinstall the Setup on the affected machine. 486 passed / 30 skipped, ruff clean. Clipboard paste in both directions and speaker sharing are verified; microphone sharing stays deferred.

---

MouseShare v0.8.48 · Windows 桌面图标强制刷新、Win→Mac 粘贴直投桌面、跨屏拖拽 OLE 命中修复 / Refresh Windows desktop icons, land Win→Mac paste on the desktop, fix OLE drag arming

- **Windows 桌面图标**：0.8.47 的 `.ico` 内容已占画布 96%，但升级安装时「创建桌面快捷方式」任务默认未勾选，`[Icons]` 不会重建**已存在**的旧快捷方式，Windows 便一直沿用旧的 80% 留白图标，加上 shell 图标缓存，看起来仍是「小一圈」。现在 Windows 图标主体铺满整个画布（100%）；安装器检测到已有桌面快捷方式时无条件重建它、清除当前用户桌面上的重复旧快捷方式，并在安装结束调用 `SHChangeNotify(SHCNE_ASSOCCHANGED)` 强制刷新图标缓存。
- **Win→Mac 复制粘贴**：macOS 落点解析此前取 `CGWindowListCopyWindowInfo` 中第一个覆盖指针的窗口，实测几乎总是「程序坞」的全屏透明窗口（PID 73606），于是激活 Dock、注入 ⌘V 后文件消失。现在跳过 Dock/Window Server/壁纸等全屏覆盖层，取真正的前台窗口；落点解析总是返回文件夹（Finder 当前窗口文件夹，否则桌面目录），接收端**直接把文件复制过去**，与 Windows 侧一致，状态栏显示具体落点。
- **跨屏拖拽**：Windows 原生 OLE 拖拽期间按键状态由系统接管，raw-input 后端常常报告「没有按键」，导致 14 px 边缘感应窗口根本不显示、拖拽从未被武装。现在同时用 Qt 的 `QApplication.mouseButtons()` 判断左键、感应带加宽到 20 px；交接停在 `pending`（对端握手稍慢）时松手也会投递，不再被静默取消。武装／跨屏／松手各阶段在状态栏给出提示，便于定位。
- 验证：新增 macOS 落点过滤与直投、OLE 拖拽感应、pending 松手投递、Windows 图标填充率测试；全量 477 passed / 30 skipped，ruff 全绿。共享扬声器已由用户实测通过；共享麦克风仍按计划在扬声器稳定后再实现。

**English** — The 0.8.47 `.ico` already filled 96% of the canvas, but on upgrades the unchecked "create desktop shortcut" task left the existing shortcut untouched, so Windows kept rendering the old 80% padded artwork from its icon cache. Windows artwork now fills 100% of the canvas; the installer rebuilds any existing desktop shortcut, removes the per-user duplicate and calls `SHChangeNotify(SHCNE_ASSOCCHANGED)` to flush the shell icon cache. Win→Mac paste: the mac receiver used the first Quartz window covering the pointer, which is almost always the Dock's full-screen transparent overlay, so it activated the Dock and pasted nowhere; full-screen system layers are now skipped and a folder destination (front Finder window, otherwise the Desktop) is always resolved, with files copied directly into it. Cross-screen drag: a native OLE drag owns the button state on Windows, so the raw-input backend reported no buttons and the 14 px edge sensors never appeared; Qt's `QApplication.mouseButtons()` is now consulted too, the strip is 20 px, and a release during a slow `pending` handshake still delivers. 477 passed / 30 skipped, ruff clean. Speaker sharing has been verified by the user; microphone sharing remains deferred.

---

MouseShare v0.8.47 · 粘贴必定落到鼠标位置、跨屏拖拽交接修复、Windows 图标放大、音频自检 / Paste always lands at the pointer, drag handoff fix, larger Windows icons, audio self-test

- **复制粘贴落点（本次核心修复）**：此前文件先落到 `%LOCALAPPDATA%\MouseShare\paste-staging`，再靠「激活鼠标下窗口 + 注入 Ctrl+V」交给系统剪贴板；指针由另一台电脑驱动时前台窗口几乎不可能是鼠标落点（桌面/资源管理器会被 MouseShare 或其他窗口盖住），于是文件进了中转目录、2.5 秒后又被清理，看起来就是「文件出现又消失、桌面什么都没有」。现在 Windows 解析指针下的窗口：桌面（`Progman`/`WorkerW`）取当前用户的桌面目录（含 OneDrive 重定向），资源管理器窗口（`CabinetWClass`）通过 `IShellWindows`/`IWebBrowser2` 取其当前文件夹，然后**直接把文件复制过去**（同名自动 `（1）`，不覆盖），完全不依赖前台焦点、合成按键与剪贴板；落点不是文件夹时才回退到原来的原生粘贴。macOS 在指针位于 Finder 桌面时同样直接投递到桌面目录。
- **跨屏拖拽**：上一版虽然允许按住左键跨屏，但引擎一进入 `pending`（交接中）就会让顶栏的 `control_context`/`eligible` 检查把 `drag_paths`、`session` 全部清空，所以从未投递。现在交接期间（`pending`/`sending`）跳过这些只适用于闲置悬停的检查，指针真正进入对端、在远端松手才投递并结束本机拖拽；对端断线则立即取消。跨屏拖拽的投递同样走上面的直接落点逻辑，不再受 `activity_counter`/焦点变化导致的「窗口或操作已变化」拦截。
- **Windows 图标尺寸**：图标母版为 macOS 网格留了 100 px 透明边距（主体只占 80%），Windows 直接沿用就比别的软件小一圈。现在 Windows 的窗口/任务栏/托盘图标与 `.ico` 全部按裁剪后的主体渲染到画布 96%，macOS 仍保留原有留白；构建时单独生成 `icon-win-*.png` 供 `.ico` 使用。
- **共享音频诊断**：新增「音频自检」按钮（约 3 秒），在本机同时测试系统声音采集与默认扬声器播放，报告版本/平台、`soundcard`/`numpy`、屏幕录制权限、采集块数与峰值、播放错误，并给出结论；结果自动复制到剪贴板、保存到配置目录 `audio-diagnostics.txt`，也可命令行 `--audio-probe PATH` 输出 JSON。接收端拒绝连接时现在会把**具体原因**（未开开关/角色不对/格式不兼容/缺少播放组件）回传并显示在源电脑「共享音频」状态里，源端连接/重试错误也会显示。
- 验证：新增/更新单测覆盖直接投递、同名冲突、跨屏交接不被取消、拒绝原因回传、自检报告、Windows 图标填充率；全量 470 passed / 30 skipped，ruff 全绿。已核对 Windows 安装包内确实包含 `soundcard`、`cffi`、`numpy` 与 `mediafoundation.py.h`，排除「组件没打进包」这一原因。若仍无声，请在两端各点一次「音频自检」并把结果发来，状态栏也会指出失败环节。

**English** — Paste: files used to land in `paste-staging` and then rely on activating the window under the pointer plus a synthetic Ctrl+V; when the cursor is driven from another computer the foreground window is almost never the target, so the files appeared in the staging folder, were deleted 2.5 s later and never showed up on the desktop. Windows now resolves the folder under the pointer (the desktop via `SHGetSpecialFolderPathW`, or an Explorer folder via `IShellWindows`/`IWebBrowser2`) and copies the files there directly, with conflict-safe names, bypassing focus, synthetic keys and the clipboard; non-folder targets fall back to the native paste. Cross-screen drag: the engine's `pending` state invalidated the old context/eligibility checks and wiped the drag paths, so nothing was ever delivered; the handoff now survives `pending`/`sending` and delivers on release, reusing the same direct landing path. Windows icons now render the cropped artwork at 96% of the canvas (macOS keeps its grid margins). Added a 3-second Audio self-test button and `--audio-probe` CLI covering capture and playback, plus explicit refusal reasons sent back to the source. 470 passed / 30 skipped, ruff clean; the Windows bundle was verified to contain soundcard/cffi/numpy. If sound still fails, run Audio self-test on both machines and send the report.

---

MouseShare v0.8.46 · 修复 Windows 图标、跨屏拖放、顶栏遮挡与共享扬声器无声 / Fix Windows icons, cross-screen drag, header clipping and silent speaker sharing

- **Windows 图标**：桌面快捷方式改用安装目录里新生成的 `MouseShare.ico`（避免 Windows 图标缓存沿用旧图标）；启动时设置固定 AppUserModelID，让任务栏按新身份取图标；运行时窗口/托盘图标与构建 .ico 都来自 `assets/app-icon.png`，构建缺少母版直接失败，smoke test 也会检查该资源在包内；桌面上旧的快捷方式若仍显示旧图标，重新安装 0.8.46 即可刷新。
- **跨屏拖拽**：此前引擎规定「按住任意鼠标键不跨屏」，而拖文件时左键一直按着，所以指针根本进不了第二台电脑。现在文件拖拽武装后允许左键按住的跨屏交接；指针进入另一台电脑后继续移动，在远端松手才把文件投递并粘贴到当时的鼠标位置，同时结束本机的拖拽。
- **顶栏遮挡**：窗口最小宽度改为按顶栏实际内容动态计算（默认 680，最低不小于 660），不再把 `MouseShare`、页签和「权限已就绪」挤到文字截断。
- **共享扬声器无声**：Windows 上 `soundcard` 只在导入它的线程初始化 COM，播放/采集工作线程未初始化 COM 导致 WASAPI 调用失败且错误被吞掉。现在每个音频工作线程自行 `CoInitializeEx`；播放失败会显示在「共享音频」状态里，发送端被拒绝也会显示原因，采集失败后不再每两秒盲目重试（切换角色/开关可重试）。macOS 采集权限说明补充「授权后若仍失败请重启 MouseShare」。
- 验证：新增/更新单测覆盖拖拽跨屏条件、远端松手投递、播放错误展示、采集错误不盲重试、图标母版颜色；全量 462 passed / 30 skipped，ruff 全绿。Windows 实测需重新安装 0.8.46 后确认图标与出声；macOS 需重新授权「屏幕录制」（重建后签名变化）。

**English** — Windows shortcuts now point at a freshly built `MouseShare.ico` shipped beside the exe and the process sets an explicit AppUserModelID so the taskbar picks the new icon; runtime window/tray icons and the build-time .ico both come from `assets/app-icon.png`, the build fails if the master is missing and the smoke test verifies the bundled asset. Cross-screen file drag: edge crossing used to be vetoed while any mouse button was held, so a native file drag could never enter the second computer; a cross-screen drag now bypasses that veto, keeps moving the remote cursor, and delivers/pastes the files at the release position on the peer while ending the local drag. The header's minimum width is computed from its real content (default 680, never below 660) so labels no longer clip. Speaker sharing: on Windows `soundcard` initialised COM only on its importing thread; playback/capture worker threads now call CoInitializeEx themselves, playback errors surface in the audio status, sender refusal reasons are shown, and capture failures are not blindly retried every two seconds. 462 passed / 30 skipped, ruff clean; reinstall 0.8.46 on Windows and re-grant Screen Recording on macOS to verify.

---

MouseShare v0.8.45 · 共享扬声器：把一台电脑的系统声音实时送到另一台电脑播放 / Shared speaker: stream one computer's system sound to another

- 侧栏「共享音频」现在真正传输声音（此前只有角色控制面）：一台电脑把「本机角色」设为**扬声器源**，另一台设为**扬声器端**，两端都打开「开启共享音频」，源电脑正在播放的系统声音就会实时送到扬声器端播放。角色与开关通过既有控制连接同步，任意一端修改都会生效。
- 采集方式：Windows 用 `soundcard` 的 WASAPI 回环采集默认扬声器，无需虚拟声卡；macOS 用打包的 ScreenCaptureKit 小工具（`assets/audiocap`，源码 `scripts/macos_audiocap.swift`）采集系统声音，首次使用需在「系统设置 → 隐私与安全性 → 屏幕录制」勾选 MouseShare，页面会显示原因并提供跳转按钮。没有屏幕录制权限时不会启动采集并如实提示。
- 传输与播放：48 kHz / 16-bit / 立体声 PCM，20 ms 一块，复用现有已认证的 TLS 数据通道（不新开端口）；接收端用有界缓冲（约 200 ms，溢出丢最旧块）播放，控制延迟。每次只连接一个扬声器端，重连自动重试，切换角色、关闭开关、暂停或断线即停。
- 限制：**共享麦克风尚未实现**（按计划在扬声器装包实测通过后加入）；Linux 暂不提供共享扬声器；当前只采默认扬声器的系统声音，不采单应用音量。
- 验证：新增/重写音频单测覆盖角色、开关门控、PCM 发送与接收播放、格式拒绝、权限缺失提示、缓冲策略、Windows 回环设备匹配与平台选择；全量 456 passed / 30 skipped，ruff 全绿。macOS 播放块大小已按 CoreAudio 上限夹到 512 帧（默认扬声器实测出声正常）；真实双机出声需在授权后的两台电脑上安装实测。

**English** — The sidebar's Shared audio tab now moves actual sound (previously it was only role control). Set one computer to Speaker source and the other to Speaker sink, switch on Share audio on both, and the source's system sound plays on the sink in real time. Roles and the switch sync over the existing control connection and either side can change them. Windows captures the default speaker with `soundcard` WASAPI loopback (no virtual sound card); macOS uses a bundled ScreenCaptureKit helper (`assets/audiocap`, source `scripts/macos_audiocap.swift`) and needs Screen Recording permission, with the reason shown in the UI and a button to open the right settings pane. Audio is 48 kHz 16-bit stereo PCM in 20 ms chunks over the existing authenticated TLS data lane (no new ports), played through a bounded ~200 ms buffer that drops the oldest chunk when full. One sink at a time, automatic reconnect, stops on role change, switch off, pause or disconnect. **Microphone sharing is not implemented yet** (planned after the speaker build is installed and verified); Linux has no speaker sharing; only the default speaker's system mix is captured. 456 passed / 30 skipped, ruff clean; the macOS playback block size is clamped to CoreAudio's 512-frame limit (real default-speaker playback verified); real two-machine sound still needs an installed test with permissions granted.

---

MouseShare v0.8.44 · 文件剪贴板按需粘贴：隐藏中转与粘贴后清理 / On-demand file paste: hidden staging and cleanup

- 修复跨屏复制文件时，目标电脑**没按粘贴也会自动生成副本**：根因是「预先接收文件（≤64 MiB）」（`file_clipboard_prefetch`）开着，收到文件邀请就抢先拉取并落进可见接收目录。现在默认关闭预取，只有在本机真正按下粘贴（`Ctrl+V` / `⌘V` 或系统右键「粘贴」）时才按需拉取并粘贴到当前焦点窗口。
- **中转文件改落隐藏目录**（设置目录下 `paste-staging`，仅当前用户可访问），不再出现在 `~/Downloads/MouseShare`；粘贴成功后登记待清理：用户随后复制了别的内容（剪贴板序列变化）立即清理旧的，若剪贴板仍引用它（还想再粘一次）则保留，300 秒 TTL 兜底、退出软件时强制清空；清理只作用于中转目录内路径，不误删外部文件。
- 新增 4 个回归测试（隐藏中转落地与清理、不误删外部路径、退出清理、剪贴板变化即清）；全量 424 passed / 30 skipped，ruff 全绿。
- 升级提示：三台电脑都升级到本版才全部生效；另外两台需在设置里把「预先接收文件（≤64 MiB）」也取消勾选（设置每台独立）。

**English** — Fixed cross-screen file copies landing on the other computers before anyone pastes. With `file_clipboard_prefetch` on, every receiver pulled the offered files straight into the visible receive folder. Prefetch is now off and files are only pulled when you actually paste (`Ctrl+V` / `⌘V` or the system "Paste" menu), going straight into the focused window. On-demand payloads now land in a hidden per-user `paste-staging` folder instead of `~/Downloads/MouseShare`; they are registered for cleanup once pasted, deleted as soon as the clipboard changes to something else, kept while the clipboard still references them, and force-cleared after a 300 s TTL or on exit, with path checks confining deletion to the staging folder. 4 new regression tests; 424 passed / 30 skipped.

---

MouseShare v0.8.43 · 安装协议署名与措辞调整 / Installer license attribution and wording

- 安装协议与发布者署名由上游 `makeSail` 改为 `Kiwi`：`LICENSE`、`packaging/LICENSE-zh.txt`（安装向导第一页）、`packaging/windows.iss` 的 `AppPublisher` 与 `AppPublisherURL` 一并更新为 Kiwi / KiwiTK/MouseShare。
- 按用户要求删去协议正文中的「免费 / free of charge」字样（中英文同步）。注意：该文本基于 MIT 修改，非标准 MIT 原文；英文原文仍随软件以 `LICENSE.txt` 安装。
- 其他功能与 v0.8.42 一致（含无物理鼠标时自绘虚拟光标）。

**English** — Updated installer/publisher attribution from upstream `makeSail` to `Kiwi` across `LICENSE`, the Simplified Chinese license page, and `windows.iss` (`AppPublisher` / `AppPublisherURL`); removed the "free of charge" / 「免费」 wording from both license texts at the user's request (now MIT-derived, not verbatim MIT). Otherwise identical to v0.8.42, including the virtual cursor overlay for mouse-less Windows receivers.

---

MouseShare v0.8.42 · 无物理鼠标时绘制虚拟光标 / Virtual cursor on mouse-less Windows receivers

- 修复 Windows 11 副机未插任何物理键鼠时，跨屏过去「鼠标能动、能点，但看不到指针」的问题：Windows 检测不到 HID 鼠标会主动隐藏指针，`SendInput` 只更新坐标、不负责绘制。现由接收端自绘一个带黑描边的白色箭头光标覆盖层，跟随注入坐标显示，点击穿透到下层真实窗口。
- 触发条件与门控：共享设置 → 本机偏好新增「无物理鼠标时绘制虚拟光标」开关（仅 Windows 显示，默认开）；仅在 `GetSystemMetrics(SM_MOUSEPRESENT) == 0`（与 Windows 隐藏指针用同一信号）且处于接收控制时启用，检测到物理鼠标即自动停用，避免双光标。进入接收、移动、收回/待机与退出时同步显隐。
- 定位用 `SetWindowPos` 按物理虚拟桌面像素摆放，绕开 Qt 逻辑坐标，适配高 DPI 与多显示器（含负坐标）；跨线程沿用 `WindowsCursorShield` 的信号队列模式，input-owner 线程不直接操作 Qt 窗口。
- 诊断 `--diagnostics` 的 `input-health.json` 新增 `virtual_cursor` / `virtual_cursor_error` 字段，便于真机核对。
- 纯用户态、免驱动、免管理员，与既有免驱动设计一致；全量 421 passed / 30 skipped、ruff 全绿；新增 4 个虚拟光标门控回归测试。

**English** — Fixed the invisible pointer on Windows 11 receivers with no physical mouse attached: Windows suppresses drawing the hardware pointer without a HID mouse, while `SendInput` only moves coordinates. The receiver now draws a click-through arrow overlay at the injected position, gated by `SM_MOUSEPRESENT == 0` plus the receiving state, so a physical mouse never causes a double cursor. A new switch appears under Sharing settings on Windows only (default on); positioning uses physical virtual-desktop pixels via `SetWindowPos` for high-DPI and multi-monitor correctness. Diagnostics expose `virtual_cursor` / `virtual_cursor_error`. 421 passed / 30 skipped, 4 new regression tests.

---

MouseShare v0.8.41 · 中文许可协议与手动更新修复 / Chinese license text and manual-update fixes

- Windows 安装向导第一页的**许可协议正文中文化**：新增 `packaging/LICENSE-zh.txt`（MIT 许可证简体中文译本，UTF-8 BOM + CRLF），`LicenseFile` 指向它；英文原文以 `LICENSE.txt` 随软件安装，法律效力不丢。此前框架文案已由语言包翻译，但协议正文来自独立的英文 `LICENSE` 文件，语言包管不到。
- 安装完成页说明改为 CRLF，避免 `InfoAfterFile` 在非 Unicode 环境下的排版问题。
- **手动更新失败提示简化**：检查更新／下载失败时只显示「检查更新失败」／「下载失败」，不再把原始异常串拼进托盘菜单把菜单撑开；不弹窗、不自动重试，点击同一菜单项即为再次检查。
- **修掉更新失败的根因**：PyInstaller 打包版缺少可信根证书（Python 的 `ssl` 不读 macOS 钥匙串），访问 `api.github.com` 会报 `CERTIFICATE_VERIFY_FAILED`。现加入 `certifi` 依赖，用其 CA bundle 构造默认 HTTPS opener，并以 `--collect-data certifi` 把 `cacert.pem` 打进包；「再点一次」是真能成功的。
- 全量 417 passed / 30 skipped、ruff 全绿；新增中文协议与更新失败文案/证书相关回归测试。

**English** — The installer's license page now shows a Simplified Chinese MIT translation (with the English original still shipped as `LICENSE.txt`), and the post-install notes use CRLF for Unicode Inno Setup. Manual update failures now show a short fixed message instead of dumping the raw exception into the tray menu; no pop-ups or auto-retries. The underlying `CERTIFICATE_VERIFY_FAILED` on packaged macOS builds is fixed by bundling `certifi`'s CA set as the default HTTPS opener. 417 passed / 30 skipped.

---

MouseShare v0.8.40 · 中文安装向导、说明收进按钮与精简安装项 / Chinese installer, on-demand help and fewer setup options

- Windows 安装向导改为**全简体中文**：内置官方 `ChineseSimplified.isl` 语言包并叠加编译器自带 `Default.isl` 作基底，单语言不弹语言选择页；窗口标题、许可协议页、按钮、快捷方式与卸载入口全部中文。
- 安装选项由 3 项精简为 **1 项**（只留「创建桌面快捷方式」）；防火墙放行规则与锁屏跨屏服务改为**每台电脑默认安装**，不再需要勾选，`[UninstallRun]` 仍无条件清理。安装完成页说明同步改为中文。
- 界面里成段的灰色说明文字全部收进标题行／工具栏的 `?` 小按钮：点击弹出中文「说明」对话框，说明文字保留在无障碍描述里，信息不丢；状态反馈、空状态引导等动态文字照常显示。
- 两份安装说明去掉指向 Release 页面的链接；macOS arm64 构建从主构建矩阵拆成独立 job（`continue-on-error`），4 个可靠平台与 Release 不再被 arm64 runner 排队阻塞，arm 包后续补齐。
- 全量 412 passed / 30 skipped、ruff 全绿；新增 6 个说明按钮回归测试与 2 个中文安装包回归测试。

**English** — The Windows installer is now fully Simplified Chinese with a single optional task (desktop shortcut); firewall rules and the lock-screen service install by default on every machine and are still removed on uninstall. Long grey help paragraphs moved behind small `?` buttons that open a Chinese explanation dialog, while dynamic status text stays visible. Release links were removed from the install notes, and the macOS arm64 build was split into a non-blocking optional job so the other four platforms and the Release are no longer held up by arm64 runner queueing. 412 passed / 30 skipped.

---

MouseShare v0.8.39 · 修复三机剪贴板跨设备同步 / Fix clipboard sync across non-adjacent computers

- 复现场景：2 为主、1/3 为副时，从 1 复制文字到 3 几乎不成功，必须 1→2、2→3 逐台中转；相邻两台基本正常。
- 根因是三层单会话假设叠加：剪贴板只发给 `network.session`（随光标当前控制的设备切换）、ORIGIN 防回环标记阻断中间机自动转发、复制后跨屏导致内容被静默丢弃。
- 现在剪贴板会定向发送给所有已连接且支持共享的电脑；中间机收到的内容在网络层有界中继（`ttl=4`、`msg_id` 去重、排除来源机与原始机），**不经过本地剪贴板**，因此无需在中间机重新复制一次，也不会因鼠标跨屏丢失。
- 一并修掉另外两处单会话假设：切换当前受控设备不再丢弃剪贴板；任意一合格对端即可维持剪贴板共享，不被某个断开或旧版会话整体关掉。
- 兼容：旧版客户端的剪贴板消息照常应用一次、不参与中继；新版发给旧版只是多几个被忽略的字段。
- 范围：文字／富文本／图片剪贴板；复制文件仍按原有单目标传输流程，未改为广播。
- 仅改动 app.py / clipboard.py / sharing.py / tests/test_sharing.py；新增 3 个三机拓扑回归测试，全量 404 passed / 30 skipped。

**English** — Fixed clipboard sync between non-adjacent computers. Previously a copy only reached the single peer under the cursor, an anti-echo marker stopped the middle computer from forwarding it, and switching screens mid-send silently dropped the payload — so 1 → 3 required manually relaying through 2. Clipboard payloads are now fanned out to every connected sharing-capable peer and relayed at the network layer with a bounded TTL, message-id deduplication and source exclusion, without touching the local clipboard. Legacy clients still receive a copy once and never relay. File clipboard transfers are unchanged. Four files changed, three new three-machine regression tests, 404 passed / 30 skipped.

---

MouseShare v0.8.38 · 界面重做：顶部选项卡与紧凑布局 / UI overhaul: top tabs and compact layout

- 导航改为顶部四个选项卡（设备连接 / 共享设置 / 剪贴板 / 屏幕布局），取消左侧 128px 侧边栏；窗口从 760×600 收到 600×500，深青绿扁平配色、去掉渐变与营销文案。
- 全面收紧间距与控件：卡片内边距、圆角、按钮/输入框内边距、开关尺寸与字号统一下调；去掉每页重复的标题行；版本号、微信号、系统权限收进顶部栏右侧两行小字。
- 表单改为「控件在前、说明在后」：共享设置去掉 QFormLayout 左列标签，改紧凑行 + 双列开关网格；输入框/下拉/数字框限宽，不再拉出长条空白。
- 屏幕布局页：画布内的屏幕矩形缩到 3/4 居中（外侧画布框尺寸不变），底部按钮改自然宽度、＋/－ 缩小；「精确位置与显示大小」改两列两排（选择设备 | 显示高度、横向位置 | 纵向位置），输入控件砍到约 1/4 宽。
- 剪贴板页：两张卡片的开关统一双列排布，过长文案压缩、细节移进 tooltip（信息不丢）。
- 仅改动 4 个 UI 文件（app.py / ui.py / share_ui.py / layout_ui.py），导航索引契约与全部信号保持不变；全量 401 passed / 30 skipped。

**English** — Reworked the interface: navigation is now four top tabs (Devices / Sharing / Clipboard / Screen layout) with the 128px sidebar removed, and the window shrank from 760×600 to 600×500. Flat deep-teal palette, no gradients or marketing copy, tighter spacing and smaller controls throughout. Forms put controls before descriptions, switches sit in two-column grids, and inputs are width-limited. The layout canvas draws its screen blocks at 3/4 scale with the numeric form in a two-column, two-row grid. Clipboard options are also two-column. Only four UI files changed; navigation indices and all signals are unchanged.

---

MouseShare v0.8.37 · 纯手动更新 / manual-only update

- 托盘新增「检查更新…」：只在主动点击时请求 GitHub Releases，程序启动、定时器、后台都不检查，也没有任何弹窗、气泡或红点提示。
- 三步全由自己决定：点一次查询 → 菜单文字显示最新版本 → 再点一次才下载。下载完成后只打开文件所在文件夹（Downloads/MouseShare Updates），**不会自动运行安装程序**，何时安装由使用者自己决定。
- 下载按当前系统与架构自动选包：Windows x64 优先 Setup、便携包次之；macOS arm64 / x86_64 选 dmg；Linux x64 / arm64 选 deb、tar.gz 次之。旧版对端不受影响，与共享协议无关。
- 校验：下载前读取同一 Release 的 `SHA256SUMS.txt` 逐字节核对，缺失校验值或摘要不匹配即删除临时文件并中止；下载写入 `.part` 临时文件，校验通过后才原子改名为正式文件。
- 下载中可在托盘点同一菜单项取消；状态只通过菜单文字呈现（检查中 / 下载百分比 / 完成 / 失败原因），不打断当前工作。
- 新增 26 个测试覆盖版本解析、架构与包名映射、Release 过滤、校验和解析、哈希校验、下载落盘与清理、后台控制器只上报不安装；全量 401 passed / 30 skipped。

**English** — Added a strictly manual update path. A single tray item checks GitHub Releases only when clicked; nothing checks on startup or in the background, and there are no popups or badges. The user clicks once to check, once to download, and the app only reveals the verified file in the file manager — it never launches an installer. Each package is verified against SHA256SUMS.txt before the temporary file is renamed into place.

---

MouseShare v0.8.36 · 修复陈旧锁导致开机假活（PID 复用）/ fix stale lock hanging startup on PID reuse

- 修复开机后应用假活：进程显示在运行，但菜单栏图标不出现、双击打不开、键鼠共享失效。根因是单实例锁只记 PID，实例退出后该 PID 被系统复用给无关进程（实测 macOS 上 467 被 ctkahp 占用），新实例误判"已有实例"后死等一个永不到来的本地 socket，卡在启动阶段。
- 锁文件格式升级为 `PID|进程镜像路径`，校验持有者时比对进程路径，PID 复用被立即识破；完全兼容旧格式纯 PID 锁。
- 进程存活探测加固：macOS 用 `proc_pidpath`、Linux 用 `/proc`、Windows 用 `QueryFullProcessImageNameW` 做权威确认；EPERM 不再单独当作"存活"证据（原来为 Windows ACCESS_DENIED 加的逻辑会在 macOS 上放大误判），无可信查询渠道时保守回退。
- 新增 6 个回归测试覆盖 PID 复用、路径匹配、EPERM 确认与新旧锁格式；全量测试 375 passed / 30 skipped。

---

MouseShare v0.8.35 · macOS 菜单栏全新品牌图标（用户自绘 KIWI）+ 发布打包残留修复 / new macOS menu-bar brand icon & packaging fix

- macOS 菜单栏图标整体换新：不再使用程序内绘制的双屏矢量图案，改为用户自己设计的 KIWI 品牌图（几维鸟头 + KIWI 字样横构图，鸟尾衔接 W 中峰）。16/22/32/44/64 五个尺寸逐尺寸单独渲染、软边抗锯齿，程序内直接使用对应尺寸成品（零缩放零再加工），macOS 深浅菜单栏自动反色，白缝在每个尺寸都保持清晰（16px 成品内联备用，菜单栏实际从 22px 起挂载）。
- macOS 菜单栏图标放大：渲染居中放大填充，与相邻系统图标视觉尺寸一致，不再显小。
- 发布打包修复：清理构建产物 dist 根目录残留的 MouseShareService.exe（服务端已全量打进安装器/便携包，根目录那份是历史遗留），并把 CI 的 Release 资产上传通配收窄为仅 Setup 安装包，避免把内部构建中间件误发布到下载页。
- 兼容性说明：不同应用版本之间互通（协议版本常量），无需三台同步升级；本版主要是 macOS 视觉与发布流程修复，Windows/Linux 行为无变化。

---

MouseShare v0.8.34 · 登录交棒提速 + 安装器锁屏服务选项标注（Windows） / faster sign-in handover & installer option annotation

- 登录交棒提速：服务检测到登录（换用户）杀掉预登录 GUI 后，原先要等服务里 10 秒一次的例行检查才拉起新 GUI——登录瞬间连接已随旧 GUI 死亡，这段例行等待纯属额外断档。现在交棒同一循环内（≤2 秒）立即拉起用户身份 GUI，解锁后重连断档从约 30 秒压缩到约 10~20 秒（剩余为 GUI 冷启动与重新发现广播的固有耗时；真正的零断连需要把 TLS 连接跨进程"过户"，操作系统层面不可行）。
- 安装器「锁屏或登录前仍可被控制」选项改为中文描述并标注（副 Windows 必选）。MouseShareService.exe 一直随主程序全量打包，无需单独下载。
- 兼容性说明：不同应用版本之间互通（协议版本常量），无需三台同步升级。

---

MouseShare v0.8.33 · 第十七/十八层：两个「修复从未生效」的实锤修复（Windows） / two fixes that never actually took effect, now truly fixed

- 第十七层（0.8.32 自引入，修复从未执行过）：`WTSQueryUserToken` 返回 pywin32 的 PyHANDLE 句柄对象，第十六层代码用 raw ctypes 的 `CloseHandle` 关闭它——ctypes 无法转换 PyHANDLE，在 finally 块抛 TypeError，把已成功复制的用户令牌一并丢弃，静默回退 SYSTEM 令牌。表现为日志 `app: user token unavailable (TypeError: Don't know how to convert parameter 1)`，登录后 GUI 仍是 SYSTEM 身份、被残留清理误杀、spawn/kill 循环复活——0.8.32 症状与 0.8.31 完全一致的原因。改用 PyHANDLE 自带 `.Close()`，pywin32 句柄对象绝不传给 raw ctypes。
- 第十八层（0.8.31 起的路径修复实为无效操作）：实测 pathlib 语义，裸盘符的 `.anchor` 仍是 `C:` 而非 `C:\`——`Path('C:').anchor` 不含根分隔符，0.8.31 的「修复」是 no-op，预登录配置校验自 0.8.31 起一直用 `C:Users\...` 坏路径恒败（日志原文 `config incomplete in C:Users` 为证），预登录 GUI 从未拉起过。改为显式尾部分隔符构造 `C:\`，并补行为测试直接调用校验函数断言路径以 `C:\` 开头（此前 guard 测试只断言源码含 `.anchor` 子串，毫无约束力）。
- 验收标志（两个「首次」）：①重启停在登录界面等 ~30 秒，主 win 可直接跨屏输密码（预登录 GUI 首次真正工作）；②日志不再出现 `user token unavailable` 与 `C:Users` 字样。
- 兼容性说明：不同应用版本之间互通（协议版本常量），无需三台同步升级；建议两台 Windows 都升到本版。

---

MouseShare v0.8.32 · 第十六层：登录后 GUI 改用用户令牌拉起，修复 0.8.31 自引入的清理误杀（Windows） / post-logon GUI spawned with the real user token

- 修复 0.8.31 自引入的回归（我担责）：服务拉起登录后 GUI 用的是 winlogon（即 SYSTEM）令牌，GUI 以 SYSTEM 身份运行——而 0.8.31 新增的 SYSTEM 残留清理会把它当成预登录孤儿误杀，spawn/kill 死循环，表现为桌面 GUI 反复闪断、布局里看不到对方、跨屏失效（偶尔热键能切是清理间隙的窗口期）。
- 现在：有人登录（或登录交棒）时用 `WTSQueryUserToken` 取该会话的真实用户令牌拉起 GUI（与开机启动项身份一致，不再被清理误杀）；取不到用户令牌时回退 winlogon 令牌；无人登录的预登录路径保持 SYSTEM 令牌 + `--config-dir` 指向用户配置目录不变。
- 兼容性说明：不同应用版本之间互通（发现与会话校验用的是协议版本常量），主 win / Mac 无需同步升级；但 0.8.31 在任何 Windows 上都有同样的「重启后 GUI 被误杀、启动慢」隐患，建议两台 Windows 都升到本版。

---

MouseShare v0.8.31 · 第十五层：预登录配置路径盘符相对化修复 + 双实例修复（Windows） / drive-relative config path & dual-instance fixes

- 修复预登录跨屏不生效的根因：`Path(SystemDrive) / "Users"` 会生成盘符相对路径 `C:Users\...`（缺根分隔符，解析到服务工作目录下），配置目录校验恒败，预登录 GUI 从未被拉起（0.8.30 日志可见 `config incomplete in C:Users\Administrator\...`）。改用 `Path(SystemDrive).anchor`（`C:\`）构造绝对路径，last-user 主路径与回退扫描一并修复。
- 修复副机出现两个 MouseShare 窗口（一已连接一未连接）的两条路径：①登录瞬间服务拉起 GUI 与开机自启动项赛跑，输家等待超时后会删除仍存活的锁强行启动第二实例——现在只要锁主进程存活就一直等待，绝不删活锁；②进程存活检测遇「拒绝访问」（提权运行的锁主）误判为已死亡——现在视为存活。
- 服务会话中残留的 SYSTEM 身份预登录 GUI（服务重启后句柄丢失的孤儿）在用户登录后会被自动终结，保证登录桌面只有一个 GUI。
- 修复对刚自行退出的注入助手执行 TerminateProcess 报 ERROR_ACCESS_DENIED 的竞态：收割死进程提前到用户切换处理之前，终止操作失败仅记录不再中断循环。
- 兼容性说明：不同应用版本之间本可互通（发现与会话校验用的是协议版本常量，非应用版本），升级无需三台机器同步。
- v0.8.30（第十三层）：预登录 GUI 跳过原因写入日志（不再无声放弃）+ last-user 配置目录失效时扫描 C:\Users\*\AppData\Local\MouseShare 回退 + supervisor 轮询 10 秒→2 秒。
- v0.8.29（第十二层修复）：服务拉起 GUI 恒报 [WinError 87]——CreateEnvironmentBlock 返回 Unicode 环境块，CreateProcessAsUserW 必须带 CREATE_UNICODE_ENVIRONMENT 标志；补上后服务拉起首次真正生效（日志出现 app launched）。
- v0.8.28（第十一层，登录前跨屏）：服务记录最近登录用户名（last_user.txt），无人登录时以 SYSTEM 身份把完整 GUI 拉到控制台会话并经 --config-dir 指向真实用户配置目录（身份、配对、锁屏设置全部复用），登录瞬间交棒（先杀后拉）；支持 MOUSESHARE_CONFIG_DIR 与 --config-dir 覆盖；预登录目录校验 settings.json + identity.key 且拒绝路径穿越。
- v0.8.27：修复注入助手一连上就崩溃退出的死循环（injector spawned → app connected → 数秒后 injector exited；反复重拉）：pywin32 的 win32pipe 模块只有管道管理函数（Create/Connect/Disconnect），ReadFile/WriteFile/CloseHandle 在 win32file——此前第一次读管道即抛 AttributeError，输入记录从未被读走，锁屏注入始终收不到事件。
- 同步修正 win32file.ReadFile 的 (hr, data) 元组返回（hr 仅接受 0 与 ERROR_MORE_DATA），并替换全部 3 处管道句柄关闭调用。
- 新增静态 guard 测试禁止在管道场景误用 win32pipe.ReadFile/WriteFile/CloseHandle。
- v0.8.26：修复服务拿不到注入助手子进程句柄（PROCESS_INFORMATION.hProcess 结构体字段取出即为 int，无需 .value）与 ERROR_PIPE_CONNECTED(535) 竞态丢连接，孤儿助手堆积刷屏消失。

- 锁屏注入助手已能在锁定会话中成功启动并连回服务（v0.8.25 日志确认 injector spawned / injector starting / app connected），本版收尾两个残留 bug：
- 修复服务拿不到注入助手子进程句柄的问题（'int' object has no attribute 'value'）：PROCESS_INFORMATION.hProcess 是结构体字段、取出即为 int，无需再取 .value；此前失败导致服务每 10 秒重复拉起、堆积大量孤儿注入助手（日志刷 rejected pipe client）。升级安装时旧孤儿助手会被自动清理。
- 修复注入助手连回服务时的竞态丢连接：客户端恰好在 CreateNamedPipe 与 ConnectNamedPipe 之间连入时，ConnectNamedPipe 会报 ERROR_PIPE_CONNECTED(535)，现在视为连接成功。

- 主窗口左下角新增联系方式：「有 bug 请联系微信：kiwi37」。
- 新增锁屏控制服务（Windows，安装时勾选「锁屏时仍可控制」）：以 LocalSystem 服务常驻后台，通过复制 winlogon 令牌在控制台会话里拉起注入助手，锁屏/登录前都能接收鼠标键盘——跨屏输密码解锁成为可能。服务开机自动启动。
- 服务在用户登录瞬间直接拉起主程序，不再等开机启动项排队，解锁后即可跨屏。
- 锁屏下的注入失败改为瞬时阻断（半秒内自动恢复），不再把共享暂停 5 秒并广播不可用。
- 安装器升级时自动停掉旧主程序与旧服务，不再弹出「DeleteFile failed; code 5 → Try again」；服务安装全程写日志到 `C:\ProgramData\MouseShare\service.log`，静默失败可诊断。
- 修复三层只有 Windows 才能暴露的服务端崩溃：WTSEnumerateProcesses 读错列（把用户 SID 当进程名）、OpenProcess 用错模块（在 win32api 不在 win32process）、DuplicateTokenEx 常量归属错误（MAXIMUM_ALLOWED 不在 win32security）。此前锁屏服务每 10 秒崩溃一次、注入助手从未成功启动。新增 pywin32 用法静态 guard 测试防再犯。
- v0.8.23：注入助手的拉起（CreateProcessAsUserW）改用 ctypes 全类型声明模式，与已验证可用的主程序拉起路径一致。
- v0.8.24：pywin32 的 DuplicateTokenEx 包装层跨版本对「安全属性」参数的校验不一致，彻底绕开 pywin32——改用 ctypes 按 MSDN 原生签名直调 advapi32 的 DuplicateTokenEx（主程序拉起与注入助手拉起共用同一 helper）。此版证明令牌复制已打通。
- v0.8.25：两个拉起环节的修复——①Python 3.13 移除了 ctypes c_void_p 句柄的 int() 转换（报 invalid literal for int()），改用 .value 显式取值；②CreateEnvironmentBlock/DestroyEnvironmentBlock 在 userenv.dll 而非 advapi32（此前报 function not found），修正 DLL 归属。

Lock-screen control arrives on Windows: an optional LocalSystem service spawns an in-session injector via the winlogon token, so the locked (or pre-logon) desktop can be driven from the other computer — including typing your password. The service auto-starts on boot and launches the GUI the moment you sign in. Installer no longer pops "Try again" on upgrades (it closes old processes itself) and logs every service-install step. Also fixed a chain of Windows-only crashes in the service (wrong WTS column, wrong OpenProcess module, misattributed security constants, the unreliable pywin32 DuplicateTokenEx wrapper (token duplication now calls advapi32 directly via ctypes), Python 3.13 removing int() support on ctypes handles (now read via .value), and CreateEnvironmentBlock being resolved from userenv.dll where it actually lives), and added a footer line with the contact WeChat: kiwi37.

---

MouseShare v0.7.10 · 自由摆放与一键同步系统排列 / Free placement, apply to Windows

- 屏幕布局不再回弹：拖动到哪里就停在哪里。此前只要两块屏有任何重叠（包括把自己电脑的第二屏拖过第一屏），保存前的校验会整体回滚，看起来就像被弹回去；现在重叠只作提示「有 N 处屏幕重叠，重叠的边缘不会跨屏」，位置一律保留。
- 边缘吸附保留：靠近邻屏边缘 12 单位以内自动贴齐，黄线出现即表示该处会把光标交给对方。
- 新增「应用到系统排列」（Windows）：两块屏之间的鼠标搬运是 Windows 自己的事，软件拦不住——所以要让软件的摆放真正生效，得让系统也认同这套几何。点一下按钮（或勾「保存时自动同步」），程序按画布摆放换算成本机像素坐标，通过 Display Configuration API 先试运行校验、再写回并重排显示器；主屏自动保持在 (0,0)。macOS 没有公开接口，会提示手动调整。
- 每块屏仍标注分辨率与系统坐标（含「主屏」），跨屏判定的依据一眼可见。

MouseShare v0.7.9 · 拖动跟手、相邻可见、远端不再拖尾 / Live drag, visible adjacency, no remote lag

- 屏幕布局拖动重做：画布不再用「抓手平移」抢走拖动（抓手只在没有屏幕的空白处生效），按住的屏幕**实时跟手**移动并带吸附预览，不再松手才跳位。
- 相邻关系可视化：两台电脑的屏幕贴上时画一条黄色高亮，一眼看出光标会从哪里交出去；拆开的每块屏还标注自己的分辨率、系统坐标和主屏标记，摆错对象一目了然。
- 接收端运动合成：快速晃动／框选时，把积压的移动合并成每 4ms 一次注入。总位移不变（终点一致），但「手停了窗口还在晃、框选自己长大」的拖尾消失。
- 跨屏调试日志搬到配置目录：在配置目录放一个空的 `.edge-debug` 文件即可记录每次跨界判定和生效的屏幕摆放（Windows `%LOCALAPPDATA%\MouseShare\`，macOS `~/Library/Application Support/MouseShare/`）。

Layout dragging now tracks the cursor live (the canvas hand-drag only engages on empty space), shows a yellow stripe wherever two computers' screens actually touch, and labels each block with its resolution, system position and primary flag. The receiving side sums arriving motion and injects once per 4 ms — same total travel, no rubber-band that keeps growing after the hand stops. Edge decisions can be logged by dropping a `.edge-debug` file next to the settings.

---

MouseShare v0.7.8 · 屏幕布局可逐块拖动 / Per-monitor layout placement

- 屏幕布局改为以「显示器」为单位：双屏电脑不再被绑成一个整体，每块屏可以独立拖到画布任意位置（默认仍按系统几何排列）。
- 跨屏判定与文件投递入口改用每块屏的实际摆放矩形：把第二屏拖到另一台电脑旁边，就能和那台电脑跨屏，而不只是和它自己的另一块屏。
- 摆放结果写入布局的可选 `monitors` 字段；旧版本读到会忽略，与老配置双向兼容。显示器数量变化（拔插、改分辨率排列）时丢弃失效摆放，未保存的草稿照旧保留。
- 保存时按每块屏的实际矩形做重叠校验，压到别的屏上会被拒绝并回退。

The layout unit is now the physical monitor: a multi-monitor computer is no longer one rigid block — drag each display independently (system geometry remains the default). Crossing targets and drop entries are computed from each display's actual placement, so a split-off screen can neighbour another computer. Placements live in an optional `monitors` field that older versions simply ignore.

---

MouseShare v0.7.7 · 文件直接接收与界面紧凑化 / Flat receive folder, denser UI

- 接收文件不再新建批次文件夹：文件与文件夹直接落到所选接收目录；重名自动追加「（1）」「（2）」，已有文件保持原样。
- 界面整体收紧：默认窗口 1060×820 → 880×700，侧栏 220 → 188，页面边距与区块间距同步收窄，屏幕布局画布 330 → 290。
- 修复侧栏「屏幕布局」被误写成「文件与剪贴板」：文件页刷新待接收角标时按旧序号覆盖了导航按钮文字。
- 修复单实例死锁：进程被强杀后残留的锁文件会让之后所有实例启动失败（提示「无法启动本机控制服务」），现在自动识别并回收。

Files now land directly in the chosen receive folder instead of a per-batch subfolder; duplicates take the next free 「（1）」/「（2）」 name. The window is more compact (880×700 default, narrower sidebar and tighter spacing). Fixes the sidebar label overwritten by the inbox counter and stale single-instance lock files that blocked every restart.

---

MouseShare v0.7.6 · 精简功能与瘦身 / Trimmed features, smaller packages

- 删除游戏模式：自动全屏／游戏进程检测、进程名单页面与 F12 快捷键一并移除；收回键鼠的 Esc 快捷键保持不变。
- 删除界面里的「使用说明」按钮，以及接收端的远端光标光圈（光标识别）。
- 界面固定为简体中文，删除英文文案与语言切换设置。
- 打包瘦身：启用 strip，并移除从未加载的 Qt 插件（触摸输入、QNetworkInformation、QSslSocket 后端、SVG 与部分图像格式）。
- 附带修复开机时可能同时启动两个实例的问题：改用原子 PID 锁文件判定唯一实例。

Removed game mode (automatic fullscreen/game-process detection, the process list page and its F12 shortcut); the Esc shortcut that reclaims input is unchanged. Removed the in-app help button and the remote pointer ring on the receiving side. The interface is now Simplified Chinese only; English strings and the language switch are gone. Packages are smaller after enabling strip and dropping Qt plug-ins that are never loaded. Also fixes a rare double launch at login by switching the single-instance check to an atomic PID lock file.

---

MouseShare v0.7.5 · 修复 Windows 碰边漏触发 / Fix missed Windows edge crossings

- 修复 Windows 返回后首次快速碰边被判为零移动、持续推动边缘也无法进入另一台电脑的问题。
- 本机控制时，使用 Raw Input 补充实际显示器边缘的向外移动；普通区域继续使用原有鼠标钩子，避免重复移动。
- 软件自身带标记的返回事件会更新坐标基准；连续零位移钩子事件不会覆盖原始鼠标的向外方向。
- 保留立即交接、正确返回位置、旧移动过滤、游戏模式及按住键鼠保护。可选本机诊断增加边缘原始移动和零位移钩子的计数，继续排除键值、指针轨迹及对端身份。

Windows now detects outward Raw Input at a physical display edge while local control is active. This fixes missed crossings after a return or when the cursor is already clamped to the edge. Tagged return events update the hook coordinate baseline, and repeated zero-displacement hook events no longer erase real outward motion. Regular local motion stays on the existing hook path.

Native callback regressions cover all four edges, immediate return/re-entry, peer recovery while staying at the edge, held-input/game protection, negative monitor coordinates, stale captured motion and tagged input filtering. These tests exercise the Windows callback entry points with simulated events; physical-device acceptance remains separate.

Preview packages: Windows x64 Setup/portable ZIP, macOS arm64/Intel DMGs, Linux x64/ARM64 DEB/portable archives. Linux input requires X11. No commercial code signature or Apple notarization. Verify SHA256SUMS.txt.
