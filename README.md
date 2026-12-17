# Setubandha IKS Journal Review Portal

Journal submission, peer-review, and progress-tracking portal for **Central Sanskrit University — Setubandha Integrated M.Sc.–Ph.D. in IKS**.

## Key Features
- **Dual Login (Enrollment ID or Email):** Scholars and teachers can log in using **Email OTP** or **Password**.
- **First-Time Password Setup & Change Password:** Imported scholars log in via Email OTP on first visit and are immediately prompted to set a password.
- **Google Sheet CSV Import:** Coordinators can export their Google Sheet as `.csv` and upload it directly in the portal (`/accounts/import-students/`).
- **Manual Teacher Management:** Coordinators can add faculty reviewers (`/accounts/add-teacher/`).
- **Versioned PDF Submissions (`v1`, `v2`, ...):** Embedded PDF viewer, response-to-reviewers box, and structured review rubrics (supporting both Single-Blind and Open Mentor-Mentee visibility).
- **Full Audit Trail & SMTP Notifications:** Every submission, assignment, review, and revision is logged and triggers email updates when SMTP is configured.

## Quick Start (Local Server)
```bash
./.venv/bin/python manage.py migrate
./.venv/bin/python manage.py createsuperuser
./.venv/bin/python manage.py runserver
```
Open `http://127.0.0.1:8000/`.
By default locally, OTP emails are printed in the terminal (`console.EmailBackend`).

## Deploying to Your Live Domain & Server (Docker + PostgreSQL)
1. Copy `.env.example` to `.env` and set `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `DJANGO_CSRF_TRUSTED_ORIGINS`, PostgreSQL credentials, and SMTP credentials.
2. Run:
   ```bash
   docker compose up -d --build
   docker compose exec web python manage.py createsuperuser
   ```
3. Point Nginx or Caddy on your server to `http://127.0.0.1:8000` with HTTPS enabled for your domain.
