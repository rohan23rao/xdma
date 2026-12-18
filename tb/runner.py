"""cocotb runner wrapper. Each test module calls run() from a plain pytest function.

Build dirs are keyed by toplevel and parameter set, so two parameterisations
of one module do not share a build directory.
"""

import hashlib
import os
from pathlib import Path

from cocotb_tools.runner import VerilatorControlFile, get_runner

TB_DIR = Path(__file__).resolve().parent
REPO_ROOT = TB_DIR.parent
RTL_DIR = REPO_ROOT / "rtl"
SIM_DIR = REPO_ROOT / "sim"
WAVE_DIR = SIM_DIR / "waves"

PKG = RTL_DIR / "pkg" / "nic_pkg.sv"
# testbench-only wiring tops
HARNESS_DIR = TB_DIR / "harness"

# same waiver list as `make lint`, so both builds waive the same warnings
WAIVERS = REPO_ROOT / "lint" / "waivers.vlt"
# Testbenches elaborate a subset of the design, so package parameters with no
# consumer in that subset are waived here. The design-level lint does not use
# this file.
WAIVERS_PERFILE = REPO_ROOT / "lint" / "waivers_perfile.vlt"
TEST_DIR = TB_DIR / "tests"

# The simulator imports the test module in its own Python process, without
# pytest's sys.path, so tb/ and tb/tests/ go on PYTHONPATH.
_pypath = [str(TB_DIR), str(TEST_DIR)]
_existing = os.environ.get("PYTHONPATH", "")
if _existing:
    _pypath.append(_existing)
os.environ["PYTHONPATH"] = os.pathsep.join(_pypath)

# -Wall as in `make lint`: a module can lint clean standalone and still warn
# when elaborated with non-default parameters.
BUILD_ARGS = [
    "-Wall",
    "--timing",
    "--assert",
    "-Wno-DECLFILENAME",
]


def lib(name: str) -> Path:
    return RTL_DIR / "common" / f"{name}.sv"


def rtl(*names: str) -> list:
    """Paths for `area/module` names, e.g. rtl("rx/realigner", "common/fifo")."""
    return [RTL_DIR / f"{n}.sv" for n in names]


def harness(name: str) -> Path:
    return HARNESS_DIR / f"{name}.sv"


def all_rtl() -> list:
    """Every source of nic_top, in the order of sim/Makefile."""
    import subprocess
    out = subprocess.run(["make", "-s", "-C", str(SIM_DIR), "print-rtl-srcs"],
                         capture_output=True, text=True, check=True).stdout
    return [Path(line) for line in out.split() if line.endswith(".sv")]


def _build_dir(toplevel: str, parameters: dict | None, tag: str = "") -> Path:
    key = repr(sorted((parameters or {}).items())) + tag
    digest = hashlib.sha1(key.encode()).hexdigest()[:8]
    return SIM_DIR / "sim_build" / f"{toplevel}_{digest}"


def run(
    toplevel: str,
    test_module: str,
    sources: list,
    parameters: dict | None = None,
    seed: int | None = None,
    tag: str = "",
    extra_env: dict | None = None,
):
    """Build `toplevel` from `sources` and run the cocotb tests in `test_module`.

    `tag` gives a run its own build directory, so two pytest workers can run
    the same top at once. `extra_env` is passed to the simulation process.
    """
    parameters = parameters or {}
    waves = os.environ.get("COCOTB_TRACE", "0") == "1"

    build_args = list(BUILD_ARGS)
    if waves:
        build_args += ["--trace", "--trace-structs"]

    runner = get_runner("verilator")
    # nic_pkg first: every module imports it
    ordered = ([VerilatorControlFile(str(WAIVERS)),
                VerilatorControlFile(str(WAIVERS_PERFILE)), str(PKG)]
               + [str(s) for s in sources if Path(s) != PKG])
    runner.build(
        sources=ordered,
        hdl_toplevel=toplevel,
        parameters=parameters,
        build_args=build_args,
        build_dir=str(_build_dir(toplevel, parameters, tag)),
        always=True,
    )
    # COCOTB_CASE runs one coroutine of a module; `make test TEST=` can only
    # select whole modules.
    testcase = os.environ.get("COCOTB_CASE") or None
    runner.test(
        hdl_toplevel=toplevel,
        test_module=test_module,
        test_dir=str(TEST_DIR),
        build_dir=str(_build_dir(toplevel, parameters, tag)),
        seed=seed,
        extra_env=extra_env or {},
        waves=waves,
        testcase=testcase,
    )
