# GymStar

A university team project maintained here by [Eren Yılmaz (@aI-che)](https://github.com/aI-che).

GymStar manages memberships, class bookings and training programs for a gym. The interface uses the name **GymMng**. Django renders the portal for each role, with React components for data grids and charts. PostgreSQL handles enrollment, payment and scheduling constraints.

**[Demo accounts and sign-in instructions](DEMO.md)** · Try all five roles with a locally generated password.

## Screenshots

The trainer overview shows today's classes, available places and attendance actions. This preview uses the Django template with fictional training sessions and a sample user.

![Trainer dashboard showing a class timeline, upcoming sessions and a studio announcement](docs/screenshots/trainer.png)

<details>
<summary>Sign-in page</summary>

![GymMng sign-in form with email and password fields and a member registration link](docs/screenshots/login.png)

</details>

## Portals

- **Staff** can check members in, manage plans and review revenue. The menu depends on the user's role.
- **Trainers** can take attendance, browse exercises and assign workout programs.
- **Members** can book classes, view their membership and track training progress.

## Local setup

Use Python 3.12 with uv, Docker Compose, Node.js 22.12 or newer, npm and the standalone Tailwind CSS 4.3.3 CLI. Run these commands from the repository root in a fresh development checkout.

```sh
uv sync --locked
uv run python scripts/configure_demo.py
docker compose up -d --wait db
uv run python manage.py migrate
npm ci --prefix frontend
npm run build --prefix frontend
mkdir -p static/css
tailwindcss -i static/src/app.css -o static/css/app.css --minify
uv run python manage.py check
uv run python manage.py runserver 127.0.0.1:8000
```

Open [the sign-in page](http://127.0.0.1:8000/accounts/login/). The configuration script creates a private local environment file and defaults to port 5433 for PostgreSQL. Existing environment files are preserved. Database initialization scripts run when Docker creates a fresh database volume.

The repository excludes the submission snapshot, credentials, reports, dependency directories and compiled frontend assets. To try the portals on a fresh database, follow the [demo account guide](DEMO.md). See [data seeding](docs/10-data-seeding.md) for optional setup. Do not run snapshot restoration against an existing database.

## Tests

Build the frontend first. The following tests cover the frontend manifest, body map, deployment files and production configuration.

```sh
uv run pytest tests/frontend tests/core/test_bodymap.py tests/test_deploy_files.py tests/test_prod_settings.py
```

For the full suite, use an isolated local PostgreSQL instance with the dedicated test role and run `uv run pytest`. See the [access matrix](docs/09-rbac-matrix.md) for role permissions.

## Attributions

The body map includes MIT-licensed paths from react-native-body-highlighter, with the notice embedded in the SVG. The portal uses Google Material Icons under the [Apache License 2.0](docs/Apache-2.0.txt).
