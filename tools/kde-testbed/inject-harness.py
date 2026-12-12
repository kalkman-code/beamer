"""Drives Beamer's KDE injection path (inject_portal.Remote) against the nested KWin: pointer moves are read back from KWin."""
import logging, os, sys, time
sys.path[:0] = [os.environ["B_SRC"] + "/win_app", os.environ["B_SRC"]]
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s", datefmt="%H:%M:%S")
import inject_portal
r = inject_portal.Remote()
r.on_permission = None
r.start()
print("started", flush=True)
time.sleep(8)
r.submit(lambda rem: rem.move_by(120, 40)); print("move1 sent", flush=True)
time.sleep(6)
r.submit(lambda rem: rem.move_by(-30, 10)); print("move2 sent", flush=True)
time.sleep(6)
r.submit(lambda rem: rem.move_by(0, 0)); print("move3 sent", flush=True)
time.sleep(4)
r.stop(); print("stopped", flush=True)
