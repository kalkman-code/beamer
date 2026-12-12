import sys
from Xlib import display
d = display.Display(sys.argv[1]); q = d.screen().root.query_pointer()
print("root_xy", q.root_x, q.root_y, "child", hex(q.child.id) if q.child else None)
