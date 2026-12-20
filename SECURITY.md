# Security Policy

## Supported versions

Security fixes target the latest `main` and the latest tagged release. anio is
pre-alpha; until the first tagged release, fixes land on `main`.

## Reporting a vulnerability

Do not disclose vulnerabilities in a public issue. Use **Report a vulnerability**
in the repository's **Security** tab and include the revision, OS/architecture,
backend (`epoll`, `io_uring`, `kqueue`, `IOCP`), a minimal reproduction, impact
and any suggested mitigation. Remove credentials and private data from logs.

## Security boundary

anio is a native library that performs I/O with the invoking process's
permissions. It is not a sandbox or a capability system.

- **Handles are opaque and validated.** Invalid, stale, double-closed or
  cross-loop handles are rejected with error codes; callbacks are guaranteed to
  fire at most once for an operation.
- **Buffers are explicit and bounded.** Every API call carries buffer pointers
  and lengths; no API assumes NUL-terminated binary payloads. Callers must keep
  buffers alive until their completion callback runs.
- **Platform kernels are trusted.** io_uring, epoll, kqueue and IOCP are trusted
  as part of the OS; a compromised kernel or sandbox policy that permits some
  ring operations and not others is outside the library's boundary. `io_uring`
  setup failures fall back to epoll; sandbox denials must surface as errors, not
  crashes.
- **TLS is a transport hook, not a bundled implementation.** Certificate and
  cipher policy is the responsibility of the TLS provider (OpenSSL/mbedTLS)
  wired through the API.
- **No telemetry or network access of its own.** The library only performs I/O
  requested through its API.
- **DNS and filesystem fallback workers** are bounded and never run user
  callbacks on worker threads; callbacks are dispatched on the owning loop.

## Crypto notice

anio does not implement cryptographic primitives. Any TLS/crypto integration
uses external libraries and has not been independently audited here.
