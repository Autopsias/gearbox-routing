# Security policy

Report a security problem in private. Do not open a public issue.

## Reporting a vulnerability

Use GitHub's private vulnerability reporting on this repository: open the `Security` tab and
choose `Report a vulnerability`. Only the maintainers see the report.

Include:

- the affected script and version,
- the steps to reproduce it, ideally with a throwaway `--claude-home`, never a live install,
- the impact that you think it has.

## In scope

The guard scripts, the resolver, and the install and uninstall paths. For example:

- a way to make `install.sh` write outside its target,
- a way to make `verify-routing.sh` report a false PASS.

Gearbox is a policy file with shell and Python guard scripts, not a network service. The
most realistic risk is local. A crafted `model-routing.yaml` or fixture could cause path
traversal, overwrite files outside `--claude-home`, or pass a guard that should fail.

## Not in scope

The example provider profiles (anthropic, openai, gemini, zai) are not a security boundary.
They are dated examples of model and price data. A wrong or old value is a normal issue,
unless it causes an unsafe code path. See [docs/PROVIDERS.md](docs/PROVIDERS.md).

## What to expect

We aim to acknowledge a report within a few days. We aim to release a fix or mitigation
before any public disclosure. A small community maintains Gearbox, so follow up if you do
not hear back.
