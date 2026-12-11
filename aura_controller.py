"""Capture local Aura presets and follow Windows monitor power through the ASUS LightingService."""

import argparse
import logging
import os
import tempfile
from pathlib import Path
import xml.etree.ElementTree as ET

import power_sync


def save_text(path, text):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8",
                                     suffix=".tmp", delete=False) as handle:
        name = handle.name
        try:
            handle.write(text)
        except BaseException:
            handle.close()
            Path(name).unlink(missing_ok=True)
            raise
    try:
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def capture(kind, aura, script_path):
    profile = aura._mediator().get_QueryAllDeviceStatus()
    root = ET.fromstring(profile)
    if root.findtext("header") != "ASUS_AURA":
        raise ValueError("Unexpected Aura profile format.")
    if kind == "off":
        group = root.find('./device[@key="Group"]')
        mode = None if group is None else group.find('./scene[@key="S0"]/mode')
        if mode is None or mode.get("key") != "1" or group.findtext("isenabled") != "0":
            raise ValueError("Select the Dark effect in Armoury Crate before capturing it.")
        save_text(aura.folder / "off-profile.xml", profile)
    else:
        if not aura._is_lit_profile(profile):
            raise ValueError("Select a lit effect in Armoury Crate before capturing it.")
        script = script_path.read_text(encoding="utf-8")
        if ET.fromstring(script).findtext("header") != "AURA_3.0":
            raise ValueError("Unexpected Aura script format.")
        save_text(aura.folder / "on-script.xml", script)
        save_text(aura.folder / "on-profile.xml", profile)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["capture-on", "capture-off", "watch", "stop", "restore"])
    parser.add_argument("--keep-lit", action="store_true", help="While watching, restore the saved effect if the lights turn off with the display still on.")
    args = parser.parse_args()
    if args.keep_lit and args.action != "watch":
        parser.error("--keep-lit is only available with watch.")
    if args.action == "stop":
        power_sync.stop_background()
        return
    aura = power_sync.AuraProfiles()
    if args.action == "restore":
        aura.restore(force=True)
    elif args.action == "watch":
        aura._restore_pair()
        if not (aura.folder / "off-profile.xml").is_file():
            parser.error("Run capture-off before watch.")
        logging.basicConfig(level=logging.INFO, format="%(message)s")
        logging.info("Starting the monitor listener. Run 'aura_controller.py stop' in another elevated terminal to finish.")
        result = power_sync.run_background(keep_lit=True) if args.keep_lit else power_sync.run_background()
        if result.get("already_running"):
            logging.info("The lighting watcher is already running in this Windows session.")
    else:
        capture(args.action.split("-")[1], aura, power_sync.SCRIPT)
        print(f"Preset saved in {aura.folder}")


if __name__ == "__main__":
    main()
