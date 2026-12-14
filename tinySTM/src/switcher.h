#ifndef _SWITCHER_H_
#define _SWITCHER_H_

#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include "switch_table.h"
#include "param.h"
#include "aco.h"
#include "thread.h"
#ifdef SWITCH_STM_COST_PROFILE
#include "switch_cost.h"
#endif /* SWITCH_STM_COST_PROFILE */

/* Policies 7 (lafpcw) and 8 (lafpcn) drop switcher_run's unconditional random wait: lafpcw
 * waits inside its decision, only when every candidate conflicts (switch_policy.c); lafpcn
 * never waits. */
#if SCHEDULE_POLICY >= 7 && !defined(SWITCH_NO_RND_WAIT)
# define SWITCH_NO_RND_WAIT
#endif

extern __thread struct coroutine * cur_cor;
extern __thread struct coroutine_array * cor_array;
extern long switch_numThread;
#ifdef SWITCH_STM_TIME_PROFILE
extern __thread unsigned long run_tx_time_sum;
extern __thread unsigned long switch_time_sum;
extern __thread unsigned long stage1_time_sum;
extern __thread unsigned long stage2_time_sum;
extern __thread unsigned long do_switch_count;
extern __thread unsigned long no_switch_count;
extern __thread struct timespec run_tx_start_time, run_tx_end_time;
extern __thread struct timespec switch_start_time, switch_end_time;
extern __thread struct timespec stage_start_time, stage_end_time;

extern __thread unsigned long long breakdown_switch_time;

// PSCR (Post-Switch Commit Rate) Metric
// Moved definitions outside TIME_PROFILE block (see below)

void stm_profiling_thread_init(void);
void stm_profiling_thread_shutdown(void);
#endif /* SWITCH_STM_TIME_PROFILE */

#if defined(SWITCH_STM_TIME_PROFILE) || defined(SWITCH_STM_METRIC_PROFILE)
extern __thread unsigned long long breakdown_switch_tx_count;
extern __thread bool t_just_switched;
#endif
extern bool thread_barrier_exist;
extern unsigned int switching_count;
#ifdef STM_LATENCY_PROFILE
extern __thread unsigned long switch_resume_seq; /* defined in libstm (switch_table.c) */
#endif /* STM_LATENCY_PROFILE */

#ifdef CONTENTION_INTENSITY
extern __thread float contention_intensity;
#endif /* CONTENTION_INTENSITY */

static inline void
switcher_init(coroutine_array_t** ca, void (*funcPtr)(void))
{
#if SCHEDULE_POLICY >= 4
      /* Policies 4-8 decide inside libstm (switch_policy.c) on this same array:
       * the caller (e.g. STAMP's thread.c) must use libstm's coroutine_t layout. */
      if (sizeof(coroutine_t) != coroutine_t_size()) {
         fprintf(stderr, "SwitchSTM: coroutine_t layout mismatch (caller %zu bytes, libstm %zu bytes)\n",
                 sizeof(coroutine_t), coroutine_t_size());
         exit(1);
      }
#endif /* SCHEDULE_POLICY >= 4 */
      srand(clock());
      aco_thread_init(NULL);
      *ca = coroutine_array_create();

      if (coroutine_array_newCo(*ca, funcPtr, NULL) == false){
         printf("Error creating coroitine!!!\n");
         exit(1);
      };
}

static inline unsigned int
switcher_decide(coroutine_array_t* ca, int cur_decision)
{  
   static int decision = 0;
   int min_abort_count;
   switch (SCHEDULE_POLICY) {
      case 0:
         //random
         if (MAX_COR_PER_THREAD <= 1) {
            return cur_decision;
         }
         while(cur_decision == decision){
            decision = rand() % MAX_COR_PER_THREAD;
         }
         break;

      case 1:
         //sequence
         decision = decision + 1;
         decision = decision % MAX_COR_PER_THREAD;
         break;

      case 2:
         // less abort first
         decision = 0;
         coroutine_t * cor = coroutine_array_get(cor_array,0); 
         min_abort_count = cor->abort_count;
         
         for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
            cor = coroutine_array_get(cor_array,i); 
            if (cor->co->is_end == 0) {
               decision = i;
               min_abort_count = cor->abort_count;
               break;
             }
         }
         for (int i = decision; i < MAX_COR_PER_THREAD; i++) {
            cor = coroutine_array_get(cor_array,i);
            if (cor->abort_count < min_abort_count && cor->co->is_end == 0 && cor->unswitchable == 0) {
               decision = i;
               min_abort_count =cor->abort_count;
            }
         }

          break;

      case 3:
         // most abort first
         decision = 0;
         cor = coroutine_array_get(cor_array, 0); 
         int max_abort_count = -1; // Initialize with -1 to ensure any valid count (>=0) is picked if possible
         
         // Find the first valid candidate to initialize max_abort_count
         for (int i = 0; i < MAX_COR_PER_THREAD; i++) {
            cor = coroutine_array_get(cor_array, i); 
            if (cor->co->is_end == 0) {
               decision = i;
               max_abort_count = cor->abort_count;
               break;
             }
         }
         
         // Iterate starting from the initialized decision to find max
         for (int i = decision; i < MAX_COR_PER_THREAD; i++) {
            cor = coroutine_array_get(cor_array, i);
            if (cor->abort_count > max_abort_count && cor->co->is_end == 0 && cor->unswitchable == 0) {
               decision = i;
               max_abort_count = cor->abort_count;
            }
         }

         break;
#if SCHEDULE_POLICY >= 4
      case 4: case 5: case 6: case 7: case 8: return coroutine_policy_decide(ca, cur_decision);
#endif /* SCHEDULE_POLICY >= 4 */
   }
   return decision;
}

#if SCHEDULE_POLICY >= 4 || defined(SWITCH_STM_DEBUG_STATS)
/* Update per-coroutine bypass counts after a decision (live and not chosen: +1,
 * chosen: 0). The work is done inside libstm (coroutine_note_decision) so that it
 * uses libstm's coroutine_t layout: STAMP's thread.c, which inlines this header, is
 * built without EPOCH_GC and therefore sees a different layout. */
static inline void
switcher_note_decision(coroutine_array_t* ca, int chosen)
{
   coroutine_note_decision(ca, chosen);
}
#endif /* SCHEDULE_POLICY >= 4 || SWITCH_STM_DEBUG_STATS */

static inline void
switcher_run(coroutine_array_t** ca)
{
   #ifdef SWITCH_STM_TIME_PROFILE 
   clock_gettime(CLOCK_MONOTONIC, &switch_start_time);
   struct timespec last_chk = switch_start_time;
   long run_tx_time_round = 0;
   #endif /* SWITCH_STM_TIME_PROFILE */
   //Initialize a counter to count how many cor is done
   int finished_cor_counter = 0;
#ifndef SWITCH_NO_RND_WAIT /* ablation: build with DEFINES=-DSWITCH_NO_RND_WAIT to drop the random wait */
   volatile unsigned int rnd_wait;
#endif /* !SWITCH_NO_RND_WAIT */
   //Pick a coroutine 
   cur_cor = coroutine_array_get(*ca, 0);

   #ifdef SWITCH_STM_TIME_PROFILE 
   clock_gettime(CLOCK_MONOTONIC, &stage_start_time);
   #endif /* SWITCH_STM_TIME_PROFILE */

   //then run that coroutine, if abort then switch to another
   while(1){
      #ifdef SWITCH_STM_TIME_PROFILE 
      clock_gettime(CLOCK_MONOTONIC, &run_tx_start_time);
      long long diff = (long long)(run_tx_start_time.tv_sec - last_chk.tv_sec) * 1000000000LL + (run_tx_start_time.tv_nsec - last_chk.tv_nsec);
      breakdown_switch_time += (unsigned long long)diff;
      cur_cor->last_resumed_time = run_tx_start_time;
       // printf("DEBUG: Switcher set last_resumed for cor %p to {%ld, %ld}\n", (void*)cur_cor, run_tx_start_time.tv_sec, run_tx_start_time.tv_nsec);
      #endif /* SWITCH_STM_TIME_PROFILE */
      
      #if defined(SWITCH_STM_TIME_PROFILE) || defined(SWITCH_STM_METRIC_PROFILE)
      breakdown_switch_tx_count++;
      t_just_switched = true;
      #endif 
#ifdef STM_LATENCY_PROFILE
      switch_resume_seq++;
#endif /* STM_LATENCY_PROFILE */
      aco_resume(cur_cor->co);
#ifdef SWITCH_STM_COST_PROFILE
      swc_sched_enter(cur_cor->co->is_end);
#endif /* SWITCH_STM_COST_PROFILE */
      #ifdef SWITCH_STM_TIME_PROFILE  
      clock_gettime(CLOCK_MONOTONIC, &run_tx_end_time);
      last_chk = run_tx_end_time;
      run_tx_time_round = run_tx_time_round + (run_tx_end_time.tv_sec - run_tx_start_time.tv_sec) * 1000000000 + (run_tx_end_time.tv_nsec - run_tx_start_time.tv_nsec); 
      #endif /* SWITCH_STM_TIME_PROFILE */
      if(cur_cor->co->is_end == 1){
         finished_cor_counter++;
         break;
      }
      else{
#ifndef SWITCH_NO_RND_WAIT
         rnd_wait = rand() % switch_numThread;
         for(int i = 0; i < rnd_wait;i++){
            // do noting but wait
         }
#endif /* !SWITCH_NO_RND_WAIT */
#ifdef SWITCH_STM_COST_PROFILE
         swc_wait_done();
#endif /* SWITCH_STM_COST_PROFILE */
         /* if rnd <= wait_count means high serialization affinity */
         if (thread_barrier_exist == false){
         #ifdef CONTENTION_INTENSITY
            if (contention_intensity >= CI_THRESHOLD){ 
         #endif /* !CONTENTION_INTENSITY */
                  /* do switch */
#if SCHEDULE_POLICY >= 4 || defined(SWITCH_STM_DEBUG_STATS)
                  {
                     int sw_cur = coroutine_index_get(cur_cor);
                     int sw_next = switcher_decide(*ca, sw_cur);
                     switcher_note_decision(*ca, sw_next);
#ifdef SWITCH_STM_DEBUG_STATS
                     switch_dbg_on_decision(*ca, sw_next, sw_cur);
#endif /* SWITCH_STM_DEBUG_STATS */
                     cur_cor = coroutine_array_get(*ca, sw_next);
                  }
#else
                  cur_cor = coroutine_array_get(*ca, switcher_decide(*ca,coroutine_index_get(cur_cor)));
#endif /* SCHEDULE_POLICY >= 4 || SWITCH_STM_DEBUG_STATS */
                  #ifdef SWITCH_STM_TIME_PROFILE
                  do_switch_count++;
                  #endif /* SWITCH_STM_TIME_PROFILE */
         #ifdef CONTENTION_INTENSITY
            }
            else{//contention_intensity <= CI_THRESHOLD
               #ifdef SWITCH_STM_TIME_PROFILE
               no_switch_count++;
               #endif /* SWITCH_STM_TIME_PROFILE */
            }
         #endif /* !CONTENTION_INTENSITY */
         }    
         else{
            #ifdef SWITCH_STM_TIME_PROFILE
            no_switch_count++;
            #endif /* SWITCH_STM_TIME_PROFILE */   
         }
#ifdef SWITCH_STM_COST_PROFILE
         swc_decide_done();
#endif /* SWITCH_STM_COST_PROFILE */
      }
   }
   #ifdef SWITCH_STM_TIME_PROFILE
   clock_gettime(CLOCK_MONOTONIC, &stage_end_time);
   stage1_time_sum = stage1_time_sum + (stage_end_time.tv_sec - stage_start_time.tv_sec) * 1000000000 + (stage_end_time.tv_nsec - stage_start_time.tv_nsec);

   clock_gettime(CLOCK_MONOTONIC, &stage_start_time);
   #endif /* SWITCH_STM_TIME_PROFILE */ 
   //if thread barrier exist, don't finish the rest coroutines
   if(thread_barrier_exist == true){
         goto delete_ca;
      } 

   //finish the rest coroutine
   while(finished_cor_counter < MAX_COR_PER_THREAD)
   {
      //choose a cor which is not finished
      while(cur_cor->co->is_end == 1)
      {
#if SCHEDULE_POLICY >= 4 || defined(SWITCH_STM_DEBUG_STATS)
         int sw_cur = coroutine_index_get(cur_cor);
         int sw_next = switcher_decide(*ca, sw_cur);
         switcher_note_decision(*ca, sw_next);
#ifdef SWITCH_STM_DEBUG_STATS
         switch_dbg_on_decision(*ca, sw_next, sw_cur);
#endif /* SWITCH_STM_DEBUG_STATS */
         cur_cor = coroutine_array_get(*ca, sw_next);
#else
         cur_cor = coroutine_array_get(*ca, switcher_decide(*ca,coroutine_index_get(cur_cor)));
#endif /* SCHEDULE_POLICY >= 4 || SWITCH_STM_DEBUG_STATS */
      }
      #ifdef SWITCH_STM_TIME_PROFILE
      clock_gettime(CLOCK_MONOTONIC, &run_tx_start_time);
      long long diff = (long long)(run_tx_start_time.tv_sec - last_chk.tv_sec) * 1000000000LL + (run_tx_start_time.tv_nsec - last_chk.tv_nsec);
      breakdown_switch_time += (unsigned long long)diff;
      cur_cor->last_resumed_time = run_tx_start_time;
       // printf("DEBUG: Switcher set last_resumed for cor %p to {%ld, %ld}\n", (void*)cur_cor, run_tx_start_time.tv_sec, run_tx_start_time.tv_nsec);
       #endif
      #if defined(SWITCH_STM_TIME_PROFILE) || defined(SWITCH_STM_METRIC_PROFILE)
      breakdown_switch_tx_count++;
      t_just_switched = true;  
      #endif
      /*
      if (cur_cor) {
         cur_cor->just_switched = true;
      }
      */
#ifdef STM_LATENCY_PROFILE
      switch_resume_seq++;
#endif /* STM_LATENCY_PROFILE */
      aco_resume(cur_cor->co);
#ifdef SWITCH_STM_COST_PROFILE
      swc_sched_enter(cur_cor->co->is_end);
#endif /* SWITCH_STM_COST_PROFILE */
      #ifdef SWITCH_STM_TIME_PROFILE
      clock_gettime(CLOCK_MONOTONIC, &run_tx_end_time);
      last_chk = run_tx_end_time;
      run_tx_time_round = run_tx_time_round + (run_tx_end_time.tv_sec - run_tx_start_time.tv_sec) * 1000000000 + (run_tx_end_time.tv_nsec - run_tx_start_time.tv_nsec); 
      #endif /* SWITCH_STM_TIME_PROFILE */ 
      //if cor is finished, add the counter
      if(cur_cor->co->is_end == 1){
         finished_cor_counter++;
      } 
   }
   #ifdef SWITCH_STM_TIME_PROFILE
   clock_gettime(CLOCK_MONOTONIC, &stage_end_time);
   stage2_time_sum = stage2_time_sum + (stage_end_time.tv_sec - stage_start_time.tv_sec) * 1000000000 + (stage_end_time.tv_nsec - stage_start_time.tv_nsec);
   #endif /* SWITCH_STM_TIME_PROFILE */  
   //delete the switch_table
   delete_ca:
#ifdef SWITCH_STM_DEBUG_STATS
   switch_dbg_on_destroy(*ca);
#endif /* SWITCH_STM_DEBUG_STATS */
   coroutine_array_delete(*ca);
   
   //caculate the time spent on switch
   #ifdef SWITCH_STM_TIME_PROFILE
   clock_gettime(CLOCK_MONOTONIC, &switch_end_time);
   long long diff = (long long)(switch_end_time.tv_sec - last_chk.tv_sec) * 1000000000LL + (switch_end_time.tv_nsec - last_chk.tv_nsec);
   breakdown_switch_time += (unsigned long long)diff;
   // switch_time_sum logic removed as redundant for breakdown, but kept variable if needed elsewhere
   switch_time_sum = 0; // or unused
   run_tx_time_sum = run_tx_time_sum + run_tx_time_round;
   #endif /* SWITCH_STM_TIME_PROFILE */ 
#ifdef SWITCH_STM_DEBUG_STATS
   switch_dbg_thread_merge();
#endif /* SWITCH_STM_DEBUG_STATS */
#ifdef SWITCH_STM_COST_PROFILE
   swc_thread_merge();
#endif /* SWITCH_STM_COST_PROFILE */
}
#endif // _SWITCHER_H_
