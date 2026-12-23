# 运行时：卡带运行在什么环境里

这里的路径、环境变量、超时和手柄映射，机器可读的版本在 SDK 的 `python/alia/runtime.toml`（`from alia import runtime`）。掌机的启动器和电脑上的模拟器 alia-runtime 都按它运行卡带。

## 1. 沙箱

每张卡带都在沙箱（bubblewrap）里运行，环境变量从零开始，不继承系统的。卡带能看到的只有：

| 路径 | 内容 |
|---|---|
| `/cart` | 卡带自己的文件，只读；游戏文件在 `/cart/content` |
| `/save` | 存档，可写，有配额（§5） |
| `/cache` | 缓存（比如着色器缓存），可写，可能被清掉 |
| `/usr`、`/etc` | 系统本身，只读：平台基线里的库、Mesa、字体 |
| `/dev/dri`、`/dev/input` | GPU 和手柄 |
| Wayland、PipeWire 的 socket | 画面和声音，经 SDL3 直接能用 |

- 看不到用户的家目录和别的卡带。
- 没有网络，除非清单里写了 `[permissions] network = true`。
- 只能用平台基线里的系统库（`platform.md`），其余自己带。

### 环境变量

| 变量 | 内容 |
|---|---|
| `ALIA_CART_ID` | 卡带的 id |
| `ALIA_CART_DIR` | `/cart` |
| `ALIA_SAVE_DIR` | `/save` |
| `ALIA_SAVE_QUOTA_KB` | 清单里的存档配额 |
| `ALIA_LANG` | 系统语言，BCP 47 标签（现在是 `zh-CN` 或 `en`），用来选游戏自己的界面语言 |
| `XDG_CACHE_HOME` | `/cache` |
| `WAYLAND_DISPLAY`、`SDL_VIDEODRIVER=wayland` | 画面 |

`ALIA_LANG` 只在启动时给；游戏运行中用户切换语言，下次启动生效。

## 2. 画面

- 一个全屏窗口（Wayland），由系统的合成器显示。用 SDL3 开窗口就行，建议直接全屏。
- 图形接口：EGL + OpenGL ES（最高 3.1，Mesa freedreno，GPU 是 Adreno 702）。没有桌面 OpenGL 和 Vulkan 的保证。
- 屏幕（`runtime.toml` 的 `[display]`，`alia.runtime.display()`；**还没实测**，屏幕没装上）：卡带拿到一个 **1280×720 的横向窗口**，正着画就行，竖装的面板（720×1280）由系统旋转。刷新率约 **66 Hz**，不是 60：帧节奏跟垂直同步走，不要按 60 Hz 写死。
- 可选的优化：按面板的原生方向渲染，并把 `wl_surface.set_buffer_transform` 设成 `[display] transform`，合成器就能直接扫描输出，省掉一次旋转（显示控制器没有旋转单元）。
- 游戏的内部分辨率（清单的 `[display] render`）是游戏自己的事；640×360 在屏幕上正好放大 2 倍。

## 3. 输入

系统把掌机的按键做成一个标准手柄，SDL3 的 `SDL_Gamepad` 直接能用（键盘在开发时也能用）：

| 掌机 | SDL3 |
|---|---|
| A（右） | `SDL_GAMEPAD_BUTTON_EAST` |
| B（下） | `SDL_GAMEPAD_BUTTON_SOUTH` |
| X（上） | `SDL_GAMEPAD_BUTTON_NORTH` |
| Y（左） | `SDL_GAMEPAD_BUTTON_WEST` |
| 十字键、L/R、START、SELECT | 对应的按键 |
| LT、RT | 数字键，SDL 里是扳机轴（只有 0 和满量程） |
| Home、电源键、音量键 | **系统保留**，卡带收不到 |

- 系统已经在沙箱里为 SDL 设好了这个手柄的映射（`SDL_GAMECONTROLLERCONFIG`），并让 SDL 在窗口没有键盘焦点时也收手柄事件（`SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS=1`；掌机没有键盘，窗口不会得到键盘焦点）。游戏不要覆盖这两个设置。
- 不经 SDL、直接读 evdev 的程序：上 `BTN_NORTH`、左 `BTN_WEST`、右 `BTN_EAST`、下 `BTN_SOUTH`（按位置，和 Linux 内核文档一致）。
- 确认键默认是 A（右），返回是 B（下）。清单里的 `[input] confirm` 可以声明游戏自己的习惯。
- 卡带启动前就按着的键，松开之前卡带看不到，不会误触发。
- 振动：`SDL_RumbleGamepad(低频, 高频, 时长)`。低频驱动左手的马达，高频驱动右手的（和 Xbox 手柄一样）。两颗马达是一样的币形马达，所以"低频/高频"只决定哪只手感觉到，0–65535 换算成强度。
  - 也可以直接用 evdev 的 `FF_RUMBLE`（上传效果、播放、`FF_GAIN`），最多 16 个效果，同时播放时每颗马达取最强的那个。
  - 只有游戏在前台时才振动：打开快捷菜单、回到主页时马上停。
  - 时长随意：`SDL_RumbleGamepad` 的时长（最长 65535 ms）或者 evdev 效果的长度（0 = 直到停止）系统都照办，游戏不用自己续。系统内部按 3 s 一段转发给马达，游戏崩了或系统卡住时马达最多再振几秒。
  - 强度：币形马达在低电压下几乎不转，所以系统把任何不为 0 的强度从 25% 起算，剩下的范围线性铺到 100%（游戏给 50% 实际约 62%）。0 就是停。
  - 改得太快没有意义：马达起转要 50 ms 左右，强度每秒改 30 次以内就够；每段至少 60–80 ms 才摸得出来。强度不变时重复调用不会让马达停顿或重新起转。
  - 机器只插着 USB、电池电路没开的时候马达没电，`SDL_RumbleGamepad` 照样返回成功，只是不振。外接手柄以后可能没有马达，先用 `SDL_GetBooleanProperty(SDL_GetGamepadProperties(pad), SDL_PROP_GAMEPAD_CAP_RUMBLE_BOOLEAN, false)` 看一下。
  - 不提供 DRV2605L 的效果库：游戏用强度和时长自己拼。

### 运动传感器（加速度计 + 陀螺仪）

每个带运动传感器的手柄，都另有一个 evdev 设备给运动数据。用 alia-engine 的话，引擎的 `e.motion` 会包好这些；下面是自己读 evdev 时的约定。

- **怎么找**：运动设备带 `INPUT_PROP_ACCELEROMETER`，它的 phys（`EVIOCGPHYS`）和所属手柄的 phys 相同。每个手柄的 phys 都不一样，所以先找到手柄的 event 节点（SDL3：`SDL_GetGamepadPath`），读出它的 phys，再在 `/dev/input/event*` 里找 phys 相同的运动设备。
  - SDL 自己按 uniq 配对，但系统的虚拟设备设不了 uniq，所以 `SDL_GetGamepadSensorData` 拿不到数据，只能这样自己找。
- **坐标系**（手柄的坐标系，已经按机器的装配方向转好）：X 向右，Y 从屏幕正面朝外，Z 朝向玩家。机器平放、屏幕朝上时，加速度约为 (0, +1 g, 0)。
- **加速度** `ABS_X/Y/Z`：resolution 是每 g 的读数（8192），量程 ±4 g。
- **角速度** `ABS_RX/RY/RZ`：单位是千分之一度每秒，resolution 1000，量程 ±1000 °/s。绕各轴按右手定则为正。系统已经扣掉了零偏：机器静止 1 秒就自动校准。
- **时间**：每帧带 `MSC_TIMESTAMP`，单位 µs，32 位会回绕。
  - 设备每秒约 100 帧，每帧是两次 200 Hz 采样的平均；这个频率卡带不能改。
  - 挂起恢复后会一次读出积压的旧帧，按时间戳的断档把它们丢掉。
- 电脑上的模拟器（alia-runtime）也有这个设备，约定和上面一样：键盘按住 `T` `G` `R` `Y` 前后左右倾斜、`B` `M` 左右转，松开回平；电脑手柄自带运动传感器时用它的读数。振动也照上面的规则收下，显示在画面右上角，有电脑手柄就转给它。
- 没有运动传感器的环境（外置手柄、以后不带它的机器）就没有这个设备，游戏要能处理。

## 4. 挂起和恢复

用户按 Home 回到主页、熄屏、打开快捷菜单（长按 Home）时，系统**冻结**卡带的进程（SIGSTOP），恢复时解冻（SIGCONT）。冻结期间游戏的时间不走，但墙上时间在走：用 `SDL_GetTicks` 这类单调时钟算帧间隔的游戏，恢复后第一帧会看到一个很大的间隔，要做上限。

清单的 `[runtime] pause` 决定恢复时谁来显示暂停画面：

- **`"system"`**（默认）：游戏什么都不用做。恢复时系统在游戏上面盖一层"已暂停 · 按任意键继续"，用户按键后才交还给游戏。
- **`"game"`**：游戏用自己的暂停菜单。冻结前系统先发 **SIGUSR1**，0.3 秒后再冻结；恢复时解冻后发 **SIGUSR2**。游戏在 SIGUSR1 里打开自己的暂停菜单（只设一个标志，在主循环里处理），停在那里，等用户操作。

  SIGUSR1 的默认动作是结束进程，所以**只有装好了信号处理的游戏才能写 `"game"`**。

## 5. 存档

存档放在 `$ALIA_SAVE_DIR`（`/save`）。用 SDK 的存档接口，Python 和 C 读写同一套文件：

```python
from alia import save                  # 沙箱里已经有这个包
save.write("slot1", data)              # bytes；原子写入，保留前两个版本
save.read("slot1")                     # 最新的完好版本；没有就是 None
save.names(); save.versions("slot1"); save.rollback("slot1", 1); save.delete("slot1")
```

```c
#include "alia/save.h"                 // 单头文件，C99 / C++
alia_save_write("slot1", buf, len);    // 0 或 -errno
alia_save_read("slot1", buf, cap);     // 读到的字节数；放不下返回 -EMSGSIZE（先用 alia_save_size 查）
alia_save_list(names, max); alia_save_rollback("slot1", 1); alia_save_delete("slot1");
```

- **断电安全**：写临时文件 → fsync → 旧版本依次改名为 `NAME.~1~`、`NAME.~2~` → 临时文件改名为 `NAME` → fsync 目录。中途断电，读取时退回最新的完好版本。
- **配额**：写完后整个目录超过清单的 `quota_kb`，返回 `ENOSPC`（这次写入不生效）。
- **名字**：字母、数字、`.`、`_`、`-`，最长 64 个字符，不能以 `.` 开头。
- **回滚**本身也是一次写入，所以可以再撤销回来。
- 不用 SDK 也可以直接在 `/save` 里读写文件，配额照样算，但断电安全要自己保证。

## 6. 声音

- 一个输出，**48 kHz 立体声**（`[audio]`，`alia.runtime.audio()`）。用 SDL3 的音频（`SDL_OpenAudioDeviceStream`）或 ALSA 的 `default` 设备都可以；其他采样率会被重采样，最好直接用 48 kHz。
- 延迟：默认缓冲约 21 ms（1024 帧），可以申请更小的（SDL 的 sample frames 提示），最小 32 帧；游戏建议 512 帧（约 10.7 ms）。
- 系统保证打开声音不会卡住：掌机上总有一个输出；电脑上的模拟器先试一下电脑的声音，不行就让卡带静音运行。
- **系统音量**由系统管，游戏看不到也改不了；游戏只调自己内部的比例（音乐、音效）。
- 系统的通知音响起时，游戏的声音会被平滑地压低，播完恢复；按键反馈音直接叠加。游戏不用处理。
- 冻结时声音停止，恢复后接着放。
- 卡带只能播放自己的声音，不能录音，不能改别的程序的音量。

## 7. 退出

- 游戏可以自己退出（正常结束进程），系统回到主页。
- 用户在快捷菜单里选"退出"时，系统先发 SIGTERM，3 秒内没退出就 SIGKILL。要在退出前存档，就处理 SIGTERM（或者 SDL 的 `SDL_EVENT_QUIT`）。
- 卡带的标准输出和标准错误写进设备上的日志：`adb shell cat .local/share/alia/logs/ID.log`（`tools.md`）。
