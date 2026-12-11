# Aura Display Sync 🌙

显示器睡着了，机箱里的彩虹还精神得很。你只是离开桌面一会儿，电脑还在下载，或者有个任务要跑到天亮。为了让房间暗下来，每次都得打开 Armoury Crate 找到熄灯选项，第二天还得想起来把喜欢的灯效调回去。Aura Display Sync 就是为这个小麻烦做的。

先让它在你的电脑上分别记住「我喜欢这样亮」和「现在该熄灯」。之后启动监听，Windows 通知主显示器熄灭时，它就请 ASUS LightingService 切到暗色预设。屏幕唤醒或进入调暗状态时，它恢复亮灯配置。动态灯效连同脚本一起恢复，并读取服务返回的状态核对。刚熄屏就碰到鼠标？后来的亮屏通知优先，旧请求会让位。

亮屏期间，键鼠重新接入时由 Aura 处理。解锁时若原来是星夜，随后 60 秒内被改为黑暗并持续 15 秒，监听器会尝试恢复一次。平时手动选择黑暗会保留。星夜仍被选中但被停用时，也会在设备列表稳定后尝试恢复一次。

使用 ROG OMNI 接收器时，若 Windows 动态光效已启用、键鼠属于保存的同步组，而 Aura 暂未识别它们，监听器会请求 Aura 重新枚举设备。亮屏恢复会检查键鼠同步组、星夜脚本和桥接提供的灯光可用状态。检测到缺失会在日志中报告。

亮屏时拔掉接收器，如果 Aura 重扫导致星夜被关闭，监听器会等待设备列表稳定，再为仍在线的设备恢复星夜。接收器离线时，亮屏恢复只使用仍在线的灯光设备。

若奥创在正常使用中反复把整组灯切成黑暗，可以用 `python aura_controller.py watch --keep-lit`。此模式只在显示器亮着时定期核对灯组，确认熄灭后恢复已保存的灯效。奥创里手动选择黑暗也会触发恢复，临时手动关灯可先停止监听。其他亮灯效果可照常切换。

### Why it exists

Your monitor goes to sleep, but the RGB in your PC is still wide awake. Shutting the machine down would interrupt an overnight job. Opening Armoury Crate twice a day to turn everything off and then rebuild your favorite effect gets old quickly. This Windows utility ties lighting to the monitor’s power state. Capture your own lit and dark presets once, then start the watcher when you want them to follow the screen.

On wake, the controller restores the saved profile and, for animated effects, its script. It checks what LightingService actually applied and can retry when a device is slow to respond. It accounts for a keyboard or mouse being offline during a transition. Compatibility depends on your installation exposing the local ASUS LightingService COM interface used by the tool.

Aura handles keyboard and mouse reconnections. If Starry Night stays disabled for at least 15 seconds while the monitor is on and the device list stays stable, the watcher can try to restore it once per display-on cycle.

## Set it up on your PC

Use Windows, Python 3.10+ and an Armoury Crate installation that controls your lights. In PowerShell, from this repository:

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
```

Use an **elevated PowerShell** for the following steps. Capture presets with the watcher stopped.

1. Select your usual lit effect in Armoury Crate, then run `.\.venv\Scripts\python aura_controller.py capture-on`.
2. Select the Dark effect, then run `.\.venv\Scripts\python aura_controller.py capture-off`. Switch back to the lit effect in Armoury Crate.
3. Run `.\.venv\Scripts\python aura_controller.py watch` and leave that terminal open. Let Windows turn off the monitor, then wake it to check both transitions on your devices.
4. To finish, run `.\.venv\Scripts\python aura_controller.py stop` in a second elevated terminal. If you need to reapply the saved lit preset yourself, run `.\.venv\Scripts\python aura_controller.py restore`.

The only Python dependency is pywin32. Presets live in the `aura-profiles` subfolder of `%LOCALAPPDATA%\AuraDisplaySync`. Set `AURA_DISPLAY_SYNC_DATA` to choose a different base directory. Each machine captures its own ASUS configuration.

### Coming from the combined player

Stop the old combined watcher through its original app before starting this one, so a single program controls the lights. Recapture both presets using the steps above. If you also have a compatible SAMA cooler screen, its media and backlight controls live in [SamaScreenPlayer](https://github.com/Kk3Ng/SamaScreenPlayer).

## Tests

```powershell
.\.venv\Scripts\python -m unittest discover -v
```

The tests use synthetic Windows notifications, temporary presets and a simulated lighting service. They cover rapid off/on transitions, stale commands, missing peripherals, profile validation and restore retries. MIT licensed. This is an independent project.
