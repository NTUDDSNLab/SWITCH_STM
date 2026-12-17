/*
 * File: stm_config.c
 * Description: Prints one provenance line describing the compile-time
 *              configuration of the library (record prefix "CONFIG:").
 */

#include <stdio.h>
#include "stm_internal.h"

#if DESIGN == WRITE_BACK_ETL
# define CFG_DESIGN "WBETL"
#elif DESIGN == WRITE_BACK_CTL
# define CFG_DESIGN "WBCTL"
#elif DESIGN == WRITE_THROUGH
# define CFG_DESIGN "WT"
#else
# define CFG_DESIGN "MODULAR"
#endif

#if CM == CM_SUICIDE
# define CFG_CM "SUICIDE"
#elif CM == CM_DELAY
# define CFG_CM "DELAY"
#elif CM == CM_BACKOFF
# define CFG_CM "BACKOFF"
#else
# define CFG_CM "MODULAR"
#endif

#ifdef SWITCH_STM
# define CFG_SWITCH "1"
# define CFG_POLICY_STR1(x) #x
# define CFG_POLICY_STR(x) CFG_POLICY_STR1(x)
# define CFG_POLICY CFG_POLICY_STR(SCHEDULE_POLICY)
# define CFG_CMAX CFG_POLICY_STR(MAX_COR_PER_THREAD)
#else
# define CFG_SWITCH "0"
# define CFG_POLICY "-"
# define CFG_CMAX "-"
#endif

#ifdef CONTENTION_INTENSITY
# define CFG_CI "1"
#else
# define CFG_CI "0"
#endif
#ifdef CM_POLKA
# define CFG_POLKA "1"
#else
# define CFG_POLKA "0"
#endif
#ifdef SHRINK_ENABLE
# define CFG_SHRINK "1"
#else
# define CFG_SHRINK "0"
#endif
#ifdef ATS_ENABLE
# define CFG_ATS "1"
#else
# define CFG_ATS "0"
#endif
#ifdef STM_LATENCY_PROFILE
# define CFG_LAT "1"
#else
# define CFG_LAT "0"
#endif
#ifdef STM_THROUGHPUT_SAMPLE
# define CFG_TS "1"
#else
# define CFG_TS "0"
#endif
#ifdef SWITCH_STM_DEBUG_STATS
# define CFG_SWDBG "1"
#else
# define CFG_SWDBG "0"
#endif
#ifdef SWITCH_STM_TIME_PROFILE
# define CFG_TP "1"
#else
# define CFG_TP "0"
#endif
#ifdef SWITCH_STM_METRIC_PROFILE
# define CFG_MP "1"
#else
# define CFG_MP "0"
#endif
#ifdef SWITCH_STM_COST_PROFILE
# define CFG_SWC "1"
#else
# define CFG_SWC "0"
#endif
#ifdef SWITCH_STM_FULL_CTX
# define CFG_FC "1"
#else
# define CFG_FC "0"
#endif

void stm_print_config(void)
{
  printf("CONFIG: SWITCH_STM=" CFG_SWITCH " POLICY=" CFG_POLICY " CMAX=" CFG_CMAX
         " CI=" CFG_CI " CM=" CFG_CM " POLKA=" CFG_POLKA " SHRINK=" CFG_SHRINK
         " ATS=" CFG_ATS " DESIGN=" CFG_DESIGN " LAT=" CFG_LAT " TS=" CFG_TS
         " SWDBG=" CFG_SWDBG " TP=" CFG_TP " MP=" CFG_MP " SWC=" CFG_SWC " FC=" CFG_FC "\n");
  fflush(stdout);
}
