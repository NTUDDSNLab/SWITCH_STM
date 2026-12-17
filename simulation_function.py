try:
    import sys
except ImportError:
    print("Error: Package 'sys' not found or failed to import.")
try:
    import subprocess
except ImportError:
    print("Error: Package 'subprocess' not found or failed to import.")
import os
import signal
import psutil
import re

directories = [
    'stamp-master/bayes',
    'stamp-master/yada',
    'stamp-master/intruder',
    'stamp-master/vacation',
    'stamp-master/kmeans',
    'stamp-master/labyrinth',
    'stamp-master/genome',
    'stamp-master/ssca2',
    'stamp-master/txbench'
]

def parse_simulation_times():
    i = 0
    simulation_times = 1
    while i < len(sys.argv):
        if sys.argv[i] == "-simulation_times":
            i += 1
            simulation_times = int(sys.argv[i])
            break
        i += 1
    return simulation_times if (simulation_times != 1) else 1

def parse_threads_list():
    threads = []
    i = 0
    while i < len(sys.argv):
        if sys.argv[i] == "-thread":
            i += 1
            while i < len(sys.argv) and not sys.argv[i].startswith("-"):
                threads.append(int(sys.argv[i]))
                i += 1
            threads = [thread for thread in threads if (thread & (thread - 1)) == 0]
            break
        i += 1
    return threads if threads else [16]

# Instrumentation flags that rev_run.py and simulation.py turn on through extra_defines. Each has
# a '-D'/'-U' pair in tinySTM/Makefile and a commented CFLAGS line in Makefile.stm, and the reset
# functions turn it off.
EXTRA_DEFINE_FLAGS = ['STM_LATENCY_PROFILE', 'STM_THROUGHPUT_SAMPLE', 'SWITCH_STM_DEBUG_STATS',
                      'SWITCH_STM_METRIC_PROFILE', 'SWITCH_STM_COST_PROFILE', 'SWITCH_STM_FULL_CTX']
TIME_PROFILE = 'SWITCH_STM_TIME_PROFILE'
METRIC_PROFILE = 'SWITCH_STM_METRIC_PROFILE'

# Log names. A build modifier must change the log name, or generate_csv.py / plot_csv.py would
# average e.g. cmax-1 with cmax-5 runs. log_label() appends, in this order: _cmax<N> for a switch
# build whose cmax is given and is not DEFAULT_CMAX (the convention of
# scripts/revision/experiments.Run.tag), then one suffix per instrumentation flag (the CONFIG
# keys of revlib.EXTRA_KEYS). The caller adds _TP / _Profile after it, as before. With no
# modifier the name is the configuration label alone, as before.
DEFAULT_CMAX = 5
EXTRA_LOG_SUFFIXES = [('STM_LATENCY_PROFILE', 'LAT'), ('STM_THROUGHPUT_SAMPLE', 'TS'),
                      ('SWITCH_STM_DEBUG_STATS', 'SWDBG'), ('SWITCH_STM_METRIC_PROFILE', 'MP'),
                      ('SWITCH_STM_COST_PROFILE', 'SWC'), ('SWITCH_STM_FULL_CTX', 'FC')]


def log_label(label, cmax=None, extra_defines=None):
    """'switch_laf_CI', 1, ['STM_LATENCY_PROFILE'] -> 'switch_laf_CI_cmax1_LAT'."""
    name = label
    if cmax is not None and int(cmax) != DEFAULT_CMAX:
        name += f'_cmax{int(cmax)}'
    flags = set(extra_defines or [])
    for flag, suffix in EXTRA_LOG_SUFFIXES:
        if flag in flags:
            name += '_' + suffix
    return name

# Config toggles. Every toggled line is found by a line-anchored regex: optional blanks, any
# number of '#' comment prefixes, then the directive. The patterns use [ \t] only, so they never
# span lines, and each toggle requires exactly one matching line. Enabling removes every '#';
# disabling leaves exactly one '# '. The rest of the line is kept as it is (e.g. the tab of
# 'CFLAGS\t += -DSWITCH_STM_TIME_PROFILE'), so repeated toggles never accumulate '# # '.
_COMMENT_PREFIX = r'^[ \t]*(?:#[ \t]*)*'


def _set_line(content, body_re, on, what):
    """Uncomment (on) or comment out (off) the one line whose text after the comment prefix is
    matched by body_re (a regex for the rest of the line, without newlines)."""
    pat = _COMMENT_PREFIX + '(' + body_re + r')[ \t]*$'
    content, n = re.subn(pat, lambda m: ('' if on else '# ') + m.group(1), content,
                         flags=re.MULTILINE)
    if n != 1:
        raise RuntimeError(f"Expected exactly one {what} line, found {n}")
    return content


def _set_define(content, d, flag, on):
    """tinySTM/Makefile line 'DEFINES += -<d><flag>' on or off; flag may carry a value
    ('CM=CM_SUICIDE', 'DESIGN=WRITE_BACK_ETL')."""
    return _set_line(content, r'DEFINES[ \t]*\+=[ \t]*-' + d + re.escape(flag), on,
                     f"'DEFINES += -{d}{flag}'")


def _toggle_define(content, flag, on):
    """Line-anchored toggle of the '-D<flag>' / '-U<flag>' pair in tinySTM/Makefile (on: -D
    active, -U commented). Anchoring avoids prefix collisions (e.g. SWITCH_STM vs
    SWITCH_STM_DEBUG_STATS)."""
    content = _set_define(content, 'D', flag, on)
    return _set_define(content, 'U', flag, not on)


def _toggle_stamp_flag(content, flag, on):
    """Toggle the CFLAGS line of Makefile.stm whose last token is -D<flag>. That is also the
    SWITCH_STM line, which carries the libaco/src include paths before -DSWITCH_STM."""
    return _set_line(content, r'CFLAGS[ \t]*\+=(?:[^\n#]*[ \t])?-D' + re.escape(flag), on,
                     f"CFLAGS line for {flag}")


def _use_cm(content, cm):
    """Enable 'DEFINES += -DCM=<cm>' and comment out the other CM line the scripts use."""
    other = 'CM_MODULAR' if cm == 'CM_SUICIDE' else 'CM_SUICIDE'
    content = _set_define(content, 'D', 'CM=' + cm, True)
    return _set_define(content, 'D', 'CM=' + other, False)


def _edit(path, fn):
    with open(path, 'r') as f:
        content = f.read()
    content = fn(content)
    with open(path, 'w') as f:
        f.write(content)


def set_flags(flags, on, stm_makefile='tinySTM/Makefile', stamp_makefile='stamp-master/common/Makefile.stm'):
    """Turn each flag on or off in both trees: the -D/-U pair in tinySTM/Makefile and the
    CFLAGS line of Makefile.stm. Both files are written only if every toggle succeeds."""
    flags = list(flags)
    if not flags:
        return
    with open(stm_makefile, 'r') as f:
        mk = f.read()
    with open(stamp_makefile, 'r') as f:
        stamp = f.read()
    for flag in flags:
        mk = _toggle_define(mk, flag, on)
        stamp = _toggle_stamp_flag(stamp, flag, on)
    with open(stm_makefile, 'w') as f:
        f.write(mk)
    with open(stamp_makefile, 'w') as f:
        f.write(stamp)


def set_stamp_epoch_gc(on, stamp_makefile='stamp-master/common/Makefile.stm'):
    """Toggle STAMP's '-DEPOCH_GC' line. libstm is always built with EPOCH_GC, which changes
    coroutine_t; policies >= 4 decide inside libstm, so STAMP must use the same layout.
    Policies 0-3 keep the published build (off)."""
    _edit(stamp_makefile, lambda c: _toggle_stamp_flag(c, 'EPOCH_GC', on))


def apply_extra_defines(flags, stm_makefile='tinySTM/Makefile', stamp_makefile='stamp-master/common/Makefile.stm'):
    """Enable instrumentation flags in both Makefiles (after a reset, before make)."""
    flags = list(flags or [])
    for flag in flags:
        if flag not in EXTRA_DEFINE_FLAGS:
            raise ValueError(f"Unknown extra define '{flag}', expected one of {EXTRA_DEFINE_FLAGS}")
    set_flags(flags, True, stm_makefile, stamp_makefile)


def enable_time_profile(stm_makefile='tinySTM/Makefile', stamp_makefile='stamp-master/common/Makefile.stm'):
    """SWITCH_STM_TIME_PROFILE on in both trees (simulate_*(TP=True), -time_profile, _TP)."""
    set_flags([TIME_PROFILE], True, stm_makefile, stamp_makefile)


def enable_switch_flags(ci, stm_makefile='tinySTM/Makefile', stamp_makefile='stamp-master/common/Makefile.stm'):
    """Turn on SWITCH_STM, CM_SUICIDE and (if ci) CONTENTION_INTENSITY in both Makefiles."""
    def stm(c):
        c = _use_cm(c, 'CM_SUICIDE')
        c = _toggle_define(c, 'SWITCH_STM', True)
        return _toggle_define(c, 'CONTENTION_INTENSITY', True) if ci else c

    def stamp(c):
        c = _toggle_stamp_flag(c, 'SWITCH_STM', True)
        return _toggle_stamp_flag(c, 'CONTENTION_INTENSITY', True) if ci else c

    _edit(stm_makefile, stm)
    _edit(stamp_makefile, stamp)


# Flags whose '-D'/'-U' pair the libstm reset turns off (-D commented, -U active).
STM_RESET_FLAGS = ['SWITCH_STM', 'CONTENTION_INTENSITY', TIME_PROFILE, 'CM_POLKA',
                   'SHRINK_ENABLE', 'ATS_ENABLE'] + EXTRA_DEFINE_FLAGS
# Makefile.stm lines the STAMP reset comments out. ATS_ENABLE and CM_POLKA have no STAMP line.
STAMP_RESET_FLAGS = ['SWITCH_STM', 'CONTENTION_INTENSITY', TIME_PROFILE,
                     'SHRINK_ENABLE'] + EXTRA_DEFINE_FLAGS + ['EPOCH_GC']


def reset_makefile_config_to_suicide(makefile_path='tinySTM/Makefile'):
    """Every toggled flag off. Both CM lines are left commented out, as the original reset did:
    CM then defaults to CM_SUICIDE (stm_internal.h '#ifndef CM'), and every simulate_*
    explicitly enables the CM it builds with. DESIGN lines are not touched."""
    def reset(c):
        for cm in ('CM_SUICIDE', 'CM_MODULAR'):
            c = _set_define(c, 'D', 'CM=' + cm, False)
        for flag in STM_RESET_FLAGS:
            c = _toggle_define(c, flag, False)
        return c
    _edit(makefile_path, reset)


def reset_makefile_stm_config_to_suicide(makefile_path='stamp-master/common/Makefile.stm'):
    def reset(c):
        for flag in STAMP_RESET_FLAGS:
            c = _toggle_stamp_flag(c, flag, False)
        return c
    _edit(makefile_path, reset)

# Mapping from schedule policy name to the SCHEDULE_POLICY case in tinySTM/src/switcher.h
SCHEDULE_POLICY_MAP = {
    'rnd': 0,  # random
    'seq': 1,  # sequential
    'laf': 2,  # less abort first
    'maf': 3,  # most abort first
    'rndpc': 4,  # random, switcher-side conflict precheck (switch_policy.c)
    'lafpc': 5,  # less abort first, switcher-side conflict precheck
    'lafb': 6,   # lafpc with bounded bypass (SWITCH_BYPASS_LIMIT)
    'lafpcw': 7,  # lafpc, random wait only when every candidate conflicts
    'lafpcn': 8,  # lafpc, no random wait (the control of lafpcw)
}

def set_schedule_policy(policy_id, param_path='tinySTM/include/param.h'):
    with open(param_path, 'r') as f:
        content = f.read()
    new_content, n = re.subn(r'^(\s*#\s*define\s+SCHEDULE_POLICY\s+)\d+',
                             lambda m: f"{m.group(1)}{policy_id}",
                             content, flags=re.MULTILINE)
    if n != 1:
        raise RuntimeError(f"Expected exactly one SCHEDULE_POLICY define in {param_path}, found {n}")
    with open(param_path, 'w') as f:
        f.write(new_content)

def set_max_cor(n, param_path='tinySTM/include/param.h'):
    with open(param_path, 'r') as f:
        content = f.read()
    new_content, k = re.subn(r'^(\s*#\s*define\s+MAX_COR_PER_THREAD\s+)\d+',
                             lambda m: f"{m.group(1)}{int(n)}",
                             content, flags=re.MULTILINE)
    if k != 1:
        raise RuntimeError(f"Expected exactly one MAX_COR_PER_THREAD define in {param_path}, found {k}")
    with open(param_path, 'w') as f:
        f.write(new_content)

# STAMP benchmark command lines (cwd stamp-master/, thread count appended after a space).
BENCHMARK_MAP = {
    "yada": "./yada/yada -a15 -i yada/inputs/ttimeu1000000.2 -t",
    "intruder": "./intruder/intruder -a10 -l128 -n262144 -s1 -t",
    "kmeans_low": "./kmeans/kmeans -m40 -n40 -t0.00001 -i kmeans/inputs/random-n65536-d32-c16.txt -p",
    "kmeans_high": "./kmeans/kmeans -m15 -n15 -t0.00001 -i kmeans/inputs/random-n65536-d32-c16.txt -p",
    "bayes": "./bayes/bayes -v32 -r4096 -n10 -p40 -i2 -e8 -s1 -t",
    "vacation_low": "./vacation/vacation -n2 -q90 -u98 -r1048576 -t4194304 -c",
    "vacation_high": "./vacation/vacation -n4 -q60 -u90 -r1048576 -t4194304 -c",
    "genome": "./genome/genome -g16384 -s64 -n16777216 -t",
    "labyrinth": "./labyrinth/labyrinth -i labyrinth/inputs/random-x512-y512-z7-n512.txt -t",
    "ssca2": "./ssca2/ssca2 -s20 -i1.0 -u1.0 -l3 -p3 -t",
    "txbench": "./txbench/txbench -r8 -w8 -s14 -z0 -T1000000 -t"
}

# The 10 STAMP benchmarks run when no -benchmark list is given, in this order.
DEFAULT_BENCHMARKS = ["yada", "intruder", "kmeans_low", "kmeans_high", "bayes",
                      "vacation_low", "vacation_high", "genome", "labyrinth", "ssca2"]

def run_tests(log_file="output.stm", threads=16, benchmarks=None, RSS=False):
    benchmark_map = BENCHMARK_MAP

    tests = []
    if benchmarks:
        for b in benchmarks:
            if b in benchmark_map:
                tests.append(benchmark_map[b])
            else:
                 print(f"Warning: Benchmark '{b}' not found.")
    else:
        tests = [benchmark_map[b] for b in DEFAULT_BENCHMARKS]

    for test in tests:
        timeout = 600
        print(f"Executing: {test} {threads}")
        with open(log_file, "a") as f:
            f.write(f"Executing: {test} {threads}\n")
        try:
            cmd = f"{test} {threads}"
            if RSS:
                cmd = f"/usr/bin/time -v {cmd}"
            process = subprocess.Popen(cmd, cwd="stamp-master/", shell=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, preexec_fn=os.setsid)
            stdout, _ = process.communicate(timeout=timeout)
            with open(log_file, "a") as f:
                f.write(stdout)
            print(stdout)
        except subprocess.TimeoutExpired:
            # Kill the entire process group
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
            
            # Wait for a short time to allow for graceful termination
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                # If the process is still running, force kill it and its children
                try:
                    parent = psutil.Process(process.pid)
                    for child in parent.children(recursive=True):
                        child.terminate()
                    parent.terminate()
                    gone, alive = psutil.wait_procs([parent] + parent.children(recursive=True), timeout=3)
                    for p in alive:
                        p.kill()
                except psutil.NoSuchProcess:
                    pass
            
            stdout, _ = process.communicate()  # Collect any remaining output
            with open(log_file, "a") as f:
                f.write(f"Timeout occurred after {timeout} seconds.\n")
                f.write(stdout)  # Write any output that was produced before the timeout
            print(f"Timeout occurred after {timeout} seconds.")
        except Exception as e:
            with open(log_file, "a") as f:
                f.write(f"An error occurred: {str(e)}\n")
            print(f"An error occurred: {str(e)}")
        finally:
            # Ensure all related processes are terminated
            try:
                parent = psutil.Process(process.pid)
                children = parent.children(recursive=True)
                for child in children:
                    child.terminate()
                parent.terminate()
                gone, alive = psutil.wait_procs([parent] + children, timeout=3)
                for p in alive:
                    p.kill()
            except psutil.NoSuchProcess:
                pass  # Process already terminated

    # After all tests, clean up any remaining zombie processes
    try:
        current_process = psutil.Process()
        children = current_process.children(recursive=True)
        for child in children:
            if child.status() == psutil.STATUS_ZOMBIE:
                child.wait()
    except psutil.NoSuchProcess:
        pass

def simulate_suicide(simulation_times=1, threads_list=[16], log_path="./log", TP=False, benchmarks=None, RSS=False, extra_defines=None):
    ###############SUICIDE###############
    print("###############SUICIDE###############")
    print("###############SUICIDE###############")
    print("###############SUICIDE###############")
    print("###############SUICIDE###############")
    print("###############SUICIDE###############")
    print("###############SUICIDE###############")
    print("###############SUICIDE###############")
    print("###############SUICIDE###############")
    print("###############SUICIDE###############")
    print("###############SUICIDE###############")
    #reset the configuration to suicide
    reset_makefile_config_to_suicide()
    reset_makefile_stm_config_to_suicide()

    # Explicitly enable CM_SUICIDE
    _edit('tinySTM/Makefile', lambda c: _use_cm(c, 'CM_SUICIDE'))

    # If TP is true, enable SWITCH_STM time profile in both trees
    if (TP == True):
        enable_time_profile()

    if extra_defines:
        apply_extra_defines(extra_defines)

    #Compile tinySTM
    subprocess.run(['make'],cwd='tinySTM')

    #Compile STAMP
    for directory in directories:
        subprocess.run(["make", "-f", f"Makefile.stm", "clean"], cwd=directory)
        subprocess.run(["make", "-f", f"Makefile.stm"], cwd=directory)

    #Run the test
    for i in range(simulation_times):
        for threads in threads_list:
            label = log_label('suicide', extra_defines=extra_defines)
            log_name = f"{label}_TP_{threads}.stm" if TP else f"{label}_{threads}.stm"
            log_file = os.path.join(log_path, log_name)
            run_tests(log_file=log_file, threads=threads, benchmarks=benchmarks, RSS=RSS)
        current_time = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S"], capture_output=True, text=True).stdout.strip()
        print(f"Done the iteration {i} - Current time: {current_time}")

    #Print current time
    current_time = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S"], capture_output=True, text=True).stdout.strip()
    print(f"Done all the iterations of suicide! - Current time: {current_time}")

def simulate_polka(simulation_times=1, threads_list=[16], log_path="./log", TP=False, benchmarks=None, RSS=False, extra_defines=None):
    ###############POLKA###############
    print("###############POLKA###############")
    print("###############POLKA###############")
    print("###############POLKA###############")
    print("###############POLKA###############")
    print("###############POLKA###############")
    print("###############POLKA###############")
    print("###############POLKA###############")
    print("###############POLKA###############")
    print("###############POLKA###############")
    print("###############POLKA###############")

    #reset the configuration to suicide
    reset_makefile_config_to_suicide()
    reset_makefile_stm_config_to_suicide()

    # Modify the configuration of tinySTM to POLKA (Polka requires CM_MODULAR and WRITE_BACK_ETL)
    def polka(c):
        # Set DESIGN to WRITE_BACK_ETL (required for CM_MODULAR)
        for design in ('WRITE_BACK_CTL', 'WRITE_THROUGH', 'MODULAR'):
            c = _set_define(c, 'D', 'DESIGN=' + design, False)
        c = _set_define(c, 'D', 'DESIGN=WRITE_BACK_ETL', True)
        # Enable CM_MODULAR and CM_POLKA
        c = _use_cm(c, 'CM_MODULAR')
        return _toggle_define(c, 'CM_POLKA', True)
    _edit('tinySTM/Makefile', polka)

    # If TP is true, enable SWITCH_STM time profile in both trees
    if (TP == True):
        enable_time_profile()

    if extra_defines:
        apply_extra_defines(extra_defines)

    #Compile tinySTM
    subprocess.run(['make'],cwd='tinySTM')

    #Compile STAMP
    for directory in directories:
        subprocess.run(["make", "-f", f"Makefile.stm", "clean"], cwd=directory)
        subprocess.run(["make", "-f", f"Makefile.stm"], cwd=directory)

    #Run the test
    for i in range(simulation_times):
        for threads in threads_list:
            label = log_label('polka', extra_defines=extra_defines)
            log_name = f"{label}_TP_{threads}.stm" if TP else f"{label}_{threads}.stm"
            log_file = os.path.join(log_path, log_name)
            run_tests(log_file=log_file, threads=threads, benchmarks=benchmarks, RSS=RSS)
        current_time = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S"], capture_output=True, text=True).stdout.strip()
        print(f"Done the iteration {i} - Current time: {current_time}")

    #Print current time
    current_time = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S"], capture_output=True, text=True).stdout.strip()
    print(f"Done all the iterations of polka! - Current time: {current_time}")

def simulate_ats(simulation_times=1, threads_list=[16], log_path="./log", TP=False, benchmarks=None, RSS=False, extra_defines=None):
    ###############ATS#################
    print("#################ATS#################")
    print("#################ATS#################")
    print("#################ATS#################")
    print("#################ATS#################")
    print("#################ATS#################")
    print("#################ATS#################")
    print("#################ATS#################")
    print("#################ATS#################")
    print("#################ATS#################")

    #reset the configuration to suicide
    reset_makefile_config_to_suicide()
    reset_makefile_stm_config_to_suicide()

    # Modify the configuration of tinySTM to ATS
    _edit('tinySTM/Makefile', lambda c: _toggle_define(_use_cm(c, 'CM_SUICIDE'), 'ATS_ENABLE', True))

    # If TP is true, enable SWITCH_STM time profile in both trees
    if (TP == True):
        enable_time_profile()

    if extra_defines:
        apply_extra_defines(extra_defines)

    #Compile tinySTM
    subprocess.run(['make'],cwd='tinySTM')

    #Compile STAMP
    for directory in directories:
        subprocess.run(["make", "-f", f"Makefile.stm", "clean"], cwd=directory)
        subprocess.run(["make", "-f", f"Makefile.stm"], cwd=directory)
    
    #Run the test
    for i in range(simulation_times):
        for threads in threads_list:
            label = log_label('ats', extra_defines=extra_defines)
            log_name = f"{label}_TP_{threads}.stm" if TP else f"{label}_{threads}.stm"
            log_file = os.path.join(log_path, log_name)
            run_tests(log_file=log_file, threads=threads, benchmarks=benchmarks, RSS=RSS)
        current_time = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S"], capture_output=True, text=True).stdout.strip()
        print(f"Done the iteration {i} - Current time: {current_time}")

    #Print current time
    current_time = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S"], capture_output=True, text=True).stdout.strip()
    print(f"Done all the iterations of ats! - Current time: {current_time}")


def simulate_shrink(simulation_times=1, threads_list=[16], log_path="./log", TP=False, benchmarks=None, RSS=False, extra_defines=None):
    ###############SHRINK###############
    print("###############SHRINK###############")
    print("###############SHRINK###############")
    print("###############SHRINK###############")
    print("###############SHRINK###############")
    print("###############SHRINK###############")
    print("###############SHRINK###############")
    print("###############SHRINK###############")
    print("###############SHRINK###############")
    print("###############SHRINK###############")
    print("###############SHRINK###############")

    #reset the configuration to suicide
    reset_makefile_config_to_suicide()
    reset_makefile_stm_config_to_suicide()

    # Modify the configuration of tinySTM to SHRINK
    _edit('tinySTM/Makefile', lambda c: _toggle_define(_use_cm(c, 'CM_SUICIDE'), 'SHRINK_ENABLE', True))

    # If TP is true, enable SWITCH_STM time profile in both trees
    if (TP == True):
        enable_time_profile()

    if extra_defines:
        apply_extra_defines(extra_defines)

    #Compile tinySTM
    subprocess.run(['make'],cwd='tinySTM')

    # Modify the configuration of STAMP to SHRINK
    _edit('stamp-master/common/Makefile.stm', lambda c: _toggle_stamp_flag(c, 'SHRINK_ENABLE', True))

    #Compile STAMP
    for directory in directories:
        subprocess.run(["make", "-f", f"Makefile.stm", "clean"], cwd=directory)
        subprocess.run(["make", "-f", f"Makefile.stm"], cwd=directory)

    #Run the test
    for i in range(simulation_times):
        for threads in threads_list:
            label = log_label('shrink', extra_defines=extra_defines)
            log_name = f"{label}_TP_{threads}.stm" if TP else f"{label}_{threads}.stm"
            log_file = os.path.join(log_path, log_name)
            run_tests(log_file=log_file, threads=threads, benchmarks=benchmarks, RSS=RSS)
        current_time = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S"], capture_output=True, text=True).stdout.strip()
        print(f"Done the iteration {i} - Current time: {current_time}")

    #Print current time
    current_time = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S"], capture_output=True, text=True).stdout.strip()
    print(f"Done all the iterations of shrink! - Current time: {current_time}")

    # Undo the modification of configuration of STAMP
    _edit('stamp-master/common/Makefile.stm', lambda c: _toggle_stamp_flag(c, 'SHRINK_ENABLE', False))

def simulate_switch_stm(simulation_times=1, threads_list=[16], schedule_policy='seq', CI=True, TP=False, PROFILE=False, log_path="./log", benchmarks=None, RSS=False, extra_defines=None, cmax=None):
    ###############SWITCH_STM###############
    print("###############SWITCH_STM###############")
    print("###############SWITCH_STM###############")
    print("###############SWITCH_STM###############")
    print("###############SWITCH_STM###############")
    print("###############SWITCH_STM###############")
    print("###############SWITCH_STM###############")
    print("###############SWITCH_STM###############")
    print("###############SWITCH_STM###############")
    print("###############SWITCH_STM###############")
    print("###############SWITCH_STM###############")

    #reset the configuration to suicide
    reset_makefile_config_to_suicide()
    reset_makefile_stm_config_to_suicide()
    
    # Enable SWITCH_STM (and CI) in both tinySTM and STAMP Makefiles
    enable_switch_flags(CI)

    # set the schedule policy
    # Rewrite SCHEDULE_POLICY in param.h with a regex so it is set correctly
    # regardless of the value currently in the file.
    # To add a new strategy: add a `case N:` to switcher_decide() in
    # tinySTM/src/switcher.h and add 'your_policy': N to SCHEDULE_POLICY_MAP.
    if schedule_policy in SCHEDULE_POLICY_MAP:
        set_schedule_policy(SCHEDULE_POLICY_MAP[schedule_policy])
        # Policies >= 4 decide inside libstm: STAMP needs libstm's coroutine_t layout.
        set_stamp_epoch_gc(SCHEDULE_POLICY_MAP[schedule_policy] >= 4)
    else:
        print(f"Unknown schedule policy '{schedule_policy}', the simulation might not be correct!!!")
 
    if cmax is not None:
        set_max_cor(cmax)

    # If TP is true, enable SWITCH_STM time profile in both trees
    if (TP == True):
        enable_time_profile()

    # If PROFILE is true, enable SWITCH_STM_METRIC_PROFILE (PSCR counters) in both trees
    if (PROFILE == True):
        set_flags([METRIC_PROFILE], True)

    if extra_defines:
        apply_extra_defines(extra_defines)

    #Compile tinySTM
    subprocess.run(['make', 'clean'],cwd='tinySTM')
    subprocess.run(['make'],cwd='tinySTM')

    #Compile STAMP
    for directory in directories:
        subprocess.run(["make", "-f", f"Makefile.stm", "clean"], cwd=directory)
        subprocess.run(["make", "-f", f"Makefile.stm"], cwd=directory)

    #specify log name
    if (schedule_policy == 'rnd' and CI == False):
        switch_log_name = 'switch_rnd'
    elif (schedule_policy == 'rnd' and CI == True):
        switch_log_name = 'switch_rnd_CI'
    elif (schedule_policy == 'seq' and CI == False):
        switch_log_name = 'switch_seq'
    elif (schedule_policy == 'seq' and CI == True):
        switch_log_name = 'switch_seq_CI'
    elif (schedule_policy == 'laf' and CI == False):
        switch_log_name = 'switch_laf'
    elif (schedule_policy == 'laf' and CI == True):
        switch_log_name = 'switch_laf_CI'
    elif (schedule_policy == 'maf' and CI == False):
        switch_log_name = 'switch_maf'
    elif (schedule_policy == 'maf' and CI == True):
        switch_log_name = 'switch_maf_CI'
    elif schedule_policy in ('rndpc', 'lafpc', 'lafb', 'lafpcw', 'lafpcn'):
        switch_log_name = f'switch_{schedule_policy}' + ('_CI' if CI else '')
    else:
        switch_log_name = 'some_wierd_switch_mode'
    switch_log_name = log_label(switch_log_name, cmax, extra_defines)

    if PROFILE:
        switch_log_name += '_Profile'
 
    #Run the test
    for i in range(simulation_times):
        for threads in threads_list:
            log_file = os.path.join(log_path, f"{switch_log_name}_{threads}.stm")
            run_tests(log_file=log_file, threads=threads, benchmarks=benchmarks, RSS=RSS)
        current_time = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S"], capture_output=True, text=True).stdout.strip()
        print(f"Done the iteration {i} - Current time: {current_time}")

    #Print current time
    current_time = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S"], capture_output=True, text=True).stdout.strip()
    print(f"Done all the iterations of {switch_log_name}! - Current time: {current_time}")

    if (PROFILE == True):
        set_flags([METRIC_PROFILE], False)

    # Undo the modification of configuration of STAMP
    set_stamp_epoch_gc(False)
    _edit('stamp-master/common/Makefile.stm', lambda c: _toggle_stamp_flag(c, 'SWITCH_STM', False))

    # If CI is true , reset the flag of CI
    if (CI == True):
        _edit('stamp-master/common/Makefile.stm', lambda c: _toggle_stamp_flag(c, 'CONTENTION_INTENSITY', False))