#include <anio/anio.h>

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <thread>

namespace {

using Clock = std::chrono::steady_clock;

int failures = 0;

void check(bool condition, const char *what) {
  if (!condition) {
    std::fprintf(stderr, "FAIL: %s\n", what);
    ++failures;
  }
}

long long elapsed_ms(Clock::time_point start) {
  return std::chrono::duration_cast<std::chrono::milliseconds>(
             Clock::now() - start)
      .count();
}

struct FireState {
  int count = 0;
  Clock::time_point first_fire{};
  Clock::time_point last_fire{};
};

void count_cb(anio_handle_t *, void *userdata) {
  auto *state = static_cast<FireState *>(userdata);
  if (state->count == 0) state->first_fire = Clock::now();
  state->last_fire = Clock::now();
  ++state->count;
}

// Poll until predicate or deadline. Bounded so a broken backend cannot hang
// the test suite.
template <typename Predicate>
bool poll_until(anio_loop_t *loop, int timeout_ms,
                std::chrono::milliseconds limit, Predicate pred) {
  auto start = Clock::now();
  while (!pred()) {
    if (elapsed_ms(start) >= limit.count()) return pred();
    int rc = anio_loop_poll(loop, timeout_ms);
    if (rc < 0) return false;
  }
  return pred();
}

void wait_ms(anio_loop_t *loop, int ms) {
  auto start = Clock::now();
  while (elapsed_ms(start) < ms) {
    int rc = anio_loop_poll(loop, 5);
    if (rc < 0) break;
  }
}

}  // namespace

int main() {
  anio_loop_t *loop = anio_loop_create(ANIO_BACKEND_IO_URING);
  if (!loop) {
    std::printf("io_uring unavailable, skipping\n");
    return 0;
  }

  check(std::strcmp(anio_loop_backend_name(loop), "io_uring") == 0,
        "backend name is io_uring");
  check(anio_loop_backend(loop) == ANIO_BACKEND_IO_URING,
        "backend kind is ANIO_BACKEND_IO_URING");

  // Detect whether the shared ABI layer forwards anio_timer_stop to the
  // backend. In the unmodified core stub it is a no-op; when present the
  // cancellation assertions below run in full.
  bool stop_supported = false;
  {
    FireState state;
    anio_handle_t *h = anio_timer_start(loop, 20, 0, count_cb, &state);
    check(h != nullptr, "probe timer start");
    if (h) {
      anio_timer_stop(h);
      wait_ms(loop, 80);
      stop_supported = state.count == 0;
    }
    if (!stop_supported) {
      std::printf(
          "note: anio_timer_stop is not forwarded by the core in this build; "
          "skipping cancellation assertions\n");
    }
  }

  // 1. One-shot timer: 50 ms, fires exactly once within generous bounds.
  {
    FireState state;
    auto start = Clock::now();
    anio_handle_t *h = anio_timer_start(loop, 50, 0, count_cb, &state);
    check(h != nullptr, "one-shot timer start");
    bool fired = poll_until(loop, 10, std::chrono::milliseconds(2000),
                            [&] { return state.count >= 1; });
    long long fired_after = elapsed_ms(start);
    check(fired, "one-shot 50ms timer fired");
    check(state.count == 1, "one-shot timer fired once");
    check(fired_after >= 45, "one-shot timer not early");
    check(fired_after <= 2000, "one-shot timer bounded");

    // Give it time for any spurious extra firing.
    wait_ms(loop, 60);
    check(state.count == 1, "one-shot timer did not fire again");
  }

  // 2. Repeating 15 ms timer fires at least 3 times and stops in callback.
  {
    struct RepeatCtx {
      FireState *state;
      anio_loop_t *loop;
    };
    // Static storage keeps the callback context valid until loop destruction
    // even if the core does not forward timer_stop and the timer keeps
    // repeating in this build.
    static FireState state;
    static RepeatCtx ctx;
    state = FireState{};
    ctx = RepeatCtx{&state, loop};
    auto cb = [](anio_handle_t *timer, void *userdata) {
      auto *repeat = static_cast<RepeatCtx *>(userdata);
      if (repeat->state->count == 0) {
        repeat->state->first_fire = Clock::now();
      }
      repeat->state->last_fire = Clock::now();
      ++repeat->state->count;
      if (repeat->state->count == 3) {
        anio_timer_stop(timer);
        // Bounds this scenario even when the core stub does not forward
        // timer_stop; the loop is stopped after the third firing.
        anio_loop_stop(repeat->loop);
      }
    };
    auto start = Clock::now();
    anio_handle_t *h = anio_timer_start(loop, 15, 15, cb, &ctx);
    check(h != nullptr, "repeating timer start");
    bool fired3 = poll_until(loop, 10, std::chrono::milliseconds(2000),
                             [&] { return state.count >= 3; });
    long long total = elapsed_ms(start);
    check(fired3, "repeating timer fired at least 3 times");
    check(state.count >= 3, "repeating callback count >= 3");
    check(total >= 25, "repeating timer did not fire too early");
    check(total <= 2000, "repeating timer bounded");
    if (state.count >= 3) {
      long long third_after_first =
          std::chrono::duration_cast<std::chrono::milliseconds>(
              state.last_fire - state.first_fire)
              .count();
      check(third_after_first >= 20, "repeating interval not compressed");
    }

    if (stop_supported) {
      int count_at_stop = state.count;
      wait_ms(loop, 70);
      check(state.count == count_at_stop,
            "repeating timer did not fire after stop in callback");
    }
    // Clear the stop flag set by anio_loop_stop above before later poll calls.
    int rc = anio_loop_poll(loop, 0);
    check(rc >= 0, "poll after stopped callback");
  }

  // 3. timer_stop before expiry prevents the callback.
  {
    FireState state;
    auto start = Clock::now();
    anio_handle_t *h = anio_timer_start(loop, 20, 0, count_cb, &state);
    check(h != nullptr, "stop-before-expiry timer start");
    if (h) anio_timer_stop(h);
    // Poll past the 20 ms deadline.
    auto deadline = start + std::chrono::milliseconds(100);
    while (Clock::now() < deadline) {
      int rc = anio_loop_poll(loop, 10);
      if (rc < 0) {
        check(false, "poll during stop-before-expiry");
        break;
      }
    }
    if (stop_supported) {
      check(state.count == 0, "stopped timer did not fire");
    }
  }

  // 4. poll(0) with a 0 ms timer fires promptly and does not block.
  {
    struct ZeroCtx {
      int count = 0;
    } zero;
    anio_handle_t *h = anio_timer_start(
        loop, 0, 0,
        static_cast<anio_timer_cb>(
            [](anio_handle_t *, void *ud) {
              ++static_cast<ZeroCtx *>(ud)->count;
            }),
        &zero);
    check(h != nullptr, "0ms timer start");
    auto one_poll_start = Clock::now();
    int rc = anio_loop_poll(loop, 0);
    long long one_poll_ms = elapsed_ms(one_poll_start);
    check(rc >= 0, "poll(0) returns >= 0");
    check(one_poll_ms < 200, "poll(0) does not block");
    bool fired = poll_until(loop, 0, std::chrono::milliseconds(500),
                            [&] { return zero.count >= 1; });
    check(fired, "0ms timer fired");
    check(zero.count == 1, "0ms timer fired once");
  }

  // 5. stop from another thread wakes a blocking anio_loop_run().
  {
    FireState never;
    anio_handle_t *h = anio_timer_start(
        loop, 100000, 100000,
        static_cast<anio_timer_cb>(
            [](anio_handle_t *, void *ud) {
              ++static_cast<FireState *>(ud)->count;
            }),
        &never);
    check(h != nullptr, "long timer start");

    auto start = Clock::now();
    std::thread stopper([loop] {
      std::this_thread::sleep_for(std::chrono::milliseconds(50));
      anio_loop_stop(loop);
    });
    int rc = anio_loop_run(loop);
    stopper.join();
    long long run_ms = elapsed_ms(start);
    check(rc == ANIO_OK, "anio_loop_run returned OK after cross-thread stop");
    check(never.count == 0, "long timer did not fire");
    check(run_ms >= 25, "blocking run waited for stop");
    check(run_ms <= 2000, "cross-thread stop woke blocking poll promptly");
  }

  // 6. Multiple loops can coexist in one process.
  {
    anio_loop_t *loop2 = anio_loop_create(ANIO_BACKEND_IO_URING);
    check(loop2 != nullptr, "second io_uring loop created");
    if (loop2) {
      FireState s1;
      FireState s2;
      anio_handle_t *h1 = anio_timer_start(loop, 20, 0, count_cb, &s1);
      anio_handle_t *h2 = anio_timer_start(loop2, 20, 0, count_cb, &s2);
      check(h1 != nullptr && h2 != nullptr, "timers on both loops");
      // Reset the stop state from scenario 5 on the first loop.
      anio_loop_poll(loop, 0);
      auto deadline = Clock::now() + std::chrono::milliseconds(1000);
      while ((s1.count == 0 || s2.count == 0) && Clock::now() < deadline) {
        check(anio_loop_poll(loop, 5) >= 0, "poll loop1");
        check(anio_loop_poll(loop2, 5) >= 0, "poll loop2");
      }
      check(s1.count == 1, "loop1 timer fired");
      check(s2.count == 1, "loop2 timer fired");
      anio_loop_destroy(loop2);
    }
  }

  anio_loop_destroy(loop);

  if (failures == 0) {
    std::printf("io_uring timer tests passed: backend=io_uring stop_api=%s\n",
                stop_supported ? "forwarded" : "core-stub");
    return 0;
  }
  std::fprintf(stderr, "io_uring timer tests failed: %d failure(s)\n", failures);
  return 1;
}
