🔖 [Documentation Home](../README.md) > Operations

# Operations

Running zrb for a team: serving the web UI, wiring it into a pipeline, shipping your own branded CLI, reading its logs, and moving to a new release. Start here when zrb leaves your laptop.

## Pages

| Page | Read it when you want to… |
| --- | --- |
| [Web UI](web-ui.md) | Give a team a browser interface to your tasks, put a login on it, and brand it |
| [CI/CD](ci-cd.md) | Run zrb tasks in GitHub Actions, GitLab CI/CD or Bitbucket Pipelines with the official image |
| [White-labeling](white-labeling.md) | Ship your tasks as your own command (`acme` instead of `zrb`) with your own banner and variable prefix |
| [Logging](logging.md) | Turn up verbosity, keep log lines in a file, or find where run history is stored |
| [Upgrading](upgrading.md) | Learn what to change when moving to a newer 4.x release |
| [Upgrading History](upgrading-history.md) | Migrate from 1.x, 2.x or 3.x |

## Which page for which job?

- **"Other people should run my tasks."** [Web UI](web-ui.md) for a browser, [White-labeling](white-labeling.md) for an installable command, [CI/CD](ci-cd.md) for automatic runs.
- **"Something failed and I cannot see why."** [Logging](logging.md).
- **"A new release broke my setup."** [Upgrading](upgrading.md).
- **"I have not installed zrb yet."** [Installation](../get-started/installation.md).
- **"I want to change how zrb works, not run it."** [Extending zrb](../extending-zrb.md).

## Related

- [Installation](../get-started/installation.md) — install, upgrade and uninstall commands
- [Environment Variables](../configuration/env-vars.md) — every setting these pages mention, with its default
- [Changelog](../changelog/README.md) — what each release changed
- [Extending zrb](../extending-zrb.md) — change zrb's behaviour rather than operate it
- [Agent](../agent/README.md) — the agent section index
- [Tasks](../tasks/README.md) — the tasks section index

---

🔖 [Documentation Home](../README.md) > Operations
