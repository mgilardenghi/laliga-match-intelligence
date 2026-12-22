#!/usr/bin/env bash
# Runs the integration suites in parallel against one throwaway PostgreSQL.
# Each run has its own container name and host port, so runs can overlap.
# `make test-integration` passes TEST_DB_IMAGE.
set -euo pipefail

: "${TEST_DB_IMAGE:?}"

declare -A suites=([api]=apps/api/tests [worker]=apps/worker/tests [core]=packages/core/tests)

logs=$(mktemp -d)
container="lmi-test-db-$$-$RANDOM"
declare -A pids=()

cleanup() {
	trap "" HUP INT TERM
	kill "${pids[@]}" 2>/dev/null || true
	setsid -w docker rm -fv "$container" >/dev/null 2>&1 || true
	rm -rf "$logs"
}

trap cleanup EXIT
# `timeout` signals the script and then its whole process group. A second signal
# must not end the cleanup that the first one started, and docker runs in its own
# session, so a container is never half created when the cleanup removes it.
trap 'exit 130' HUP INT TERM

setsid -w docker run -d --name "$container" --label lmi-test-db -p 127.0.0.1::5432 \
	--tmpfs /var/lib/postgresql \
	-e POSTGRES_USER=lmi -e POSTGRES_DB=lmi -e POSTGRES_PASSWORD=placeholder \
	"$TEST_DB_IMAGE" >/dev/null
port=$(docker port "$container" 5432/tcp | head -n 1)
port=${port##*:}

ready=0
for _ in $(seq 1 60); do
	if docker exec "$container" pg_isready -q -h 127.0.0.1 -U lmi -d lmi 2>/dev/null; then
		ready=1
		break
	fi
	sleep 1
done
if [ "$ready" -eq 0 ]; then
	echo "the test database did not become ready" >&2
	exit 1
fi

export LMI_ALLOW_DESTRUCTIVE_TESTS=1 POSTGRES_HOST=127.0.0.1 POSTGRES_PORT="$port"
export POSTGRES_USER=lmi POSTGRES_PASSWORD=placeholder

# One database per suite: each drops and recreates its own, and the template
# names derive from it. It is created here because some tests connect before
# any fixture has created it.
for suite in "${!suites[@]}"; do
	docker exec "$container" createdb -U lmi "lmi_$suite"
done

for suite in "${!suites[@]}"; do
	POSTGRES_DB="lmi_$suite" uv run pytest -m integration "${suites[$suite]}" \
		>"$logs/$suite" 2>&1 &
	pids[$suite]=$!
done

failed=()
for suite in "${!suites[@]}"; do
	if wait "${pids[$suite]}"; then
		echo "== $suite: passed"
		tail -n 1 "$logs/$suite"
	else
		failed+=("$suite")
		echo "== $suite: FAILED"
		cat "$logs/$suite"
	fi
done
echo "== wall time: ${SECONDS}s"

if [ "${#failed[@]}" -gt 0 ]; then
	echo "integration tests failed in: ${failed[*]}" >&2
	exit 1
fi
