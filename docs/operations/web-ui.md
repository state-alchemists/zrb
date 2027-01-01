🔖 [Documentation Home](../README.md) > [Operations](README.md) > Web UI

# Web UI

The same tasks and groups you run from a terminal, in a browser: an input form per task, a dependency graph, the logs and the result. Read this page to start the server, put it behind a login, and brand it.

## Table of Contents

- [How do I start the server?](#how-do-i-start-the-server)
- [How do I expose it to other machines?](#how-do-i-expose-it-to-other-machines)
- [What does the UI show?](#what-does-the-ui-show)
- [How do I turn on login?](#how-do-i-turn-on-login)
- [How do I define users in code?](#how-do-i-define-users-in-code)
- [How do I check users against my own store?](#how-do-i-check-users-against-my-own-store)
- [How do I change the look?](#how-do-i-change-the-look)
- [Related](#related)

## How do I start the server?

```bash
zrb server start
```

The server binds to `127.0.0.1`, so only your machine reaches it, at `http://localhost:21213`. To change the port:

```bash
export ZRB_WEB_HTTP_PORT=8000
zrb server start
```

## How do I expose it to other machines?

Set `ZRB_WEB_HTTP_HOST` to an address other machines can reach, for example `0.0.0.0` for a LAN or a container network.

```bash
export ZRB_WEB_HTTP_HOST=0.0.0.0
zrb server start
```

Binding beyond loopback exposes task execution, which is arbitrary command execution, to anyone who can reach the host. So `zrb server start` refuses to start on a non-loopback host unless all of these hold:

| Requirement | Why |
| --- | --- |
| `ZRB_WEB_AUTH_ENABLED=1` | Without it there is no login at all |
| `ZRB_WEB_SUPER_ADMIN_PASSWORD` is non-empty, not the default, and at least 12 characters | It is the only thing between the network and your shell |
| `ZRB_WEB_SECRET_KEY` is non-empty, not the default, and at least 32 characters | It signs the session tokens; a short key is forgeable |

- **Every failing credential is listed at once**, and "not the default" is not enough on its own: an empty or one-character value is rejected too.
- **Loopback is exempt:** `127.0.0.1`, `127.0.0.2`, `::1`, its expanded form `0:0:0:0:0:0:0:1`, and `localhost`. A hostname that cannot be proven loopback-only counts as exposed.
- **There is no override flag.** The alternative to meeting the requirements is a loopback bind behind your own reverse proxy.

## What does the UI show?

Open the address in a browser to see every task and group you defined.

- **Task browsing:** the same hierarchy as the CLI.
- **Input forms:** generated from each task's [inputs](../tasks/inputs.md).
- **Execution:** run a task from the page.
- **Monitoring:** the dependency graph coloured by task status, the run timeline, the result and the logs.

![Zrb Web UI](https://raw.githubusercontent.com/state-alchemists/zrb/main/_images/zrb-web-ui.png)

Run history comes from the session records described in [Logging → Session log directory](logging.md#session-log-directory).

## How do I turn on login?

Authentication is experimental and off by default. That is safe because the server binds to loopback unless you change `ZRB_WEB_HTTP_HOST`.

```bash
export ZRB_WEB_AUTH_ENABLED=1
zrb server start
```

Two accounts exist out of the box:

| User | Username | Password | Access |
| --- | --- | --- | --- |
| Guest | `user` (`ZRB_WEB_GUEST_USERNAME`) | none; anyone not logged in | Only `guest_accessible_tasks` |
| Super admin | `admin` (`ZRB_WEB_SUPER_ADMIN_USERNAME`) | `admin` (`ZRB_WEB_SUPER_ADMIN_PASSWORD`) | Every task |

Change the admin password and `ZRB_WEB_SECRET_KEY` before deploying anywhere shared. Token lifetimes, cookie names and the other knobs are in [Web UI configuration](../configuration/env-vars.md#web-ui-configuration-experimental).

Auth cookies are `HttpOnly`, `Secure` and `SameSite=Lax`.

- **HTTPS:** browsers send `Secure` cookies only over HTTPS. `http://localhost` counts as secure, so local work is unaffected. Terminate TLS in front of zrb for anything else.
- **Plain HTTP on a non-localhost host:** set `ZRB_WEB_AUTH_SECURE_COOKIES_ENABLED=off`, or browsers silently drop the cookies and login looks broken.
- **Token types:** only access tokens authenticate a request. A refresh token can only be exchanged at the refresh endpoint.

## How do I define users in code?

Register users and the tasks they may run from `zrb_init.py`:

```python
from zrb import User, web_auth_config

web_auth_config.enable_auth = True

web_auth_config.add_user(
    User(
        username="ace",
        password="ultramanNumber5",
        accessible_tasks=["encode-base64", "throw-dice"],
    )
)

web_auth_config.guest_accessible_tasks = ["throw-dice"]
```

- **`User` fields:** `username`, `password`, `accessible_tasks` (task objects or names), `is_super_admin` (every task) and `is_guest` (marks the not-logged-in user).
- **Duplicates:** `add_user` raises `ValueError` for a username already taken.
- **Settings in code:** every authentication setting is also a read/write property on `web_auth_config`, and it wins over the matching environment variable. The properties are `enable_auth`, `secret_key`, `secure_cookies`, `access_token_expire_minutes`, `refresh_token_expire_minutes`, `access_token_cookie_name`, `refresh_token_cookie_name`, `super_admin_username`, `super_admin_password`, `guest_username` and `guest_accessible_tasks`. The startup check that refuses an insecure bind reads these effective values.

A runnable version is [`examples/web-auth`](../../examples/web-auth/README.md).

## How do I check users against my own store?

To look users up in a database or LDAP instead of registering them up front, set `find_user_by_username_callback`. It receives a username and returns a `User` or `None`. zrb asks it first, and falls back to the registered users when it returns `None`.

A plain `User` compares `password` with the typed one as plain text, so never return a stored password that way. Return a `User` subclass whose `is_password_match` checks your stored hash. Login calls that method:

```python
import hashlib
import hmac

from zrb import User, web_auth_config


class HashedUser(User):
    salt: bytes = b""

    def is_password_match(self, password: str) -> bool:
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), self.salt, 600_000)
        return hmac.compare_digest(self.password, digest.hex())


def find_user(username: str) -> User | None:
    row = my_db.get_user(username)  # your own lookup
    if row is None:
        return None
    return HashedUser(
        username=row.name,
        password=row.password_hash,  # hex PBKDF2 digest, never the password
        salt=row.salt,
        accessible_tasks=row.tasks,
    )


web_auth_config.find_user_by_username_callback = find_user
```

## How do I change the look?

Set environment variables; none needs code.

- **Text:** `ZRB_WEB_TITLE` (tab title), `ZRB_WEB_JARGON` (homepage tagline), `ZRB_WEB_HOMEPAGE_INTRO` (intro text).
- **Icon:** `ZRB_WEB_FAVICON_PATH`.
- **Styling:** `ZRB_WEB_CSS_PATH` and `ZRB_WEB_JS_PATH` take colon-separated file lists (semicolon on Windows), and `ZRB_WEB_COLOR` picks a [Pico CSS](https://picocss.com/docs/version-picker) theme colour by name (`amber`, `red`, `blue`, ...).

Defaults and the full list are in [Web UI configuration](../configuration/env-vars.md#web-ui-configuration-experimental). To rename the whole product, see [White-labeling](white-labeling.md).

## Related

- [Operations](README.md) — the other pages on running zrb for a team
- [Web UI configuration](../configuration/env-vars.md#web-ui-configuration-experimental) — every `ZRB_WEB_*` variable with its default
- [Inputs](../tasks/inputs.md) — what the generated forms are built from
- [White-labeling](white-labeling.md) — ship the UI and CLI under your own name
- [CI/CD](ci-cd.md) — the Docker image runs `zrb server start` when given no command
- [Logging](logging.md) — the session records the UI reads
- [`examples/web-auth`](../../examples/web-auth/README.md) — runnable authentication setup
- [Your First Pipeline](../get-started/first-pipeline.md) — a short tour that ends in the UI
- [Custom UI](../agent/custom-ui.md) — connect the agent to your own front end
- [Choosing a harness](../agent/harness-comparison.md) — when zrb fits, compared with other agent harnesses
- [Built-in tasks](../tasks/builtin-tasks.md) — the ready-made tasks zrb ships

---

🔖 [Documentation Home](../README.md) > [Operations](README.md) > Web UI
