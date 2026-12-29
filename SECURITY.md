# Security policy

## Supported versions

| Version | Fixes |
|---|---|
| 2.x | yes |
| 1.x | no |

## Reporting a problem

Please do not open a public issue for a security problem. Use
**Security, then Report a vulnerability** on the GitHub repository, with steps to reproduce.

## Releases

Release files are built by GitHub Actions from a tag and come with a provenance statement and a
list of dependencies (SBOM). To check a download:

```bash
gh attestation verify limit_break-2.0.0-py3-none-any.whl --repo ullamua/limit-break
```

The threat model is in [docs/security.md](docs/security.md).
