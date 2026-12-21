"""
ToG_Tracker Release v5 End-to-End CI Regression Gate (v1 .. v5)
Runs all 5 core verification suites and exits non-zero on any mismatch or overflow:
  1. test_cli_cfg_alignment.py     (v1+v5: 46-key 1:1 CLI<->.cfg alignment & guards)
  2. handoff_2602/test_subpel_2602 (v2: C99 /W4 /WX compile + 2,500 golden vector bit-exact parity)
  3. c_core/test/verify_bittrue.py (v1..v5: Python vs C99 full-pipeline bit-exact parity, Ovf=0)
  4. c_core/test/verify_standalone_dll.py (v5: Zero-OpenCV 37-export ABI, AE, LoD, Run0..3+1ptWake)
  5. c_core/test/test_landing_skating.py  (v5: High-speed Skating acquisition A/B across 4 modes)
"""

import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.abspath(__file__))


def run_step(label, cmd, cwd=None):
    t0 = time.perf_counter()
    print(f"\n{'=' * 78}\n  [SUITE] {label}\n{'=' * 78}")
    proc = subprocess.run(cmd, cwd=cwd or ROOT, capture_output=True, text=True)
    dt = time.perf_counter() - t0
    if proc.stdout:
        for line in proc.stdout.strip().splitlines()[-12:]:
            print(" ", line)
    if proc.stderr:
        for line in proc.stderr.strip().splitlines()[-8:]:
            print("  [STDERR]", line)
    ok = (proc.returncode == 0)
    print(f"  -> {'PASS' if ok else 'FAIL'} (rc={proc.returncode}, {dt:.2f}s)")
    return ok, dt, proc.returncode


def run_subpel_2602_suite():
    t0 = time.perf_counter()
    print(f"\n{'=' * 78}\n  [SUITE] v2 C99 2602 Subpixel Golden Vectors (/W4 /WX)\n{'=' * 78}")
    hdir = os.path.join(ROOT, "handoff_2602").replace("\\", "/")
    with tempfile.TemporaryDirectory() as td:
        src_dir = os.path.join(td, "src")
        bld_dir = os.path.join(td, "bld")
        os.makedirs(src_dir, exist_ok=True)
        cmake_txt = f"""cmake_minimum_required(VERSION 3.16)
project(test_subpel_2602_gate C)
set(CMAKE_C_STANDARD 99)
add_executable(test_subpel_2602
    "{hdir}/test_subpel_2602.c"
    "{hdir}/subpel_2602_ref.c"
)
target_include_directories(test_subpel_2602 PRIVATE "{hdir}")
if(MSVC)
    target_compile_options(test_subpel_2602 PRIVATE /W4 /WX)
endif()
"""
        with open(os.path.join(src_dir, "CMakeLists.txt"), "w", encoding="utf-8") as f:
            f.write(cmake_txt)

        cfg = subprocess.run(
            ["cmake", "-S", src_dir, "-B", bld_dir, "-G", "Visual Studio 17 2022", "-A", "x64"],
            capture_output=True, text=True,
        )
        if cfg.returncode != 0:
            print(cfg.stdout, cfg.stderr)
            return False, time.perf_counter() - t0, cfg.returncode

        bld = subprocess.run(
            ["cmake", "--build", bld_dir, "--config", "Release"],
            capture_output=True, text=True,
        )
        if bld.returncode != 0:
            print(bld.stdout, bld.stderr)
            return False, time.perf_counter() - t0, bld.returncode

        exe = os.path.join(bld_dir, "Release", "test_subpel_2602.exe")
        csv_p = os.path.join(ROOT, "handoff_2602", "subpel_golden_vectors.csv")
        run = subprocess.run([exe, csv_p], capture_output=True, text=True)
        if run.stdout:
            for line in run.stdout.strip().splitlines():
                print(" ", line)
        if run.stderr:
            print("  [STDERR]", run.stderr.strip())
        dt = time.perf_counter() - t0
        ok = (run.returncode == 0)
        print(f"  -> {'PASS' if ok else 'FAIL'} (rc={run.returncode}, {dt:.2f}s)")
        return ok, dt, run.returncode


def main():
    results = []
    ok1, dt1, rc1 = run_step(
        "v1+v5 CLI <-> cfg 1:1 Schema Alignment (46 keys)",
        [sys.executable, os.path.join(ROOT, "test_cli_cfg_alignment.py")],
    )
    results.append(("1. CLI<->cfg Alignment", ok1, dt1, rc1))

    ok2, dt2, rc2 = run_subpel_2602_suite()
    results.append(("2. C99 Subpel 2602 (2,500 vectors)", ok2, dt2, rc2))

    ok3, dt3, rc3 = run_step(
        "v1..v5 Python vs C99 Bit-True Parity (Overflow=0)",
        [sys.executable, os.path.join(ROOT, "c_core", "test", "verify_bittrue.py")],
    )
    results.append(("3. Python vs C99 Bit-True", ok3, dt3, rc3))

    ok4, dt4, rc4 = run_step(
        "v5 Standalone libnavi.dll (37-ABI, AE, LoD, Run0..3+SleepWake)",
        [sys.executable, os.path.join(ROOT, "c_core", "test", "verify_standalone_dll.py")],
    )
    results.append(("4. Standalone DLL Host Sim", ok4, dt4, rc4))

    ok5, dt5, rc5 = run_step(
        "v5 Landing Acquisition Skating A/B",
        [sys.executable, os.path.join(ROOT, "c_core", "test", "test_landing_skating.py")],
    )
    results.append(("5. Landing Skating A/B", ok5, dt5, rc5))

    print(f"\n{'=' * 78}\n  REGRESSION SUITE SUMMARY\n{'=' * 78}")
    all_ok = True
    tot_t = 0.0
    for name, ok, dt, rc in results:
        all_ok &= ok
        tot_t += dt
        print(f"  {name:<38s} : {'PASS' if ok else 'FAIL'} ({dt:6.2f}s, rc={rc})")
    print(f"  Total elapsed: {tot_t:.2f}s | Overall: {'ALL 5 SUITES PASS' if all_ok else 'FAILED'}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
