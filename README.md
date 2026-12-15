# Aura Display Sync 🌙

显示器睡着了，机箱里的彩虹还精神得很。你只是离开桌面一会儿，电脑还在下载，或者有个任务要跑到天亮。为了让房间暗下来，每次都得打开 Armoury Crate 找到熄灯选项，第二天还得想起来把喜欢的灯效调回去。Aura Display Sync 就是为这个小麻烦做的。

先让它在你的电脑上分别记住「我喜欢这样亮」和「现在该熄灯」。之后启动监听，Windows 通知主显示器熄灭时，它就请 ASUS LightingService 切到暗色预设。屏幕唤醒或进入调暗状态时，它恢复亮灯配置。动态灯效连同脚本一起恢复，并读取服务返回的状态核对。刚熄屏就碰到鼠标？后来的亮屏通知优先，旧请求会让位。

手动灯效优先。监听器会恢复自己随息屏关闭的灯光。你在奥创手动选择黑暗后，黑暗会跨息屏、亮屏和监听器重启保留。手动选择其他亮灯效果后，下次自动关灯会记住该效果。

星夜模式有可用灯位时，息屏会把同步组灯色设为纯黑，保持同步组启用，减少奥创在设备重新上线时再次下发黑暗的机会。若在此期间手动关闭同步组，亮屏时保留该选择。

亮屏时若星夜突然熄灭，联动会等 5 秒再核对奥创日志。仅当设备刷新结束或夜魔 X 上线后半秒内同步组被禁用、原脚本未变且没有新的配置命令时，才尝试恢复一次。日志缺失或原因不明时保留当前状态。

夜魔 X（ROG AZOTH X）在长时间熄灯后可能仍显示在线，按键却不亮。自动熄灯达到 10 分钟后，联动程序会在恢复星夜前刷新一次奥创设备，可能多等约 10 秒。若刷新期间已切换到其他亮灯效果，保留新选择。

使用 ROG OMNI 接收器时，若 Windows 动态光效已启用且键鼠属于保存的同步组，监听器会在自动恢复时检查设备状态，必要时请求 Aura 重新枚举。键鼠保持离线时，恢复只使用仍在线的灯光设备。

`python aura_controller.py watch --keep-lit` 会继续重试由监听器自己开启的恢复流程，手动黑暗仍优先。Aura 对手动选择的黑暗和服务自行切入的黑暗返回相同的状态，因此来源不明时保留当前灯效。

### Why it exists

Your monitor goes to sleep, but the RGB in your PC is still wide awake. Shutting the machine down would interrupt an overnight job. Opening Armoury Crate twice a day to turn everything off and then rebuild your favorite effect gets old quickly. This Windows utility ties lighting to the monitor’s power state. Capture your own lit and dark presets once, then start the watcher when you want them to follow the screen.

On wake, the controller restores the saved profile and, for animated effects, its script. It checks what LightingService actually applied and can retry when a device is slow to respond. It accounts for a keyboard or mouse being offline during a transition. Compatibility depends on your installation exposing the local ASUS LightingService COM interface used by the tool.

Manual effects take priority. Waking the display restores lighting only when the watcher turned it off. A manual Dark selection stays in effect across monitor power cycles and watcher restarts.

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
