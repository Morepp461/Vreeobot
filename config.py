import os
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")

SPREADSHEET_ID = os.getenv("SPREADSHEET_ID")

# Disarankan pakai GOOGLE_SERVICE_ACCOUNT_JSON (isi mentahan JSON credential) di Railway,
# karena filesystem Railway nggak persist antar-deploy. GOOGLE_SERVICE_ACCOUNT_FILE cuma
# fallback buat development lokal.
GOOGLE_SERVICE_ACCOUNT_JSON = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
GOOGLE_SERVICE_ACCOUNT_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json")

ABSEN_SHEET_NAME = os.getenv("ABSEN_SHEET_NAME", "Absensi")
CONFIG_SHEET_NAME = os.getenv("CONFIG_SHEET_NAME", "Config")
