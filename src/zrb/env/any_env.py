"""An environment declaration a task can write onto a context.

One method: take the shared context and put this declaration's variables on its
`env`. `Env` declares one, `EnvMap` several, and `EnvFile` a whole dotenv file."""

from abc import ABC, abstractmethod

from zrb.context.any_shared_context import AnySharedContext


class AnyEnv(ABC):
    @abstractmethod
    def update_context(self, shared_ctx: AnySharedContext):
        """Write this env's variables onto `shared_ctx.env`.

        Called during task setup; later envs overwrite earlier ones on a name
        collision.
        """
