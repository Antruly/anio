# Governance

anio is a small project with a deliberately simple decision process.

## Roles

**Maintainer.** Merges to `main`, publishes releases and tags, and holds the
final say on the public AnLang API, platform support and performance targets.
The maintainer is the only role that can approve an API break, a new backend
dependency, or a change to the benchmark methodology.

**Contributor.** Anyone who opens an issue, design discussion, benchmark result
or pull request.

## Decision process

| Decision | Process |
| --- | --- |
| Bug fix, test, documentation | Pull request reviewed and merged by the maintainer |
| Platform backend or handle implementation | Pull request with tests on the affected platform or documented CI matrix coverage |
| Public AnLang API change | Design discussion first, then a PR updating `docs/API.md` and `docs/ANLANG.md` |
| New external dependency or build requirement | Design discussion and maintainer scope decision first |
| Performance optimization | PR with reproducible before/after result files; merged only if it keeps functional and sanitizer gates green |
| Benchmark methodology or target change | Design discussion; recorded in `docs/BENCHMARKS.md` with rationale |

## Decision standards

- Decisions rest on evidence: observed runs, source, and recorded unknowns.
- Phase 1 parity and Phase 2 30–50% targets are gates, not slogans. A missed
  target is reported with measured numbers, not hidden.
- Platform claims without CI or local evidence are marked unverified.
- Unresolved scope, safety or lifetime questions default to **no** until
  clarified.

## Releases

Semantic versioning; pre-1.0 minors mark phases. Release notes come from
conventional commits in [CHANGELOG.md](CHANGELOG.md).

## AI agents

Agents may propose changes and run verification. They do not own a pull
request, do not approve changes, and do not tick author readiness declarations.
See [CONTRIBUTING.md](CONTRIBUTING.md#pull-request-ownership-and-readiness).
