"""Render release identity from VERSION; require an explicit reproducible build date."""
import argparse
from datetime import date, datetime, timezone
import os
from pathlib import Path
import re
import xml.etree.ElementTree as ET


def render(template: str, version: str, release_date: str) -> str:
    if not re.fullmatch(r"\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?", version):
        raise ValueError("Unsupported VERSION")
    date.fromisoformat(release_date)
    tree = ET.fromstring(template)
    releases = tree.find("releases")
    if releases is None:
        raise ValueError("Missing releases element")
    appstream_version = version.replace("-", "~", 1)
    release = next((old for old in releases if old.get("version") == "@VERSION@"), None)
    if release is None:
        release = next((old for old in releases if old.get("version") == appstream_version), None)
    for old in list(releases):
        if old.get("version") in (appstream_version, "@VERSION@"):
            releases.remove(old)
    if release is None:
        release = ET.Element("release")
        ET.SubElement(ET.SubElement(release, "description"), "p").text = "Beamer " + version + "."
    release.attrib.pop("timestamp", None)
    release.set("version", appstream_version)
    release.set("date", release_date)
    release.set("type", "development" if "-" in version else "stable")
    releases.insert(0, release)
    return ET.tostring(tree, encoding="unicode", xml_declaration=True) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("template", type=Path)
    parser.add_argument("version", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--date")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.check:
        expected = args.version.read_text().strip().replace("-", "~", 1)
        release = ET.fromstring(args.output.read_text()).find("releases/release")
        if release is None or release.get("version") != expected:
            parser.error("Installed AppStream release differs from VERSION")
        return
    stamp = args.date
    if stamp is None:
        epoch = os.environ.get("SOURCE_DATE_EPOCH")
        if epoch is None or not epoch.isdigit():
            parser.error("Provide --date or SOURCE_DATE_EPOCH")
        stamp = datetime.fromtimestamp(int(epoch), timezone.utc).date().isoformat()
    args.output.write_text(render(args.template.read_text(), args.version.read_text().strip(), stamp),
                           encoding="utf-8")


if __name__ == "__main__":
    main()
