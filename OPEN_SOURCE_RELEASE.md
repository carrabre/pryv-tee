# Open-source release checklist

The reviewed local repository uses a privacy-preserving initial commit. Do not
make the existing hosted repository public: its server-side refs and retained
objects may still contain the former private history.

## Required owner actions

- [ ] Confirm that the MIT License and the contributor copyright notice match
      the intended ownership and licensing decision.
- [ ] Confirm permission to use the Pryv name under `TRADEMARKS.md`.
- [ ] Publish this sanitized repository to a new empty remote, or replace every
      branch and tag on the existing private remote with the sanitized refs.
- [ ] Review and remove sensitive hosted releases, artifacts, CI logs, pull
      request patches, issues, discussions, wiki pages, packages, Pages sites,
      caches, forks, and retained objects.
- [ ] Enable private vulnerability reporting, Dependabot alerts, secret
      scanning, and protected-branch checks.
- [ ] Publish the security contact described in `SECURITY.md`.
- [ ] Confirm the bundled and runtime third-party notices before distributing
      container images or native binaries.

## Final verification

Run these checks from a fresh clone of the exact repository that will be made
public:

```bash
make check
make audit
git for-each-ref
git fsck --full --no-reflogs --unreachable
git status --short
```

The application must be explicitly configured before it can contact external
providers. Tests use synthetic provider backends and reject non-loopback
network access.
