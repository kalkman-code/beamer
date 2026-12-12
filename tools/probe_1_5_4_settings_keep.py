"""Does the code at this checkout keep extra top-level settings objects and peer fields through its own
loads and saves (docs/spec-1.5.5-profiles.md section 2)? Synthetic file only; no real settings are read.
Run with the Mac venv: python -I tools/probe_1_5_4_settings_keep.py [repo root]"""
import copy, json, sys, tempfile, time, pathlib, base64, os
ROOT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT); sys.path.insert(0, os.path.join(ROOT, "win_app"))
from core import crossing_state, protocol
def mid(): return base64.urlsafe_b64encode(os.urandom(16)).decode().rstrip("=")
me, pc = mid(), mid()
s = {"schema": 6, "machine_id": me, "name": "", "port": 24820, "shortcut": True, "migrated_token_sha256": "",
     "peers": [{"id": pc, "name": "PC", "platform": "windows", "token": "t"*43, "host": "192.0.2.5", "port": 24820,
                "hw": "", "send": True, "allow_drive": True, "side": "right", "side_set_at": 1, "side_by": me,
                "paired_with": [], "paired_at": 1, "linked": True, "from_1_4": False,
                "ways": {"edge": True, "thirds": ["start","middle","end"], "edges": ["left"], "corner": True,
                         "corner_at": "top_left", "corners": ["top_left"], "notch": False, "future_in_ways": 1},
                "crossing_future_peer_field": {"x": 1}}],
     "zones": [], "layout": {}, "layout_set_at": 0, "layout_by": "",
     "crossing_profiles": {"probe": True}, "crossing_own": {"ways": {pc: {"edge": False}}}}
out = crossing_state.migrate(copy.deepcopy(s), "mac", capable=(pc,))["settings"]
out = crossing_state.edit_ways(out, pc, platform="mac", edge=False, live=lambda p: True, gone=lambda p: False, now=time.time(), capable=(pc,))["settings"]
print("core top-level kept:", "crossing_profiles" in out and "crossing_own" in out)
print("core peer field kept:", "crossing_future_peer_field" in out["peers"][0])
print("unknown key inside ways kept:", "future_in_ways" in out["peers"][0]["ways"])
try:
    import app_config
    d = pathlib.Path(tempfile.mkdtemp()); p = d / "settings.json"
    p.write_text(json.dumps(out)); loaded = app_config.load_settings(p); app_config.write_settings(p, loaded)
    back = json.loads(p.read_text())
    print("win load/write top-level kept:", "crossing_profiles" in back and "crossing_own" in back,
          "peer field kept:", "crossing_future_peer_field" in back["peers"][0])
except Exception as e:
    print("win app_config probe failed:", type(e).__name__, e)
try:
    sys.path.insert(0, os.path.join(ROOT, "mac_app"))
    import settings_store
    d = pathlib.Path(tempfile.mkdtemp()); p = d / "settings.json"; p.write_text(json.dumps(out))
    st = settings_store.SettingsStore(p)
    got = st.load_settings(); got["peers"][0]["send"] = False; st.save_settings(got)
    back = json.loads(p.read_text())
    print("mac load/save top-level kept:", "crossing_profiles" in back and "crossing_own" in back,
          "peer field kept:", "crossing_future_peer_field" in back["peers"][0])
except Exception as e:
    import traceback; traceback.print_exc()
