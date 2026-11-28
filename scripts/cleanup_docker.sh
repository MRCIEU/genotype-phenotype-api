#!/bin/bash
set -e

# Scheduled weekly by scripts/gpmap.cron (installed to /etc/cron.d/gpmap on the Swarm manager by install_cron.sh)

echo "Cleaning up old docker images and containers"
sudo docker image prune -a -f
sudo docker container prune -f -a
sudo docker builder prune -f

echo "Done"