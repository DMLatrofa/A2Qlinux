"""Run frame_hook_test.exe with our version.dll in a throwaway prefix (docs/ARCHITECTURE.md §9).

    WINEPREFIX=<throwaway> python3 bridge/tests/run_frame_hook_test.py [wine]

Copies the test program and a2qlinux/bin/version.dll into an empty folder and
runs the program under xvfb-run as Questlog's main process and without
A2Qlinux's environment. The prefix is set not to leave its windows to a
window manager (Managed=N), so that Wine draws the title bars itself. PASS when the edge of the window like Questlog's is
dark in the first, whatever happens to the window, every other window's stays
light, and nothing is dark in the second. With --no-dll it runs without our
version.dll, to see it FAIL.
"""

from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]


def expected(edge):
    return [f"main {edge}, overlay light, titled light, other light", f"resized {edge}", f"retitled {edge}",
            f"new icon {edge}", f"activated {edge}", f"deactivated {edge}"]


def main(argv):
    with_dll = "--no-dll" not in argv
    args = [a for a in argv if not a.startswith("--")]
    wine = args[0] if args else "wine"
    if not os.environ.get("WINEPREFIX"):
        sys.exit("Set WINEPREFIX to a throwaway prefix.")
    subprocess.run([wine, "reg", "add", r"HKCU\Software\Wine\X11 Driver", "/v", "Managed", "/d", "N", "/f"],
                   env=dict(os.environ, WINEDEBUG="-all"), check=True, capture_output=True, timeout=60)
    failed = []
    with tempfile.TemporaryDirectory() as folder:
        shutil.copy(ROOT / "bridge" / "tests" / "frame_hook_test.exe", folder)
        if with_dll:
            shutil.copy(ROOT / "a2qlinux" / "bin" / "version.dll", folder)
        for name, bridge, edge in (("main process", True, "dark"), ("without A2Qlinux", False, "light")):
            env = dict(os.environ, WINEDLLOVERRIDES="version=n,b" if with_dll else "", WINEDEBUG="-all")
            env.pop("QUESTLOG_PROTON_BRIDGE", None)
            if bridge:
                env["QUESTLOG_PROTON_BRIDGE"] = "127.0.0.1:9:unused"   # only has to be set for this
            done = subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1024x768x24", wine, "frame_hook_test.exe"],
                                  cwd=folder, env=env, capture_output=True, text=True, timeout=60)
            print(f"--- {name}\n{done.stdout}{done.stderr}", end="")
            if done.stdout.splitlines() != expected(edge):
                failed.append(name)
    print(f"FAIL ({', '.join(failed)})" if failed else "PASS")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
