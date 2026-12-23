import os
from pathlib import Path

SATORI_HOME = Path.home() / ".satori"
SATORI_HOME.mkdir(exist_ok=True)

PLAYBOOKS_API_URL = os.getenv(
    "SATORI_PLAYBOOKS_ENDPOINT",
    "https://h71qr5shr9.execute-api.us-east-1.amazonaws.com",
)

DASHBOARD_URL = os.getenv("SATORI_DASHBOARD_URL", "https://dashboard.satori.ci")
TOKENS_URL = f"{DASHBOARD_URL}/tokens"
CLI_AUTHORIZE_URL = f"{DASHBOARD_URL}/cli/authorize"


def report_url(execution_id: str) -> str:
    return f"{DASHBOARD_URL}/reports/{execution_id}"


def advisory_url(advisory_id: str) -> str:
    return f"{DASHBOARD_URL}/advisories/{advisory_id}"
