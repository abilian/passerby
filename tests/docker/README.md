# Docker-based tests

Runs the test suite against PostgreSQL, with both the database and the tests in containers: it needs nothing but Docker.

```bash
make test-postgres-docker
```

The code is copied into the image (not bind-mounted), so it also works with a remote Docker context.

CI (`.builds/alpine.yml`) adds `compose.host-network.yaml`, which puts every container on the host network: creating a Docker network hangs on builds.sr.ht. PostgreSQL then uses the host's port 5432. The Makefile runs `docker-compose`; with Compose as a Docker plugin, pass `DOCKER_COMPOSE="docker compose"`.

To run a subset of the tests:

```bash
docker-compose -f tests/docker/compose.yaml run --rm --build tests-postgres pytest -q tests/b_integration/liveness
docker-compose -f tests/docker/compose.yaml down
```

The tests that use a database (`db_session` and `engine` in `tests/b_integration/conftest.py`, the migrations' test, the end-to-end tests) run on that server. The tests that only show on PostgreSQL, such as the row locks of `tests/b_integration/liveness/test_checks.py`, are skipped on SQLite.
