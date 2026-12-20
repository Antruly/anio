# Disclaimer

anio is a systems library for lawful software development. You are responsible
for the software that uses it and for the I/O it performs with your permissions.

The project does not support or help with malware, unauthorised network access,
or bypassing access controls. The library does not sandbox user code and does not
validate the semantics of protocols built on top of it.

anio is pre-alpha. Platform backends are enabled progressively; a backend that is
compiled but incomplete returns an explicit error or null factory result rather
than pretending to work. Do not deploy pre-alpha builds in production without
your own review, testing and security assessment.

Performance numbers are measurements on one machine and workload at a given
commit; they are not guarantees. See [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

The software is licensed under the [MIT License](LICENSE), without warranty of
any kind.
