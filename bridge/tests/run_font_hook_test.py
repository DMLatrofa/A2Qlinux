"""Run font_hook_test.exe with our version.dll in a throwaway prefix (docs/ARCHITECTURE.md §9).

    WINEPREFIX=<throwaway> python3 bridge/tests/run_font_hook_test.py [wine]

Copies the test program and a2qlinux/bin/version.dll into an empty folder and
runs the program under xvfb-run as Questlog's main process, as a page process
(--type=renderer), as another child process and without A2Qlinux's
environment. PASS when dwrite.dll refuses IDWriteFontFace5 in the first two
and only there, and everything else it is asked works in all four. With
--no-dll it runs without our version.dll, to see it FAIL.
"""

from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
RUNS = (("main process", [], True, "no"), ("page process", ["--type=renderer"], True, "no"),
        ("other child process", ["--type=gpu-process"], True, "yes"), ("without A2Qlinux", [], False, "yes"))


def main(argv):
    with_dll = "--no-dll" not in argv
    args = [a for a in argv if not a.startswith("--")]
    wine = args[0] if args else "wine"
    if not os.environ.get("WINEPREFIX"):
        sys.exit("Set WINEPREFIX to a throwaway prefix.")
    failed = []
    with tempfile.TemporaryDirectory() as folder:
        shutil.copy(ROOT / "bridge" / "tests" / "font_hook_test.exe", folder)
        if with_dll:
            shutil.copy(ROOT / "a2qlinux" / "bin" / "version.dll", folder)
        for name, extra, bridge, face5 in RUNS:
            env = dict(os.environ, WINEDLLOVERRIDES="version=n,b" if with_dll else "", WINEDEBUG="-all")
            env.pop("QUESTLOG_PROTON_BRIDGE", None)
            if bridge:
                env["QUESTLOG_PROTON_BRIDGE"] = "127.0.0.1:9:unused"   # only has to be set for this
            done = subprocess.run(["xvfb-run", "-a", wine, "font_hook_test.exe", *extra], cwd=folder, env=env,
                                  capture_output=True, text=True, timeout=60)
            print(f"--- {name}\n{done.stdout}{done.stderr}", end="")
            if (f"face5 {face5}, face3 yes, own use yes" not in done.stdout
                    or "version.dll answers: yes" not in done.stdout):
                failed.append(name)
    print(f"FAIL ({', '.join(failed)})" if failed else "PASS")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
