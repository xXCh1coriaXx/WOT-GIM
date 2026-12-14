"""Exact local API dispatch. Authentication and body parsing belong to the HTTP handler."""

_routes = {}


def route(method, path):
    def register(endpoint):
        key = method, path
        if key in _routes:
            raise ValueError(f"Duplicate route {method} {path}")
        _routes[key] = endpoint
        return endpoint
    return register


def dispatch(handler, method, path, data):
    endpoint = _routes.get((method, path))
    if endpoint is None:
        return False
    endpoint(handler, data)
    return True
