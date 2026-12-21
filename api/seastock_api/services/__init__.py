"""Outside services and the security helpers. Each service module has a provide_*() dependency that
returns the configured client or answers 503 "<service>-not-configured", so tests can swap it."""
