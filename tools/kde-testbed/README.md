# kde-testbed

A nested Plasma session on a Fedora development laptop, reachable through the `beamer-fedora` SSH alias. It runs beside GNOME without touching the host session and provides tools to drive Beamer's KDE path. Results are recorded in the private test notes.

Everything runs on the laptop. Set `BEAMER_KDE_TESTBED_ROOT` to the folder containing these scripts. Put `venv/` (Python 3.14 with `pynacl jeepney cffi PySide6 pytest pywayland python-xlib`) and `src/` (a worktree of the commit under test) beside them.

- `nested-plasma.sh` starts a private session bus with `kwin_wayland --virtual` (socket `kde-test`, `OUTPUTS=2` for two outputs), plasmashell and the KDE portal. It writes the bus address to `bus-address`. `stop-nested.sh` stops only that. `restart.sh` does both.
- `KWIN_WAYLAND_NO_PERMISSION_CHECKS=1` on that KWin is what lets `kinput.py` use `org_kde_kwin_fake_input` with no authorisation. `kinput.py` needs `pyproto/`: `python -m pywayland.scanner -i fake-input.xml -o pyproto`.
- `kinput.py move|rel|click|key|type` is the only way to press a portal dialog or push the pointer into a barrier. Each call is its own client, and KWin releases a client's held keys when it disconnects, so `key N down` then `up` in two calls is a tap.
- `winlist.sh` / `curpos.sh` read window geometry and the pointer from KWin through a one-shot KWin script (output reaches `logs/kwin.log` because `QT_FORCE_STDERR_LOGGING=1` and `QT_LOGGING_RULES` are set). Unmanaged X11 windows are not in that list; `xtree.py :2` lists them.
- `harness.py` runs the real `capture_portal.Hooks` with the models named on its command line (`right`, `right:start,middle`) and prints what the portal delivers; touching `src/../away` makes it behave as input being away, `release-now` ends it. `inject-harness.py` does the same for `inject_portal.Remote`. `run-beamer.sh` runs the whole app with its own config and state.
- `overlay-test.sh :2 <seconds>` runs the XWayland effect helper. ⚠ The nested Xwayland is `:2` here but the number is not fixed: `:0` is GNOME's and `:1` is an older socket of the real session, and a helper pointed at the wrong one draws on the real desktop.
- Dialogs: Return allows. Tab, Space, Return ticks the dialog's remember box first, and only then does InputCapture return a restore token.
- Never `pkill -f <name>` over ssh when the name is also in your own command line; it kills the ssh shell.
