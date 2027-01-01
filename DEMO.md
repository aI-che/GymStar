# Try GymStar locally

Follow the [local setup guide](README.md#local-setup) through the migration and frontend build steps. In a fresh development database, create the sample accounts once.

```sh
uv run python manage.py create_demo_accounts
uv run python manage.py runserver 127.0.0.1:8000
```

Open [Sign in](http://127.0.0.1:8000/accounts/login/). Start with the trainer account to see the coaching portal. Sign out before trying another role.

| Role | Email | What to explore |
| --- | --- | --- |
| Trainer | trainer@example.test | Classes and workout programs |
| Member | member@example.test | Membership and bookings |
| Receptionist | receptionist@example.test | Front desk and check-in |
| Manager | manager@example.test | Staff operations |
| Owner | owner@example.test | Management and reporting |

**Password for all five accounts on your machine** — Open the local `.env` file in the project root and copy only the value after `SEED_USER_PASSWORD=`. The setup script generates a different password for each installation. Keep it private and never commit the file.

The command requires local development settings, debug mode, a loopback database and an empty user table. It creates logins only. Schedules, payments and memberships start empty. Use a separate fresh development database if accounts already exist. The command cannot reset passwords, and editing the environment file will not update existing accounts.
