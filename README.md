# fragrances.supermanzer.io

A personal fragrance recommendation web app. Each month it analyzes your collection, searches the web for new releases, and emails you a curated shortlist of picks matched to your taste profile.

Rebuilt from a previous agent running on a MicroK8s / Raspberry Pi cluster — same output, stack you control.

---

## Stack

| Layer | Technology |
|---|---|
| Frontend | Nuxt 4 (Vue 3, SSR, `app/` directory) + Vuetify 3 |
| Backend | Django 6 + Django REST Framework |
| Task queue | Celery + `django-celery-beat` (DB-stored schedules) |
| Message broker | Redis 7 |
| Database | PostgreSQL 16 |
| Web search | SearXNG (self-hosted, internal Docker network only) |
| LLM | Anthropic SDK (4 structured calls per run) |
| Deployment | Docker Compose on a single VPS behind nginx |

---

## Features

- **Collection management** — add, edit, and delete fragrances with status (`own`, `like`, `dislike`) and notes
- **CSV import** — upload a spreadsheet export to bulk-add or update your collection; tolerates varied column casing and status labels (`Don't Like` → `dislike`, etc.)
- **Recommendation runs** — trigger a full AI-powered recommendation pipeline on demand or on a monthly schedule
- **Preference profile** — automatically generated taste analysis (loved/liked/disliked notes, search angles) used to guide recommendations
- **Email delivery** — rendered HTML email sent via Gmail SMTP with your monthly picks
- **Settings** — configure Gmail credentials, send schedule, and re-import your collection at any time

---

## Project layout

```
fragrances.supermanzer.io/
  backend/          Django project + Celery tasks
  frontend/         Nuxt 4 app
  nginx/            nginx.conf
  searxng/          SearXNG config (mounted into container)
  docker-compose.yaml
  docker-compose.override.yaml   # dev overrides (gitignored in prod)
```

---

## Recommendation pipeline

One Celery task, run sequentially:

```
monthly_fragrance_run(user_id)
  1. generate_preference_profile    LLM — reads Fragrance table → writes PreferenceProfile
  2. run_discovery_searches          searches SearXNG × 2 angles, up to 10 results each
  3. extract_fragrances              LLM — results → {name, house, result index}
  4. build_candidate_pool            drops known/ungrounded/duplicate entries; fails the run if < 5 remain
  5. select_candidates               LLM — ranks the pool by index: 5 picks plus backups
  6. verify_candidates               one search per pick; failures take the next backup (LLM only if none left); ships 3-5
  7. generate_email_content          LLM — rationale per pick + personalized intro
  8. render_and_send_email           Django template → HTML email
```

---

## Local development

### Prerequisites

- Docker Desktop
- `docker compose` v2

### 1. Clone and configure environment

```bash
git clone git@github.com:supermanzer/fragrance.supermanzer.io.git
cd fragrance.supermanzer.io
cp backend/.env.example backend/.env   # then fill in values
```

Required variables in `backend/.env`:

```env
SECRET_KEY=your-django-secret-key
DEBUG=True
DB_PASSWORD=localdevpassword
ANTHROPIC_API_KEY=sk-ant-...
CORS_ALLOWED_ORIGINS=http://localhost:3000,http://localhost:3434
```

### 2. Start the stack

```bash
docker compose up
```

The override file (`docker-compose.override.yaml`) is merged automatically. It:
- Exposes Django at `http://localhost:8000` and Nuxt at `http://localhost:3434`
- Bind-mounts backend source for live reload
- Runs `npm install && npm run dev` in the frontend container

### 3. Run migrations and create a superuser

```bash
docker compose exec backend uv run python manage.py migrate
docker compose exec backend uv run python manage.py createsuperuser
```

### 4. Import an existing collection (optional)

```bash
docker compose exec backend uv run python manage.py import_fragrance_collection \
  --user-id=1 --csv=/path/to/fragrances.csv
```

CSV must have columns: `fragrance`, `status`, `house`, `notes`.
Column names are case-insensitive. Status values accept: `own`, `like`, `dislike`, `Don't Like`.

---

## Production deployment

Production uses the base `docker-compose.yaml` only (no override). nginx terminates TLS and proxies to backend and frontend over the internal Docker network. SearXNG has no external port — only the backend can reach it.

Set `PUBLIC_API_BASE` in the environment or a production `.env`:

```env
PUBLIC_API_BASE=https://fragrances.supermanzer.io/api/v1
```

### Building images off the droplet

The droplet runs out of RAM building images, so build on a laptop and pull on the droplet. Images live in GHCR (`ghcr.io/supermanzer/fragrance-backend`, `fragrance-frontend`); the backend image is shared by `backend`, `celery-worker` and `celery-beat`.

```bash
# laptop (one-time: docker login ghcr.io with a PAT that has write:packages)
scripts/publish-images.sh            # builds linux/amd64, pushes :latest and :<git-sha>

# droplet
git pull
docker compose pull
docker compose up -d --no-build      # never build on the droplet
# pin or roll back:  IMAGE_TAG=<git-sha> docker compose up -d --no-build
```

The first push creates private packages. Either make them public (GitHub profile → Packages → package settings → Change visibility; safe, `.env` files are excluded by `.dockerignore`) or run `docker login ghcr.io` on the droplet with a `read:packages` PAT. Only the git history and config are in the repo; the droplet still needs `git pull` for compose, nginx and searxng files.

---

## Key domain models

| Model | Purpose |
|---|---|
| `FragranceConfig` | Gmail credentials + run schedule (OneToOne with User) |
| `Fragrance` | User's collection; status ∈ {own, like, dislike} |
| `PreferenceProfile` | LLM-generated taste analysis, regenerated each run |
| `RecommendationRun` | One pipeline execution with status, email HTML, timestamps |
| `Recommendation` | One pick per run; permanent dedup guard for future runs |
