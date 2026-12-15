from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import logging
import os
from pathlib import Path
import xml.etree.ElementTree as ET
import threading
import time
import uuid

STOP_NAME = r'Local\AuraDisplaySync.Stop'
WATCH_NAME = r'Local\AuraDisplaySync.Instance'
DISPLAY_GUID = uuid.UUID('6fe69556-704a-47a0-8f24-c28d936fda47')

PROFILE = Path(os.environ.get('ProgramFiles(x86)', r'C:\Program Files (x86)')) / 'LightingService' / 'LastProfile.xml'
SCRIPT = PROFILE.parent / 'script/LastScript.xml'
OMNI_LIGHTS = {'WDL_Keyboard', 'WDL_Mouse'}
AURA_HEALTH_INTERVAL = 20
AURA_LOG = Path(os.environ.get('ProgramData',r'C:/ProgramData')) / 'ASUS/ARMOURY CRATE Diagnosis/LightingService/LightingService.log'
AZOTH_REFRESH_AFTER = 10 * 60

def app_data():
    override = os.environ.get("AURA_DISPLAY_SYNC_DATA")
    path = Path(override) if override else Path(os.environ["LOCALAPPDATA"]) / "AuraDisplaySync"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _unconditional():
    pass


class DisplaySuperseded(Exception):
    """当前设备操作已被更新的显示器状态取代。"""


class DisplayIntent:
    def __init__(self):
        self._condition=threading.Condition()
        self._revision=0
        self._state=None
        self._applied=False
        self._repair_revision=None

    def publish(self,state,*,repair=False):
        # Windows 的半亮状态与亮屏同属一个目标。
        state=None if state is None else int(state!=0)
        with self._condition:
            if repair:
                if state!=1 or self._state!=1 or not self._applied:
                    return None
                self._repair_revision=self._revision+1
            elif self._revision and state==self._state:
                return None
            else:
                self._repair_revision=None
            self._state=state
            self._applied=False
            self._revision+=1
            self._condition.notify_all()
            return self._revision

    def wait_after(self,revision,timeout=None):
        with self._condition:
            if self._condition.wait_for(lambda: self._revision!=revision, timeout):
                return self._revision,self._state
            return None

    def check(self,revision):
        with self._condition:
            if self._revision!=revision:
                raise DisplaySuperseded()

    def record(self,revision,applied):
        with self._condition:
            if revision==self._revision:
                self._applied=applied

    def is_repair(self,revision):
        with self._condition:
            return revision==self._repair_revision


def read_profile_status(profile):
    group=profile.find('./device[@key="Group"]')
    mode=profile.find('./device[@key="Group"]/scene[@key="S0"]/mode')
    if profile.findtext('header')!='ASUS_AURA' or group is None or mode is None:
        raise ValueError('Aura 配置尚未就绪。')
    devices=frozenset((device.get('key'),device.text) for device in profile.findall('connecteddevice'))
    return mode.get('key'),group.findtext('isenabled'),devices


class ProfileStability:
    """键鼠拓扑发生变化后，等 Aura 稳定再检查动态脚本。"""
    def __init__(self):
        self.status=None
        self.wdl_due=None

    def display_changed(self):
        self.wdl_due=None

    def observe(self,status,now):
        previous=self.status
        if status==previous:
            return
        self.status=status
        before={name for name,_ in previous[2]} if previous is not None else set()
        after={name for name,_ in status[2]}
        if previous is not None and (before^after) & OMNI_LIGHTS:
            if status[1]=='1' and (self.wdl_due is not None or (before-after) & OMNI_LIGHTS):
                self.wdl_due=now+15
        if status[1]!='1':
            # 星夜突然熄灭。等待配置稳定后再核对原因，后续的模式变化或屏幕事件取消检查。
            dropped=(previous is not None and previous[:2]==('100','1') and status[0] in {'1','100'} and status[1]=='0')
            self.wdl_due=now+5 if dropped else None


def refresh_disabled_group(stamp):
    """只对亮转暗的异常核对一次奥创日志。证据不全或有后续操作就不干预。"""
    from datetime import datetime
    def timestamp(line):
        return datetime.strptime(line[:23].decode('ascii'),'%Y-%m-%d %H:%M:%S,%f').timestamp()
    try:
        if not 0<=time.time()-stamp<=30:return None
        with AURA_LOG.open('rb') as stream:
            size=stream.seek(0,2)
            stream.seek(max(0,size-512*1024))
            lines=stream.read(512*1024).splitlines()
        source=matched=None
        for i,line in enumerate(lines):
            if b'::RefreshDeviceManually] Out.' in line:
                source='设备刷新',timestamp(line)
            elif b'[LightingService_CBFunc] _profile =' in line:
                event=b''.join(lines[i+1:i+8])
                if b'<device_id key="0b051c25">' in event and b'<isalive>1</isalive>' in event:
                    source='夜魔 X 上线',timestamp(line)
            elif b'::put_SetProfile] In.' in line:
                matched=None
            elif source and b'::SetForS0Enabled] m_S0_enabled(1), enabled(0)' in line:
                disabled=timestamp(line)
                if 0<=disabled-source[1]<=0.5 and 0<=stamp-disabled<1:
                    matched=source[0]
                source=None
        return matched
    except (OSError,ValueError,OverflowError):
        return None


class AuraProfiles:
    """通过 ASUS 原生接口保存、切换和恢复灯效；不重启服务。"""
    def __init__(self):
        self.folder=app_data()/'aura-profiles'
        self.pending=self.folder/'restore-pending.json'
        self.folder.mkdir(exist_ok=True)

    def _mediator(self):
        import pythoncom, win32com.client
        # 后台线程在入口处初始化 COM；主线程由 pythoncom 初始化。
        return win32com.client.Dispatch('AsRogAuraService.ServiceMediator.1')

    @staticmethod
    def _is_lit_profile(profile):
        tree=ET.fromstring(profile)
        group=tree.find('./device[@key="Group"]')
        mode=tree.find('./device[@key="Group"]/scene[@key="S0"]/mode')
        return (tree.findtext('header')=='ASUS_AURA' and group is not None
                and group.findtext('isenabled')=='1' and mode is not None
                and (mode.get('key')!='1' or any(c.text!='0' for c in mode.findall('led/color'))))

    @staticmethod
    def _black_mode(mode):
        # 禁用整个同步组可能被奥创记成“黑暗”，之后键盘上线就会再次熄灯。
        leds=mode.findall('led') if mode is not None else []
        if not leds or any(led.find('color') is None for led in leds):
            raise RuntimeError('Aura 尚未报告完整灯位，暂缓熄灯。')
        mode.set('key','1')
        for led in leds:
            led.find('color').text='0'
            for field in led:
                if field.tag in {'hue','saturation','lightness'}:field.text='0.000000'

    @staticmethod
    def _is_black(tree):
        group=tree.find('./device[@key="Group"]')
        mode=tree.find('./device[@key="Group"]/scene[@key="S0"]/mode[@key="1"]')
        if mode is None or group.findtext('isenabled')!='1':return False
        leds=mode.findall('led')
        return bool(leds) and all(led.findtext('color')=='0' for led in leds)

    def _soft_pending(self):
        try:return json.loads(self.pending.read_text(encoding='utf-8')).get('soft_black') is True
        except (OSError,ValueError,AttributeError):return False

    def _external_dark(self,current,check):
        # 本程序的纯黑预设保持同步组启用。若同步组已被关闭，优先保留外部选择。
        if not self._soft_pending():return False
        if ET.fromstring(current).findtext('./device[@key="Group"]/isenabled')!='0':return False
        check()
        self.pending.unlink(missing_ok=True)
        return True

    @staticmethod
    def _script_devices(script):
        return {device.findtext('type') for device in ET.fromstring(script).findall('./viewport/group/device')}

    @staticmethod
    def _starry(script):
        return any(node.get('key','').startswith('StarSingleEff')
                   for node in ET.fromstring(script).findall('./effectList/effect'))

    @staticmethod
    def _online_script(script, members):
        """移除星夜脚本中当前无灯光目标的 OMNI 分组及其效果引用。"""
        tree=ET.fromstring(script)
        viewport=tree.find('viewport')
        if viewport is None or not any(n.get('key','').startswith('StarSingleEff') for n in viewport):
            return script
        removed=set()
        filtered=False
        for group in viewport.findall('group'):
            devices=group.findall('device')
            for device in devices:
                if device.findtext('type') in OMNI_LIGHTS-members:
                    group.remove(device)
                    filtered=True
            if devices and not group.findall('device'):
                removed.add(group.get('key'));viewport.remove(group)
        if not filtered:return script
        queue_node=tree.find('./effectProvider/queue')
        effects=tree.find('effectList')
        if queue_node is not None:
            for item in queue_node.findall('effect'):
                if item.findtext('viewport') in removed or item.get('key') in removed:queue_node.remove(item)
        if effects is not None:
            for item in effects.findall('effect'):
                if item.get('key') in removed:effects.remove(item)
        return ET.tostring(tree,encoding='unicode')

    def _restore_pair(self, current=None):
        # 断电或其他软件可能留下黑暗状态，不能把它作为下次亮屏的目标。
        partial=None
        for name in ('on','star-confirmed'):
            try:
                profile=(self.folder/f'{name}-profile.xml').read_text(encoding='utf-8')
                script=(self.folder/f'{name}-script.xml').read_text(encoding='utf-8')
                if not self._is_lit_profile(profile):raise ValueError('备份是黑暗配置')
                if ET.fromstring(script).findtext('header')!='AURA_3.0':raise ValueError('动态脚本格式不匹配')
                if name=='on' and current is not None and self._starry(script):
                    online={item.get('key') for item in current.findall('connecteddevice')}
                    saved={item.get('key') for item in ET.fromstring(profile).findall('ingroupdevice')}
                    if (online & saved & OMNI_LIGHTS) - self._script_devices(script):
                        partial=profile,script
                        continue
                if name!='on':
                    logging.warning('使用已确认的星夜备份，恢复完整灯效和已上线外设')
                return profile,script
            except (OSError,ET.ParseError,ValueError):continue
        if partial is not None:return partial
        raise RuntimeError('没有有效的亮灯配置，已保留现有备份。')

    @staticmethod
    def _online_profile(target, current, keep_current_only=False):
        """保留当前设备清单，按实时在线设备调整同步组。"""
        connected=current.findall('connecteddevice')
        if not connected:
            raise RuntimeError('Aura 尚未报告在线设备，暂缓写入同步组。')
        online={node.get('key'):node.text for node in connected}
        live_members={node.get('key') for node in current.findall('ingroupdevice')}
        saved_members={node.get('key') for node in target.findall('ingroupdevice')}
        wanted=live_members if keep_current_only else (live_members | saved_members)
        names=online.keys() & wanted
        for tag in ('connecteddevice','ingroupdevice'):
            for item in target.findall(tag):target.remove(item)
        insert_at=list(target).index(target.find('./device[@key="Group"]'))
        for tag,devices in [('connecteddevice',online.keys()),('ingroupdevice',names)]:
            for name in online:
                if name in devices:
                    item=ET.Element(tag,key=name);item.text=online[name]
                    target.insert(insert_at,item);insert_at+=1
        live=current.find('./device[@key="Group"]')
        for scene in target.findall('./device[@key="Group"]/scene'):
            mode=scene.find('mode')
            if mode is None:continue
            leds=mode.findall('led')
            for led in leds:
                if led.findtext('DeviceName') not in names:mode.remove(led)
            # 接收器热插拔时，保留当前成员自己的灯位，避免全组写入漏掉它们。
            if live is None or not leds:continue
            represented={led.findtext('DeviceName') for led in mode.findall('led')}
            previous=live.find(f'./scene[@key="{scene.get("key")}"]/mode')
            if previous is None:continue
            occupied={led.get('key') for led in mode.findall('led')}
            idx=len(mode.findall('led'))
            for led in previous.findall('led'):
                if led.findtext('DeviceName') not in names-represented:continue
                new=ET.fromstring(ET.tostring(led))
                slot=0
                while str(slot) in occupied:slot+=1
                new.set('key',str(slot));occupied.add(str(slot))
                mode.insert(idx,new);idx+=1

    @staticmethod
    def _group_matches(actual,desired):
        members={(x.get('key'),x.text) for x in desired.findall('ingroupdevice')}
        if not members.issubset({(x.get('key'),x.text) for x in actual.findall('ingroupdevice')}):return False
        names={key for key,_ in members}
        online={node.get('key') for node in actual.findall('connecteddevice')}
        offline_omni=OMNI_LIGHTS-online
        def signature(tree):
            node=tree.find('./device[@key="Group"]')
            if node is None:return None
            node=ET.fromstring(ET.tostring(node))
            # ASUS 会补回新连接的键鼠；校验已保存设备全部参数，允许额外设备。
            for scene in node.findall('scene'):
                mode=scene.find('mode')
                if mode is None:continue
                scripted=scene.get('key')=='S0' and mode.get('key')=='100'
                for order in mode.findall('effect_path_order'):
                    for entry in order.findall('order'):
                        if entry.get('key') in offline_omni:order.remove(entry)
                for led in list(mode.findall('led')):
                    if names and led.findtext('DeviceName') not in names:mode.remove(led)
                    elif scripted:
                        # 动态效果的颜色由脚本单独校验。服务也会改写灯位的 HSL 读数。
                        for field in list(led):
                            if field.tag in {'color','hue','saturation','lightness'}:
                                led.remove(field)
                # 服务可能在外设上下线后重新编号 LED，设备内的灯位顺序保持不变。
                leds=mode.findall('led')
                for led in leds:mode.remove(led);led.attrib.pop('key',None)
                for index,led in enumerate(sorted(leds,key=lambda item:item.findtext('DeviceName',''))):
                    mode.insert(index,led)
            return ET.canonicalize(ET.tostring(node,encoding='unicode'),strip_text=True)
        return signature(actual)==signature(desired)

    @staticmethod
    def _apply(obj, profile, script=None, restart_dynamic=False, dark=False, check=_unconditional, attempts=2, refresh_stamp=None, soft_black=False):
        import pythoncom
        check()
        tree=ET.fromstring(profile)
        if tree.findtext('header')!='ASUS_AURA':raise RuntimeError('Aura 配置格式不匹配。')
        func=tree.find('funcid')
        if func is None:raise RuntimeError('Aura 配置缺少操作标记。')
        group=tree.find('.//device[@key="Group"]')
        if group is None:raise RuntimeError('Aura 配置缺少同步设备组。')
        mode=group.find('./scene[@key="S0"]/mode')
        dynamic=mode is not None and mode.get('key')=='100'
        if dynamic:
            if not script:raise RuntimeError('动态 Aura 效果缺少恢复脚本。')
            if ET.fromstring(script).findtext('header')!='AURA_3.0':raise RuntimeError('Aura 动态脚本格式不匹配。')
        started=time.monotonic()
        actual=ET.fromstring(obj.get_QueryAllDeviceStatus())
        check()
        absent_omni=OMNI_LIGHTS & {item.get('key') for item in tree.findall('ingroupdevice')}
        absent_omni-={item.get('key') for item in actual.findall('connecteddevice')}
        if absent_omni:
            logging.info('Aura 当前未枚举到 %s，仅应用在线设备的灯效',', '.join(sorted(absent_omni)))
        AuraProfiles._online_profile(tree,actual,keep_current_only=dark)
        if soft_black and not dark and not AuraProfiles._is_black(actual):return
        if soft_black and dark:
            if actual.findtext('./device[@key="Group"]/isenabled')!='1':return
            # 合并在线清单时可能又加入了带颜色的灯位。
            AuraProfiles._black_mode(mode)
        connected={(item.get('key'),item.text) for item in tree.findall('connecteddevice')}
        if dynamic:
            script=AuraProfiles._online_script(script,{n.get('key') for n in tree.findall('ingroupdevice')})
            expected_script=ET.canonicalize(script,strip_text=True)
        def script_matches():
            if not dynamic:return True
            try:return ET.canonicalize(SCRIPT.read_text(encoding='utf-8'),strip_text=True)==expected_script
            except (OSError,ET.ParseError):return False
        matching=AuraProfiles._group_matches(actual,tree)
        if matching and script_matches() and not (dynamic and restart_dynamic):
            logging.info('Aura 已处于目标完整配置，跳过重复初始化（状态确认 %.2f 秒）',time.monotonic()-started)
            return
        func.text='1'
        xml=ET.tostring(tree,encoding='unicode')
        expected=[x.get('key') for x in tree.findall('.//mode')]
        # 刷新后服务有时在首次启动脚本时退回刚才的纯黑。只对相同的纯黑配置提前重试。
        original=actual if soft_black and dynamic else None
        # 键鼠重连后需要补回先前离线的设备，首次提交前的脚本可能尚未包含它们。
        initial_match=original is not None and script_matches()
        def selection_changed(attempt):
            if refresh_stamp is None and original is None:return False
            current=ET.fromstring(obj.get_QueryAllDeviceStatus())
            check()
            live=current.find('./device[@key="Group"]')
            # ASUS 首次启用同步组时可能临时返回模式 1、启用 1。
            mode=current.find('./device[@key="Group"]/scene[@key="S0"]/mode')
            changed=(refresh_stamp is not None or initial_match or attempt>0) and not script_matches()
            if original is not None and mode is not None and mode.get('key')=='1':
                return not AuraProfiles._group_matches(current,original) or changed
            return (live is None or live.findtext('isenabled')!='1' or mode is None
                    or mode.get('key') not in {'1','100'} or changed)

        for attempt in range(attempts):
            check()
            if refresh_stamp is not None and attempt==0:
                live=actual.find('./device[@key="Group"]')
                if (live is None or live.findtext('isenabled')!='0'
                        or PROFILE.stat().st_mtime_ns!=refresh_stamp or not script_matches()):return
            if attempt and selection_changed(attempt):return
            if not matching:
                obj._oleobj_.InvokeTypes(1,0,pythoncom.DISPATCH_PROPERTYPUT,(pythoncom.VT_EMPTY,0),((pythoncom.VT_BSTR,1),(pythoncom.VT_BSTR,1)),'Group',xml)
                logging.info('Aura 配置应用耗时 %.2f 秒（尝试 %s）',time.monotonic()-started,attempt+1)
            check()
            # 文件相同不保证引擎仍在运行；校验失败后的补救必须重新提交脚本。
            if dynamic and (not matching or restart_dynamic or attempt or not script_matches()):
                if selection_changed(attempt):return
                script_started=time.monotonic()
                obj._oleobj_.InvokeTypes(60,0,pythoncom.DISPATCH_PROPERTYPUT,(pythoncom.VT_EMPTY,0),((pythoncom.VT_BSTR,1),(pythoncom.VT_I4,1)),script,0)
                logging.info('Aura 动态脚本恢复耗时 %.2f 秒',time.monotonic()-script_started)
            started_check=time.monotonic()
            deadline=started_check+10
            while True:
                check()
                actual=ET.fromstring(obj.get_QueryAllDeviceStatus())
                check()
                current=[x.get('key') for x in actual.findall('.//mode')]
                matching=AuraProfiles._group_matches(actual,tree)
                if {(item.get('key'),item.text) for item in actual.findall('connecteddevice')} != connected:
                    raise RuntimeError('Aura 在线设备在应用期间变化，将使用新设备列表重试。')
                if matching and script_matches():return
                if soft_black and actual.findtext('./device[@key="Group"]/isenabled')=='0':return
                if (original is not None and attempt+1<attempts and time.monotonic()-started_check>=1
                        and AuraProfiles._group_matches(actual,original) and script_matches()):break
                if time.monotonic()>=deadline:break
                time.sleep(.5)
            if attempt+1<attempts:logging.warning('Aura 暂未切换到目标模式，重新提交一次配置%s','和动态脚本' if dynamic else '')
        raise RuntimeError(f'Aura 完整配置校验失败：期望模式 {expected}，实际 {current}；请检查同步设备和灯效参数。')

    def dark(self,check=_unconditional):
        check()
        off=self.folder/'off-profile.xml'
        if not off.is_file():raise RuntimeError('尚未采集 Aura 黑暗配置。')
        obj=self._mediator()
        if not self.pending.exists():
            profile=obj.get_QueryAllDeviceStatus()
            check()
            # 只有联动亲自下发的熄灯，才在后续亮屏时有权撤销。
            if not self._is_lit_profile(profile):return
            script=self._read_live_script()
            self._remember_lit(profile,script)
            check()
            mode=ET.fromstring(profile).find('./device[@key="Group"]/scene[@key="S0"]/mode')
            soft=(mode.get('key')=='100' and self._starry(script) and mode.find('led/color') is not None)
            self.pending.write_text(json.dumps({'saved':time.time(),'soft_black':soft}),encoding='utf-8')
        else:
            soft=self._soft_pending()
            if soft:
                profile=obj.get_QueryAllDeviceStatus()
                check()
                if self._external_dark(profile,check):return
        # 待恢复标记只表示原灯效已保存，不能据此推断灯已经熄灭。
        # 失败时保留原灯效供重试/亮屏恢复，不在关屏期间反向点亮。
        if soft:
            tree=ET.fromstring(profile)
            self._black_mode(tree.find('./device[@key="Group"]/scene[@key="S0"]/mode'))
            target=ET.tostring(tree,encoding='unicode')
        else:
            target=off.read_text(encoding='utf-8')
        self._apply(obj,target,dark=True,check=check,soft_black=soft)

    @staticmethod
    def _read_live_script():
        script=SCRIPT.read_text(encoding='utf-8')
        if ET.fromstring(script).findtext('header')!='AURA_3.0':
            raise RuntimeError('当前 Aura 动态脚本无效，未覆盖备份。')
        return script

    def _remember_lit(self,profile,script):
        previous_path=self.folder/'on-script.xml'
        current_devices=self._script_devices(script)
        try:
            previous=previous_path.read_text(encoding='utf-8')
            missing=(self._script_devices(previous) & OMNI_LIGHTS)-current_devices if self._starry(previous) else set()
        except (OSError,ET.ParseError):
            missing=set()
        # 夜魔 X 走奥创原生键盘通道，旧键盘的 Windows 动态光效通道可以被替代。
        if 'Keyboard' in current_devices:
            missing.discard('WDL_Keyboard')
        if self._starry(script) and missing:
            logging.info('保留包含离线键鼠的灯效备份')
            return
        (self.folder/'on-profile.xml').write_text(profile,encoding='utf-8')
        previous_path.write_text(script,encoding='utf-8')

    def repair_refresh(self,check):
        """在设备事件覆盖星夜后恢复一次。没有自动关灯事务，不创建待恢复标记。"""
        check()
        if self.pending.exists():return
        stamp=PROFILE.stat()
        source=refresh_disabled_group(stamp.st_mtime)
        if not source:return
        obj=self._mediator()
        tree=ET.fromstring(obj.get_QueryAllDeviceStatus())
        group=tree.find('./device[@key="Group"]')
        mode=tree.find('./device[@key="Group"]/scene[@key="S0"]/mode')
        if mode is None or group.findtext('isenabled')!='0' or mode.get('key') not in {'1','100'}:return
        script=self._read_live_script()
        if not self._starry(script) or SCRIPT.stat().st_mtime_ns>=stamp.st_mtime_ns:return
        if mode.get('key')=='100':
            group.find('isenabled').text='1'
            profile=ET.tostring(tree,encoding='unicode')
        else:
            # 模式 1 已丢失原灯位信息。仅在原脚本与保存的亮灯预设一致时使用备份。
            profile,saved=self._restore_pair(tree)
            target=ET.fromstring(profile)
            if target.find('./device[@key="Group"]/scene[@key="S0"]/mode[@key="100"]') is None:return
            members={n.get('key') for n in tree.findall('ingroupdevice')}
            if ET.canonicalize(self._online_script(saved,members),strip_text=True)!=ET.canonicalize(script,strip_text=True):return
            self._online_profile(target,tree,keep_current_only=True)
            profile=ET.tostring(target,encoding='unicode')
        check()
        logging.info('奥创在%s后立即禁用了星夜，尝试恢复原同步组',source)
        self._apply(obj,profile,script,check=check,refresh_stamp=stamp.st_mtime_ns)

    def follow_on(self,check=_unconditional,capture=False):
        """恢复本程序的熄灯事务。其他来源的 Aura 当前状态保持优先。"""
        check()
        obj=self._mediator()
        current=obj.get_QueryAllDeviceStatus()
        check()
        owned=self.pending.exists()
        if owned:
            current=self._prepare_azoth(obj,current,check)
            if self._external_dark(current,check):return False
        if self._is_lit_profile(current):
            if capture or owned:
                self._remember_lit(current,self._read_live_script())
            check()
            self.pending.unlink(missing_ok=True)
            return True
        if not owned:return False
        self._restore_current(obj,current,check)
        return self.confirm(1,check)

    def observe_follow_state(self,state,check):
        check()
        current=self._mediator().get_QueryAllDeviceStatus()
        check()
        lit=self._is_lit_profile(current)
        if not state and not lit and self.pending.exists():
            self._external_dark(current,check)
        if not state and lit and self.pending.exists():
            # 自动熄灯完成后的亮灯由外部发起，交还控制权。
            self._remember_lit(current,self._read_live_script())
            check()
            self.pending.unlink(missing_ok=True)
        return lit

    def restore(self, force=False, check=_unconditional, attempts=2):
        if not force and not self.pending.exists():return
        check()
        obj=self._mediator()
        self._restore_current(obj,obj.get_QueryAllDeviceStatus(),check,attempts)

    def _restore_current(self,obj,current,check,attempts=2):
        profile,script=self._restore_pair(ET.fromstring(current))
        # 配置文件相同不等于动态引擎仍在运行，亮屏/开机要重新提交脚本。
        self._apply(obj,profile,script,restart_dynamic=True,check=check,attempts=attempts,
                    soft_black=self._soft_pending())
        check()
        self.pending.unlink(missing_ok=True)

    def _prepare_azoth(self,obj,current,check):
        # 长时间熄灯后夜魔 X 可能仍在同步组里，但重发脚本也不会亮。
        # 刷新本身可能切换已点亮的模式，因此只在本程序的黑暗状态下做一次。
        try:
            saved=json.loads(self.pending.read_text(encoding='utf-8'))['saved']
            if time.time()-saved<AZOTH_REFRESH_AFTER or saved==getattr(self,'_last_azoth_scan',None):
                return current
        except (OSError,KeyError,TypeError,ValueError):
            return current
        tree=ET.fromstring(current)
        group=tree.find('./device[@key="Group"]')
        enabled='1' if self._soft_pending() else '0'
        if (group is None or group.findtext('isenabled')!=enabled or self._is_lit_profile(current)
                or group.find('./scene[@key="S0"]/mode[@key="1"]') is None
                or tree.find('./connecteddevice[@key="Keyboard"]') is None
                or tree.find('./ingroupdevice[@key="Keyboard"]') is None):
            return current
        profile,script=self._restore_pair(tree)
        if (ET.fromstring(profile).find('./device[@key="Group"]/scene[@key="S0"]/mode[@key="100"]') is None
                or not self._starry(script) or not any(
                    n.findtext('type')=='Keyboard' and n.findtext('model')=='ROG AZOTH X'
                    for n in ET.fromstring(script).findall('./viewport/group/device'))):
            return current
        check()
        self._last_azoth_scan=saved
        logging.info('长时间自动熄灯后，先刷新夜魔 X 的 Aura 连接再恢复星夜')
        self._refresh_devices(obj,tree,check)
        time.sleep(3)
        check()
        current=obj.get_QueryAllDeviceStatus()
        check()
        return current

    def selected_wdl(self):
        profile,_=self._restore_pair()
        return OMNI_LIGHTS & {node.get('key') for node in ET.fromstring(profile).findall('ingroupdevice')}

    def refresh_wdl_devices(self,expected,check):
        """使用奥创自己的刷新功能重新枚举已连接的灯光设备。"""
        check()
        obj=self._mediator()
        current=ET.fromstring(obj.get_QueryAllDeviceStatus())
        if expected<={node.get('key') for node in current.findall('connecteddevice')}:
            return False
        self._refresh_devices(obj,current,check)
        logging.info('已请求奥创重新枚举 Windows 动态光效设备')
        return True

    @staticmethod
    def _refresh_devices(obj,current,check):
        import pythoncom
        current.find('funcid').text='8'
        check()
        obj._oleobj_.InvokeTypes(1,0,pythoncom.DISPATCH_PROPERTYPUT,(pythoncom.VT_EMPTY,0),
                                ((pythoncom.VT_BSTR,1),(pythoncom.VT_BSTR,1)),
                                'Group',ET.tostring(current,encoding='unicode'))
        check()

    def missing_wdl(self,expected,check):
        if not expected:
            return set()
        check()
        current=ET.fromstring(self._mediator().get_QueryAllDeviceStatus())
        members={node.get('key') for node in current.findall('ingroupdevice')}
        online={node.get('key') for node in current.findall('connecteddevice')}
        unavailable={node.findtext('type') for node in current.findall('./wdl_state/device')
                     if node.findtext('status')!='1'}
        script=SCRIPT.read_text(encoding='utf-8')
        if self._starry(script):
            members &= self._script_devices(script)
        check()
        return expected-((online & members)-unavailable)

    def confirm(self,state,check):
        # COM 返回后，较早的 ASUS 操作仍可能迟到。只复核亮暗，允许用户换另一个亮灯效果。
        check()
        profile=self._mediator().get_QueryAllDeviceStatus()
        check()
        if state!=0:
            return self._is_lit_profile(profile)
        tree=ET.fromstring(profile)
        return (self._is_black(tree) or
                (tree.findtext('./device[@key="Group"]/isenabled')=='0'
                 and tree.find('./device[@key="Group"]/scene[@key="S0"]/mode[@key="1"]') is not None))

def stop_background(wait=90):
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.OpenEventW.argtypes=[wintypes.DWORD,wintypes.BOOL,wintypes.LPCWSTR]
    kernel.OpenEventW.restype=wintypes.HANDLE
    kernel.SetEvent.argtypes=[wintypes.HANDLE]
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=kernel.OpenEventW(2,False,STOP_NAME)
    if not handle:
        if ctypes.get_last_error()==5:raise RuntimeError('无法停止联动后台：事件访问被拒绝。')
        return
    if not kernel.SetEvent(handle):
        kernel.CloseHandle(handle)
        raise ctypes.WinError(ctypes.get_last_error())
    kernel.CloseHandle(handle)
    deadline=time.monotonic()+wait
    while time.monotonic()<deadline:
        handle=kernel.OpenEventW(2,False,STOP_NAME)
        if not handle:return
        kernel.CloseHandle(handle)
        time.sleep(.15)
    raise RuntimeError('联动后台正在退出，请稍后重试。')

def decode_power_setting(raw):
    if len(raw)<24 or raw[:16]!=DISPLAY_GUID.bytes_le:return None
    if int.from_bytes(raw[16:20],'little')!=4:return None
    value=int.from_bytes(raw[20:24],'little')
    return value if value in (0,1,2) else None

def process_power_events(intent,apply,record,*,label,confirm=None,cleanup=None,settle=0,
                         retry_delays=(3,10,30),audit_delays=(2,6,20),repair=None,maintain=None):
    """每个设备独立应用最新版本。过时结果、后续命令、重试和读回复核都作废。"""
    request=intent.wait_after(0)
    while request[1] is not None:
        revision,state=request
        if settle:
            newer=intent.wait_after(revision,settle)
            if newer is not None:
                request=newer
                continue
        repairing=repair is not None and intent.is_repair(revision)
        retries=iter(() if repairing else retry_delays)
        audits=iter(audit_delays if confirm is not None and not repairing else ())
        reviewing=False
        maintaining=False
        health_interval=AURA_HEALTH_INTERVAL if state==1 and maintain is not None else None

        def check():
            intent.check(revision)

        while True:
            try:
                check()
                if maintaining:
                    maintain(check)
                elif reviewing:
                    if not confirm(state,check):
                        raise RuntimeError('亮暗状态被迟到的操作改写，重新同步最新目标')
                elif repairing:
                    repair(check)
                else:
                    apply(state,check)
                check()
                record(revision,state,None,None)
                delay=None if maintaining else next(audits,None)
                reviewing=delay is not None
            except DisplaySuperseded:
                request=intent.wait_after(revision)
                break
            except Exception as exc:
                delay=None if maintaining else next(retries,None)
                reviewing=False
                next_delay=health_interval if delay is None else delay
                logging.warning('%s 状态 %s 联动失败：%s（下次重试：%s）',label,state,exc,next_delay)
                record(revision,state,str(exc),next_delay)
            if delay is None and health_interval is not None:
                delay=health_interval
                maintaining=True
            newer=intent.wait_after(revision,delay)
            if newer is not None:
                request=newer
                break
    if cleanup is not None:
        try:cleanup()
        except Exception:logging.exception('停止联动时恢复 %s 失败',label)


def record_state(revision, state, error, delay):
    if error is None:
        logging.info("Display state %s applied (revision %s)", state, revision)


def watch_display(worker):
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    user=ctypes.WinDLL('user32',use_last_error=True)
    kernel.SetEvent.argtypes=[wintypes.HANDLE]
    kernel.CreateMutexW.argtypes=[ctypes.c_void_p,wintypes.BOOL,wintypes.LPCWSTR]
    kernel.CreateMutexW.restype=wintypes.HANDLE
    kernel.CreateEventW.argtypes=[ctypes.c_void_p,wintypes.BOOL,wintypes.BOOL,wintypes.LPCWSTR]
    kernel.CreateEventW.restype=wintypes.HANDLE
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    ctypes.set_last_error(0)
    instance=kernel.CreateMutexW(None,False,WATCH_NAME)
    instance_error=ctypes.get_last_error()
    if not instance:raise ctypes.WinError(instance_error)
    if instance_error==183:
        kernel.CloseHandle(instance);return {'already_running':True}
    stop=kernel.CreateEventW(None,True,False,STOP_NAME)
    stop_error=ctypes.get_last_error()
    if not stop:
        kernel.CloseHandle(instance)
        raise ctypes.WinError(stop_error)
    kernel.ResetEvent.argtypes=[wintypes.HANDLE];kernel.ResetEvent(stop)
    intent=DisplayIntent()
    profile=ProfileStability()
    thread=threading.Thread(target=worker,args=(intent,),name='display-events')
    LRESULT=ctypes.c_ssize_t
    WNDPROC=ctypes.WINFUNCTYPE(LRESULT,wintypes.HWND,wintypes.UINT,ctypes.c_size_t,ctypes.c_ssize_t)
    class WNDCLASS(ctypes.Structure):
        _fields_=[('style',wintypes.UINT),('lpfnWndProc',WNDPROC),('cbClsExtra',ctypes.c_int),('cbWndExtra',ctypes.c_int),('hInstance',wintypes.HINSTANCE),('hIcon',wintypes.HICON),('hCursor',wintypes.HANDLE),('hbrBackground',wintypes.HBRUSH),('lpszMenuName',wintypes.LPCWSTR),('lpszClassName',wintypes.LPCWSTR)]
    user.DefWindowProcW.argtypes=[wintypes.HWND,wintypes.UINT,ctypes.c_size_t,ctypes.c_ssize_t];user.DefWindowProcW.restype=LRESULT
    @WNDPROC
    def callback(hwnd,message,wparam,lparam):
        if message==0x16:
            return 1
        if message==0x17 and wparam:
            kernel.SetEvent(stop)
            return 0
        if message==0x218 and wparam==0x8013 and lparam:
            value=decode_power_setting(ctypes.string_at(lparam,24))
            if value is not None:
                state=int(value!=0)
                if intent.publish(state) is not None:
                    profile.display_changed()
            return 1
        return user.DefWindowProcW(hwnd,message,wparam,lparam)
    kernel.GetModuleHandleW.argtypes=[wintypes.LPCWSTR];kernel.GetModuleHandleW.restype=wintypes.HMODULE
    name='AuraDisplaySync.DisplayPowerWindow'
    instance_handle=kernel.GetModuleHandleW(None)
    wc=WNDCLASS(0,callback,0,0,instance_handle,None,None,None,None,name)
    user.RegisterClassW.argtypes=[ctypes.POINTER(WNDCLASS)];user.RegisterClassW.restype=wintypes.ATOM
    user.CreateWindowExW.argtypes=[wintypes.DWORD,wintypes.LPCWSTR,wintypes.LPCWSTR,wintypes.DWORD,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,wintypes.HWND,wintypes.HMENU,wintypes.HINSTANCE,ctypes.c_void_p];user.CreateWindowExW.restype=wintypes.HWND
    user.RegisterPowerSettingNotification.argtypes=[wintypes.HANDLE,ctypes.c_void_p,wintypes.DWORD];user.RegisterPowerSettingNotification.restype=wintypes.HANDLE
    user.UnregisterPowerSettingNotification.argtypes=[wintypes.HANDLE]
    user.DestroyWindow.argtypes=[wintypes.HWND]
    user.PeekMessageW.argtypes=[ctypes.POINTER(wintypes.MSG),wintypes.HWND,wintypes.UINT,wintypes.UINT,wintypes.UINT]
    user.DispatchMessageW.argtypes=[ctypes.POINTER(wintypes.MSG)];user.DispatchMessageW.restype=LRESULT
    user.MsgWaitForMultipleObjects.argtypes=[wintypes.DWORD,ctypes.POINTER(wintypes.HANDLE),wintypes.BOOL,wintypes.DWORD,wintypes.DWORD]
    user.MsgWaitForMultipleObjects.restype=wintypes.DWORD
    user.UnregisterClassW.argtypes=[wintypes.LPCWSTR,wintypes.HINSTANCE]
    kernel.FindFirstChangeNotificationW.argtypes=[wintypes.LPCWSTR,wintypes.BOOL,wintypes.DWORD]
    kernel.FindFirstChangeNotificationW.restype=wintypes.HANDLE
    kernel.FindNextChangeNotification.argtypes=[wintypes.HANDLE]
    kernel.FindCloseChangeNotification.argtypes=[wintypes.HANDLE]
    registered=False
    hwnd=notification=None
    profile_watch=None
    profile_stamp=None
    profile_check=None
    started=False
    try:
        if not user.RegisterClassW(ctypes.byref(wc)):raise ctypes.WinError(ctypes.get_last_error())
        registered=True
        hwnd=user.CreateWindowExW(0,name,name,0,0,0,0,0,None,None,instance_handle,None)
        if not hwnd:raise ctypes.WinError(ctypes.get_last_error())
        guid=ctypes.create_string_buffer(DISPLAY_GUID.bytes_le)
        notification=user.RegisterPowerSettingNotification(hwnd,ctypes.byref(guid),0)
        if not notification:raise ctypes.WinError(ctypes.get_last_error())
        profile_watch=kernel.FindFirstChangeNotificationW(str(PROFILE.parent),False,0x11)
        if profile_watch in (None,ctypes.c_void_p(-1).value):
            logging.warning('无法监听 Aura 配置变更：%s',ctypes.WinError(ctypes.get_last_error()))
            profile_watch=None
        else:
            profile_check=time.monotonic()
        thread.start()
        started=True
        msg=wintypes.MSG()
        while True:
            now=time.monotonic()
            if profile_check is not None and now>=profile_check:
                profile_check=None
                try:
                    stamp=PROFILE.stat().st_mtime_ns
                    if stamp!=profile_stamp:
                        profile.observe(read_profile_status(ET.parse(PROFILE).getroot()),now)
                        profile_stamp=stamp
                except (OSError,ET.ParseError,ValueError):
                    # Aura 可能正在替换配置文件，等待下一次文件通知。
                    pass
            if profile.wdl_due is not None and now>=profile.wdl_due:
                profile.wdl_due=None
                try:
                    if read_profile_status(ET.parse(PROFILE).getroot())==profile.status:
                        if intent.publish(1,repair=True) is not None:
                            logging.info('Aura 配置变化后已稳定，检查同步。')
                except (OSError,ET.ParseError,ValueError):
                    pass
            deadline=min((due for due in (profile_check,profile.wdl_due) if due is not None),default=None)
            timeout=0xffffffff if deadline is None else max(1,int(1000*(deadline-now)))
            sources=(stop,profile_watch) if profile_watch else (stop,)
            handles=(wintypes.HANDLE*len(sources))(*sources)
            result=user.MsgWaitForMultipleObjects(len(sources),handles,False,timeout,0x04ff)
            if result==0:break
            if result==0xffffffff:raise ctypes.WinError(ctypes.get_last_error())
            if result==1 and profile_watch:
                if not kernel.FindNextChangeNotification(profile_watch):
                    logging.warning('Aura 配置变更监听已中断：%s',ctypes.WinError(ctypes.get_last_error()))
                    kernel.FindCloseChangeNotification(profile_watch)
                    profile_watch=None
                if profile_check is None:profile_check=time.monotonic()+.65
                continue
            while user.PeekMessageW(ctypes.byref(msg),None,0,0,1):
                user.TranslateMessage(ctypes.byref(msg));user.DispatchMessageW(ctypes.byref(msg))
    finally:
        if profile_watch:kernel.FindCloseChangeNotification(profile_watch)
        if notification:user.UnregisterPowerSettingNotification(notification)
        if hwnd:user.DestroyWindow(hwnd)
        if registered:user.UnregisterClassW(name,instance_handle)
        intent.publish(None)
        if started:thread.join()
        kernel.CloseHandle(stop);kernel.CloseHandle(instance)
    return {'stopped':True}

def run_background(keep_lit=False):
    if not ctypes.windll.shell32.IsUserAnAdmin():
        raise RuntimeError("请从管理员 PowerShell 启动 Aura 监听。")

    def worker(intent):
        import pythoncom
        from aura_wdl import available_omni_lights
        pythoncom.CoInitialize()
        try:
            aura = AuraProfiles()
            last_rescan=-float('inf')
            expected=set()

            def prepare_wdl(check):
                nonlocal last_rescan,expected
                expected=set()
                try:
                    available=available_omni_lights()
                    if available:expected=available & aura.selected_wdl()
                    if not expected or time.monotonic()-last_rescan<30:
                        return False
                except (OSError,ET.ParseError,RuntimeError,ValueError,pythoncom.com_error):
                    logging.warning('暂时无法检查 ASUS 键鼠灯光，继续同步其他设备',exc_info=True)
                    return False
                check()
                scanned=aura.refresh_wdl_devices(expected,check)
                if scanned:last_rescan=time.monotonic()
                return scanned

            def verify_wdl(check):
                missing=aura.missing_wdl(expected,check)
                if missing:raise RuntimeError('键鼠灯光尚未同步：'+', '.join(sorted(missing)))

            def apply(state, check):
                if state:
                    owned_restore=aura.pending.exists() and not aura.confirm(1,check)
                    if owned_restore:prepare_wdl(check)
                    if aura.follow_on(check,capture=True) and owned_restore:verify_wdl(check)
                else:
                    aura.dark(check=check)

            def confirm(state,check):
                aura.observe_follow_state(state,check)
                return True

            def repair(check):
                aura.repair_refresh(check)
                maintain(check)

            def maintain(check):
                if aura.pending.exists():apply(1,check)
                else:confirm(1,check)
            last_result=None

            def record(revision,state,error,delay):
                nonlocal last_result
                intent.record(revision,error is None)
                result=(revision,state,error,delay)
                if result!=last_result:
                    last_result=result
                    record_state(*result)

            process_power_events(intent, apply, record, label="Aura", settle=.4,
                                 confirm=confirm, cleanup=aura.follow_on, repair=repair,
                                 maintain=maintain if keep_lit else None)
        finally:
            pythoncom.CoUninitialize()
    return watch_display(worker)
