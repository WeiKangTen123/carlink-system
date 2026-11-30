"""Operations helpers: health checks (health.py) and the deploy's in-container
smoke check (smoke.py). Kept free of heavy imports: the container
healthchecks run `python -m app.ops.health` every half minute."""
