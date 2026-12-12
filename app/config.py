"""All settings come from environment variables (see .env.example)."""
import os


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


STORE_API = _env("STORE_API", "https://mahabaleshwar-hills-hub-api.onrender.com/api")
STORE_WEB = _env("STORE_WEB", "https://mahabaleshwar-hills-hub-pi.vercel.app")

# Linq (iMessage)
LINQ_API_BASE = _env("LINQ_API_BASE", "https://api.linqapp.com/api/partner/v3")
LINQ_API_KEY = _env("LINQ_API_KEY")
LINQ_WEBHOOK_SECRET = _env("LINQ_WEBHOOK_SECRET")  # whsec_...
LINQ_NUMBER = _env("LINQ_NUMBER", "+15550101234")  # your Linq line, E.164
# Render sets RENDER_EXTERNAL_URL automatically; Adi uses it to subscribe its own webhook
PUBLIC_URL = _env("PUBLIC_URL") or _env("RENDER_EXTERNAL_URL")

# Nebius Token Factory (open models, OpenAI-compatible)
NEBIUS_API_KEY = _env("NEBIUS_API_KEY")
NEBIUS_BASE_URL = _env("NEBIUS_BASE_URL", "https://api.tokenfactory.nebius.com/v1")
NEBIUS_MODEL = _env("NEBIUS_MODEL", "meta-llama/Meta-Llama-3.1-8B-Instruct-fast")
LLM_TIMEOUT_S = float(_env("LLM_TIMEOUT_S", "6"))

# Merry Shipmas telemetry (My Project -> Connect your app -> Get a key)
MS_INGEST_KEY = _env("MS_INGEST_KEY")
MS_PROJECT_ID = _env("MS_PROJECT_ID", "adi-text-a-gift-concierge-36b367")
MS_USERS_ENDPOINT = _env("MS_USERS_ENDPOINT", "https://app.merryshipmas.com/api/v1/public/users")
MS_UJS_URL = _env("MS_UJS_URL")  # the /u.js snippet URL, if the site gives you one
HASH_SECRET = _env("HASH_SECRET", "change-me-to-a-long-random-string")

DB_PATH = _env("DB_PATH", "concierge.db")
CATALOG_REFRESH_S = int(_env("CATALOG_REFRESH_S", "600"))
