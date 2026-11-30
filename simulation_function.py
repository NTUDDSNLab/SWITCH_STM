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

EXTRA_DEFINE_FLAGS = ['STM_LATENCY_PROFILE', 'STM_THROUGHPUT_SAMPLE', 'SWITCH_STM_DEBUG_STATS']

def _toggle_define(content, flag, on):
    """Line-anchored toggle of the '-D<flag>' / '-U<flag>' pair in tinySTM/Makefile.
    Anchoring avoids prefix collisions (e.g. SWITCH_STM vs SWITCH_STM_DEBUG_STATS)."""
    for d, active in (('D', on), ('U', not on)):
        pat = r'^(?:#[ \t]*)*DEFINES[ \t]*\+=[ \t]*-' + d + re.escape(flag) + r'[ \t]*$'
        new = ('' if active else '# ') + f'DEFINES += -{d}{flag}'
        content, n = re.subn(pat, new, content, flags=re.MULTILINE)
        if n != 1:
            raise RuntimeError(f"Expected exactly one '-{d}{flag}' line, found {n}")
    return content

def _toggle_stamp_flag(content, flag, on):
    pat = r'^(?:#[ \t]*)*CFLAGS[ \t]*\+=[ \t]*-D' + re.escape(flag) + r'[ \t]*$'
    new = ('' if on else '# ') + f'CFLAGS   += -D{flag}'
    content, n = re.subn(pat, new, content, flags=re.MULTILINE)
    if n != 1:
        raise RuntimeError(f"Expected exactly one CFLAGS line for {flag}, found {n}")
    return content

def _set_extra_defines_off(makefile_path):
    with open(makefile_path, 'r') as f:
        content = f.read()
    for flag in EXTRA_DEFINE_FLAGS:
        content = _toggle_define(content, flag, False)
    with open(makefile_path, 'w') as f:
        f.write(content)

def _set_extra_stamp_flags_off(makefile_path):
    with open(makefile_path, 'r') as f:
        content = f.read()
    for flag in EXTRA_DEFINE_FLAGS:
        content = _toggle_stamp_flag(content, flag, False)
    with open(makefile_path, 'w') as f:
        f.write(content)

def set_stamp_epoch_gc(on, stamp_makefile='stamp-master/common/Makefile.stm'):
    """Toggle STAMP's '-DEPOCH_GC' line. libstm is always built with EPOCH_GC, which changes
    coroutine_t; policies >= 4 decide inside libstm, so STAMP must use the same layout.
    Policies 0-3 keep the published build (off)."""
    with open(stamp_makefile, 'r') as f:
        content = f.read()
    content = _toggle_stamp_flag(content, 'EPOCH_GC', on)
    with open(stamp_makefile, 'w') as f:
        f.write(content)

def apply_extra_defines(flags, stm_makefile='tinySTM/Makefile', stamp_makefile='stamp-master/common/Makefile.stm'):
    """Enable instrumentation flags in both Makefiles (after a reset, before make)."""
    flags = list(flags or [])
    for flag in flags:
        if flag not in EXTRA_DEFINE_FLAGS:
            raise ValueError(f"Unknown extra define '{flag}', expected one of {EXTRA_DEFINE_FLAGS}")
    if not flags:
        return
    with open(stm_makefile, 'r') as f:
        mk = f.read()
    with open(stamp_makefile, 'r') as f:
        stamp = f.read()
    for flag in flags:
        mk = _toggle_define(mk, flag, True)
        stamp = _toggle_stamp_flag(stamp, flag, True)
    with open(stm_makefile, 'w') as f:
        f.write(mk)
    with open(stamp_makefile, 'w') as f:
        f.write(stamp)

def enable_switch_flags(ci, stm_makefile='tinySTM/Makefile', stamp_makefile='stamp-master/common/Makefile.stm'):
    """Turn on SWITCH_STM, CM_SUICIDE and (if ci) CONTENTION_INTENSITY in both Makefiles."""
    with open(stm_makefile, 'r') as f:
        makefile_content = f.read()
    modified = makefile_content.replace('# DEFINES += -DCM=CM_SUICIDE','DEFINES += -DCM=CM_SUICIDE') \
                               .replace('DEFINES += -DCM=CM_MODULAR','# DEFINES += -DCM=CM_MODULAR')
    modified = _toggle_define(modified, 'SWITCH_STM', True)
    if ci:
        modified = modified.replace('# DEFINES += -DCONTENTION_INTENSITY','DEFINES += -DCONTENTION_INTENSITY') \
                           .replace('DEFINES += -UCONTENTION_INTENSITY','# DEFINES += -UCONTENTION_INTENSITY')
    with open(stm_makefile, 'w') as f:
        f.write(modified)

    with open(stamp_makefile, 'r') as f:
        makefile_content = f.read()
    modified = makefile_content.replace('# CFLAGS   += -I$(STM)/libaco -I$(STM)/src -I$(STM)/src/atomic_ops -DSWITCH_STM','CFLAGS   += -I$(STM)/libaco -I$(STM)/src -I$(STM)/src/atomic_ops -DSWITCH_STM')
    if ci:
        modified = modified.replace('# CFLAGS   += -DCONTENTION_INTENSITY','CFLAGS   += -DCONTENTION_INTENSITY')
    with open(stamp_makefile, 'w') as f:
        f.write(modified)

def reset_makefile_config_to_suicide(makefile_path='tinySTM/Makefile'):
    with open(makefile_path, 'r') as f:
        makefile_content = f.read()
    modified_makefile_content = makefile_content.replace('# DEFINES += -DCM=CM_SUICIDE','DEFINES += -DCM=CM_SUICIDE') \
                                                .replace('# DEFINES += -DCM=CM_MODULAR','DEFINES += -DCM=CM_MODULAR') \
                                                .replace('# DEFINES += -DSWITCH_STM','DEFINES += -DSWITCH_STM') \
                                                .replace('# DEFINES += -USWITCH_STM','DEFINES += -USWITCH_STM') \
                                                .replace('# DEFINES += -DCONTENTION_INTENSITY','DEFINES += -DCONTENTION_INTENSITY') \
                                                .replace('# DEFINES += -UCONTENTION_INTENSITY','DEFINES += -UCONTENTION_INTENSITY') \
                                                .replace('# DEFINES += -DCM_POLKA','DEFINES += -DCM_POLKA') \
                                                .replace('# DEFINES += -UCM_POLKA','DEFINES += -UCM_POLKA') \
                                                .replace('# DEFINES += -DSHRINK_ENABLE','DEFINES += -DSHRINK_ENABLE') \
                                                .replace('# DEFINES += -USHRINK_ENABLE','DEFINES += -USHRINK_ENABLE') \
                                                .replace('# DEFINES += -DATS_ENABLE','DEFINES += -DATS_ENABLE') \
                                                .replace('# DEFINES += -UATS_ENABLE','DEFINES += -UATS_ENABLE')
    with open(makefile_path, 'w') as f:
        f.write(modified_makefile_content)

    with open(makefile_path, 'r') as f:
        makefile_content = f.read()
    modified_makefile_content = makefile_content.replace('DEFINES += -DCM=CM_SUICIDE','# DEFINES += -DCM=CM_SUICIDE') \
                                                .replace('DEFINES += -DCM=CM_MODULAR','# DEFINES += -DCM=CM_MODULAR') \
                                                .replace('DEFINES += -DSWITCH_STM','# DEFINES += -DSWITCH_STM') \
                                                .replace('DEFINES += -DCONTENTION_INTENSITY','# DEFINES += -DCONTENTION_INTENSITY') \
                                                .replace('DEFINES += -DCM_POLKA','# DEFINES += -DCM_POLKA') \
                                                .replace('DEFINES += -DSHRINK_ENABLE','# DEFINES += -DSHRINK_ENABLE') \
                                                .replace('DEFINES += -DATS_ENABLE','# DEFINES += -DATS_ENABLE')
    with open(makefile_path, 'w') as f:
        f.write(modified_makefile_content)
    _set_extra_defines_off(makefile_path)

def reset_makefile_stm_config_to_suicide(makefile_path='stamp-master/common/Makefile.stm'):
    with open(makefile_path, 'r') as f:
        makefile_content = f.read()
    modified_makefile_content = makefile_content.replace('# CFLAGS   += -I$(STM)/libaco -I$(STM)/src -I$(STM)/src/atomic_ops -DSWITCH_STM','CFLAGS   += -I$(STM)/libaco -I$(STM)/src -I$(STM)/src/atomic_ops -DSWITCH_STM') \
                                                .replace('# CFLAGS   += -DCONTENTION_INTENSITY','CFLAGS   += -DCONTENTION_INTENSITY') \
                                                .replace('# CFLAGS	 += -DSWITCH_STM_TIME_PROFILE','CFLAGS	 += -DSWITCH_STM_TIME_PROFILE') \
                                                .replace('# CFLAGS   += -DSHRINK_ENABLE','CFLAGS   += -DSHRINK_ENABLE') \
                                                .replace('# CFLAGS   += -DATS_ENABLE','CFLAGS   += -DATS_ENABLE')
    with open(makefile_path, 'w') as f:
        f.write(modified_makefile_content)

    with open(makefile_path, 'r') as f:
        makefile_content = f.read()
    modified_makefile_content = makefile_content.replace('CFLAGS   += -I$(STM)/libaco -I$(STM)/src -I$(STM)/src/atomic_ops -DSWITCH_STM','# CFLAGS   += -I$(STM)/libaco -I$(STM)/src -I$(STM)/src/atomic_ops -DSWITCH_STM') \
                                                .replace('CFLAGS   += -DCONTENTION_INTENSITY','# CFLAGS   += -DCONTENTION_INTENSITY') \
                                                .replace('CFLAGS	 += -DSWITCH_STM_TIME_PROFILE','# CFLAGS	 += -DSWITCH_STM_TIME_PROFILE') \
                                                .replace('CFLAGS   += -DSHRINK_ENABLE','# CFLAGS   += -DSHRINK_ENABLE') \
                                                .replace('CFLAGS   += -DATS_ENABLE','# CFLAGS   += -DATS_ENABLE')
    with open(makefile_path, 'w') as f:
        f.write(modified_makefile_content)
    _set_extra_stamp_flags_off(makefile_path)
    set_stamp_epoch_gc(False, makefile_path)

# Mapping from schedule policy name to the SCHEDULE_POLICY case in tinySTM/src/switcher.h
SCHEDULE_POLICY_MAP = {
    'rnd': 0,  # random
    'seq': 1,  # sequential
    'laf': 2,  # less abort first
    'maf': 3,  # most abort first
    'rndpc': 4,  # random, switcher-side conflict precheck (switch_policy.c)
    'lafpc': 5,  # less abort first, switcher-side conflict precheck
    'lafb': 6,   # lafpc with bounded bypass (SWITCH_BYPASS_LIMIT)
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

def run_tests(log_file="output.stm", threads=16, benchmarks=None, RSS=False):
    benchmark_map = {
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

    tests = []
    if benchmarks:
        for b in benchmarks:
            if b in benchmark_map:
                tests.append(benchmark_map[b])
            else:
                 print(f"Warning: Benchmark '{b}' not found.")
    else:
        tests = [
            benchmark_map["yada"],
            benchmark_map["intruder"],
            benchmark_map["kmeans_low"],
            benchmark_map["kmeans_high"],
            benchmark_map["bayes"],
            benchmark_map["vacation_low"],
            benchmark_map["vacation_high"],
            benchmark_map["genome"],
            benchmark_map["labyrinth"],
            benchmark_map["ssca2"]
        ]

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
    with open('tinySTM/Makefile', 'r') as f:
        makefile_content = f.read()
    modified_makefile_content = makefile_content.replace('# DEFINES += -DCM=CM_SUICIDE','DEFINES += -DCM=CM_SUICIDE') \
                                                .replace('DEFINES += -DCM=CM_MODULAR','# DEFINES += -DCM=CM_MODULAR')
    with open('tinySTM/Makefile', 'w') as f:
        f.write(modified_makefile_content)

    # If TP is true ,emable SWITCH_STM time profile
    if (TP == True):
        with open('tinySTM/Makefile', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-DSWITCH_STM_TIME_PROFILE', 'DEFINES += -DSWITCH_STM_TIME_PROFILE', makefile_content, flags=re.MULTILINE)
        modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-USWITCH_STM_TIME_PROFILE', '# DEFINES += -USWITCH_STM_TIME_PROFILE', modified_makefile_content, flags=re.MULTILINE)
        with open('tinySTM/Makefile', 'w') as f:
            f.write(modified_makefile_content)

        with open('stamp-master/common/Makefile.stm', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = makefile_content.replace('# CFLAGS	 += -DSWITCH_STM_TIME_PROFILE','CFLAGS	 += -DSWITCH_STM_TIME_PROFILE')
        with open('stamp-master/common/Makefile.stm', 'w') as f:
            f.write(modified_makefile_content)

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
            log_name = f"suicide_{threads}.stm"
            if TP:
                log_name = f"suicide_TP_{threads}.stm"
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
    with open('tinySTM/Makefile', 'r') as f:
        makefile_content = f.read()
    # Set DESIGN to WRITE_BACK_ETL (required for CM_MODULAR)
    modified_makefile_content = makefile_content.replace('DEFINES += -DDESIGN=WRITE_BACK_CTL','# DEFINES += -DDESIGN=WRITE_BACK_CTL') \
                                                .replace('DEFINES += -DDESIGN=WRITE_THROUGH','# DEFINES += -DDESIGN=WRITE_THROUGH') \
                                                .replace('DEFINES += -DDESIGN=MODULAR','# DEFINES += -DDESIGN=MODULAR') \
                                                .replace('# DEFINES += -DDESIGN=WRITE_BACK_ETL','DEFINES += -DDESIGN=WRITE_BACK_ETL')
    # Enable CM_MODULAR and CM_POLKA
    modified_makefile_content = modified_makefile_content.replace('# DEFINES += -DCM=CM_MODULAR','DEFINES += -DCM=CM_MODULAR') \
                                                .replace('DEFINES += -DCM=CM_SUICIDE','# DEFINES += -DCM=CM_SUICIDE') \
                                                .replace('# DEFINES += -DCM_POLKA','DEFINES += -DCM_POLKA') \
                                                .replace('DEFINES += -UCM_POLKA','# DEFINES += -UCM_POLKA')
    with open('tinySTM/Makefile', 'w') as f:
        f.write(modified_makefile_content)

    # If TP is true ,emable SWITCH_STM time profile
    if (TP == True):
        with open('tinySTM/Makefile', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-DSWITCH_STM_TIME_PROFILE', 'DEFINES += -DSWITCH_STM_TIME_PROFILE', makefile_content, flags=re.MULTILINE)
        modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-USWITCH_STM_TIME_PROFILE', '# DEFINES += -USWITCH_STM_TIME_PROFILE', modified_makefile_content, flags=re.MULTILINE)
        with open('tinySTM/Makefile', 'w') as f:
            f.write(modified_makefile_content)

        with open('stamp-master/common/Makefile.stm', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = makefile_content.replace('# CFLAGS	 += -DSWITCH_STM_TIME_PROFILE','CFLAGS	 += -DSWITCH_STM_TIME_PROFILE')
        with open('stamp-master/common/Makefile.stm', 'w') as f:
            f.write(modified_makefile_content)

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
            log_name = f"polka_{threads}.stm"
            if TP:
                log_name = f"polka_TP_{threads}.stm"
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
    with open('tinySTM/Makefile', 'r') as f:
        makefile_content = f.read()
    modified_makefile_content = makefile_content.replace('# DEFINES += -DCM=CM_SUICIDE','DEFINES += -DCM=CM_SUICIDE') \
                                                .replace('DEFINES += -DCM=CM_MODULAR','# DEFINES += -DCM=CM_MODULAR') \
                                                .replace('# DEFINES += -DATS_ENABLE','DEFINES += -DATS_ENABLE') \
                                                .replace('DEFINES += -UATS_ENABLE','# DEFINES += -UATS_ENABLE')
    with open('tinySTM/Makefile', 'w') as f:
        f.write(modified_makefile_content)

    # If TP is true ,emable SWITCH_STM time profile
    if (TP == True):
        with open('tinySTM/Makefile', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-DSWITCH_STM_TIME_PROFILE', 'DEFINES += -DSWITCH_STM_TIME_PROFILE', makefile_content, flags=re.MULTILINE)
        modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-USWITCH_STM_TIME_PROFILE', '# DEFINES += -USWITCH_STM_TIME_PROFILE', modified_makefile_content, flags=re.MULTILINE)
        with open('tinySTM/Makefile', 'w') as f:
            f.write(modified_makefile_content)

        with open('stamp-master/common/Makefile.stm', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = makefile_content.replace('# CFLAGS	 += -DSWITCH_STM_TIME_PROFILE','CFLAGS	 += -DSWITCH_STM_TIME_PROFILE')
        with open('stamp-master/common/Makefile.stm', 'w') as f:
            f.write(modified_makefile_content)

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
            log_name = f"ats_{threads}.stm"
            if TP:
                log_name = f"ats_TP_{threads}.stm"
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
    with open('tinySTM/Makefile', 'r') as f:
        makefile_content = f.read()
    modified_makefile_content = makefile_content.replace('# DEFINES += -DCM=CM_SUICIDE','DEFINES += -DCM=CM_SUICIDE') \
                                                .replace('DEFINES += -DCM=CM_MODULAR','# DEFINES += -DCM=CM_MODULAR') \
                                                .replace('# DEFINES += -DSHRINK_ENABLE','DEFINES += -DSHRINK_ENABLE') \
                                                .replace('DEFINES += -USHRINK_ENABLE','# DEFINES += -USHRINK_ENABLE')
    with open('tinySTM/Makefile', 'w') as f:
        f.write(modified_makefile_content)

    # If TP is true ,emable SWITCH_STM time profile
    if (TP == True):
        with open('tinySTM/Makefile', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-DSWITCH_STM_TIME_PROFILE', 'DEFINES += -DSWITCH_STM_TIME_PROFILE', makefile_content, flags=re.MULTILINE)
        modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-USWITCH_STM_TIME_PROFILE', '# DEFINES += -USWITCH_STM_TIME_PROFILE', modified_makefile_content, flags=re.MULTILINE)
        with open('tinySTM/Makefile', 'w') as f:
            f.write(modified_makefile_content)

        with open('stamp-master/common/Makefile.stm', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = makefile_content.replace('# CFLAGS	 += -DSWITCH_STM_TIME_PROFILE','CFLAGS	 += -DSWITCH_STM_TIME_PROFILE')
        with open('stamp-master/common/Makefile.stm', 'w') as f:
            f.write(modified_makefile_content)

    if extra_defines:
        apply_extra_defines(extra_defines)

    #Compile tinySTM
    subprocess.run(['make'],cwd='tinySTM')

    # Modify the configuration of STAMP to SHRINK
    with open('stamp-master/common/Makefile.stm', 'r') as f:
        makefile_content = f.read()
    modified_makefile_content = makefile_content.replace('# CFLAGS   += -DSHRINK_ENABLE','CFLAGS   += -DSHRINK_ENABLE')
    with open('stamp-master/common/Makefile.stm', 'w') as f:
        f.write(modified_makefile_content)

    #Compile STAMP
    for directory in directories:
        subprocess.run(["make", "-f", f"Makefile.stm", "clean"], cwd=directory)
        subprocess.run(["make", "-f", f"Makefile.stm"], cwd=directory)

    #Run the test
    for i in range(simulation_times):
        for threads in threads_list:
            log_name = f"shrink_{threads}.stm"
            if TP:
                log_name = f"shrink_TP_{threads}.stm"
            log_file = os.path.join(log_path, log_name)
            run_tests(log_file=log_file, threads=threads, benchmarks=benchmarks, RSS=RSS)
        current_time = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S"], capture_output=True, text=True).stdout.strip()
        print(f"Done the iteration {i} - Current time: {current_time}")

    #Print current time
    current_time = subprocess.run(["date", "+%Y-%m-%d %H:%M:%S"], capture_output=True, text=True).stdout.strip()
    print(f"Done all the iterations of shrink! - Current time: {current_time}")

    # Undo the modification of configuration of STAMP
    with open('stamp-master/common/Makefile.stm', 'r') as f:
        makefile_content = f.read()
    modified_makefile_content = makefile_content.replace('CFLAGS   += -DSHRINK_ENABLE','# CFLAGS   += -DSHRINK_ENABLE')
    with open('stamp-master/common/Makefile.stm', 'w') as f:
        f.write(modified_makefile_content)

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

    # If TP is true ,emable SWITCH_STM time profile
    if (TP == True):
        with open('tinySTM/Makefile', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-DSWITCH_STM_TIME_PROFILE', 'DEFINES += -DSWITCH_STM_TIME_PROFILE', makefile_content, flags=re.MULTILINE)
        modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-USWITCH_STM_TIME_PROFILE', '# DEFINES += -USWITCH_STM_TIME_PROFILE', modified_makefile_content, flags=re.MULTILINE)
        with open('tinySTM/Makefile', 'w') as f:
            f.write(modified_makefile_content)

        with open('stamp-master/common/Makefile.stm', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = makefile_content.replace('# CFLAGS	 += -DSWITCH_STM_TIME_PROFILE','CFLAGS	 += -DSWITCH_STM_TIME_PROFILE')
        with open('stamp-master/common/Makefile.stm', 'w') as f:
            f.write(modified_makefile_content)

    # If PROFILE is true, enable SWITCH_STM_METRIC_PROFILE
    if (PROFILE == True):
        with open('tinySTM/Makefile', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-DSWITCH_STM_METRIC_PROFILE', 'DEFINES += -DSWITCH_STM_METRIC_PROFILE', makefile_content, flags=re.MULTILINE)
        modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-USWITCH_STM_METRIC_PROFILE', '# DEFINES += -USWITCH_STM_METRIC_PROFILE', modified_makefile_content, flags=re.MULTILINE)
        with open('tinySTM/Makefile', 'w') as f:
            f.write(modified_makefile_content)

        with open('stamp-master/common/Makefile.stm', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = makefile_content.replace('# CFLAGS	 += -DSWITCH_STM_METRIC_PROFILE','CFLAGS	 += -DSWITCH_STM_METRIC_PROFILE')
        with open('stamp-master/common/Makefile.stm', 'w') as f:
            f.write(modified_makefile_content)

            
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
    elif schedule_policy in ('rndpc', 'lafpc', 'lafb'):
        switch_log_name = f'switch_{schedule_policy}' + ('_CI' if CI else '')
    else:
        switch_log_name = 'some_wierd_switch_mode'
    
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
         with open('tinySTM/Makefile', 'r') as f:
            makefile_content = f.read()
            # Disable definition
         modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-DSWITCH_STM_METRIC_PROFILE', '# DEFINES += -DSWITCH_STM_METRIC_PROFILE', makefile_content, flags=re.MULTILINE)
         modified_makefile_content = re.sub(r'^\s*#?\s*DEFINES\s*\+=\s*-USWITCH_STM_METRIC_PROFILE', 'DEFINES += -USWITCH_STM_METRIC_PROFILE', modified_makefile_content, flags=re.MULTILINE)
         with open('tinySTM/Makefile', 'w') as f:
            f.write(modified_makefile_content)

         with open('stamp-master/common/Makefile.stm', 'r') as f:
            makefile_content = f.read()
         modified_makefile_content = makefile_content.replace('CFLAGS	 += -DSWITCH_STM_METRIC_PROFILE', '# CFLAGS	 += -DSWITCH_STM_METRIC_PROFILE')
         with open('stamp-master/common/Makefile.stm', 'w') as f:
            f.write(modified_makefile_content)

    # Undo the modification of configuration of STAMP
    set_stamp_epoch_gc(False)
    with open('stamp-master/common/Makefile.stm', 'r') as f:
        makefile_content = f.read()
    modified_makefile_content = makefile_content.replace('CFLAGS   += -I$(STM)/libaco -I$(STM)/src -I$(STM)/src/atomic_ops -DSWITCH_STM','# CFLAGS   += -I$(STM)/libaco -I$(STM)/src -I$(STM)/src/atomic_ops -DSWITCH_STM')
    with open('stamp-master/common/Makefile.stm', 'w') as f:
        f.write(modified_makefile_content)

    # If CI is true , reset the flag of CI
    if (CI == True):
        with open('stamp-master/common/Makefile.stm', 'r') as f:
            makefile_content = f.read()
        modified_makefile_content = makefile_content.replace('CFLAGS   += -DCONTENTION_INTENSITY','# CFLAGS   += -DCONTENTION_INTENSITY')
        with open('stamp-master/common/Makefile.stm', 'w') as f:
            f.write(modified_makefile_content)