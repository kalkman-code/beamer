"""Opt-in diagnostic line attribution for native page selection; never acceptance timings."""
from collections import defaultdict
import json
from pathlib import Path
import sys
import time


def start(destination):
    costs = defaultdict(lambda: [0, 0.0])
    frames = {}
    previous_trace = sys.gettrace()
    selected = {
        "kvm_bridge_app.py": {"_select_page", "windowDidResize_", "_reflow_nested_pairs",
                              "_collapse_page_disclosures"},
        "settings_ledger.py": {"select", "refresh", "set_open", "_refresh_inline"},
    }

    def trace(frame, event, _arg):
        filename = Path(frame.f_code.co_filename).name
        function = frame.f_code.co_name
        if function not in selected.get(filename, ()):
            return None
        now = time.perf_counter()
        identity = id(frame)
        last = frames.pop(identity, None)
        if last is not None:
            key, began = last
            costs[key][0] += 1
            costs[key][1] += (now - began) * 1000
        if event != "return":
            frames[identity] = ((filename, function, frame.f_lineno), now)
        return trace

    sys.settrace(trace)

    def finish():
        sys.settrace(previous_trace)
        Path(destination).write_text(json.dumps([
            {"file": key[0], "function": key[1], "line": key[2], "calls": values[0],
             "total_ms": values[1]}
            for key, values in sorted(costs.items(), key=lambda item: -item[1][1])
        ], indent=2) + "\n")

    return finish
