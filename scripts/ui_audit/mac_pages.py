"""Render every Mac page at default and minimum size for visual review.

Usage: python scripts/ui_audit/mac_pages.py OUTPUT [--count N] [--pages a,b]
       [--appearance dark] [--zoom 2.5] [--peer-name NAME]
"""
from __future__ import annotations

import argparse
from pathlib import Path
from unittest import mock

import mac_render as audit

app, theme = audit.app, audit.theme


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--count", type=int, default=2)
    parser.add_argument("--pages", default="")
    parser.add_argument("--appearance", default="dark")
    parser.add_argument("--disconnected", action="store_true")
    parser.add_argument("--zoom", type=float, default=1.0)
    parser.add_argument("--peer-name", default="")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    with mock.patch.object(app, "accessibility_granted", return_value=True), \
            mock.patch.object(app, "input_monitoring_granted", return_value=True):
        entries = audit.peers(args.count)
        if args.peer_name and entries:
            entries[0]["name"] = args.peer_name
        control = audit.fixture(entries, not args.disconnected, args.appearance)
        default = tuple(control.window.contentRectForFrameRect_(control.window.frame()).size)
        sizes = {"default": default, "min": tuple(theme.MIN_WINDOW)}
        if args.zoom != 1.0:
            control.settings_store.on_change = None
            control._set_zoom(args.zoom)
            sizes = {"default": tuple(control.window.contentRectForFrameRect_(control.window.frame()).size)}
        for label, size in sizes.items():
            control.window.setContentSize_(size)
            control.windowDidResize_(None)
            audit.settle(control)
            for page in control.pages:
                if args.pages and page not in args.pages.split(","):
                    continue
                control._select_page(page)
                audit.settle(control)
                audit.render(control.window.contentView(), args.output / f"{page}-{label}.png", 1)
                audit.render(control.pages[page].documentView(), args.output / f"{page}-{label}-full.png", 1)
                flags = audit.measure(control.pages[page].documentView())["flags"]
                for flag in flags:
                    print(page, label, flag["kind"], flag.get("text", "")[:60], flag["frame"])
        print("sizes", sizes)


if __name__ == "__main__":
    main()
