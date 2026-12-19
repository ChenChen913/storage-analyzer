"""Optional device and volume metadata for the source computer.

Only explicitly selected fields enter reports. Do not attach this host's
identity when importing an inventory from an unknown computer.
"""
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time


PLACEHOLDERS = {
    "", "unknown", "none", "null", "default string", "system product name",
    "system manufacturer", "system version", "system family", "not applicable",
    "not specified", "not available", "n/a", "to be filled by o.e.m",
    "to be filled by oem", "oem", "invalid", "all series",
}


def clean(field):
    text = " ".join(str(field or "").replace("\x00", " ").split())[:120]
    return "" if text.lower().rstrip(".") in PLACEHOLDERS else text


def read_field(filename):
    try:
        return clean(Path(filename).read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return ""


def run(*cmd):
    try:
        result = subprocess.run(cmd, capture_output=True, check=True, timeout=12,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return result.stdout.decode("utf-8-sig", errors="replace").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def query(*cmd):
    try:
        fields = json.loads(run(*cmd))
        return fields if isinstance(fields, dict) else {}
    except ValueError:
        return {}


def pc_fields(vendor, model, version, family=""):
    vendor, model, version, family = map(clean, (vendor, model, version, family))
    # Many Lenovo machines advertise a machine type, e.g. "21HM", as Model.
    if "lenovo" in vendor.lower():
        friendly = next((f for f in (version, family)
                         if re.search(r"[a-z]{3,}", f, re.I) and f != model), "")
        if friendly:
            return vendor, friendly, model
    return vendor, model or family, ""


def system_release():
    try:
        return platform.freedesktop_os_release()
    except (AttributeError, OSError):
        # Python 3.9 does not provide freedesktop_os_release.
        for path in (Path("/etc/os-release"), Path("/usr/lib/os-release")):
            try:
                fields = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            return {k: v.strip("\"'") for k, _, v in (line.partition("=") for line in fields)
                    if k in {"ID", "VERSION_ID", "PRETTY_NAME", "NAME"}}
        return {}


def windows_info():
    # PowerShell 2 on older hosts lacks both CIM cmdlets and ConvertTo-Json.
    command = r"""
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
if (Get-Command Get-CimInstance -ErrorAction SilentlyContinue) {
    $c = Get-CimInstance Win32_ComputerSystem -Property Manufacturer,Model,SystemFamily
    $p = Get-CimInstance Win32_ComputerSystemProduct -Property Version
    $o = Get-CimInstance Win32_OperatingSystem -Property Caption,Version,ProductType,BuildNumber
    $disks = Get-CimInstance Win32_LogicalDisk -Filter 'DriveType=3 OR DriveType=2' -Property DeviceID,FileSystem,Size,FreeSpace,DriveType
} else {
    $c = Get-WmiObject Win32_ComputerSystem -Property Manufacturer,Model
    $p = Get-WmiObject Win32_ComputerSystemProduct -Property Version
    $o = Get-WmiObject Win32_OperatingSystem -Property Caption,Version,ProductType,BuildNumber
    $disks = Get-WmiObject Win32_LogicalDisk -Filter 'DriveType=3 OR DriveType=2'
}
$reg = Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion'
$fields = @{vendor=$c.Manufacturer;model=$c.Model;family=$c.SystemFamily;version=$p.Version
os=$o.Caption;release=$o.Version;product=$o.ProductType;build=$o.BuildNumber;patch=$reg.UBR
feature=$reg.DisplayVersion;edition=$reg.EditionID}
foreach ($key in $fields.Keys) { Write-Output ($key + '=' + $fields[$key]) }
foreach ($d in $disks) {
    if ($d.Size -gt 0) { Write-Output ('disk=' + ($d.DeviceID,$d.FileSystem,$d.Size,$d.FreeSpace,$d.DriveType -join '|')) }
}
"""
    fields, volumes = {}, []
    for line in run("powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command).splitlines():
        key, sep, value = line.partition("=")
        if not sep:
            continue
        if key != "disk":
            fields[key] = clean(value)
            continue
        parts = value.split("|")
        if len(parts) != 5 or not parts[2].isdigit() or not parts[3].isdigit():
            continue
        drive, fs, total, free, kind = parts
        volumes.append(dict(name=drive, mount=drive, filesystem=fs, total_bytes=int(total),
                            free_bytes=int(free), used_bytes=int(total)-int(free),
                            kind="移动磁盘" if kind == "2" else "本地磁盘"))
    return fields, sorted(volumes, key=lambda d: d["name"])


def local_mounts(os_key):
    """Read mount metadata and volume counters only. Skip remote and virtual mounts."""
    mounts = {}
    if os_key == "Darwin":
        for line in run("/sbin/mount").splitlines():
            match = re.match(r"^/dev/(\S+) on (.+) \(([^,)]+)", line)
            if match:
                dev, root, fs = match.groups()
                if root == "/" or root.startswith("/Volumes/"):
                    mounts[root] = (fs.upper(), dev)
    elif os_key == "Linux":
        try:
            lines = Path("/proc/self/mountinfo").read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        seen = set()
        for line in lines:
            fields, _, tail = line.partition(" - ")
            fields, tail = fields.split(), tail.split()
            if len(fields) < 5 or len(tail) < 2:
                continue
            root = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), fields[4])
            fs, dev = tail[:2]
            if root != "/" and (not dev.startswith("/dev/") or dev.startswith("/dev/loop")
                                or fs in {"squashfs", "tmpfs", "autofs", "devtmpfs"}
                                or root.startswith(("/sys/", "/proc/", "/dev/", "/run/user/"))
                                or fields[2] in seen):
                continue
            seen.add(fields[2])
            mounts[root] = (fs, dev)
    mounts.setdefault("/", ("", ""))
    result = []
    for root, (fs, dev) in sorted(mounts.items()):
        name = root
        if os_key == "Darwin":
            import plistlib
            try:
                details = plistlib.loads(run("/usr/sbin/diskutil", "info", "-plist", root).encode())
            except (ValueError, plistlib.InvalidFileException):
                details = {}
            name = clean(details.get("VolumeName")) or root
            fs = clean(details.get("FilesystemType")).upper() or fs
            dev = clean(details.get("APFSContainerReference")) or dev
        entry = dict(name=name, mount=root, filesystem=fs, kind="系统卷" if root == "/" else "挂载卷")
        if fs.lower() in {"apfs", "btrfs"} and dev:
            entry["storage_group"] = dev
        try:
            total, used, free = shutil.disk_usage(root)
            entry.update(total_bytes=total, used_bytes=used, free_bytes=free)
        except OSError:
            pass
        result.append(entry)
    return result


def detect_device():
    os_key = platform.system()
    vendor = model = code = source = ""
    os_label = os_key
    meta = {"arch": platform.machine()}
    volumes = []
    if os_key == "Windows":
        obj, volumes = windows_info()
        vendor, model, code = pc_fields(obj.get("vendor"), obj.get("model"),
                                        obj.get("version"), obj.get("family"))
        os_label = re.sub(r"^Microsoft ", "", clean(obj.get("os"))) or "Windows"
        source = "Windows 系统信息"
        release = obj.get("release") or platform.version()
        build = obj.get("build") or release
        meta.update(version=release, build=build + ("." + obj["patch"] if obj.get("patch") else ""),
                    product_type=obj.get("product", ""), feature=obj.get("feature", ""),
                    edition=obj.get("edition", ""))
    elif os_key == "Darwin":
        hardware = query("/usr/sbin/system_profiler", "SPHardwareDataType", "-json")
        entries = hardware.get("SPHardwareDataType")
        obj = entries[0] if isinstance(entries, list) and entries and isinstance(entries[0], dict) else {}
        code = clean(obj.get("machine_model")) or clean(run("/usr/sbin/sysctl", "-n", "hw.model"))
        vendor = "Apple"
        model = clean(obj.get("machine_name"))
        release = run("/usr/bin/sw_vers", "-productVersion") or platform.mac_ver()[0]
        os_label = "macOS " + release
        meta.update(chip=clean(obj.get("chip_type") or obj.get("cpu_type")), version=release,
                    build=run("/usr/bin/sw_vers", "-buildVersion"))
        source = "macOS 系统信息"
        volumes = local_mounts(os_key)
    elif os_key == "Linux":
        root = Path("/sys/class/dmi/id")
        vendor, model, code = pc_fields(*(read_field(root / name) for name in
                                        ("sys_vendor", "product_name", "product_version", "product_family")))
        source = "Linux DMI"
        if not model:
            model = read_field("/sys/firmware/devicetree/base/model") or read_field("/proc/device-tree/model")
            source = "Linux 设备树"
        info = system_release()
        os_label = clean(info.get("PRETTY_NAME")) or clean(info.get("NAME")) or "Linux"
        meta.update(distro=clean(info.get("ID")), version=clean(info.get("VERSION_ID")), kernel=platform.release())
        volumes = local_mounts(os_key)
    return dict(vendor=vendor, model=model, code=code if code != model else "",
                platform=os_key, os=os_label, source=source if model or code else "未提供型号",
                volumes=volumes, **meta)


def enrich(system):
    """Keep legacy capacity strings and add device metadata when available."""
    try:
        device = detect_device()
    except (OSError, ValueError, subprocess.SubprocessError):
        return system
    volumes = device.pop("volumes", [])
    system["device"] = device
    # Keep legacy names and sizes for the classic template. The V4 renderer
    # reconciles additional metadata by mount point, including the macOS root.
    if volumes:
        for v in volumes:
            v.setdefault("captured_us", time.time_ns() // 1000)
        system["volumes"] = volumes
    return system


def native_volumes(drives):
    """Only for a fresh local scan. Native identifiers stay outside report data."""
    import scope
    out = {}
    for drive in drives:
        mount = scope.volume_key(drive)
        uid = None
        if sys.platform == "win32":
            import ctypes
            buf = ctypes.create_unicode_buffer(256)
            if ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(mount + "\\", buf, len(buf)):
                uid = buf.value
        elif sys.platform == "darwin":
            import plistlib
            try:
                blob = subprocess.check_output(["/usr/sbin/diskutil", "info", "-plist", mount],
                                               timeout=3, stderr=subprocess.DEVNULL)
                uid = plistlib.loads(blob).get("VolumeUUID")
            except (OSError, subprocess.SubprocessError, ValueError):
                pass
        if not uid:
            return {}
        out[mount] = uid
    return out


def planning_metadata(volumes, captured_us):
    """Report-local aliases only. Unknown storage pools cannot qualify as independent."""
    import scope
    refs = {}
    partitions = set()
    if sys.platform == "win32":
        # A drive letter alone cannot distinguish virtual disks and independent partitions.
        output = run("powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                     "Get-Partition | Where-Object { $_.DriveLetter -and !$_.IsOffline } | "
                     "ForEach-Object { $disk = Get-Disk -Number $_.DiskNumber; "
                     "if ($disk.BusType -in @('NVMe','SATA','ATA','SAS') -and !$disk.IsOffline) "
                     "{ Write-Output ($_.DriveLetter.ToString() + ':') } }")
        partitions = {line.strip().upper() for line in output.splitlines() if re.fullmatch("[a-zA-Z]:", line.strip())}
    for v in volumes:
        if not v.get("mount"):
            continue
        mount = scope.volume_key(v["mount"])
        raw = native_volumes([mount]).get(mount)
        v.setdefault("captured_us", captured_us)
        v.update(online=v.get("free_bytes") is not None,
                 connection_kind="unknown", pool_ref=None, writable_evidence=None)
        if raw:
            v["volume_ref"] = refs.setdefault(raw, "vol%d" % (len(refs) + 1))
        if sys.platform == "win32":
            import ctypes
            v["connection_kind"] = {"移动磁盘": "removable", "本地磁盘": "fixed"}.get(v.get("kind"), "unknown")
            flags = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetVolumeInformationW(mount + "\\", None, 0, None, None,
                                                           ctypes.byref(flags), None, 0):
                if flags.value & 0x80000:
                    v["writable_evidence"] = False
            if raw and mount in partitions:
                v["pool_ref"] = "partition-" + refs[raw]
                v["pool_relation"] = "independent_partition"
        elif sys.platform == "darwin":
            import plistlib
            try:
                blob = subprocess.check_output(["/usr/sbin/diskutil", "info", "-plist", mount],
                                               timeout=3, stderr=subprocess.DEVNULL)
                meta = plistlib.loads(blob)
                pool = meta.get("APFSContainerReference")
                if pool:
                    v["pool_ref"] = refs.setdefault(pool, "pool%d" % (len(refs)+1))
                v["writable_evidence"] = meta.get("WritableVolume")
                if meta.get("Internal"):
                    v["connection_kind"] = "fixed"
            except (OSError, subprocess.SubprocessError, ValueError):
                continue
