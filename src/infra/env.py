def env_get(env, name: str, default=None):
    """Read a var/secret/binding from the Workers env, returning `default` if it isn't set."""
    try:
        value = getattr(env, name)
    except AttributeError:
        return default
    return default if value is None else value
