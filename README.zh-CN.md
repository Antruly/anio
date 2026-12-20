<div align="center">

<p>
  <img src="docs/assets/anio-logo.svg" alt="anio" width="88">
</p>

[English](README.md) · **简体中文** · [AnLang](https://github.com/Antruly/AnLang) · [AnLangCode](https://github.com/Antruly/AnLangCode) · [路线图](docs/ROADMAP.md)

# anio：AnLang 的高性能跨平台异步 IO 运行时

### 一个小巧的 C ABI，全平台原生引擎，从第一天就面向 io_uring、IOCP 与 kqueue。

[![MIT 许可证](https://img.shields.io/badge/license-MIT-f4c430?style=flat-square)](LICENSE)
[![CI](https://github.com/Antruly/anio/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Antruly/anio/actions/workflows/ci.yml)
[![C++20](https://img.shields.io/badge/C%2B%2B-20-00599c?style=flat-square)](#构建)
[![后端](https://img.shields.io/badge/backends-io__uring%20%C2%B7%20IOCP%20%C2%B7%20kqueue%20%C2%B7%20epoll-5c4ee5?style=flat-square)](docs/ROADMAP.md)
[![状态](https://img.shields.io/badge/status-pre--alpha-orange?style=flat-square)](#当前状态)

[概述](#概述) · [路线图](#路线图) · [架构](#架构) · [构建](#构建) · [API 预览](#api-预览) · [性能基准](#性能基准) · [参与贡献](#参与贡献)

</div>

> [!IMPORTANT]
> `anio` 是独立的运行时仓库。AnLang 标准库只通过 C ABI 引用它；编译器与语言位于
> [Antruly/AnLangCode](https://github.com/Antruly/AnLangCode) 和
> [Antruly/AnLang](https://github.com/Antruly/AnLang)。

---

**anio** 是 AnLang 的 `std.async` 与 `std.anio` 模块背后的跨平台异步 IO 引擎：
对外是纯 C ABI，内部是 C++20 核心；设计参考 libuv 与 Asio 的成熟模型，同时面向现代内核
的性能特性 —— Linux 优先 **io_uring**，Windows 深度结合 **IOCP + WinAPI**，macOS/BSD
使用 **kqueue**，并提供 **epoll** 作为 Linux 稳定基线。

AnLang 标准库不会用 `.anl` 重新实现引擎，而是把 `anio` 的安全 C ABI 封装为 `std.anio`；
同时保留现有的纯 AnLang fallback provider，保证即使没有原生库也能构建并通过测试。

## 当前状态

Phase 0：基础骨架。仓库已包含公开 C ABI、后端选择、事件循环接口与可构建/可测试的工程骨架。
Phase 1（功能完整且不慢于 libuv/Asio）与 Phase 2（性能超越 30%–50%）见
[docs/ROADMAP.md](docs/ROADMAP.md)，实测结果记录在
[docs/BENCHMARKS.md](docs/BENCHMARKS.md)。

## 路线图一览

| 阶段 | 目标 | 主要工作 |
|---|---|---|
| **0** | 基础 | C ABI、内部 backend 接口、Linux/macOS/Windows CI |
| **1** | 功能对齐，**不慢于** libuv 与 Asio | epoll/io_uring/kqueue/IOCP、定时器、TCP/UDP/pipe/Unix socket、异步文件系统、DNS 线程池、TLS 回调、取消语义、压力与 sanitizer 门禁、同条件基准矩阵 |
| **2** | **快 30–50%** | io_uring multishot/provided buffer/SQPOLL/注册文件、IOCP `GetQueuedCompletionStatusEx`/AcceptEx 池/RIO、kqueue 批处理、slab/侵入式句柄、时间轮、SIMD 扫描与拷贝，Linux 与 Windows 实测 |

详细验收标准、负载矩阵与报告规则见 [docs/ROADMAP.md](docs/ROADMAP.md) 与
[docs/BENCHMARKS.md](docs/BENCHMARKS.md)。

## 架构

- 公开边界：`include/anio/anio.h` —— 仅不透明句柄、C 枚举与状态码；AnLang 运行时链接或 `dlopen` 它。
- 内部核心：C++20，接口在 `src/backend.hpp`；每个后端一个文件
  （`backend_epoll.cpp`、`backend_uring.cpp`、`backend_kqueue.cpp`、`backend_iocp.cpp`）。
- 循环模型：单线程事件循环，跨线程显式 wakeup，后端自带原生定时器；不可用的后端返回
  `nullptr`，`ANIO_BACKEND_AUTO` 按平台确定性地回退。

详见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 构建

依赖：CMake 3.20+、C++20 编译器；Linux 上启用 io_uring 后端时需要 `liburing`。当前骨架无外部依赖。

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j
ctest --test-dir build --output-on-failure
```

## API 预览

```c
#include <anio/anio.h>

anio_loop_t *loop = anio_loop_create(ANIO_BACKEND_AUTO);
const char *engine = anio_loop_backend_name(loop);

anio_handle_t *t = anio_timer_start(loop, 100, 0, on_timer, userdata);
anio_loop_run(loop);

anio_timer_stop(t);
anio_loop_destroy(loop);
```

Phase 1 会补齐 TCP/UDP/pipe/Unix socket 句柄、完成式异步文件操作、DNS、取消与 TLS 传输钩子，
详见 [docs/API.md](docs/API.md)。

## 性能基准

两阶段，同样条件：

1. **Phase 1 持平**：anio 至少与 libuv、Asio 一样快（吞吐 ≥ 0.97×、延迟 ≤ 1.05× 较优者；几何平均 ≥ 1.00×）。
2. **Phase 2 目标**：在 TCP echo、pipelined request/response、文件 IO 上，吞吐几何平均 **+30%–50%** 或 p99 延迟 **−30%–50%**，且没有任何一类低于 Phase 1 持平线。

测量方法、负载大小与报告规则见 [docs/BENCHMARKS.md](docs/BENCHMARKS.md)。没有结果文件与可复现命令的声明一律不算数。

## 与 AnLang 集成

- `anio` 构建带版本化 C ABI 的 `libanio`；
- AnLangCode 运行时封装（`runtime/anl_anio_runtime.c`）把该 ABI 接到现有安全句柄契约；
- 新标准库模块 `std.anio` 提供安全封装；Phase 1 持平门禁通过后，可用
  `ANLANG_ASYNC_BACKEND=anio` 选择该 provider，在此之前默认 provider 保持不变。

## 参与贡献

见 [CONTRIBUTING.md](CONTRIBUTING.md)（开发流程、Conventional Commits、证据要求与人工负责人
readiness 模型）、[GOVERNANCE.md](GOVERNANCE.md)（范围决策）；
安全问题按 [SECURITY.md](SECURITY.md) 私下报告。仓库门禁与 AnLang 项目一致：PR title、
author readiness、Linux/macOS/Windows CI、issue 模板与分支保护。

## 许可证

[MIT](LICENSE) © 2026 Antruly。计划中的可选依赖见
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)（libuv/Asio 仅作为基准参考实现，本项目不分发也不链接它们）。
