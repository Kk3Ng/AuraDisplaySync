import unittest
from unittest.mock import patch
import power_sync
from power_sync import DISPLAY_GUID, decode_power_setting
import itertools
from tempfile import TemporaryDirectory
from pathlib import Path


class ProfileStabilityTests(unittest.TestCase):
    def test_wdl_loss_is_checked_after_stabilizing_and_cancelled_when_display_changes(self):
        profile=power_sync.ProfileStability()
        base={('RAM','5')}
        keyboard={('WDL_Keyboard','47')}
        profile.observe(('100','1',base|keyboard|{('WDL_Mouse','48')}),2)
        profile.observe(('100','1',base),5)
        self.assertEqual(profile.wdl_due,20)
        profile.observe(('100','1',base|keyboard),7)
        self.assertEqual(profile.wdl_due,22)
        profile.display_changed()
        self.assertIsNone(profile.wdl_due)

    def test_recovery_requires_completed_bright_display(self):
        intent=power_sync.DisplayIntent()
        started=intent.publish(1)
        self.assertIsNone(intent.publish(1,repair=True))
        intent.record(started,True)
        repair=intent.publish(1,repair=True)
        self.assertTrue(intent.is_repair(repair))
        self.assertIsNone(intent.publish(1,repair=True))
        intent.publish(0)
        self.assertIsNone(intent.publish(1,repair=True))
        wake=intent.publish(1)
        intent.record(wake,True)
        self.assertIsNotNone(intent.publish(1,repair=True))


class RefreshDisabledTests(unittest.TestCase):
    def setUp(self):
        from unittest.mock import Mock
        from datetime import datetime
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        self.aura=object.__new__(power_sync.AuraProfiles)
        self.aura.pending=root/'pending'
        self.obj=Mock()
        self.aura._mediator=lambda:self.obj
        self.lit=WdlRecoveryTests.profile({'Keyboard'})
        self.disabled=self.lit.replace('>1</isenabled>','>0</isenabled>')
        self.dark=self.disabled.replace('key="100"','key="1"')
        self.script=AzothTests.script
        self.stamp=datetime(2026,1,2,12,0,0,800000).timestamp()
        for key in ('PROFILE','SCRIPT','AURA_LOG'):
            p=patch.object(power_sync,key,root/key)
            p.start()
            self.addCleanup(p.stop)
        now=patch.object(power_sync.time,'time',return_value=self.stamp+5)
        now.start()
        self.addCleanup(now.stop)
        power_sync.SCRIPT.write_text(self.script)
        power_sync.PROFILE.write_text(self.disabled)
        power_sync.os.utime(power_sync.SCRIPT,(self.stamp-10,self.stamp-10))
        power_sync.os.utime(power_sync.PROFILE,(self.stamp,self.stamp))
        power_sync.AURA_LOG.write_bytes(
            b'2026-01-02 12:00:00,436 [RogAuraDeviceManager::RefreshDeviceManually] Out.\n'
            b'2026-01-02 12:00:00,620 [RogAuraDeviceManager::SetForS0Enabled] m_S0_enabled(1), enabled(0)\n')

    def test_disabled_starry_is_checked_once_and_manual_dark_cancels(self):
        watcher=power_sync.ProfileStability()
        watcher.observe(('100','0',set()),1)
        self.assertIsNone(watcher.wdl_due)
        watcher.observe(('100','1',set()),2)
        watcher.observe(('100','0',set()),3)
        watcher.observe(('100','0',set()),4)
        self.assertEqual(watcher.wdl_due,8)
        watcher.observe(('1','0',set()),5)
        self.assertIsNone(watcher.wdl_due)

    def test_verified_refresh_repairs_current_script_and_members(self):
        self.obj.get_QueryAllDeviceStatus.side_effect=[self.disabled,self.disabled,self.lit,self.lit]
        self.aura.repair_refresh(lambda:None)
        calls=self.obj._oleobj_.InvokeTypes.call_args_list
        self.assertEqual([c.args[0] for c in calls],[1,60])
        self.assertIn('<isenabled>1</isenabled>',calls[0].args[-1])
        self.assertIn('ingroupdevice key="Keyboard"',calls[0].args[-1])
        self.assertEqual(calls[1].args[-2],self.script)
        self.assertFalse(self.aura.pending.exists())

    def test_manual_dark_new_script_and_missing_evidence_are_respected(self):
        self.obj.get_QueryAllDeviceStatus.return_value=self.dark
        self.aura.pending.touch()
        self.aura.repair_refresh(lambda:None)
        self.aura.pending.unlink()
        self.obj.get_QueryAllDeviceStatus.return_value=self.disabled
        power_sync.SCRIPT.touch()
        self.aura.repair_refresh(lambda:None)
        power_sync.os.utime(power_sync.SCRIPT,(self.stamp-10,self.stamp-10))
        log=power_sync.AURA_LOG
        log.write_bytes(log.read_bytes().replace(b'12:00:00,436',b'11:59:50,436'))
        self.aura.repair_refresh(lambda:None)
        log.unlink()
        self.aura.repair_refresh(lambda:None)
        self.obj._oleobj_.InvokeTypes.assert_not_called()

    def test_keyboard_reconnection_repairs_only_matching_starry_backup(self):
        log=power_sync.AURA_LOG
        log.write_bytes(log.read_bytes().replace(b'[RogAuraDeviceManager::RefreshDeviceManually] Out.',
            b'[LightingService_CBFunc] _profile = <?xml?>\n<root>\n<device_type key="2">\n'
            b'<device_id key="0b051c25">\n<isalive>1</isalive>\n</device_id>\n</device_type>\n</root>'))
        self.obj.get_QueryAllDeviceStatus.return_value=self.dark
        self.aura._restore_pair=lambda tree:(self.lit,self.script.replace('Eff0','Eff9'))
        self.aura.repair_refresh(lambda:None)
        self.obj._oleobj_.InvokeTypes.assert_not_called()
        self.aura._restore_pair=lambda tree:(self.lit,self.script)
        self.obj.get_QueryAllDeviceStatus.side_effect=[self.dark,self.dark,self.lit,self.lit]
        self.aura.repair_refresh(lambda:None)
        self.assertEqual([c.args[0] for c in self.obj._oleobj_.InvokeTypes.call_args_list],[1,60])
        log.write_bytes(log.read_bytes().replace(b'isalive>1',b'isalive>0'))
        self.assertIsNone(power_sync.refresh_disabled_group(self.stamp))

    def test_later_manual_command_cancels_repair(self):
        log=power_sync.AURA_LOG
        log.write_bytes(log.read_bytes()+b'2026-01-02 12:00:01,300 [CServiceMediator::put_SetProfile] In.\n')
        self.assertIsNone(power_sync.refresh_disabled_group(self.stamp))

    def test_external_dark_after_first_write_cancels_script(self):
        self.obj.get_QueryAllDeviceStatus.side_effect=[self.disabled,self.disabled,self.dark]
        self.aura.repair_refresh(lambda:None)
        self.assertEqual([c.args[0] for c in self.obj._oleobj_.InvokeTypes.call_args_list],[1])


class AzothTests(unittest.TestCase):
    script=('<root><header>AURA_3.0</header><viewport><group><device><type>Keyboard</type>'
            '<model>ROG AZOTH X</model></device></group></viewport>'
            '<effectList><effect key="StarSingleEff0"/></effectList></root>')

    def setUp(self):
        from unittest.mock import Mock
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.aura=object.__new__(power_sync.AuraProfiles)
        self.aura.pending=Path(temp.name)/'pending'
        self.obj=Mock()
        self.aura._mediator=lambda:self.obj
        self.lit=WdlRecoveryTests.profile({'Keyboard'})
        self.dark=self.lit.replace('key="100"','key="1"').replace('>1</isenabled>', '>0</isenabled>')
        self.obj.get_QueryAllDeviceStatus.return_value=self.lit
        self.aura._read_live_script=Mock(return_value=self.script)
        self.aura._restore_pair=Mock(return_value=(self.lit,self.script))
        self.aura._apply=Mock()
        sleeper=patch.object(power_sync.time,'sleep')
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def test_long_owned_blackout_rescans_before_restore_only_once(self):
        self.aura.pending.write_text('{"saved":1}')
        self.obj.get_QueryAllDeviceStatus.side_effect=[self.dark,self.dark,self.lit,self.lit]
        self.aura._apply.side_effect=lambda *a,**kw:self.obj._oleobj_.InvokeTypes.assert_called_once()
        self.assertTrue(self.aura.follow_on())
        self.assertTrue(self.aura.follow_on())
        self.obj._oleobj_.InvokeTypes.assert_called_once()
        self.assertIn('<funcid>8</funcid>',self.obj._oleobj_.InvokeTypes.call_args.args[-1])
        self.aura._apply.assert_called_once()
        self.assertEqual(self.aura._apply.call_args.args[2],self.script)
        self.assertFalse(self.aura.pending.exists())

    def test_short_or_unknown_blackout_skips_scan(self):
        for marker in ('{}',power_sync.json.dumps({'saved':power_sync.time.time()})):
            self.aura.pending.write_text(marker)
            self.obj.get_QueryAllDeviceStatus.side_effect=[self.dark,self.lit]
            self.assertTrue(self.aura.follow_on())
        self.obj._oleobj_.InvokeTypes.assert_not_called()

    def test_other_keyboard_or_offline_or_removed_skips_scan(self):
        self.aura.pending.write_text('{"saved":1}')
        for profile in (self.lit,self.dark.replace('Keyboard','RAM'),self.dark.replace('ingroupdevice','removed')):
            self.aura._prepare_azoth(self.obj,profile,lambda:None)
        self.aura._restore_pair.return_value=(self.lit,self.script.replace('AZOTH X','OTHER'))
        self.aura._prepare_azoth(self.obj,self.dark,lambda:None)
        self.obj._oleobj_.InvokeTypes.assert_not_called()

    def test_manual_lit_choice_during_refresh_wins(self):
        self.aura.pending.write_text('{"saved":1}')
        other=self.lit.replace('key="100"','key="5"')
        self.obj.get_QueryAllDeviceStatus.side_effect=[self.dark,other]
        with patch.object(self.aura,'_remember_lit') as remember:
            self.assertTrue(self.aura.follow_on())
            remember.assert_called_once_with(other,self.script)
        self.aura._apply.assert_not_called()
        self.assertFalse(self.aura.pending.exists())

    def test_new_display_event_during_scan_cancels_replay(self):
        self.aura.pending.write_text('{"saved":1}')
        self.obj.get_QueryAllDeviceStatus.return_value=self.dark
        intent=power_sync.DisplayIntent()
        revision=intent.publish(1)
        self.obj._oleobj_.InvokeTypes.side_effect=lambda *args:intent.publish(0)
        with self.assertRaises(power_sync.DisplaySuperseded):
            self.aura.follow_on(lambda:intent.check(revision))
        self.aura._apply.assert_not_called()
        self.assertTrue(self.aura.pending.exists())
        self.aura._prepare_azoth(self.obj,self.dark,lambda:None)
        self.obj._oleobj_.InvokeTypes.assert_called_once()


    def soft_blackout(self):
        self.aura.folder=self.aura.pending.parent
        (self.aura.folder/'off-profile.xml').write_text(self.dark)
        self.lit=self.lit.replace('<mode key="100"/>','<mode key="100"><led><DeviceName>Keyboard</DeviceName>'
                                  '<color>255</color><lightness>0.500000</lightness></led></mode>')
        self.obj.get_QueryAllDeviceStatus.return_value=self.lit
        self.aura.dark()
        black=self.aura._apply.call_args.args[1]
        self.obj.get_QueryAllDeviceStatus.return_value=black
        self.aura._apply.reset_mock()
        return black

    def test_starry_blackout_and_retry_keep_group_enabled(self):
        black=self.soft_blackout()
        self.assertIn('<isenabled>1</isenabled>',black)
        self.assertIn('<mode key="1">',black)
        self.assertIn('<color>0</color>',black)
        self.assertIn('<lightness>0.000000</lightness>',black)
        self.assertTrue(self.aura.confirm(0,lambda:None))
        self.aura.dark()
        self.assertEqual(self.aura._apply.call_args.args[1],black)
        self.assertEqual((self.aura.folder/'on-profile.xml').read_text(),self.lit)

    def test_soft_blackout_rescans_once_after_long_off(self):
        black=self.soft_blackout()
        self.aura.pending.write_text('{"saved":1,"soft_black":true}')
        self.obj.get_QueryAllDeviceStatus.side_effect=[black,black,self.lit]
        self.assertTrue(self.aura.follow_on())
        self.obj._oleobj_.InvokeTypes.assert_called_once()
        self.aura._apply.assert_called_once()
        self.assertFalse(self.aura.pending.exists())

    def test_stuck_black_retries_early_but_yields_to_manual_dark(self):
        black=self.soft_blackout()
        script=self.aura.folder/'script.xml'
        script.write_text(self.script)
        for interrupted in (False,True):
            self.obj.reset_mock()
            self.obj.get_QueryAllDeviceStatus.return_value=black
            ticks=iter(range(100))
            def send(code,*args):
                if code==60:
                    count=self.obj._oleobj_.InvokeTypes.call_count
                    if interrupted:self.obj.get_QueryAllDeviceStatus.return_value=self.dark
                    elif count>=4:self.obj.get_QueryAllDeviceStatus.return_value=self.lit
            self.obj._oleobj_.InvokeTypes.side_effect=send
            with patch.object(power_sync,'SCRIPT',script),patch.object(power_sync.time,'monotonic',side_effect=lambda:next(ticks)):
                power_sync.AuraProfiles._apply(self.obj,self.lit,self.script,restart_dynamic=True,soft_black=True)
            self.assertEqual(self.obj._oleobj_.InvokeTypes.call_count,2 if interrupted else 4)
            self.assertLess(power_sync.time.sleep.call_count,3)

    def test_manual_dark_supersedes_soft_blackout(self):
        self.soft_blackout()
        self.aura.pending.write_text('{"saved":1,"soft_black":true}')
        self.obj.get_QueryAllDeviceStatus.return_value=self.dark
        self.assertFalse(self.aura.follow_on())
        self.obj._oleobj_.InvokeTypes.assert_not_called()
        self.aura._apply.assert_not_called()
        self.assertFalse(self.aura.pending.exists())

    def test_manual_static_colour_supersedes_soft_blackout(self):
        black=self.soft_blackout()
        self.obj.get_QueryAllDeviceStatus.return_value=black.replace('<color>0','<color>77')
        self.assertFalse(self.aura.confirm(0,lambda:None))
        self.assertTrue(self.aura.follow_on())
        self.aura._apply.assert_not_called()
        self.assertFalse(self.aura.pending.exists())


class WdlRecoveryTests(unittest.TestCase):
    @staticmethod
    def profile(online, members=None):
        members=online if members is None else members
        devices=''.join(f'<connecteddevice key="{name}">0</connecteddevice>' for name in online)
        selected=''.join(f'<ingroupdevice key="{name}">0</ingroupdevice>' for name in members)
        return ('<root><header>ASUS_AURA</header><funcid>0</funcid>'+devices+selected+
                '<device key="Group"><isenabled>1</isenabled><scene key="S0"><mode key="100"/></scene></device></root>')

    def test_rescan_uses_vendor_refresh_and_leaves_the_requested_mode_intact(self):
        from unittest.mock import Mock
        aura=object.__new__(power_sync.AuraProfiles)
        obj=Mock()
        obj.get_QueryAllDeviceStatus.return_value=self.profile({'RAM'})
        aura._mediator=lambda:obj
        self.assertTrue(aura.refresh_wdl_devices({'WDL_Mouse'},lambda:None))
        _,_,_,_,_,group,xml=obj._oleobj_.InvokeTypes.call_args.args
        self.assertEqual(group,'Group')
        self.assertIn('<funcid>8</funcid>',xml)
        self.assertIn('<mode key="100"',xml)
        obj._oleobj_.reset_mock()
        obj.get_QueryAllDeviceStatus.return_value=self.profile({'RAM','WDL_Mouse'})
        self.assertFalse(aura.refresh_wdl_devices({'WDL_Mouse'},lambda:None))
        obj._oleobj_.InvokeTypes.assert_not_called()

    def test_online_device_without_its_starry_script_is_reported_missing(self):
        from unittest.mock import Mock
        aura=object.__new__(power_sync.AuraProfiles)
        obj=Mock()
        obj.get_QueryAllDeviceStatus.return_value=self.profile({'RAM'}|power_sync.OMNI_LIGHTS)
        aura._mediator=lambda:obj
        with TemporaryDirectory() as folder:
            script=Path(folder)/'script.xml'
            script.write_text('<root><viewport><group><device><type>WDL_Keyboard</type></device></group></viewport>'
                              '<effectList><effect key="StarSingleEff0" /></effectList></root>',encoding='utf-8')
            with patch.object(power_sync,'SCRIPT',script):
                self.assertEqual(aura.missing_wdl(power_sync.OMNI_LIGHTS,lambda:None),{'WDL_Mouse'})

    def test_bridge_reports_online_device_without_lighting_control(self):
        from unittest.mock import Mock
        aura=object.__new__(power_sync.AuraProfiles)
        obj=Mock()
        obj.get_QueryAllDeviceStatus.return_value=self.profile(power_sync.OMNI_LIGHTS).replace(
            '</root>','<wdl_state><device><type>WDL_Mouse</type><status>0</status></device></wdl_state></root>')
        aura._mediator=lambda:obj
        with TemporaryDirectory() as folder:
            script=Path(folder)/'script.xml'
            script.write_text('<root />',encoding='utf-8')
            with patch.object(power_sync,'SCRIPT',script):
                self.assertEqual(aura.missing_wdl(power_sync.OMNI_LIGHTS,lambda:None),{'WDL_Mouse'})

class NotificationTests(unittest.TestCase):
    def test_notification_validation(self):
        for value in (0,1,2):
            packet=DISPLAY_GUID.bytes_le+(4).to_bytes(4,'little')+value.to_bytes(4,'little')
            self.assertEqual(decode_power_setting(packet),value)
        self.assertIsNone(decode_power_setting(bytes(24)))
        self.assertIsNone(decode_power_setting(DISPLAY_GUID.bytes_le+(8).to_bytes(4,'little')+bytes(4)))

class RestoreTests(unittest.TestCase):
    @staticmethod
    def profile(mode=100,color=255):
        return f'<root><header>ASUS_AURA</header><funcid>0</funcid><connecteddevice key="RAM">5</connecteddevice><ingroupdevice key="RAM">5</ingroupdevice><device key="Group"><isenabled>1</isenabled><scene key="S0"><mode key="{mode}"><color>{color}</color></mode></scene></device></root>'

    def apply(self,actual,stored,desired_script):
        desired=self.profile()
        class Mediator:
            def __init__(self):self._oleobj_=self;self.calls=[];self.current=actual
            def get_QueryAllDeviceStatus(self):return self.current
            def InvokeTypes(self,*args):
                self.calls.append(args[0]);self.current=desired
                if args[0]==60:target.write_text(desired_script,encoding='utf-8')
        obj=Mediator()
        with TemporaryDirectory() as folder:
            target=Path(folder)/'script.xml';target.write_text(stored,encoding='utf-8')
            with patch.object(power_sync,'SCRIPT',target):power_sync.AuraProfiles._apply(obj,desired,desired_script)
        return obj.calls

    def test_identical_effect_skips_all_initialization(self):
        script='<root><header>AURA_3.0</header></root>'
        self.assertEqual(self.apply(self.profile(),script,script),[])

    def test_same_mode_different_color_still_restores(self):
        script='<root><header>AURA_3.0</header></root>'
        self.assertEqual(self.apply(self.profile(color=12),script,script),[1,60])

    def test_switch_from_dark_restarts_script_even_if_file_is_unchanged(self):
        script='<root><header>AURA_3.0</header></root>'
        self.assertEqual(self.apply(self.profile(mode=1),script,script),[1,60])

    def test_changed_script_requires_explicit_restore(self):
        script='<root><header>AURA_3.0</header></root>'
        self.assertEqual(self.apply(self.profile(),'<old/>',script),[60])

class RecoveryTests(unittest.TestCase):
    class Timeline:
        """模拟等待期内已到达的通知，以及超时而没有新通知。"""
        def __init__(self,updates):
            self.updates=iter(updates)
            self.timeouts=[]

        def wait_after(self,revision,timeout=None):
            self.timeouts.append(timeout)
            return next(self.updates)

        def check(self,revision):
            pass

        def is_repair(self,revision):
            return revision==2

    def run_events(self,updates,apply,**kwargs):
        timeline=self.Timeline(updates)
        records=[]
        power_sync.process_power_events(timeline,apply,lambda *state:records.append(state),label='测试',**kwargs)
        return timeline.timeouts,records

    def test_startup_failure_keeps_trying_after_initial_retries(self):
        from unittest.mock import Mock
        apply=Mock(side_effect=RuntimeError('ASUS 服务未就绪'))
        maintain=Mock(side_effect=[RuntimeError('ASUS 服务仍未就绪'),None])
        events=[(1,1),None,None,None,(2,None)]
        with self.assertLogs(level='WARNING'):
            timeouts,records=self.run_events(events,apply,retry_delays=(3,),maintain=maintain)
        self.assertEqual(timeouts,[None,3,power_sync.AURA_HEALTH_INTERVAL,power_sync.AURA_HEALTH_INTERVAL,
                                   power_sync.AURA_HEALTH_INTERVAL])
        self.assertEqual(maintain.call_count,2)
        self.assertIsNone(records[-1][2])

    def test_new_power_state_supersedes_old_retry(self):
        calls=[]
        def apply(state,check):
            calls.append(state)
            if state==0:raise RuntimeError('暂未关闭')
        with self.assertLogs(level='WARNING'):
            waits,records=self.run_events([(1,0),(2,1),(3,None)],apply)
        self.assertEqual(calls,[0,1])
        self.assertEqual(waits,[None,3,None])
        self.assertEqual(records[-1],(2,1,None,None))

    def test_retry_budget_is_bounded(self):
        def apply(state,check):raise RuntimeError('仍未就绪')
        with self.assertLogs(level='WARNING'):
            waits,records=self.run_events([(1,0),None,None,None,(2,None)],apply)
        self.assertEqual(waits,[None,3,10,30,None])
        self.assertEqual(len(records),4)

    def test_starry_repair_failure_does_not_retry(self):
        def repair(check):
            raise RuntimeError('模拟奥创恢复失败')
        with self.assertLogs(level='WARNING'):
            waits,records=self.run_events([(2,1),(3,None)],lambda *_:self.fail('误用了显示器联动'),
                                          confirm=lambda *_:self.fail('不应启动复核'),repair=repair)
        self.assertEqual(waits,[None,None])
        self.assertEqual(records,[(2,1,'模拟奥创恢复失败',None)])

    def test_off_on_off_uses_only_latest_target_after_settle(self):
        calls=[]
        waits,records=self.run_events([(1,0),(2,1),(3,0),None,(4,None)],
                                      lambda state,check:calls.append(state),settle=.4)
        self.assertEqual(calls,[0])
        self.assertEqual(records,[(3,0,None,None)])

    def test_audit_repairs_a_late_dark_result_while_display_is_on(self):
        calls=[]
        with self.assertLogs(level='WARNING'):
            waits,records=self.run_events([(1,1),None,None,None,(2,None)],
                lambda state,check:calls.append(state),confirm=lambda state,check:len(calls)>1,audit_delays=(2,6))
        self.assertEqual(calls,[1,1])
        self.assertIn('迟到',records[1][2])
        self.assertEqual(waits,[None,2,3,6,None])

    def test_inflight_transition_is_superseded_even_if_final_state_equals_old_state(self):
        intent=power_sync.DisplayIntent()
        intent.publish(1)
        calls=[]
        records=[]
        def apply(state,check):
            calls.append(state)
            if len(calls)==1:
                intent.publish(0)
                intent.publish(1)
            check()
        def record(*state):
            records.append(state)
            intent.publish(None)
        power_sync.process_power_events(intent,apply,record,label='测试')
        self.assertEqual(calls,[1,1])
        self.assertEqual(records,[(3,1,None,None)])

    def test_dim_and_on_have_one_target(self):
        intent=power_sync.DisplayIntent()
        self.assertEqual(intent.publish(1),1)
        self.assertIsNone(intent.publish(2))
        self.assertEqual(intent.wait_after(0,0),(1,1))

    def test_aura_does_not_start_old_script_after_display_off(self):
        from unittest.mock import Mock
        intent=power_sync.DisplayIntent()
        revision=intent.publish(1)
        obj=Mock()
        obj.get_QueryAllDeviceStatus.return_value=RestoreTests.profile(mode=1)
        obj._oleobj_.InvokeTypes.side_effect=lambda *args:intent.publish(0)
        with self.assertRaises(power_sync.DisplaySuperseded):
            power_sync.AuraProfiles._apply(obj,RestoreTests.profile(),'<root><header>AURA_3.0</header></root>',
                                           check=lambda:intent.check(revision))
        self.assertEqual(obj._oleobj_.InvokeTypes.call_count,1)

    def test_pending_backup_does_not_mean_dark_was_applied(self):
        with TemporaryDirectory() as directory:
            aura=power_sync.AuraProfiles.__new__(power_sync.AuraProfiles)
            aura.folder=Path(directory);aura.pending=aura.folder/'restore-pending.json'
            aura.pending.write_text('{}');(aura.folder/'off-profile.xml').write_text('off')
            original=aura.folder/'on-profile.xml';original.write_text('saved-original')
            with patch.object(aura,'_mediator',return_value=object()),patch.object(aura,'_apply') as apply:
                aura.dark();apply.assert_called_once()
            self.assertEqual(original.read_text(),'saved-original')
            self.assertTrue(aura.pending.exists())

    def test_dark_failure_keeps_original_backup_without_lighting_up(self):
        with TemporaryDirectory() as directory:
            aura=power_sync.AuraProfiles.__new__(power_sync.AuraProfiles)
            aura.folder=Path(directory);aura.pending=aura.folder/'restore-pending.json'
            (aura.folder/'off-profile.xml').write_text('off')
            script=aura.folder/'script.xml';script.write_text('<root><header>AURA_3.0</header></root>')
            from unittest.mock import Mock
            obj=Mock();obj.get_QueryAllDeviceStatus.return_value=RestoreTests.profile()
            with patch.object(power_sync,'SCRIPT',script),patch.object(aura,'_mediator',return_value=obj),patch.object(aura,'_apply',side_effect=RuntimeError('切换失败')),patch.object(aura,'restore') as restore:
                with self.assertRaises(RuntimeError):aura.dark()
                restore.assert_not_called()
            self.assertEqual((aura.folder/'on-profile.xml').read_text(),RestoreTests.profile())
            self.assertEqual((aura.folder/'on-script.xml').read_text(),script.read_text())
            self.assertTrue(aura.pending.exists())

    def test_dynamic_engine_is_restarted_when_same_script_did_not_restore(self):
        desired=RestoreTests.profile();script='<root><header>AURA_3.0</header></root>'
        class Mediator:
            def __init__(self):self._oleobj_=self;self.calls=[];self.current=RestoreTests.profile(mode=1)
            def get_QueryAllDeviceStatus(self):return self.current
            def InvokeTypes(self,*args):
                self.calls.append(args[0])
                if args[0]==60 and len(self.calls)==4:self.current=desired
        obj=Mediator()
        with TemporaryDirectory() as directory:
            target=Path(directory)/'script.xml';target.write_text(script)
            with patch.object(power_sync,'SCRIPT',target),patch.object(power_sync.time,'monotonic',side_effect=itertools.count(0,11)),patch.object(power_sync.time,'sleep'),self.assertLogs(level='INFO'):
                power_sync.AuraProfiles._apply(obj,desired,script)
        self.assertEqual(obj.calls,[1,60,1,60])

    def test_static_mode_retries_a_dropped_native_request(self):
        desired=RestoreTests.profile(mode=1)
        class Mediator:
            def __init__(self):self._oleobj_=self;self.calls=[];self.current=RestoreTests.profile()
            def get_QueryAllDeviceStatus(self):return self.current
            def InvokeTypes(self,*args):
                self.calls.append(args[0])
                if len(self.calls)==2:self.current=desired
        obj=Mediator()
        with patch.object(power_sync.time,'monotonic',side_effect=itertools.count(0,11)),patch.object(power_sync.time,'sleep'),self.assertLogs(level='INFO'):
            power_sync.AuraProfiles._apply(obj,desired)
        self.assertEqual(obj.calls,[1,1])

class StartupAuraTests(unittest.TestCase):
    def test_manual_dark_stays_dark_across_display_changes(self):
        from unittest.mock import Mock
        with TemporaryDirectory() as directory:
            aura=object.__new__(power_sync.AuraProfiles)
            aura.folder=Path(directory);aura.pending=aura.folder/'restore-pending.json'
            (aura.folder/'off-profile.xml').write_text('dark')
            obj=Mock();obj.get_QueryAllDeviceStatus.return_value=RestoreTests.profile(mode=1)
            with patch.object(aura,'_mediator',return_value=obj),patch.object(aura,'_apply') as apply:
                self.assertFalse(aura.follow_on(capture=True))
                aura.dark()
                self.assertFalse(aura.follow_on(capture=True))
                apply.assert_not_called()
            self.assertFalse(aura.pending.exists())

    def test_manual_lit_selection_releases_existing_automatic_dark_ownership(self):
        from unittest.mock import Mock
        with TemporaryDirectory() as directory:
            aura=object.__new__(power_sync.AuraProfiles)
            aura.folder=Path(directory);aura.pending=aura.folder/'restore-pending.json'
            aura.pending.touch()
            current=RestoreTests.profile(mode=5)
            obj=Mock();obj.get_QueryAllDeviceStatus.return_value=current
            script='<root><header>AURA_3.0</header></root>'
            with patch.object(aura,'_mediator',return_value=obj),patch.object(aura,'_apply') as apply, \
                 patch.object(aura,'_read_live_script',return_value=script):
                self.assertTrue(aura.observe_follow_state(0,lambda:None))
                self.assertTrue(aura.follow_on())
                apply.assert_not_called()
            self.assertFalse(aura.pending.exists())
            self.assertEqual((aura.folder/'on-profile.xml').read_text(encoding='utf-8'),current)

    def test_automatic_dark_has_a_matching_restore(self):
        from unittest.mock import Mock
        with TemporaryDirectory() as directory:
            aura=object.__new__(power_sync.AuraProfiles)
            aura.folder=Path(directory);aura.pending=aura.folder/'restore-pending.json'
            (aura.folder/'off-profile.xml').write_text('dark')
            lit=RestoreTests.profile()
            dark=RestoreTests.profile(mode=1)
            obj=Mock();obj.get_QueryAllDeviceStatus.side_effect=[lit,dark,lit]
            script='<root><header>AURA_3.0</header></root>'
            with patch.object(aura,'_mediator',return_value=obj),patch.object(aura,'_apply') as apply, \
                 patch.object(aura,'_read_live_script',return_value=script):
                aura.dark()
                self.assertTrue(aura.pending.exists())
                self.assertTrue(aura.follow_on())
                self.assertEqual([call.args[1] for call in apply.call_args_list],['dark',lit])
            self.assertFalse(aura.pending.exists())

    def test_native_keyboard_replaces_the_previously_saved_wdl_keyboard(self):
        def script(keyboard):
            return ('<root><header>AURA_3.0</header><viewport><group><device><type>'+keyboard+
                    '</type></device><device><type>WDL_Mouse</type></device></group></viewport>'
                    '<effectList><effect key="StarSingleEff0" /></effectList></root>')
        with TemporaryDirectory() as directory:
            aura=object.__new__(power_sync.AuraProfiles);aura.folder=Path(directory)
            (aura.folder/'on-script.xml').write_text(script('WDL_Keyboard'))
            aura._remember_lit(RestoreTests.profile(),script('Keyboard'))
            self.assertEqual(aura._script_devices(aura._restore_pair()[1]),{'Keyboard','WDL_Mouse'})


    def test_black_current_state_does_not_overwrite_lit_backup(self):
        from unittest.mock import Mock
        with TemporaryDirectory() as directory:
            aura=power_sync.AuraProfiles.__new__(power_sync.AuraProfiles)
            aura.folder=Path(directory);aura.pending=aura.folder/'restore-pending.json'
            profile=RestoreTests.profile();script='<root><header>AURA_3.0</header></root>'
            (aura.folder/'on-profile.xml').write_text(profile)
            (aura.folder/'on-script.xml').write_text(script)
            (aura.folder/'off-profile.xml').write_text(RestoreTests.profile(mode=1))
            obj=Mock();obj.get_QueryAllDeviceStatus.return_value=RestoreTests.profile(mode=1)
            with patch.object(aura,'_mediator',return_value=obj),patch.object(aura,'_apply'):
                aura.dark()
            self.assertEqual((aura.folder/'on-profile.xml').read_text(),profile)
            self.assertFalse(aura.pending.exists())

    def test_corrupted_on_backup_falls_back_to_confirmed_starry_pair(self):
        with TemporaryDirectory() as directory:
            aura=power_sync.AuraProfiles.__new__(power_sync.AuraProfiles);aura.folder=Path(directory)
            (aura.folder/'on-profile.xml').write_text(RestoreTests.profile(mode=1))
            (aura.folder/'on-script.xml').write_text('<root><header>AURA_3.0</header></root>')
            (aura.folder/'star-confirmed-profile.xml').write_text(RestoreTests.profile())
            (aura.folder/'star-confirmed-script.xml').write_text('<root><header>AURA_3.0</header></root>')
            self.assertEqual(aura._restore_pair()[0],RestoreTests.profile())

    def test_same_modes_but_disabled_group_fails_verification(self):
        import xml.etree.ElementTree as ET
        desired=RestoreTests.profile();actual=desired.replace('<isenabled>1','<isenabled>0')
        self.assertFalse(power_sync.AuraProfiles._group_matches(ET.fromstring(actual),ET.fromstring(desired)))

    def test_added_receiver_does_not_break_existing_devices_verification(self):
        import xml.etree.ElementTree as ET
        desired=ET.fromstring(RestoreTests.profile())
        actual=ET.fromstring(RestoreTests.profile())
        ET.SubElement(actual,'ingroupdevice',key='Keyboard').text='47'
        led=ET.SubElement(actual.find('./device/scene/mode'),'led',key='22')
        ET.SubElement(led,'DeviceName').text='Keyboard'
        self.assertTrue(power_sync.AuraProfiles._group_matches(actual,desired))
        actual.find('./device/scene/mode/color').text='12'
        self.assertFalse(power_sync.AuraProfiles._group_matches(actual,desired))

    def test_matching_files_still_restart_dynamic_engine_when_forced(self):
        from unittest.mock import Mock
        desired=RestoreTests.profile();script='<root><header>AURA_3.0</header></root>'
        obj=Mock();obj.get_QueryAllDeviceStatus.return_value=desired
        with TemporaryDirectory() as directory:
            target=Path(directory)/'script.xml';target.write_text(script)
            with patch.object(power_sync,'SCRIPT',target):
                power_sync.AuraProfiles._apply(obj,desired,script,restart_dynamic=True)
        self.assertEqual([call.args[0] for call in obj._oleobj_.InvokeTypes.call_args_list],[60])

    def test_same_modes_with_disabled_group_cannot_report_success(self):
        from unittest.mock import Mock
        desired=RestoreTests.profile(mode=5)
        obj=Mock();obj.get_QueryAllDeviceStatus.return_value=desired.replace('<isenabled>1','<isenabled>0')
        with patch.object(power_sync.time,'monotonic',side_effect=itertools.count(0,11)),patch.object(power_sync.time,'sleep'):
            with self.assertRaisesRegex(RuntimeError,'完整配置校验失败'):
                power_sync.AuraProfiles._apply(obj,desired)
        self.assertEqual(obj._oleobj_.InvokeTypes.call_count,2)

    def test_forced_restore_without_marker_submits_dynamic_script(self):
        with TemporaryDirectory() as directory:
            aura=power_sync.AuraProfiles.__new__(power_sync.AuraProfiles)
            aura.folder=Path(directory);aura.pending=aura.folder/'restore-pending.json'
            script='<root><header>AURA_3.0</header></root>'
            (aura.folder/'on-profile.xml').write_text(RestoreTests.profile())
            (aura.folder/'on-script.xml').write_text(script)
            from unittest.mock import Mock
            obj=Mock();obj.get_QueryAllDeviceStatus.return_value=RestoreTests.profile()
            with patch.object(aura,'_mediator',return_value=obj),patch.object(aura,'_apply') as apply:
                aura.restore(force=True)
            self.assertTrue(apply.call_args.kwargs['restart_dynamic'])
            self.assertFalse(aura.pending.exists())

class OmniTests(unittest.TestCase):
    def test_star_readback_normalizes_light_color_and_offline_orders(self):
        import xml.etree.ElementTree as ET
        from unittest.mock import Mock
        extra='<led key="0"><DeviceName>RAM</DeviceName><color>0</color><hue>0.000000</hue><saturation>0.000000</saturation><lightness>0.000000</lightness></led><effect_path_order><order key="WDL_Keyboard">1</order><order key="WDL_Mouse">2</order></effect_path_order>'
        expected=RestoreTests.profile().replace('<color>255</color>',extra)
        actual=(expected.replace('<color>0','<color>255')
                .replace('<saturation>0','<saturation>1').replace('<lightness>0.0','<lightness>0.5')
                .replace('>1</order>','>-1</order>').replace('>2</order>','>-1</order>'))
        self.assertTrue(power_sync.AuraProfiles._group_matches(ET.fromstring(actual),ET.fromstring(expected)))
        online=ET.fromstring(actual)
        ET.SubElement(online,'connecteddevice',key='WDL_Keyboard').text='47'
        self.assertFalse(power_sync.AuraProfiles._group_matches(online,ET.fromstring(expected)))
        static=actual.replace('mode key="100"','mode key="5"')
        self.assertFalse(power_sync.AuraProfiles._group_matches(ET.fromstring(static),ET.fromstring(expected.replace('mode key="100"','mode key="5"'))))
        script='<root><header>AURA_3.0</header></root>'
        obj=Mock();obj.get_QueryAllDeviceStatus.return_value=actual
        with TemporaryDirectory() as folder:
            path=Path(folder)/'script.xml';path.write_text(script,encoding='utf-8')
            with patch.object(power_sync,'SCRIPT',path):power_sync.AuraProfiles._apply(obj,expected,script)
        obj._oleobj_.InvokeTypes.assert_not_called()

    @staticmethod
    def with_keyboard(profile):
        return profile.replace('<device key="Group">',
            '<connecteddevice key="WDL_Keyboard">47</connecteddevice>'
            '<ingroupdevice key="WDL_Keyboard">47</ingroupdevice><device key="Group">'
        ).replace('<color>255</color>', '<led key="7"><DeviceName>WDL_Keyboard</DeviceName></led><color>255</color>')

    def test_offline_saved_keyboard_does_not_resubmit_matching_configuration(self):
        from unittest.mock import Mock
        actual=RestoreTests.profile(mode=1)
        obj=Mock();obj.get_QueryAllDeviceStatus.return_value=actual
        power_sync.AuraProfiles._apply(obj,self.with_keyboard(actual),dark=True)
        obj._oleobj_.InvokeTypes.assert_not_called()

    def test_keeps_current_keyboard_when_applying_older_profile(self):
        import xml.etree.ElementTree as ET
        profile=RestoreTests.profile().replace('<color>', '<led key="0"><DeviceName>RAM</DeviceName></led><color>')
        actual=ET.fromstring(self.with_keyboard(profile))
        target=ET.fromstring(profile)
        power_sync.AuraProfiles._online_profile(target,actual)
        self.assertEqual([n.get('key') for n in target.findall('ingroupdevice')],['RAM','WDL_Keyboard'])
        self.assertTrue(power_sync.AuraProfiles._group_matches(actual,target))

    def test_incomplete_starry_backup_uses_known_working_keyboard_effect(self):
        import xml.etree.ElementTree as ET
        script='<root><header>AURA_3.0</header><viewport><group key="StarSingleEff1">{}</group></viewport><effectList><effect key="StarSingleEff1"/></effectList></root>'
        device='<device><type>WDL_Keyboard</type></device>'
        profile=self.with_keyboard(RestoreTests.profile())
        with TemporaryDirectory() as directory:
            aura=power_sync.AuraProfiles.__new__(power_sync.AuraProfiles);aura.folder=Path(directory)
            for name in ('on','star-confirmed'):
                (aura.folder/f'{name}-profile.xml').write_text(profile)
            (aura.folder/'on-script.xml').write_text(script.format(''))
            (aura.folder/'star-confirmed-script.xml').write_text(script.format(device))
            self.assertIn(device,aura._restore_pair(ET.fromstring(profile))[1])

    def test_offline_keyboard_effect_references_are_filtered_together(self):
        script='<root><viewport><group key="StarSingleEff1"><device><type>WDL_Keyboard</type></device></group><group key="StarSingleEff2"><device><type>DIMM</type></device></group></viewport><effectProvider><queue><effect key="StarSingleEff1"><viewport>StarSingleEff1</viewport></effect><effect key="StarSingleEff2"/></queue></effectProvider><effectList><effect key="StarSingleEff1"/><effect key="StarSingleEff2"/></effectList></root>'
        filtered=power_sync.AuraProfiles._online_script(script,{'RAM'})
        self.assertNotIn('StarSingleEff1',filtered)
        self.assertEqual(filtered.count('StarSingleEff2'),3)
