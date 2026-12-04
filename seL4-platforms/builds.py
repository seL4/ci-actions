# Copyright 2021, Proofcraft Pty Ltd
#
# SPDX-License-Identifier: BSD-2-Clause

"""
Parse and represent build definitions.

The Build class represents build definitions.

Use `load_builds` to load a build list from a yaml file, `run_builds` to run
them, `run_build_script` for a standard test driver frame, and
`default_junit_results` for a standard place to leave a jUnit summary file.
"""

from platforms import ValidationException, Platform, platforms, load_yaml, mcs_unsupported

from typing import Callable, Optional, List, Tuple, Union
from junitparser import JUnitXml
from dataclasses import dataclass, field

import copy
import os
import random
import re
import shutil
import signal
import subprocess
import sys
import time
import traceback

# exported names:
__all__ = [
    "Build", "load_builds", "run_builds", "run_build_script", "junit_results", "sanitise_junit",
    "sim_script", "Step", "Analysis", "default_analysis", "ssh_repeat_analysis", "infra_analysis",
    "seL4_analysis"
]

# where to expect jUnit results by default
junit_results = 'results.xml'

# colour codes
ANSI_RESET = "\033[0m"
ANSI_RED = "\033[31;1m"
ANSI_GREEN = "\033[32m"
ANSI_YELLOW = "\033[33m"
ANSI_WHITE = "\033[37m"
ANSI_BOLD = "\033[1m"


class Build:
    """Represents a build definition.

    Currently, this is mainly a name and a platform, with mode if not determined
    by platform, and optional build settings.

    See cparser-run/builds.yml for examples.
    """

    def __init__(self, entries: dict, default={}):
        """Construct a Build from yaml dictionary. Accept optional default build attributes."""
        self.mode = None
        self.app = None
        self.req = None
        self.success = None
        self.error = None
        self.settings = {}
        self.timeout = 900
        self.no_hw_test = False
        self.image_base_name = "sel4test-driver"
        [self.name] = entries.keys()
        attribs = copy.deepcopy(default)
        # this potentially overwrites the default settings dict, we restore it later
        attribs.update(entries[self.name])
        self.__dict__.update(**attribs)

        if 'settings' in default:
            for k, v in default['settings'].items():
                if k not in self.settings:
                    self.settings[k] = v

        if self.get_mode():
            self.update_settings()

    def update_settings(self):
        p = self.get_platform()
        m = self.get_mode()
        if p.arch != "x86":
            self.settings[p.cmake_toolchain_setting(m)] = "TRUE"
        self.settings["PLATFORM"] = p.get_platform(m)
        # somewhat misnamed now; sets test output to parsable xml:
        self.settings["BAMBOO"] = "TRUE"
        self.files = p.image_names(m, self.image_base_name)
        if self.req == 'sim':
            self.settings["SIMULATION"] = "TRUE"

    def get_platform(self) -> Platform:
        """Return the Platform object for this build definition."""
        return platforms[self.platform]

    def get_mode(self) -> Optional[int]:
        """Return the mode (32/64) for this build; taken from platform if not defined"""
        if not self.mode and self.get_platform().get_mode():
            return self.get_platform().get_mode()
        else:
            return self.mode

    def settings_args(self):
        """Return the build settings as an argument list [-Dkey=val]"""
        all_settings = {**self.settings, **self.get_platform().settings}
        return [f"-D{key}={val}" for (key, val) in all_settings.items()]

    def set_verification(self):
        """Make this a verification build"""
        self.settings["VERIFICATION"] = "TRUE"

    def is_verification(self) -> bool:
        return self.settings.get("VERIFICATION") is not None

    def can_release(self):
        # Bamboo excludes RELEASE for RPI3:
        return not self.get_platform().name == 'RPI3'

    def set_release(self):
        if not self.can_release():
            raise ValidationException("not Build.can_release()")
        self.settings["RELEASE"] = "TRUE"

    def is_release(self) -> bool:
        return self.settings.get("RELEASE") is not None

    def is_debug(self) -> bool:
        return not self.is_release() and not self.is_verification()

    def can_hyp(self) -> bool:
        return (
            self.get_platform().name == 'PC99' or
            self.get_mode() in self.get_platform().aarch_hyp
        )

    def set_hyp(self):
        if not self.can_hyp():
            raise ValidationException("not Build.can_hyp()")

        if self.get_mode() in self.get_platform().aarch_hyp:
            self.settings['ARM_HYP'] = "TRUE"
        elif self.get_platform().name == 'PC99':
            self.settings['KernelVTX'] = "TRUE"
        else:
            # should be unreachable because of self.can_hyp():
            raise ValidationException

    def is_hyp(self) -> bool:
        return self.settings.get("ARM_HYP") is not None or \
            self.settings.get("KernelVTX") is not None

    def set_clang(self):
        self.settings["TRIPLE"] = self.get_platform().get_triple(self.get_mode())

    def is_clang(self) -> bool:
        return self.settings.get("TRIPLE") is not None

    def is_gcc(self) -> bool:
        return not self.is_clang()

    def can_mcs(self) -> bool:
        return self.get_platform().name not in mcs_unsupported

    def set_mcs(self):
        if not self.can_mcs():
            raise ValidationException("not Build.can_mcs()")
        self.settings['MCS'] = "TRUE"

    def is_mcs(self) -> bool:
        return self.settings.get('MCS') is not None

    def can_smp(self) -> bool:
        return self.get_mode() in self.get_platform().smp

    def set_smp(self):
        if not self.can_smp():
            raise ValidationException("not Build.can_smp()")
        self.settings['SMP'] = "TRUE"

    def is_smp(self) -> bool:
        return self.settings.get('SMP') is not None

    def can_domains(self) -> bool:
        return not self.is_smp()

    def set_domains(self):
        if not self.can_domains():
            raise ValidationException("not Build.can_domains()")
        self.settings['DOMAINS'] = "TRUE"

    def is_domains(self) -> bool:
        return self.settings.get('DOMAINS') is not None

    def validate(self):
        if not self.get_mode():
            raise ValidationException("Build: no unique mode")
        if not self.get_platform():
            raise ValidationException("Build: no platform")
        if self.is_mcs() and not self.can_mcs():
            raise ValidationException("not Build.can_mcs()")
        if self.is_smp() and not self.can_smp():
            raise ValidationException("not Build.can_smp()")
        if self.is_release() and not self.can_release():
            raise ValidationException("not Build.can_release()")
        if self.is_hyp() and not self.can_hyp():
            raise ValidationException("not Build.can_hyp()")
        if self.is_domains() and not self.can_domains():
            raise ValidationException("not Build.can_domains()")

    def __repr__(self) -> str:
        return \
            f"Build('{self.name}': " '{' \
            f"'platform': {self.platform}, 'mode': {self.get_mode()}, " \
            f"'req': {self.req}, 'app': {self.app}, 'settings': {self.settings}, " \
            f"'success': {self.success}, 'base': {self.image_base_name}" '})'

    def is_disabled(self) -> bool:
        return self.no_hw_test or self.get_platform().no_hw_test

    def get_req(self) -> List[str]:
        req = self.req or self.get_platform().req
        if not req or req == []:
            return []
        if isinstance(req, str):
            return [req]
        else:
            return req

    def getISA(self) -> str:
        return self.get_platform().getISA(self.get_mode())

    # create a Run on the fly if we only want one Run per Build
    def hw_run(self, log, analyse=None):
        return Run(self).hw_run(log, analyse)


class Run:
    """Represents a test run. There can be multiple runs for a single build.

    Most run-like attributes such as success, timeout, etc are stored in the
    Build class. So far we only vary machine requirements (req) and name in a Run.
    """

    def __init__(self, build: Build, suffix: Optional[str] = None,
                 req: Optional[str] = None):
        self.build = build
        self.name = build.name + suffix if suffix else build.name
        self.req = req

    def get_req(self) -> List[str]:
        return self.req or self.build.get_req()

    def hw_run(self, log, analyse=None):
        """Return (script, final_script) for a hardware test run and optional
           analysis function (default sel4_analysis)."""
        build = self.build

        if build.is_disabled():
            return [lambda run, prev_output: (SKIP, prev_output)], []

        machine = get_machine(self.get_req())
        if not machine:
            return [['echo', f"No machine for {self.name}."],
                    ['exit', '1']], []

        if machine.endswith("_pool"):
            return [['echo', f"Specify list of machines instead of pool for {self.name}."],
                    ['exit', '1']], []

        # acquire/release lock separately, so that we can measure the time taken
        # for the actual test run without lock wait time.
        return [
            ['tar', 'xvzf', f"../{self.build.name}-images.tar.gz"],
            hw_start_delay,
            mq_lock(machine),
            mq_run(build.success, machine, build.files,
                   completion_timeout=build.timeout,
                   lock_held=True,
                   key=job_key(),
                   log=log,
                   error_str=build.error,
                   analyse=analyse)
        ], [
            mq_release(machine)
        ]


def release_mq_locks(runs: List[Union[Run, Build]]):
    """Release locks from this job; runs the commands instead of returning a list."""

    def run(command):
        """Print and run a command, ignoring failure."""
        try:
            print(" ".join(command))
            sys.stdout.flush()
            subprocess.run(command)
        except:
            pass

    # If builds are done by platform, there will be only one req in the end,
    # but we are not guaranteed that builds are always by platform.
    reqs = [r.get_req() for r in runs]
    req_set = []
    for req in reqs:
        if req and req not in req_set:
            req_set.append(req)

    for req in req_set:
        machine = get_machine(req)

        if machine:
            # cancel any processes still waiting for locks
            run(mq_cancel(machine))
            # release any locks we already have claimed
            run(mq_release(machine))


def get_machine(req):
    if req == []:
        return None
    else:
        # assume jobs for the same platform are consecutive-ish in the build matrix
        job_index = int(os.environ.get('INPUT_INDEX', '0'))
        return req[job_index % len(req)]


def job_key():
    return os.environ.get('GITHUB_REPOSITORY') + "-" + \
        os.environ.get('GITHUB_WORKFLOW') + "-" + \
        os.environ.get('GITHUB_RUN_ID') + "-" + \
        os.environ.get('GITHUB_JOB') + "-" + \
        os.environ.get('INPUT_INDEX', '0')


# Maximum seconds to wait before the first hardware run of a job.
# Override with INPUT_START_DELAY env variable.
DEFAULT_START_DELAY = 60

# Whether this job has already waited (only first job should be delayed).
_start_delayed = False


def start_delay_max() -> int:
    """Parse `INPUT_START_DELAY` for maximum start delay in seconds."""
    val = os.environ.get('INPUT_START_DELAY')
    if val is None or val.strip() == '':
        return DEFAULT_START_DELAY
    try:
        return max(0, int(val))
    except ValueError:
        printc(ANSI_YELLOW, f">>> ignoring invalid start_delay '{val}'")
        return DEFAULT_START_DELAY


def hw_start_delay(run, prev_output=None):
    """Avoid starting too many boards at exactly the same time. Wait a random
       amount of time, up to start_delay_max() before the first hardware run."""
    global _start_delayed

    if not _start_delayed:
        _start_delayed = True
        max_delay = start_delay_max()
        if max_delay > 0:
            delay = random.randint(0, max_delay)
            printc(ANSI_YELLOW, f"+++ delaying start by {delay}s to stagger board start-up")
            sys.stdout.flush()
            time.sleep(delay)

    return SUCCESS, prev_output


def mq_run(success_str: str,
           machine: str,
           files: List[str],
           retries: int = -1,
           lock_timeout: int = 8,
           completion_timeout: int = -1,
           log: Optional[str] = None,
           lock_held=False,
           keep_alive=False,
           key: Optional[str] = None,
           error_str: Optional[str] = None,
           analyse: Optional['Analysis'] = None):
    """Machine queue mq.sh run command with arguments.

       Expects success marker, machine name, and boot image file(s).
       See output of mq.sh run for details on optional parameters.
       Takes optional output analysis function (default sel4_analysis)."""

    command = ['time', 'mq.sh', 'run',
               '-c', success_str,
               '-s', machine,
               '-d', str(completion_timeout),
               '-t', str(retries),
               '-w', str(lock_timeout)]

    if log:
        command.extend(['-l', log])
    if lock_held:
        command.append('-n')
    if keep_alive:
        command.append('-a')
    if key:
        command.extend(['-k', key])
    if error_str:
        command.extend(['-e', error_str])
    for f in files:
        command.extend(['-f', f])

    return Step(command, analyse=analyse or seL4_analysis)


def mq_lock(machine: str):
    """Get lock for a machine. Allow lock to be reclaimed after 30min."""
    return Step(['time', 'mq.sh', 'sem', '-wait', machine, '-k', job_key(), '-T', '1800'],
                analyse=ssh_repeat_analysis)


def mq_release(machine: str) -> List[str]:
    """Release lock on a machine."""
    # no point in detecting ssh failure -- retrying the test will only stall
    return ['mq.sh', 'sem', '-signal', machine, '-k', job_key()]


def mq_cancel(machine: str) -> List[str]:
    """Cancel processes waiting on lock for a machine."""
    # no point in detecting ssh failure -- retrying the test will only stall
    return ['mq.sh', 'sem', '-cancel', machine, '-k', job_key()]


def mq_print_lock(machine: str):
    """Print lock status for machine."""
    return Step(['mq.sh', 'sem', '-info', machine], analyse=ssh_repeat_analysis)


# return codes for a test run or single step of a run
FAILURE = 0
SUCCESS = 1
SKIP = 2
REPEAT = 3
INTERRUPTED = 4


def success_from_bool(success: bool) -> int:
    if success:
        return SUCCESS
    else:
        return FAILURE


def run_cmd(cmd, run: Union[Run, Build], prev_output: Optional[str] = None) -> tuple[int, list[str]]:
    """If the command is a List[str], echo + run command with arguments, otherwise
    expect a function, and run that function on the supplied Run plus outputs from
    previous command."""

    if isinstance(cmd, list):
        printc(ANSI_YELLOW, "+++ " + " ".join(cmd))
        sys.stdout.flush()
        # Print output as it arrives. Some of the build commands take too long to
        # wait until all output is there. Keep stderr separate, but flush it.
        # Opens in binary mode; the child might end up messing with the pty
        # so that it is in raw mode and expects \r\n for a newline, so we can't
        # use the text= option with line buffering and universal newlines.
        # Python is however helpful and iterating over process.stdout does
        # a line-at-a-time as we desire, so we just need to decode bytes ourselves.
        # Disable buffering so we don't hit issues with unflushed output.
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=sys.stderr, bufsize=0)
        lines = []
        for line in process.stdout:
            ts = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
            decoded = line.decode().rstrip()
            lines.append(f"[{ts}] " + decoded)
            sys.stdout.buffer.write(line)   # print without timestamp
            sys.stdout.flush()
            sys.stderr.flush()
        ret = process.wait()

        # Follow the Bash WCE protocol and propagate SIGINT upwards
        # ... https://www.cons.org/cracauer/sigint.html
        # A negative value -N indicates the process was terminated by the signal N.
        if ret < 0 and (-ret) == int(signal.SIGINT):
            return INTERRUPTED, lines
        elif ret == 130:
            # 130 is another return status that is commonly used to mean SIGINT
            return INTERRUPTED, lines

        return success_from_bool(ret == 0), lines
    else:
        return cmd(run, prev_output)


def printc(color: str, content: str):
    print(color + content + ANSI_RESET)


@dataclass
class TestSummary:
    """Summary of the jUnit results of one test run."""
    name: str
    total: int = 0
    skipped: int = 0
    failed: int = 0
    succeeded: int = 0
    # list of failure causes (failed test cases, timeout, infrastructure), with optional log details
    causes: List[Tuple[str, Optional[str]]] = field(default_factory=list)

    def success(self) -> bool:
        # causes may include timeout or infrastructure failures that are not failed test cases
        return self.failed == 0 and len(self.causes) == 0


# Global dict, mapping run name to TestSummary for later display
_test_summaries: dict[str, TestSummary] = {}


def record_summary(summary: TestSummary):
    """Merge TestSummary into _test_summaries; add to existing entries."""
    existing = _test_summaries.get(summary.name)
    if existing is None:
        _test_summaries[summary.name] = summary
    else:
        existing.total += summary.total
        existing.skipped += summary.skipped
        existing.failed += summary.failed
        existing.succeeded += summary.succeeded
        existing.causes += summary.causes


def junit_failure_blocks(file_path: str) -> List[Tuple[str, str]]:
    """Extract list of name + verbatim <testcase> block from log for fail/error cases."""

    # Match a <testcase> element, self-closing or with content.
    TESTCASE_RE = re.compile(r"<testcase\b.*?(?:/>|>.*?</testcase>)", re.DOTALL)
    # extrac test name from <testcase> block
    NAME_RE = re.compile(r'\bname\s*=\s*"([^"]*)"')

    with open(file_path) as f:
        text = f.read()
    blocks = []
    for m in TESTCASE_RE.finditer(text):
        block = m.group(0)
        if "<failure" in block or "<error" in block:
            name = NAME_RE.search(block)
            blocks.append((name.group(1) if name else "", block))
    return blocks


def summarise_junit(name: str, file_path: str) -> Tuple[int, List[str]]:
    """Parse jUnit output, show a summary, and record in _test_summaries.

    Returns the result code and the list of failed cases, raises exception
    on IOError or XML parse errors."""

    xml = JUnitXml.fromfile(file_path)
    causes = junit_failure_blocks(file_path)
    summary = TestSummary(
        name=name,
        total=xml.tests,
        skipped=xml.skipped,
        failed=len(causes),
        succeeded=xml.tests - len(causes) - xml.skipped,
        causes=causes)

    record_summary(summary)
    success = summary.success()

    col = ANSI_GREEN if success else ANSI_RED

    printc(col, "Test summary")
    printc(col, "------------")
    printc(ANSI_GREEN if success else "", f"succeeded: {summary.succeeded}/{summary.total}")
    if summary.skipped > 0:
        printc(ANSI_YELLOW, f"skipped:   {summary.skipped}")
    if summary.failed > 0:
        printc(ANSI_RED, f"failed:  {summary.failed}")
    print()

    return success_from_bool(success), [name for name, _ in causes]


# where junit results are left after sanitising:
parsed_junit_results = 'parsed_results.xml'

# default script segment to sanitise junit results for sel4test et al
# expects to run in build dir of a standard seL4 project setup
sanitise_junit = ["python3", "../projects/seL4_libs/libsel4test/tools/extract_results.py",
                  "-q", junit_results, parsed_junit_results]


def sim_script(success: str, failure=None, timeout=1200):
    """Return a script to run a simulation with timeout and expected success string.
       Abort early on expected failure string."""
    fail_str = "%s {exit 1}" % failure if failure else ""
    return [
        "expect", "-c",
        'spawn ./simulate; set timeout %d; expect "%s" {exit 0} %s timeout {exit 1}' %
        (timeout, fail_str, success)
    ]


# Analysis function that gets result and output of a single script step. Can
# return a new result (e.g. FAILURE -> REPEAT) and/or record a test summary.
# Should pass on output.
Analysis = Callable[[Union[Run, Build], int, List[str]], Tuple[int, List[str]]]


@dataclass
class Step:
    """A script step: command plus optional output analysis."""

    #  list of command-line arguments or callable (see `run_cmd`)
    command: Union[list, Callable]
    analyse: Optional[Analysis] = None


def as_step(line) -> Step:
    """Accept command line, Callable, or Step. Return a Step."""
    return line if isinstance(line, Step) else Step(line)


default_analysis: Analysis


def default_analysis(run, result, output):
    """Default step analysis: record an `Incomplete` summary on failure"""
    if result == FAILURE:
        record_summary(TestSummary(
            name=run.name,
            causes=[("Incomplete", "\n".join(output[-20:]))]))
    return result, output


# Transient ssh problems where the test should be repeated.
ssh_failure_markers = [
    "Unable to ssh to tftp.keg.cse.unsw.edu.au",
]


# Infrastructure problems visible in log output, with cause name.
# Usually not recoverable or already repeated. Earlier markers are matched first.
infra_failure_markers = [
    ("Connection closed by UNKNOWN port 65535", "ssh failure"),
    ("[-- Console server shutting down --]", "console"),
    ("Unable to connect to 10.13.1", "console"),
    ("console is down", "console"),
    ("[[Boot timeout]]", "boot failure"),
]

# kernel failure markers that are not standard junit test failures. Second
# component is the cause name in the summary. Earlier markers are matched first.
sel4_failure_markers = [
    ("seL4 failed assertion", "Kernel assertion"),
    ("Debug halt syscall from user thread", "Debug halt"),
    ("Kernel entry via Unknown", "Unknown kernel entry"),
    ("KERNEL DATA ABORT!", "Kernel data abort"),
    ("KERNEL PREFETCH ABORT!", "Kernel prefetch abort"),
    ("KERNEL UNDEFINED INSTRUCTION!", "Kernel undefined instruction"),
    ("KERNEL EXCEPTION", "Kernel exception"),
    ("KERNEL ABORT", "Kernel abort"),
    ("halting...", "Kernel halt"),
]

# Generic mq.sh completion-timeout marker. When this is present we will attempt
# to further classify.
timeout_marker = "[[Timeout]]"

# Console output detecting elfloader or seL4 is running. If none of these are
# present, a timeout is a board boot problem.
sel4_running_markers = [
    # elfloader output
    "Jumping to kernel-image entry point",
    "Enabling MMU and paging",
    "Enabling hypervisor MMU and jumping to entry point...",
    "Enabling MMU and jumping to entry point...",
    # kernel output
    "Bootstrapping kernel",
    "reserved virt address space regions",
    # microkit
    "LDR|INFO: loader for seL4 starting",
    "LDR|INFO|CPU0: jumping to kernel",
    "MON|INFO: Microkit Monitor started!",
    # common user space output
    "Booting all finished, dropped to user space",
    "Starting test suite",
    "Running test",
    "</testcase>",
    "se\033[32mL4\033[37m Benchmark",
]


def find_marker(output: Optional[List[str]], markers: List[str]) -> Optional[str]:
    """Return the first output line containing any of the markers, else None."""
    for line in output or []:
        if any(marker in line for marker in markers):
            return line
    return None


def output_around(output: List[str], marker: str, before: int = 15, after: int = 5) -> str:
    """Return output centred on the line containing `marker` (-before, +after).
       `marker` must occur in `output`."""
    idx = next(i for i, line in enumerate(output) if marker in line)
    return "\n".join(output[max(0, idx - before): idx + after + 1])


def repeat_on_markers(result, output, markers: List[str], what: str) \
        -> Optional[Tuple[int, Optional[List[str]]]]:
    """Repeat if marker was found."""
    if result == FAILURE:
        marker = find_marker(output, markers)
        if marker:
            printc(ANSI_YELLOW, f"Detected {what}, repeating test:\n  {marker}")
            return REPEAT, output
    return None


ssh_repeat_analysis: Analysis


def ssh_repeat_analysis(run, result, output):
    """Repeat whole test on ssh failure, otherwise fall back to `default_analysis`."""
    return (repeat_on_markers(result, output, ssh_failure_markers, "ssh failure")
            or default_analysis(run, result, output))


infra_analysis: Analysis


def infra_analysis(run, result, output):
    """Infrastructure analysis: repeat on ssh failure, otherwise detect infrastructure
       failure and fail; falls back on default_analysis."""
    return (repeat_on_markers(result, output, ssh_failure_markers, "ssh failure")
            or infra_cause(run, result, output)
            or default_analysis(run, result, output))


def record_cause(run, cause: str, output, marker: str) -> Tuple[int, Optional[List[str]]]:
    """Record a test summary failure cause with the output around `marker`; return FAILURE."""
    record_summary(TestSummary(
        name=run.name,
        causes=[(cause, output_around(output, marker))]))
    return FAILURE, output


def infra_cause(run, result, output) -> Optional[Tuple[int, Optional[List[str]]]]:
    """Detect and show cause for infrastructure failures in summary.
       Return FAILURE if a failure was found, else None."""
    if result == FAILURE:
        marker = find_marker(output, [m for m, _ in infra_failure_markers])
        if marker:
            cause = next(c for m, c in infra_failure_markers if m in marker)
            return record_cause(run, cause, output, marker)
    return None


seL4_analysis: Analysis


def seL4_analysis(run, result, output):
    """Repeat on transient ssh failures; record cause for infrastructure and
       kernel failures; otherwise fall back to default_analysis."""
    repeat = repeat_on_markers(result, output, ssh_failure_markers, "ssh failure")
    if repeat:
        return repeat
    if result == FAILURE:
        infra = infra_cause(run, result, output)
        if infra:
            return infra
        marker = find_marker(output, [m for m, _ in sel4_failure_markers])
        if marker:
            cause = next(name for m, name in sel4_failure_markers if m in marker)
            return record_cause(run, cause, output, marker)
        timeout = find_marker(output, [timeout_marker])
        if timeout:
            cause = "Test timeout" if find_marker(output, sel4_running_markers) else "Boot timeout"
            return record_cause(run, cause, output, timeout)
    return default_analysis(run, result, output)


def run_build_script(manifest_dir: str,
                     run: Union[Run, Build],
                     script,
                     final_script=[],
                     junit: bool = False,
                     junit_file: str = parsed_junit_results) -> int:
    """Run a build script in a separate `build/` directory

    A build script is a list of commands, which itself is a list of command and
    arguments passed to subprocess.run().

    The build stops at the first failing step (or the end) and fails if any
    step fails.

    The steps in `final_script` are run after script, regardless of failures
    in `script`.
    """

    result = SKIP
    tries_left = 3

    print(f"::group::{run.name}")
    printc(ANSI_BOLD, f"-----------[ start test {run.name} ]-----------")
    sys.stdout.flush()

    while tries_left > 0:
        tries_left -= 1

        os.chdir(manifest_dir)

        build_dir = 'build'
        try:
            shutil.rmtree(build_dir)
        except IOError:
            pass

        os.mkdir(build_dir)
        os.chdir(build_dir)

        if junit:
            script = script + [sanitise_junit]

        result = SUCCESS
        output = None
        for line in script:
            step = as_step(line)
            result, output = run_cmd(step.command, run, output)
            result, output = (step.analyse or default_analysis)(run, result, output)
            if result != SUCCESS:
                break
        if result == FAILURE:
            printc(ANSI_RED, ">>> command failed, aborting.")
        elif result == SKIP:
            printc(ANSI_YELLOW, ">>> skipping this test.")
        elif result == INTERRUPTED:
            printc(ANSI_RED, ">>> command interrupted (SIGINT), exiting after cleanup")

        # run final script tasks even in case of failure, but not for SKIP
        if result != SKIP:
            for line in final_script:
                step = as_step(line)
                r, output = run_cmd(step.command, run, output)
                # Skip default analysis for final scripts, but run analysis if explicitly provided.
                if step.analyse:
                    r, output = step.analyse(run, r, output)
                if r == FAILURE:
                    # If a final script task fails, the overall task fails unless
                    # we have already decided to repeat. In either case we stop
                    # the final script.
                    result = FAILURE if result != REPEAT else REPEAT
                    break
                elif r == REPEAT:
                    # If a final script task repeats, the overall task repeats,
                    # but we continue the final script.
                    result = REPEAT
                elif r == INTERRUPTED:
                    # Exited in final state, just immediately die.
                    printc(ANSI_RED, ">>> cleanup interrupted, exiting immediately")
                    result = INTERRUPTED
                # for SKIP and SUCCESS in final script do not change overall result

        failures = []
        if result == SUCCESS and junit:
            try:
                result, failures = summarise_junit(run.name, junit_file)
            except IOError:
                printc(ANSI_RED, f"Error reading {junit_file}")
                result = FAILURE
            except Exception as e:
                printc(ANSI_RED, f"Error parsing {junit_file}")
                print(f"Exception: {e}")
                traceback.print_exc()
                result = FAILURE

        if result == REPEAT and tries_left > 0:
            printc(ANSI_YELLOW, ">>> command failed, repeating test.")
        elif result == REPEAT and tries_left == 0:
            result = FAILURE
            printc(ANSI_RED, ">>> command failed, no tries left.")

        if result != REPEAT:
            break

    printc(ANSI_BOLD, f"-----------[ end test {run.name} ]-----------")
    print("::endgroup::")
    # after group, so that it's easier to scan for failed jobs
    if result == SUCCESS:
        printc(ANSI_GREEN, f"{run.name} succeeded")
    elif result == SKIP:
        printc(ANSI_YELLOW, f"{run.name} skipped")
    elif result == FAILURE:
        printc(ANSI_RED, f"{run.name} FAILED")
        if failures != []:
            max_print = 10
            printc(ANSI_RED, "Failed cases: " + ", ".join(failures[:max_print]) +
                   (" ..." if len(failures) > max_print else ""))
    elif result == INTERRUPTED:
        raise KeyboardInterrupt("received SIGINT during execution")
    else:
        printc(ANSI_RED, f"{run.name} with REPEAT at end of test, we should not see this.")
    print("")
    sys.stdout.flush()

    return result


def list_mult(xs: list, ys: list) -> list:
    """Cross product of two lists. The first list is expected to be a list of lists.
    Returns a list of lists.

    `list_mult([[a],[b]], [c,d]) == [[a,c], [a,d], [b,c], [b,d]]`
    """
    combinations = []
    for x in xs:
        for y in ys:
            combinations.append(x + [y])
    return combinations


def variants(var_dict: dict) -> list:
    """Generate the matrix (=list of lists) of all variants in a variant dict."""

    keys = list(var_dict.keys())
    if keys == []:
        return []

    all = [[(keys[0], v)] for v in var_dict[keys[0]]]
    for k in keys[1:]:
        all = list_mult(all, [(k, v) for v in var_dict[k]])

    return all


def variant_name(variant):
    """Return the naming postfix for a build variant."""
    return "_".join([str(v) for _, v in variant if v != ''])


def build_for_platform(platform, default={}):
    """Return a standard build for a given platform, apply optional defaults."""

    the_build = copy.deepcopy(default)
    the_build["platform"] = platform

    return Build({platform: the_build})


def build_for_variant(base_build: Build, variant, filter_fun=lambda x: True) -> Optional[Build]:
    """Make a build definition from a supplied base build and a build variant.

    Optionally takes a filter/validation function to reject specific build
    settings combinations."""

    if not base_build:
        return None

    var_dict = dict(variant)

    build = copy.deepcopy(base_build)
    build.name = build.name + "_" + variant_name(variant)

    mode = var_dict.get("mode") or build.get_mode()
    if mode in build.get_platform().modes:
        build.mode = mode
    else:
        return None

    # build.mode is now unique, more settings could apply
    build.update_settings()

    try:
        for feature, val in variant:
            if feature == 'mcs' and val != '':
                build.set_mcs()
            elif feature == 'smp' and val != '':
                build.set_smp()
            elif feature == 'hyp' and val != '':
                build.set_hyp()
            elif feature == 'domains' and val != '':
                build.set_domains()
            elif feature == 'debug' and val == 'release':
                build.set_release()
            elif feature == 'debug' and val == 'verification':
                build.set_verification()
            elif feature == 'debug' and val not in ['debug', 'verification', 'release']:
                print(f"Warning: ignoring unknown setting {feature}: {val}")
                raise ValidationException
            elif feature == 'compiler' and val == 'clang':
                build.set_clang()
            elif feature == 'app':
                build.app = val
            elif feature == 'req':
                build.req = val
                # might change simulation or other settings
                build.update_settings()
            else:
                pass
        build.validate()
    except ValidationException:
        return None

    return build if filter_fun(build) else None


DEFAULT_ENV_FILTER_KEYS = ['march', 'arch', 'mode', 'compiler', 'debug', 'platform',
                           'name', 'app', 'req', 'subgroup']


def get_env_filters(keys: list[str] = DEFAULT_ENV_FILTER_KEYS) -> list:
    """Process input env variables and return a build filter (list of dict)"""

    def get(var: str) -> Optional[str]:
        return os.environ.get('INPUT_' + var.upper())

    def to_list(string: str) -> list:
        return [s.strip() for s in string.split(',')]

    filter = {k: to_list(get(k)) for k in keys if get(k)}
    # 'mode' expects integers:
    if 'mode' in filter:
        filter['mode'] = list(map(int, filter['mode']))
    return [filter]


def filtered(build: Build, build_filters: dict) -> Optional[Build]:
    """Return build if build matches filter criteria, otherwise None."""

    def match_dict(build: Build, f):
        """Return true if all criteria in the filter are true for this build."""
        for k, v in f.items():
            if k == 'arch':
                if build.get_platform().arch not in v:
                    return False
            elif k == 'march':
                if build.get_platform().march not in v:
                    return False
            elif k == 'platform':
                if build.get_platform().name not in [x.upper() for x in v]:
                    return False
            elif k == 'debug':
                if build.is_debug() and 'debug' not in v:
                    return False
                if build.is_release() and 'release' not in v:
                    return False
                if build.is_verification() and 'verification' not in v:
                    return False
            elif k == 'compiler':
                if build.is_clang():
                    if 'clang' not in v:
                        return False
                else:
                    if 'gcc' not in v:
                        return False
            elif k == 'mode':
                if build.get_mode() not in v:
                    return False
            elif k == 'mcs':
                if (v == '') == build.is_mcs():
                    return False
            elif k == 'smp':
                if (v == '') == build.is_smp():
                    return False
            elif k == 'hyp':
                if (v == '') == build.is_hyp():
                    return False
            elif k == 'domains':
                if (v == '') == build.is_domains():
                    return False
            elif k == 'subgroup':
                if str(build.get_platform().subgroup) not in v:
                    return False
            elif k == 'req':
                for req in v:
                    if req not in build.get_req():
                        return False
            elif k in ['name', 'app']:
                if vars(build).get(k) not in v:
                    return False
            elif k == 'board':
                if getattr(build, "microkit_board") not in v:
                    return False
            elif k == 'config':
                if getattr(build, "microkit_config") not in v:
                    return False
            elif not vars(build.get_platform()).get(k):
                return False
        return True

    if not build:
        return None

    if not build_filters or build_filters == []:
        return build

    for f in build_filters:
        if match_dict(build, f):
            return build

    return None


def load_builds(file_name: Optional[str], filter_fun=lambda x: True,
                yml: Optional[dict] = None) -> List[Build]:
    """Load a list of build definitions from yaml.

    Use provided yaml dict, or if None, load from file. One of file_name, yml
    must be not None.

    Applies defaults, variants, and build-filter from the yaml file.
    Takes an optional filtering function for removing unwanted builds."""

    yml = yml or load_yaml(file_name)

    default_build = yml.get("default", {})
    build_filters = yml.get("build-filter", [])
    env_filters = get_env_filters()
    all_variants = variants(yml.get("variants", {}))
    yml_builds = yml.get("builds", [])

    if yml_builds == []:
        base_builds = [build_for_platform(p, default_build) for p in platforms.keys()]
    else:
        base_builds = [Build(b, default_build) for b in yml_builds]

    if all_variants == []:
        builds = [b for b in base_builds
                  if b and filtered(b, build_filters) and filtered(b, env_filters)]
    else:
        builds = []
        for b in base_builds:
            for v in all_variants:
                build = build_for_variant(b, v, filter_fun)
                build = filtered(build, build_filters)
                build = filtered(build, env_filters)
                if build:
                    builds.append(build)

    return builds


def run_builds(builds: list, run_fun) -> int:
    """Run a list of build or run definitions, given a test driver function.

    Expects the current directory to be a manifest directory, in which
    tests are started (usually creating `build/` directory and running there).

    The driver function `run_fun` should take a directory (manifest dir)
    and a Build (or Run), and run this build, returning true iff it was successful.
    """

    print()
    sys.stdout.flush()

    manifest_dir = os.getcwd()

    # in case there are ever multiple run_builds invocations in one job
    _test_summaries.clear()

    results = {SUCCESS: [], FAILURE: [], SKIP: []}
    for build in builds:
        results[run_fun(manifest_dir, build)].append(build.name)

    no_failures = results[FAILURE] == []
    printc(ANSI_GREEN if no_failures else "", "Successful tests: " + ", ".join(results[SUCCESS]))
    if results[SKIP] != []:
        print()
        printc(ANSI_YELLOW, "SKIPPED tests: " + ", ".join(results[SKIP]))
    if results[FAILURE] != []:
        print()
        printc(ANSI_RED, "FAILED tests: " + ", ".join(results[FAILURE]))

    github_job_summary()

    return 0 if no_failures else 1


def github_job_summary():
    """Add GITHUB_STEP_SUMMARY with the failures recorded in _test_summaries."""

    summary = job_failure_summary()
    if summary:
        with open(os.environ.get('GITHUB_STEP_SUMMARY'), 'a') as f:
            f.write(summary)


def job_failure_summary() -> Optional[str]:
    """Return a markdown summary of the test runs with failures in this job, based on _test_summaries."""

    def heading(config: str, cause: str) -> str:
        """Heading of the detail section of a failure cause."""
        return f"<a name=\"{anchor(config, cause)}\"></a>\n### {config}: {cause}"

    def anchor(config: str, cause: str) -> str:
        """Heading anchor for a failure cause."""
        return (config.lower() + "-" + cause.lower()).strip().replace(" ", "-").replace("_", "-")

    def cause(config: str, cause: str, detail: Optional[str]) -> str:
        """String for cause with optional link to details"""
        return f"[{cause}](#{anchor(config, cause)})" if detail else cause

    failed = [s for s in _test_summaries.values() if not s.success()]
    if not failed:
        return None
    passed = [s for s in _test_summaries.values() if s.success()]

    lines = [
        "## Test failures",
        "",
        "| Config | | Causes | Failed | Succeeded | Skipped |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for summary in failed + passed:
        causes = (cause(summary.name, c, detail) for c, detail in summary.causes)
        causes_str = ", ".join(causes) if summary.causes else "-"
        pass_fail = "pass" if summary.success() else "FAIL"
        lines.append(
            f"| {summary.name} | {pass_fail} | {causes_str} | {summary.failed} "
            f"| {summary.succeeded}/{summary.total} | {summary.skipped} |"
        )

    for summary in failed:
        for cause, detail in summary.causes:
            if detail:
                lines += [
                    "",
                    heading(summary.name, cause),
                    "",
                    "```",
                    detail,
                    "```"
                ]

    return "\n".join(lines)
