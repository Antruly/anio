#include <anio/anio.h>

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <thread>

#if defined(__linux__)

using Clock = std::chrono::steady_clock;

#define CHECK(cond)                                                        \
  do {                                                                     \
    if (!(cond)) {                                                         \
      std::fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
      std::exit(1);                                                        \
    }                                                                      \
  } while (0)

namespace {

long long elapsed_ms(Clock::time_point start) {
  return std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() -
                                                               start)
      .count();
}

anio_loop_t *make_epoll_loop() {
  anio_loop_t *loop = anio_loop_create(ANIO_BACKEND_EPOLL);
  CHECK(loop != nullptr);
  CHECK(anio_loop_backend(loop) == ANIO_BACKEND_EPOLL);
  CHECK(std::strcmp(anio_loop_backend_name(loop), "epoll") == 0);
  return loop;
}

struct TimerCounter {
  int count = 0;
};

void count_cb(anio_handle_t *, void *userdata) {
  static_cast<TimerCounter *>(userdata)->count++;
}

// Runs anio_loop_run() on a helper thread with a safety bound. If the loop
// does not finish on its own before the bound, it is stopped so a broken
// implementation fails the assertion instead of hanging the test suite.
bool run_loop_bounded(anio_loop_t *loop, std::chrono::milliseconds limit,
                      int *out_rc) {
  struct Context {
    anio_loop_t *loop = nullptr;
    std::atomic<bool> finished{false};
    int rc = ANIO_ERR;
  } ctx;
  ctx.loop = loop;

  std::thread runner([&ctx] {
    ctx.rc = anio_loop_run(ctx.loop);
    ctx.finished.store(true, std::memory_order_release);
  });

  const auto deadline = Clock::now() + limit;
  bool finished = false;
  while (Clock::now() < deadline) {
    if (ctx.finished.load(std::memory_order_acquire)) {
      finished = true;
      break;
    }
    std::this_thread::sleep_for(std::chrono::milliseconds(1));
  }
  if (!finished) anio_loop_stop(loop);
  runner.join();
  if (out_rc) *out_rc = ctx.rc;
  return finished;
}

void test_one_shot_timer() {
  anio_loop_t *loop = make_epoll_loop();
  TimerCounter counter;
  const auto start = Clock::now();
  anio_handle_t *timer =
      anio_timer_start(loop, 60, 0, count_cb, &counter);
  CHECK(timer != nullptr);

  int rc = anio_loop_run(loop);
  const long long ms = elapsed_ms(start);
  CHECK(rc == ANIO_OK);
  CHECK(counter.count == 1);
  CHECK(ms >= 50);
  CHECK(ms < 2000);

  anio_loop_destroy(loop);
  std::printf("one-shot timer ok (%lld ms)\n", ms);
}

struct SelfCancel {
  int count = 0;
};

void self_cancel_cb(anio_handle_t *timer, void *userdata) {
  auto *state = static_cast<SelfCancel *>(userdata);
  state->count++;
  if (state->count == 3) anio_timer_stop(timer);
}

void test_repeating_self_cancel() {
  anio_loop_t *loop = make_epoll_loop();
  SelfCancel state;
  anio_handle_t *timer = anio_timer_start(loop, 15, 15, self_cancel_cb, &state);
  CHECK(timer != nullptr);

  int rc = ANIO_ERR;
  const bool finished = run_loop_bounded(loop, std::chrono::milliseconds(2000),
                                         &rc);
  CHECK(finished);
  CHECK(rc == ANIO_OK);
  CHECK(state.count == 3);

  anio_loop_destroy(loop);
  std::printf("repeating self-cancel ok (count=%d)\n", state.count);
}

void test_stopped_timer() {
  anio_loop_t *loop = make_epoll_loop();
  TimerCounter counter;
  anio_handle_t *timer =
      anio_timer_start(loop, 5000, 0, count_cb, &counter);
  CHECK(timer != nullptr);
  anio_timer_stop(timer);

  int rc = anio_loop_poll(loop, 40);
  CHECK(rc == 0);
  CHECK(counter.count == 0);

  int run_rc = ANIO_ERR;
  const bool finished = run_loop_bounded(loop, std::chrono::milliseconds(1000),
                                         &run_rc);
  CHECK(finished);
  CHECK(run_rc == ANIO_OK);
  CHECK(counter.count == 0);

  anio_loop_destroy(loop);
  std::printf("stopped timer ok\n");
}

struct CrossThreadState {
  int count = 0;
  std::atomic<int> rc{ANIO_ERR};
};

void cross_thread_cb(anio_handle_t *, void *userdata) {
  static_cast<CrossThreadState *>(userdata)->count++;
}

void signal_running_cb(anio_handle_t *, void *userdata) {
  static_cast<std::atomic<bool> *>(userdata)->store(
      true, std::memory_order_release);
}

void test_cross_thread_stop_wakeup() {
  anio_loop_t *loop = make_epoll_loop();
  CrossThreadState state;
  anio_handle_t *timer =
      anio_timer_start(loop, 10000, 10000, cross_thread_cb, &state);
  CHECK(timer != nullptr);

  std::atomic<bool> running{false};
  anio_handle_t *probe =
      anio_timer_start(loop, 1, 0, signal_running_cb, &running);
  CHECK(probe != nullptr);

  const auto start = Clock::now();
  std::thread runner([&] {
    state.rc.store(anio_loop_run(loop), std::memory_order_release);
  });

  while (!running.load(std::memory_order_acquire)) {
    CHECK(Clock::now() - start < std::chrono::milliseconds(2000));
    std::this_thread::sleep_for(std::chrono::milliseconds(1));
  }
  std::this_thread::sleep_for(std::chrono::milliseconds(50));
  anio_loop_stop(loop);
  runner.join();
  const long long ms = elapsed_ms(start);

  CHECK(ms < 2000);
  CHECK(state.rc.load(std::memory_order_acquire) == ANIO_OK);
  CHECK(state.count == 0);

  anio_loop_destroy(loop);
  std::printf("cross-thread stop wakeup ok (%lld ms)\n", ms);
}

void test_poll_zero_immediate_timer() {
  anio_loop_t *loop = make_epoll_loop();
  TimerCounter counter;
  anio_handle_t *timer =
      anio_timer_start(loop, 0, 0, count_cb, &counter);
  CHECK(timer != nullptr);

  int rc = anio_loop_poll(loop, 0);
  CHECK(rc == 1);
  CHECK(counter.count == 1);

  anio_loop_destroy(loop);
  std::printf("poll(0) immediate timer ok\n");
}

}  // namespace

int main() {
  test_one_shot_timer();
  test_repeating_self_cancel();
  test_stopped_timer();
  test_cross_thread_stop_wakeup();
  test_poll_zero_immediate_timer();
  std::printf("epoll timer tests passed\n");
  return 0;
}

#else

int main() {
  std::printf("epoll timer tests skipped: epoll backend requires Linux\n");
  return 0;
}

#endif
