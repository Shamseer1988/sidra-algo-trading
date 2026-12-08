#!/bin/sh
# Every 10 min: worker CPU/mem, VM disk, Z2 package temperature is read from Beszel; log only.
S=$(docker stats --no-stream --format "{{.CPUPerc}} {{.MemUsage}}" sidra-research-research-worker-1 2>/dev/null)
D=$(df -h / | awk "NR==2{print \$5}")
L=$(docker logs --tail 1 sidra-research-research-worker-1 2>&1 | grep -oE "\"(event|status)\": \"[^\"]+\"" | tr "\n" " ")
echo "$(date +%F\ %H:%M) worker[$S] disk[$D] last[$L]" >> /opt/sidra/watch.log
