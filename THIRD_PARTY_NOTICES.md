# Third-party notices

`anio`'s own source is licensed under the [MIT License](LICENSE).

## Distributed code

The library contains no vendored third-party source code in Phase 0. Optional
system libraries used by platform backends (for example `liburing` on Linux when
the io_uring backend is enabled) are linked by the builder and keep their own
licences; they are not redistributed here.

## Benchmark references (not distributed)

libuv and Asio/Boost.Asio are used only as independent reference implementations
in benchmarks. They are not linked into `anio`, not vendored here, and keep
their own licences (libuv: MIT; Asio: Boost Software License 1.0).
