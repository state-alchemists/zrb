# Web Auth Example

Docs: [Web UI](../../docs/operations/web-ui.md#how-do-i-turn-on-login)

Shows how to configure authentication for Zrb's web UI.

## Quick Setup

```python
from zrb import User
from zrb.config.web_auth_config import web_auth_config

# Enable authentication
web_auth_config.enable_auth = True

# Add users
web_auth_config.add_user(
    User(
        username="boss",
        password="secret",
        is_super_admin=True,  # All tasks
    )
)

# Set guest-accessible tasks
web_auth_config.guest_accessible_tasks = ["public-task"]
```

## Running

```bash
cd examples/web-auth

# Start web UI (port defaults to 21213; override with ZRB_WEB_HTTP_PORT)
ZRB_WEB_HTTP_PORT=8000 zrb server start

# Access http://localhost:8000
```

## User Configuration

### Full Access User

```python
# "admin" is taken by the built-in super-admin; pick another name.
User(
    username="boss",
    password="boss123",
    is_super_admin=True,  # All tasks
)
```

### Limited Access User

```python
User(
    username="jack",
    password="jack123",
    accessible_tasks=["hello", "greet"],  # Only these
)
```

### Guest Access

```python
# Tasks visible to unauthenticated users
web_auth_config.guest_accessible_tasks = ["hello"]
```

## Access Matrix

| User | Tasks |
|------|-------|
| Guest | `hello` |
| `jack` | `hello`, `greet` |
| `boss` | ALL (`is_super_admin=True`) |
| `admin` (built-in super-admin, password `admin` unless `ZRB_WEB_SUPER_ADMIN_PASSWORD` is set) | ALL |

## Authentication Flow

```mermaid
flowchart TB
    Browser -->|Request| WebUI["Web UI"]
    WebUI --> Login["Login Page<br />(if needed)"]
    Login --> Check["Check ACL<br />for Task"]
    Check --> Run["Run Task<br />(if OK)"]
```

## Key Concepts

| Concept | Description |
|---------|-------------|
| `enable_auth` | Turn on authentication |
| `add_user()` | Add a user |
| `accessible_tasks` | Tasks user can run, by task name or task object (no wildcard) |
| `is_super_admin` | Grant access to all tasks |
| `guest_accessible_tasks` | Public tasks |

## Security Notes

1. **Use strong passwords** in production
2. **Limit guest access** to non-sensitive tasks
3. **Use environment variables** for credentials:

```python
import os

web_auth_config.add_user(
    User(
        username="boss",
        password=os.environ.get("BOSS_PASSWORD", "change-me"),
        is_super_admin=True,
    )
)
```

4. **HTTPS is required for non-localhost.** Auth cookies are issued with `HttpOnly`, `Secure`, and `SameSite=Lax`. The `Secure` flag means browsers only send them over HTTPS — modern browsers treat `http://localhost` as a secure context (so local dev works), but any non-localhost deployment must terminate TLS in front of Zrb or cookie-based login will silently fail.
5. **Tokens.** Only *access* tokens authenticate a request; a *refresh* token is accepted solely at the refresh endpoint. Passwords are compared in constant time, but are stored as configured (plaintext) — keep them in env vars / a secret store, never in source.
6. **Change the defaults.** The built-in super-admin is `admin` / `admin`, and tokens are signed with the secret key `zrb`. Set `ZRB_WEB_SUPER_ADMIN_PASSWORD` and a long random `ZRB_WEB_SECRET_KEY` before exposing the server.
