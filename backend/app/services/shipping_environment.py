"""Select FedEx from server settings and reject a mode that conflicts with the site."""
from pathlib import Path

from app.config import settings

ROOT = Path(__file__).resolve().parents[3]
PRODUCTION_ROOT = Path("/home/techhub/techhub-dns")
DEV_ROOT = Path("/home/techhub/techhub-dns-dev")
LIVE_HOST = "techhub.pythonanywhere.com"
DEV_HOST = "dev-techhub.pythonanywhere.com"


def production_checkout():
    # Refuse live access if both deployments resolve to the same checkout.
    return ROOT == PRODUCTION_ROOT.resolve() and ROOT != DEV_ROOT.resolve()


def fedex_environment() -> str:
    mode = settings.fedex_environment.strip().lower()
    return mode if mode in {"sandbox", "production"} else "invalid"


def shipping_site_matches() -> bool:
    # A copied .env or typo must never silently switch carriers or queues.
    expected = "production" if production_checkout() else "sandbox"
    return fedex_environment() == expected
