import argparse
from collections import namedtuple
import functools
import json
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tempfile

TABLE = Path(__file__).with_name("macos_names.tsv")
TABLE_FLOOR = (13, 0)
SF_SYMBOLS = Path("/System/Library/CoreServices/CoreGlyphs.bundle/Contents/Resources/name_availability.plist")
HEADERS = (
    "AppKit/AppKit.h", "Foundation/Foundation.h", "Quartz/Quartz.h", "QuartzCore/QuartzCore.h",
    "CoreGraphics/CoreGraphics.h", "CoreText/CoreText.h", "CoreFoundation/CoreFoundation.h",
    "ApplicationServices/ApplicationServices.h", "ScreenCaptureKit/ScreenCaptureKit.h",
    "UserNotifications/UserNotifications.h", "ServiceManagement/ServiceManagement.h",
    "CoreServices/CoreServices.h", "Carbon/Carbon.h", "AudioToolbox/AudioToolbox.h",
    "CoreAudio/CoreAudio.h", "CoreAudio/AudioHardwareTapping.h", "CoreAudio/CATapDescription.h",
    "AVFoundation/AVFoundation.h", "VideoToolbox/VideoToolbox.h", "CoreMedia/CoreMedia.h",
    "CoreVideo/CoreVideo.h", "Metal/Metal.h", "MetalKit/MetalKit.h", "Security/Security.h",
    "ColorSync/ColorSync.h", "SystemConfiguration/SystemConfiguration.h", "CoreWLAN/CoreWLAN.h",
    "Network/Network.h", "UniformTypeIdentifiers/UniformTypeIdentifiers.h", "CoreImage/CoreImage.h",
    "IOKit/IOKitLib.h", "IOKit/hid/IOHIDLib.h", "IOKit/hidsystem/IOHIDLib.h",
    "IOKit/hidsystem/event_status_driver.h", "IOKit/pwr_mgt/IOPMLib.h", "IOKit/ps/IOPowerSources.h",
    "IOKit/graphics/IOGraphicsLib.h", "objc/runtime.h", "objc/message.h", "libproc.h", "spawn.h",
    "sys/sysctl.h", "sys/clonefile.h", "sys/xattr.h", "copyfile.h", "mach/mach.h", "mach/mach_time.h",
    "pthread.h", "pthread/qos.h", "dlfcn.h", "unistd.h", "fcntl.h", "stdio.h", "stdlib.h", "notify.h",
)
NODE = re.compile(r"^([ |`-]*)(\w+)(?: 0x[0-9a-f]+)?(.*)$")
AVAILABILITY = re.compile(r"> (?:Inherited )?(?:Implicit )?macos (\d+)(?:\.(\d+))?(?:\.\d+)? \S+ \S+(?P<gone> Unavailable)?")
QUOTED = re.compile(r" '.*$")

Names = namedtuple("Names", "symbols selectors supers glyphs source complete")


def version_text(version):
    return ".".join(str(part) for part in version)


def parse_version(text):
    parts = [int(part) for part in text.split(".")[:2]]
    return tuple(parts + [0] * (2 - len(parts)))


def _declared_name(kind, tail):
    words = QUOTED.sub("", tail)
    if kind == "ObjCMethodDecl":
        found = re.search(r" ([-+]) ([\w:]+)(?: |$)", words)
        return found and found.group(2)
    flags = {"used", "referenced", "implicit", "invalid", "constexpr", "struct", "union", "enum", "class",
             "definition", "extern", "static", "inline", "nodebug", "cinit", "imported", "in"}
    for word in reversed(re.sub(r"<.*>", " ", words).split()):
        if re.fullmatch(r"[A-Za-z_]\w*", word) and word not in flags:
            return word
    return None


class _Reader:
    KINDS = {"ObjCInterfaceDecl": "class", "ObjCProtocolDecl": "protocol", "ObjCCategoryDecl": "category",
             "FunctionDecl": "function", "VarDecl": "constant", "EnumDecl": "enum",
             "EnumConstantDecl": "value", "ObjCMethodDecl": "selector", "ObjCPropertyDecl": "property"}

    def __init__(self):
        self.symbols, self.selectors, self.supers = {}, {}, {}
        self.stack = []

    def close(self, depth):
        while self.stack and self.stack[-1]["depth"] >= depth:
            node = self.stack.pop()
            parent = self.stack[-1] if self.stack else None
            version = node["version"] or (0, 0)
            if parent is not None and parent["version"]:
                version = max(version, parent["version"])
            kind, name = node["kind"], node["name"]
            if not name or node["gone"]:
                continue
            if kind == "selector":
                if parent is not None:
                    parent["methods"].append((name, node["version"]))
                continue
            if kind == "property":
                if parent is not None and node["version"]:
                    setter = "set" + name[:1].upper() + name[1:] + ":"
                    parent["properties"].update({name: node["version"], setter: node["version"]})
                continue
            if kind in ("class", "protocol", "category"):
                owner = node["owner"] or name
                for selector, own in node["methods"]:
                    own = own or node["properties"].get(selector) or (0, 0)
                    own = max(own, node["version"] or (0, 0))
                    owners = self.selectors.setdefault(selector, {})
                    owners[owner] = min(owners.get(owner, own), own)
                if kind == "category":
                    continue
                if kind == "class" and node["super"]:
                    self.supers[name] = node["super"]
                if not node["defined"]:
                    continue
            if kind == "enum":
                continue
            previous = self.symbols.get(name)
            if previous is None or version > previous[1]:
                self.symbols[name] = (kind, version)

    def line(self, text):
        found = NODE.match(text)
        if not found:
            return
        prefix, tag, tail = found.groups()
        depth = len(prefix)
        if tag == "AvailabilityAttr":
            version = AVAILABILITY.search(tail)
            self.close(depth)
            if version and self.stack:
                if version.group("gone"):
                    self.stack[-1]["gone"] = True
                else:
                    self.stack[-1]["version"] = (int(version.group(1)), int(version.group(2) or 0))
            return
        self.close(depth)
        if tag in ("super", "ObjCInterface") and self.stack:
            quoted = re.search(r"'([^']+)'", tail)
            node = self.stack[-1]
            if tag == "super" and quoted:
                node["super"] = quoted.group(1)
                node["defined"] = True
            elif tag == "ObjCInterface" and quoted and node["kind"] == "category" and not node["owner"]:
                node["owner"] = quoted.group(1)
            return
        kind = self.KINDS.get(tag)
        if kind is None:
            return
        name = _declared_name(tag, tail)
        self.stack.append({"depth": depth, "kind": kind, "name": name, "version": None, "gone": False,
                           "methods": [], "properties": {}, "owner": None, "super": None,
                           "defined": kind != "class" or name == "NSObject" or name == "NSProxy"})


def sdk_path():
    return subprocess.run(["xcrun", "--sdk", "macosx", "--show-sdk-path"], check=True, capture_output=True,
                          text=True).stdout.strip()


def sdk_name(sdk):
    settings = json.loads((Path(sdk) / "SDKSettings.json").read_text(encoding="utf-8"))
    return f"macOS {settings['Version']} SDK"


def sf_symbols(path=SF_SYMBOLS):
    if not path.is_file():
        return {}
    data = plistlib.loads(path.read_bytes())
    releases = {year: parse_version(systems["macOS"]) for year, systems in data["year_to_release"].items()
                if "macOS" in systems}
    return {name: releases.get(year, (99, 0)) for name, year in data["symbols"].items()}


@functools.cache
def from_sdk(sdk=None):
    sdk = sdk or sdk_path()
    headers = [name for name in HEADERS if (Path(sdk) / "usr/include" / name).is_file()
               or (Path(sdk) / "System/Library/Frameworks" / f"{name.split('/')[0]}.framework"
                   / "Headers" / "/".join(name.split("/")[1:])).is_file()]
    reader = _Reader()
    with tempfile.TemporaryDirectory(prefix="beamer-sdk-names-") as folder:
        source = Path(folder) / "names.m"
        source.write_text("".join(f"#import <{name}>\n" for name in headers), encoding="utf-8")
        process = subprocess.Popen(
            ["xcrun", "clang", "-x", "objective-c", "-fobjc-arc", "-fblocks", "-w", "-target", "arm64-apple-macos13.0",
             "-isysroot", str(sdk), "-fsyntax-only", "-fno-color-diagnostics", "-Xclang", "-ast-dump", str(source)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, errors="replace")
        for text in process.stdout:
            reader.line(text.rstrip("\n"))
        reader.close(0)
        errors = process.stderr.read()
        if process.wait():
            raise RuntimeError(f"clang could not read the SDK headers: {errors[:2000]}")
    if len(reader.symbols) < 10000 or len(reader.selectors) < 10000:
        raise RuntimeError("The SDK headers gave too few names to check against")
    return Names(reader.symbols, reader.selectors, reader.supers, sf_symbols(), sdk_name(sdk), True)


def write_table(names, path=TABLE):
    rows = [f"sdk\t{names.source}\t\t"]
    for name, (kind, version) in names.symbols.items():
        if version > TABLE_FLOOR and kind != "value":
            rows.append(f"{kind}\t{name}\t\t{version_text(version)}")
    for selector, owners in names.selectors.items():
        if max(owners.values()) <= TABLE_FLOOR:
            continue
        for owner, version in owners.items():
            rows.append(f"selector\t{selector}\t{owner}\t{version_text(version)}")
            if version > TABLE_FLOOR:
                while owner in names.supers:
                    rows.append(f"super\t{owner}\t{names.supers[owner]}\t0.0")
                    owner = names.supers[owner]
    for name, version in names.glyphs.items():
        if version > TABLE_FLOOR:
            rows.append(f"glyph\t{name}\t\t{version_text(version)}")
    path.write_text("\n".join([rows[0], *sorted(set(rows[1:]))]) + "\n", encoding="utf-8", newline="\n")


@functools.cache
def from_table(path=TABLE):
    symbols, selectors, supers, glyphs, source = {}, {}, {}, {}, ""
    for row in path.read_text(encoding="utf-8").splitlines():
        kind, name, owner, version = row.split("\t")
        if kind == "sdk":
            source = name
        elif kind == "selector":
            selectors.setdefault(name, {})[owner] = parse_version(version)
        elif kind == "super":
            supers[name] = owner
        elif kind == "glyph":
            glyphs[name] = parse_version(version)
        else:
            symbols[name] = (kind, parse_version(version))
    return Names(symbols, selectors, supers, glyphs, source, False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="refresh tools/macos_names.tsv from this Mac's SDK")
    args = parser.parse_args()
    names = from_sdk()
    if args.write:
        write_table(names)
    print(f"{names.source}: {len(names.symbols)} symbols, {len(names.selectors)} selectors, "
          f"{len(names.glyphs)} system images")
    return 0


if __name__ == "__main__":
    sys.exit(main())
