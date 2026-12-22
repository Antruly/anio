<div align="center">

<p>
  <img src="docs/assets/anio-logo.svg" alt="anio" width="88">
</p>

[English](README.md) · **简体中文** · [AnLang](https://github.com/Antruly/AnLang) · [AnLangCode](https://github.com/Antruly/AnLangCode) · [路线图](docs/ROADMAP.md) · [AnLang 设计](docs/ANLANG.md)

# anio：AnLang 的高性能跨平台异步 IO 运行时

### 用 AnLang 编写，一层薄系统调用边界，全平台原生引擎。

[![MIT 许可证](https://img.shields.io/badge/license-MIT-f4c430?style=flat-square)](LICENSE)
[![CI](https://github.com/Antruly/anio/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Antruly/anio/actions/workflows/ci.yml)
[![语言](https://img.shields.io/badge/language-AnLang-5c4ee5?style=flat-square)](docs/ANLANG.md)
[![后端](https://img.shields.io/badge/backends-epoll%20now%20%C2%B7%20io__uring%20%C2%B7%20IOCP%20%C2%B7%20kqueue-1f6feb?style=flat-square)](docs/ROADMAP.md)
[![状态](https://img.shields.io/badge/status-Linux%20RC%20%C2%B7%20macOS%2FWindows%20WIP-orange?style=flat-square)](#当前状态)

[概述](#概述) · [路线图](#路线图) · [架构](#架构) · [构建与测试](#构建与测试) · [API](#api) · [性能基准](#性能基准) · [参与贡献](#参与贡献)

</div>

> [!IMPORTANT]
> `anio` 是独立的 AnLang 项目，AnLang 标准库直接引用它；只有系统调用级 `std.os` 包装留在 AnLang 标准库运行时。此前的 C++20 原型归档在 `cpp-prototype` 标签/分支，不再位于主线。

---

**anio** 是 AnLang 异步 IO 引擎。事件循环、定时器堆、句柄表、分发和取消逻辑全部用 **AnLang** 编写；C 只保留系统调用级 `std.os` 包装（Linux 上的 `epoll_*`、`eventfd_*`、`close`、`fcntl`、`errno`），因此引擎本身可以在 AnLang 中编写、审查和演进。

当前主线已进入 **Linux 发布候选（RC）收尾阶段**：AnLang 原生 epoll 循环、可选启用的内核 io_uring 后端、层级时间轮、TCP/UDP/Unix pipe、异步文件 worker pool、DNS wire codec/cache/UDP/TCP/EDNS、信号唤醒、TLS transport hook、worker 线程与 SIMD 扫描/拷贝辅助已实现于 `src/`，并有解释器/原生 smoke 门禁。Linux 默认 epoll，io_uring 为 opt-in；Windows IOCP 原语与 Win10 VM 归档已存在，macOS/BSD kqueue 尚未实现。

## 当前状态

**Linux RC / 功能已可收尾；跨平台 Phase 1 仍在推进。** 核心 Linux 模块与测试见 `src/`、`tests/`，证据矩阵见 `docs/evidence/ANIO_EVIDENCE.md`。Phase 1 对 libuv/Asio 的持平门禁在 [docs/BENCHMARKS.md](docs/BENCHMARKS.md) 中如实记录：仍有若干实测差距（特别是异步文件、DNS burst/warm-cache、重复 timer 与 io_uring TCP echo），Phase 2（+30–50%）尚未达成。AnLang 边界与 API 设计见 [docs/ANLANG.md](docs/ANLANG.md) 与 [docs/STDLIB_CONTRACT.md](docs/STDLIB_CONTRACT.md)。

## 路线图一览

| 阶段 | 目标 | 主要工作 |
|---|---|---|
| **0** | AnLang 基础 | AnLangCode 的 `std.os` 系统调用原语；AnLang 循环与定时器堆；解释器/原生 smoke；移除 C++ 引擎 |
| **1** | 功能对齐，**不慢于** libuv 与 Asio | AnLang 实现 io_uring/epoll/kqueue/IOCP；TCP/UDP/pipe/Unix socket；异步文件系统；DNS 线程池；取消；压力与 sanitizer 门禁；同条件基准矩阵 |
| **2** | **快 30–50%** | io_uring multishot/provided buffer/SQPOLL/注册文件、IOCP `GetQueuedCompletionStatusEx`/AcceptEx 池/RIO、kqueue 批处理、时间轮、slab/侵入式句柄、SIMD 扫描与拷贝 |

详细验收标准、负载矩阵与报告规则见 [docs/ROADMAP.md](docs/ROADMAP.md) 与
[docs/BENCHMARKS.md](docs/BENCHMARKS.md)。

## 架构

- 引擎：`src/anio.anl`（模块 `anio`）—— 循环状态、最小堆定时器、就绪事件与唤醒处理全部用 AnLang 编写，状态存于 `bytes` 缓冲；主线不含 C/C++ 循环代码。
- 系统调用边界：[AnLangCode](https://github.com/Antruly/AnLangCode) 中的 `std.os` —— `epoll_create/add/mod/del/wait`、就绪 token/events 读取、`eventfd_create/signal/drain`、`fd_close`、`fd_set_nonblock`、`errno`。这些包装保持极薄；后续 io_uring、kqueue、IOCP 原语也加入此处，引擎仍留在 AnLang。
- API 风格：在 AnLang 具备一等函数/闭包之前，初始 API 采用轮询/事件迭代式（`poll` + `ready_token/ready_events`）；标准库调度器与协程层在其上构造回调。
- 参考实现：libuv（跨平台句柄与测试）与 Asio（proactor/生命周期纪律），不复制代码。

详见 [docs/ANLANG.md](docs/ANLANG.md) 与 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 构建与测试

依赖：已构建的 AnLang 工具链（`anlangc`，含当前 `src/` 使用的 `std.os` 原语：epoll/timer/fd 包装以及 `io_uring_*`、socket/UDP、DNS、文件、pipe、signal、TLS 原语），来自 [Antruly/AnLangCode](https://github.com/Antruly/AnLangCode)，以及 Python 3 运行 smoke 套件。兼容性以 **AnLangCode `67ec7b3`（0.1.0，2026-12-22）** 或更新的 `main` 为准；更旧的检查点（如 `836510f`）缺少 `std.os` 的 io_uring 导出，会以 `FORMAT [ANL-IMPORT] imported name is not exported by target module` 失败。

```sh
make test
# 或显式指定：
ANLANG_ROOT=$HOME/AnLangCode python3 tests/anio_timer_smoke.py
```

测试会编译一个引用 `src/anio.anl` 的程序，分别用 `anlangc run`（解释器）和 `anlangc build`（原生）运行，验证一次性/重复/取消/顺序定时器、超时等待与停止释放。

## API

```lisp
(import "../src/anio.anl" (only loop_new loop_free loop_stop timer_start
                              timer_stop timer_count poll
                              ready_count ready_token ready_events))

(let loop (call loop_new))
(let id (call timer_start loop (const u64 50) (const u64 0)))
(let n (call poll loop (const i64 200)))   ; >= 1，ready_token(loop,0) == id
```

完整模块契约见 [docs/API.md](docs/API.md)。

## 性能基准

两阶段，同样条件：

1. **Phase 1 持平**：anio 至少与 libuv、Asio 一样快（吞吐 ≥ 0.97×、延迟 ≤ 1.05× 较优者；几何平均 ≥ 1.00×）。
2. **Phase 2 目标**：在 TCP echo、pipelined request/response、文件 IO 上，吞吐几何平均 **+30%–50%** 或 p99 延迟 **−30%–50%**，且没有任何一类低于 Phase 1 持平线。

测量方法、负载大小与报告规则见 [docs/BENCHMARKS.md](docs/BENCHMARKS.md)。没有结果文件与可复现命令的声明一律不算数。

## 与 AnLang 集成

- `anio` 作为普通 AnLang 模块被导入；标准库引用它，并把轮询循环接入协程调度器。
- Phase 1 一致性与持平门禁通过后，以 `ANLANG_ASYNC_BACKEND=anio` 选择该 provider；在此之前现有 fallback 保持全平台绿色。跟踪 issue：[Antruly/AnLang#19](https://github.com/Antruly/AnLang/issues/19)。

## 参与贡献

见 [CONTRIBUTING.md](CONTRIBUTING.md)、[GOVERNANCE.md](GOVERNANCE.md) 与 [SECURITY.md](SECURITY.md)。仓库门禁与 AnLang 项目一致：Conventional PR title、人工负责人 readiness、Linux CI、issue 模板与分支保护。

## 许可证

[MIT](LICENSE) © 2026 Antruly。基准参考实现说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)（libuv/Asio 仅作基准对比，本项目不分发也不链接它们）。
