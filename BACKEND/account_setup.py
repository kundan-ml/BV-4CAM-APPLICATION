"""Seed the explicitly requested desktop accounts into a fresh installation."""


def ensure_first_account() -> bool:
    from app.services.user_store import provision_installation_accounts

    provision_installation_accounts()
    return True
