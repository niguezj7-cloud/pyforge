"""
Android Activity, Privilege & Spyware Audit Monitor (Python Kivy)
-----------------------------------------------------------------
Monitors running Android apps/services (including system-named apps) and audits
escalated privileges, sensitive sensor/clipboard usage, hidden iconless apps,
and status-bar icons in plain language.

Backends:
1. ADB Mode (PC or Termux with USB/Wireless Debugging — RECOMMENDED for spyware checks):
   - Requires `adb` in PATH and an authorized device (`adb devices`).
   - Audits:
     * Status-bar icon slots (`dumpsys statusbar`)
     * Active foreground & background services (`dumpsys activity services`)
     * Hidden user-installed apps with NO launcher icon (stay hidden from app drawer)
     * Fake system apps (user-installed `-3` packages mimicking system names)
     * Escalated privileges (Device Admins, Accessibility Services, Notification Listeners)
     * Recent sensitive permissions (`appops`: Clipboard, Mic, Camera, Location, SMS, Call Log, Contacts)
   * Headless / Termux:  python Android_Monitor.py audit        (also: scan, --serial HOST:PORT, --adb PATH)
     Needs no Kivy. Run it in Termux after `adb pair` + `adb connect` to this phone's Wireless debugging.
2. On-Device Android Mode (via pyjnius + UsageStatsManager):
   - Package with Buildozer (requirements = python3,kivy,pyjnius,android).
   - Grant "Usage Access" in Android Settings -> Apps -> Special app access -> Usage access.
"""

from __future__ import annotations

import datetime
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Dict, List, Optional, Set, Tuple

try:
    from kivy.app import App
    from kivy.clock import Clock
    from kivy.core.window import Window
    from kivy.metrics import dp
    from kivy.uix.boxlayout import BoxLayout
    from kivy.uix.button import Button
    from kivy.uix.label import Label
    from kivy.uix.scrollview import ScrollView
    from kivy.uix.spinner import Spinner
    from kivy.uix.textinput import TextInput

    KIVY_OK = True
except Exception:  # Termux / plain Python: the audit still runs from the command line
    KIVY_OK = False
    App = BoxLayout = object  # type: ignore

ON_ANDROID = False
try:
    from jnius import autoclass  # type: ignore

    PythonActivity = autoclass("org.kivy.android.PythonActivity")
    ON_ANDROID = True
except Exception:
    ON_ANDROID = False


USAGE_EVENT_DESCRIPTIONS = {
    1: "opened and moved to the foreground (on screen)",
    2: "moved to the background",
    5: "updated its screen configuration",
    7: "received a user tap or interaction",
    8: "triggered a shortcut action",
    15: "woke up briefly or became active",
    16: "went to sleep / inactive",
    19: "started a foreground service (often shows a status-bar icon)",
    20: "stopped a foreground service",
    23: "stopped running in the foreground",
}

STATUS_ICON_KEYWORDS = (
    "radio",
    "fm",
    "tuner",
    "hotspot",
    "tether",
    "cast",
    "miracast",
    "widi",
    "nfc",
    "volte",
    "vowifi",
    "ims",
    "broadcast",
    "cellbroadcast",
    "bluetooth",
    "vpn",
)

# Keywords spyware commonly uses to disguise itself as a system app
SYSTEM_MIMIC_KEYWORDS = (
    "system",
    "update",
    "service",
    "android",
    "security",
    "framework",
    "daemon",
    "sync",
    "setting",
    "config",
    "radio",
    "google",
    "play",
    "core",
    "patch",
)

SENSITIVE_APPOPS = {
    "READ_CLIPBOARD": "Clipboard (copied text/passwords)",
    "RECORD_AUDIO": "Microphone",
    "CAMERA": "Camera",
    "FINE_LOCATION": "Precise GPS Location",
    "COARSE_LOCATION": "Approximate Location",
    "READ_SMS": "SMS Messages",
    "RECEIVE_SMS": "Incoming SMS",
    "READ_CALL_LOG": "Call History",
    "READ_CONTACTS": "Contacts",
    "SYSTEM_ALERT_WINDOW": "Draw Over Other Apps",
}


def now_str() -> str:
    return datetime.datetime.now().strftime("%H:%M:%S")


class AndroidMonitorBackend:
    """Collects running app activity, status-bar icons, and privilege audits."""

    def __init__(self) -> None:
        self._last_event_ts_ms: int = int((time.time() - 120) * 1000)
        self._known_services: Dict[str, str] = {}
        self._adb_path: Optional[str] = None
        self._serial: Optional[str] = os.environ.get("ANDROID_SERIAL") or None

    # ------------------------------------------------------------------
    # Mode 1: On-Device Android (pyjnius + UsageStatsManager)
    # ------------------------------------------------------------------
    def has_usage_stats_permission(self) -> bool:
        if not ON_ANDROID:
            return False
        try:
            activity = PythonActivity.mActivity
            Context = autoclass("android.content.Context")
            AppOpsManager = autoclass("android.app.AppOpsManager")
            Process = autoclass("android.os.Process")

            app_ops = activity.getSystemService(Context.APP_OPS_SERVICE)
            mode = app_ops.checkOpNoThrow(
                AppOpsManager.OPSTR_GET_USAGE_STATS,
                Process.myUid(),
                activity.getPackageName(),
            )
            return mode == AppOpsManager.MODE_ALLOWED
        except Exception:
            return False

    def open_usage_access_settings(self) -> str:
        if not ON_ANDROID:
            return "Not running on Android."
        try:
            Intent = autoclass("android.content.Intent")
            Settings = autoclass("android.provider.Settings")
            intent = Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS)
            PythonActivity.mActivity.startActivity(intent)
            return "Opened Android Usage Access settings. Enable permission for this app, then tap Scan Now."
        except Exception as exc:
            return f"Could not open settings automatically: {exc}"

    def _get_app_label_android(self, pm, package_name: str) -> str:
        try:
            app_info = pm.getApplicationInfo(package_name, 0)
            label = pm.getApplicationLabel(app_info)
            return str(label) if label else package_name
        except Exception:
            return package_name

    def scan_on_device(self, suspects_only: bool = False) -> List[str]:
        if not ON_ANDROID:
            return ["[Info] On-device UsageStats is only available when running as an Android APK."]

        if not self.has_usage_stats_permission():
            return [
                "[Permission Needed] Usage Access is not granted.",
                "Tap 'Grant Usage Access' or go to Settings -> Apps -> Special app access -> Usage access.",
            ]

        logs: List[str] = []
        try:
            activity = PythonActivity.mActivity
            Context = autoclass("android.content.Context")
            Intent = autoclass("android.content.Intent")
            ApplicationInfo = autoclass("android.content.pm.ApplicationInfo")
            usm = activity.getSystemService(Context.USAGE_STATS_SERVICE)
            pm = activity.getPackageManager()

            end_ms = int(time.time() * 1000)
            start_ms = self._last_event_ts_ms
            events = usm.queryEvents(start_ms, end_ms)
            Event = autoclass("android.app.usage.UsageEvents$Event")
            event_obj = Event()

            seen_lines = set()
            while events.hasNextEvent():
                events.getNextEvent(event_obj)
                pkg = str(event_obj.getPackageName())
                etype = int(event_obj.getEventType())
                ts = int(event_obj.getTimeStamp())

                if ts > self._last_event_ts_ms:
                    self._last_event_ts_ms = ts

                label = self._get_app_label_android(pm, pkg)
                is_suspect = any(k in pkg.lower() or k in label.lower() for k in STATUS_ICON_KEYWORDS)
                if suspects_only and not is_suspect and etype not in (19, 20):
                    continue

                desc = USAGE_EVENT_DESCRIPTIONS.get(etype)
                if not desc:
                    continue

                t_str = datetime.datetime.fromtimestamp(ts / 1000.0).strftime("%H:%M:%S")
                flag = " [SUSPECT]" if is_suspect else ""
                line = f"[{t_str}]{flag} {label} ({pkg}) {desc}."
                if line not in seen_lines:
                    seen_lines.add(line)
                    logs.append(line)

            # Build set of packages that have a visible launcher icon
            launcher_intent = Intent(Intent.ACTION_MAIN)
            launcher_intent.addCategory(Intent.CATEGORY_LAUNCHER)
            resolved = pm.queryIntentActivities(launcher_intent, 0)
            launcher_pkgs: Set[str] = set()
            for i in range(resolved.size()):
                ri = resolved.get(i)
                launcher_pkgs.add(str(ri.activityInfo.packageName))

            # Check user-installed apps without icons or mimicking system names
            installed = pm.getInstalledApplications(0)
            mimics: List[str] = []
            hidden_no_icon: List[str] = []
            for i in range(installed.size()):
                info = installed.get(i)
                is_system = bool(info.flags & ApplicationInfo.FLAG_SYSTEM)
                if not is_system:
                    pkg = str(info.packageName)
                    label = str(pm.getApplicationLabel(info))
                    if any(k in pkg.lower() or k in label.lower() for k in SYSTEM_MIMIC_KEYWORDS):
                        mimics.append(f"{label} ({pkg})")
                    if pkg not in launcher_pkgs:
                        hidden_no_icon.append(f"{label} ({pkg})")

            if mimics:
                logs.append(
                    f"[{now_str()}] [WARNING] User-installed apps with system-like names: "
                    + ", ".join(sorted(set(mimics))[:15])
                )
            if hidden_no_icon:
                logs.append(
                    f"[{now_str()}] [HIDDEN APPS] User-installed apps with NO launcher icon (stay hidden): "
                    + ", ".join(sorted(set(hidden_no_icon))[:20])
                )

            if not logs:
                logs.append(f"[{now_str()}] No new app activity events in this interval.")
        except Exception as exc:
            logs.append(f"[{now_str()}] On-device scan error: {exc}")

        return logs

    # ------------------------------------------------------------------
    # Mode 2: ADB Mode (PC or Termux with adb connected)
    # ------------------------------------------------------------------
    TERMUX_ADB = "/data/data/com.termux/files/usr/bin/adb"
    NO_SERIAL_CMDS = ("devices", "connect", "disconnect", "pair", "start-server", "kill-server", "version")

    def _find_adb(self) -> Optional[str]:
        if self._adb_path and os.path.isfile(self._adb_path):
            return self._adb_path
        for cand in (os.environ.get("ADB"), shutil.which("adb"), self.TERMUX_ADB):
            if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
                self._adb_path = cand
                return cand
        return None

    def adb_available(self) -> bool:
        return self._find_adb() is not None

    def _run_adb(self, args: List[str], timeout: int = 10) -> Tuple[bool, str]:
        adb = self._find_adb()
        if not adb:
            return False, "adb not found"
        cmd = [adb]
        if self._serial and args and args[0] not in self.NO_SERIAL_CMDS:
            cmd += ["-s", self._serial]  # needed as soon as two entries (ip:port + mDNS) point at one phone
        try:
            proc = subprocess.run(cmd + args, capture_output=True, text=True, timeout=timeout)
            if proc.returncode != 0:
                return False, proc.stderr.strip() or proc.stdout.strip()
            return True, proc.stdout
        except subprocess.TimeoutExpired:
            return False, f"adb {' '.join(args[:3])} timed out after {timeout}s"
        except Exception as exc:
            return False, str(exc)

    def _check_adb_device(self) -> Optional[str]:
        if not self.adb_available():
            return (
                "[ADB Not Found] 'adb' is not installed or not in PATH. On a PC install Android Platform Tools. "
                "On this phone run the audit in Termux instead (pkg install android-tools python; "
                "python Android_Monitor.py audit): an app cannot run Termux's adb from another app."
            )
        ok, dev_out = self._run_adb(["devices"])
        if not ok:
            return f"[ADB Error] {dev_out}"
        states: Dict[str, str] = {}
        for line in dev_out.splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2:
                states[parts[0]] = parts[1]
        ready = [d for d, st in states.items() if st == "device"]
        if self._serial and self._serial not in ready:
            return f"[No Device] '{self._serial}' is not connected (state: {states.get(self._serial, 'missing')})."
        if not ready:
            hint = ""
            if "unauthorized" in states.values():
                hint = " A device is 'unauthorized': accept the RSA prompt (tick 'Always allow')."
            elif "offline" in states.values():
                hint = " A device is 'offline': toggle Wireless debugging off/on, then `adb disconnect` and connect again."
            return (
                "[No Device] No authorized Android device detected via ADB. Connect via USB, or use Wireless "
                "debugging (adb pair HOST:PAIRPORT, then adb connect HOST:PORT)." + hint
            )
        if not self._serial:
            # several entries can point at one phone (ip:port and adb-...._adb-tls-connect); take a plain ip:port first
            self._serial = sorted(ready, key=lambda d: (d.startswith("adb-"), d))[0]
        return None

    def _get_launcher_packages_adb(self) -> Set[str]:
        """Return packages that expose a launcher icon in the app drawer."""
        launcher_pkgs: Set[str] = set()
        ok, out = self._run_adb(
            [
                "shell",
                "cmd",
                "package",
                "query-activities",
                "-a",
                "android.intent.action.MAIN",
                "-c",
                "android.intent.category.LAUNCHER",
            ],
            timeout=12,
        )
        if ok and out:
            for m in re.finditer(r"packageName=([^\s]+)", out):
                launcher_pkgs.add(m.group(1))
            if launcher_pkgs:
                return launcher_pkgs

        # Fallback for older Android versions without `cmd package query-activities`
        ok2, out2 = self._run_adb(["shell", "dumpsys", "package"], timeout=15)
        if ok2 and out2:
            in_launcher_section = False
            for line in out2.splitlines():
                if "android.intent.action.MAIN:" in line:
                    in_launcher_section = True
                    continue
                if in_launcher_section:
                    if not line.startswith(" "):
                        in_launcher_section = False
                        continue
                    m = re.search(r"\b([a-zA-Z0-9_]+(?:\.[a-zA-Z0-9_]+)+)/", line)
                    if m:
                        launcher_pkgs.add(m.group(1))
        return launcher_pkgs

    def scan_via_adb(self, suspects_only: bool = False) -> List[str]:
        err = self._check_adb_device()
        if err:
            return [err]

        logs: List[str] = []
        ts = now_str()

        # 1. Status Bar icon slots
        ok_sb, sb_out = self._run_adb(["shell", "dumpsys", "statusbar"])
        if ok_sb and sb_out:
            active_slots = []
            for line in sb_out.splitlines():
                low = line.lower()
                if "slot=" in low and ("visible=true" in low or "icon=" in low):
                    if any(k in low for k in STATUS_ICON_KEYWORDS) or not suspects_only:
                        active_slots.append(" ".join(line.strip().split())[:140])
            if active_slots:
                logs.append(f"[{ts}] Active status-bar icon slots:")
                for s in active_slots[:12]:
                    logs.append(f"   • {s}")

        # 2. Running foreground & background services (including system apps)
        ok_svc, svc_out = self._run_adb(["shell", "dumpsys", "activity", "services"])
        if ok_svc and svc_out:
            current_services: Dict[str, str] = {}
            current_pkg: Optional[str] = None

            for line in svc_out.splitlines():
                m_rec = re.search(r"\* ServiceRecord\{[^\s]+ u\d+ ([^/\s]+)/([^\}\s]+)", line)
                if m_rec:
                    current_pkg = m_rec.group(1)
                    svc_name = m_rec.group(2)
                    current_services[current_pkg] = svc_name
                elif current_pkg and "isForeground=true" in line:
                    svc_name = current_services.get(current_pkg, "service")
                    is_suspect = any(k in current_pkg.lower() or k in svc_name.lower() for k in STATUS_ICON_KEYWORDS)
                    if not suspects_only or is_suspect:
                        flag = " [STATUS-BAR SUSPECT]" if is_suspect else ""
                        logs.append(
                            f"[{ts}]{flag} '{current_pkg}' is running a foreground service ({svc_name}) — can place a status-bar icon."
                        )

            new_pkgs = set(current_services.keys()) - set(self._known_services.keys())
            if self._known_services and new_pkgs:
                for pkg in sorted(new_pkgs):
                    svc = current_services[pkg]
                    is_suspect = any(k in pkg.lower() or k in svc.lower() for k in STATUS_ICON_KEYWORDS)
                    if suspects_only and not is_suspect:
                        continue
                    flag = " [STATUS-BAR SUSPECT]" if is_suspect else ""
                    logs.append(f"[{ts}]{flag} '{pkg}' started background service '{svc}'.")
            self._known_services = current_services

        # 3. Active notifications
        ok_noti, noti_out = self._run_adb(["shell", "dumpsys", "notification", "--noredact"])
        if ok_noti and noti_out:
            noti_pkgs = re.findall(r"NotificationRecord\([^\s]+ pkg=([^\s]+)", noti_out)
            for pkg in sorted(set(noti_pkgs)):
                is_suspect = any(k in pkg.lower() for k in STATUS_ICON_KEYWORDS)
                if suspects_only and not is_suspect:
                    continue
                flag = " [STATUS-BAR SUSPECT]" if is_suspect else ""
                logs.append(f"[{ts}]{flag} '{pkg}' holds an active status-bar notification.")

        if not logs:
            logs.append(f"[{ts}] Scan complete. No matching active services or status-bar suspects found.")
        return logs

    def run_spyware_audit_adb(self) -> List[str]:
        """Deep ADB audit for hidden iconless apps, fake system apps, privileges, & clipboard/sensors."""
        err = self._check_adb_device()
        if err:
            return [err]

        logs: List[str] = [f"[{now_str()}] === Starting Spyware, Hidden App & Privilege Audit ==="]

        # A. User-installed (-3) apps: check for NO launcher icon (hidden) and system-mimic names
        ok_3p, out_3p = self._run_adb(["shell", "pm", "list", "packages", "-3", "-f"])
        launcher_pkgs = self._get_launcher_packages_adb()

        if ok_3p and out_3p:
            disguised = []
            hidden_no_icon = []
            for line in out_3p.splitlines():
                if "=" in line:
                    apk_path, pkg = line.replace("package:", "", 1).rsplit("=", 1)
                    if any(k in pkg.lower() for k in SYSTEM_MIMIC_KEYWORDS):
                        disguised.append((pkg, apk_path))
                    if launcher_pkgs and pkg not in launcher_pkgs:
                        hidden_no_icon.append((pkg, apk_path))

            if hidden_no_icon:
                logs.append(
                    f"[HIDDEN APPS] Found {len(hidden_no_icon)} user-installed app(s) with NO launcher icon (hidden from app drawer):"
                )
                for pkg, path in hidden_no_icon[:25]:
                    logs.append(f"   • {pkg} (installed at {path})")
            else:
                logs.append("[OK] All user-installed apps have normal launcher icons (or launcher query unavailable).")

            if disguised:
                logs.append(
                    f"[HIGH PRIORITY] Found {len(disguised)} user-installed app(s) using system-like names (not on /system partition):"
                )
                for pkg, path in disguised[:20]:
                    logs.append(f"   • {pkg} (installed at {path})")
            else:
                logs.append("[OK] No user-installed packages found using obvious system-mimic names.")

        # B. Device Administrators (spyware uses this to block uninstallation)
        ok_dp, out_dp = self._run_adb(["shell", "dumpsys", "device_policy"])
        if ok_dp and out_dp:
            admins = re.findall(r"Admin\{[^}]+ ([^/\s]+)/([^\}\s]+)", out_dp)
            if admins:
                logs.append(f"[PRIVILEGE] Active Device Administrators ({len(admins)}):")
                for pkg, cls in sorted(set(admins)):
                    logs.append(f"   • '{pkg}' has Device Admin privileges ({cls}) — can lock device or resist uninstall.")
            else:
                logs.append("[OK] No active Device Administrator apps found.")

        # C. Enabled Accessibility Services
        ok_acc, out_acc = self._run_adb(["shell", "settings", "get", "secure", "enabled_accessibility_services"])
        if ok_acc:
            acc_val = out_acc.strip()
            if acc_val and acc_val != "null":
                logs.append("[PRIVILEGE] Enabled Accessibility Services (can read screen & taps):")
                for item in acc_val.split(":"):
                    logs.append(f"   • {item}")
            else:
                logs.append("[OK] No Accessibility Services enabled.")

        # D. Enabled Notification Listeners
        ok_nl, out_nl = self._run_adb(["shell", "settings", "get", "secure", "enabled_notification_listeners"])
        if ok_nl:
            nl_val = out_nl.strip()
            if nl_val and nl_val != "null":
                logs.append("[PRIVILEGE] Enabled Notification Listeners (can read notifications/messages):")
                for item in nl_val.split(":"):
                    logs.append(f"   • {item}")
            else:
                logs.append("[OK] No Notification Listeners enabled.")

        # E. Sensitive AppOps (including READ_CLIPBOARD, Mic, Camera, Location, SMS, Call Log)
        ok_ao, out_ao = self._run_adb(["shell", "dumpsys", "appops"], timeout=15)
        if ok_ao and out_ao:
            current_pkg: Optional[str] = None
            findings: List[str] = []
            for line in out_ao.splitlines():
                m_pkg = re.match(r"^\s*Package\s+([^\s:]+):", line)
                if m_pkg:
                    current_pkg = m_pkg.group(1)
                    continue
                if current_pkg:
                    for op_key, op_label in SENSITIVE_APPOPS.items():
                        if f"{op_key}:" in line and "allow" in line.lower() and "time=" in line:
                            if current_pkg.startswith(("com.android.systemui", "android")):
                                continue
                            findings.append(f"   • '{current_pkg}' recently accessed: {op_label} ({op_key})")
                            break
            if findings:
                logs.append("[CLIPBOARD & SENSOR ACCESS] Apps with recent sensitive access (up to 30):")
                logs.extend(sorted(set(findings))[:30])

        logs.append(f"[{now_str()}] === Audit Complete ===")
        return logs


class MonitorRoot(BoxLayout):
    """Kivy UI for the Android Activity, Status-Bar & Spyware Monitor."""

    def __init__(self, **kwargs) -> None:
        super().__init__(orientation="vertical", padding=dp(12), spacing=dp(10), **kwargs)
        self.backend = AndroidMonitorBackend()
        self._monitor_event = None
        self._suspects_only = False
        self._log_lines: List[str] = []

        header = Label(
            text="[b]Android Activity & Spyware Audit Monitor[/b]",
            markup=True,
            size_hint_y=None,
            height=dp(36),
            font_size="18sp",
            halign="left",
            valign="middle",
        )
        header.bind(size=lambda inst, val: setattr(inst, "text_size", val))
        self.add_widget(header)

        # Row 1: Mode + Filter
        row1 = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(8))
        default_mode = "On-Device (UsageStats)" if ON_ANDROID else "ADB (PC / Wireless)"
        self.mode_spinner = Spinner(
            text=default_mode,
            values=("On-Device (UsageStats)", "ADB (PC / Wireless)"),
            size_hint_x=0.55,
        )
        self.filter_btn = Button(
            text="Filter: All Apps",
            size_hint_x=0.45,
            background_color=(0.22, 0.35, 0.52, 1),
        )
        self.filter_btn.bind(on_press=self.toggle_filter)
        row1.add_widget(self.mode_spinner)
        row1.add_widget(self.filter_btn)
        self.add_widget(row1)

        # Row 2: Scan / Live / Audit / Save
        row2 = BoxLayout(size_hint_y=None, height=dp(44), spacing=dp(6))
        self.scan_btn = Button(text="Scan Now", background_color=(0.15, 0.55, 0.35, 1))
        self.scan_btn.bind(on_press=lambda *_: self.run_scan_async())

        self.live_btn = Button(text="Live (5s)", background_color=(0.25, 0.45, 0.75, 1))
        self.live_btn.bind(on_press=self.toggle_live_monitor)

        self.audit_btn = Button(text="Spyware Audit", background_color=(0.70, 0.28, 0.22, 1))
        self.audit_btn.bind(on_press=lambda *_: self.run_audit_async())

        self.save_btn = Button(text="Save Log", background_color=(0.35, 0.35, 0.40, 1))
        self.save_btn.bind(on_press=self.save_log)

        row2.add_widget(self.scan_btn)
        row2.add_widget(self.live_btn)
        row2.add_widget(self.audit_btn)
        row2.add_widget(self.save_btn)
        self.add_widget(row2)

        if ON_ANDROID:
            perm_btn = Button(
                text="Grant Usage Access Permission (Android Settings)",
                size_hint_y=None,
                height=dp(40),
                background_color=(0.65, 0.40, 0.15, 1),
            )
            perm_btn.bind(on_press=lambda *_: self.append_logs([self.backend.open_usage_access_settings()]))
            self.add_widget(perm_btn)

        self.status_lbl = Label(
            text="Ready. Use 'Spyware Audit' (ADB) to check hidden iconless apps, clipboard reads, & admins.",
            size_hint_y=None,
            height=dp(26),
            font_size="12sp",
            color=(0.75, 0.85, 0.95, 1),
            halign="left",
            valign="middle",
        )
        self.status_lbl.bind(size=lambda inst, val: setattr(inst, "text_size", val))
        self.add_widget(self.status_lbl)

        scroll = ScrollView()
        self.log_box = TextInput(
            text="",
            readonly=True,
            multiline=True,
            background_color=(0.08, 0.09, 0.11, 1),
            foreground_color=(0.90, 0.93, 0.96, 1),
            font_size="13sp",
            size_hint_y=None,
        )
        self.log_box.bind(minimum_height=self.log_box.setter("height"))
        scroll.add_widget(self.log_box)
        self.add_widget(scroll)

        self.append_logs(
            [
                f"[{now_str()}] Monitor initialized ({'Android' if ON_ANDROID else 'Desktop/Host'} environment).",
                "Tip: Run 'Spyware Audit' in ADB mode to list hidden apps without launcher icons, clipboard readers, Device Admins, and Accessibility listeners.",
            ]
        )

    def toggle_filter(self, *_args) -> None:
        self._suspects_only = not self._suspects_only
        self.filter_btn.text = "Filter: Radio/Status Suspects" if self._suspects_only else "Filter: All Apps"

    def toggle_live_monitor(self, *_args) -> None:
        if self._monitor_event is None:
            self._monitor_event = Clock.schedule_interval(lambda dt: self.run_scan_async(), 5.0)
            self.live_btn.text = "Stop Live"
            self.live_btn.background_color = (0.75, 0.25, 0.25, 1)
            self.status_lbl.text = "Live monitoring active (scanning every 5 seconds)..."
            self.run_scan_async()
        else:
            self._monitor_event.cancel()
            self._monitor_event = None
            self.live_btn.text = "Live (5s)"
            self.live_btn.background_color = (0.25, 0.45, 0.75, 1)
            self.status_lbl.text = "Live monitoring paused."

    def run_scan_async(self) -> None:
        mode = self.mode_spinner.text
        suspects_only = self._suspects_only
        self.status_lbl.text = f"Scanning via {mode}..."

        def worker() -> None:
            if "On-Device" in mode:
                lines = self.backend.scan_on_device(suspects_only=suspects_only)
            else:
                lines = self.backend.scan_via_adb(suspects_only=suspects_only)
            Clock.schedule_once(lambda dt: self._on_scan_done(lines))

        threading.Thread(target=worker, daemon=True).start()

    def run_audit_async(self) -> None:
        mode = self.mode_spinner.text
        if "On-Device" in mode:
            self.append_logs(
                [
                    f"[{now_str()}] Deep Spyware Audit requires ADB Mode (PC or Termux with Wireless Debugging), "
                    "because Android blocks unrooted apps from reading other apps' Device Admin and AppOps logs."
                ]
            )
            return

        self.status_lbl.text = "Running Spyware, Hidden App & Clipboard Audit via ADB..."

        def worker() -> None:
            lines = self.backend.run_spyware_audit_adb()
            Clock.schedule_once(lambda dt: self._on_scan_done(lines))

        threading.Thread(target=worker, daemon=True).start()

    def _on_scan_done(self, lines: List[str]) -> None:
        self.append_logs(lines)
        self.status_lbl.text = f"Last scan at {now_str()} ({len(lines)} log entries)."

    def append_logs(self, lines: List[str]) -> None:
        self._log_lines.extend(lines)
        self._log_lines = self._log_lines[-500:]
        self.log_box.text = "\n".join(self._log_lines)

    def save_log(self, *_args) -> None:
        out_path = os.path.join(os.getcwd(), "android_activity_log.txt")
        try:
            with open(out_path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(self._log_lines) + "\n")
            self.status_lbl.text = f"Saved log to {out_path}"
        except Exception as exc:
            self.status_lbl.text = f"Failed to save log: {exc}"


class AndroidMonitorApp(App):
    def build(self) -> MonitorRoot:
        self.title = "Android Activity & Spyware Audit Monitor"
        if not ON_ANDROID:
            Window.size = (760, 580)
        return MonitorRoot()


def cli_main(argv: List[str]) -> int:
    """Headless run (Termux / PC): print the ADB scan or audit and save it to a file."""
    import argparse

    ap = argparse.ArgumentParser(description="Android activity & spyware audit over ADB (no Kivy needed)")
    ap.add_argument("mode", nargs="?", choices=["audit", "scan", "both"], default="audit")
    ap.add_argument("--serial", help="device to use, e.g. 192.168.1.20:37000 (see `adb devices`)")
    ap.add_argument("--adb", help="path to the adb binary")
    ap.add_argument("--suspects-only", action="store_true", help="scan: only show suspicious entries")
    ap.add_argument("-o", "--output", default="android_audit_log.txt", help="where to save the log")
    args = ap.parse_args(argv)

    backend = AndroidMonitorBackend()
    if args.adb:
        backend._adb_path = args.adb
    if args.serial:
        backend._serial = args.serial
    lines: List[str] = []
    if args.mode in ("scan", "both"):
        lines += backend.scan_via_adb(suspects_only=args.suspects_only)
    if args.mode in ("audit", "both"):
        lines += backend.run_spyware_audit_adb()
    print("\n".join(lines))
    try:
        with open(args.output, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        print(f"\nSaved to {os.path.abspath(args.output)}")
    except OSError as exc:
        print(f"\nCould not save the log: {exc}")
    failed = bool(lines) and lines[0].startswith(("[ADB", "[No Device"))
    return 2 if failed else 0


if __name__ == "__main__":
    if KIVY_OK and len(sys.argv) == 1:
        AndroidMonitorApp().run()
    else:
        sys.exit(cli_main(sys.argv[1:]))
