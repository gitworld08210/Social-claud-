"""Twitter-clone social platform client.

A responsive client (legacy-Twitter UI shell) backed entirely by a real,
user-provided backend. All network interaction is mediated by the Backend
Integration Layer (``twitter_clone.bil``) so that feature behavior, state
models, and UI bindings remain stable when the concrete API spec is supplied.

There is no mock or fabricated data anywhere in the runtime path
(Requirement 3). Test-only fakes live exclusively under ``tests/fakes/``.
"""

__all__ = ["__version__"]

__version__ = "0.1.0"
