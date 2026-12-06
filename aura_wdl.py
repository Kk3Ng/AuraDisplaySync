"""识别由 Windows 动态光效启用的 ROG OMNI 灯光端点。"""
import winreg


OMNI_CHANNELS={'MI_04':'WDL_Keyboard','MI_05':'WDL_Mouse'}
LIGHTING_KEY=r'Software\Microsoft\Lighting'
HID_INTERFACE='{4d1e55b2-f16f-11cf-88cb-001111000030}'


def available_omni_lights():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,LIGHTING_KEY) as key:
            if winreg.QueryValueEx(key,'AmbientLightingEnabled')[0]!=1:
                return set()
    except FileNotFoundError:
        return set()

    import win32com.client
    wmi=win32com.client.GetObject(r'winmgmts:\\.\root\cimv2')
    devices=wmi.ExecQuery("SELECT PNPDeviceID FROM Win32_PnPEntity WHERE Present=True AND ConfigManagerErrorCode=0 "
                          "AND (PNPDeviceID LIKE '%VID_0B05&PID_1ACE&MI_04%' OR PNPDeviceID LIKE '%VID_0B05&PID_1ACE&MI_05%')")
    available=set()
    for device in devices:
        instance=device.PNPDeviceID.upper()
        if not instance.startswith('HID\\VID_0B05&PID_1ACE&MI_'):
            continue
        channel=instance.split('\\')[1].split('&')[-1]
        interface=instance.replace('\\','#')+'#'+HID_INTERFACE
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,LIGHTING_KEY+'\\Devices\\'+interface) as key:
                if winreg.QueryValueEx(key,'AmbientLightingEnabled')[0]!=1:
                    continue
        except FileNotFoundError:
            pass  # 新端点尚无单独配置时，沿用全局动态光效设置。
        if channel in OMNI_CHANNELS:
            available.add(OMNI_CHANNELS[channel])
    return available
