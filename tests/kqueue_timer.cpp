#include <anio/anio.h>

#include <cstdio>

#if defined(__APPLE__) || defined(__FreeBSD__) || defined(__OpenBSD__) || defined(__NetBSD__)

#include <chrono>
#include <cstring>
#include <thread>

namespace {

using Clock = std::chrono::steady_clock;

long long elapsed_ms(Clock::time_point start) {
  return std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - start).count();
}

#define KQUEUE_CHECK(cond)                                                 \
  do {                                                                     \
    if (!(cond)) {                                                         \
      std::fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
      return 1;                                                            \
    }                                                                      \
  } while (0)

void count_cb(anio_handle_t *, void *userdata) {
  ++*static_cast<int *>(userdata);
}

struct OneShotState {
  Clock::time_point start;
  long long fired_ms = -1;
  int calls = 0;
};

void one_shot_cb(anio_handle_t *, void *userdata) {
  auto *state = static_cast<OneShotState *>(userdata);
  ++state->calls;
  state->fired_ms = elapsed_ms(state->start);
}

int test_one_shot() {
  anio_loop_t *loop = anio_loop_create(ANIO_BACKEND_KQUEUE);
  KQUEUE_CHECK(loop != nullptr);
  KQUEUE_CHECK(anio_loop_backend(loop) == ANIO_BACKEND_KQUEUE);
  KQUEUE_CHECK(std::strcmp(anio_loop_backend_name(loop), "kqueue") == 0);

  OneShotState state;
  state.start = Clock::now();
  anio_handle_t *timer = anio_timer_start(loop, 50, 0, one_shot_cb, &state);
  KQUEUE_CHECK(timer != nullptr);
  int rc = anio_loop_run(loop);
  KQUEUE_CHECK(rc == ANIO_OK);
  KQUEUE_CHECK(state.calls == 1);
  KQUEUE_CHECK(state.fired_ms >= 35);  // generous slack below the 50 ms request
  KQUEUE_CHECK(state.fired_ms < 5000);
  anio_loop_destroy(loop);
  return 0;
}

struct RepeatState {
  int calls = 0;
};

void repeat_cb(anio_handle_t *timer, void *userdata) {
  auto *state = static_cast<RepeatState *>(userdata);
  ++state->calls;
  if (state->calls >= 3) {
    anio_timer_stop(timer);
  }
}

int test_repeating_self_cancel() {
  anio_loop_t *loop = anio_loop_create(ANIO_BACKEND_KQUEUE);
  KQUEUE_CHECK(loop != nullptr);

  RepeatState state;
  anio_handle_t *timer = anio_timer_start(loop, 25, 25, repeat_cb, &state);
  KQUEUE_CHECK(timer != nullptr);

  Clock::time_point start = Clock::now();
  while (state.calls < 3 && elapsed_ms(start) < 3000) {
    int rc = anio_loop_poll(loop, 20);
    KQUEUE_CHECK(rc >= 0);
  }
  KQUEUE_CHECK(state.calls == 3);

  // The timer stopped itself inside its own callback; it must not fire again.
  Clock::time_point quiet_start = Clock::now();
  while (elapsed_ms(quiet_start) < 150) {
    int rc = anio_loop_poll(loop, 25);
    KQUEUE_CHECK(rc >= 0);
  }
  KQUEUE_CHECK(state.calls == 3);
  anio_loop_destroy(loop);
  return 0;
}

int test_stopped_before_fire() {
  anio_loop_t *loop = anio_loop_create(ANIO_BACKEND_KQUEUE);
  KQUEUE_CHECK(loop != nullptr);

  int calls = 0;
  anio_handle_t *timer = anio_timer_start(loop, 80, 0, count_cb, &calls);
  KQUEUE_CHECK(timer != nullptr);
  anio_timer_stop(timer);

  Clock::time_point start = Clock::now();
  while (elapsed_ms(start) < 200) {
    int rc = anio_loop_poll(loop, 20);
    KQUEUE_CHECK(rc >= 0);
  }
  KQUEUE_CHECK(calls == 0);

  // A stopped timer no longer keeps anio_loop_run() alive.
  int calls2 = 0;
  anio_handle_t *timer2 = anio_timer_start(loop, 500, 0, count_cb, &calls2);
  KQUEUE_CHECK(timer2 != nullptr);
  anio_timer_stop(timer2);
  Clock::time_point run_start = Clock::now();
  int rc = anio_loop_run(loop);
  KQUEUE_CHECK(rc == ANIO_OK);
  KQUEUE_CHECK(elapsed_ms(run_start) < 250);
  KQUEUE_CHECK(calls2 == 0);
  anio_loop_destroy(loop);
  return 0;
}

int test_cross_thread_stop() {
  anio_loop_t *loop = anio_loop_create(ANIO_BACKEND_KQUEUE);
  KQUEUE_CHECK(loop != nullptr);

  int calls = 0;
  anio_handle_t *timer = anio_timer_start(loop, 10000, 0, count_cb, &calls);
  KQUEUE_CHECK(timer != nullptr);

  Clock::time_point start = Clock::now();
  std::thread stopper([loop]() {
    std::this_thread::sleep_for(std::chrono::milliseconds(60));
    anio_loop_stop(loop);
  });
  int rc = anio_loop_poll(loop, -1);
  stopper.join();
  long long waited = elapsed_ms(start);
  KQUEUE_CHECK(rc == 0);
  KQUEUE_CHECK(calls == 0);
  KQUEUE_CHECK(waited >= 30);
  KQUEUE_CHECK(waited < 3000);

  // A poll after stop completes immediately with no processed work.
  Clock::time_point after_stop = Clock::now();
  int rc2 = anio_loop_poll(loop, 0);
  KQUEUE_CHECK(rc2 == 0);
  KQUEUE_CHECK(elapsed_ms(after_stop) < 1000);
  anio_timer_stop(timer);
  anio_loop_destroy(loop);
  return 0;
}

int test_poll_zero() {
  anio_loop_t *loop = anio_loop_create(ANIO_BACKEND_KQUEUE);
  KQUEUE_CHECK(loop != nullptr);

  int calls = 0;
  anio_handle_t *timer = anio_timer_start(loop, 0, 0, count_cb, &calls);
  KQUEUE_CHECK(timer != nullptr);
  Clock::time_point start = Clock::now();
  int rc = anio_loop_poll(loop, 0);
  long long waited = elapsed_ms(start);
  KQUEUE_CHECK(rc >= 1);
  KQUEUE_CHECK(calls == 1);
  KQUEUE_CHECK(waited < 1000);

  int calls2 = 0;
  anio_handle_t *future = anio_timer_start(loop, 500, 0, count_cb, &calls2);
  KQUEUE_CHECK(future != nullptr);
  Clock::time_point start2 = Clock::now();
  int rc2 = anio_loop_poll(loop, 0);
  KQUEUE_CHECK(rc2 >= 0);
  KQUEUE_CHECK(calls2 == 0);
  KQUEUE_CHECK(elapsed_ms(start2) < 1000);
  anio_timer_stop(future);
  anio_loop_destroy(loop);
  return 0;
}

int test_multiple_loops() {
  anio_loop_t *first = anio_loop_create(ANIO_BACKEND_KQUEUE);
  anio_loop_t *second = anio_loop_create(ANIO_BACKEND_KQUEUE);
  KQUEUE_CHECK(first != nullptr);
  KQUEUE_CHECK(second != nullptr);

  int first_calls = 0;
  int second_calls = 0;
  KQUEUE_CHECK(anio_timer_start(first, 0, 0, count_cb, &first_calls) != nullptr);
  KQUEUE_CHECK(anio_timer_start(second, 0, 0, count_cb, &second_calls) != nullptr);
  KQUEUE_CHECK(anio_loop_poll(first, 0) >= 1);
  KQUEUE_CHECK(first_calls == 1);
  KQUEUE_CHECK(second_calls == 0);
  KQUEUE_CHECK(anio_loop_poll(second, 0) >= 1);
  KQUEUE_CHECK(second_calls == 1);
  anio_loop_destroy(first);
  anio_loop_destroy(second);
  return 0;
}

}  // namespace

int main() {
  int failures = 0;
  failures += test_one_shot();
  failures += test_repeating_self_cancel();
  failures += test_stopped_before_fire();
  failures += test_cross_thread_stop();
  failures += test_poll_zero();
  failures += test_multiple_loops();
  if (failures != 0) {
    std::fprintf(stderr, "kqueue timer tests failed: %d\n", failures);
    return 1;
  }
  std::printf("kqueue timer tests ok\n");
  return 0;
}

#else

int main() {
  anio_loop_t *loop = anio_loop_create(ANIO_BACKEND_KQUEUE);
  if (loop != nullptr) {
    std::fprintf(stderr, "kqueue backend unexpectedly available on this platform\n");
    anio_loop_destroy(loop);
    return 1;
  }
  std::printf("kqueue tests skipped: backend unavailable on this platform\n");
  return 0;
}

#endif
