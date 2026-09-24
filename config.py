import os
from dotenv import load_dotenv

load_dotenv()

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")

SPREADSHEET_ID = os.getenv("SPREADSHEET_ID")

# Spreadsheet master member + development (terpisah dari spreadsheet operasional)
DEVELOPMENT_SPREADSHEET_ID = os.getenv("DEVELOPMENT_SPREADSHEET_ID")
MEMBERS_SPREADSHEET_ID = os.getenv("MEMBERS_SPREADSHEET_ID")
MEMBERS_SHEET_NAME = os.getenv("MEMBERS_SHEET_NAME", "Members")
DEVELOPMENT_CONFIG_SHEET_NAME = os.getenv("DEVELOPMENT_CONFIG_SHEET_NAME", "DevelopmentConfig")

# --- Cara A: OAuth akun Google pribadi (dipakai kalau project kena kebijakan yang
# ngeblokir pembuatan service account key). Diisi dari hasil get_refresh_token.py
GOOGLE_OAUTH_CLIENT_ID = os.getenv("GOOGLE_OAUTH_CLIENT_ID")
GOOGLE_OAUTH_CLIENT_SECRET = os.getenv("GOOGLE_OAUTH_CLIENT_SECRET")
GOOGLE_OAUTH_REFRESH_TOKEN = os.getenv("GOOGLE_OAUTH_REFRESH_TOKEN")

# --- Cara B: Service Account (dipakai kalau project TIDAK kena blokir key creation).
# Disarankan pakai GOOGLE_SERVICE_ACCOUNT_JSON (isi mentahan JSON credential) di Railway,
# karena filesystem Railway nggak persist antar-deploy. GOOGLE_SERVICE_ACCOUNT_FILE cuma
# fallback buat development lokal.
GOOGLE_SERVICE_ACCOUNT_JSON = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON")
GOOGLE_SERVICE_ACCOUNT_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json")

ABSEN_SHEET_NAME = os.getenv("ABSEN_SHEET_NAME", "Absensi")
CONFIG_SHEET_NAME = os.getenv("CONFIG_SHEET_NAME", "Config")
AUTOREACT_SHEET_NAME = os.getenv("AUTOREACT_SHEET_NAME", "AutoReact")
CALENDAR_SHEET_NAME = os.getenv("CALENDAR_SHEET_NAME", "Calendar")
HIGHLIGHT_SHEET_NAME = os.getenv("HIGHLIGHT_SHEET_NAME", "Highlight")

# Spreadsheet lisensi driver TERPISAH dari spreadsheet absen di atas
LICENSE_SPREADSHEET_ID = os.getenv("LICENSE_SPREADSHEET_ID")
LICENSE_SHEET_NAME = os.getenv("LICENSE_SHEET_NAME", "Sheet1")

# Spreadsheet Market Value, TERPISAH lagi dari 2 spreadsheet di atas
MARKET_SPREADSHEET_ID = os.getenv("MARKET_SPREADSHEET_ID")
MARKET_SHEET_NAME = os.getenv("MARKET_SHEET_NAME", "Market Value")

# Sistem tiket (thread-based), simpan di spreadsheet utama (SPREADSHEET_ID)
TICKET_CONFIG_SHEET_NAME = os.getenv("TICKET_CONFIG_SHEET_NAME", "TicketConfig")
TICKET_CATEGORY_SHEET_NAME = os.getenv("TICKET_CATEGORY_SHEET_NAME", "TicketCategories")
TICKET_ROLE_SHEET_NAME = os.getenv("TICKET_ROLE_SHEET_NAME", "TicketCategoryRoles")
TICKET_LOG_SHEET_NAME = os.getenv("TICKET_LOG_SHEET_NAME", "TicketLog")
