# Genotype-phenotype Map Website

![CI Tests](https://github.com/MRCIEU/genotype-phenotype-api/actions/workflows/main.yml/badge.svg)

This is the repository that hosts code for the website (frontend and backend) for the Genotype-phenotype Map project.  More information about the project can be found [here](https://github.com/MRCIEU/genotype-phenotype-map/wiki) and the website can be found [here](https://gpmap.opengwas.io).

## Background

Using [fastapi](http://fastapi.tiangolo.com) framework with a postgres database to store genotype-phenotype map data.

## Overview

![General Architecture of the Genotype-phenotype Map](architecture.jpg)

## Setup and Running

### Development

You will need to have the following installed:

- [Docker](https://docs.docker.com/get-docker/) and/or [Docker Compose](https://docs.docker.com/compose/install/)
- [Python 3.12](https://www.python.org/downloads/)
- Node.js (v20.0.0 or higher), preferably using [nvm](https://github.com/nvm-sh/nvm)

1. Clone the repository:

   ```
   git clone https://github.com/mrcieu/genotype-phenotype-api.git
   cd genotype-phenotype-api
   ```

2. Create the `.env` files

   There are 2 `.env` files, one for frontend and one for backend.

   It's easiest to use the `.env.test` file as a template.  This will use a small curated set of test databases in `tests/test_data/`

   * `cp .env.test .env`
   * `cp frontend/.env.test frontend/.env`

3. Run the code using docker compose:

   The are two docker compose profiles, `web` and `all`.

   * `docker-compose up api redis frontend`: runs the website, API, and redis
   * Add `--detach` if you want to run in the background, and `--build` if you want to build the images from scratch
   * `docker-compose up api redis frontend gwas_upload_worker`: runs above and the gwas upload worker

   Docker compose will start the following services:
   * The frontend will be available at `http://localhost:5173`
   * The API will be available at `http://localhost:8000`
   * Redis will be available at `redis://redis:6379`
   * A pipeline worker, which will be built from [this repository](https://github.com/MRCIEU/genotype-phenotype-map), and pulled from docker hub

   Both the frontend and backend will reload when code changes are detected.

   If you don't want to use docker, you can run the frontend and backend separately.
   
   Frontend: 
   * `npm install #only needed once`
   * `npm run dev #to run the frontend service`

   Backend:
   * `python -m venv .venv #only needed once`
   * `source .venv/bin/activate #every time you open a new terminal`
   * `pip install -r requirements.txt #only needed once, or every time requirements.txt changes`
   * `uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload`

4. Committing and pushing code

  The repository comes with unit/integration tests and formatting and linting checks.  These are run in the CI pipeline, so please ensure they are passing.

  * Python: linting and formatting is performed using [ruff](https://docs.astral.sh/ruff/), please run these before pushing
    * `ruff format`
    * `ruff check`
  * Python integration tests: there are a suite of high level tests as API calls using [pytest](https://docs.pytest.org/en/stable/).  If you are adding another API endpoint or functionality, please add a test accordingly.  To run the tests:
    * `pytest`
  * Javascript: Linting and formatting is performed using (ESLint)[https://eslint.org/] and (Prettier)[https://prettier.io/docs/], please run these before pushing
    * `cd frontend`
    * `npm run lint` and `npm run lint:fix`
    * `npm run format`

**Possible Issues:**

Segmentation fault: If you are getting segmentation fault errors when building the frontend, try running docker compose with BUILDKIT disabled: `DOCKER_BUILDKIT=0 docker-compose --profile all up --build`

strconv.Atoi: parsing "": invalid syntax: If you are getting this error, try running `docker system prune`, then rebuild and remove orphans: `docker-compose --profile all up --build --remove-orphans`

## Running a specific GP map version locally

The data behind the GP map is updated over time, and coloc group and rare result ids change between map versions. To reproduce results from an earlier map version, run that version on your own machine with [`scripts/gpmap_local.sh`](scripts/gpmap_local.sh). It needs Docker (with the compose plugin) and curl, and can be downloaded on its own:

```bash
curl -O https://raw.githubusercontent.com/MRCIEU/genotype-phenotype-api/main/scripts/gpmap_local.sh
bash gpmap_local.sh --list
bash gpmap_local.sh --map-version 1.0.0 --api-version 1.1.0
bash gpmap_local.sh --map-version 1.0.0 --down
```

It downloads that map version's databases from the public `gp_map_public` bucket (`db/<map_version>/`), then starts the API (port 8000), the website (port 8080) and Redis. `/v1/info/version` reports the API version, the map version and the git SHA of the API build; record these with your results (`gpmapr::gpmap_version()`, `gpmappy.gpmap_version()`) so they can be passed back to the script. Run `bash gpmap_local.sh --help` for the other options. GWAS uploads don't work in a local copy.

## Production



## Continuous Integration and Deployment

The project includes a GitHub Actions workflow for Continuous Integration and Deployment. On each push to the main branch, it will:

1. Run the unit tests
2. Build a Docker image
3. Push the image to Docker Hub

For more information around deployment and data management, please [see the deployment page](DEPLOYMENT.md), and read up on the [oracle server hosting](https://github.com/MRCIEU/genotype-phenotype-api/wiki/Public-Website-and-Oracle-Cloud).

Specific README for the [frontend can be found here](frontend/README.md)

## Contributing

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/AmazingFeature`)
3. Commit your changes (`git commit -m 'Add some AmazingFeature'`)
4. Push to the branch (`git push origin feature/AmazingFeature`)
5. Open a Pull Request

## License

We have released the GPMap under the [AGPLv3 licence](LICENCE).  However, if you wish to use the GPMap commercially, please [reach out to us](https://gpmap.opengwas.io/contact.html)