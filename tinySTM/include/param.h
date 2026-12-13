#ifndef _PARAM_H_
#define _PARAM_H_

#ifdef CONTENTION_INTENSITY
# define ci_alpha                           0.5 /* TODO: hyper-parameter of alpha */
# define CI_THRESHOLD                       0.5 /* FIXME: Find a proper */
#endif /* CONTENTION_INTENSITY */

#ifdef SWITCH_STM
# ifndef MAX_COR_PER_THREAD
#  define MAX_COR_PER_THREAD                5     /* Maximum coroutine per thread */
# endif /* MAX_COR_PER_THREAD */
# ifndef SWITCH_BYPASS_LIMIT
#  define SWITCH_BYPASS_LIMIT               (2 * MAX_COR_PER_THREAD) /* Bypass limit of the lafb policy */
# endif /* SWITCH_BYPASS_LIMIT */
#endif /* SWITCH_STM */

/* Scheduling Policy 0: randomo select, 1: sequence 2: less abort first 3: most abort first
 * 4: rndpc 5: lafpc 6: lafb 7: lafpcw 8: lafpcn (switch_policy.c) */
#ifndef SCHEDULE_POLICY
# define SCHEDULE_POLICY                    3
#endif /* SCHEDULE_POLICY */

#endif /* _PARAM_H_ */
