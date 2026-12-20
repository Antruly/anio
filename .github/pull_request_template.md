<!--
PR title: type(optional-scope): imperative outcome
The title becomes the squash-merge commit subject and the changelog entry.

Agents: leave the Author readiness declarations for the human owner.
-->

## Summary

<!-- What problem does this solve, for a caller or a maintainer? Link issues with "Fixes #123". -->

## Problem and expected behavior

<!-- Smallest trigger; the contract it violates or the capability it adds. -->

## Change and scope

<!-- Approach, why it fits the backend/ABI architecture, and what is intentionally
not included. Note any companion AnLang/AnLangCode change and link it. -->

## Contract, platform and safety impact

- Changed public AnLang API or syscall boundary:
- Backend/scope affected (`epoll` / `io_uring` / `kqueue` / `IOCP` / loop / timers):
- Handle ownership, cancellation or close-while-pending semantics:
- Buffer lifetime and bounds rules:
- Platform coverage (tested locally / CI matrix / unverified):
- Benchmarks impacted (attach result file if performance changed):

Expected effects:

- [ ] Pure internal change; public API unchanged.
- [ ] Adds a native OS operation or thread-pool worker.
- [ ] Changes handle lifetime, cancellation or wakeup semantics.
- [ ] Documentation or tests only.
- [ ] Not sure yet; needs maintainer guidance.

## Evidence and validation

<!-- Commands actually run and their raw results; distinguish observed vs derived. -->

- Commands run and results:
- Platform / compiler / kernel:
- Remaining proof gaps:

## Author readiness

<!-- The human owner fills this in before requesting review. Agents leave unchecked.

Human owner: @GitHub-handle -->

- [ ] I reviewed the final diff and relevant existing code, understand the change and its edge cases, and take responsibility for the complete PR, including AI-assisted work.
- [ ] I checked the evidence above, confirmed it supports the current change, and recorded meaningful validation gaps.
- [ ] I declare this PR ready for initial maintainer review.
