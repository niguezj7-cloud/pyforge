#!/usr/bin/env bash
# Usage: tools/retry.sh <attempts> <command> [args...]
# Maven Central sometimes answers HTTP 429 (Too Many Requests) to GitHub's shared runner IPs, which fails a
# Gradle build for no fault of ours. Retry a few times with a growing pause (RETRY_SLEEP seconds x attempt).
n=$1
shift
pause=${RETRY_SLEEP:-45}
for i in $(seq 1 "$n"); do
  "$@" && exit 0
  echo "attempt $i/$n failed: $*"
  if [ "$i" -lt "$n" ]; then sleep "$(awk "BEGIN{print $pause * $i}")"; fi
done
exit 1
