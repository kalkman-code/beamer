import sys
from Xlib import display, X
from Xlib.ext import shape
d = display.Display(sys.argv[1]); r = d.screen().root
def walk(w, depth=0):
    for c in w.query_tree().children:
        try:
            a = c.get_attributes(); g = c.get_geometry(); n = c.get_wm_name()
            if a.map_state == X.IsViewable:
                inp = None
                try:
                    rects = c.shape_get_rectangles(shape.SK.Input).rectangles
                    inp = "input-shape:" + str([(r.x, r.y, r.width, r.height) for r in rects])
                except Exception as e: inp = "noshape"
                print("  " * depth, hex(c.id), n, g.x, g.y, g.width, g.height, "override=%s" % a.override_redirect, inp)
        except Exception as e: pass
walk(r)
