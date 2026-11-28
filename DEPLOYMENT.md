# Deployment and Production

There are 2 sides to gpmap deployment, code, and data

## Code Deployment

### Deploy Code Changes

Once you have merged in your changes to `main`, and the CI pipeline has been run, you are ready to deploy your code.  We use Docker Swarm to deploy our changes, docker swarm has a 'Leader' node.  This is the server that you have to run all the commands from.  It is currently the server which is called `ORACLE_SERVER` in the GitHub actions environment variables.

There are a series of scripts that help with managing deployment.  All of these scripts are copied over to the "main" oracle server

Docker swarm 

* `update_code_and_restart.sh`: this will run the docker swarm deployment script which will deploy the latest docker containers
* `update_data_update_code_restart.sh`: this is used when you have update the database files ([see this wiki](https://github.com/MRCIEU/genotype-phenotype-map/wiki/Pipeline-Output:-Sync-and-Backup)).  Copies over database files, updates containers, refreshes the redis cache.
* `rollback_data_update_code_restart.sh`: Takes old db files, and recopies them, updates containers


### Managing the GWAS Upload Queue

The 'process GWAS' pipeline allows users to upload their own data, there are a series of API endpoints that allow us to control this pipeline

* `./manage_queue.sh retry-dlq <guid>`: Retries a specific GWAS upload that failed
* `./manage_queue.sh delete-gwas <guid>`: Deletes GWAS from database, oracle bucket, and upload server
* `./manage_queue.sh delete-all-dlq`: Delete all messages from the DLQ
* `./manage_queue.sh cleanup-failed [older_than_days] [dry-run]`: Deletes the files and results of uploads that failed more than `older_than_days` (default 30) ago.  The `gwas_upload` row is kept, marked `deleted`.  Uploads still in the DLQ, the queue or in progress are skipped.  This runs monthly (see below), use `dry-run` to see what it would delete.


### Scheduled jobs (cron)

**Swarm has no built-in scheduler**, so the scheduled jobs run from cron on the **Swarm manager** (same host as `docker stack deploy`).  They are all defined in **`scripts/gpmap.cron`**, which CI copies to the server with the other scripts and the update scripts (`update_code_and_restart.sh`, `update_data_update_code_restart.sh`, `rollback_data_update_code_restart.sh`) install to `/etc/cron.d/gpmap` using `install_cron.sh`.  A rebuilt server therefore gets the jobs back on its first deploy, and changing a schedule is a normal code change.

| Job | Schedule | Script | Log |
| --- | --- | --- | --- |
| Renew SSL certificates | daily 06:30 | `refresh_ssl_certs.sh` | `/var/log/gpmap-refresh-ssl.log` |
| Remove unused docker images / containers | Sundays 07:00 | `cleanup_docker.sh` | `/var/log/gpmap-cleanup-docker.log` |
| Clean up GWAS uploads that failed over 30 days ago | 1st of the month 08:00 | `cleanup_failed_gwas_uploads.sh` | `/var/log/gpmap-cleanup-failed-gwas.log` |

Each job runs under `flock -n` so runs never overlap, and the scripts are run with `/bin/bash` so they don't need the executable bit.  The jobs run as root, because the scripts use `sudo docker`.

`refresh_ssl_certs.sh` runs **`certbot renew`** in a one-off container, then **`nginx -s reload`** on the running **`gpmap_frontend`** task so nginx picks up certs from `certbot/letsencrypt` without a rolling service restart.  The **`gpmap_certbot`** service stays at **0 replicas** (renew is not a long-running Swarm task).

If you previously added these jobs by hand with `sudo crontab -e`, remove those entries after the first deploy that installs `/etc/cron.d/gpmap`, so the jobs don't run twice.

Check what is scheduled with `cat /etc/cron.d/gpmap`, and run a job by hand with e.g. `./cleanup_failed_gwas_uploads.sh --dry-run`.


### Docker swarm errors

If there are problems when trying to update the docker swarm config / images, check here


* ```sudo docker stack ps gpmap --no-trunc```: Look at the "CURRENT STATE" and "ERROR" columns.  Rejected usually means scaling issue Preparing (for a long time) might mean failing to pull image.
* ```sudo docker service ps gpmap_api```
* ```sudo docker service logs -f --tail 50 gpmap_api```: you can also look at the container logs
* ```sudo docker service inspect gpmap_api --format '{{.Spec.TaskTemplate.ContainerSpec.Image}}'```: verify image version
* ```sudo docker service update --force gpmap_gwas_upload_worker```: if the upload worker just stopped.
* ```sudo docker service scale gpmap_api=0```: takes the API down (doesn't delete anything)


## Upload Server Configuration

You may want to increase the swap on each server, to do this
```
# 1. Create a 32GB file named 'extraswap' in the /oradiskvdb1/ mount
sudo fallocate -l 32G /oradiskvdb1/extraswap
# 2. Set strict permissions so only the root user can read it
sudo chmod 600 /oradiskvdb1/extraswap
# 3. Format the file to be used as swap
sudo mkswap /oradiskvdb1/extraswap
# 4. Activate the swap file immediately
sudo swapon /oradiskvdb1/extraswap
```
Then add this line to /etc/fstab: `/oradiskvdb1/extraswap none swap sw 0 0`


## Docker Swarm Configuration

To add another server to production, there is a [guide in the wiki](https://github.com/MRCIEU/genotype-phenotype-api/wiki/Public-Website-and-Oracle-Cloud) on how to deploy and configure an Oracle server.

Here are the steps after the server is available:

*Leave and Join A Docker Swarm*

To create a swarm, you must choose a server node to be a 'manager', and initalise the swarm

```
sudo docker swarm init --advertise-addr <private-ip-address-of-server>
sudo docker swarm update --task-history-limit 2
sudo docker swarm update --dispatcher-heartbeat 60s #this is so if the upload worker doesn't restart too quickly if temporarily unresponsive
```

You will also need to manually create the network

```docker network create --driver=overlay --attachable gpmap_network```

This will create a `sudo docker swarm join` command, for you to copy, and run on the node you want to join the swarm.  You will also want to create a label for the new node.  You can get that join command again by `sudo docker swarm join-token worker`

```sudo docker node update --label-add type=<api|upload> <name_of_node>```

We currently have two types of nodes, one to run the api/nginx/redis, and the other to run the upload worker.  Add the new box to one of these.

* Check membership of swarm `sudo docker node ls`
* List what is running on the stack: `sudo docker stack ps gpmap`
* Run to leave a docker swarm: `sudo docker swarm leave`
* Destroy the docker stack and start again: `sudo docker stack rm gpmap`
